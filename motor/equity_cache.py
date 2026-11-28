"""In-memory, bounded LRU cache for multiway equity calculations.

The cache is purely an optimization: it never changes the calculation, never
persists to disk, and can be disabled. Keys include the full distribution of
every opponent and blocker, so no probabilistically distinct calculation is
reused.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import Any, Optional, Tuple


class EquityCache:
    def __init__(self, max_size: int = 256):
        if isinstance(max_size, bool) or not isinstance(max_size, int) or max_size < 1:
            raise ValueError('max_size debe ser entero positivo')
        self.max_size = max_size
        self._store: OrderedDict = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    _VERSION = 'equity_cache_v1'

    def _key(self, hero_hand, board, opponents, dead_cards, dead_ranges,
             dead_cards_complete, model_limitations, exact, samples, seed,
             max_exact_work, max_proposals=None) -> Tuple:
        def arr_hash(arr):
            a = np.asarray(arr)
            return (a.shape, a.dtype.str,
                    hashlib.sha256(a.tobytes()).hexdigest())
        import numpy as np
        hero = tuple(sorted(str(c) for c in hero_hand))
        board_t = tuple(str(c) for c in board)
        opp_keys = tuple(
            (r.identity, arr_hash(r.weights), r.source, r.source_kind)
            for r in opponents)
        dead_t = tuple(str(c) for c in (dead_cards or ()))
        dead_r_keys = tuple(
            (r.identity, arr_hash(r.weights), r.source, r.source_kind)
            for r in (dead_ranges or ()))
        lims = tuple(sorted(str(x) for x in (model_limitations or ())))
        seed_key = None if seed is None else int(seed)
        return (self._VERSION, hero, board_t, opp_keys, dead_t, dead_r_keys,
                bool(dead_cards_complete), lims, bool(exact), int(samples),
                seed_key, int(max_exact_work),
                None if max_proposals is None else int(max_proposals))

    def get(self, key):
        if key in self._store:
            self.hits += 1
            self._store.move_to_end(key)
            return self._store[key]
        self.misses += 1
        return None

    def put(self, key, value):
        if key in self._store:
            self._store[key] = value
            self._store.move_to_end(key)
            return
        if len(self._store) >= self.max_size:
            self._store.popitem(last=False)
            self.evictions += 1
        self._store[key] = value

    def clear(self):
        self._store.clear()

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            'size': len(self._store),
            'max_size': self.max_size,
            'hits': self.hits,
            'misses': self.misses,
            'evictions': self.evictions,
            'hit_rate': (self.hits / total) if total else 0.0,
        }


# Global cache instance (can be disabled).
EQUITY_CACHE_ENABLED = True
EQUITY_CACHE_MAX_SIZE = 256
_global_cache: Optional[EquityCache] = None


def get_global_cache() -> EquityCache:
    global _global_cache
    if _global_cache is None:
        _global_cache = EquityCache(EQUITY_CACHE_MAX_SIZE)
    return _global_cache


def disable_cache():
    global EQUITY_CACHE_ENABLED
    EQUITY_CACHE_ENABLED = False


def enable_cache():
    global EQUITY_CACHE_ENABLED
    EQUITY_CACHE_ENABLED = True


def clear_cache():
    get_global_cache().clear()
    get_global_cache().hits = 0
    get_global_cache().misses = 0
    get_global_cache().evictions = 0
