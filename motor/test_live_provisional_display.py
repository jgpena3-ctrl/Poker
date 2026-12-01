"""Tests focalizados para HU-PREFLOP-LIVE-1: visualización y registro de
políticas provisionales en el motor original.
"""
import json
import os
from types import SimpleNamespace

import pytest

from motor.asistente_live_gui import _reco_summary, _preflop_provenance
from motor.asistente_live import Asistente
from motor.decision_log import DecisionLog


def _evs(preflop=False, provisional=False, postflop_provisional=False,
         ev=None, chosen='igualar', policy=None, pot_odds=None):
    evs = SimpleNamespace()
    evs.preflop = preflop
    evs.ev = ev or {'igualar': 1.0}
    evs.chosen = chosen
    evs.decision_scope = 'preflop' if preflop else 'postflop'
    evs.historical_preflop = None
    evs.spot = 'postflop'
    evs.best = lambda: (chosen, 1.0)
    if postflop_provisional:
        evs.model_evidence = {
            'strategy_basis': 'heuristic_no_range',
            'policy_provenance': policy or 'postflop_policy:provisional:facing_bet_no_range',
            'provisional': True,
            'uncertainty': 'high',
            'pot_odds': pot_odds,
        }
    elif provisional:
        evs.model_evidence = {
            'decision_scope': 'preflop',
            'policy': policy or 'preflop_policy:provisional:call_or_sb_pot_odds_v2',
            'provisional': True,
            'uncertainty': 'high',
            'pot_odds': pot_odds,
        }
    else:
        evs.model_evidence = None
    evs.preflop_table_audit = []
    return evs


def test_reco_summary_postflop_provisional():
    evs = _evs(postflop_provisional=True, pot_odds=0.437)
    summary, prov = _reco_summary(evs, 'BTN')
    assert prov is True
    assert 'PROVISIONAL' in summary
    assert 'sin rango rival' in summary
    assert 'postflop_policy:provisional:facing_bet_no_range' in summary
    assert 'incertidumbre=high' in summary


def test_reco_summary_preflop_provisional():
    evs = _evs(preflop=True, provisional=True,
                policy='preflop_policy:provisional:call_3b_pot_odds_v2',
                ev={'igualar': 1.0}, chosen='igualar')
    summary, prov = _reco_summary(evs, 'BB')
    assert prov is True
    assert 'PROVISIONAL' in summary
    assert 'sin tabla' in summary
    assert 'preflop_policy:provisional:call_3b_pot_odds_v2' in summary


def test_reco_summary_preflop_normal():
    evs = _evs(preflop=True, ev={'subir': 1.0}, chosen='subir')
    evs.preflop_table_audit = [
        {'coverage_state': 'exact', 'source_key': '3B_BB_vs_SB'}]
    summary, prov = _reco_summary(evs, 'SB')
    assert prov is False
    assert 'matriz preflop' in summary
    assert 'tabla exacta' in summary


def test_reco_summary_marks_preview_as_non_actionable():
    evs = _evs(preflop=True, ev={'subir': 1.0}, chosen='subir')
    evs.preview = True
    summary, provisional = _reco_summary(evs, 'UTG')
    assert provisional is True
    assert summary.startswith('[PREVIEW')
    assert 'no es el turno del héroe' in summary


def test_reco_summary_preflop_fallback():
    evs = _evs(preflop=True, ev={'subir': 1.0}, chosen='subir')
    evs.preflop_table_audit = [
        {'coverage_state': 'coverage_gap', 'fallback_used': True,
         'source_key': '3B_SB_vs_BTN'}]
    summary, prov = _reco_summary(evs, 'BB')
    assert 'fallback 3B_SB_vs_BTN' in summary


def test_reco_summary_preflop_only():
    evs = _evs()
    evs.decision_scope = 'preflop_only'
    evs.historical_preflop = {'action': 'subir'}
    summary, prov = _reco_summary(evs, 'x')
    assert 'Solo contexto histórico' in summary
    assert 'subir' in summary


def test_preflop_provenance_dedups():
    evs = SimpleNamespace(preflop_table_audit=[
        {'coverage_state': 'exact', 'source_key': 'OR_SB'},
        {'coverage_state': 'exact', 'source_key': 'OR_SB'},
    ])
    assert _preflop_provenance(evs) == 'tabla exacta'


def test_postflop_provisional_logged(tmp_path):
    log_path = tmp_path / 'decisions.jsonl'
    os.environ['POKER_DECISIONS_PATH'] = str(log_path)

    asis = Asistente.__new__(Asistente)
    asis.models = SimpleNamespace()
    asis.live_stacks = {}
    asis._last_seen_stake = {}
    asis.rec = SimpleNamespace(hand=None)
    asis.verbose = False
    asis.abstention_diagnostics = {}
    asis._diag_context = {}
    asis._abstention_recorded = False
    asis.last_reco_reason = None
    asis.last_preflop_abstention = None
    asis._last_preflop_reco = None
    asis.last_reco_abstention = None
    asis.decision_log = DecisionLog(path=str(log_path))

    hand = {'hand_id': 'H_TEST', 'streets': {'preflop': {'actions': [
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'MP', 'action': 'f', 'amount': 0.0},
        {'pos': 'CO', 'action': 'c', 'amount': 1.0},
        {'pos': 'BTN', 'action': 'r', 'amount': 5.0},
        {'pos': 'SB', 'action': 'f', 'amount': 0.0},
        {'pos': 'BB', 'action': 'f', 'amount': 0.0},
        {'pos': 'CO', 'action': 'c', 'amount': 5.0},
    ]}, 'flop': {'actions': [
        {'pos': 'CO', 'action': 'b', 'amount': 37.8},
    ]}}}
    asis.rec = SimpleNamespace(hand=hand, _hand_positions={
        'hero': 'BTN', 'p1': 'CO', 'p2': 'SB', 'p3': 'BB',
        'p4': 'MP', 'p5': 'UTG'})
    state = {
        'pot': 48.7, 'btn': 'hero',
        'hero_state': 'activo', 'hero_stake': 116.1, 'hero_bet': 0.0,
        'hero_cards': [{'rank': 'A', 'suit': 'c'}, {'rank': 'J', 'suit': 'c'}],
        'p1_state': 'activo', 'p1_stake': 37.8, 'p1_bet': 37.8,
        'p2_state': 'inactivo', 'p3_state': 'inactivo',
        'p4_state': 'inactivo', 'p5_state': 'inactivo',
        'community': [{'rank': '9', 'suit': 'd'}, {'rank': '9', 'suit': 's'},
                      {'rank': 'J', 'suit': 's'}],
    }
    evs = asis._recomendacion_para(state, 'hero', ['Ac', 'Jc'],
                                    ['9d', '9s', 'Js'], 'p1', [], verbose=False)
    assert evs is not None
    me = getattr(evs, 'model_evidence', None) or {}
    assert me.get('strategy_basis') == 'heuristic_no_range'

    assert log_path.exists()
    lines = log_path.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    kd = rec.get('known_at_decision', {})
    assert kd.get('recommended_action') in ('call', 'fold')
    assert kd.get('model_evidence') is not None
    assert kd['model_evidence'].get('strategy_basis') == 'heuristic_no_range'
    assert kd.get('equity') is None

    del os.environ['POKER_DECISIONS_PATH']
