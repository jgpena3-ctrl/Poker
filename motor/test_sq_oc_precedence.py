"""Tests de regresión para la precedencia SQ_OC vs 3B_FOLD.

Estos casos documentan el conflicto identificado en HU-READY-2: en un nodo
squeeze/over-call (raises_before=1, callers_before>0) la rama específica
SQ_OC debe prevalecer sobre la rama general 3B_FOLD. Mientras el parche
mínimo no se aplique, los casos SQ_OC están marcados como xfail.
"""
from types import SimpleNamespace

import pytest

from motor.asistente_live import Asistente


def _pf_hand(acts):
    return {'streets': {'preflop': {'actions': acts}}}


def _pf_state():
    return {
        'pot': 1.5, 'btn': 'p3',
        'hero_state': 'activo', 'hero_stake': 90.4, 'hero_bet': 0.0,
        'hero_cards': [{'rank': '6', 'suit': 'c'}, {'rank': '4', 'suit': 's'}],
        'p1_state': 'activo', 'p1_stake': 109.5, 'p1_bet': 0.0,
        'p2_state': 'activo', 'p2_stake': 59.5, 'p2_bet': 0.0,
        'p3_state': 'activo', 'p3_stake': 101.5, 'p3_bet': 0.0,
        'p4_state': 'activo', 'p4_stake': 53.2, 'p4_bet': 0.5,
        'p5_state': 'activo', 'p5_stake': 59.0, 'p5_bet': 1.0,
    }


class _NoModels:
    pass


@pytest.fixture
def asis():
    a = Asistente.__new__(Asistente)
    a.models = _NoModels()
    a.live_stacks = {}
    a._last_seen_stake = {}
    a.rec = SimpleNamespace(hand=None)
    a.verbose = False
    a.abstention_diagnostics = {}
    a._diag_context = {}
    a._abstention_recorded = False
    a.last_reco_reason = None
    a.last_preflop_abstention = None
    return a


# ---------------------------------------------------------------------------
# SQ_OC: debe prevalecer sobre 3B_FOLD.
# ---------------------------------------------------------------------------

def test_sq_oc_bb_squeeze_1(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['As', 'Ks'], 'BB', 1.0, 5.5, 1.5,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'subir': 1.0}


def test_sq_oc_bb_overcall_1(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['2c', '2d'], 'BB', 1.0, 5.5, 1.5,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'igualar': 1.0}


def test_sq_oc_bb_fold_0_0(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['8c', '7h'], 'BB', 1.0, 5.5, 1.5,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'retirar': 1.0}


def test_sq_oc_sb_squeeze_1(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'SB', 'action': 'b', 'amount': 0.5},
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['As', 'Ks'], 'SB', 0.5, 5.5, 2.0,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'subir': 1.0}


def test_sq_oc_sb_fold_0(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'SB', 'action': 'b', 'amount': 0.5},
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['8c', '7h'], 'SB', 0.5, 5.5, 2.0,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'retirar': 1.0}


# ---------------------------------------------------------------------------
# 3B_FOLD: nodos que realmente le pertenecen (sin callers).
# ---------------------------------------------------------------------------

def test_3b_fold_bb_vs_open_fold(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['8c', '7h'], 'BB', 1.0, 3.5, 2.5,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'retirar': 1.0}


def test_3b_fold_bb_vs_open_3bet(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['As', 'Ks'], 'BB', 1.0, 3.5, 2.5,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'subir': 1.0}


def test_3b_fold_bb_vs_open_non_binary_abstains(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['4c', '4d'], 'BB', 1.0, 3.5, 2.5,
        'TIBURON', 'x', None, False)
    assert evs is None
    assert asis.last_reco_reason == (
        'preflop_distribution_incomplete:'
        '3B_BB_non_binary_value=0.250')


# ---------------------------------------------------------------------------
# Ninguna rama específica: CO en nodo squeeze se abstiene.
# ---------------------------------------------------------------------------

def test_sq_oc_uncovered_position_abstains(asis):
    # El agresor es UTG (no el propio héroe CO): el nodo squeeze/over-call
    # existe, pero CO no tiene rama específica y debe abstenerse.
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['As', 'Ks'], 'CO', 0.0, 5.5, 2.5,
        'TIBURON', 'x', None, False)
    assert evs is None
    assert asis.last_reco_reason == (
        'preflop_distribution_unavailable:'
        'squeeze_or_overcall_node')


# ---------------------------------------------------------------------------
# La rama específica no debe quedar sobrescrita por la general.
# ---------------------------------------------------------------------------

def test_sq_oc_not_overwritten_by_3b_fold(asis):
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['2c', '2d'], 'BB', 1.0, 5.5, 1.5,
        'TIBURON', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'igualar': 1.0}
    assert asis.last_reco_reason is None
