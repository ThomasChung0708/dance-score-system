"""Maintenance page backend: DB sizes, one-click compact, update check and Windows self-update."""
from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from . import __version__
from .app_paths import default_database, frozen
from .library_service import LibraryError
from .sqlite_safety import _connect_writable, compact_database

RELEASES_URL = 'https://github.com/ThomasChung0708/dance-score-system/releases/latest'
LATEST_RELEASE_API = 'https://api.github.com/repos/ThomasChung0708/dance-score-system/releases/latest'
ALLOWED_GITHUB_HOSTS = frozenset({'api.github.com', 'github.com'})
ALLOWED_API_HOSTS = frozenset({'api.github.com'})
ALLOWED_WEB_HOSTS = frozenset({'github.com'})
ALLOWED_ASSET_HOST_SUFFIX = '.githubusercontent.com'
_REPO_PATH_PREFIX = '/ThomasChung0708/dance-score-system'
EXE_ASSET_NAME = 'DanceScore.exe'
SHA256_ASSET_NAME = 'DanceScore.exe.sha256'
MIN_EXE_BYTES = 1_000_000
MAX_EXE_BYTES = 80_000_000
MAX_RELEASE_JSON_BYTES = 262_144
MAX_SHA256_BYTES = 4096
_MAX_REDIRECT_HOPS = 5
_VERSION = re.compile(r'v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})')
_RELEASE_TAG_RE = re.compile(r'^v?\d{1,4}\.\d{1,4}\.\d{1,4}$')
_RELEASE_TAG_PATH_RE = re.compile(
    r'^/ThomasChung0708/dance-score-system/releases/tag/(v?\d{1,4}\.\d{1,4}\.\d{1,4})/?$'
)
_SHA256_LINE = re.compile(r'([0-9a-fA-F]{64})(?:\s+\*?(.+))?')
_update_lock = threading.Lock()

SCHANNEL_FETCH_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Emit-Json($obj) {
  [Console]::Out.WriteLine(($obj | ConvertTo-Json -Compress -Depth 3))
}

function Test-TrustedUrl([System.Uri]$uri, [string]$mode) {
  if ($null -eq $uri -or -not $uri.IsAbsoluteUri) { return $false }
  if ($uri.Scheme.ToLowerInvariant() -ne 'https') { return $false }
  if (-not [string]::IsNullOrEmpty($uri.UserInfo)) { return $false }
  if (-not $uri.IsDefaultPort) { return $false }
  if ($uri.HostNameType -ne [System.UriHostNameType]::Dns) { return $false }
  $hostName = $uri.DnsSafeHost.ToLowerInvariant()
  if ([string]::IsNullOrEmpty($hostName)) { return $false }
  if ($hostName.StartsWith('.') -or $hostName.EndsWith('.')) { return $false }
  foreach ($label in $hostName.Split('.')) {
    if ([string]::IsNullOrEmpty($label)) { return $false }
  }
  if ($mode -eq 'api') {
    return ($hostName -eq 'api.github.com')
  }
  if ($mode -eq 'web') {
    return ($hostName -eq 'github.com')
  }
  if ($mode -eq 'download') {
    $suffix = '.githubusercontent.com'
    return (
      ($hostName -eq 'github.com') -or
      ($hostName.EndsWith($suffix) -and ($hostName.Length -gt $suffix.Length))
    )
  }
  return $false
}

$tls12Only = [Net.SecurityProtocolType]::Tls12
$tlsPreferred = $tls12Only
$hasTls13 = $false
try {
  $tlsPreferred = $tls12Only -bor [Net.SecurityProtocolType]::Tls13
  $hasTls13 = $true
} catch {}
try {
  [Net.ServicePointManager]::SecurityProtocol = $tlsPreferred
} catch {
  [Net.ServicePointManager]::SecurityProtocol = $tls12Only
  $hasTls13 = $false
}

$currentUrl = $env:DANCE_HTTP_URL
$method = 'GET'
if ($env:DANCE_HTTP_METHOD) { $method = $env:DANCE_HTTP_METHOD }
$accept = $env:DANCE_HTTP_ACCEPT
$mode = 'download'
if ($env:DANCE_HTTP_HOST_MODE) { $mode = $env:DANCE_HTTP_HOST_MODE }
$timeoutMs = 15000
if ($env:DANCE_HTTP_TIMEOUT_MS) { $timeoutMs = [int]$env:DANCE_HTTP_TIMEOUT_MS }
$maxBytes = [long]262144
if ($env:DANCE_HTTP_MAX_BYTES) { $maxBytes = [long]$env:DANCE_HTTP_MAX_BYTES }
$followRedirects = ($env:DANCE_HTTP_FOLLOW_REDIRECTS -eq '1')
$outFile = $env:DANCE_HTTP_OUT_FILE

function Get-WebExceptionInfo([System.Exception]$ex) {
  $webStatus = ''
  if ($ex -is [Net.WebException]) {
    $webStatus = [string]$ex.Status
  }
  $win32Code = $null
  $innerType = ''
  $cursor = $ex
  for ($depth = 0; $depth -lt 8 -and $null -ne $cursor; $depth++) {
    if ($cursor -is [System.Net.Sockets.SocketException] -and $null -eq $win32Code) {
      $win32Code = [int]$cursor.ErrorCode
    } elseif ($cursor -is [System.ComponentModel.Win32Exception] -and $null -eq $win32Code) {
      $win32Code = [int]$cursor.NativeErrorCode
    }
    if ($cursor -ne $ex -and -not $innerType) {
      $innerType = $cursor.GetType().Name
    }
    $cursor = $cursor.InnerException
  }
  return @{
    web_status = $webStatus
    win32_code = $win32Code
    inner_type = $innerType
    message = [string]$ex.Message
  }
}

