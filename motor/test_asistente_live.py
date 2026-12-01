"""Tests del asistente en vivo (helpers de perfil PEZ/TIBURON y parsing)."""
from types import SimpleNamespace

import pytest

from motor.asistente_live import (Asistente, _cards_to_codes, _hero_bet_facing,
                                  _hero_cards, _hero_is_initiator, _hero_oop,
                                  _is_default_names, _preflop_spot,
                                  _street_of, _villain_postflop_actions)


# ---------------------------------------------------------------------------
# _pf_rival_pos: el rival del prior según el spot (revision_1 §2)
# ---------------------------------------------------------------------------

def _pf_hand(acts):
    return {'streets': {'preflop': {'actions': acts}}}


def _pf_hand2(acts):
    return {'streets': {'preflop': {'actions': acts}}}


# --- T3 (revision_1 §6): el rival del prior no depende del orden de folds ---

def test_t3_rival_del_prior_estable_ante_folds_reordenados():
    """Si el agresor es el mismo, reordenar los folds no cambia el rival."""
    for spot, agresor in (('facing_open', 'UTG'), ('facing_3bet', 'CO')):
        if spot == 'facing_open':
            reales = [{'pos': 'UTG', 'action': 'b', 'amount': 2.5},
                      {'pos': 'CO', 'action': 'c', 'amount': 2.5},
                      {'pos': 'BTN', 'action': 'c', 'amount': 2.5}]
        else:
            reales = [{'pos': 'UTG', 'action': 'b', 'amount': 2.5},
                      {'pos': 'CO', 'action': 'r', 'amount': 9.0},
                      {'pos': 'BTN', 'action': 'c', 'amount': 9.0}]
        folds = [{'pos': 'MP', 'action': 'f', 'amount': 0.0},
                 {'pos': 'SB', 'action': 'f', 'amount': 0.0}]
        from motor.asistente_live import _pf_rival_pos
        assert _pf_rival_pos(_pf_hand2(reales + folds), 'BTN', spot) == agresor
        assert _pf_rival_pos(_pf_hand2(folds + reales), 'BTN', spot) == agresor


def test_t3_b_tras_una_subida_no_se_trata_como_limpe():
    """Un 'b' de <=BB DESPUES de un 'r' no es limpe (revision_1 §3)."""
    from motor.asistente_live import _pf_rival_pos
    h = _pf_hand([{'pos': 'UTG', 'action': 'r', 'amount': 4.0},
                  {'pos': 'MP', 'action': 'b', 'amount': 1.0},
                  {'pos': 'BTN', 'action': 'c', 'amount': 4.0}])
    assert _pf_rival_pos(h, 'BTN', 'facing_open') == 'UTG'
    h2 = _pf_hand([{'pos': 'MP', 'action': 'b', 'amount': 1.0},
                   {'pos': 'UTG', 'action': 'r', 'amount': 4.0},
                   {'pos': 'BTN', 'action': 'c', 'amount': 4.0}])
    assert _pf_rival_pos(h2, 'BTN', 'facing_open') == 'UTG'


def test_es_limpe_corto_usa_bb_nominal_no_hardcodeado():
    """El nivel de ciega viene de una constante, no de un 1.0 en el cuerpo."""
    from motor.asistente_live import BB_NOMINAL, _es_limpe_corto
    assert BB_NOMINAL == 1.0
    assert _es_limpe_corto({'action': 'b', 'amount': 1.0}) is True
    assert _es_limpe_corto({'action': 'b', 'amount': 2.0}) is False
    # con otra ciega el criterio cambia -> prueba de que no esta hardcodeado
    assert _es_limpe_corto({'action': 'b', 'amount': 2.0}, bb=2.5) is True


def test_es_limpe_corto():
    from motor.asistente_live import _es_limpe_corto
    assert _es_limpe_corto({'action': 'b', 'amount': 1.0}) is True
    assert _es_limpe_corto({'action': 'b', 'amount': 0.5}) is True
    assert _es_limpe_corto({'action': 'b', 'amount': 2.5}) is False
    assert _es_limpe_corto({'action': 'r', 'amount': 1.0}) is False
    assert _es_limpe_corto({'action': 'b', 'amount': '-'}) is False


def test_pf_rival_pos_ignora_limpes_cortos():
    """Un 'b' de 1BB es limpe, no agresor: no debe ser el open del rival."""
    from motor.asistente_live import _pf_rival_pos
    h = _pf_hand([{'pos': 'UTG', 'action': 'b', 'amount': 1.0},    # limpe
                  {'pos': 'MP', 'action': 'r', 'amount': 4.0},     # open real
                  {'pos': 'CO', 'action': 'c', 'amount': 4.0}])
    assert _pf_rival_pos(h, 'CO', 'facing_open') == 'MP'


def test_pf_rival_pos_facing_open_usa_el_primer_agresor():
    """Con open + 3bet, el call del hero es contra QUIEN ABRIÓ."""
    from motor.asistente_live import _pf_rival_pos
    h = _pf_hand([{'pos': 'UTG', 'action': 'b', 'amount': 2.5},   # open
                  {'pos': 'MP', 'action': 'r', 'amount': 9.0},    # 3bet
                  {'pos': 'BTN', 'action': 'c', 'amount': 9.0}])  # hero call
    assert _pf_rival_pos(h, 'BTN', 'facing_open') == 'UTG'
    # Si el propio jugador es el 3bettor, queda como unico agresor y no hay
    # segundo agresor al que preguntar: facing_3bet devuelve ''.
    assert _pf_rival_pos(h, 'MP', 'facing_3bet') == ''


def test_pf_rival_pos_facing_3bet_usa_el_segundo_agresor():
    from motor.asistente_live import _pf_rival_pos
    h = _pf_hand([{'pos': 'UTG', 'action': 'b', 'amount': 2.5},
                  {'pos': 'MP', 'action': 'r', 'amount': 9.0},
                  {'pos': 'BTN', 'action': 'r', 'amount': 22.0}])  # hero 4bet
    assert _pf_rival_pos(h, 'BTN', 'facing_3bet') == 'MP'


def test_pf_rival_pos_no_raise_sin_agresor():
    from motor.asistente_live import _pf_rival_pos
    h = _pf_hand([{'pos': 'BB', 'action': 'b', 'amount': 1.0},    # ciega
                  {'pos': 'BTN', 'action': 'c', 'amount': 1.0}])
    assert _pf_rival_pos(h, 'BTN', 'no_raise') == ''
    assert _pf_rival_pos(h, 'BTN', 'facing_open') == ''           # ciega no es open


# ---------------------------------------------------------------------------
# utilidades de estado / cartas
# ---------------------------------------------------------------------------

def test_cards_to_codes_dict():
    cards = [{'rank': 'A', 'suit': 's'}, {'rank': 'K', 'suit': 'd'}]
    assert _cards_to_codes(cards) == ['As', 'Kd']


def test_cards_to_codes_str():
    assert _cards_to_codes('AsKd') == ['As', 'Kd']


def test_hero_cards_only_known():
    state = {'hero_cards': [{'rank': '9', 'suit': 'c'},
                            {'rank': '2', 'suit': 's'},
                            {'rank': 'Q', 'suit': 'h'}]}
    assert _hero_cards(state) == ['9c', '2s']


def test_street_of():
    assert _street_of(0) == 'preflop'
    assert _street_of(2) == 'preflop'
    assert _street_of(3) == 'flop'
    assert _street_of(4) == 'turn'
    assert _street_of(5) == 'river'


def test_hero_oop_por_orden_del_flop():
    acts = [{'pos': 'hero', 'action': 'x'},
            {'pos': 'p1', 'action': 'b'}]
    # el orden real del flop manda, aunque la posición diga lo contrario
    assert _hero_oop('BB', 'UTG', acts)
    assert _hero_oop('UTG', 'BB', acts)


