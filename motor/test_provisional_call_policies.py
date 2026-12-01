"""Tests de auditoría HU-READY-8.1 para políticas provisionales Call_OR_SB y Call_3B."""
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


@pytest.fixture
def asis():
    a = Asistente.__new__(Asistente)
    a.models = SimpleNamespace()
    a.live_stacks = {}
    a._last_seen_stake = {}
    a.rec = SimpleNamespace(hand=None)
    a.verbose = False
    a.abstention_diagnostics = {}
    a._diag_context = {}
    a._abstention_recorded = False
    a.last_reco_reason = None
    a.last_preflop_abstention = None
    a._last_preflop_reco = None
    return a


def _run(asis, hand, hero, hero_pos, pot, to_call, stack, extra=None):
    asis.rec.hand = _pf_hand(hand)
    kw = dict(effective_stack=stack) if stack is not None else {}
    evs = asis._recom_preflop(
        _pf_state(), hero, hero_pos, 0.0, pot, to_call,
        'TIBURON', 'x', None, False, **kw)
    return evs


# --- Call_OR_SB (SB vs open) ---

def test_callor_sb_call_both_thresholds(asis):
    # price = 1/(3+1)=0.25 <=0.40; to_call=1 <= 0.30*10=3
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 3.0}],
               ['As', 'Ks'], 'SB', 3.0, 1.0, 10.0)
    assert evs is not None and evs.ev == {'igualar': 1.0}
    assert evs.decision_scope == 'preflop'
    assert evs.model_evidence['policy'] == 'preflop_policy:provisional:call_or_sb_pot_odds_v2'


def test_callor_sb_fold_pot_odds(asis):
    # price = 5/(5+5)=0.5 >0.40
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 5.0}],
               ['As', 'Ks'], 'SB', 5.0, 5.0, 100.0)
    assert evs is not None and evs.ev == {'retirar': 1.0}


def test_callor_sb_fold_stack(asis):
    # price ok but to_call=5 > 0.30*10=3
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 2.0}],
               ['As', 'Ks'], 'SB', 2.0, 5.0, 10.0)
    assert evs is not None and evs.ev == {'retirar': 1.0}


def test_callor_sb_boundary_pot_odds(asis):
    # price = 0.40 exactly -> call
    # to_call/(pot+to_call)=0.4 -> to_call=0.4*pot+0.4*to_call -> 0.6*to_call=0.4*pot -> to_call=2/3*pot
    # pot=3, to_call=2 -> 2/5=0.4
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 3.0}],
               ['As', 'Ks'], 'SB', 3.0, 2.0, 100.0)
    assert evs is not None and evs.ev == {'igualar': 1.0}


def test_callor_sb_boundary_stack(asis):
    # to_call = 0.30*stack exactly -> call (pot odds also pass)
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 3.0}],
               ['As', 'Ks'], 'SB', 3.0, 2.0, 6.6667)
    assert evs is not None and evs.ev == {'igualar': 1.0}


def test_callor_sb_pot_zero(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 2.0}],
               ['As', 'Ks'], 'SB', 0.0, 2.0, 10.0)
    assert evs is None


def test_callor_sb_stack_zero(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 2.0}],
               ['As', 'Ks'], 'SB', 2.0, 2.0, 0.0)
    assert evs is None