$hop = 0
$retriedTls12 = $false
while ($true) {
  try {
    $uri = [System.Uri]::new($currentUrl)
  } catch {
    Emit-Json @{
      ok = $false
      kind = 'untrusted_redirect'
      location = [string]$currentUrl
      message = 'Invalid URI'
    }
    exit 0
  }
  if (-not (Test-TrustedUrl $uri $mode)) {
    Emit-Json @{
      ok = $false
      kind = 'untrusted_redirect'
      location = $uri.AbsoluteUri
      message = 'Untrusted host or scheme'
    }
    exit 0
  }

  $req = [Net.HttpWebRequest]::Create($uri)
  $req.Method = $method
  $req.AllowAutoRedirect = $false
  $req.UserAgent = 'DanceScore'
  $req.Timeout = $timeoutMs
  $req.ReadWriteTimeout = $timeoutMs
  $req.AutomaticDecompression = [Net.DecompressionMethods]::None
  if ($accept -and $hop -eq 0) {
    $req.Accept = $accept
  }

  $resp = $null
  try {
    $resp = [Net.HttpWebResponse]$req.GetResponse()
  } catch [Net.WebException] {
    if ($_.Exception.Response) {
      $resp = [Net.HttpWebResponse]$_.Exception.Response
    } else {
      $info = Get-WebExceptionInfo $_.Exception
      if (
        $hasTls13 -and
        (-not $retriedTls12) -and
        ($info.web_status -in @('SecureChannelFailure', 'SendFailure', 'ReceiveFailure'))
      ) {
        [Net.ServicePointManager]::SecurityProtocol = $tls12Only
        $hasTls13 = $false
        $retriedTls12 = $true
        continue
      }
      Emit-Json @{
        ok = $false
        kind = 'network'
        web_status = $info.web_status
        win32_code = $info.win32_code
        inner_type = $info.inner_type
        message = $info.message
      }
      exit 0
    }
  } catch {
    $info = Get-WebExceptionInfo $_.Exception
    Emit-Json @{
      ok = $false
      kind = 'network'
      web_status = $info.web_status
      win32_code = $info.win32_code
      inner_type = $info.inner_type
      message = $info.message
    }
    exit 0
  }

  try {
    $statusCode = [int]$resp.StatusCode
    $location = $resp.Headers['Location']
    $contentLength = [long]$resp.ContentLength

    if ($statusCode -in @(301, 302, 303, 307, 308)) {
      if ([string]::IsNullOrEmpty($location)) {
        Emit-Json @{
          ok = $false
          kind = 'network'
          web_status = 'ProtocolError'
          win32_code = $null
          inner_type = ''
          message = 'Redirect missing Location header'
        }
        exit 0
      }
      try {
        $nextUri = [System.Uri]::new($uri, $location)
      } catch {
        Emit-Json @{
          ok = $false
          kind = 'untrusted_redirect'
          location = [string]$location
          message = 'Invalid redirect URI'
        }
        exit 0
      }
      if (-not (Test-TrustedUrl $nextUri $mode)) {
        Emit-Json @{
          ok = $false
          kind = 'untrusted_redirect'
          location = $nextUri.AbsoluteUri
          message = 'Untrusted redirect target'
        }
        exit 0
      }
      if (-not $followRedirects) {
        Emit-Json @{
          ok = $true
          status = $statusCode
          final_url = $uri.AbsoluteUri
          location = $nextUri.AbsoluteUri
          content_length = $contentLength
          bytes_written = 0
        }
        exit 0
      }
      $hop++
      if ($hop -gt 5) {
        Emit-Json @{
          ok = $false
          kind = 'too_many_redirects'
          location = $nextUri.AbsoluteUri
          message = 'Too many redirects'
        }
        exit 0
      }
      $currentUrl = $nextUri.AbsoluteUri
      continue
    }

    if ($statusCode -ge 400) {
      Emit-Json @{
        ok = $false
        kind = 'http'
        status = $statusCode
        final_url = $uri.AbsoluteUri
        message = [string]$resp.StatusDescription
      }
      exit 0
    }

    if ($maxBytes -gt 0 -and $contentLength -gt $maxBytes) {
      Emit-Json @{
        ok = $false
        kind = 'too_large'
        content_length = $contentLength
        bytes_written = 0
      }
      exit 0
    }

    $written = [long]0
    if ($method -ne 'HEAD' -and $outFile) {
      $stream = $resp.GetResponseStream()
      $fileStream = [System.IO.File]::Create($outFile)
      $tooLarge = $false
      try {
        $buffer = New-Object byte[] 65536
        while ($true) {
          $read = $stream.Read($buffer, 0, $buffer.Length)
          if ($read -le 0) { break }
          $written += $read
          if ($maxBytes -gt 0 -and $written -gt $maxBytes) {
            $tooLarge = $true
            break
          }
          $fileStream.Write($buffer, 0, $read)
        }
      } finally {
        $fileStream.Close()
        if ($null -ne $stream) { $stream.Close() }
      }
      if ($tooLarge) {
        Remove-Item -LiteralPath $outFile -Force -ErrorAction SilentlyContinue
        Emit-Json @{
          ok = $false
          kind = 'too_large'
          content_length = $contentLength
          bytes_written = $written
        }
        exit 0
      }
    }

    Emit-Json @{
      ok = $true
      status = $statusCode
      final_url = $uri.AbsoluteUri
      location = $location
      content_length = $contentLength
      bytes_written = $written
    }
    exit 0
  } finally {
    if ($null -ne $resp) { $resp.Close() }
  }
}
'''

UPDATER_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$target = $env:DANCE_UPD_TARGET
$newPath = $env:DANCE_UPD_NEW
$oldPath = $env:DANCE_UPD_OLD
$workDir = $env:DANCE_UPD_WORKDIR
$argLine = $env:DANCE_UPD_ARGS
$fallbackLine = $env:DANCE_UPD_FALLBACK_ARGS
$waitPidsRaw = $env:DANCE_UPD_WAIT_PIDS
$parentPidRaw = $env:DANCE_UPD_PARENT_PID
$headless = ($env:DANCE_UPD_HEADLESS_TEST -eq '1')

function Wait-PidExit([int]$pidNum, [int]$maxMs) {
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  while ($sw.ElapsedMilliseconds -lt $maxMs) {
    $proc = Get-Process -Id $pidNum -ErrorAction SilentlyContinue
    if (-not $proc) { return }
    Start-Sleep -Milliseconds 150
  }
}

$waitSw = [System.Diagnostics.Stopwatch]::StartNew()
if ($waitPidsRaw) {
  foreach ($part in ($waitPidsRaw -split ',')) {
    $trimmed = $part.Trim()
    if ($trimmed -match '^\d+$') {
      $remaining = [Math]::Max(0, 30000 - [int]$waitSw.ElapsedMilliseconds)
      if ($remaining -gt 0) { Wait-PidExit ([int]$trimmed) $remaining }
    }
  }
}
if ($parentPidRaw -and ($parentPidRaw.Trim() -match '^\d+$')) {
  $ppid = [int]$parentPidRaw.Trim()
  $parentProc = Get-Process -Id $ppid -ErrorAction SilentlyContinue
  if ($parentProc) {
    $sameExe = $false
    try {
      if (
        $parentProc.Path -and
        ([System.IO.Path]::GetFullPath($parentProc.Path) -ieq [System.IO.Path]::GetFullPath($target))
      ) {
        $sameExe = $true
      }
    } catch {}
    if ($sameExe) {
      $remaining = [Math]::Max(0, 30000 - [int]$waitSw.ElapsedMilliseconds)
      if ($remaining -gt 0) { Wait-PidExit $ppid $remaining }
    }
  }
}

$movedOld = $false
$swapSw = [System.Diagnostics.Stopwatch]::StartNew()
while ($swapSw.ElapsedMilliseconds -lt 30000) {
  try {
    if (Test-Path -LiteralPath $oldPath) {
      Remove-Item -LiteralPath $oldPath -Force -ErrorAction SilentlyContinue
    }
    Move-Item -LiteralPath $target -Destination $oldPath -Force
    $movedOld = $true
    break
  } catch {
    Start-Sleep -Milliseconds 250
  }
}
if (-not $movedOld) {
  exit 1
}

try {
  if (-not (Test-Path -LiteralPath $newPath -PathType Leaf)) {
    throw 'Missing new executable'
  }
  Move-Item -LiteralPath $newPath -Destination $target -Force
} catch {
  try {
    if ((Test-Path -LiteralPath $oldPath -PathType Leaf) -and -not (Test-Path -LiteralPath $target)) {
      Move-Item -LiteralPath $oldPath -Destination $target -Force
    }
  } catch {}
  exit 1
}

foreach ($name in @(
  'DANCE_UPD_TARGET',
  'DANCE_UPD_NEW',
  'DANCE_UPD_OLD',
  'DANCE_UPD_WORKDIR',
  'DANCE_UPD_ARGS',
  'DANCE_UPD_FALLBACK_ARGS',
  'DANCE_UPD_WAIT_PIDS',
  'DANCE_UPD_PARENT_PID'
)) {
  Remove-Item -LiteralPath ("Env:" + $name) -ErrorAction SilentlyContinue
}

function Launch-Target([string]$line, [bool]$noPause) {
  if ($noPause) {
    $env:DANCE_UPD_NO_PAUSE = '1'
  } else {
    Remove-Item -LiteralPath 'Env:DANCE_UPD_NO_PAUSE' -ErrorAction SilentlyContinue
  }
  $params = @{
    FilePath = $target
    WorkingDirectory = $workDir
    PassThru = $true
  }
  if ($headless) {
    $params['WindowStyle'] = 'Hidden'
  }
  if ($line) {
    $params['ArgumentList'] = $line
  }
  return Start-Process @params
}

$launched = $null
try {
  $launched = Launch-Target $argLine $true
} catch {}

$needFallback = $false
if ($launched) {
  $exited = $launched.WaitForExit(2000)
  if ($exited -and ($launched.ExitCode -ne 0)) {
    $needFallback = $true
  }
} else {
  $needFallback = $true
}

if ($needFallback) {
  try {
    $null = Launch-Target $fallbackLine $false
  } catch {}
}

Remove-Item -LiteralPath $oldPath -Force -ErrorAction SilentlyContinue
'''


