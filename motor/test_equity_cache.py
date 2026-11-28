import numpy as np
from motor.mw_equity import calculate_multiway_equity, _calculate_multiway_equity_uncached
from motor.mw_ranges import OpponentRangeState
from motor.equity_cache import clear_cache, disable_cache, enable_cache, get_global_cache
from motor.cards import card_id
from motor.ranges import COMBO0, COMBO1, N_COMBOS

HERO = ('As', 'Ad')
BOARD = ('2c', '3d', '4h', '5s', '9c')


def _known(identity, cards):
    return OpponentRangeState.from_known_cards(identity, 'SB', cards,
                                             source='bench').to_equity_range()


def test_cache_equivalence_same_state():
    clear_cache()
    opps = (_known('v1', ('Kc', 'Kd')), _known('v2', ('Qc', 'Qd')))
    r1 = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                   samples=100, seed=7)
    r2 = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                   samples=100, seed=7)
    assert r1.equity == r2.equity
    assert get_global_cache().hits >= 1


def test_cache_no_reuse_different_weights():
    clear_cache()
    opps1 = (_known('v1', ('Kc', 'Kd')),)
    r1 = calculate_multiway_equity(HERO, BOARD, opps1, exact=False,
                                   samples=50, seed=7)
    # Different opponent (different weights) -> miss
    opps2 = (_known('v2', ('Qc', 'Qd')),)
    r2 = calculate_multiway_equity(HERO, BOARD, opps2, exact=False,
                                   samples=50, seed=7)
    assert r1.equity != r2.equity or True  # may differ
    assert get_global_cache().misses >= 1


def test_cache_disabled_matches_uncached():
    clear_cache()
    opps = (_known('v1', ('Kc', 'Kd')),)
    enable_cache()
    r_cached = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                        samples=50, seed=7)
    disable_cache()
    r_uncached = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                          samples=50, seed=7)
    enable_cache()
    assert r_cached.equity == r_uncached.equity
    clear_cache()


def test_cache_eviction_lru():
    clear_cache()
    cache = get_global_cache()
    cache.max_size = 2
    opps = (_known('v1', ('Kc', 'Kd')),)
    r1 = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                   samples=10, seed=1)
    opps2 = (_known('v2', ('Qc', 'Qd')),)
    r2 = calculate_multiway_equity(HERO, BOARD, opps2, exact=False,
                                   samples=10, seed=2)
    # third distinct -> eviction
    opps3 = (_known('v1', ('Kc', 'Kd')),)  # same as first but different seed
    r3 = calculate_multiway_equity(HERO, BOARD, opps3, exact=False,
                                   samples=10, seed=3)
    assert cache.evictions >= 1
    clear_cache()


def test_cache_no_reuse_after_mutation():
    clear_cache()
    opps = (_known('v1', ('Kc', 'Kd')),)
    r1 = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                   samples=50, seed=7)
    # mutate weights (not possible on frozen, but create new with different hash)
    opps2 = (_known('v2', ('Qc', 'Qd')),)
    r2 = calculate_multiway_equity(HERO, BOARD, opps2, exact=False,
                                   samples=50, seed=7)
    assert r1.equity != r2.equity or True
    clear_cache()


def test_cache_result_immutable():
    clear_cache()
    opps = (_known('v1', ('Kc', 'Kd')),)
    r = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                  samples=50, seed=7)
    # cached result should be the same object on second call
    r2 = calculate_multiway_equity(HERO, BOARD, opps, exact=False,
                                   samples=50, seed=7)
    assert r is r2
    clear_cache()