def test_callor_sb_pot_none(asis):
    asis.rec.hand = _pf_hand([{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                             {'pos': 'BTN', 'action': 'r', 'amount': 2.0}])
    evs = asis._recom_preflop(None and _pf_state() or _pf_state(),
                              ['As', 'Ks'], 'SB', 0.0, None, 2.0,
                              'TIBURON', 'x', None, False, effective_stack=10.0)
    # pot None -> _pf_state has pot 1.5; override by passing None not possible via state.
    # Instead test via helper directly:
    res = asis._provisional_call_policy('SB', None, 2.0, 10.0, 'Call_OR_SB', 'BTN')
    assert res is None


def test_callor_sb_stack_none(asis):
    res = asis._provisional_call_policy('SB', 2.0, 2.0, None, 'Call_OR_SB', 'BTN')
    assert res is None


def test_callor_sb_tocall_none(asis):
    res = asis._provisional_call_policy('SB', 2.0, None, 10.0, 'Call_OR_SB', 'BTN')
    assert res is None


def test_callor_sb_tocall_zero_abstains(asis):
    # LIVE-FIX-1 §1: un CALL con to_call=0 es ilegal. La política no puede
    # inventar una igualación aunque el precio sea 0.
    res = asis._provisional_call_policy('SB', 2.0, 0.0, 10.0, 'Call_OR_SB', 'BTN')
    assert res is None


def test_callor_sb_no_ev_invented(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'BTN', 'action': 'r', 'amount': 3.0}],
               ['As', 'Ks'], 'SB', 3.0, 1.0, 10.0)
    assert evs.hero_equity == 0.0
    assert evs.ev == {'igualar': 1.0}


# --- Call_3B (any position vs 3-bet) ---

def test_call3b_call_both(asis):
    # BB vs 3-bet: price=2/(8+2)=0.2 <=0.40; to_call=2 <= 0.30*20=6
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                      {'pos': 'SB', 'action': 'r', 'amount': 8.0}],
               ['As', 'Ks'], 'BB', 8.0, 2.0, 20.0)
    assert evs is not None and evs.ev == {'igualar': 1.0}
    assert evs.model_evidence['policy'] == 'preflop_policy:provisional:call_3b_pot_odds_v2'


def test_call3b_fold_pot_odds(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                      {'pos': 'SB', 'action': 'r', 'amount': 8.0}],
               ['As', 'Ks'], 'BB', 3.0, 5.0, 100.0)
    assert evs is not None and evs.ev == {'retirar': 1.0}


def test_call3b_fold_stack(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                      {'pos': 'SB', 'action': 'r', 'amount': 8.0}],
               ['As', 'Ks'], 'BB', 8.0, 5.0, 10.0)
    assert evs is not None and evs.ev == {'retirar': 1.0}


def test_call3b_boundary(asis):
    # price=0.40, stack=0.30
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                      {'pos': 'SB', 'action': 'r', 'amount': 8.0}],
               ['As', 'Ks'], 'BB', 5.0, 2.0, 6.6667)
    # to_call=2 <= 0.30*6.6667=2.0; price=2/7=0.286<=0.40 -> call
    assert evs is not None and evs.ev == {'igualar': 1.0}


def test_call3b_pot_zero(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                      {'pos': 'SB', 'action': 'r', 'amount': 8.0}],
               ['As', 'Ks'], 'BB', 0.0, 2.0, 20.0)
    assert evs is None


def test_call3b_stack_zero(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                      {'pos': 'SB', 'action': 'r', 'amount': 8.0}],
               ['As', 'Ks'], 'BB', 8.0, 2.0, 0.0)
    assert evs is None


def test_call3b_no_ev(asis):
    evs = _run(asis, [{'pos': 'BB', 'action': 'b', 'amount': 1.0},
                      {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                      {'pos': 'SB', 'action': 'r', 'amount': 8.0}],
               ['As', 'Ks'], 'BB', 8.0, 2.0, 20.0)
    assert evs.hero_equity == 0.0


# --- Precedencia ---

def test_provisional_does_not_override_sq_oc(asis):
    # SQ_OC node (callers_before>0) should not trigger provisional
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['As', 'Ks'], 'BB', 1.0, 5.5, 1.5,
        'TIBURON', 'x', None, False, effective_stack=90.0)
    assert evs is not None
    assert evs.ev == {'subir': 1.0}  # SQ_OC squeeze


def test_provisional_does_not_override_valid_table(asis):
    # 3B table exists for BB vs CO open; provisional should not apply
    # (table_call is 3B? No, table_call is Call_OR for call_open. But
    # provisional only applies to SB for Call_OR. BB uses 3B_FOLD.)
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(
        _pf_state(), ['As', 'Ks'], 'BB', 1.0, 3.5, 2.5,
        'TIBURON', 'x', None, False, effective_stack=90.0)
    assert evs is not None
    assert evs.ev == {'subir': 1.0}  # 3B_FOLD