def test_hero_oop_fallback_por_posicion():
    # Orden postflop: SB, BB, CO, MP, UTG, BTN (el BTN actúa último)
    assert _hero_oop('SB', 'BB', None)            # SB antes que BB → OOP
    assert _hero_oop('BB', 'UTG', None)           # BB antes que UTG → OOP
    assert not _hero_oop('UTG', 'BB', None)       # UTG IP
    assert not _hero_oop('UTG', 'MP', None)       # UTG actúa después → IP
    assert _hero_oop('CO', 'BTN', None)           # CO antes que BTN → OOP
    assert not _hero_oop('BTN', 'UTG', None)      # BTN actúa último → IP


def test_hero_oop_desconocido_false():
    assert _hero_oop('', '', None) is False
    assert _hero_oop(None, 'UTG', None) is False


def test_hero_is_initiator_posicion_mesa_real():
    # el recorder graba posiciones de mesa ('CO'), no 'hero'
    h = {'streets': {'preflop': {'actions': [
        {'pos': 'CO', 'action': 'r', 'amount': 2.5},
        {'pos': 'BTN', 'action': 'c', 'amount': 2.5}]}}}
    assert _hero_is_initiator(h, 'CO')          # hero abre → cbet
    assert not _hero_is_initiator(h, 'BTN')     # BTN solo paga → no cbet
    assert not _hero_is_initiator(h, '')        # pos desconocida → False
    assert _hero_is_initiator(None, 'CO') is False


def test_hero_oop_posicion_mesa_real():
    # el hero (CO) actúa tras SB: SB pasa primero → hero NO es OOP
    acts = [{'pos': 'SB', 'action': 'x', 'amount': 0.0},
            {'pos': 'CO', 'action': 'x', 'amount': 0.0}]
    assert not _hero_oop('CO', 'BTN', acts)
    # si el hero es quien actúa primero → OOP
    acts2 = [{'pos': 'CO', 'action': 'x', 'amount': 0.0}]
    assert _hero_oop('CO', 'BTN', acts2)


# ---------------------------------------------------------------------------
# selección live por identidad histórica, no por stack actual
# ---------------------------------------------------------------------------

_DEFAULT = {'hero': 'Hero', 'p1': 'Player1', 'p2': 'Player2',
            'p3': 'Player3', 'p4': 'Player4', 'p5': 'Player5'}


def test_default_names_detectados():
    assert _is_default_names(dict(_DEFAULT))


def test_nombres_personalizados_no_se_pisan():
    names = dict(_DEFAULT)
    names['p2'] = 'Elyessi27'
    assert not _is_default_names(names)


def test_default_name_parcial_no_considerado_default():
    assert not _is_default_names({'hero': 'Hero'})

class _NoModels:
    range_model = None


@pytest.fixture
def asis():
    a = Asistente.__new__(Asistente)
    a.models = _NoModels()
    a.live_stacks = {}
    a._last_seen_stake = {}
    a.rec = SimpleNamespace(hand=None)
    a.verbose = False
    return a


def test_perfil_sin_identidad_historica_es_desconocido_independiente_del_stack(asis):
    assert asis._perfil_for('p1', {'p1_stake': 20.0}) == '__unknown__'
    assert asis._perfil_for('p1', {'p1_stake': 200.0}) == '__unknown__'


def test_perfil_historico_se_resuelve_por_nombre_y_no_cambia_con_stack(asis):
    profile = SimpleNamespace(
        label='PEZ', stats={'vpip': 0.45, 'pfr': 0.05},
        counts={'vpip': (20, 9), 'pfr': (20, 1)},
        n=20, stack_mean=20.0)
    asis.models = SimpleNamespace(
        labels={'RivalStable': 'PEZ'},
        range_model=SimpleNamespace(
            perfil={'RivalStable': 'PEZ'},
            profiles=SimpleNamespace(profiles={'RivalStable': profile})))
    asis._villain_name = lambda _pid: 'RivalStable'
    assert asis._perfil_for('p1', {'p1_stake': 20.0}) == 'PEZ'
    assert asis._perfil_for('p1', {'p1_stake': 200.0}) == 'PEZ'


def test_perfil_no_reutiliza_etiqueta_historica_sostenida_solo_por_stack(asis):
    profile = SimpleNamespace(
        label='TIBURON', stats={'vpip': 0.45, 'pfr': 0.05},
        counts={'vpip': (20, 9), 'pfr': (20, 1)},
        n=20, stack_mean=150.0)
    asis.models = SimpleNamespace(
        labels={'RivalStack': 'TIBURON'},
        range_model=SimpleNamespace(
            perfil={'RivalStack': 'TIBURON'},
            profiles=SimpleNamespace(profiles={'RivalStack': profile})))
    asis._villain_name = lambda _pid: 'RivalStack'
    assert asis._perfil_for('p1', {'p1_stake': 40.0}) == '__unknown__'


def test_observe_stacks_dedup(asis):
    state = {'p1_state': 'activo', 'p1_stake': 40.0,
             'hero_state': 'activo', 'hero_stake': 100.0}
    asis._observe_stacks(state)
    asis._observe_stacks(state)          # mismo stack: no se repite
    asis._observe_stacks({'p1_state': 'activo', 'p1_stake': 45.0,
                          'hero_state': 'activo', 'hero_stake': 100.0})
    assert asis.live_stacks['p1'] == [40.0, 45.0]
    assert asis.live_stacks['hero'] == [100.0]


def test_villain_name_usa_nombre_configurado(asis, monkeypatch):
    import sys
    class _M:
        PLAYER_NAMES = {'p2': 'Elyessi27'}
    monkeypatch.setitem(sys.modules, 'recorder_live', _M())
    assert asis._villain_name('p2') == 'Elyessi27'


# ---------------------------------------------------------------------------
# hero por nombre (Jarduan) o asiento 'hero' por defecto
# ---------------------------------------------------------------------------

def test_hero_pid_por_nombre_jarduan(asis, monkeypatch):
    import sys
    class _M:
        PLAYER_NAMES = {'hero': 'Juanmabm', 'p1': 'Jarduan',
                        'p2': 'P2', 'p3': 'P3', 'p4': 'P4', 'p5': 'P5'}
    monkeypatch.setitem(sys.modules, 'recorder_live', _M())
    asis.hero_name = 'Jarduan'
    assert asis._hero_pid() == 'p1'


def test_hero_pid_fallback_asiento_hero(asis, monkeypatch):
    import sys
    class _M:
        PLAYER_NAMES = {'hero': 'Otro', 'p1': 'Pepe',
                        'p2': 'P2', 'p3': 'P3', 'p4': 'P4', 'p5': 'P5'}
    monkeypatch.setitem(sys.modules, 'recorder_live', _M())
    asis.hero_name = 'Jarduan'
    assert asis._hero_pid() == 'hero'


def test_hero_pid_por_nombre_en_hero(asis, monkeypatch):
    import sys
    class _M:
        PLAYER_NAMES = {'hero': 'Jarduan', 'p1': 'P1',
                        'p2': 'P2', 'p3': 'P3', 'p4': 'P4', 'p5': 'P5'}
    monkeypatch.setitem(sys.modules, 'recorder_live', _M())
    asis.hero_name = 'Jarduan'
    assert asis._hero_pid() == 'hero'


def test_hero_pid_sin_modulo_fallback(asis, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'recorder_live', None)
    asis.hero_name = 'Jarduan'
    assert asis._hero_pid() == 'hero'


def test_hero_cards_of_lee_asiento_jarduan(asis, monkeypatch):
    import sys
    class _M:
        PLAYER_NAMES = {'hero': 'Juanmabm', 'p1': 'Jarduan',
                        'p2': 'P2', 'p3': 'P3', 'p4': 'P4', 'p5': 'P5'}
    monkeypatch.setitem(sys.modules, 'recorder_live', _M())
    asis.hero_name = 'Jarduan'
    state = {'p1_cards': [{'rank': 'A', 'suit': 's'},
                          {'rank': 'K', 'suit': 'd'}]}
    assert asis._hero_cards_of(state) == ['As', 'Kd']


