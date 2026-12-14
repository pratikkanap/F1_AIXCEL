import functools
import threading
import time

_cache_store = {}
_store_lock = threading.Lock()
_key_locks = {}
DEFAULT_TTL = 3600


def _get_key_lock(key):
    with _store_lock:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


def ttl_cache(ttl=DEFAULT_TTL):
    """Thread-safe in-memory cache decorator with expiry and singleflight per-key locking."""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            key = (func.__name__, args, tuple(sorted(kwargs.items())))
            now = time.time()

            with _store_lock:
                entry = _cache_store.get(key)
                if entry is not None and now < entry[1]:
                    return entry[0]

            key_lock = _get_key_lock(key)
            with key_lock:
                now = time.time()
                with _store_lock:
                    entry = _cache_store.get(key)
                    if entry is not None and now < entry[1]:
                        return entry[0]

                result = func(*args, **kwargs)
                with _store_lock:
                    _cache_store[key] = (result, time.time() + ttl)
                return result
        return wrapper
    return decorator


def clear_cache():
    """Manually clear all cached responses (useful during development/testing)."""
    with _store_lock:
        _cache_store.clear()