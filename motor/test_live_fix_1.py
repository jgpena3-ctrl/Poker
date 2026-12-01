"""Pruebas focalizadas de LIVE-FIX-1.

Cubren los fallos observados en partidas reales sin reabrir la cobertura
estratégica: legalidad del CALL, atribución, consistencia económica preflop,
deduplicación, emparejamiento de resoluciones, abstenciones persistentes,
turno real y etiquetado multiway.
"""
import json
from types import SimpleNamespace

from motor.asistente_live import Asistente
from motor.decision_log import DecisionLog


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _hand(hand_id, actions, street='preflop'):
    return {
        'hand_id': hand_id,
        'date': '2026-12-01T00:00:00+00:00',
        'current_street': street,
        'streets': {street: {'actions': list(actions)}},
    }


def _asistente(hand, decision_log=None):
    a = Asistente.__new__(Asistente)
    a.models = SimpleNamespace(range_model=None)
    a.live_stacks = {}
    a._last_seen_stake = {}
    a.rec = SimpleNamespace(hand=hand)
    a.verbose = False
    if decision_log is not None:
        a.decision_log = decision_log
        a.abstention_diagnostics = {}
        a._abstention_recorded = False
    return a


def _events(path):
    return [json.loads(line)
            for line in path.read_text(encoding='utf-8').splitlines()
            if line.strip()]


H1581_ACTIONS = [
    {'pos': 'SB', 'action': 'p', 'amount': 0.5, 'amount_type': 'observed'},
    {'pos': 'BB', 'action': 'p', 'amount': 1.0, 'amount_type': 'observed'},
    {'pos': 'CO', 'action': 'f', 'amount': 0.0, 'amount_type': 'observed'},
    {'pos': 'BTN', 'action': 'f', 'amount': 0.0, 'amount_type': 'observed'},
    {'pos': 'SB', 'action': 'r', 'amount': 3.0, 'amount_type': 'observed'},
]

H1581_STATE = {
    'pot': 4.0, 'hero_state': 'activo', 'hero_stake': 97.0, 'hero_bet': 3.0,
    'p1_state': 'inactivo', 'p1_stake': None, 'p1_bet': 0.0,
    'p2_state': 'activo', 'p2_stake': 97.0, 'p2_bet': 1.0,
    'p3_state': 'inactivo', 'p3_stake': None, 'p3_bet': 0.0,
    'p4_state': 'inactivo', 'p4_stake': None, 'p4_bet': 0.0,
    'p5_state': 'inactivo', 'p5_stake': None, 'p5_bet': 0.0,
}

H1386_ACTIONS = [
    {'pos': 'SB', 'action': 'p', 'amount': 0.5, 'amount_type': 'observed'},
    {'pos': 'BB', 'action': 'p', 'amount': 1.0, 'amount_type': 'observed'},
    {'pos': 'MP', 'action': 'r', 'amount': 11.1, 'amount_type': 'observed',
     'inferred': True},
    {'pos': 'CO', 'action': 'f', 'amount': 0.0, 'amount_type': 'observed'},
    {'pos': 'BTN', 'action': 'f', 'amount': 0.0, 'amount_type': 'observed'},
    {'pos': 'SB', 'action': 'f', 'amount': 0.0, 'amount_type': 'observed'},
]

H1386_STATE = {
    'pot': 2.5, 'hero_state': 'activo', 'hero_stake': 10.1, 'hero_bet': None,
    'p1_state': None, 'p1_stake': None, 'p1_bet': None,
    'p2_state': None, 'p2_stake': None, 'p2_bet': None,
    'p3_state': None, 'p3_stake': None, 'p3_bet': None,
    'p4_state': None, 'p4_stake': None, 'p4_bet': None,
    'p5_state': None, 'p5_stake': None, 'p5_bet': None,
}


# ---------------------------------------------------------------------------
# §1 Legalidad del CALL
# ---------------------------------------------------------------------------

def test_call_legality_rejects_zero_and_self_aggression():
    a = _asistente(_hand('H', []))
    ok, why = a._call_action_legality(
        {'hero_bet': 3.0, 'p1_bet': 1.0}, 'hero', 0.0, 'preflop', 'SB')
    assert not ok and why == 'to_call_zero_or_negative'
    ok, why = a._call_action_legality(
        {'hero_bet': 3.0, 'p1_bet': 1.0}, 'hero', 1.0, 'preflop', 'SB')
    assert not ok and why == 'no_rival_bet'
    ok, why = a._call_action_legality(
        {'hero_bet': 1.0, 'p1_bet': 3.0}, 'hero', 2.0, 'preflop', 'SB')
    assert ok and why is None
    ok, why = a._call_action_legality(
        {'hero_bet': None, 'p1_bet': 3.0}, 'hero', 2.0, 'preflop', 'SB')
    assert not ok and why == 'hero_bet_unknown'