def test_hero_cards_of_fallback_hero_cards(asis):
    asis.hero_name = 'Jarduan'
    state = {'hero_cards': [{'rank': '7', 'suit': 'c'},
                            {'rank': '2', 'suit': 's'}]}
    assert asis._hero_cards_of(state) == ['7c', '2s']


def test_hero_cards_of_asiento_hero(asis):
    asis.hero_name = 'Hero'
    state = {'hero_cards': [{'rank': 'Q', 'suit': 'h'},
                            {'rank': '3', 'suit': 'd'}]}
    assert asis._hero_cards_of(state) == ['Qh', '3d']


# ---------------------------------------------------------------------------
# turno del hero (botón o fallback lógico)
# ---------------------------------------------------------------------------

class _DummySM:
    def __init__(self, label=None):
        self.label = label

    def read(self, pil, pid):
        return self.label


class _DummyReader:
    def __init__(self, label=None):
        self.sm = _DummySM(label)


def _live_state(pot=3.0, hero='activo', hero_bet=0.5, p2_bet=1.0):
    return {
        'pot': pot,
        'hero_state': hero,
        'hero_stake': 96.5,
        'hero_bet': hero_bet,
        'p1_state': 'inactivo', 'p1_stake': None, 'p1_bet': 0.0,
        'p2_state': 'activo', 'p2_stake': 40.0, 'p2_bet': p2_bet,
        'p3_state': 'inactivo', 'p3_stake': None, 'p3_bet': 0.0,
        'p4_state': 'inactivo', 'p4_stake': None, 'p4_bet': 0.0,
        'p5_state': 'inactivo', 'p5_stake': None, 'p5_bet': 0.0,
    }


def _con_mano(asis, hero_pos='BTN', street='preflop', actions=None,
              positions=None):
    asis.rec.hand = {
        'hand_id': 'H_TEST', 'current_street': street,
        'streets': {street: {'actions': list(actions or [])}},
    }
    asis.rec._hand_positions = positions or {'hero': hero_pos,
                                             'p2': 'BB'}


def test_hero_act_con_boton_reconocido(asis):
    asis.reader = _DummyReader('igualar')
    assert asis._hero_act(_live_state(), None) is True


def test_hero_act_fallback_reconstruye_turno(asis):
    """Sin OCR de botones, el turno sale de las acciones grabadas."""
    asis.reader = _DummyReader(None)      # botón NO reconocido
    _con_mano(asis, 'BTN', 'preflop', [
        {'pos': 'SB', 'action': 'p', 'amount': 0.5},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
    ])
    assert asis._hero_act(_live_state(), None) is True


def test_hero_act_false_si_ya_actuo(asis):
    """Hero ya hizo check y el rival aún no habla: no le toca."""
    asis.reader = _DummyReader(None)
    _con_mano(asis, 'BTN', 'flop', [
        {'pos': 'BB', 'action': 'x', 'amount': 0.0},
        {'pos': 'BTN', 'action': 'x', 'amount': 0.0},
    ])
    state = _live_state(hero_bet=0.0, p2_bet=0.0)
    assert asis._hero_act(state, None) is False


def test_hero_act_true_tras_apuesta_del_rival(asis):
    """Hero checkeó y el rival apostó: vuelve a ser su turno."""
    asis.reader = _DummyReader(None)
    _con_mano(asis, 'BB', 'flop', [
        {'pos': 'BB', 'action': 'x', 'amount': 0.0},
        {'pos': 'BTN', 'action': 'b', 'amount': 5.0},
    ], positions={'hero': 'BB', 'p2': 'BTN'})
    state = _live_state(hero_bet=0.0, p2_bet=5.0)
    assert asis._hero_act(state, None) is True


def test_hero_act_false_mientras_habla_el_rival(asis):
    """Hero checkeó y el rival todavía no actuó: no le toca."""
    asis.reader = _DummyReader(None)
    _con_mano(asis, 'BB', 'flop', [
        {'pos': 'BB', 'action': 'x', 'amount': 0.0},
    ], positions={'hero': 'BB', 'p2': 'BTN'})
    state = _live_state(hero_bet=0.0, p2_bet=0.0)
    assert asis._hero_act(state, None) is False


def test_hero_act_false_si_fold(asis):
    asis.reader = _DummyReader('igualar')
    assert asis._hero_act(_live_state(hero='inactivo'), None) is False


def test_hero_act_false_si_fold_registrado(asis):
    """El OCR aún lo ve 'activo', pero la mano grabada ya tiene su fold."""
    asis.reader = _DummyReader(None)
    _con_mano(asis, 'BTN', 'preflop', [
        {'pos': 'BTN', 'action': 'f', 'amount': 0.0},
        {'pos': 'BB', 'action': 'p', 'amount': 1.0},
    ])
    assert asis._hero_act(_live_state(), None) is False


def test_state_key_incluye_hand_id(asis):
    from types import SimpleNamespace
    st = _live_state()
    asis.rec = SimpleNamespace(hand=None)
    k1 = asis._state_key(st)
    asis.rec = SimpleNamespace(hand={'hand_id': 'H_42'})
    k2 = asis._state_key(st)
    assert k1 != k2        # mano nueva → siempre reinforma
    asis.rec = SimpleNamespace(hand={'hand_id': 'H_42'})
    assert asis._state_key(st) == k2


def _step_fixture(asis, reco):
    """asis mínima para ejercitar `step` sin modelos ni pantalla."""
    asis.rec = SimpleNamespace(hand=None,
                               process_frame=lambda *a, **k: None)
    asis._observe_stacks = lambda state: None
    asis._state_key = lambda state: 'K'
    asis._no_reco_reason = lambda state: 'motivo'
    asis.recomendacion = lambda *a, **k: reco
    asis.recomendaciones = lambda *a, **k: reco
    asis.last_reco_key = None
    asis.last_reco_reason = None
    asis._last_reco_log = None
    asis.last_state = None
    asis.last_img = None


def test_step_no_marca_estado_si_no_hay_recomendacion(asis):
    """Un None transitorio no debe bloquear el reintento del mismo estado."""
    _step_fixture(asis, None)
    asis.step(_live_state(), None, None, log=lambda _m: None,
              require_turn=False)
    assert asis.last_reco_key is None
    assert asis.last_reco_reason == 'motivo'


def test_step_marca_estado_cuando_hay_recomendacion(asis):
    _step_fixture(asis, object())
    asis.step(_live_state(), None, None, log=lambda _m: None,
              require_turn=False)
    assert asis.last_reco_key == 'K'


def test_step_no_cachea_preview_fuera_del_turno_real(asis):
    from types import SimpleNamespace
    _step_fixture(asis, None)
    asis._next_to_act = lambda state, hero_pid=None: False

    def preview_recommendation(*args, **kwargs):
        return SimpleNamespace(preview=kwargs.get('preview', False))

    asis.recomendacion = preview_recommendation
    result = asis.step(_live_state(), None, None, log=lambda _m: None,
                       require_turn=False)

    assert result.preview is True
    assert asis.last_reco_key is None


def test_step_conserva_abstencion_preflop_sin_convertirla_en_fold(asis):
    # Nodo BB vs 3-bet sin 4B/Call_3B: la cobertura falta y el paso debe
    # conservar la abstención (None), no inventar un fold ni marcar el estado.
    _step_fixture(asis, None)
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'SB', 'action': 'r', 'amount': 8.0},
    ])
    asis.recomendacion = lambda *a, **k: asis._recom_preflop(
        _pf_state(), ['As', 'Ks'], 'BB', 1.0, 5.0, 8.0,
        'TIBURON', 'x', None, False)

    res = asis.step(_live_state(), None, None, log=lambda _m: None,
                    require_turn=False)

    assert res is None
    assert asis.last_reco_key is None
    assert asis.last_reco_reason.startswith('preflop_coverage_unusable:')
    assert 'Call_3B_BB' in asis.last_reco_reason


# ---------------------------------------------------------------------------
# recomendación PREFLOP (matrices data/preflop_matrices.json)
# ---------------------------------------------------------------------------