def can_self_update() -> bool:
    """True only for the packaged Windows exe so python.exe is never overwritten."""
    return bool(frozen() and sys.platform == 'win32')


def _current_exe() -> Path:
    return Path(sys.executable).resolve()


def cleanup_update_leftovers(exe_path: Path | None = None) -> None:
    """Best-effort cleanup of leftover .old/.download files next to the exe."""
    if exe_path is None:
        if not can_self_update():
            return
        exe_path = _current_exe()
    if _update_lock.locked():
        return
    for suffix in ('.old', '.download'):
        try:
            exe_path.with_name(exe_path.name + suffix).unlink(missing_ok=True)
        except OSError:
            pass


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def storage_status(database) -> dict:
    cleanup_update_leftovers()
    path = Path(database)
    backups = [
        item for item in (path.parent / 'backups').glob(path.stem + '.*')
        if item.is_file()
    ]
    return {
        'version': __version__,
        'database_bytes': _size(path),
        'wal_bytes': _size(Path(str(path) + '-wal')),
        'backup_count': sum(1 for item in backups if item.name.endswith('.sqlite3')),
        'backup_bytes': sum(_size(item) for item in backups),
        'releases_url': RELEASES_URL,
        'can_self_update': can_self_update(),
    }


def compact(service) -> dict:
    """Reuse compact_database (verified backup first) under the shared write lock."""
    before = storage_status(service.path)
    if not service.write_lock.acquire(blocking=False):
        raise LibraryError('正在存成績或更新歌曲庫，請等一下再按。', 409)
    try:
        try:
            backup = compact_database(service.path)
            # The no-op path skips this; a large leftover -wal file is still worth shrinking.
            with closing(_connect_writable(service.path)) as db:
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except (OSError, ValueError, sqlite3.Error) as error:
            raise LibraryError('整理失敗，資料沒有變：' + str(error), 409) from error
        service.invalidate_cache()
    finally:
        service.write_lock.release()
    return {'backup': backup, 'before': before, 'after': storage_status(service.path)}


def _parse(version: str):
    match = _VERSION.fullmatch(version.strip()) if isinstance(version, str) else None
    return tuple(int(part) for part in match.groups()) if match else None


def _is_trusted_url(url: str, *, mode: str = 'download') -> bool:
    if not isinstance(url, str) or not url:
        return False
    parsed = urlsplit(url)
    if parsed.scheme != 'https':
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in (None, 443):
        return False
    host = (parsed.hostname or '').lower()
    if not host or any(not label for label in host.split('.')):
        return False
    if mode == 'api':
        return host in ALLOWED_API_HOSTS
    if mode == 'web':
        return host in ALLOWED_WEB_HOSTS
    if mode == 'download':
        return host == 'github.com' or (
            host.endswith(ALLOWED_ASSET_HOST_SUFFIX)
            and len(host) > len(ALLOWED_ASSET_HOST_SUFFIX)
        )
    return False


def _is_trusted_download_url(url: str) -> bool:
    return _is_trusted_url(url, mode='download')


def _untrusted_url_error(mode: str) -> LibraryError:
    if mode == 'download':
        return LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
    return LibraryError('GitHub 版本查詢轉址不受信任，已中止更新。', 502)


def _extract_release_tag(url: str) -> str | None:
    if not _is_trusted_url(url, mode='web'):
        return None
    parsed = urlsplit(url)
    match = _RELEASE_TAG_PATH_RE.fullmatch(parsed.path)
    if not match:
        return None
    tag = match.group(1)
    if not _RELEASE_TAG_RE.fullmatch(tag):
        return None
    return tag


def _release_asset_urls_for_tag(tag: str) -> tuple[str, str]:
    if not isinstance(tag, str) or not _RELEASE_TAG_RE.fullmatch(tag):
        raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
    base = f'https://github.com{_REPO_PATH_PREFIX}/releases/download/{tag}'
    exe_url = f'{base}/{EXE_ASSET_NAME}'
    sha_url = f'{base}/{SHA256_ASSET_NAME}'
    if not _is_trusted_download_url(exe_url) or not _is_trusted_download_url(sha_url):
        raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
    return exe_url, sha_url


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        pass
    else:
        cafile = certifi.where()
        if cafile and os.path.isfile(cafile):
            try:
                ctx.load_verify_locations(cafile=cafile)
            except (OSError, ssl.SSLError):
                pass
    return ctx


class _TrustedRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urljoin(req.full_url, newurl)
        if not _is_trusted_download_url(resolved):
            raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _TrustedApiRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urljoin(req.full_url, newurl)
        if not _is_trusted_url(resolved, mode='api'):
            raise LibraryError('GitHub 版本查詢轉址不受信任，已中止更新。', 502)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _trusted_open(request: Request, timeout: float):
    opener = build_opener(_TrustedRedirectHandler(), HTTPSHandler(context=_ssl_context()))
    return opener.open(request, timeout=timeout)


def _trusted_api_open(request: Request, timeout: float):
    opener = build_opener(_TrustedApiRedirectHandler(), HTTPSHandler(context=_ssl_context()))
    return opener.open(request, timeout=timeout)


def _no_redirect_open(request: Request, timeout: float):
    opener = build_opener(_NoRedirectHandler(), HTTPSHandler(context=_ssl_context()))
    return opener.open(request, timeout=timeout)


class _SchannelFetchError(Exception):
    def __init__(
        self,
        kind: str,
        *,
        status: int | None = None,
        web_status: str = '',
        win32_code: int | None = None,
        inner_type: str = '',
        detail: str = '',
    ):
        super().__init__(detail or web_status or kind)
        self.kind = kind
        self.status = status
        self.web_status = web_status
        self.win32_code = win32_code
        self.inner_type = inner_type
        self.detail = detail