def test_h1581_illegal_call_abstains():
    a = _asistente(_hand('H_1581', H1581_ACTIONS))
    evs = a._recom_preflop(
        H1581_STATE, ['Ac', 'Kd'], 'SB', 3.0, 4.0, 0.0,
        'PEZ', 'x', None, False)
    assert evs is None
    assert a.last_reco_reason == (
        'preflop_node_self_aggression:last_aggressor_is_hero')


def test_h1386_zero_to_call_with_raise_abstains():
    a = _asistente(_hand('H_1386', H1386_ACTIONS))
    evs = a._recom_preflop(
        H1386_STATE, ['Ac', 'Kd'], 'BB', 0.0, 2.5, 0.0,
        'PEZ', 'x', None, False)
    assert evs is None
    assert a.last_reco_reason == (
        'preflop_economic_inconsistent:raise_node_without_to_call')


# ---------------------------------------------------------------------------
# §3 Consistencia económica preflop
# ---------------------------------------------------------------------------

def test_preflop_to_call_mismatch_abstains():
    a = _asistente(_hand('H_1386', H1386_ACTIONS))
    state = dict(H1386_STATE, hero_bet=1.0)
    evs = a._recom_preflop(
        state, ['Ac', 'Kd'], 'BB', 1.0, 2.5, 5.0,
        'PEZ', 'x', None, False)
    assert evs is None
    assert a.last_reco_reason.startswith(
        'preflop_economic_inconsistent:to_call_mismatch')


def test_preflop_pot_mismatch_abstains():
    a = _asistente(_hand('H_1386', H1386_ACTIONS))
    state = dict(H1386_STATE, hero_bet=1.0)
    evs = a._recom_preflop(
        state, ['Ac', 'Kd'], 'BB', 1.0, 2.5, 10.1,
        'PEZ', 'x', None, False)
    assert evs is None
    assert a.last_reco_reason.startswith(
        'preflop_economic_inconsistent:pot_mismatch')


def test_preflop_to_call_cannot_exceed_known_effective_stack():
    a = _asistente(_hand('H_1386', H1386_ACTIONS))
    state = dict(H1386_STATE, hero_bet=1.0)
    evs = a._recom_preflop(
        state, ['Ac', 'Kd'], 'BB', 1.0, 12.6, 10.1,
        'PEZ', 'x', None, False, effective_stack=5.0)
    assert evs is None
    assert a.last_reco_reason.startswith(
        'preflop_economic_inconsistent:to_call_exceeds_effective_stack')


def test_unknown_stack_is_not_treated_as_zero():
    a = _asistente(_hand('H', []))
    # effective_stack desconocido -> la política provisional no decide CALL.
    res = a._provisional_call_policy(
        'SB', 2.0, 2.0, None, 'Call_OR_SB', 'BTN')
    assert res is None


# ---------------------------------------------------------------------------
# §4 Deduplicación y §5 resolución
# ---------------------------------------------------------------------------

def test_repeated_capture_does_not_duplicate_decision(tmp_path):
    log = DecisionLog(tmp_path / 'decisions.jsonl')
    a = _asistente(_hand('H_DUP', []), log)
    state = {'hero_bet': 0.0, 'p1_bet': 0.0}
    fp = a._decision_fingerprint(state, 'hero', 'preflop')
    snap = {'street': 'preflop', 'recommended_action': 'subir'}
    first = log.record_decision(
        snap, hand_id='H_DUP', street='preflop', hero_position='UTG',
        fingerprint=fp)
    second = log.record_decision(
        snap, hand_id='H_DUP', street='preflop', hero_position='UTG',
        fingerprint=fp)
    assert first is not None and second is None
    assert len(_events(tmp_path / 'decisions.jsonl')) == 1