def _pf_state(btn='p3'):
    return {
        'pot': 1.5, 'btn': btn,
        'hero_state': 'activo', 'hero_stake': 90.4, 'hero_bet': 0.0,
        'hero_cards': [{'rank': '6', 'suit': 'c'}, {'rank': '4', 'suit': 's'}],
        'p1_state': 'activo', 'p1_stake': 109.5, 'p1_bet': 0.0,
        'p2_state': 'activo', 'p2_stake': 59.5, 'p2_bet': 0.0,
        'p3_state': 'activo', 'p3_stake': 101.5, 'p3_bet': 0.0,
        'p4_state': 'activo', 'p4_stake': 53.2, 'p4_bet': 0.5,
        'p5_state': 'activo', 'p5_stake': 59.0, 'p5_bet': 1.0,
    }


def test_recom_preflop_apertura_mano_debil(asis):
    evs = asis._recom_preflop(_pf_state(), ['6c', '4s'], 'UTG', 0.0, 1.5,
                              1.0, 'PEZ', 'x', None, False)
    assert evs is not None and evs.preflop
    assert evs.best()[0] == 'retirar'


def test_recom_preflop_apertura_mano_fuerte(asis):
    evs = asis._recom_preflop(_pf_state(), ['As', 'Ks'], 'BTN', 0.0, 1.5,
                              1.0, 'TIBURON', 'x', None, False)
    assert evs.best()[0] == 'subir'


def test_recom_preflop_facing_apertura_sube(asis):
    asis.rec.hand = {'hand_id': 'T', 'streets': {
        'preflop': {'actions': [
            {'pos': 'BB', 'action': 'b', 'amount': 1.0},
            {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        ]}}}
    evs = asis._recom_preflop(_pf_state(), ['As', 'Ks'], 'BB', 0.0, 2.0,
                              2.5, 'TIBURON', 'x', None, False)
    assert evs.best()[0] == 'subir'


def test_recom_preflop_bb_pasa_sin_raise(asis):
    evs = asis._recom_preflop(_pf_state(), ['6c', '4s'], 'BB', 1.0, 1.5,
                              0.0, 'PEZ', 'x', None, False)
    assert evs.best()[0] == 'pasar'


def _pf_hand(actions):
    asis = None  # placeholder; se asigna en cada test
    return {'hand_id': 'T', 'streets': {'preflop': {'actions': actions}}}


def test_recom_preflop_vs_limp_rol(asis):
    # ROL significa raise over limpers: AKs en ROL_MP tiene frecuencia 100%
    # de subir, no de over-limpear.
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'c', 'amount': 1.0},
    ])
    evs = asis._recom_preflop(_pf_state(), ['As', 'Ks'], 'MP', 0.0, 1.0,
                              1.0, 'PEZ', 'x', None, False)
    assert evs.best()[0] == 'subir'
    assert evs.ev == {'subir': 1.0}


def test_recom_preflop_limp_bb_check_o_subir(asis):
    # Limp delante y hero en BB: ROL_BB 87o=0 → pasar; JTs=1 → subir (iso).
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'c', 'amount': 1.0},
    ])
    evs = asis._recom_preflop(_pf_state(), ['8c', '7h'], 'BB', 1.0, 1.0,
                              0.0, 'PEZ', 'x', None, False)
    assert evs.best()[0] == 'pasar'
    evs2 = asis._recom_preflop(_pf_state(), ['Jc', 'Ts'], 'BB', 1.0, 1.0,
                               0.0, 'PEZ', 'x', None, False)
    assert evs2.best()[0] == 'subir'


def test_recom_preflop_rol_fold_binario(asis):
    # Politica restringida ROL_FOLD: la tabla ROL_MP da 0% de raise para 87o.
    # Al ser binaria, el residuo se resuelve como fold explicito; no se
    # inventa over-limp ni call.
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'c', 'amount': 1.0},
    ])
    evs = asis._recom_preflop(_pf_state(), ['8c', '7h'], 'MP', 0.0, 1.0,
                              1.0, 'PEZ', 'x', None, False)
    assert evs is not None
    assert evs.ev == {'retirar': 1.0}
    assert evs.best()[0] == 'retirar'
    assert asis.last_preflop_abstention is None


def test_recom_preflop_vs_5bet_call(asis):
    # 4 raises del rival → 5-bet: Call_5B_CO_vs_SB AKs = 1 → igualar
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        # CO ya actuó: la acción vuelve a él tras las subidas de UTG/SB.
        {'pos': 'CO', 'action': 'c', 'amount': 2.5},
        {'pos': 'SB', 'action': 'r', 'amount': 8.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 20.0},
        {'pos': 'SB', 'action': 'r', 'amount': 65.0},
    ])
    evs = asis._recom_preflop(_pf_state(), ['As', 'Ks'], 'CO', 0.0, 5.0,
                              65.0, 'TIBURON', 'x', None, False)
    assert evs.best()[0] == 'igualar'


def test_recom_preflop_sb_vs_btn_call_or_provisional(asis):
    # Politica provisional Call_OR_SB: SB vs apertura BTN usa pot odds/stack.
    # AKs: precio 2.5/(2.0+2.5)=0.556 > 0.40 -> fold.
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'BTN', 'action': 'r', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(_pf_state(), ['As', 'Ks'], 'SB', 0.0, 2.0,
                              2.5, 'TIBURON', 'x', None, False,
                              effective_stack=90.0)
    assert evs is not None
    assert evs.decision_scope == 'preflop'
    assert evs.ev == {'retirar': 1.0}
    assert evs.model_evidence['policy'] == (
        'preflop_policy:provisional:call_or_sb_pot_odds_v2')
    assert asis.last_preflop_abstention is None


def test_recom_preflop_bb_sin_call_3bet_se_abstiene(asis):
    # BB frente a un 3-bet: faltan 4B_BB_* y Call_3B_BB_* → se abstiene.
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'SB', 'action': 'r', 'amount': 8.0},
    ])
    evs = asis._recom_preflop(_pf_state(), ['As', 'Ks'], 'BB', 1.0, 5.0,
                              8.0, 'TIBURON', 'x', None, False)
    assert evs is None
    assert asis.last_reco_reason.startswith('preflop_coverage_unusable:')
    assert 'Call_3B_BB' in asis.last_reco_reason


def test_recom_preflop_3b_no_binario_se_abstiene(asis):
    # Politica restringida 3B_FOLD: 44 vs apertura MP en BB tiene 3B=0.25.
    # Una frecuencia no binaria no define la política 3-bet/fold, así que se
    # abstiene en vez de inventar un call o normalizar el residuo.
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'MP', 'action': 'r', 'amount': 2.5},
    ])
    evs = asis._recom_preflop(_pf_state(), ['4c', '4d'], 'BB', 1.0, 3.5,
                              2.5, 'TIBURON', 'x', None, False)
    assert evs is None
    assert asis.last_reco_reason == (
        'preflop_distribution_incomplete:'
        '3B_BB_non_binary_value=0.250')
    assert asis.last_preflop_abstention is not None


def test_diagnostico_abstencion_preflop_categoriza_y_cuenta(asis):
    # El contador es diagnóstico y en memoria: no cambia la abstención.
    asis.rec.hand = _pf_hand([
        {'pos': 'BB', 'action': 'b', 'amount': 1.0},
        {'pos': 'MP', 'action': 'r', 'amount': 2.5},
    ])
    assert asis._recom_preflop(
        _pf_state(), ['4c', '4d'], 'BB', 1.0, 3.5, 2.5,
        'TIBURON', 'x', None, False) is None
    summary = asis.abstention_summary()
    assert summary['total'] == 1
    assert summary['by_category'] == {'strategic': 1}
    assert summary['by_node'] == {'preflop': 1}
    row = summary['rows'][0]
    assert row['hero_pos'] == 'BB'
    assert row['street'] == 'preflop'
    assert row['facing'] == 'open'
    assert row['reason'].startswith('preflop_distribution_incomplete:')