def _powershell_exe() -> Path:
    return (
        Path(os.environ.get('SystemRoot', r'C:\Windows'))
        / 'System32'
        / 'WindowsPowerShell'
        / 'v1.0'
        / 'powershell.exe'
    )


def _win_schannel_fetch(
    url: str,
    *,
    method: str = 'GET',
    mode: str = 'download',
    timeout: float = 15,
    max_bytes: int = MAX_RELEASE_JSON_BYTES,
    follow_redirects: bool = True,
    accept: str | None = None,
    out_path: Path | None = None,
) -> dict:
    """Windows native Schannel HTTPS helper via hidden PowerShell (no console window)."""
    if not _is_trusted_url(url, mode=mode):
        raise _untrusted_url_error(mode)
    encoded = base64.b64encode(SCHANNEL_FETCH_SCRIPT.encode('utf-16-le')).decode('ascii')
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    target_file = out_path
    if target_file is None and method != 'HEAD':
        temp_dir = tempfile.TemporaryDirectory()
        target_file = Path(temp_dir.name) / 'response.bin'

    try:
        env = _clean_updater_env()
        env.update(
            {
                'DANCE_HTTP_URL': url,
                'DANCE_HTTP_METHOD': method,
                'DANCE_HTTP_ACCEPT': accept or '',
                'DANCE_HTTP_HOST_MODE': mode,
                'DANCE_HTTP_TIMEOUT_MS': str(max(1000, int(timeout * 1000))),
                'DANCE_HTTP_MAX_BYTES': str(max(0, int(max_bytes))),
                'DANCE_HTTP_FOLLOW_REDIRECTS': '1' if follow_redirects else '0',
                'DANCE_HTTP_OUT_FILE': str(target_file) if target_file is not None else '',
            }
        )
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            proc = subprocess.run(
                [str(_powershell_exe()), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                env=env,
                timeout=timeout + 15,
                creationflags=flags,
            )
        except subprocess.TimeoutExpired as error:
            raise _SchannelFetchError('network', web_status='Timeout', detail=str(error)) from error
        except OSError as error:
            raise _SchannelFetchError('process', detail=str(error)) from error

        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        if not lines:
            raise _SchannelFetchError('process', detail=(proc.stderr or '').strip())
        try:
            payload = json.loads(lines[-1])
        except ValueError as error:
            raise _SchannelFetchError('invalid_response', detail=lines[-1]) from error
        if not isinstance(payload, dict):
            raise _SchannelFetchError('invalid_response', detail='Non-object response')

        if not payload.get('ok'):
            kind = str(payload.get('kind') or 'network')
            if kind == 'untrusted_redirect':
                raise _untrusted_url_error(mode)
            if kind == 'too_large':
                raise _SchannelFetchError('too_large', detail='Response exceeded max_bytes')
            if kind == 'http':
                raw_status = payload.get('status')
                status_code = int(raw_status) if isinstance(raw_status, int) else None
                raise _SchannelFetchError(
                    'http',
                    status=status_code,
                    detail=str(payload.get('message') or ''),
                )
            raw_code = payload.get('win32_code')
            win32_code = int(raw_code) if isinstance(raw_code, int) else None
            raise _SchannelFetchError(
                kind,
                web_status=str(payload.get('web_status') or ''),
                win32_code=win32_code,
                inner_type=str(payload.get('inner_type') or ''),
                detail=str(payload.get('message') or ''),
            )

        final_url = str(payload.get('final_url') or '')
        if not _is_trusted_url(final_url, mode=mode):
            raise _untrusted_url_error(mode)
        location = payload.get('location')
        if isinstance(location, str) and location:
            if not _is_trusted_url(location, mode=mode):
                raise _untrusted_url_error(mode)
        else:
            location = None

        raw_cl = payload.get('content_length')
        content_length = int(raw_cl) if isinstance(raw_cl, int) and raw_cl >= 0 else None
        raw_written = payload.get('bytes_written')
        bytes_written = int(raw_written) if isinstance(raw_written, int) and raw_written >= 0 else 0

        body = b''
        if out_path is None and target_file is not None and target_file.is_file():
            body = target_file.read_bytes()
        return {
            'status': int(payload.get('status') or 200),
            'final_url': final_url,
            'location': location,
            'content_length': content_length,
            'bytes_written': bytes_written,
            'body': body,
        }
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def _iter_exception_chain(error: BaseException):
    seen: set[int] = set()
    queue: list[BaseException] = [error]
    while queue and len(seen) < 12:
        current = queue.pop(0)
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        yield current
        reason = getattr(current, 'reason', None)
        if isinstance(reason, BaseException):
            queue.append(reason)
        if current.__cause__ is not None:
            queue.append(current.__cause__)
        if current.__context__ is not None:
            queue.append(current.__context__)


_ERROR_PRIORITY = {
    'ssl': 6,
    'blocked': 5,
    'timeout': 4,
    'dns': 3,
    'rate_limit': 2,
    'server_error': 1,
    'generic': 0,
}


def _classify_network_error(error: BaseException) -> str:
    best = 'generic'

    def consider(category: str) -> None:
        nonlocal best
        if _ERROR_PRIORITY[category] > _ERROR_PRIORITY[best]:
            best = category

    for current in _iter_exception_chain(error):
        if isinstance(current, ssl.SSLError):
            consider('ssl')
        elif isinstance(current, HTTPError):
            if current.code in (403, 429):
                consider('rate_limit')
            elif 500 <= current.code < 600:
                consider('server_error')
        elif isinstance(current, _SchannelFetchError):
            if current.kind == 'http':
                if current.status in (403, 429):
                    consider('rate_limit')
                elif current.status is not None and 500 <= current.status < 600:
                    consider('server_error')
            elif current.kind == 'network':
                detail_low = current.detail.lower()
                if (
                    current.web_status in ('TrustFailure', 'SecureChannelFailure')
                    or 'AuthenticationException' in current.inner_type
                    or 'certificate' in detail_low
                    or 'ssl/tls' in detail_low
                ):
                    consider('ssl')
                elif current.web_status == 'Timeout' or current.win32_code == 10060:
                    consider('timeout')
                elif (
                    current.web_status == 'NameResolutionFailure'
                    or current.win32_code in (11001, 11002, 11003, 11004)
                ):
                    consider('dns')
                elif (
                    current.win32_code in (10013, 10054, 10061)
                    or current.web_status in (
                        'ConnectFailure',
                        'ConnectionClosed',
                        'SendFailure',
                        'ReceiveFailure',
                    )
                ):
                    consider('blocked')
        elif isinstance(current, (TimeoutError, socket.timeout)):
            consider('timeout')
        elif isinstance(current, socket.gaierror):
            consider('dns')
        elif isinstance(
            current,
            (PermissionError, ConnectionResetError, ConnectionAbortedError, ConnectionRefusedError),
        ):
            consider('blocked')
        elif isinstance(current, OSError):
            code = getattr(current, 'winerror', None) or getattr(current, 'errno', None)
            if code in (10013, 13, 10054, 104, 10061, 111):
                consider('blocked')
            elif code in (11001, 11002, 11003, 11004):
                consider('dns')
            elif code == 10060:
                consider('timeout')

        if isinstance(current, URLError) and isinstance(current.reason, str):
            text = current.reason.lower()
            if 'certificate' in text or 'ssl' in text:
                consider('ssl')
            elif 'timed out' in text or 'timeout' in text:
                consider('timeout')
            elif 'getaddrinfo' in text or 'name or service not known' in text:
                consider('dns')
            elif '10013' in text or '10054' in text or '10061' in text or 'refused' in text:
                consider('blocked')
    return best


def _format_network_error(errors: list[BaseException], *, context: str = 'check') -> str:
    category = 'generic'
    for error in errors:
        candidate = _classify_network_error(error)
        if _ERROR_PRIORITY[candidate] > _ERROR_PRIORITY[category]:
            category = candidate

    if context == 'check':
        messages = {
            'ssl': '安全憑證驗證失敗（可能是系統憑證尚未更新或電腦時間不準），請點下方連結直接用瀏覽器打開下載頁。',
            'blocked': '無法連上 GitHub（可能是防毒軟體或 Windows 防火牆擋住 DanceScore.exe 連線），請允許連線或點下方連結用瀏覽器下載。',
            'timeout': '連到 GitHub 逾時沒有回應，請確認網路狀態後再按一次，或點下方連結用瀏覽器下載。',
            'dns': '找不到 GitHub 網址，請確認電腦有連上網路後再按一次，或點下方連結用瀏覽器試試看。',
            'rate_limit': 'GitHub 查詢次數暫時滿了，請等幾分鐘再試，或點下方連結直接打開下載頁。',
            'server_error': 'GitHub 網站暫時忙碌，請等一下再按一次，或點下方連結打開下載頁。',
            'generic': '連不到 GitHub，請確認有網路後再按一次，或點下方連結直接打開下載頁。',
        }
        return messages[category]

    prefix = '下載新版檢查碼失敗：' if context == 'sha256' else '下載新版檔案失敗：'
    details = {
        'ssl': '安全憑證驗證失敗，請點下方連結用瀏覽器手動下載。',
        'blocked': '連線可能被防毒軟體或 Windows 防火牆擋住，請允許 DanceScore.exe 連線或點下方連結用瀏覽器下載。',
        'timeout': '網路連線逾時，請稍後再按一次，或點下方連結用瀏覽器下載。',
        'dns': '找不到 GitHub 網址，請確認網路後再試一次。',
        'rate_limit': 'GitHub 查詢次數暫時滿了，請等幾分鐘再試，或點下方連結直接打開下載頁。',
        'server_error': 'GitHub 網站暫時忙碌，請等一下再按一次。',
        'generic': '請確認網路後再試一次，或點下方連結手動下載。',
    }
    return prefix + details[category]


def _default_schannel_fetch(opener, schannel_fetch):
    if schannel_fetch is not None:
        return schannel_fetch
    if opener is None and sys.platform == 'win32':
        return _win_schannel_fetch
    return None


def _is_http_404(error: BaseException) -> bool:
    if isinstance(error, HTTPError) and error.code == 404:
        return True
    if isinstance(error, _SchannelFetchError) and error.kind == 'http' and error.status == 404:
        return True
    return False


def _is_rate_or_server_http_error(error: BaseException) -> bool:
    if isinstance(error, HTTPError) and (error.code in (403, 429) or 500 <= error.code < 600):
        return True
    if (
        isinstance(error, _SchannelFetchError)
        and error.kind == 'http'
        and error.status is not None
        and (error.status in (403, 429) or 500 <= error.status < 600)
    ):
        return True
    return False


def _release_assets(data: dict) -> tuple[str, str] | None:
    assets = data.get('assets')
    if not isinstance(assets, list):
        return None
    by_name: dict[str, str] = {}
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get('name')
        url = asset.get('browser_download_url')
        if name in (EXE_ASSET_NAME, SHA256_ASSET_NAME) and isinstance(url, str):
            by_name[name] = url
    exe_url = by_name.get(EXE_ASSET_NAME)
    sha_url = by_name.get(SHA256_ASSET_NAME)
    if not exe_url or not sha_url:
        return None
    if not _is_trusted_download_url(exe_url) or not _is_trusted_download_url(sha_url):
        return None
    return exe_url, sha_url


def _parse_api_release_payload(raw: bytes) -> tuple[dict, tuple[int, int, int], str]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('Release JSON is not an object')
    latest = data['tag_name']
    parsed = _parse(latest)
    if parsed is None:
        raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
    return data, parsed, '.'.join(map(str, parsed))


def _resolve_latest_via_web_urllib(opener) -> tuple[str, tuple[int, int, int], str]:
    current_url = RELEASES_URL
    for _hop in range(_MAX_REDIRECT_HOPS + 1):
        if not _is_trusted_url(current_url, mode='web'):
            raise _untrusted_url_error('web')
        request = Request(current_url, headers={'User-Agent': 'DanceScore'}, method='HEAD')
        try:
            with opener(request, timeout=10) as response:
                final_url = response.geturl() if hasattr(response, 'geturl') else ''
        except HTTPError as error:
            location = error.headers.get('Location') if error.headers is not None else None
            code = error.code
            error.close()
            if code in (301, 302, 303, 307, 308) and location:
                next_url = urljoin(current_url, location)
                if not _is_trusted_url(next_url, mode='web'):
                    raise _untrusted_url_error('web') from error
                tag = _extract_release_tag(next_url)
                if tag is not None:
                    parsed = _parse(tag)
                    if parsed is None:
                        raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
                    return tag, parsed, '.'.join(map(str, parsed))
                current_url = next_url
                continue
            raise
        if not final_url:
            raise ValueError('Release redirect did not provide a final URL')
        if not _is_trusted_url(final_url, mode='web'):
            raise _untrusted_url_error('web')
        tag = _extract_release_tag(final_url)
        if tag is None:
            raise ValueError(f'Unexpected release redirect URL: {final_url}')
        parsed = _parse(tag)
        if parsed is None:
            raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
        return tag, parsed, '.'.join(map(str, parsed))
    raise ValueError('Too many redirects while resolving latest release')


def _resolve_latest_via_web_schannel(schannel_fetch) -> tuple[str, tuple[int, int, int], str]:
    current_url = RELEASES_URL
    for _hop in range(_MAX_REDIRECT_HOPS + 1):
        result = schannel_fetch(
            current_url,
            method='HEAD',
            mode='web',
            timeout=10,
            max_bytes=0,
            follow_redirects=False,
        )
        location = result.get('location')
        if result.get('status') in (301, 302, 303, 307, 308) and location:
            if not _is_trusted_url(location, mode='web'):
                raise _untrusted_url_error('web')
            tag = _extract_release_tag(location)
            if tag is not None:
                parsed = _parse(tag)
                if parsed is None:
                    raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
                return tag, parsed, '.'.join(map(str, parsed))
            current_url = location
            continue
        final_url = result.get('final_url') or ''
        if not _is_trusted_url(final_url, mode='web'):
            raise _untrusted_url_error('web')
        tag = _extract_release_tag(final_url)
        if tag is None:
            raise ValueError(f'Unexpected release redirect URL: {final_url}')
        parsed = _parse(tag)
        if parsed is None:
            raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
        return tag, parsed, '.'.join(map(str, parsed))
    raise ValueError('Too many redirects while resolving latest release')


def _probe_asset_exists(url: str, opener, *, schannel_fetch=None) -> bool:
    if not _is_trusted_download_url(url):
        return False
    request = Request(url, headers={'User-Agent': 'DanceScore'}, method='HEAD')
    try:
        with opener(request, timeout=15) as response:
            final_url = response.geturl() if hasattr(response, 'geturl') else None
            if final_url and not _is_trusted_download_url(final_url):
                raise _untrusted_url_error('download')
            return True
    except LibraryError:
        raise
    except HTTPError as error:
        code = error.code
        location = error.headers.get('Location') if error.headers is not None else None
        error.close()
        if code in (301, 302, 303, 307, 308) and location:
            resolved = urljoin(url, location)
            if not _is_trusted_download_url(resolved):
                raise _untrusted_url_error('download') from error
            return True
        if code == 404:
            return False
        urllib_err: BaseException = error
    except Exception as error:
        urllib_err = error

    if schannel_fetch is None:
        return False
    try:
        result = schannel_fetch(
            url,
            method='HEAD',
            mode='download',
            timeout=15,
            max_bytes=0,
            follow_redirects=True,
        )
        final_url = result.get('final_url') or ''
        if final_url and not _is_trusted_download_url(final_url):
            raise _untrusted_url_error('download')
        return True
    except LibraryError:
        raise
    except Exception:
        _ = urllib_err
        return False


def _resolve_latest_release(
    *,
    opener=None,
    schannel_fetch=None,
) -> tuple[dict | None, tuple[int, int, int], str, str | None]:
    """Resolve latest release via api.github.com, then github.com redirect, then Windows Schannel."""
    api_opener = _trusted_api_open if opener is None else opener
    web_opener = _no_redirect_open if opener is None else opener
    effective_schannel = _default_schannel_fetch(opener, schannel_fetch)
    errors: list[BaseException] = []

    api_request = Request(
        LATEST_RELEASE_API,
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'DanceScore'},
    )
    api_rate_or_server_err = False
    try:
        with api_opener(api_request, timeout=10) as response:
            raw = response.read(MAX_RELEASE_JSON_BYTES)
        data, parsed, latest_str = _parse_api_release_payload(raw)
        return data, parsed, latest_str, None
    except LibraryError:
        raise
    except Exception as error:
        errors.append(error)
        api_rate_or_server_err = _is_rate_or_server_http_error(error)

    try:
        tag, parsed, latest_str = _resolve_latest_via_web_urllib(web_opener)
        return None, parsed, latest_str, tag
    except LibraryError:
        raise
    except Exception as error:
        errors.append(error)

    if effective_schannel is not None:
        if not api_rate_or_server_err:
            try:
                result = effective_schannel(
                    LATEST_RELEASE_API,
                    method='GET',
                    mode='api',
                    timeout=10,
                    max_bytes=MAX_RELEASE_JSON_BYTES,
                    follow_redirects=True,
                    accept='application/vnd.github+json',
                )
                data, parsed, latest_str = _parse_api_release_payload(result['body'])
                return data, parsed, latest_str, None
            except LibraryError:
                raise
            except Exception as error:
                errors.append(error)

        try:
            tag, parsed, latest_str = _resolve_latest_via_web_schannel(effective_schannel)
            return None, parsed, latest_str, tag
        except LibraryError:
            raise
        except Exception as error:
            errors.append(error)

    raise LibraryError(_format_network_error(errors, context='check'), 502) from errors[-1]