def test_new_legitimate_decision_same_hand_generates_event(tmp_path):
    log = DecisionLog(tmp_path / 'decisions.jsonl')
    a = _asistente(_hand('H_NEW', []), log)
    state1 = {'hero_bet': 0.0, 'p1_bet': 0.0}
    state2 = {'hero_bet': 3.0, 'p1_bet': 0.0}
    snap = {'street': 'preflop', 'recommended_action': 'subir'}
    assert log.record_decision(
        snap, hand_id='H_NEW', street='preflop', hero_position='UTG',
        fingerprint=a._decision_fingerprint(state1, 'hero', 'preflop'))
    assert log.record_decision(
        snap, hand_id='H_NEW', street='preflop', hero_position='UTG',
        fingerprint=a._decision_fingerprint(state2, 'hero', 'preflop'))
    assert len(_events(tmp_path / 'decisions.jsonl')) == 2


def test_preview_does_not_block_later_actionable_decision(tmp_path):
    log = DecisionLog(tmp_path / 'decisions.jsonl')
    fingerprint = 'same-logical-state'
    assert log.record_decision(
        {'street': 'preflop'}, hand_id='H_PREVIEW', street='preflop',
        hero_position='BTN', fingerprint=fingerprint, preview=True)
    assert log.record_decision(
        {'street': 'preflop'}, hand_id='H_PREVIEW', street='preflop',
        hero_position='BTN', fingerprint=fingerprint, preview=False)
    events = _events(tmp_path / 'decisions.jsonl')
    assert [event['event_type'] for event in events] == [
        'preview', 'decision']
    assert len(log._pending['H_PREVIEW']) == 1
    assert log._pending['H_PREVIEW'][0]['decision_id'] == events[1]['decision_id']


def test_resolution_does_not_assign_same_action_twice(tmp_path):
    log = DecisionLog(tmp_path / 'decisions.jsonl')
    snapshot = {'actions_before_decision': [
        {'street': 'preflop', 'pos': 'UTG', 'action': 'r', 'amount': 3.0},
    ]}
    for _ in range(2):
        log.record_decision(
            snapshot, hand_id='H_TWICE', street='preflop',
            hero_position='BTN', actions_seen_count=1)
    hand = _hand('H_TWICE', [
        {'pos': 'UTG', 'action': 'r', 'amount': 3.0},
        {'pos': 'BTN', 'action': 'c', 'amount': 3.0},
    ])
    log.resolve_hand(hand)
    resolutions = [e for e in _events(tmp_path / 'decisions.jsonl')
                   if e.get('event_type') == 'resolution']
    statuses = [e['execution']['status'] for e in resolutions]
    assert statuses.count('recorded') == 1
    assert statuses.count('not_observed') == 1
    recorded = [e for e in resolutions
                if e['execution']['status'] == 'recorded']
    assert recorded[0]['execution']['action']['action'] == 'c'


def test_resolution_matches_when_amount_type_is_absent(tmp_path):
    log = DecisionLog(tmp_path / 'decisions.jsonl')
    log.record_decision(
        {'actions_before_decision': [
            {'street': 'river', 'pos': 'CO', 'action': 'b', 'amount': 8.6,
             'amount_type': 'observed'},
        ]},
        hand_id='H_RIVER', street='river', hero_position='BB',
        actions_seen_count=1)
    hand = _hand('H_RIVER', [
        {'pos': 'CO', 'action': 'b', 'amount': 8.6,
         'amount_type': 'observed'},
        {'pos': 'BB', 'action': 'c', 'amount': 8.6},   # sin amount_type
    ], street='river')
    log.resolve_hand(hand)
    resolutions = [e for e in _events(tmp_path / 'decisions.jsonl')
                   if e.get('event_type') == 'resolution']
    assert resolutions[0]['execution']['status'] == 'recorded'
    assert resolutions[0]['execution']['action']['action'] == 'c'


def test_resolution_marks_ambiguous_when_history_changed(tmp_path):
    log = DecisionLog(tmp_path / 'decisions.jsonl')
    log.record_decision(
        {'actions_before_decision': [
            {'street': 'preflop', 'pos': 'MP', 'action': 'c', 'amount': 1.0},
        ]},
        hand_id='H_AMB', street='preflop', hero_position='BTN',
        actions_seen_count=1)
    hand = _hand('H_AMB', [
        {'pos': 'UTG', 'action': 'c', 'amount': 1.0},   # posición distinta
        {'pos': 'BTN', 'action': 'f', 'amount': 0.0},
    ])
    log.resolve_hand(hand)
    resolutions = [e for e in _events(tmp_path / 'decisions.jsonl')
                   if e.get('event_type') == 'resolution']
    assert resolutions[0]['execution']['status'] == 'ambiguous'


# ---------------------------------------------------------------------------
# §6 Abstenciones persistentes
# ---------------------------------------------------------------------------

