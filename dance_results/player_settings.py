"""Shared last-used local player name; runtime JSON, never catalog metadata."""
import json
import os
from pathlib import Path
import tempfile
import threading

from .library_service import LibraryError

DEFAULT_PLAYER_NAME = 'TC'


class PlayerSettings:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def get(self):
        with self.lock:
            try:
                data = json.loads(self.path.read_text(encoding='utf8'))
                if not isinstance(data, dict):
                    return DEFAULT_PLAYER_NAME
                name = data['player_name']
            except (OSError, ValueError, KeyError, TypeError):
                return DEFAULT_PLAYER_NAME
            if not isinstance(name, str):
                return DEFAULT_PLAYER_NAME
            stripped = name.strip()
            if not stripped or len(stripped) > 64:
                return DEFAULT_PLAYER_NAME
            return stripped

    def set(self, name):
        if not isinstance(name, str) or not name.strip() or len(name) > 64:
            raise LibraryError('本人暱稱須為 1–64 字。')
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf8',
                    dir=self.path.parent, prefix='player-settings-', suffix='.tmp', delete=False) as temporary:
                json.dump(dict(player_name=name.strip()), temporary, ensure_ascii=False, indent=2)
            try:
                os.replace(temporary.name, self.path)
            finally:
                Path(temporary.name).unlink(missing_ok=True)
        return self.get()