def check_update(current: str = __version__, opener=None, *, schannel_fetch=None) -> dict:
    """Ask GitHub for the latest release once; only called when the user clicks."""
    data, parsed, latest_str, fallback_tag = _resolve_latest_release(
        opener=opener,
        schannel_fetch=schannel_fetch,
    )
    current_parsed = _parse(current)
    newer = parsed > current_parsed if current_parsed is not None else False
    can_auto = False
    if newer and can_self_update():
        if data is not None:
            can_auto = _release_assets(data) is not None
        elif fallback_tag is not None:
            exe_url, sha_url = _release_asset_urls_for_tag(fallback_tag)
            probe_opener = _trusted_open if opener is None else opener
            effective_schannel = _default_schannel_fetch(opener, schannel_fetch)
            can_auto = (
                _probe_asset_exists(sha_url, probe_opener, schannel_fetch=effective_schannel)
                and _probe_asset_exists(exe_url, probe_opener, schannel_fetch=effective_schannel)
            )
    return {
        'current': current,
        'latest': latest_str,
        'newer': newer,
        'can_auto_update': can_auto,
        'releases_url': RELEASES_URL,
    }


def _parse_sha256(raw: bytes) -> str:
    try:
        text = raw.decode('ascii').strip()
    except UnicodeDecodeError as error:
        raise LibraryError('更新檔的校驗碼格式不正確，已取消更新。', 502) from error
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        raise LibraryError('更新檔的校驗碼格式不正確，已取消更新。', 502)
    match = _SHA256_LINE.fullmatch(lines[0])
    if not match:
        raise LibraryError('更新檔的校驗碼格式不正確，已取消更新。', 502)
    filename = match.group(2)
    if filename is not None and Path(filename.strip()).name.lower() != EXE_ASSET_NAME.lower():
        raise LibraryError('更新檔的校驗碼檔名不符合，已取消更新。', 502)
    return match.group(1).lower()