def test_abstention_is_persisted_once_and_not_a_recommendation(tmp_path):
    log = DecisionLog(tmp_path / 'abstentions.jsonl')
    a = _asistente(_hand('H_ABS', []), log)
    a.last_state = {'pot': 2.0, 'hero_bet': 0.0, 'p1_bet': 1.0}
    a._abstention_state = a.last_state
    a._record_abstention(
        'preflop', 'preflop_economic_inconsistent:test',
        hero_pos='UTG', street='preflop')
    a._record_abstention(
        'preflop', 'preflop_economic_inconsistent:test',
        hero_pos='UTG', street='preflop')
    events = _events(tmp_path / 'abstentions.jsonl')
    assert len(events) == 1
    event = events[0]
    assert event['event_type'] == 'abstention'
    assert event['known_at_decision']['category'] == 'economica'
    assert event['known_at_decision']['abstention_type'] == (
        'engine_abstention')
    assert 'recommended_action' not in event['known_at_decision']


def test_abstention_category_v2_mapping():
    assert Asistente._abstention_category_v2(
        'preflop_economic_inconsistent:x') == 'economica'
    assert Asistente._abstention_category_v2(
        'illegal_call_rejected:to_call_zero') == 'reconstruccion'
    assert Asistente._abstention_category_v2(
        'preflop_coverage_unusable:OR_UTG') == 'cobertura'
    assert Asistente._abstention_category_v2(
        'preflop_distribution_incomplete:x') == 'rango'
    assert Asistente._abstention_category_v2(
        'faltan cartas del héroe') == 'operativa'


# ---------------------------------------------------------------------------
# §7 Turno real / preview
# ---------------------------------------------------------------------------

def test_next_to_act_waits_for_intermediate_players():
    hand = _hand('H_TURN', [
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
        {'pos': 'MP', 'action': 'r', 'amount': 11.1},
    ])
    a = _asistente(hand)
    a.rec._hand_positions = {
        'hero': 'BB', 'p1': 'MP', 'p2': 'CO', 'p3': 'BTN', 'p4': 'SB'}
    state = {
        'hero_state': 'activo', 'hero_stake': 10.1, 'hero_bet': 1.0,
        'p1_state': 'activo', 'p1_stake': 20.0, 'p1_bet': 11.1,
        'p2_state': 'activo', 'p2_stake': 20.0, 'p2_bet': 0.0,
        'p3_state': 'activo', 'p3_stake': 20.0, 'p3_bet': 0.0,
        'p4_state': 'activo', 'p4_stake': 20.0, 'p4_bet': 0.5,
    }
    assert a._next_to_act(state) is False
    hand['streets']['preflop']['actions'].extend([
        {'pos': 'CO', 'action': 'f', 'amount': 0.0},
        {'pos': 'BTN', 'action': 'f', 'amount': 0.0},
        {'pos': 'SB', 'action': 'f', 'amount': 0.0},
    ])
    state['p2_state'] = 'inactivo'
    state['p3_state'] = 'inactivo'
    state['p4_state'] = 'inactivo'
    assert a._next_to_act(state) is True


# ---------------------------------------------------------------------------
# §8 Multiway
# ---------------------------------------------------------------------------

def test_multiway_preflop_is_labeled_as_hu_approximation():
    hand = _hand('H_MW', [])
    a = _asistente(hand)
    state = {
        'pot': 1.5, 'btn': 'p3',
        'hero_state': 'activo', 'hero_stake': 100.0, 'hero_bet': 0.0,
        'p1_state': 'activo', 'p1_stake': 100.0, 'p1_bet': 0.0,
        'p2_state': 'activo', 'p2_stake': 100.0, 'p2_bet': 0.0,
        'p3_state': 'activo', 'p3_stake': 100.0, 'p3_bet': 0.0,
        'p4_state': 'activo', 'p4_stake': 100.0, 'p4_bet': 0.5,
        'p5_state': 'activo', 'p5_stake': 100.0, 'p5_bet': 1.0,
    }
    evs = a._recom_preflop(
        state, ['Ac', 'Kd'], 'UTG', 0.0, 1.5, 1.0,
        'PEZ', 'x', None, False, seed=1)
    assert evs is not None
    evidence = evs.model_evidence
    assert evidence['multiway_hu_approximation'] is True
    assert evidence['multiway_soportado'] is False
    assert evidence['uncertainty'] == 'high'
    assert evidence['n_players'] == 6