def test_diagnostico_abstencion_separa_cobertura_e_integridad(asis):
    asis._record_abstention(
        'postflop', 'multiway_no_soportado: 2 rivales',
        hero_pos='BTN', street='flop', facing='bet')
    asis._record_abstention(
        'postflop', 'multiway_no_soportado: 2 rivales',
        hero_pos='BTN', street='flop', facing='bet')
    asis._record_abstention(
        'preflop', 'preflop_coverage_unusable:Call_OR_SB_vs_BTN',
        hero_pos='SB', street='preflop', facing='open')
    asis._record_abstention(
        'postflop', 'postflop_range_incomplete:missing_likelihood',
        hero_pos='BB', street='turn', facing='none')
    asis._record_abstention(
        'preflop', 'preflop_sequence_unresolved:unknown',
        hero_pos='CO', street='preflop', facing=None)
    summary = asis.abstention_summary()
    assert summary['total'] == 5
    assert summary['by_category'] == {'coverage': 4, 'integrity': 1}
    assert summary['by_node'] == {'preflop': 2, 'postflop': 3}
    assert summary['by_reason']['multiway_no_soportado: 2 rivales'] == 2


# ---------------------------------------------------------------------------
# congelar la mano del hero: fuente de verdad = cartas al inicio de la mano
# ---------------------------------------------------------------------------

def test_recomendacion_usa_cartas_inicio_no_ocr():
    import recorder_live as rl
    from recorder_live import LiveRecorder
    from motor.asistente_live import Asistente

    a = Asistente.__new__(Asistente)
    a.models = None
    a.oracle = None
    a.rec = LiveRecorder()
    a.verbose = False
    a.live_stacks = {}
    a._last_seen_stake = {}
    a.runout = False
    a.hero_name = 'Jarduan'

    prev = dict(rl.PLAYER_NAMES)
    rl.PLAYER_NAMES['p4'] = 'Jarduan'
    try:
        # La mano registrada al inicio congela 'AhKd'; el OCR del frame
        # (p4_cards) está corrupto, como tras un fold.
        a.rec.hand = {
            'hand_id': 'H_X',
            'players': [
                {'_id': 'p4', 'pos': 'BTN', 'name': 'Jarduan',
                 'cards': 'AhKd', 'active': True},
                {'_id': 'p1', 'pos': 'UTG', 'name': 'P1',
                 'cards': '', 'active': True},
            ],
            'streets': {'preflop': {'actions': []}},
            'current_street': 'preflop',
        }
        a.rec._hand_positions = {'p4': 'BTN', 'p1': 'UTG'}
        state = {
            'hero_cards': [{'rank': '8', 'suit': 'c'}, {'rank': '4', 'suit': 's'}],
            'p4_cards': [{'rank': '2', 'suit': 'd'}, {'rank': '9', 'suit': 'h'}],
            'p4_state': 'activo', 'p4_stake': 90.0, 'p4_bet': 0.0,
            'hero_state': 'inactivo',
            'p1_state': 'activo', 'p1_stake': 100.0, 'p1_bet': 0.0,
            'p2_state': 'inactivo', 'p3_state': 'inactivo',
            'p5_state': 'inactivo',
            'pot': 1.5, 'btn': 'p3',
        }
        got = []
        res = a.recomendacion(state, verbose=False,
                              on_reco=lambda t, e, s, l: got.append((e, s)))
        assert res is not None
        assert got, 'on_reco no se invocó'
        assert got[0][1].hero_codes == ('Ah', 'Kd')
    finally:
        rl.PLAYER_NAMES.update(prev)
        rl.PLAYER_NAMES.pop('p4', None)
        for k in list(rl.PLAYER_NAMES):
            if k == 'p4':
                del rl.PLAYER_NAMES[k]


def test_recom_preflop_sorteo_ponderado(asis):
    # OR_CO 98s = 0.5 → subir/retirar 50/50; 401 muestras (seed distinta, stream
    # fijo y reproducible) deben reproducir ~los pesos, no el argmax seco.
    asis.rec.hand = None
    n = 401
    subir = sum(
        1 for s in range(n)
        if asis._recom_preflop(_pf_state(), ['9s', '8s'], 'CO', 0.0, 1.5,
                               1.0, 'PEZ', 'x', None, False,
                               seed=s).chosen == 'subir')
    frac = subir / n
    assert 0.40 <= frac <= 0.60, f'frac={frac:.3f}'


def test_recom_preflop_seed_determinista(asis):
    import random
    asis.rec.hand = None
    seq = [asis._recom_preflop(_pf_state(), ['9s', '8s'], 'CO', 0.0, 1.5,
                               1.0, 'PEZ', 'x', None, False,
                               seed=s).chosen for s in range(10)]
    seq2 = [asis._recom_preflop(_pf_state(), ['9s', '8s'], 'CO', 0.0, 1.5,
                                1.0, 'PEZ', 'x', None, False,
                                seed=s).chosen for s in range(10)]
    assert seq == seq2


def test_villain_id_mayor_stack_activo(asis):
    state = {
        'hero_state': 'activo',
        'p1_state': 'activo', 'p1_stake': 40.0,
        'p2_state': 'activo', 'p2_stake': 90.0,
        'p3_state': 'inactivo', 'p3_stake': 200.0,
    }
    assert asis._villain_id(state) == 'p2'


def test_villain_id_elige_agresor_cuando_enfrenta_apuesta(asis):
    # p4 (BTN corto) apostó 5.0 y p2 (pila grande pasiva) solo igualó:
    # el rival para recomendar es el agresor p4, no el de mayor stack.
    state = {
        'hero_state': 'activo', 'hero_bet': 3.1,
        'p2_state': 'activo', 'p2_stake': 112.0, 'p2_bet': 3.1,
        'p4_state': 'activo', 'p4_stake': 38.2, 'p4_bet': 8.1,
    }
    assert asis._villain_id(state) == 'p4'


def test_villain_id_mayor_stack_si_hero_apuesta(asis):
    # el hero ya pagó todo: nadie le debe → rival principal = mayor stack
    state = {
        'hero_state': 'activo', 'hero_bet': 8.1,
        'p2_state': 'activo', 'p2_stake': 112.0, 'p2_bet': 8.1,
        'p4_state': 'activo', 'p4_stake': 38.2, 'p4_bet': 8.1,
    }
    assert asis._villain_id(state) == 'p2'


def test_villain_id_none_sin_rivales(asis):
    state = {'hero_state': 'activo',
             'p1_state': 'inactivo', 'p2_state': 'inactivo',
             'p3_state': 'inactivo', 'p4_state': 'inactivo',
             'p5_state': 'inactivo'}
    assert asis._villain_id(state) is None


# ---------------------------------------------------------------------------
# rango inicial del rival según su preflop
# ---------------------------------------------------------------------------

def _hand_with_preflop(actions):
    return {'streets': {'preflop': {'actions': actions}}}


def test_preflop_spot_open():
    h = _hand_with_preflop([{'pos': 'UTG', 'action': 'b', 'amount': 3.0}])
    assert _preflop_spot(h, 'UTG') == ('no_raise', 'open')


def test_preflop_spot_call():
    h = _hand_with_preflop([
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'MP', 'action': 'c', 'amount': 2.5}])
    assert _preflop_spot(h, 'MP') == ('facing_open', 'call_open')