def _download_sha256(url: str, opener, *, schannel_fetch=None) -> str:
    if not _is_trusted_download_url(url):
        raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
    request = Request(url, headers={'User-Agent': 'DanceScore'})
    errors: list[BaseException] = []
    raw: bytes | None = None
    try:
        with opener(request, timeout=15) as response:
            final_url = response.geturl() if hasattr(response, 'geturl') else None
            if final_url and not _is_trusted_download_url(final_url):
                raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
            raw = response.read(MAX_SHA256_BYTES + 1)
    except LibraryError:
        raise
    except Exception as error:
        if _is_http_404(error):
            raise LibraryError(
                '新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。',
                502,
            ) from error
        errors.append(error)

    if raw is None and schannel_fetch is not None:
        try:
            result = schannel_fetch(
                url,
                method='GET',
                mode='download',
                timeout=15,
                max_bytes=MAX_SHA256_BYTES + 1,
                follow_redirects=True,
            )
            final_url = result.get('final_url') or ''
            if final_url and not _is_trusted_download_url(final_url):
                raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
            raw = result['body']
        except LibraryError:
            raise
        except _SchannelFetchError as error:
            if error.kind == 'too_large':
                raise LibraryError('更新檔的校驗碼大小異常，已取消更新。', 502) from error
            if _is_http_404(error):
                raise LibraryError(
                    '新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。',
                    502,
                ) from error
            errors.append(error)
        except Exception as error:
            errors.append(error)

    if raw is None:
        raise LibraryError(_format_network_error(errors, context='sha256'), 502) from errors[-1]
    if len(raw) > MAX_SHA256_BYTES:
        raise LibraryError('更新檔的校驗碼大小異常，已取消更新。', 502)
    return _parse_sha256(raw)


