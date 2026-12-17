"""Disk + memory cache for slow plate-file parsing, keyed on file path, mtime and size.

Workbooks with charts take about 0.7 s each to open, and the sample library opens every file on
every request. A cached result stays valid until the file changes. Bump CACHE_VERSION when
parser logic changes so older cached results are ignored.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import os
import pickle
import threading
from pathlib import Path

from coacervation_storage import DATA_DIR

CACHE_VERSION = "1"
CACHE_DIR = DATA_DIR / ".parse_cache"
_memory: dict[str, object] = {}
_lock = threading.Lock()


def _key(kind, path, stat, args, kwargs):
    raw = repr((CACHE_VERSION, kind, str(Path(path).resolve()), stat.st_mtime_ns, stat.st_size, args,
                sorted(kwargs.items())))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _read(key):
    file = CACHE_DIR / f"{key}.pkl"
    try:
        return True, pickle.loads(file.read_bytes())
    except Exception:  # noqa: BLE001 - missing or unreadable cache entries are simply recomputed
        return False, None


def _write(key, value):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        temporary = CACHE_DIR / f"{key}.{os.getpid()}.{threading.get_ident()}.tmp"
        temporary.write_bytes(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL))
        os.replace(temporary, CACHE_DIR / f"{key}.pkl")
    except Exception:  # noqa: BLE001 - failing to cache must never break parsing
        pass


def file_cache(kind):
    """Cache a function whose first argument is a file path and whose result depends only on that file."""

    def decorator(function):
        @functools.wraps(function)
        def wrapper(path, *args, **kwargs):
            try:
                stat = os.stat(path)
            except OSError:
                return function(path, *args, **kwargs)
            key = _key(kind, path, stat, args, kwargs)
            with _lock:
                found = key in _memory
                value = _memory.get(key)
            if not found:
                found, value = _read(key)
                if not found:
                    value = function(path, *args, **kwargs)
                    _write(key, value)
                with _lock:
                    _memory[key] = value
            return copy.deepcopy(value)

        return wrapper

    return decorator
