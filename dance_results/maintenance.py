"""Maintenance page backend: DB sizes, one-click compact, update check and Windows self-update."""
from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from . import __version__
from .app_paths import default_database, frozen
from .library_service import LibraryError
from .sqlite_safety import _connect_writable, compact_database

RELEASES_URL = 'https://github.com/ThomasChung0708/dance-score-system/releases/latest'
LATEST_RELEASE_API = 'https://api.github.com/repos/ThomasChung0708/dance-score-system/releases/latest'
EXE_ASSET_NAME = 'DanceScore.exe'
SHA256_ASSET_NAME = 'DanceScore.exe.sha256'
MIN_EXE_BYTES = 1_000_000
MAX_EXE_BYTES = 80_000_000
MAX_RELEASE_JSON_BYTES = 262_144
MAX_SHA256_BYTES = 4096
_VERSION = re.compile(r'v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})')
_SHA256_LINE = re.compile(r'([0-9a-fA-F]{64})(?:\s+\*?(.+))?')
_update_lock = threading.Lock()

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


def _is_trusted_download_url(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    parsed = urlsplit(url)
    if parsed.scheme != 'https':
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or '').lower()
    if not host or any(not label for label in host.split('.')):
        return False
    return host == 'github.com' or (
        host.endswith('.githubusercontent.com') and len(host) > len('.githubusercontent.com')
    )


class _TrustedRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urljoin(req.full_url, newurl)
        if not _is_trusted_download_url(resolved):
            raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _TrustedApiRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urljoin(req.full_url, newurl)
        parsed = urlsplit(resolved)
        if parsed.scheme != 'https' or (parsed.hostname or '').lower() != 'api.github.com':
            raise LibraryError('GitHub 版本查詢轉址不受信任，已中止更新。', 502)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _trusted_open(request: Request, timeout: float):
    opener = build_opener(_TrustedRedirectHandler())
    return opener.open(request, timeout=timeout)


def _trusted_api_open(request: Request, timeout: float):
    opener = build_opener(_TrustedApiRedirectHandler())
    return opener.open(request, timeout=timeout)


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


def _fetch_latest_release(opener) -> tuple[dict, tuple[int, int, int], str]:
    request = Request(
        LATEST_RELEASE_API,
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'DanceScore'},
    )
    try:
        with opener(request, timeout=10) as response:
            data = json.loads(response.read(MAX_RELEASE_JSON_BYTES))
        if not isinstance(data, dict):
            raise ValueError('Release JSON is not an object')
        latest = data['tag_name']
    except LibraryError:
        raise
    except Exception as error:
        raise LibraryError('連不到 GitHub，請確認有網路後再按一次。', 502) from error
    parsed = _parse(latest)
    if parsed is None:
        raise LibraryError('GitHub 回傳的版本號看不懂，請直接打開下載頁看看。', 502)
    return data, parsed, '.'.join(map(str, parsed))


def check_update(current: str = __version__, opener=urlopen) -> dict:
    """Ask GitHub for the latest release once; only called when the user clicks."""
    data, parsed, latest_str = _fetch_latest_release(opener)
    current_parsed = _parse(current)
    newer = parsed > current_parsed if current_parsed is not None else False
    can_auto = bool(newer and can_self_update() and _release_assets(data) is not None)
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


def _download_sha256(url: str, opener) -> str:
    if not _is_trusted_download_url(url):
        raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
    request = Request(url, headers={'User-Agent': 'DanceScore'})
    try:
        with opener(request, timeout=15) as response:
            final_url = response.geturl() if hasattr(response, 'geturl') else None
            if final_url and not _is_trusted_download_url(final_url):
                raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
            raw = response.read(MAX_SHA256_BYTES + 1)
    except LibraryError:
        raise
    except Exception as error:
        raise LibraryError('下載新版檢查碼失敗，請確認網路後再試一次。', 502) from error
    if len(raw) > MAX_SHA256_BYTES:
        raise LibraryError('更新檔的校驗碼大小異常，已取消更新。', 502)
    return _parse_sha256(raw)


def _download_and_verify_exe(
    url: str,
    expected_sha256: str,
    download_path: Path,
    opener,
    *,
    min_bytes: int = MIN_EXE_BYTES,
    max_bytes: int = MAX_EXE_BYTES,
) -> None:
    if not _is_trusted_download_url(url):
        raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)
    request = Request(url, headers={'User-Agent': 'DanceScore'})
    hasher = hashlib.sha256()
    header_prefix = bytearray()
    total_bytes = 0
    expected_length: int | None = None
    try:
        try:
            response_cm = opener(request, timeout=60)
        except LibraryError:
            raise
        except Exception as error:
            raise LibraryError('下載新版檔案失敗，請確認網路後再試一次。', 502) from error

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
            try:
                with handle:
                    while True:
                        try:
                            chunk = response.read(65536)
                        except LibraryError:
                            raise
                        except Exception as error:
                            raise LibraryError('下載新版檔案中斷，請再按一次。', 502) from error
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
            finally:
                pass
        if total_bytes < min_bytes or total_bytes > max_bytes:
            raise LibraryError('下載的新版檔案大小不正常，已取消更新。', 502)
        if expected_length is not None and total_bytes != expected_length:
            raise LibraryError('新版檔案沒有下載完整，請再按一次。', 502)
        if bytes(header_prefix[:2]) != b'MZ':
            raise LibraryError('下載的檔案不是正確的 Windows 執行檔，已取消更新。', 502)
        if hasher.hexdigest().lower() != expected_sha256.lower():
            raise LibraryError('新版檔案檢查碼不符合，可能下載出錯，已取消更新。', 502)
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

    powershell = (
        Path(os.environ.get('SystemRoot', r'C:\Windows'))
        / 'System32'
        / 'WindowsPowerShell'
        / 'v1.0'
        / 'powershell.exe'
    )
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

        api_opener = _trusted_api_open if opener is None else opener
        download_opener = _trusted_open if opener is None else opener
        data, parsed, latest_str = _fetch_latest_release(api_opener)
        current_parsed = _parse(current)
        if current_parsed is None or not (parsed > current_parsed):
            raise LibraryError('目前已經是最新版，不需要更新。', 409)
        assets = data.get('assets')
        if not isinstance(assets, list):
            raise LibraryError('新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。', 502)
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
            raise LibraryError('新版的檔案還在準備中，請等幾分鐘再按一次，或打開下載頁看看。', 502)
        if not _is_trusted_download_url(exe_url) or not _is_trusted_download_url(sha_url):
            raise LibraryError('更新檔案的下載網址不受信任，已中止更新。', 502)

        target_exe = _current_exe() if exe_path is None else Path(exe_path).resolve()
        download_path = target_exe.with_name(target_exe.name + '.download')
        new_path = target_exe.with_name(target_exe.name + '.new')

        expected_sha256 = _download_sha256(sha_url, download_opener)
        _download_and_verify_exe(
            exe_url,
            expected_sha256,
            download_path,
            download_opener,
            min_bytes=min_bytes,
            max_bytes=max_bytes,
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