def _verify_downloaded_exe(
    download_path: Path,
    expected_sha256: str,
    *,
    expected_length: int | None,
    min_bytes: int,
    max_bytes: int,
) -> None:
    hasher = hashlib.sha256()
    header_prefix = bytearray()
    total_bytes = 0
    with download_path.open('rb') as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise LibraryError('下載的新版檔案太大，已取消更新。', 502)
            if len(header_prefix) < 2:
                header_prefix.extend(chunk[: 2 - len(header_prefix)])
            hasher.update(chunk)
    if total_bytes < min_bytes or total_bytes > max_bytes:
        raise LibraryError('下載的新版檔案大小不正常，已取消更新。', 502)
    if expected_length is not None and total_bytes != expected_length:
        raise LibraryError('新版檔案沒有下載完整，請再按一次。', 502)
    if bytes(header_prefix[:2]) != b'MZ':
        raise LibraryError('下載的檔案不是正確的 Windows 執行檔，已取消更新。', 502)
    if hasher.hexdigest().lower() != expected_sha256.lower():
        raise LibraryError('新版檔案檢查碼不符合，可能下載出錯，已取消更新。', 502)


def _download_and_verify_exe(
    url: str,
    expected_sha256: str,
    download_path: Path,
    opener,
    *,
    min_bytes: int = MIN_EXE_BYTES,
    max_bytes: int = MAX_EXE_BYTES,
    schannel_fetch=None,
) -> None:
    if not _is_trusted_download_url(url):
        raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
    request = Request(url, headers={'User-Agent': 'DanceScore'})
    errors: list[BaseException] = []
    downloaded = False
    try:
        try:
            response_cm = opener(request, timeout=60)
        except LibraryError:
            raise
        except Exception as error:
            if _is_http_404(error):
                raise LibraryError(
                    '新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。',
                    502,
                ) from error
            errors.append(error)
            response_cm = None

        if response_cm is not None:
            hasher = hashlib.sha256()
            header_prefix = bytearray()
            total_bytes = 0
            expected_length: int | None = None
            stream_failed = False
            with response_cm as response:
                final_url = response.geturl() if hasattr(response, 'geturl') else None
                if final_url and not _is_trusted_download_url(final_url):
                    raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
                headers = getattr(response, 'headers', None)
                content_length = headers.get('Content-Length') if headers is not None else None
                if content_length is not None:
                    try:
                        expected_length = int(content_length)
                    except (TypeError, ValueError) as error:
                        raise LibraryError('新版檔案大小標頭異常，已取消更新。', 502) from error
                    if expected_length < min_bytes or expected_length > max_bytes:
                        raise LibraryError('下載的新版檔案大小不正常，已取消更新。', 502)
                try:
                    handle = download_path.open('wb')
                except OSError as error:
                    raise LibraryError(
                        '沒有權限寫入程式資料夾（請不要放在 Program Files），請打開下載頁手動更新。',
                        409,
                    ) from error
                with handle:
                    while True:
                        try:
                            chunk = response.read(65536)
                        except LibraryError:
                            raise
                        except Exception as error:
                            errors.append(error)
                            stream_failed = True
                            break
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > max_bytes:
                            raise LibraryError('下載的新版檔案太大，已取消更新。', 502)
                        if len(header_prefix) < 2:
                            header_prefix.extend(chunk[: 2 - len(header_prefix)])
                        hasher.update(chunk)
                        try:
                            handle.write(chunk)
                        except OSError as error:
                            raise LibraryError(
                                '寫入更新檔失敗（可能磁碟空間不足或沒有權限），請打開下載頁手動更新。',
                                409,
                            ) from error
            if stream_failed:
                try:
                    download_path.unlink(missing_ok=True)
                except OSError:
                    pass
                if schannel_fetch is None:
                    raise LibraryError('下載新版檔案中斷，請再按一次。', 502) from errors[-1]
            else:
                if total_bytes < min_bytes or total_bytes > max_bytes:
                    raise LibraryError('下載的新版檔案大小不正常，已取消更新。', 502)
                if expected_length is not None and total_bytes != expected_length:
                    raise LibraryError('新版檔案沒有下載完整，請再按一次。', 502)
                if bytes(header_prefix[:2]) != b'MZ':
                    raise LibraryError('下載的檔案不是正確的 Windows 執行檔，已取消更新。', 502)
                if hasher.hexdigest().lower() != expected_sha256.lower():
                    raise LibraryError('新版檔案檢查碼不符合，可能下載出錯，已取消更新。', 502)
                downloaded = True

        if not downloaded and schannel_fetch is not None:
            try:
                with download_path.open('wb'):
                    pass
            except OSError as error:
                raise LibraryError(
                    '沒有權限寫入程式資料夾（請不要放在 Program Files），請打開下載頁手動更新。',
                    409,
                ) from error
            try:
                result = schannel_fetch(
                    url,
                    method='GET',
                    mode='download',
                    timeout=60,
                    max_bytes=max_bytes,
                    follow_redirects=True,
                    out_path=download_path,
                )
            except LibraryError:
                raise
            except _SchannelFetchError as error:
                if error.kind == 'too_large':
                    raise LibraryError('下載的新版檔案太大，已取消更新。', 502) from error
                if _is_http_404(error):
                    raise LibraryError(
                        '新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。',
                        502,
                    ) from error
                errors.append(error)
            except Exception as error:
                errors.append(error)
            else:
                final_url = result.get('final_url') or ''
                if final_url and not _is_trusted_download_url(final_url):
                    raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
                expected_length = result.get('content_length')
                if expected_length is not None and (
                    expected_length < min_bytes or expected_length > max_bytes
                ):
                    raise LibraryError('下載的新版檔案大小不正常，已取消更新。', 502)
                _verify_downloaded_exe(
                    download_path,
                    expected_sha256,
                    expected_length=expected_length,
                    min_bytes=min_bytes,
                    max_bytes=max_bytes,
                )
                downloaded = True

        if not downloaded:
            raise LibraryError(_format_network_error(errors, context='exe'), 502) from errors[-1]
    except BaseException:
        try:
            download_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _relaunch_args(port: int, database_path: Path | None) -> tuple[list[str], list[str]]:
    extra: list[str] = []
    if database_path is not None:
        resolved_db = Path(database_path).resolve()
        if resolved_db != default_database().resolve():
            extra = ['--database', str(resolved_db)]
    primary = [*extra, '--port', str(port), '--no-browser']
    fallback = list(extra)
    if os.environ.get('DANCE_UPD_HEADLESS_TEST') == '1':
        fallback.append('--no-browser')
    return primary, fallback


def _clean_updater_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(('_PYI_', '_MEIPASS'))
    }
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass and 'PATH' in env:
        meipass_norm = os.path.normcase(os.path.normpath(meipass))
        env['PATH'] = os.pathsep.join(
            entry for entry in env['PATH'].split(os.pathsep)
            if os.path.normcase(os.path.normpath(entry)) != meipass_norm
        )
    return env


