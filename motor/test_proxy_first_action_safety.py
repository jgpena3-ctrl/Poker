"""Tests de seguridad para el proxy first_action (HU-READY-9B)."""
from motor.asistente_live import _strict_preflop_range_query


def _hand(acts):
    return {'streets': {'preflop': {'actions': acts}}}


def test_proxy_two_decisions_resolves():
    h = _hand([
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'BB', 'action': 'c', 'amount': 2.5},
        {'pos': 'UTG', 'action': 'r', 'amount': 8.0},
        {'pos': 'BB', 'action': 'c', 'amount': 8.0},
    ])
    q = _strict_preflop_range_query(h, 'BB')
    assert q['status'] == 'resolved'
    assert q['range_provenance'] == 'proxy:first_action'
    assert q['multiple_decisions_ignored'] is True
    assert q['voluntary_decisions_count'] == 2
    assert q['first_action_used'] is not None
    assert q['proxy_reason'] is not None


def test_proxy_three_decisions_abstains():
    h = _hand([
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'BB', 'action': 'c', 'amount': 2.5},
        {'pos': 'UTG', 'action': 'r', 'amount': 8.0},
        {'pos': 'BB', 'action': 'c', 'amount': 8.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 20.0},
        {'pos': 'BB', 'action': 'c', 'amount': 20.0},
    ])
    q = _strict_preflop_range_query(h, 'BB')
    assert q['status'] == 'unresolved'
    assert q['reason'] == 'multiple_preflop_decisions_unmodeled'


def test_proxy_allin_intermediate_abstains():
    h = _hand([
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'BB', 'action': 'c', 'amount': 2.5,
         'metadata': {'all_in': True, 'stack': 2.5}},
        {'pos': 'UTG', 'action': 'r', 'amount': 8.0},
        {'pos': 'BB', 'action': 'c', 'amount': 8.0},
    ])
    q = _strict_preflop_range_query(h, 'BB')
    assert q['status'] == 'unresolved'
    assert q['reason'] == 'multiple_preflop_decisions_unsafe'


def test_proxy_unresolved_second_abstains():
    h = _hand([
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'BB', 'action': 'c', 'amount': 2.5},
        {'pos': 'UTG', 'action': 'r', 'amount': 8.0},
        {'pos': 'BB', 'action': 'c'},  # missing amount -> unresolved
    ])
    q = _strict_preflop_range_query(h, 'BB')
    assert q['status'] == 'unresolved'


def test_single_decision_not_proxy():
    h = _hand([
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
    ])
    q = _strict_preflop_range_query(h, 'UTG')
    assert q['status'] == 'resolved'
    assert q['range_provenance'] == 'exact'
    assert q['multiple_decisions_ignored'] is False


def test_proxy_metadata_in_query():
    h = _hand([
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'BB', 'action': 'c', 'amount': 2.5},
        {'pos': 'UTG', 'action': 'r', 'amount': 8.0},
        {'pos': 'BB', 'action': 'c', 'amount': 8.0},
    ])
    q = _strict_preflop_range_query(h, 'BB')
    assert q['first_action_used'] is not None
    assert q['proxy_reason'] is not None
    assert q['voluntary_decisions_count'] == 2


def test_proxy_metadata_propagates_to_range_state():
    import motor.asistente_live as m
    from types import SimpleNamespace
    hand = {'streets': {'preflop': {'actions': [
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'BB', 'action': 'c', 'amount': 2.5},
        {'pos': 'UTG', 'action': 'r', 'amount': 8.0},
        {'pos': 'BB', 'action': 'c', 'amount': 8.0},
    ]}}}
    models = m.build_models(verbose=False)
    asis = m.Asistente(models=models, hero_name='Jarduan', verbose=False)
    asis.rec = SimpleNamespace(hand=hand)
    rs, info = asis._initial_range_for_villain('TIBURON', 'BB')
    assert rs is not None
    assert 'proxy:first_action' in rs.source
    prior = info['prior']
    assert prior['range_provenance'] == 'proxy:first_action'
    assert prior['multiple_decisions_ignored'] is True
    assert prior['voluntary_decisions_count'] == 2
    assert prior['first_action_used'] is not None
    assert prior['proxy_reason'] is not None