"""Tests de integración experimental de postflop_facing_bet (HU-READY-13)."""
from motor.hu_experimental.assistant import HUExperimentalAssistant
from motor.hu_experimental.state import HUState


def test_postflop_facing_bet_eligible():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='flop', hero_cards=('Ac', 'Jc'), board=('9d', '9s', 'Js'),
        pot=48.7, to_call=37.8, hero_stack=116.1, villain_stack=37.8,
        hero_bet=0.0, villain_bet=37.8, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    result = assistant.postflop_facing_bet_provisional(state)
    assert result is not None
    assert result['action'] == 'call'
    assert result['economic_state_validated'] is True
    assert result['equity'] is None
    assert result['ev'] is None
    assert result['range_available'] is False


def test_postflop_facing_bet_ineligible_preflop():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='preflop', hero_cards=('Ac', 'Jc'), board=(),
        pot=1.5, to_call=0.0, hero_stack=100.0, villain_stack=100.0,
        hero_bet=0.0, villain_bet=0.0, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    assert assistant.postflop_facing_bet_provisional(state) is None


def test_postflop_facing_bet_ineligible_no_to_call():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='flop', hero_cards=('Ac', 'Jc'), board=('9d', '9s', 'Js'),
        pot=48.7, to_call=0.0, hero_stack=116.1, villain_stack=37.8,
        hero_bet=0.0, villain_bet=0.0, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    assert assistant.postflop_facing_bet_provisional(state) is None


def test_no_invocation_preflop():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='preflop', hero_cards=('Ac', 'Jc'), board=(),
        pot=1.5, to_call=0.0, hero_stack=100.0, villain_stack=100.0,
        hero_bet=0.0, villain_bet=0.0, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    assert assistant.postflop_facing_bet_provisional(state) is None


def test_no_invocation_no_to_call():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='flop', hero_cards=('Ac', 'Jc'), board=('9d', '9s', 'Js'),
        pot=48.7, to_call=0.0, hero_stack=116.1, villain_stack=37.8,
        hero_bet=0.0, villain_bet=0.0, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    assert assistant.postflop_facing_bet_provisional(state) is None


def test_no_invocation_mw():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB',
        active_seats=('hero', 'p1', 'p2'),  # 3 active = MW
        street='flop', hero_cards=('Ac', 'Jc'), board=('9d', '9s', 'Js'),
        pot=48.7, to_call=37.8, hero_stack=116.1, villain_stack=37.8,
        hero_bet=0.0, villain_bet=37.8, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    assert assistant.postflop_facing_bet_provisional(state) is None


def test_no_invocation_unknown_active():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=(),
        street='flop', hero_cards=('Ac', 'Jc'), board=('9d', '9s', 'Js'),
        pot=48.7, to_call=37.8, hero_stack=116.1, villain_stack=37.8,
        hero_bet=0.0, villain_bet=37.8, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    assert assistant.postflop_facing_bet_provisional(state) is None


def test_no_invocation_no_hero_decision():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='no_decision', reason='no_decision', hero_seat='hero',
        villain_seat='p1', hero_position='SB', villain_position='BB',
        active_seats=('hero', 'p1'), street='flop',
        hero_cards=('Ac', 'Jc'), board=('9d', '9s', 'Js'),
        pot=48.7, to_call=37.8, hero_stack=116.1, villain_stack=37.8,
        hero_bet=0.0, villain_bet=37.8, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    assert assistant.postflop_facing_bet_provisional(state) is None


def test_abstention_not_generic():
    assistant = HUExperimentalAssistant()
    state = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='flop', hero_cards=('Ac', 'Jc'), board=('9d', '9s', 'Js'),
        pot=0.0, to_call=37.8, hero_stack=116.1, villain_stack=37.8,
        hero_bet=0.0, villain_bet=37.8, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    result = assistant.postflop_facing_bet_provisional(state)
    assert result is None or result.get('action') is None
    if result is not None:
        assert result.get('economic_state_validated') is False
    assistant = HUExperimentalAssistant()
    state_dict = {
        'hero_cards': ['Ac', 'Jc'],
        'community': ['9d', '9s', 'Js'],
        'pot': 48.7,
        'hero_stake': 116.1,
        'p1_stake': 37.8,
        'hero_state': 'activo',
        'p1_state': 'activo',
        'hero_bet': 0.0,
        'p1_bet': 37.8,
        'to_call': 37.8,
    }
    analysis = assistant.analyze(state_dict)
    # The field should be populated (may be None if state not ready)
    assert hasattr(analysis, 'postflop_facing_bet')
    if analysis.postflop_facing_bet is not None:
        assert analysis.postflop_facing_bet.get('equity') is None
        assert analysis.postflop_facing_bet.get('ev') is None
    assistant = HUExperimentalAssistant()
    # Variante A: OCR ambiguo -> pot=13.5 (no validado por el caller)
    state_a = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='flop', hero_cards=('Ts', 'Ah'), board=('8s', 'Th', '5s'),
        pot=13.5, to_call=13.5, hero_stack=221.7, villain_stack=85.3,
        hero_bet=0.0, villain_bet=13.5, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    result_a = assistant.postflop_facing_bet_provisional(state_a)
    # With pot=13.5, pot_odds=0.5 -> would call, but caller must validate.
    # The policy itself doesn't know the pot is ambiguous.
    # We test that it returns a result (the caller decides).
    assert result_a is not None

    # Variante B: reconstruido pot=32.5
    state_b = HUState(
        status='ready', reason=None, hero_seat='hero', villain_seat='p1',
        hero_position='SB', villain_position='BB', active_seats=('hero', 'p1'),
        street='flop', hero_cards=('Ts', 'Ah'), board=('8s', 'Th', '5s'),
        pot=32.5, to_call=13.5, hero_stack=221.7, villain_stack=85.3,
        hero_bet=0.0, villain_bet=13.5, button_seat='hero',
        uncertainty_reasons=(), observed_fields=(), raw_state={},
        recorder_snapshot_sha256=None, interpretation_source='test',
    )
    result_b = assistant.postflop_facing_bet_provisional(state_b)
    assert result_b is not None
    # pot_odds = 13.5/(32.5+13.5) = 0.2935 < 0.30 -> fold
    assert result_b['action'] == 'fold'
    assert result_b['pot_odds'] is not None