def _spawn_updater(
    exe_path: Path,
    new_path: Path,
    *,
    port: int,
    database_path: Path | None = None,
    wait_pids: list[int] | None = None,
    parent_pid: int | None = None,
    relaunch_args: list[str] | None = None,
    fallback_args: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen:
    exe_path = Path(exe_path).resolve()
    new_path = Path(new_path).resolve()
    old_path = exe_path.with_name(exe_path.name + '.old')
    if relaunch_args is None or fallback_args is None:
        default_primary, default_fallback = _relaunch_args(port, database_path)
        if relaunch_args is None:
            relaunch_args = default_primary
        if fallback_args is None:
            fallback_args = default_fallback
    pids = [os.getpid()] if wait_pids is None else list(wait_pids)
    ppid = os.getppid() if parent_pid is None else parent_pid

    powershell = _powershell_exe()
    encoded = base64.b64encode(UPDATER_SCRIPT.encode('utf-16-le')).decode('ascii')
    env = _clean_updater_env()
    env.update(
        {
            'DANCE_UPD_TARGET': str(exe_path),
            'DANCE_UPD_NEW': str(new_path),
            'DANCE_UPD_OLD': str(old_path),
            'DANCE_UPD_WORKDIR': str(exe_path.parent),
            'DANCE_UPD_WAIT_PIDS': ','.join(str(int(pid)) for pid in pids),
            'DANCE_UPD_PARENT_PID': str(int(ppid)) if ppid else '',
            'DANCE_UPD_ARGS': subprocess.list2cmdline(relaunch_args) if relaunch_args else '',
            'DANCE_UPD_FALLBACK_ARGS': subprocess.list2cmdline(fallback_args) if fallback_args else '',
        }
    )
    if extra_env:
        env.update(extra_env)

    flags = (
        getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    )
    try:
        return subprocess.Popen(
            [str(powershell), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            env=env,
            creationflags=flags,
        )
    except OSError as error:
        raise LibraryError('無法啟動更新程式，請打開下載頁手動更新。', 500) from error


def _schedule_shutdown(server, delay: float = 0.3) -> None:
    timer = threading.Timer(delay, server.shutdown)
    timer.daemon = True
    timer.start()


def _quiesce_game_sync(game) -> bool:
    """Stop GameSync only if idle; return True if a running thread was stopped."""
    if game is None:
        return False
    run_lock = getattr(game, '_run_lock', None)
    thread = getattr(game, '_thread', None)
    had_thread = thread is not None and thread.is_alive()
    if run_lock is not None:
        if not run_lock.acquire(blocking=False):
            raise LibraryError('正在存成績或整理資料庫，請等幾秒鐘再按一次。', 409)
        try:
            stop_event = getattr(game, '_stop', None)
            wake_event = getattr(game, '_wake', None)
            if stop_event is not None:
                stop_event.set()
            if wake_event is not None:
                wake_event.set()
        finally:
            run_lock.release()
    if hasattr(game, 'close'):
        game.close(wait=2)
    return had_thread


def _resume_game_sync(game) -> None:
    if game is None:
        return
    stop_event = getattr(game, '_stop', None)
    if stop_event is not None:
        stop_event.clear()
    if hasattr(game, '_thread'):
        game._thread = None
    if hasattr(game, 'start'):
        game.start()


def apply_update(
    server,
    *,
    current: str = __version__,
    opener=None,
    exe_path: Path | None = None,
    spawner=_spawn_updater,
    shutdown_scheduler=_schedule_shutdown,
    min_bytes: int = MIN_EXE_BYTES,
    max_bytes: int = MAX_EXE_BYTES,
    schannel_fetch=None,
) -> dict:
    """Download, verify, stage, spawn detached Windows updater, and shut down cleanly."""
    if not can_self_update():
        raise LibraryError('目前不是用 DanceScore.exe 開啟，請打開下載頁手動更新。', 409)
    if getattr(server, '_update_restarting', False):
        raise LibraryError('正在重開成新版，請等一下。', 409)
    if not _update_lock.acquire(blocking=False):
        raise LibraryError('正在下載更新中，請等一下。', 409)
    try:
        if getattr(server, '_update_restarting', False):
            raise LibraryError('正在重開成新版，請等一下。', 409)
        service = server.service
        if not service.write_lock.acquire(blocking=False):
            raise LibraryError('正在存成績或整理資料庫，請等幾秒鐘再按一次。', 409)
        service.write_lock.release()

        download_opener = _trusted_open if opener is None else opener
        effective_schannel = _default_schannel_fetch(opener, schannel_fetch)
        data, parsed, latest_str, fallback_tag = _resolve_latest_release(
            opener=opener,
            schannel_fetch=effective_schannel,
        )
        current_parsed = _parse(current)
        if current_parsed is None or not (parsed > current_parsed):
            raise LibraryError('目前已經是最新版，不需要更新。', 409)

        if data is not None:
            assets = data.get('assets')
            if not isinstance(assets, list):
                raise LibraryError(
                    '新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。',
                    502,
                )
            by_name = {
                item.get('name'): item.get('browser_download_url')
                for item in assets
                if isinstance(item, dict)
                and item.get('name') in (EXE_ASSET_NAME, SHA256_ASSET_NAME)
                and isinstance(item.get('browser_download_url'), str)
            }
            exe_url = by_name.get(EXE_ASSET_NAME)
            sha_url = by_name.get(SHA256_ASSET_NAME)
            if not exe_url or not sha_url:
                raise LibraryError(
                    '新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。',
                    502,
                )
            if not _is_trusted_download_url(exe_url) or not _is_trusted_download_url(sha_url):
                raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
        elif fallback_tag is not None:
            exe_url, sha_url = _release_asset_urls_for_tag(fallback_tag)
        else:
            raise LibraryError(
                '新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。',
                502,
            )

        target_exe = _current_exe() if exe_path is None else Path(exe_path).resolve()
        download_path = target_exe.with_name(target_exe.name + '.download')
        new_path = target_exe.with_name(target_exe.name + '.new')

        expected_sha256 = _download_sha256(
            sha_url,
            download_opener,
            schannel_fetch=effective_schannel,
        )
        _download_and_verify_exe(
            exe_url,
            expected_sha256,
            download_path,
            download_opener,
            min_bytes=min_bytes,
            max_bytes=max_bytes,
            schannel_fetch=effective_schannel,
        )

        if not service.write_lock.acquire(blocking=False):
            try:
                download_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise LibraryError('正在存成績或整理資料庫，請等幾秒鐘再按一次。', 409)

        stopped_game = False
        game = getattr(server, 'game', None)
        try:
            stopped_game = _quiesce_game_sync(game)
            try:
                os.replace(download_path, new_path)
            except OSError as error:
                raise LibraryError(
                    '沒有權限寫入程式資料夾，請打開下載頁手動更新。',
                    409,
                ) from error
            spawner(
                target_exe,
                new_path,
                port=server.server_port,
                database_path=service.path,
            )
            server._update_restarting = True
        except BaseException:
            for leftover in (download_path, new_path):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass
            if stopped_game:
                _resume_game_sync(game)
            raise
        finally:
            service.write_lock.release()

        shutdown_scheduler(server)
        return {
            'status': 'restarting',
            'current': current,
            'latest': latest_str,
            'releases_url': RELEASES_URL,
        }
    finally:
        _update_lock.release()
