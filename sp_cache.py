"""Thread-safe TTL cache with LRU eviction."""
import copy
import threading
import time
from collections import OrderedDict


class TTLCache(object):
    def __init__(self, ttl_seconds, negative_ttl_seconds, max_items):
        self.ttl_seconds = ttl_seconds
        self.negative_ttl_seconds = negative_ttl_seconds
        self.max_items = max_items
        self._lock = threading.Lock()
        self._data = OrderedDict()
        self.hits = 0
        self.misses = 0

    def _purge_locked(self):
        now = time.time()
        for key in [k for k, (expires, _) in self._data.items() if expires <= now]:
            self._data.pop(key, None)
        while len(self._data) > self.max_items:
            self._data.popitem(last=False)

    def get(self, key):
        with self._lock:
            entry = self._data.get(key)
            if not entry or entry[0] <= time.time():
                self._data.pop(key, None)
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return copy.deepcopy(entry[1])

    def set(self, key, value, negative=False):
        ttl = self.negative_ttl_seconds if negative else self.ttl_seconds
        with self._lock:
            self._data[key] = (time.time() + ttl, copy.deepcopy(value))
            self._data.move_to_end(key)
            self._purge_locked()

    def snapshot(self):
        with self._lock:
            self._purge_locked()
            return {
                "ttl_seconds": self.ttl_seconds,
                "negative_ttl_seconds": self.negative_ttl_seconds,
                "max_items": self.max_items,
                "size": len(self._data),
                "hits": self.hits,
                "misses": self.misses,
            }
