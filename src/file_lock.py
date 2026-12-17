"""Zero-dependency cross-platform file locking and atomic JSON persistence."""

from contextlib import contextmanager
import json
import os
import threading
import time

_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS = {}


def _get_thread_lock(norm_path):
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(norm_path)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_LOCKS[norm_path] = lock
        return lock


@contextmanager
def file_lock(path, timeout=5.0, stale_after=30.0):
    """
    Acquire an in-process thread lock and an inter-process lock file (`<path>.lock`).

    Uses atomic `O_CREAT | O_EXCL` file creation with stale-lock recovery so
    concurrent GUI and CLI processes cannot corrupt shared JSON files.
    """
    norm_path = os.path.normcase(os.path.abspath(path))
    parent = os.path.dirname(norm_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    lock_path = norm_path + ".lock"
    tlock = _get_thread_lock(norm_path)

    with tlock:
        acquired = False
        deadline = time.monotonic() + timeout
        while True:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, f"{os.getpid()}".encode("ascii"))
                finally:
                    os.close(fd)
                acquired = True
                break
            except FileExistsError:
                # Reclaim lock left behind by a crashed process.
                try:
                    age = time.time() - os.path.getmtime(lock_path)
                    if age > stale_after:
                        os.remove(lock_path)
                        continue
                except OSError:
                    pass

                if time.monotonic() >= deadline:
                    # Proceed without crashing scheduled runs if lock timed out.
                    break
                time.sleep(0.05)
            except OSError:
                break

        try:
            yield acquired
        finally:
            if acquired:
                try:
                    os.remove(lock_path)
                except OSError:
                    pass


def atomic_write_json(path, data, indent=4, retries=4):
    """
    Atomically write JSON via a PID/thread-unique temp file and `os.replace`.

    Retries briefly on transient Windows PermissionError/OSError (e.g. Defender
    or Windows Search indexer briefly holding the target file).
    """
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    temp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    last_err = None

    try:
        for attempt in range(retries):
            try:
                with open(temp_path, "w", encoding="utf-8") as file:
                    json.dump(data, file, indent=indent)
                os.replace(temp_path, path)
                return
            except PermissionError as e:
                last_err = e
                time.sleep(0.15 * (attempt + 1))
            except OSError as e:
                last_err = e
                time.sleep(0.1)
        raise last_err if last_err else OSError(f"Could not write {path}")
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def update_json_locked(path, updater, default=None, logger=None):
    """
    Read-modify-write a JSON file under `file_lock` using atomic replacement.

    Args:
        path (str): Target JSON file path.
        updater (callable): Function taking the loaded dict and mutating or
            returning the updated dict.
        default (dict | None): Fallback dict if the file is missing/corrupt.
        logger (callable | None): Optional logger callback.
    """
    with file_lock(path):
        data = dict(default) if isinstance(default, dict) else {}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as file:
                    loaded = json.load(file)
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                if logger:
                    logger(f"[ERROR] Failed to read JSON file: {path}")

        updated = updater(data)
        if isinstance(updated, dict):
            data = updated

        atomic_write_json(path, data)
        return data
