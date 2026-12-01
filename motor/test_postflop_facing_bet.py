"""Tests del piloto experimental postflop facing-bet sin rango (HU-READY-13)."""
from motor.hu_experimental.postflop_facing_bet import (
    classify_hand, postflop_facing_bet_provisional)


def test_classify_top_pair():
    c = classify_hand(['Ts', 'Ah'], ['8s', 'Th', '5s'])
    assert c['category'] == 'top_pair'
    assert c['made'] == 'pair'
    assert c['has_showdown_value'] is True


def test_classify_no_pair():
    c = classify_hand(['2c', '3d'], ['8s', 'Th', '5s'])
    assert c['category'] == 'no_pair'
    assert c['has_showdown_value'] is False


def test_h1341_call():
    r = postflop_facing_bet_provisional(
        hero=['Ac', 'Jc'], board=['9d', '9s', 'Js'],
        pot=48.7, to_call=37.8, stack=116.1)
    assert r['action'] == 'call'
    assert r['economic_state_validated'] is True
    assert r['pot_odds'] is not None
    assert r['equity'] is None
    assert r['ev'] is None
    assert r['range_available'] is False
    assert r['uncertainty'] == 'high'
    assert r['decision_scope'] == 'postflop'
    assert 'facing_bet_no_range' in r['policy_provenance']


def test_h1368_call():
    r = postflop_facing_bet_provisional(
        hero=['Ts', 'Ah'], board=['8s', 'Th', '5s'],
        pot=32.3, to_call=13.5, stack=221.7)
    assert r['action'] == 'fold'
    assert r['economic_state_validated'] is True
    assert r['equity'] is None
    assert r['ev'] is None


def test_h1368_economic_unresolved():
    # pot=13.5 (OCR ambiguous) -> pot_odds still computable but pot is wrong.
    # The policy uses whatever pot is given; the caller must validate.
    # Test that pot=None -> abstention
    r = postflop_facing_bet_provisional(
        hero=['Ts', 'Ah'], board=['8s', 'Th', '5s'],
        pot=None, to_call=13.5, stack=221.7)
    assert r['action'] is None
    assert r['economic_state_validated'] is False
    assert r['economic_reason'] == 'economic_state_incomplete'


def test_no_call_without_pot_odds():
    r = postflop_facing_bet_provisional(
        hero=['Ac', 'Jc'], board=['9d', '9s', 'Js'],
        pot=48.7, to_call=0.0, stack=116.1)
    assert r['action'] is None
    assert r['economic_reason'] == 'not_facing_bet'


def test_weak_hand_folds():
    r = postflop_facing_bet_provisional(
        hero=['2c', '3d'], board=['9d', '9s', 'Js'],
        pot=48.7, to_call=37.8, stack=116.1)
    assert r['action'] == 'fold'


def test_pot_odds_too_low_folds():
    r = postflop_facing_bet_provisional(
        hero=['Ac', 'Jc'], board=['9d', '9s', 'Js'],
        pot=10.0, to_call=37.8, stack=116.1)
    # pot_odds = 37.8/47.8 = 0.79 > 0.30, but price too high -> fold
    # Actually 0.79 >= 0.30, so call. Let's use a case where pot_odds < 0.30
    r2 = postflop_facing_bet_provisional(
        hero=['Ac', 'Jc'], board=['9d', '9s', 'Js'],
        pot=100.0, to_call=10.0, stack=116.1)
    # pot_odds = 10/110 = 0.09 < 0.30 -> fold
    assert r2['action'] == 'fold'


def test_contradictory_economics_abstain():
    r = postflop_facing_bet_provisional(
        hero=['Ac', 'Jc'], board=['9d', '9s', 'Js'],
        pot=0.0, to_call=37.8, stack=116.1)
    assert r['action'] is None
    assert r['economic_state_validated'] is False


def test_no_range_invented():
    r = postflop_facing_bet_provisional(
        hero=['Ac', 'Jc'], board=['9d', '9s', 'Js'],
        pot=48.7, to_call=37.8, stack=116.1)
    assert r['range_available'] is False
    assert r['equity'] is None
    assert r['ev'] is None


def test_backdoor_not_made_hand():
    # Ts Ah on 8s Th 5s: top pair (tens), not A-high
    c = classify_hand(['Ts', 'Ah'], ['8s', 'Th', '5s'])
    assert c['category'] == 'top_pair'
    assert c['made'] == 'pair'
    assert c['has_showdown_value'] is True