def test_preflop_spot_3bet():
    h = _hand_with_preflop([
        {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
        {'pos': 'CO', 'action': 'r', 'amount': 9.0}])
    assert _preflop_spot(h, 'CO') == ('facing_open', '3bet')


def test_preflop_spot_bb_check():
    h = _hand_with_preflop([{'pos': 'BB', 'action': 'x', 'amount': 0.0}])
    assert _preflop_spot(h, 'BB') == ('no_raise', 'bb_check')


def test_preflop_spot_sin_accion_open():
    assert _preflop_spot(None, 'UTG') == (None, None)


# ---------------------------------------------------------------------------
# acciones postflop del rival → (street, facing, action)
# ---------------------------------------------------------------------------

def _hand(values):
    return {'streets': values}


def test_villain_postflop_flop_cbet():
    h = _hand({'preflop': {'actions': [{'pos': 'BTN', 'action': 'b',
                                        'amount': 2.0}]},
               'flop': {'actions': [{'pos': 'BTN', 'action': 'b',
                                     'amount': 3.0},
                                    {'pos': 'BB', 'action': 'c',
                                     'amount': 3.0}]}})
    acts = _villain_postflop_actions(h, 'BB')
    assert acts == [('flop', 'cbet', 'c', '')]


def test_villain_postflop_multis_turn():
    h = _hand({'preflop': {'actions': [{'pos': 'UTG', 'action': 'b',
                                        'amount': 2.0}]},
               'flop': {'actions': [{'pos': 'UTG', 'action': 'b',
                                      'amount': 3.0}]},
               'turn': {'actions': [{'pos': 'UTG', 'action': 'b',
                                      'amount': 6.0},
                                     {'pos': 'MP', 'action': 'c',
                                      'amount': 6.0}]}})
    acts = _villain_postflop_actions(h, 'MP')
    assert acts == [('turn', 'barrel', 'c', '')]


def test_villain_postflop_con_facing_raise():
    h = _hand({'preflop': {'actions': [{'pos': 'BB', 'action': 'b',
                                        'amount': 1.0}]},
               'flop': {'actions': [{'pos': 'MP', 'action': 'b',
                                     'amount': 3.0},
                                    {'pos': 'BB', 'action': 'r',
                                     'amount': 9.0}]}})
    acts = _villain_postflop_actions(h, 'BB')
    # el rival (agresor preflop) vio el DONK de MP (bote subido por BB) y subió
    assert acts == [('flop', 'donk', 'r', '')]


def test_villain_postflop_sin_mano():
    assert _villain_postflop_actions(None, 'MP') == []


def test_villain_postflop_lead_donk_bote_subido():
    h = _hand({'preflop': {'actions': [{'pos': 'CO', 'action': 'b',
                                        'amount': 2.5}]},
               'flop': {'actions': [{'pos': 'MP', 'action': 'b', 'amount': 3.0},
                                     {'pos': 'CO', 'action': 'c', 'amount': 3.0}]}})
    acts = _villain_postflop_actions(h, 'CO')
    # MP lideró el flop sin ser agresor preflop, en bote subido → DONK
    assert acts == [('flop', 'donk', 'c', '')]


def test_villain_postflop_lead_propia_facing_none():
    h = _hand({'preflop': {'actions': [{'pos': 'CO', 'action': 'b',
                                        'amount': 2.5}]},
               'flop': {'actions': [{'pos': 'MP', 'action': 'b', 'amount': 3.0},
                                     {'pos': 'CO', 'action': 'f', 'amount': 0.0}],
                        'board': ['Qh', '7s', '2c']},
               'turn': {'actions': [{'pos': 'MP', 'action': 'b', 'amount': 6.0}],
                        'board': ['3d']}})
    acts = _villain_postflop_actions(h, 'MP')
    # la APUESTA PROPIA del rival (lead) siempre etiqueta facing 'none'
    # (paridad con observations), nunca ''
    assert acts == [('flop', 'none', 'b', 'Qh,7s,2c'), ('turn', 'none', 'b', '3d')]


def test_villain_postflop_limp_no_donk():
    h = _hand({'preflop': {'actions': [{'pos': 'UTG', 'action': 'x',
                                        'amount': 0.0},
                                        {'pos': 'BB', 'action': 'x',
                                         'amount': 0.0}]},
               'flop': {'actions': [{'pos': 'MP', 'action': 'b', 'amount': 2.0},
                                     {'pos': 'UTG', 'action': 'c', 'amount': 2.0}]}})
    # bote LIMPEADO: el lead de MP es un 'bet' genérico, NO un donk
    assert _villain_postflop_actions(h, 'UTG') == [('flop', 'bet', 'c', '')]


def test_hero_bet_facing_donk():
    # hero lidera sin ser iniciador, en bote subido (flop/turn) → el rival
    # ve un 'donk'; en bote limpeado sigue siendo 'bet'
    assert _hero_bet_facing('flop', False, True) == 'donk'
    assert _hero_bet_facing('turn', False, True) == 'donk'
    assert _hero_bet_facing('flop', True, True) == 'cbet'
    assert _hero_bet_facing('turn', True, True) == 'barrel'
    assert _hero_bet_facing('flop', False, False) == 'bet'
    assert _hero_bet_facing('river', False, True) == 'bet'


def _obs_pairs(hand, pos):
    from motor.observations import extract_hand
    out = []
    for o in extract_hand(hand):
        if o.pos != pos or o.street == 'preflop':
            continue
        # Usar el board de la calle del hand, no el acumulado
        streets = hand.get('streets', {})
        board_list = streets.get(o.street, {}).get('board', []) or []
        board_str = ','.join(str(c) for c in board_list)
        out.append((o.street, o.facing, o.action, board_str))
    return out


def test_paridad_train_serve_labels_donk():
    # MISMA mano → observations (train) y _villain_postflop_actions (serve)
    # etiquetan el fighting del rival con las mismas celdas (anti-skew).
    hand = {
        'hand_id': 'H_PARR',
        'players': [{'pos': 'CO', 'name': 'CO', 'cards': ''},
                    {'pos': 'MP', 'name': 'MP', 'cards': ''},
                    {'pos': 'BB', 'name': 'BB', 'cards': ''}],
        'streets': {
            'preflop': {'actions': [
                {'pos': 'BB', 'action': 'b', 'amount': 1.0},
                {'pos': 'MP', 'action': 'c', 'amount': 1.0},
                {'pos': 'CO', 'action': 'r', 'amount': 3.5}]},
            'flop': {'actions': [
                {'pos': 'BB', 'action': 'x', 'amount': 0.0},
                {'pos': 'MP', 'action': 'b', 'amount': 4.0},
                {'pos': 'CO', 'action': 'c', 'amount': 4.0}],
                'board': ['Qh', '7s', '2c']},
            'turn': {'actions': [
                {'pos': 'MP', 'action': 'b', 'amount': 9.0},
                {'pos': 'BB', 'action': 'f', 'amount': 0.0},
                {'pos': 'CO', 'action': 'r', 'amount': 22.0}],
                'board': ['3d']},
        },
    }
    for vpos in ('MP', 'CO', 'BB'):
        assert _obs_pairs(hand, vpos) == _villain_postflop_actions(hand, vpos)


# ---------------------------------------------------------------------------
# reglas postflop en la recomendación (pegar.txt §21/§22)
# ---------------------------------------------------------------------------

def test_recomendacion_postflop_filtra_por_reglas():
    import numpy as np
    from recorder_live import LiveRecorder
    from motor.asistente_live import Asistente

    class _Rng:
        def prob_vec(self, perfil, spot, action, pos=None, villain_pos=''):
            return np.ones(1326, dtype=np.float32)

    class _Ora:
        def p_action(self, *a, **k):
            return None

    class _Pf:
        _oracle = _Ora()

        def prob_vec(self, *a, **k):
            return np.ones(1326, dtype=np.float32)

        def evidence_for_vector(self, profile, street, facing, board, action):
            return {'buckets': [
                {'bucket': i, 'observation_count': 0,
                 'prior_evidence': {'source': 'por_facing',
                                    'distribution_available': True,
                                    'support_observations': 5}}
                for i in range(5)]}

    a = Asistente.__new__(Asistente)
    a.models = SimpleNamespace(range_model=_Rng(), postflop_model=_Pf())
    a.oracle = _Ora()
    a.rec = LiveRecorder()
    a.verbose = False
    a.live_stacks = {}
    a._last_seen_stake = {}
    a.runout = False

    # Mano: hero abre preflop (iniciador §3); p1 solo iguala y checkea el
    # flop → la regla deja cbet (check/bet_25 en board Q72r, DRY) en vez de
    # evaluar todas las apuestas.
    a.rec.hand = {
        'hand_id': 'H_X', 'btn_player': 'p3',
        'streets': {
            'preflop': {'actions': [
                {'pos': 'UTG', 'action': 'r', 'amount': 2.5},
                {'pos': 'BB', 'action': 'c', 'amount': 2.5}]},
            'flop': {'actions': []},
            'turn': {'actions': []},
            'river': {'actions': []},
        },
        'current_street': 'flop',
    }
    a.rec._hand_positions = {'hero': 'UTG', 'p1': 'BB',
                             'p2': 'BTN', 'p3': 'BTN', 'p4': 'BTN', 'p5': 'BTN'}
    state = {
        'hero_cards': [{'rank': 'A', 'suit': 's'}, {'rank': 'K', 'suit': 'd'}],
        'community': [{'rank': 'Q', 'suit': 'h'},
                      {'rank': '7', 'suit': 's'}, {'rank': '2', 'suit': 'c'}],
        'pot': 12.5,
        'hero_state': 'activo', 'hero_stake': 85.0, 'hero_bet': 1.0,
        'p1_state': 'activo', 'p1_stake': 90.0, 'p1_bet': 0.0,
        'p2_state': 'inactivo', 'p3_state': 'inactivo',
        'p4_state': 'inactivo', 'p5_state': 'inactivo',
    }
    evs = a.recomendacion(state, verbose=False)
    assert evs is not None
    assert evs.spot == 'cbet'
    assert 'bet_25' in evs.ev
    assert 'bet_50' not in evs.ev          # §21: solo candidatas
    assert 'bet_66' not in evs.ev
    assert 'all_in' not in evs.ev
    assert evs.chosen in ('check', 'bet_25')
    assert 'c-bet' in getattr(evs, 'rule_note', '')


# ---------------------------------------------------------------------------
# segundo hero (multi-heroe)
# ---------------------------------------------------------------------------

def _cards(*codes):
    """['As','Kd'] -> [{'rank':'A','suit':'s'}, ...] (formato del state)."""
    return [{'rank': c[0], 'suit': c[1]} for c in codes]


def test_heroes_conocidos_detecta_segundo_hero(asis):
    """Un jugador activo con cartas conocidas es un hero más."""
    state = {'hero_state': 'activo', 'hero_cards': _cards('As', 'Kd'),
             'p1_state': 'activo', 'p1_cards': _cards('7c', '2s'),
             'p2_state': 'activo', 'p2_cards': _cards('Qh', 'Jh'),
             'p3_state': 'inactivo', 'p3_cards': _cards('2d', '3d')}
    heroes = asis._heroes_conocidos(state)
    pids = [p for p, _ in heroes]
    assert pids[0] == asis._hero_pid()      # el principal va primero
    assert 'p1' in pids and 'p2' in pids
    assert 'p3' not in pids                 # inactivo: no juega


def test_heroes_conocidos_ignora_sin_cartas(asis):
    """Activo pero sin cartas conocidas sigue siendo villano posible."""
    state = {'hero_state': 'activo', 'hero_cards': _cards('As', 'Kd'),
             'p1_state': 'activo', 'p1_cards': _cards('7c', '2s'),
             'p2_state': 'activo', 'p2_bet': 0.0, 'p2_stake': 90.0}
    pids = [p for p, _ in asis._heroes_conocidos(state)]
    assert pids == [asis._hero_pid(), 'p1']


def test_villain_excluye_heroes_conocidos(asis):
    """El segundo hero no puede ser villano del hero principal."""
    state = {'hero_state': 'activo', 'hero_bet': 0.0, 'hero_stake': 100.0,
             'p1_state': 'activo', 'p1_stake': 500.0, 'p1_bet': 0.0,
             'p2_state': 'activo', 'p2_stake': 50.0, 'p2_bet': 0.0}
    # sin excluirlo, p1 (mayor stack) sería el rival
    assert asis._villain_id(state, known_pids=['p1']) == 'p2'


def _asis_postflop(asis):
    """Asistente con modelos y mano en curso, listo para calcular EV."""
    import numpy as np

    class _Rng:
        def prob_vec(self, *a, **k):
            return np.ones(1326, dtype=np.float32)

    class _Pf:
        def prob_vec(self, *a, **k):
            return np.ones(1326, dtype=np.float32)

        def evidence_for_vector(self, profile, street, facing, board, action):
            return {'buckets': [
                {'bucket': i, 'observation_count': 0,
                 'prior_evidence': {'source': 'por_facing',
                                    'distribution_available': True,
                                    'support_observations': 5}}
                for i in range(5)]}

    class _Ora:
        def p_action(self, *a, **k):
            return None

    asis.models = SimpleNamespace(range_model=_Rng(), postflop_model=_Pf())
    asis.oracle = _Ora()
    asis.runout = False
    asis.rec.hand = {
        'hand_id': 'H_Y', 'btn_player': 'p2',
        'streets': {
            'preflop': {'actions': [
                {'pos': 'UTG', 'action': 'b', 'amount': 2.5},
                {'pos': 'BTN', 'action': 'c', 'amount': 2.5}]},
            'flop': {'actions': []},
            'turn': {'actions': []},
            'river': {'actions': []},
        },
        'current_street': 'flop',
    }
    asis.rec._hand_positions = {'hero': 'UTG', 'p1': 'MP',
                                'p2': 'BTN', 'p3': 'SB', 'p4': 'BB',
                                'p5': 'BB'}
    return asis


def _estado_dos_heroes():
    return {
        'hero_cards': _cards('As', 'Kd'),
        'p1_cards': _cards('7c', '2s'),
        'community': _cards('Qh', '9d', '3c'),
        'pot': 25.0,
        'hero_state': 'activo', 'hero_stake': 85.0, 'hero_bet': 0.0,
        'p1_state': 'activo', 'p1_stake': 85.0, 'p1_bet': 0.0,
        'p2_state': 'activo', 'p2_stake': 90.0, 'p2_bet': 5.0,
        'p3_state': 'inactivo', 'p4_state': 'inactivo', 'p5_state': 'inactivo',
    }


def test_recomendaciones_dos_heroes(asis):
    """Dos heroes conocidos y un tercer activo requieren MW no soportado."""
    _asis_postflop(asis)
    res = asis.recomendaciones(_estado_dos_heroes(), verbose=False)
    assert res == []
    assert asis.last_reco_abstention['status'] == 'no_recommendation'
    assert 'multiway_no_soportado' in asis.last_reco_reason


def test_recomendaciones_bloquea_cartas_del_otro_hero(asis):
    """Las cartas del segundo hero salen del rango del villano."""
    otros = asis._otros_heroes(_estado_dos_heroes(), asis._hero_pid(),
                               ['Qh', '9d', '3c'])
    assert sorted(otros) == ['2s', '7c']


def test_recomendacion_simple_no_recomienda_al_villano(asis):
    """`recomendacion()` bloquea la falsa EvTable HU en un spot MW."""
    _asis_postflop(asis)
    evs = asis.recomendacion(_estado_dos_heroes(), verbose=False)
    assert evs is None
    assert 'multiway_no_soportado' in asis.last_reco_reason


# ---------------------------------------------------------------------------
# reglas de elegibilidad y villano por hero
# ---------------------------------------------------------------------------

def test_sin_heroes_activos_no_hay_recomendacion(asis):
    """Ambos inactivos: [] y no se calcula nada. El registro sigue aparte."""
    state = _estado_dos_heroes()
    state['hero_state'] = 'inactivo'
    state['p1_state'] = 'inactivo'
    assert asis.recomendaciones(state, verbose=False) == []


def test_showdown_no_recomienda_a_ninguno(asis):
    """En showdown no hay decisión abierta: aunque se conozcan las cartas,
    nadie recibe recomendación (el recorder tampoco capta el showdown)."""
    _asis_postflop(asis)
    state = _estado_dos_heroes()
    state['hero_state'] = 'inactivo'
    state['p1_state'] = 'inactivo'
    # las cartas siguen conocidas...
    assert state['hero_cards'] and state['p1_cards']
    # ...pero no hay heroes elegibles
    assert asis._heroes_conocidos(state) == []
    assert asis.recomendaciones(state, verbose=False) == []


def test_cards_known_but_folded_still_block(asis):
    """Un jugador conocido que se ha folded sigue excluida del rango.

    Conocer una carta la hace imposible para cualquier villano, se
    recomiende o no a su dueño.
    """
    state = _estado_dos_heroes()
    state['p1_state'] = 'inactivo'          # p1 se folded
    # p1 ya no es hero elegible...
    pids = [p for p, _ in asis._heroes_conocidos(state)]
    assert 'p1' not in pids
    # ...pero sus cartas siguen bloqueando
    bloqueantes = asis._cartas_bloqueantes(state)
    assert sorted(bloqueantes) == ['2s', '7c']


def test_villain_por_hero_es_relativo_a_cada_uno(asis):
    """Cada hero enfrenta al agresor que le corresponde a ÉL.

    La selección es relativa a la apuesta de ESE hero. El segundo hero no
    ha apostar, así que la mayor apuesta (20 de p2) está por encima y su
    agresor es p2. El hero principal ya tiene 30, por encima de todo: no
    hay agresor y cae al fallback por stack, que da p3 (el mayor stack).

    El mismo estado produce villanos DISTINTOS según el hero, lo que
    demuestra que la selección no es global.
    """
    hp = asis._hero_pid()
    state = {}
    state[f'{hp}_state'] = 'activo'
    state[f'{hp}_bet'] = 30.0
    state[f'{hp}_stake'] = 100.0
    state['p1_state'] = 'activo'
    state['p1_bet'] = 0.0
    state['p1_stake'] = 70.0
    state['p2_state'] = 'activo'
    state['p2_bet'] = 20.0
    state['p2_stake'] = 60.0
    state['p3_state'] = 'activo'
    state['p3_bet'] = 5.0
    state['p3_stake'] = 90.0
    heroes = [hp, 'p1']

    v_p1 = asis._villain_id(state, hero_pid='p1', known_pids=heroes)
    v_hp = asis._villain_id(state, hero_pid=hp, known_pids=heroes)

    assert v_p1 == 'p2'      # agresor: apuesta mayor por encima de la suya
    assert v_hp == 'p3'      # fallback por stack: 30 supera cualquier bet
    assert v_p1 != v_hp


def test_villain_excluye_a_todos_los_heroes_conocidos(asis):
    """Ningún hero conocido puede salir como rival de otro."""
    state = {
        'hero_state': 'activo', 'hero_bet': 0.0, 'hero_stake': 100.0,
        'p1_state': 'activo', 'p1_bet': 0.0, 'p1_stake': 100.0,
        'p2_state': 'activo', 'p2_bet': 50.0, 'p2_stake': 90.0,
    }
    v = asis._villain_id(state, hero_pid='hero', known_pids=['hero', 'p1'])
    assert v == 'p2'


def test_alguna_hero_act_false_sin_heroes_activos(asis):
    """Si ningún hero activo tiene decisión abierta, no se recomienda."""
    state = _estado_dos_heroes()
    state['hero_state'] = 'inactivo'
    state['p1_state'] = 'inactivo'
    assert asis._heroes_conocidos(state) == []


def test_jerarquia_no_mete_al_hero_en_pendientes(asis):
    """P0: pids y posiciones son espacios distintos.

    Comparar un PID con la POS del hero hacía que la condición fuera
    siempre verdadera, y el hero acababa en su propia lista de
    pendientes.
    """
    asis.rec._hand_positions = {'hero': 'BTN', 'p1': 'UTG', 'p2': 'CO'}
    state = {'p1_state': 'activo', 'p1_stake': 90.0, 'p1_bet': 0.0,
             'p2_state': 'activo', 'p2_stake': 90.0, 'p2_bet': 0.0,
             'p3_state': 'activo', 'p3_stake': 90.0, 'p3_bet': 0.0,
             'p4_state': 'inactivo', 'p5_state': 'inactivo',
             'community': _cards('Qh', '7s', '2c')}
    asis.rec.hand = {
        'hand_id': 'H_J', 'streets': {
            'flop': {'actions': [{'pos': 'UTG', 'action': 'x'},
                                 {'pos': 'CO', 'action': 'x'}]},
            'turn': {'actions': []}, 'river': {'actions': []}},
        'current_street': 'flop'}
    jer = asis._jerarquia('hero', state)
    assert jer is not None
    assert 'BTN' not in jer['pending']
    assert 'hero' not in jer['pending']
    # UTG y CO ya actuaron en el flop: no son pendientes
    assert 'UTG' not in jer['pending']
    assert 'CO' not in jer['pending']


def test_jerarquia_excluye_al_hero_aunque_pos_of_falle(asis, monkeypatch):
    """Defensa en profundidad: el hero se excluye por PID y por posición.

    Si `_pos_of` devolviera una posición distinta de la real para el hero
    (OCR, posición sin asignar), el filtro por PID lo seguiría excluyendo.
    Antes esto era una afirmación sobre el texto del fuente; aquí se
    comprueba lo que hace.
    """
    asis.rec._hand_positions = {'hero': 'BTN', 'p1': 'UTG', 'p2': 'CO'}
    state = {'p1_state': 'activo', 'p2_state': 'activo',
             'p3_state': 'activo',
             'community': _cards('Qh', '7s', '2c')}
    asis.rec.hand = {
        'hand_id': 'H_DEF', 'streets': {
            'flop': {'actions': [{'pos': 'MP', 'action': 'b'}]},
            'turn': {'actions': []}, 'river': {'actions': []}},
        'current_street': 'flop'}

    real = asis._pos_of

    def pos_of_roto(pid, state_):
        if pid == 'hero':
            return 'SB'          # posicion incorrecta para el hero
        return real(pid, state_)

    monkeypatch.setattr(asis, '_pos_of', pos_of_roto)
    jer = asis._jerarquia('hero', state)

    assert jer is not None
    # 'SB' es la posicion que el hero "tendria" segun el fallo: si el filtro
    # por PID no existiera, entraria como pendiente.
    assert 'SB' not in jer['pending'], (
        'el hero debe excluirse por PID aunque _pos_of falle: %s'
        % jer['pending'])


def test_jerarquia_pasa_activos_y_no_pendientes(asis):
    """Lo que `_jerarquia` DECLARA son los activos; el filtro es canónico."""
    asis.rec._hand_positions = {'hero': 'BTN', 'p1': 'UTG', 'p2': 'CO'}
    state = {'p1_state': 'activo', 'p2_state': 'activo',
             'p3_state': 'inactivo',
             'community': _cards('Qh', '7s', '2c')}
    asis.rec.hand = {
        'hand_id': 'H_ACT', 'streets': {
            'flop': {'actions': [{'pos': 'UTG', 'action': 'x'}]},
            'turn': {'actions': []}, 'river': {'actions': []}},
        'current_street': 'flop'}
    jer = asis._jerarquia('hero', state)
    assert jer['pending_known'] is True
    # UTG activo y ya actuado; CO activo y sin actuar; p3 inactivo
    assert jer['pending'] == ['CO']


def test_jerarquia_registra_ronda_que_vuelve(asis):
    """P0: si el hero actuó primero y vuelven aتربirle, el agresor
    posterior es el rival principal, no un pendiente."""
    asis.rec._hand_positions = {'hero': 'BTN', 'p1': 'MP', 'p2': 'CO'}
    state = {'p1_state': 'activo', 'p2_state': 'activo',
             'p3_state': 'activo',
             'community': _cards('Qh', '7s', '2c')}
    asis.rec.hand = {
        'hand_id': 'H_K', 'streets': {
            'flop': {'actions': [{'pos': 'BTN', 'action': 'x'},
                                 {'pos': 'CO', 'action': 'b'},
                                 {'pos': 'MP', 'action': 'r'}]},
            'turn': {'actions': []}, 'river': {'actions': []}},
        'current_street': 'flop'}
    jer = asis._jerarquia('hero', state)
    assert jer['main'] == 'MP'
    assert 'MP' not in jer['pending']
    assert 'CO' not in jer['pending']
