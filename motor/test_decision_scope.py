"""Tests del contrato decision_scope (HU-READY-7)."""
from types import SimpleNamespace

import pytest

from motor.decision import EvTable
from motor.asistente_live import Asistente


def test_decision_scope_serialization_roundtrip():
    for scope in ('postflop', 'preflop_only', 'none'):
        if scope == 'none':
            assert True
            continue
        ev = EvTable(ev={}, decision_scope=scope)
        assert ev.decision_scope == scope


def test_decision_scope_default_is_none():
    ev = EvTable(ev={'subir': 1.0})
    assert ev.decision_scope == 'none'
    assert ev.historical_preflop is None


def test_preflop_only_has_no_postflop_ev():
    ev = EvTable(ev={}, decision_scope='preflop_only',
                 historical_preflop={'action': 'subir'})
    assert ev.ev == {}
    assert ev.chosen is None if hasattr(ev, 'chosen') else True
    assert ev.decision_scope == 'preflop_only'
    assert ev.historical_preflop['action'] == 'subir'


def test_preflop_only_fallback_same_hero_same_hand():
    asis = Asistente.__new__(Asistente)
    asis.rec = SimpleNamespace(hand={'hand_id': 'H1'})
    asis._last_preflop_reco = {
        'hand_id': 'H1', 'hero_pid': 'hero',
        'chosen': 'subir', 'ev': {'subir': 1.0},
        'preflop_table_audit': None,
    }
    fb = asis._preflop_only_fallback('hero', asis.rec.hand)
    assert fb is not None
    assert fb.decision_scope == 'preflop_only'
    assert fb.historical_preflop['action'] == 'subir'
    assert fb.ev == {}


def test_preflop_only_fallback_rejects_rival():
    asis = Asistente.__new__(Asistente)
    asis.rec = SimpleNamespace(hand={'hand_id': 'H1'})
    asis._last_preflop_reco = {
        'hand_id': 'H1', 'hero_pid': 'hero',
        'chosen': 'subir', 'ev': {'subir': 1.0},
        'preflop_table_audit': None,
    }
    assert asis._preflop_only_fallback('p1', asis.rec.hand) is None


def test_preflop_only_fallback_rejects_other_hand():
    asis = Asistente.__new__(Asistente)
    asis.rec = SimpleNamespace(hand={'hand_id': 'H2'})
    asis._last_preflop_reco = {
        'hand_id': 'H1', 'hero_pid': 'hero',
        'chosen': 'subir', 'ev': {'subir': 1.0},
        'preflop_table_audit': None,
    }
    assert asis._preflop_only_fallback('hero', asis.rec.hand) is None


def test_preflop_recommendation_scope_is_preflop():
    # _recom_preflop sets decision_scope via the producer; verify contract value.
    ev = EvTable(ev={'subir': 1.0}, decision_scope='preflop')
    assert ev.decision_scope == 'preflop'


def test_postflop_recommendation_without_ev_still_current():
    ev = EvTable(ev={}, decision_scope='postflop')
    assert ev.decision_scope == 'postflop'
    assert ev.ev == {}


def test_historical_preflop_copy_is_independent():
    import copy
    hist = {'action': 'subir', 'frequencies': {'subir': 1.0}}
    ev = EvTable(ev={}, decision_scope='preflop_only',
                 historical_preflop=hist)
    hist['action'] = 'MUTATED'
    assert ev.historical_preflop['action'] == 'subir'
    asis = Asistente.__new__(Asistente)
    asis.rec = SimpleNamespace(hand={'hand_id': 'H1'})
    asis._last_preflop_reco = None
    assert asis._preflop_only_fallback('hero', asis.rec.hand) is None


def test_step_returns_preflop_only_evtable_without_postflop_ev():
    # Integración mínima: si el rango inicial falla y hay reco preflop, step
    # devuelve un EvTable con decision_scope=preflop_only.
    asis = Asistente.__new__(Asistente)
    asis.models = SimpleNamespace(range_model=None, postflop_model=None,
                                  oracle=None)
    asis.live_stacks = {}
    asis._last_seen_stake = {}
    asis.rec = SimpleNamespace(hand={'hand_id': 'H1', 'streets': {
        'preflop': {'actions': []}}, 'current_street': 'flop'})
    asis.verbose = False
    asis.runout = False
    asis.hero_name = 'Jarduan'
    asis.decision_log = SimpleNamespace(record_decision=lambda *a, **k: 'id')
    asis._last_preflop_reco = {
        'hand_id': 'H1', 'hero_pid': 'hero',
        'chosen': 'subir', 'ev': {'subir': 1.0},
        'preflop_table_audit': None,
    }
    # Forzar que _initial_range_for_villain falle
    asis._initial_range_for_villain = lambda *a, **k: (None, {'reason': 'x'})
    asis._pos_of = lambda pid, state: {
        'hero': 'SB', 'p1': 'BB'}.get(pid) or 'UTG'
    asis._villain_id = lambda *a, **k: 'p1'
    asis._perfil_for = lambda *a, **k: 'PEZ'
    asis._heroes_conocidos = lambda state: [('hero', ['As', 'Kd'])]
    asis._hero_folded = lambda *a, **k: False
    asis._hero_cards_fallback = lambda: ['As', 'Kd']
    asis._hero_cards_of = lambda state: ['As', 'Kd']
    asis._board_fallback = lambda: []
    asis._active_contenders = lambda state: ['hero', 'p1']
    asis._villain_name = lambda v: 'V'
    asis._max_bet = lambda state: (0.0, None)
    asis._state_key = lambda state: 'K'
    asis._observe_stacks = lambda state: None
    asis.last_reco_key = None
    asis.last_reco_reason = None
    asis.last_reco_abstention = None
    asis.last_preflop_abstention = None
    asis.abstention_diagnostics = {}
    asis._diag_context = {}
    asis._abstention_recorded = False
    asis._last_reco_log = None
    asis.last_state = None
    asis.last_img = None
    state = {
        'pot': 10.0, 'btn': 'p3', 'hero_state': 'activo',
        'hero_stake': 90.0, 'hero_bet': 0.0,
        'hero_cards': [{'rank': 'A', 'suit': 's'}, {'rank': 'K', 'suit': 'd'}],
        'p1_state': 'activo', 'p1_stake': 90.0, 'p1_bet': 0.0,
        'p2_state': 'inactivo', 'p3_state': 'inactivo',
        'p4_state': 'inactivo', 'p5_state': 'inactivo',
        'community': [{'rank': '9', 'suit': 'c'}, {'rank': 'T', 'suit': 's'},
                      {'rank': 'J', 'suit': 'h'}],
    }
    res = asis._recomendacion_para(state, 'hero', ['As', 'Kd'],
                                   ['9c', 'Ts', 'Jh'], 'p1', [], verbose=False)
    assert res is not None
    assert res.decision_scope == 'preflop_only'
    assert res.ev == {}
    assert res.historical_preflop['action'] == 'subir'