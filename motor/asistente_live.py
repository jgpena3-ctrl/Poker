"""asistente_live.py — asistente de póker en vivo (2 perfiles: PEZ/TIBURON).

Pipeline en cada pantallazo (polling ~0.5 s):
    capture_live.capture()
        → lectores (cartas hero + community, stacks, bets, bote, BTN, estados)
        → rango rival por identidad histórica exacta o prior general:
            rango preflop (grid 13×13 por perfil) + blockers (hero+board)
            + actualizaciones postflop con P(A|H, street, facing) del rival
        → Situation (equity, SPR, pot-odds, textura)
        → EV por acción (fold/check/call/bet25/50/75/all_in)
        → RECOMENDACIÓN: "haz X (+Y BB)"
    En paralelo, el LiveRecorder registra la mano completa en
    data/hands_db.jsonl (base para el reentrenamiento offline).

El asistente NUNCA ejecuta por sí solo: solo recomienda; el humano decide.

Uso:  python -m motor.asistente_live [--poll 0.5] [--hero-nombre Jarduan]
"""
import hashlib
import json
import os
import random
import secrets
import sys
import time

import numpy as np

_pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for sub in ('tools', 'recorder'):
    sys.path.insert(0, os.path.join(_pkg_root, sub))
from capture_live import capture, get_readers
from recorder_live import LiveRecorder, POSITION_ORDER

from .behavior import Oracle, build
from .action_amount import KNOWN_POSITIVE, KNOWN_ZERO, classify_amount
from .cards import card_id
from .decision import EvTable, OracleResponse, compute_evs
from .decision_log import DecisionLog, _clean as _safe_json
from .hierarchy import (ShadowLog, classify_villains, shadow_equity,
                        shadow_record)
from .learn import load_hands
from .observations import _texture_class, lead_label
from .panel import format_insight
from .player_ranges import ProfileRangeModel, SPOT_STAT
from .postflop_ranges import PostflopRangeModel
from .preflop import (classify_missing_table, load_tables, lookup_table,
                      table_key)
from .preflop_coverage import CoverageRequest, resolve_coverage
from .preflop_contract import (ShadowPreflopLog, actions_of, final_context,
                               first_decision, plan_from_context, table_plan,
                               walk_preflop)
from .profile import PEZ, Profiles, TIBURON, simple_label
from .ranges import COMBO0, COMBO1, RangeState
from .rules import plan as rules_plan
from .rules import select_best as rules_select_best
from .rules import MULTIWAY_SOPORTADO, POLITICA_MULTIWAY
from .situation import Situation, situation
from .hand_state import classify as hand_classify
from .hand_state import range_advantage as range_adv

POLL_DEFAULT = 0.5
HERO_NAME_DEFAULT = 'Jarduan'

HERO_PID = 'hero'
PLAYER_IDS = ['hero', 'p1', 'p2', 'p3', 'p4', 'p5']
UNKNOWN_PROFILE = '__unknown__'

# Vocabulario de `equity_main_note`. Es lo que hace ese campo AGREGABLE: si
# `_equity_vs_rival` devolviera un motivo fuera de aqui, el productor lo marca
# como 'unknown' en vez de colarlo en el campo como si fuera un codigo.
#
# Los tres primeros los produce `_equity_vs_rival`; los dos ultimos, este
# mismo productor. Ver su contrato en recommend_loop._equity_vs_rival.
#
# `unknown` SI esta aqui, y es deliberado: aparece en la agregacion cuando
# `_equity_vs_rival` devuelve un motivo fuera de este conjunto. Dejarlo fuera
# haria que un valor que se ve al contar no estuviera en el vocabulario que
# define lo contable. El texto original va a `equity_main_note_detail`, asi
# que no se pierde nada.
CODIGOS_EQUITY_MAIN = frozenset({
    'main_range_unavailable',
    'empty_range_after_blockers',
    'equity_calculation_failed',
    'main_position_unresolved',
    'error',
    'unknown',
})
_DEFAULT_NAMES = {'hero': 'Hero', 'p1': 'Player1', 'p2': 'Player2',
                  'p3': 'Player3', 'p4': 'Player4', 'p5': 'Player5'}


def _is_default_names(names):
    try:
        return all(names.get(k) == v for k, v in _DEFAULT_NAMES.items())
    except Exception:
        return True

# Botones de acción que indican "turno de hero" (el resto = inactivo/fold)
HERO_ACTION_LABELS = {'igualar', 'subir', 'pasar', 'apostar',
                      'apostar todo', 'mostrar cartas'}


# ---------------------------------------------------------------------------
# utilidades de estado / cartas
# ---------------------------------------------------------------------------

def _cards_to_codes(cards):
    """[{'rank','suit'}] → ['As','Kd'] (o '' si no se detectó)."""
    if isinstance(cards, str):
        return [cards[i:i + 2] for i in range(0, len(cards), 2)]
    out = []
    for c in (cards or []):
        if isinstance(c, dict):
            r, s = c.get('rank', ''), c.get('suit', '')
            if r and s:
                out.append(f'{r}{s}')
        elif isinstance(c, str) and len(c) >= 2:
            out.append(c[:2])
    return out


def _hero_cards(state):
    cards = _cards_to_codes(state.get('hero_cards'))
    return [c for c in cards if c][:2]


def _board_codes(state):
    return [c for c in _cards_to_codes(state.get('community')) if c][:5]


def _street_of(n_coms):
    if n_coms >= 5:
        return 'river'
    if n_coms >= 4:
        return 'turn'
    if n_coms >= 3:
        return 'flop'
    return 'preflop'


def _norm_amount(value):
    """Importe normalizado para huellas; None significa desconocido."""
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _stable_fingerprint(payload):
    """Huella determinista de un estado lógico (sin timestamps ni ruido OCR)."""
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':'),
                     ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Preflop del rival → spot/acción del rango inicial
# ---------------------------------------------------------------------------

def _preflop_spot(hand, villain_pos):
    """Compatibilidad: devuelve (denom, categoría) solo si el nodo se resuelve.

    La interpretación viene de `walk_preflop`, nunca del carácter aislado de
    la acción. Sin historia suficiente no se inventa una apertura.
    """
    if not isinstance(hand, dict):
        return None, None
    steps = walk_preflop(hand)
    decisions = [step for step in steps
                 if step.raw.pos == villain_pos
                 and step.classification.status != 'non_decision']
    if not decisions or not decisions[0].classification.resolved:
        return None, None
    cls = decisions[0].classification
    return cls.denom, cls.category


_RANGE_TABLE_PREFIX = {
    'open': 'OR', 'limp': 'LIMP', 'call_open': 'Call_OR',
    '3bet': '3B', 'squeeze': 'SQUEEZE', '4bet': '4B',
    'call_3bet': 'Call_3B',
    # No se equiparan a otra familia del modelo. Si no existe tabla con esta
    # clave semántica, el nodo queda sin cobertura y se abstiene.
    'rol': 'ROL', 'call_limp': 'Call_LIMP',
}


def _strict_preflop_range_query(hand, villain_pos):
    """Resuelve la última decisión preflop del rival con contexto estricto."""
    if not isinstance(hand, dict):
        return {'status': 'unresolved', 'reason': 'preflop_history_missing'}
    streets = hand.get('streets') or {}
    actions = (streets.get('preflop') or {}).get('actions') or []
    if not actions:
        return {'status': 'unresolved', 'reason': 'preflop_history_missing'}

    steps = walk_preflop(hand)
    decisions = [step for step in steps
                 if step.raw.pos == villain_pos
                 and step.classification.status != 'non_decision']
    if not decisions:
        return {'status': 'unresolved', 'reason': 'villain_preflop_action_missing'}
    # Tres o más decisiones voluntarias: no se puede reconstruir con seguridad.
    if len(decisions) >= 3:
        return {
            'status': 'unresolved',
            'reason': 'multiple_preflop_decisions_unmodeled',
            'sequence': [
                {'pos': s.raw.pos, 'action': s.raw.action,
                 'amount': s.raw.amount, 'index': s.raw.index,
                 'category': s.classification.category,
                 'status': s.classification.status}
                for s in decisions
            ],
        }
    # Exactamente dos decisiones: usar la primera como proxy, solo si es segura.
    proxy_first_action = False
    if len(decisions) == 2:
        first = decisions[0]
        second = decisions[1]
        first_cls = first.classification
        second_cls = second.classification
        # Seguridad: ambas deben estar resueltas y sin taint (incluye all-in).
        def _is_allin(raw):
            meta = getattr(raw, 'metadata', None) or {}
            if not isinstance(meta, dict):
                return False
            if any(bool(meta.get(key)) for key in ('all_in', 'allin', 'is_all_in')):
                return True
            nested = meta.get('metadata')
            if isinstance(nested, dict):
                return any(bool(nested.get(key)) for key in ('all_in', 'allin', 'is_all_in'))
            return False
        _allin = _is_allin(first.raw) or _is_allin(second.raw)
        if (first_cls.status != 'resolved'
                or second_cls.status != 'resolved'
                or first_cls.context.tainted_reason
                or second_cls.context.tainted_reason
                or first_cls.range_query_status != 'available'
                or _allin):
            return {
                'status': 'unresolved',
                'reason': 'multiple_preflop_decisions_unsafe',
                'sequence': [
                    {'pos': s.raw.pos, 'action': s.raw.action,
                     'amount': s.raw.amount, 'index': s.raw.index,
                     'category': s.classification.category,
                     'status': s.classification.status}
                    for s in decisions
                ],
            }
        prefix = _RANGE_TABLE_PREFIX.get(first_cls.category)
        if not prefix:
            return {
                'status': 'unresolved',
                'reason': 'preflop_category_unsupported',
                'classification': first_cls.as_dict(),
            }
        proxy_first_action = True
    step = decisions[0]
    cls = step.classification
    if not cls.resolved or cls.context.tainted_reason:
        return {
            'status': 'unresolved',
            'reason': cls.reason or cls.context.tainted_reason
                      or 'preflop_node_ambiguous',
            'classification': cls.as_dict(),
        }
    if cls.range_query_status != 'available':
        return {
            'status': 'unresolved',
            'reason': 'preflop_range_query_%s' % cls.range_query_status,
            'classification': cls.as_dict(),
        }
    prefix = _RANGE_TABLE_PREFIX.get(cls.category)
    if not prefix:
        return {
            'status': 'unresolved', 'reason': 'preflop_category_unsupported',
            'classification': cls.as_dict(),
        }
    context = cls.context
    if cls.denom == 'facing_open':
        villain_pos_for_prior = context.aggressors[0] if context.aggressors else ''
    elif cls.denom == 'facing_3bet':
        villain_pos_for_prior = context.aggressors[1] \
            if len(context.aggressors) >= 2 else ''
    else:
        villain_pos_for_prior = ''
    _proxy = proxy_first_action
    return {
        'status': 'resolved', 'reason': None,
        'denom': cls.denom, 'category': cls.category,
        'table_action': prefix, 'pos': villain_pos,
        'villain_pos': villain_pos_for_prior,
        'action_index': step.raw.index,
        'sequence': [
            {'pos': s.raw.pos, 'action': s.raw.action,
             'amount': s.raw.amount, 'index': s.raw.index,
             'category': s.classification.category,
             'status': s.classification.status}
            for s in steps
        ],
        'classification': cls.as_dict(),
        'range_provenance': ('proxy:first_action' if _proxy else 'exact'),
        'multiple_decisions_ignored': _proxy,
        'voluntary_decisions_count': len(decisions),
        'first_action_used': {
            'pos': decisions[0].raw.pos,
            'action': decisions[0].raw.action,
            'amount': decisions[0].raw.amount,
            'index': decisions[0].raw.index,
            'category': decisions[0].classification.category,
        },
        'proxy_reason': ('multiple_voluntary_decisions; '
                         'using first decision as proxy') if _proxy else None,
    }


# Cegia nominal del juego. La usan tanto `_es_limpe_corto` como el resto de
# helpers preflop, para que un cambio de nivel no quede hardcodeado en un sitio
# y no en otro (revision_1, punto 3).
BB_NOMINAL = 1.0


def _es_limpe_corto(action, bb=None, tol=1e-9):
    """True si la accion es un limpe corto grabado como bet ('b' de <=BB).

    El recorder etiqueta asi los limpes de 1BB; para identificar al agresor
    preflop NO cuentan como subida (mismo criterio que
    `learn.classify_first_action`).

    NO comprueba que no haya una subida previa: un 'b' de <=BB posterior a una
    subida se trataria tambien como limpe. Quien debe compensarlo es el
    llamador, y lo hace con su flag `vio_raise` (ver `_pf_rival_pos`), que
    deja de aplicar este filtro en cuanto ve un 'r'. Aqui no se anade un
    parametro `hay_subida_previa`: la funcion se mantiene simple y el orden
    temporal lo decide el consumidor.
    """
    if bb is None:
        bb = BB_NOMINAL
    if action.get('action') != 'b':
        return False
    evidence = classify_amount(action)
    if evidence.value_status not in (KNOWN_ZERO, KNOWN_POSITIVE):
        return False
    amt = evidence.value
    return amt <= bb + tol


def _pf_rival_pos(hand, pos_name, spot=''):
    """Posición del rival relevante para el prior preflop de `spot`.

    Las tablas `3B_X_vs_Y` / `Call_OR_X_vs_Y` están indexadas por par, así que
    el prior necesita saber contra QUIÉN actúa, no sólo la posición propia.

    - spot == 'no_raise'    → no hay agresor previo; '' (no aplica).
    - spot == 'facing_open' → el rival es QUIEN ABRIÓ (el primer agresor real),
      no el último: si el open fue 3beteado, el call del hero es contra el open.
    - spot == 'facing_3bet' → el rival es QUIEN SUBIÓ (el segundo agresor real).

    Se excluyen los limpes cortos (`'b'` de ≤1BB), que el recorder graba como
    bet pero no son una subida: contarlos desplazaría el índice del open real.
    """
    if hand is None:
        return ''
    acts = (hand.get('streets', {}).get('preflop', {}) or {}).get('actions', [])
    agresores = []
    vio_raise = False
    for a in acts:
        pos, act = a.get('pos'), a.get('action')
        if act not in ('b', 'r') or not pos or pos == pos_name:
            continue
        if act == 'r':
            agresores.append(pos)
            vio_raise = True
        elif act == 'b':
            # Un 'b' de <=BB solo es limpe si aun no hubo ninguna subida
            # previa. Si ya hubo un 'r', un 'b' de cualquier importe es una
            # accion agresiva (min-raise o re-raise registrado como bet) y se
            # cuenta; descartarlo lo perdia como agresor (revision_2, punto 2).
            if not (not vio_raise and _es_limpe_corto(a)):
                agresores.append(pos)
    if spot == 'facing_open':
        return agresores[0] if agresores else ''
    if spot == 'facing_3bet':
        return agresores[1] if len(agresores) >= 2 else ''
    return ''


def _villain_postflop_actions(hand, villain_pos, *, with_metadata=False):
    """[(street, facing, action, board)] de acciones ya observadas del rival
    por calle (formato que consume postflop.prob_vec), para actualizar su rango.

    Usa lead_label() (observations) para que los leads caigan en las MISMA
    celdas del entrenamiento: la apuesta propia del rival (sin apuesta
    vigente) se etiqueta facing 'none', y las respuestas usan el label del
    lead ('cbet'/'donk'/'barrel'/'bet'/'raise')."""
    if hand is None:
        return []
    out = []
    streets = hand.get('streets', {})
    pf_acts = (streets.get('preflop', {}) or {}).get('actions', [])
    pf_initiator = next((a.get('pos') for a in reversed(pf_acts)
                         if a.get('action') in ('b', 'r')), '')
    pot_raised = bool(pf_initiator)
    seen = set()
    for street in ('flop', 'turn', 'river'):
        acts = (streets.get(street, {}) or {}).get('actions', [])
        board = streets.get(street, {}).get('board', [])
        board_str = ','.join(str(c) for c in board) if board else ''
        facing = ''
        for a in acts:
            pos, action = a.get('pos'), a.get('action')
            if (a.get('pending') or a.get('is_pending')
                    or a.get('status') == 'pending'):
                continue
            if pos == villain_pos and ('action' in a or action):
                amount = a.get('amount')
                event_id = a.get('source_event_id') or a.get('event_id')
                identity = ((street, event_id) if event_id is not None else
                            (street, pos, action, amount, board_str))
                if identity not in seen:
                    seen.add(identity)
                    item = (street, facing or 'none', action or '?', board_str)
                    if with_metadata:
                        item += ({
                            'provenance': ('inferred' if a.get('inferred')
                                           else 'observed'),
                            'event_id': event_id,
                            'action_index': len(out),
                        },)
                    out.append(item)
            if action in ('b', 'r'):
                facing = ('raise' if facing else
                          lead_label(street, pos, pf_initiator, pot_raised))
    return out


_POSTFLOP_ORDER = POSITION_ORDER[1:] + POSITION_ORDER[:1]  # SB,BB,CO,MP,UTG,BTN
_PREFLOP_ORDER = ['UTG', 'MP', 'CO', 'BTN', 'SB', 'BB']


def _is_hero_pos(pos, hero_pos):
    """¿La posición 'pos' (acción grabada) es la del hero? Acepta el asiento
    sintético 'hero' y la posición de mesa real (el recorder guarda posiciones
    como 'CO'/'BTN')."""
    return pos in (HERO_PID, hero_pos)


def _hero_oop(hero_pos, villain_pos, flop_acts):
    """¿Hero actúa primero postflop vs el rival (OOP)?

    Prioriza el orden real de las acciones del flop; si aún no hay acciones,
    usa el orden relativo de posición (el primero en actuar tras el BTN es
    OOP; el BTN actúa último). Desconocido → False (conservador: el donk
    exige OOP, §3 del doc).
    """
    if flop_acts:
        return bool(_is_hero_pos((flop_acts[0] or {}).get('pos'), hero_pos))
    try:
        return (_POSTFLOP_ORDER.index(hero_pos)
                < _POSTFLOP_ORDER.index(villain_pos))
    except (ValueError, TypeError):
        return False


def _hero_is_initiator(hand, hero_pos):
    """¿Hero es el último agresor preflop? (el que iniciaría el beater).

    Compara por posición de mesa (el recorder graba 'CO'/'BTN'...) o por el
    asiento sintético 'hero'; nunca debe asumir el asiento físico."""
    if hand is None:
        return False
    acts = (hand.get('streets', {}).get('preflop', {}) or {}).get('actions', [])
    last = next((a.get('pos') for a in reversed(acts)
                 if a.get('action') in ('b', 'r')), '')
    return _is_hero_pos(last, hero_pos)


def _hand_was_raised(hand):
    """¿Bote subido preflop (no limpeado)? Cualquier 'b'/'r' preflop
    (incluye el blind del BB en aperturas) cuenta como subida."""
    if hand is None:
        return False
    acts = (hand.get('streets', {}).get('preflop', {}) or {}).get('actions', [])
    return any(a.get('action') in ('b', 'r') for a in acts)


def _hero_bet_facing(street, is_initiator, pot_raised=False):
    """Facing que ve el rival ante una apuesta del hero (observations):
    'cbet' si hero es iniciador en flop, 'barrel' en turn, 'donk' si el hero
    lidera sin ser iniciador en bote subido (flop/turn), 'bet' si no."""
    if street in ('flop', 'turn') and not is_initiator and pot_raised:
        return 'donk'
    if is_initiator and street == 'flop':
        return 'cbet'
    if is_initiator and street == 'turn':
        return 'barrel'
    return 'bet'


# ---------------------------------------------------------------------------
# Preflop del hero → recomendación desde las matrices preflop
# ---------------------------------------------------------------------------

def _combo_index(hero_codes):
    """['6c', '4s'] → índice del combo 0..1325 (None si no resuelve)."""
    try:
        a, b = sorted((card_id(c) for c in hero_codes))
    except Exception:
        return None
    hits = np.where((COMBO0 == a) & (COMBO1 == b))[0]
    return int(hits[0]) if len(hits) else None


def _pf_coverage_lookup(base, hero_pos='', vs_pos='',
                        source_context=None):
    """Resolvedor de cobertura integrado con el formato histórico.

    Devuelve (vector, clave_usada, estado, CoverageResolution).
    """
    if source_context is None:
        # El lookup histórico no dispone de una secuencia validada. No se
        # declara una imposibilidad demostrada ni se activa fallback: la
        # ausencia dependiente del orden queda como unknown.
        source_context = {'sequence_status': 'not_evaluated'}
    request = CoverageRequest(
        requested_key=table_key(base, hero_pos, vs_pos),
        action=base,
        pos=hero_pos,
        vs=vs_pos,
        source_context=source_context,
    )
    tables = load_tables()
    resolution = resolve_coverage(request, tables=tables)

    probs = None
    source = resolution.source_key
    if resolution.coverage_state == 'exact':
        status = 'exact'
    elif resolution.coverage_state == 'alias':
        status = 'alias'
    elif resolution.coverage_state == 'coverage_gap' and resolution.fallback_used:
        status = 'fallback_other_vs'
    else:
        status = 'missing'

    if source is not None:
        table = tables.get(source)
        if table is not None:
            probs = table['probs']

    return probs, source, status, resolution


def _pf_table_lookup(base, hero_pos='', vs_pos=''):
    """(vector, clave_usada, estado) de la matriz más específica disponible.

    Conserva la firma y el retorno histórico de tres elementos.
    """
    probs, source, status, _resolution = _pf_coverage_lookup(
        base, hero_pos, vs_pos)
    return probs, source, status


def _pf_table_probs(base, hero_pos='', vs_pos=''):
    """Vector P(A|H) (1326,) de la matriz más específica disponible, o None."""
    probs, _source, _status = _pf_table_lookup(base, hero_pos, vs_pos)
    return probs


def _pf_freq(base, hero_pos, vs_pos, hand_idx):
    probs = _pf_table_probs(base, hero_pos, vs_pos)
    if probs is None or hand_idx is None:
        return None
    return float(probs[hand_idx])


def _preflop_raises(actions, hero_pos):
    """(n_raises, vs_pos, vs_amount) de los raises que el hero aún debe
    enfrentar: acciones 'r' (el blind BB se registra como 'b' y se ignora).

    LEGADO: se conserva para la sombra histórica, pero NO decide el nodo
    actual. El motor usa `plan_from_context(final_context(actions))`, que
    cuenta también las subidas del héroe y valida la secuencia.
    """
    n, vs_pos, vs_amount = 0, '', 0.0
    for a in actions:
        if a.get('pos') == hero_pos:
            continue
        if a.get('action') == 'r':
            n += 1
            vs_pos = a.get('pos') or vs_pos
            vs_amount = a.get('amount') or vs_amount
    return n, vs_pos, vs_amount


def _pf_evs(f_raise, f_call):
    """Frecuencias preflop como rango ponderado que suma 1 (100%).

    Las frecuencias de raise y call vienen de matrices INDEPENDIENTES y una
    misma mano puede quedar por encima del 100% en ambas; en ese caso se
    escalan proporcionalmente para que subir + igualar + retirar = 1 (el
    fold queda en 0). Nunca se muestra una suma > 100%. El argmax = la
    acción más jugada = recomendación. Una tabla ausente no tiene frecuencia:
    quien llama debe abstenerse antes, nunca convertir None en cero."""
    if f_raise is None or f_call is None:
        raise ValueError('frecuencia preflop ausente; no se puede calcular EV')
    fr = float(f_raise)
    fc = float(f_call)
    total = fr + fc
    if total > 1.0:
        fr, fc = fr / total, fc / total
    return {'retirar': 1.0 - fr - fc, 'igualar': fc, 'subir': fr}


def _pf_table_audit(queries, source_context=None):
    """Audita las consultas de tabla de un spot preflop.

    Cada entrada dice qué clave se pidió, de dónde salió el vector y, si no
    había tabla exacta, por qué. Una ausencia no se convierte en un fold
    estratégico invisible: queda registrada con su clase. `source_context`
    debe ser el mismo que usó la decisión para no auditar con otra secuencia.
    """
    audit = []
    for base, pos, vs in queries:
        _probs, source, status, resolution = _pf_coverage_lookup(
            base, pos, vs, source_context=source_context)
        item = {
            'key': table_key(base, pos, vs),
            'action': base,
            'position': pos,
            'vs': vs,
            'source': source,
            'status': status,
            'coverage_state': resolution.coverage_state,
            'source_key': resolution.source_key,
            'fallback_used': resolution.fallback_used,
            'fallback_reason': resolution.fallback_reason,
            'approximation_used': resolution.approximation_used,
        }
        if status in ('missing', 'fallback_other_vs'):
            # La causa estructural se conserva aparte: nunca sustituye al
            # estado realmente resuelto (unknown/impossible/coverage_gap).
            item['structural_classification'] = classify_missing_table(
                base, pos, vs)
            if resolution.coverage_state == 'unknown':
                item['classification'] = 'unknown'
            elif resolution.coverage_state == 'impossible':
                item['classification'] = resolution.reason
            else:
                item['classification'] = 'coverage_gap'
        if status == 'missing':
            item['reason'] = resolution.reason
        elif status == 'fallback_other_vs':
            item['reason'] = 'fallback_to_other_vs'
        audit.append(item)
    return audit


def _sample_preflop_action(ev, seed=None):
    """Sorteo ponderado reproducible: devuelve (acción, metadatos).

    La estrategia sigue siendo probabilística: se muestrea la distribución
    de frecuencias, no su argmax. La semilla se genera y se registra cuando
    el llamador no la aporta, de modo que una decisión histórica puede
    repetirse sin volver determinista el motor.
    """
    if seed is None:
        seed = secrets.randbits(64)
    rng = random.Random(seed)
    acts = [a for a, value in ev.items() if value > 0.0]
    action = rng.choices(acts, weights=[ev[a] for a in acts])[0] \
        if acts else 'retirar'
    return action, {
        'mechanism': 'weighted_choice_with_replacement',
        'rng': 'random.Random',
        'seed': seed,
        'distribution': {name: float(value) for name, value in ev.items()},
        'candidates': list(acts),
    }


def _format_preflop(hero, hero_pos, label_spot, pot, to_call, ev, action,
                    perfil_label, raise_type=None, raise_to=None,
                    hero_bet=0.0):
    rule = '=' * max(len(f'{hero} | preflop | {hero_pos}'), 30)
    lines = [
        rule,
        f'== {hero} | preflop | {hero_pos}',
        f'  Rival: {perfil_label}',
        f'  Spot : {label_spot}   (pot {pot:.1f}, a pagar {to_call:.1f})',
    ]
    for name in ('subir', 'igualar', 'retirar', 'pasar'):
        if name in ev:
            lines.append(f'  {name:8s} {ev[name]:6.1%}')
    if (action == 'subir' and raise_type is not None
            and raise_to is not None):
        additional = max(0.0, float(raise_to) - float(hero_bet or 0.0))
        lines.append(f'  {raise_type} a {raise_to:.1f} BB')
        lines.append(f'  Aportación adicional: {additional:.1f} BB.')
        lines.append(f'  Tamaño total: {raise_to:.1f} BB.')
    lines += [f'-> Mejor accion: {action}', rule]
    return '\n'.join(lines)

# ---------------------------------------------------------------------------
# Modelos del asistente (perfiles PEZ/TIBURON desde hands_db)
# ---------------------------------------------------------------------------

def build_models(verbose=True, eligibility_shadow=None):
    """Construye los modelos de 2 perfiles desde data/hands_db.jsonl.

    labels          {jugador: 'PEZ'|'TIBURON'}   (etiqueta histórica de grupo;
                                                  puede usar stack histórico)
    range_model     ProfileRangeModel  (P(A|H) preflop por perfil)
    oracle          Oracle             (P(A|C) postflop por perfil)
    postflop_model  PostflopRangeModel (P(A|H) postflop por perfil)

    `eligibility_shadow`: hook opcional de P0-2. Si se pasa un objeto con
    `record_build(...)`, registra el informe de elegibilidad DESPUÉS de
    construir los modelos. No filtra observaciones ni cambia ninguna salida.
    """
    hands = load_hands(reliable_only=True)
    profs = Profiles.from_hands(hands)
    labels = {name: p.label for name, p in profs.profiles.items()}
    t0 = time.perf_counter()
    range_model = ProfileRangeModel.from_hands(hands, labels=labels)
    oracle = Oracle(build(hands, labels=labels))
    postflop_model = PostflopRangeModel.from_hands(hands, labels=labels)
    postflop_model._oracle = oracle          # reutiliza el Oracle
    postflop_model._oracle_injection_source = (
        'shared Oracle built by build_models from the same input hands')
    dt = (time.perf_counter() - t0) * 1000
    if verbose:
        n_pez = sum(1 for l in labels.values() if l == PEZ)
        n_tib = sum(1 for l in labels.values() if l == TIBURON)
        print(f'  modelos 2 perfiles: {n_pez} PEZ / {n_tib} TIBURON '
              f'· {len(hands)} manos · build {dt:.0f} ms')
    models = _Models(labels=labels, range_model=range_model,
                     oracle=oracle, postflop_model=postflop_model)
    if eligibility_shadow is not None:
        eligibility_shadow.record_build(
            hands, labels, profs, range_model, oracle, postflop_model)
    return models


class _Models:
    def __init__(self, labels, range_model, oracle, postflop_model):
        self.labels = labels
        self.range_model = range_model
        self.oracle = oracle
        self.postflop_model = postflop_model


# ---------------------------------------------------------------------------
# Asistente en vivo
# ---------------------------------------------------------------------------

class Asistente:
    def __init__(self, models=None, hero_name=HERO_NAME_DEFAULT,
                 poll_s=POLL_DEFAULT, verbose=True):
        self.models = models or build_models(verbose=verbose)
        self.oracle = self.models.oracle
        self.poll = poll_s
        self.hero_name = hero_name
        self.verbose = verbose
        self.reader, _ = get_readers()

        # Recorder para registro continuo (guardar manos en hands_db.jsonl)
        self.rec = LiveRecorder()
        self.decision_log = DecisionLog()
        self.rec.on_hand_finalized = self.decision_log.resolve_hand
        module = sys.modules.get('recorder_live')
        if module is not None and _is_default_names(module.PLAYER_NAMES):
            module.PLAYER_NAMES = {
                'hero': hero_name,
                'p1': 'P1', 'p2': 'P2', 'p3': 'P3', 'p4': 'P4', 'p5': 'P5',
            }

        self.last_reco_key = None
        self.last_reco_reason = None
        self.last_reco_abstention = None
        # Abstención preflop explícita (cobertura ausente/no resoluble). No es
        # una recomendación y no se convierte en fold en ningún consumidor.
        self.last_preflop_abstention = None
        self._last_preflop_reco = None
        # Diagnóstico en memoria (sin persistencia): cuenta abstenciones por
        # nodo, motivo, posición, calle, facing y categoría. No altera la
        # decisión ni se escribe en data/.
        self.abstention_diagnostics = {}
        self._diag_context = {}
        self._abstention_recorded = False
        self._last_reco_log = None
        self.last_state = None
        self.last_img = None
        self.runout = True
        # Telemetría legacy de stacks observados; ya no clasifica el perfil.
        self.live_stacks = {}        # pid -> [stacks observados]
        self._last_seen_stake = {}   # pid -> último stack visto (dedup frames)

    # ------------------------------------------------------------------

    def _hero_pid(self):
        """pid del hero: primero el asiento cuyo nombre configurado sea
        'Jarduan' (hero_name), si no, el asiento 'hero'."""
        target = (getattr(self, 'hero_name', '') or HERO_NAME_DEFAULT).strip().lower()
        module = sys.modules.get('recorder_live')
        names = (getattr(module, 'PLAYER_NAMES', None) or {}) \
            if module is not None else {}
        for pid in PLAYER_IDS:
            if str(names.get(pid, '')).strip().lower() == target:
                return pid
        return HERO_PID

    def _hero_cards_of(self, state):
        """Cartas del hero desde el state: del asiento que ocupa el hero
        (si no es 'hero', el recorder las reasignó ahí al empezar la mano),
        con respaldo al OCR del asiento físico 'hero'."""
        hp = self._hero_pid()
        src = f'{hp}_cards' if hp != HERO_PID else 'hero_cards'
        cards = _cards_to_codes(state.get(src))
        if not cards and state.get('hero_cards'):
            cards = _cards_to_codes(state.get('hero_cards'))
        return [c for c in cards if c][:2]

    def _cards_of_pid(self, pid, state):
        """Cartas conocidas de un asiento cualquiera, o [] si no las hay.

        Una mano conocida y activa convierte a ese jugador en 'lado
        conocido': no puede estar en el rango de nadie más. En la práctica
        el hero principal es el que tiene el nombre configurado, pero si
        además conocemos la mano de otro jugador activo, se le trata como
        segundo hero (recomendación propia y bloqueo para los villanos).
        """
        cards = _cards_to_codes(state.get(f'{pid}_cards'))
        if not cards and pid == HERO_PID:
            cards = _cards_to_codes(state.get('hero_cards'))
        return [c for c in cards if c][:2]

    def _heroes_conocidos(self, state):
        """[(pid, cartas)] de los jugadores activos cuya mano conocemos.

        ELEGIBLES PARA RECOMENDACIÓN, no solo conocidos. Los dos criterios
        se mantienen separados a propósito:

          - blockers:      toda carta conocida sirve para excluirla del
                           rango de un villano, siempre.
          - recomendación: solo si el jugador sigue ACTIVO y tiene una
                           decisión abierta.

        En showdown ya no hay decisión que tomar, así que no se recomienda
        a nadie aunque las cartas se conocieran. (En la práctica el
        recorder tampoco captura el showdown: se anota a mano en la base
        para su estudio posterior.)

        El primero es el hero principal (el del nombre configurado); el
        resto son heroes secundarios. Orden estable = hero principal
        primero, luego PLAYER_IDS.
        """
        hp = self._hero_pid()
        out = []
        for pid in PLAYER_IDS:
            if state.get(f'{pid}_state') != 'activo':
                continue
            cards = self._cards_of_pid(pid, state)
            if not cards:
                cards = self._cards_hand_registrada(pid)
            if len(cards) == 2:
                out.append((pid, cards))
        out.sort(key=lambda pc: 0 if pc[0] == hp else 1)
        return out

    def _cartas_bloqueantes(self, state):
        """Todas las cartas conocidas de jugadores que NO son el hero.

        Se usan para excluir manos de los rangos rivales. A diferencia de
        _heroes_conocidos(), no exige que el jugador esté activo: una
        carta conocida sigue siendo una mano imposible para un villano
        aunque su dueño se haya folded o la mano haya terminado.

        Es lo que permite que un jugador que conocemos pero que ya no juega
        (se ha folded, o la mano terminó) siga excluido del rango sin
        recibir recomendación.
        """
        hp = self._hero_pid()
        fuera = set(self._hero_cards_of(state))
        out = []
        for pid in PLAYER_IDS:
            if pid == hp:
                continue
            cards = self._cards_of_pid(pid, state)
            if not cards:
                cards = self._cards_hand_registrada(pid)
            out.extend(c for c in cards if c and c not in fuera)
        return out

    def _cards_hand_registrada(self, pid):
        """Cartas del asiento en la mano en curso (fuente de verdad al inicio)."""
        h = self.rec.hand
        if h is None:
            return []
        for p in h.get('players', []):
            if p.get('_id') == pid:
                return [c for c in _cards_to_codes(p.get('cards') or '') if c][:2]
        return []

    def _observe_stacks(self, state):
        """Acumula stacks visibles para diagnóstico; no intervienen en perfiles."""
        for pid in PLAYER_IDS:
            s = state.get(f'{pid}_stake')
            if s is None or state.get(f'{pid}_state') != 'activo':
                continue
            if self._last_seen_stake.get(pid) == s:
                continue
            self._last_seen_stake[pid] = s
            self.live_stacks.setdefault(pid, []).append(s)

    def _live_mean(self, player_id):
        stacks = self.live_stacks.get(player_id)
        if not stacks:
            return None
        return sum(stacks) / len(stacks)

    def _perfil_for(self, player_id, state):
        """Etiqueta de grupo por nombre exacto y VPIP/PFR; nunca por stack.

        La etiqueta PEZ/TIBURON solo se acepta si hay denominadores para ambas
        estadísticas y coincide con la clasificación estadística sin stack.
        Si falta evidencia o la etiqueta histórica dependía del stack, se usa
        el perfil desconocido/prior general. El grupo sigue siendo un prior,
        no una probabilidad individual.
        """
        name = self._stable_player_name(player_id)
        if name is None:
            return UNKNOWN_PROFILE
        range_model = getattr(getattr(self, 'models', None), 'range_model', None)
        player_profiles = getattr(range_model, 'profiles', None)
        player_profile = (player_profiles.profiles.get(name)
                          if player_profiles is not None else None)
        if player_profile is None:
            return UNKNOWN_PROFILE
        counts = player_profile.counts
        if (counts.get('vpip', (0, 0))[0] <= 0
                or counts.get('pfr', (0, 0))[0] <= 0):
            return UNKNOWN_PROFILE
        stats_label = simple_label(
            player_profile.stats.get('vpip'),
            player_profile.stats.get('pfr'), stack_mean=None)
        return (stats_label if stats_label in (PEZ, TIBURON)
                and player_profile.label == stats_label else UNKNOWN_PROFILE)

    def _stable_player_name(self, player_id):
        """Nombre configurado que puede enlazarse sin ambigüedad al historial."""
        if not player_id:
            return None
        name = self._villain_name(player_id)
        if not isinstance(name, str) or not name.strip():
            return None
        name = name.strip()
        generic_names = {value.casefold() for value in _DEFAULT_NAMES.values()}
        generic_names.update({str(player_id).casefold(),
                              str(player_id).upper().casefold()})
        if name.casefold() in generic_names:
            return None
        models = getattr(self, 'models', None)
        labels = getattr(models, 'labels', {}) or {}
        range_model = getattr(models, 'range_model', None)
        known = set(labels) | set(getattr(range_model, 'perfil', {}) or {})
        return name if name in known else None

    def _villain_name(self, villain_id):
        """Nombre configurado en la GUI (si lo hay) para la etiqueta del rival."""
        module = sys.modules.get('recorder_live')
        if module is None:
            return villain_id
        name = (module.PLAYER_NAMES or {}).get(villain_id, '')
        if name and name.upper() != villain_id.upper():
            return name
        return villain_id

    def _villain_id(self, state, hero_pid=None, known_pids=()):
        """Rival que ENFRENTA `hero_pid` en esta situación.

        Si ese hero tiene una apuesta encima, el rival es quien tiene la
        apuesta mayor (el agresor real: es el que estrecha el rango de
        verdad). Si no hay bet encima, es el activo de mayor stack.

        El villain se resuelve POR HERO, no globalmente: con dos heroes
        cuyas apuestas difieren, el agresor relevante puede no ser el mismo
        para los dos. Por eso `hero_pid` es un parámetro y no siempre el
        hero principal.

        `known_pids` son los jugadores cuya mano conocemos (heroes). No
        pueden ser rival de nadie: si sabemos qué cartas tiene, no está en
        el rango de otro.
        """
        if hero_pid is None:
            hero_pid = self._hero_pid()
        hero_bet = state.get(f'{hero_pid}_bet') or 0.0
        excluded = set(known_pids) | {hero_pid}
        folded = self._recorded_folds()

        def eligible(pid):
            if pid in excluded or state.get(f'{pid}_state') != 'activo':
                return False
            try:
                return self._pos_of(pid, state) not in folded
            except Exception:
                return True

        max_bet, aggressor = 0.0, None
        for pid in PLAYER_IDS:
            if not eligible(pid):
                continue
            bet = state.get(f'{pid}_bet') or 0.0
            if bet > max_bet:
                max_bet, aggressor = bet, pid
        if max_bet > hero_bet and aggressor is not None:
            return aggressor
        best, best_stack = None, -1
        for pid in PLAYER_IDS:
            if not eligible(pid):
                continue
            stake = state.get(f'{pid}_stake')
            if stake is None:
                continue
            if stake > best_stack:
                best, best_stack = pid, stake
        return best

    def _log_recommendation(self, state, hero_pid, villain_pid, sit, evs,
                            villain_label, villain_range=None,
                            to_call=None, effective_stack=None,
                            # --- reproducibility inputs (all optional, additive) ---
                            rules_inputs=None, situation_inputs=None,
                            ev_inputs=None, villain_range_inputs=None,
                            response_model_inputs=None, motor_settings=None,
                            runout=None, preview=False):
        """Persist what was known at recommendation time, never later results.

        `preview=True` marca un cálculo hecho fuera del turno real del héroe:
        se registra como evento `preview`, no como decisión accionable.
        """
        logger = getattr(self, 'decision_log', None)
        if logger is None:
            return None
        hand = getattr(getattr(self, 'rec', None), 'hand', None) or {}
        hand_id = hand.get('hand_id')
        street = getattr(sit, 'street', None)
        hero_position = getattr(sit, 'position', None)
        positions = {}
        stacks = {}
        bets = {}
        known_holes = {}
        for pid in PLAYER_IDS:
            try:
                positions[pid] = self._pos_of(pid, state)
            except Exception:
                positions[pid] = None
            stacks[pid] = state.get(f'{pid}_stake')
            bets[pid] = state.get(f'{pid}_bet')
            try:
                cards = self._cards_of_pid(pid, state)
            except Exception:
                cards = []
            if cards:
                known_holes[pid] = list(cards)
        active_opponents = [
            pid for pid in PLAYER_IDS
            if pid != hero_pid and state.get(f'{pid}_state') == 'activo'
        ]
        n_players = max(1, 1 + len(active_opponents))
        multiway = n_players > 2
        unknown_opponent_holes = [
            pid for pid in active_opponents if pid not in known_holes
        ]

        street_order = ('preflop', 'flop', 'turn', 'river')
        actions_before = []
        actions_seen_count = None
        streets = hand.get('streets') or {}
        if street in street_order:
            for observed_street in street_order[:street_order.index(street) + 1]:
                record = streets.get(observed_street) or {}
                actions = record.get('actions') or []
                if observed_street == street:
                    actions_seen_count = len(actions)
                actions_before.extend(
                    {'street': observed_street, **a} for a in actions)

        range_snapshot = None
        if villain_range is not None:
            try:
                from .ranges import HAND_LABELS
                weights = villain_range.weights
                range_snapshot = {
                    'representation': 'combo_probability_by_hand_label',
                    'normalized': True,
                    'source': getattr(villain_range, 'source', None) or None,
                    'position': positions.get(villain_pid),
                    # RangeState's default confidence is a placeholder, not a
                    # calibrated confidence supplied by this range builder.
                    'confidence': None,
                    'combo_weights': [
                        [HAND_LABELS[i], float(weight)]
                        for i, weight in enumerate(weights) if weight > 0
                    ],
                }
            except Exception:
                range_snapshot = None

        is_preflop = bool(getattr(evs, 'preflop', False))
        action_values = getattr(evs, 'ev', None) or {}

        # --- reproducibility block (additive, schema v2) ---
        reach_vector = None
        if villain_range is not None:
            try:
                weights = villain_range.weights
                reach_vector = [float(w) for w in weights]
            except Exception:
                reach_vector = None

        reproducibility = {
            'version': 3,
            'rules_inputs': _safe_json(rules_inputs) if rules_inputs is not None else None,
            'situation_inputs': _safe_json(situation_inputs) if situation_inputs is not None else None,
            'ev_inputs': _safe_json(ev_inputs) if ev_inputs is not None else None,
            'villain_range_inputs': _safe_json(villain_range_inputs) if villain_range_inputs is not None else None,
            'response_model_inputs': _safe_json(response_model_inputs) if response_model_inputs is not None else None,
            'motor_settings': _safe_json(motor_settings) if motor_settings is not None else None,
            'reach_vector': reach_vector,
            'reach_combo_order': 'HAND_LABELS' if reach_vector is not None else None,
            'runout': runout,
        }
        candidates = getattr(evs, 'candidate_actions', None)
        if candidates is None:
            candidates = list(action_values)
        model_evidence = _safe_json(getattr(evs, 'model_evidence', None))
        multiway_hu_approximation = bool(
            isinstance(model_evidence, dict)
            and model_evidence.get('multiway_hu_approximation'))
        fingerprint = self._decision_fingerprint(state, hero_pid, street)
        snapshot = {
            'street': street,
            'hero_id': hero_pid,
            'villain_id': villain_pid,
            'hero_position': hero_position,
            'villain_position': positions.get(villain_pid),
            'positions': positions,
            'stacks': stacks,
            'bets': bets,
            'pot': state.get('pot'),
            'to_call': to_call,
            'effective_stack': effective_stack,
            'cards_known': {
                'hero': list(getattr(sit, 'hero_codes', ()) or ()),
                'board': list(getattr(sit, 'board_codes', ()) or ()),
                'other_hole_cards': {
                    pid: cards for pid, cards in known_holes.items()
                    if pid != hero_pid
                },
                'unknown_opponent_holes': unknown_opponent_holes,
                'opponent_hole_cards_complete': not unknown_opponent_holes,
            },
            'actions_before_decision': actions_before,
            'actions_seen_count': actions_seen_count,
            'villain_range': range_snapshot,
            'villain_range_status': (
                'not_exposed_preflop' if is_preflop else
                ('available' if range_snapshot is not None else 'unknown')),
            'equity': None if is_preflop else getattr(sit, 'equity', None),
            'pot_odds': getattr(sit, 'pot_odds', None),
            'spr': getattr(sit, 'spr', None),
            'candidate_actions': list(candidates) if candidates is not None else None,
            'ev_by_action': None if is_preflop else action_values,
            'preflop_action_frequencies': action_values if is_preflop else None,
            'action_values_kind': 'frequency' if is_preflop else 'ev',
            'recommended_action': getattr(evs, 'chosen', None),
            'decision_scope': getattr(evs, 'decision_scope', 'preflop'),
            'historical_preflop': getattr(evs, 'historical_preflop', None),
            'villain_label': villain_label,
            'n_players': n_players,
            'multiway': multiway,
            'multiway_soportado': (not multiway) or MULTIWAY_SOPORTADO,
            'multiway_policy': POLITICA_MULTIWAY,
            'multiway_hu_approximation': multiway_hu_approximation,
            'preview': bool(preview),
            'decision_fingerprint': fingerprint,
            'preflop_table_audit': _safe_json(
                getattr(evs, 'preflop_table_audit', None)),
            'preflop_sampling': _safe_json(
                getattr(evs, 'preflop_sampling', None)),
            'model_evidence': model_evidence,
            'reproducibility': reproducibility,
        }
        try:
            return logger.record_decision(
                snapshot, hand_id=hand_id, street=street,
                hero_position=hero_position,
                actions_seen_count=actions_seen_count,
                fingerprint=fingerprint, preview=preview)
        except TypeError as exc:
            # Colectores antiguos sin `fingerprint`/`preview`: no se pierde
            # la recomendación por una incompatibilidad de firma.
            try:
                return logger.record_decision(
                    snapshot, hand_id=hand_id, street=street,
                    hero_position=hero_position,
                    actions_seen_count=actions_seen_count)
            except Exception as exc2:
                print(f'[decision-log] no se pudo guardar la recomendación: '
                      f'{exc2}', file=sys.stderr)
                return None
        except Exception as exc:
            # A sidecar I/O failure must not suppress a recommendation.
            print(f'[decision-log] no se pudo guardar la recomendación: {exc}',
                  file=sys.stderr)
            return None

    def _pos_of(self, pid, state):
        """Posición de un pid (del recorder, o por asiento si no hay mano)."""
        if self.rec.hand is not None and self.rec._hand_positions:
            return self.rec._hand_positions.get(pid)
        positions = self.rec._assign_positions(state)
        return positions.get(pid)

    def _recorded_folds(self):
        """Posiciones con un fold ya registrado en la mano en curso.

        Es la fuente de verdad frente al OCR del asiento: tras el fold la
        estrella tarda en apagarse y el asistente seguía recomendando calles
        posteriores como si el hero siguiera en la mano."""
        hand = getattr(self.rec, 'hand', None)
        if not hand:
            return set()
        folds = set()
        for data in (hand.get('streets') or {}).values():
            for action in (data or {}).get('actions') or []:
                if action.get('action') == 'f' and action.get('pos'):
                    folds.add(action['pos'])
        return folds

    def _active_contenders(self, state):
        """Jugadores que siguen en la mano en este frame, incluidos all-in.

        Un fold registrado prevalece sobre un estado OCR `activo` atrasado.
        Si el lector marca inactivo pero la mano registra inversión y no hay
        fold, se conserva como rival (p. ej. all-in); así no se reduce un spot
        MW a HU por una etiqueta de asiento incompleta.
        """
        folded = self._recorded_folds()
        hand = getattr(getattr(self, 'rec', None), 'hand', None) or {}
        recorded_in_hand = set()
        for street_data in (hand.get('streets') or {}).values():
            for action in (street_data or {}).get('actions') or []:
                if action.get('action') in ('p', 'x', 'b', 'c', 'r') \
                        and action.get('pos'):
                    recorded_in_hand.add(action['pos'])
        contenders = []
        for pid in PLAYER_IDS:
            pos = None
            try:
                pos = self._pos_of(pid, state)
            except Exception:
                pass
            if pos in folded:
                continue
            if (state.get(f'{pid}_state') == 'activo'
                    or (pos and pos in recorded_in_hand)):
                contenders.append(pid)
        return contenders

    # Categorías diagnósticas de abstención. El prefijo del motivo decide la
    # categoría; no se infiere de la acción ni cambia el flujo de decisión.
    _ABSTENTION_CATEGORY_RULES = (
        ('strategic', (
            'preflop_distribution_incomplete',
            'preflop_distribution_unavailable',
        )),
        ('coverage', (
            'preflop_coverage_unusable',
            'postflop_range_incomplete',
            'initial_range_unresolved_or_uncovered',
            'initial_range_empty_after_blockers',
            'multiway_no_soportado',
            'postflop_action_without_supported_likelihood',
            'zero_likelihood_without_action_observations',
            'postflop_likelihood_provenance_unavailable',
        )),
        ('integrity', (
            'preflop_sequence_unresolved',
            'invalid_hero_cards',
            'sin héroes activos con cartas',
            'sin rival activo',
            'el héroe ya se retiró',
            'faltan cartas del héroe',
            'sin candidatos',
            'no es el turno del héroe',
            'error:',
        )),
    )

    @classmethod
    def _abstention_category(cls, reason):
        text = str(reason or '')
        if text.startswith('preflop_distribution_unavailable:'):
            return ('strategic' if 'not_covered_by_policy' in text
                    else 'coverage')
        if text.startswith('preflop_distribution_incomplete:'):
            if any(marker in text for marker in (
                    'non_binary_value', 'missing_call_limp_fold_split')):
                return 'strategic'
            return 'integrity'
        for category, prefixes in cls._ABSTENTION_CATEGORY_RULES:
            if any(text.startswith(prefix) for prefix in prefixes):
                return category
        return 'unknown'

    @classmethod
    def _abstention_category_v2(cls, reason):
        """Categoría persistida: operativa/económica/cobertura/rango/reconstrucción."""
        text = str(reason or '')
        if text.startswith((
                'preflop_economic_inconsistent',
                'postflop_provisional_abstained:economic',
                'economic_state_inconsistent')):
            return 'economica'
        if text.startswith((
                'illegal_call_rejected',
                'preflop_node_self_aggression',
                'attribution_inconsistent',
                'preflop_sequence_unresolved')):
            return 'reconstruccion'
        if text.startswith((
                'preflop_distribution_incomplete',
                'preflop_distribution_unavailable')):
            return 'rango'
        if text.startswith((
                'preflop_coverage_unusable',
                'postflop_range_incomplete',
                'initial_range_unresolved_or_uncovered',
                'initial_range_empty_after_blockers',
                'multiway_no_soportado',
                'postflop_action_without_supported_likelihood',
                'zero_likelihood_without_action_observations',
                'postflop_likelihood_provenance_unavailable')):
            return 'cobertura'
        if text.startswith((
                'invalid_hero_cards',
                'sin héroes activos con cartas',
                'sin rival activo',
                'el héroe ya se retiró',
                'faltan cartas del héroe',
                'sin candidatos',
                'no es el turno del héroe',
                'error:')):
            return 'operativa'
        return 'reconstruccion'

    @staticmethod
    def _abstention_type(reason):
        """Distingue abstención del motor, frame ausente e inactividad."""
        text = str(reason or '')
        if text.startswith('error:'):
            return 'event_not_linkable'
        if text.startswith(('faltan cartas del héroe', 'sin rival activo',
                            'sin héroes activos con cartas')):
            return 'frame_not_captured'
        if text.startswith('el héroe ya se retiró'):
            return 'assistant_inactive'
        return 'engine_abstention'

    def _persist_abstention(self, node, reason, *, hero_pos, street,
                            facing, category_v2, pending_action, details,
                            abstention_type, state):
        """Escribe una abstención en el decision log (evento propio).

        No crea `decision_id` ni `execution`: una abstención no es una
        recomendación. La huella evita repetir el mismo estado en cada frame.
        """
        logger = getattr(self, 'decision_log', None)
        if logger is None or not hasattr(logger, 'record_abstention'):
            return None
        hand = getattr(getattr(self, 'rec', None), 'hand', None) or {}
        if not isinstance(state, dict):
            state = getattr(self, '_abstention_state', None) or self.last_state
        if not isinstance(state, dict):
            state = {}
        positions = {}
        bets = {}
        stacks = {}
        for pid in PLAYER_IDS:
            try:
                positions[pid] = self._pos_of(pid, state)
            except Exception:
                positions[pid] = None
            bets[pid] = state.get(f'{pid}_bet')
            stacks[pid] = state.get(f'{pid}_stake')
        street_order = ('preflop', 'flop', 'turn', 'river')
        streets = hand.get('streets') or {}
        actions_before = []
        actions_seen_count = None
        if street in street_order:
            for observed in street_order[:street_order.index(street) + 1]:
                record = streets.get(observed) or {}
                actions = record.get('actions') or []
                if observed == street:
                    actions_seen_count = len(actions)
                actions_before.extend(
                    {'street': observed, **a} for a in actions)
        hero_pid = self._hero_pid()
        if hero_pos and positions.get(hero_pid) != hero_pos:
            hero_pid = next((pid for pid in PLAYER_IDS
                             if positions.get(pid) == hero_pos), hero_pid)
        max_bet = 0.0
        for bet in bets.values():
            try:
                max_bet = max(max_bet, float(bet))
            except (TypeError, ValueError):
                continue
        hero_bet_raw = state.get(f'{hero_pid}_bet')
        try:
            hero_bet = (float(hero_bet_raw)
                        if hero_bet_raw is not None else None)
        except (TypeError, ValueError):
            hero_bet = None
        to_call = None
        if (hero_bet is not None
                and any(bet is not None for bet in bets.values())):
            to_call = max(max_bet - hero_bet, 0.0)
        if pending_action is None:
            pending_action = ('call' if to_call and to_call > 1e-9 else
                              'check' if street != 'preflop' else None)
        fingerprint = _stable_fingerprint({
            'hand': [hand.get('hand_id'), hand.get('date')],
            'street': street,
            'node': node,
            'hero_pos': hero_pos,
            'facing': facing,
            'reason': reason,
            'pending_action': pending_action,
            'bets': {pid: _norm_amount(value)
                     for pid, value in bets.items()},
            'stacks': {pid: _norm_amount(value)
                       for pid, value in stacks.items()},
            'pot': _norm_amount(state.get('pot')),
            'to_call': _norm_amount(to_call),
            'actions': [
                {'pos': a.get('pos'), 'action': a.get('action'),
                 'amount': _norm_amount(a.get('amount'))}
                for a in actions_before if a.get('street') == street
            ],
        })
        snapshot = {
            'street': street,
            'node': node,
            'hero_position': hero_pos,
            'positions': positions,
            'bets': bets,
            'stacks': stacks,
            'pot': state.get('pot'),
            'to_call': to_call,
            'effective_stack': None,
            'actions_before_decision': actions_before,
            'actions_seen_count': actions_seen_count,
            'reason': reason,
            'category': category_v2,
            'abstention_type': abstention_type,
            'facing': facing,
            'pending_action': pending_action,
            'provenance': _safe_json(details) if details is not None else None,
            'hand_instance': {'hand_id': hand.get('hand_id'),
                              'date': hand.get('date')},
        }
        try:
            return logger.record_abstention(
                snapshot, hand_id=hand.get('hand_id'),
                fingerprint=fingerprint)
        except Exception as exc:
            print('[decision-log] no se pudo guardar la abstención: %s' % exc,
                  file=sys.stderr)
            return None

    def _record_abstention(self, node, reason, *, hero_pos=None,
                           street=None, facing=None, category=None,
                           pending_action=None, details=None,
                           abstention_type=None, state=None):
        """Cuenta la abstención en memoria y la persiste como evento propio.

        La clave incluye el nodo, el motivo completo, la posición del héroe,
        la calle, el facing y la categoría para que la distribución no mezcle
        abstenciones estratégicas, de cobertura y de integridad operativa.
        """
        if category is None:
            category = self._abstention_category(reason)
        node_key = ('preflop' if node == 'preflop' else
                    'postflop' if node == 'postflop' else
                    str(node or 'unknown'))
        key = (node_key, str(reason or 'unknown'), str(hero_pos or ''),
               str(street or ''), str(facing or ''), category)
        diag = getattr(self, 'abstention_diagnostics', None)
        if diag is None:
            diag = {}
            self.abstention_diagnostics = diag
        diag[key] = diag.get(key, 0) + 1
        self._abstention_recorded = True
        category_v2 = self._abstention_category_v2(reason)
        if abstention_type is None:
            abstention_type = self._abstention_type(reason)
        self._persist_abstention(
            node_key, reason, hero_pos=hero_pos, street=street,
            facing=facing, category_v2=category_v2,
            pending_action=pending_action, details=details,
            abstention_type=abstention_type, state=state)
        return key

    def _record_state_abstention(self, state, reason, hero_pid=None):
        """Registra una abstención de estado sin crear recomendación."""
        board = _board_codes(state) or self._board_fallback()
        street = _street_of(len(board))
        hero_pos = None
        if hero_pid is not None:
            try:
                hero_pos = self._pos_of(hero_pid, state)
            except Exception:
                hero_pos = None
        return self._record_abstention(
            'preflop' if street == 'preflop' else 'postflop', reason,
            hero_pos=hero_pos, street=street, facing=None, state=state)

    def abstention_summary(self):
        """Distribución legible del contador diagnóstico en memoria."""
        diag = getattr(self, 'abstention_diagnostics', {}) or {}
        rows = []
        for key, count in diag.items():
            node, reason, hero_pos, street, facing, category = key
            rows.append({
                'node': node, 'reason': reason, 'hero_pos': hero_pos,
                'street': street, 'facing': facing,
                'category': category,
                'category_v2': self._abstention_category_v2(reason),
                'count': int(count),
            })
        rows.sort(key=lambda r: (r['node'], r['category'], r['reason'],
                                 r['hero_pos'], r['street'], r['facing']))
        by_category = {}
        by_node = {}
        by_reason = {}
        for row in rows:
            count = row['count']
            by_category[row['category']] = (
                by_category.get(row['category'], 0) + count)
            by_node[row['node']] = by_node.get(row['node'], 0) + count
            by_reason[row['reason']] = (
                by_reason.get(row['reason'], 0) + count)
        return {
            'total': sum(row['count'] for row in rows),
            'by_category': by_category,
            'by_node': by_node,
            'by_reason': by_reason,
            'rows': rows,
        }

    def _provisional_call_policy(self, hero_pos, pot, to_call, effective_stack,
                                 node_id, vs_pos):
        if to_call is None or pot is None or effective_stack is None:
            return None
        try:
            to_call = float(to_call)
            pot = float(pot)
            effective_stack = float(effective_stack)
        except (TypeError, ValueError):
            return None
        if pot <= 0 or pot + to_call <= 0 or effective_stack <= 0:
            return None
        # §LIVE-FIX-1: un nodo de CALL exige una apuesta rival pendiente.
        # `to_call == 0` (o un agresor que es el propio héroe) no es un call
        # legal, aunque la tabla exista. Se abstiene, no se convierte en fold.
        if to_call <= 1e-9:
            return None
        if vs_pos and hero_pos and vs_pos == hero_pos:
            return None
        price = to_call / (pot + to_call)
        call_ok = (price <= 0.40) and (to_call <= 0.30 * effective_stack)
        if call_ok:
            ev = {'igualar': 1.0}
            label = '%s: call 100%% [PROVISIONAL]' % node_id
        else:
            ev = {'retirar': 1.0}
            label = '%s: fold 100%% [PROVISIONAL]' % node_id
        policy_id = ('preflop_policy:provisional:call_or_sb_pot_odds_v2'
                     if node_id == 'Call_OR_SB' else
                     'preflop_policy:provisional:call_3b_pot_odds_v2')
        audit = [{
            'key': node_id,
            'action': node_id,
            'position': hero_pos,
            'vs': vs_pos,
            'source': policy_id,
            'status': 'provisional',
            'coverage_state': 'provisional',
            'source_key': policy_id,
            'fallback_used': True,
            'fallback_reason': 'missing_table',
            'approximation_used': True,
        }]
        return {
            'ev': ev,
            'label': label,
            'policy_id': policy_id,
            'audit': audit,
            'pot_odds': price,
            'node': node_id,
            'vs_pos': vs_pos,
            'to_call': to_call,
            'effective_stack': effective_stack,
        }

    @staticmethod
    def _preflop_facing_label(plan):
        if plan is None:
            return None
        if plan.raises_before <= 0:
            return 'limp' if plan.limps_before else 'none'
        return {1: 'open', 2: '3bet', 3: '4bet', 4: '5bet'}.get(
            plan.raises_before, '%d-raises' % plan.raises_before)

    def _postflop_facing_label(self, state, street, to_call):
        if not to_call or to_call <= 1e-9:
            return 'none'
        hand = getattr(getattr(self, 'rec', None), 'hand', None) or {}
        actions = (((hand.get('streets') or {}).get(street) or {})
                   .get('actions') or [])
        for action in reversed(actions):
            kind = action.get('action')
            if kind == 'r':
                return 'raise'
            if kind == 'b':
                return 'bet'
            if kind in ('c', 'x', 'f'):
                break
        return 'bet_or_raise'

    def _postflop_facing_bet_fallback(self, hero, board, pot, to_call,
                                      effective_stack, hand=None):
        """Política provisional postflop facing-bet sin rango rival.

        Devuelve un EvTable con decision_scope='postflop' y sin equity/EV,
        o None si el estado no es elegible o la política se abstiene.
        """
        self._last_postflop_fb_reason = None
        if to_call is None or to_call <= 0:
            return None
        if pot is None or effective_stack is None:
            return None
        try:
            pot = float(pot)
            to_call = float(to_call)
            effective_stack = float(effective_stack)
        except (TypeError, ValueError):
            return None
        if pot <= 0 or to_call < 0 or effective_stack <= 0:
            return None
        if to_call == 0:
            return None
        # Consistencia económica: to_call no puede exceder el stack efectivo.
        if to_call > effective_stack + 1e-9:
            self._last_postflop_fb_reason = 'economic_state_inconsistent:to_call_exceeds_stack'
            return None
        # Consistencia: pot debe ser al menos del mismo orden que to_call.
        if pot < to_call * 0.5 - 1e-9:
            self._last_postflop_fb_reason = 'economic_state_inconsistent:pot_too_small'
            return None
        # Consistencia con el pot reconstruido desde el historial de la mano.
        recon = self._reconstructed_pot(hand, board)
        if recon is not None and recon > 0:
            if abs(pot - recon) > max(2.0, 0.15 * recon):
                self._last_postflop_fb_reason = (
                    'economic_state_inconsistent:pot_mismatch(observed=%.2f,'
                    'reconstructed=%.2f)' % (pot, recon))
                return None

        try:
            from .postflop_facing_bet import postflop_facing_bet_provisional
        except Exception:
            return None
        res = postflop_facing_bet_provisional(
            hero=list(hero), board=list(board), pot=pot, to_call=to_call,
            stack=effective_stack)
        if res is None or res.get('action') is None:
            self._last_postflop_fb_reason = (
                res.get('economic_reason') if isinstance(res, dict) else None
            ) or 'policy_abstained'
            return None
        if not res.get('economic_state_validated', False):
            self._last_postflop_fb_reason = (
                res.get('economic_reason') if isinstance(res, dict) else None
            ) or 'economic_state_invalid'
            return None
        # Sin EV ni equity inventados: ev vacío, hero_equity None.
        ev = {}
        evs = EvTable(ev=ev, pot=pot, hero_equity=None,
                      decision_scope='postflop')
        evs.model_evidence = {
            'strategy_basis': res.get('strategy_basis'),
            'range_available': False,
            'policy_provenance': res.get('policy_provenance'),
            'provisional': True,
            'uncertainty': res.get('uncertainty', 'high'),
            'pot_odds': res.get('pot_odds'),
            'hand_classification': res.get('hand_classification'),
            'economic_state_validated': res.get('economic_state_validated'),
            'economic_reason': res.get('economic_reason'),
        }
        evs.candidate_actions = ['fold', 'call', 'raise']
        evs.chosen = res['action']
        return evs

    def _reconstructed_pot(self, hand, board):
        """Suma de las contribuciones observadas hasta la calle actual.

        Devuelve None si no se puede reconstruir (sin historial o montos
        no observados). No inventa rake ni ajustes.
        """
        if not isinstance(hand, dict):
            return None
        streets = hand.get('streets') or {}
        n_board = len(board) if board else 0
        if n_board <= 0:
            target_streets = ['preflop']
        elif n_board <= 3:
            target_streets = ['preflop', 'flop']
        elif n_board == 4:
            target_streets = ['preflop', 'flop', 'turn']
        else:
            target_streets = ['preflop', 'flop', 'turn', 'river']
        total = 0.0
        any_observed = False
        for st in target_streets:
            data = streets.get(st) or {}
            actions = data.get('actions') or []
            for a in actions:
                amt = a.get('amount')
                if amt is None:
                    continue
                try:
                    amt = float(amt)
                except (TypeError, ValueError):
                    continue
                if amt < 0:
                    continue
                total += amt
                if a.get('amount_type') == 'observed' or a.get('inferred'):
                    any_observed = True
        if not any_observed and total == 0:
            return None
        return total if total > 0 else None

    def _log_provisional_postflop(self, state, hero_pid, villain, hero, board,
                                  pot, to_call, effective_stack, evs, perfil,
                                  name, street, preview=False):
        """Registra una recomendación provisional postflop en el decision log.

        No calcula equity ni EV. Solo persiste lo que la política provisional
        ya decidió, con su procedencia e incertidumbre.
        """
        if getattr(self, 'decision_log', None) is None:
            return None
        from .situation import Situation
        try:
            pot_f = float(pot)
            to_call_f = float(to_call)
            stack_f = float(effective_stack)
        except (TypeError, ValueError):
            return None
        sit = Situation(
            hero_codes=tuple(hero), board_codes=tuple(board),
            position=self._pos_of(hero_pid, state) or '',
            street=street, equity=None,
            pot_odds=(to_call_f / (pot_f + to_call_f)
                      if pot_f + to_call_f > 0 else None),
            spr=(stack_f / pot_f if pot_f > 0 else None),
        )
        evidence = getattr(evs, 'model_evidence', None) or {}
        label = f'{perfil} {name}'
        try:
            return self._log_recommendation(
                state, hero_pid, villain, sit, evs, label,
                villain_range=None, to_call=to_call_f,
                effective_stack=stack_f,
                rules_inputs={
                    'street': street,
                    'provisional': True,
                    'policy': evidence.get('policy_provenance'),
                },
                situation_inputs={
                    'hero_codes': list(hero), 'board_codes': list(board),
                    'pot_before_call': pot_f, 'to_call': to_call_f,
                    'stack_effective': stack_f,
                    'position': sit.position, 'street': street,
                },
                ev_inputs={
                    'pot': pot_f, 'to_call': to_call_f, 'stack': stack_f,
                    'runout': False,
                },
                motor_settings={'runout': False, 'n_runouts': 0,
                                'tree': False},
                runout=False, preview=preview)
        except Exception as e:
            print('DEBUG: _log_recommendation raised:', repr(e), file=__import__('sys').stderr)
            return None

    def _preflop_only_fallback(self, hero_pid, hand):
        reco = getattr(self, '_last_preflop_reco', None)
        if not isinstance(reco, dict):
            return None
        hand_id = (hand or {}).get('hand_id') if isinstance(hand, dict) else None
        if reco.get('hand_id') != hand_id:
            return None
        if reco.get('hero_pid') != hero_pid:
            return None
        return EvTable(
            ev={},
            pot=0.0,
            hero_equity=0.0,
            decision_scope='preflop_only',
            historical_preflop={
                'action': reco.get('chosen'),
                'frequencies': dict(reco.get('ev') or {}),
                'preflop_table_audit': reco.get('preflop_table_audit'),
            },
        )

    def _abstain_postflop(self, reason, *, details=None):
        """Abstención que no produce EV, acción ni callback estratégico."""
        self.last_reco_reason = reason
        self.last_reco_abstention = {
            'status': 'no_recommendation', 'reason': reason,
            'details': details or {},
        }
        ctx = getattr(self, '_diag_context', {}) or {}
        self._record_abstention(
            'postflop', reason, hero_pos=ctx.get('hero_pos'),
            street=ctx.get('street'), facing=ctx.get('facing'),
            pending_action=ctx.get('pending_action'),
            details=details,
            state=getattr(self, '_abstention_state', None))
        return None

    def _initial_range_for_villain(self, profile, villain_pos, player_id=None):
        """Consulta únicamente la categoría estricta y tabla de ese nodo."""
        hand = getattr(getattr(self, 'rec', None), 'hand', None)
        query = _strict_preflop_range_query(hand, villain_pos)
        if query.get('status') != 'resolved':
            return None, {
                'status': 'initial_range_unresolved',
                'reason': query.get('reason'), 'query': query,
            }
        table, source_key, coverage = lookup_table(
            query['table_action'], villain_pos, query['villain_pos'])
        prior = {
            'requested_key': table_key(query['table_action'], villain_pos,
                                       query['villain_pos']),
            'source_key': source_key, 'coverage': coverage,
            'fallback_used': False,
            'classification': 'exact' if coverage == 'exact' else
                              'alias' if coverage == 'alias' else 'missing',
            'matrix_provenance': 'unknown',
            'strategic_validation': 'not_established',
        }
        if table is None or coverage not in ('exact', 'alias'):
            return None, {
                'status': 'coverage_insufficient',
                'reason': 'preflop_table_missing_for_resolved_node',
                'query': query, 'prior': prior,
            }
        range_model = self.models.range_model
        player_name = self._stable_player_name(player_id)
        player_profile = None
        if player_name:
            player_profile = (getattr(range_model, 'profiles', None)
                              and range_model.profiles.profiles.get(player_name))
        stat = SPOT_STAT.get(query['denom'])
        stat_opp, stat_act = ((player_profile.counts.get(stat, (0, 0)))
                              if player_profile is not None and stat else (0, 0))
        personalized = bool(
            player_profile is not None and player_profile.label == profile
            and profile in (PEZ, TIBURON) and stat_opp > 0
            and callable(getattr(range_model, 'prob_vec_player', None)))
        if personalized:
            reach = range_model.prob_vec_player(
                player_name, query['denom'], query['category'],
                pos=villain_pos, villain_pos=query['villain_pos'])
            omega = range_model.player_omega(player_name, query['denom'])
            source = 'profile_range:individual_omega:%s:prior_%s:%s' % (
                player_name, coverage, source_key)
        else:
            reach = range_model.prob_vec(
                profile, query['denom'], query['category'], pos=villain_pos,
                villain_pos=query['villain_pos'])
            omega = None
            source = 'profile_range:prior_%s:%s' % (coverage, source_key)
        if query.get('range_provenance') == 'proxy:first_action':
            source = source + ':proxy:first_action'
        rs = RangeState(reach=reach, position=villain_pos, source=source)
        prior['model_range_source'] = source
        prior['range_formula'] = (
            'ProfileRangeModel per-player omega over group counts and declared '
            'table prior' if personalized else
            'ProfileRangeModel group counts shrinkage over the declared table prior')
        prior['player_identity'] = player_name
        prior['range_provenance'] = query.get('range_provenance', 'exact')
        prior['multiple_decisions_ignored'] = bool(
            query.get('multiple_decisions_ignored', False))
        prior['voluntary_decisions_count'] = query.get(
            'voluntary_decisions_count', 1)
        prior['first_action_used'] = query.get('first_action_used')
        prior['proxy_reason'] = query.get('proxy_reason')
        prior['identity_resolution'] = (
            'exact_configured_name' if player_name else 'no_exact_history_match')
        prior['individual_stat'] = stat
        prior['individual_opportunities'] = int(stat_opp)
        prior['individual_actions'] = int(stat_act)
        prior['individual_omega'] = omega
        prior['individual_range_used'] = personalized
        if player_profile is not None:
            prior['historical_group_label'] = player_profile.label
            prior['profile_hand_denominator'] = player_profile.n
            reliability_fn = getattr(player_profile, 'reliability', None)
            prior['profile_reliability_band'] = (
                reliability_fn() if callable(reliability_fn) else 'unavailable')
            prior['profile_posterior_confidence'] = getattr(
                player_profile, 'confidence', None)
            prior['profile_stack_mean'] = getattr(
                player_profile, 'stack_mean', None)
            prior['profile_label_role'] = 'historical_group_prior_not_individual_probability'
            prior['profile_label_caveat'] = (
                'serving accepts the group only when VPIP/PFR denominators '
                'support the same no-stack label; it remains a group prior')
            prior['profile_stat_denominators'] = {
                k: int(v[0]) for k, v in player_profile.counts.items()}
        return rs, {
            'status': 'valid', 'query': query, 'prior': prior,
            'profile': profile,
            'profile_resolution': (
                'matched_name_individual_preflop_omega' if personalized else
                ('matched_historical_group_prior'
                 if player_name and profile in (PEZ, TIBURON) else
                 ('matched_identity_rejected_to_general_prior'
                  if player_name else 'unknown_profile_general_prior'))),
        }

    @staticmethod
    def _postflop_likelihood_coverage(model, profile, street, facing,
                                      board, action, vector,
                                      active_buckets=None):
        """Comprueba que cada bucket tenga likelihood respaldado, sin plano."""
        evidence_fn = getattr(model, 'evidence_for_vector', None)
        if not callable(evidence_fn):
            return False, {
                'status': 'unavailable',
                'reason': 'postflop_likelihood_provenance_unavailable',
            }
        try:
            evidence = evidence_fn(profile, street, facing, board, action)
        except Exception as exc:
            return False, {
                'status': 'unavailable',
                'reason': 'postflop_likelihood_evidence_error:%s' % exc,
            }
        buckets = evidence.get('buckets')
        if not isinstance(buckets, list) or not buckets:
            return False, {
                'status': 'unavailable',
                'reason': 'postflop_bucket_evidence_missing',
                'evidence': evidence,
            }
        unsupported = []
        no_action_support = []
        covered_buckets = set(active_buckets or
                              evidence.get('bucket_ids_present_on_board', []))
        for item in buckets:
            prior = item.get('prior_evidence') or {}
            source = prior.get('source')
            prior_source = item.get('model_prior_source')
            if (item.get('bucket') in covered_buckets
                    and item.get('estimate') == 0.0
                    and item.get('action_observation_count', 0) == 0):
                no_action_support.append(item.get('bucket'))
            backed_by_observations = (
                item.get('observation_count', 0) > 0
                and prior_source not in ('flat_no_oracle',
                                         'flat_oracle_no_cell',
                                         'empirical_no_compatible_prior'))
            backed_by_context_prior = (
                prior.get('distribution_available')
                and source in ('granular', 'por_facing', 'poblacion_facing')
                and prior.get('support_observations', 0) > 0)
            if not (backed_by_observations or backed_by_context_prior):
                unsupported.append({
                    'bucket': item.get('bucket'),
                    'observation_count': item.get('observation_count', 0),
                    'prior_source': source or prior_source,
                    'support_observations': prior.get('support_observations', 0),
                })
        if unsupported:
            return False, {
                'status': 'incomplete',
                'reason': 'postflop_action_without_supported_likelihood',
                'unsupported_buckets': unsupported,
                'evidence': evidence,
            }
        if no_action_support:
            return False, {
                'status': 'incomplete',
                'reason': 'zero_likelihood_without_action_observations',
                'unsupported_buckets': no_action_support,
                'evidence': evidence,
            }
        values = np.asarray(vector, dtype=np.float64)
        if (values.shape != (1326,) or not np.all(np.isfinite(values))
                or np.any(values < 0.0) or np.any(values > 1.0 + 1e-6)):
            return False, {
                'status': 'unavailable',
                'reason': 'postflop_likelihood_invalid_vector',
                'evidence': evidence,
            }
        return True, {'status': 'usable', 'evidence': evidence}

    def _replay_postflop_range(self, rs, profile, villain_pos):
        """Replay chronológico; cualquier acción sin likelihood invalida uso."""
        model = self.models.postflop_model
        trace = []
        records = _villain_postflop_actions(
            getattr(getattr(self, 'rec', None), 'hand', None), villain_pos,
            with_metadata=True)
        seen = set()
        for event in records:
            street, facing, action, board_str, metadata = event
            identity = (street, metadata.get('event_id')) if metadata.get(
                'event_id') is not None else (
                    street, facing, action, board_str, metadata.get('provenance'))
            if identity in seen:
                continue
            seen.add(identity)
            entry = {
                'street': street, 'facing': facing, 'action': action,
                'board': board_str, 'provenance': metadata.get('provenance'),
                'event_id': metadata.get('event_id'), 'applied': False,
            }
            if action not in ('x', 'b', 'c', 'r', 'f'):
                entry.update(status='unincorporated',
                             reason='postflop_action_unrecognized')
                trace.append(entry)
                return False, trace, entry['reason']
            board = [c.strip() for c in board_str.split(',') if c.strip()] \
                if board_str else []
            try:
                vector = model.prob_vec(profile, street, facing, board, action)
            except Exception as exc:
                entry.update(status='unincorporated',
                             reason='postflop_likelihood_error:%s' % exc)
                trace.append(entry)
                return False, trace, entry['reason']
            active_buckets = None
            try:
                from .cards import card_id
                board_ids = np.asarray([card_id(c) for c in board],
                                       dtype=np.intp)
                _scores, bucket_ids = model._board_buckets(board_ids)
                legal_reach = (rs.legal_mask & (rs.reach > 0.0))
                active_buckets = set(int(b) for b in
                                     bucket_ids[legal_reach].tolist())
            except (AttributeError, ValueError):
                # Los modelos reales tienen buckets; un adapter de test puede
                # omitirlos. Sin máscara de reach, la evidencia considera
                # todos los buckets legales del board.
                active_buckets = None
            usable, coverage = self._postflop_likelihood_coverage(
                model, profile, street, facing, board, action, vector,
                active_buckets=active_buckets)
            entry['likelihood'] = coverage
            if not usable:
                entry.update(status='unincorporated',
                             reason=coverage.get('reason'))
                trace.append(entry)
                return False, trace, entry['reason']
            before = rs.reach.copy()
            rs.update(vector)
            rs.nullify_blocked()
            if rs.is_empty:
                entry.update(status='unincorporated',
                             reason='empty_posterior_after_observed_action')
                trace.append(entry)
                rs.reach = before
                return False, trace, entry['reason']
            entry.update(status='applied', applied=True)
            trace.append(entry)
        return True, trace, None

    def _pos_map(self, state):
        """pid -> posición de mesa en la mano en curso (None si no se sabe)."""
        out = {}
        for pid in PLAYER_IDS:
            try:
                out[pid] = self._pos_of(pid, state)
            except Exception:
                out[pid] = None
        return out

    def _hero_folded(self, state, hero_pid=None):
        """True si el hero ya se retiró según la mano que se está grabando."""
        hero_pid = hero_pid or self._hero_pid()
        pos = self._pos_map(state).get(hero_pid)
        return bool(pos) and pos in self._recorded_folds()

    def _next_to_act(self, state, hero_pid=None):
        """True si a `hero_pid` le toca actuar AHORA, según la mano grabada.

        El turno no se deduce solo de "el héroe debe fichas": tras una subida,
        los jugadores intermedios todavía pueden actuar. Se exige que no quede
        ningún jugador entre el último agresor y el héroe (en orden cíclico)
        sin responder. Sin apuesta, actúa el primero que aún no lo ha hecho.
        Si el historial no permite decidirlo, devuelve False: no se inventa
        un turno para forzar una recomendación.
        """
        hero_pid = hero_pid or self._hero_pid()
        hand = getattr(self.rec, 'hand', None)
        if not hand:
            return False
        street = hand.get('current_street') or 'preflop'
        actions = ((hand.get('streets') or {}).get(street)
                   or {}).get('actions') or []
        pos_of = self._pos_map(state)
        hero_pos = pos_of.get(hero_pid)
        if not hero_pos:
            return False
        folds = self._recorded_folds()
        if hero_pos in folds:
            return False
        hero_stake = state.get(f'{hero_pid}_stake')
        if hero_stake is not None and hero_stake <= 0.01:
            return False        # all-in: no queda decisión por tomar

        present = []
        for pid in PLAYER_IDS:
            pos = pos_of.get(pid)
            if not pos or pos in folds:
                continue
            if state.get(f'{pid}_state') != 'activo':
                continue
            present.append(pos)
        order = _PREFLOP_ORDER if street == 'preflop' else _POSTFLOP_ORDER
        seq = [pos for pos in order if pos in present]
        if hero_pos not in seq:
            return False        # el hero no está en juego en esta mano
        if len(seq) <= 1:
            return False        # el hero es el único que queda: mano cerrada

        bets = {}
        can_act = []
        for pid, pos in pos_of.items():
            if pos not in seq:
                continue
            bets[pos] = state.get(f'{pid}_bet') or 0.0
            stake = state.get(f'{pid}_stake')
            if stake is None or stake > 0.01:
                can_act.append(pos)
        if hero_pos not in can_act:
            return False

        # Último agresor real de la calle. Un 'b' de <=BB preflop es un
        # limpe, no una subida (mismo criterio que el clasificador preflop).
        last_index = None
        last_pos = None
        for index, action in enumerate(actions):
            kind = action.get('action')
            if kind not in ('b', 'r'):
                continue
            if (street == 'preflop' and kind == 'b'
                    and _es_limpe_corto(action)):
                continue
            last_index, last_pos = index, action.get('pos')

        if last_pos is not None:
            if last_pos not in seq:
                return False    # agresor no identificable en la mesa actual
            if hero_pos == last_pos:
                return False    # el héroe ya agredió: no hay decisión abierta
            acted_since = {
                action.get('pos') for action in actions[last_index + 1:]
                if action.get('action') in ('x', 'c', 'f', 'b', 'r')
            }
            if hero_pos in acted_since:
                return False    # el héroe ya respondió a esta agresión
            ia = seq.index(last_pos)
            ih = seq.index(hero_pos)
            steps = (ih - ia) % len(seq)
            between = [seq[(ia + k) % len(seq)]
                       for k in range(1, steps)]
            pending = [pos for pos in between
                       if pos in can_act and pos not in acted_since]
            if pending:
                return False
            max_bet = max(bets.values(), default=0.0)
            return max_bet - bets.get(hero_pos, 0.0) > 0.01

        # Sin subida: actúa el primero que aún no ha actuado. Las ciegas `p`
        # no cuentan como decisión voluntaria; un limpe `b` sí.
        acted = {action.get('pos') for action in actions
                 if action.get('action') in ('x', 'c', 'f', 'b', 'r')}
        nxt = next((pos for pos in can_act if pos not in acted), None)
        return nxt == hero_pos

    def _hero_maybe_to_act(self, state):
        """Fallback sin OCR de botones (ver `_next_to_act`)."""
        if state.get(f'{self._hero_pid()}_state') != 'activo':
            return False
        return self._next_to_act(state)

    def _hero_act(self, state, pil):
        """True si es el turno del hero.

        Primero el botón de acción visible (StateMatcher); si no se reconoce
        (o es None), el turno se reconstruye desde la mano grabada
        (`_next_to_act`), no desde "hay un spot vivo"."""
        if state.get(f'{self._hero_pid()}_state') != 'activo':
            return False
        if self._hero_folded(state):
            return False
        try:
            label = self.reader.sm.read(pil, self._hero_pid())
        except Exception:
            label = None
        if label in HERO_ACTION_LABELS:
            return True
        return self._next_to_act(state)

    def _pid_act(self, pid, state, pil):
        """True si a ESE asiento le toca actuar ahora."""
        if state.get(f'{pid}_state') != 'activo':
            return False
        if self._hero_folded(state, pid):
            return False
        try:
            label = self.reader.sm.read(pil, pid)
        except Exception:
            label = None
        if label in HERO_ACTION_LABELS:
            return True
        return self._next_to_act(state, pid)

    def _alguna_hero_act(self, state, pil):
        """True si algún hero conocido y activo tiene decisión abierta.

        Con dos heroes, el turno puede ser del segundo. Si ninguno la
        tiene (ambos folded, o la mano ya en showdown), devuelve False: no
        se calcula nada y el registro de la mano sigue su curso.
        """
        for pid, _cards in self._heroes_conocidos(state):
            if self._pid_act(pid, state, pil):
                return True
        return False

    # ------------------------------------------------------------------

    def _max_bet(self, state):
        """(max_bet, pid) de la mayor apuesta en la mesa."""
        best, best_pid = 0.0, None
        for p in PLAYER_IDS:
            b = state.get(f'{p}_bet') or 0.0
            if b > best:
                best, best_pid = b, p
        return best, best_pid

    def _call_action_legality(self, state, hero_pid, to_call, street,
                              hero_pos, plan=None):
        """Valida que un CALL sea legal antes de aceptarlo.

        Devuelve `(ok, motivo)`. No convierte una ilegalidad en fold: el
        llamador debe abstenerse. Exige una apuesta rival pendiente y que el
        agresor no sea el propio héroe. El turno real lo decide `step`; aquí
        no se exige para no bloquear llamadas directas en tests.
        """
        if to_call is None:
            return False, 'to_call_unknown'
        try:
            to_call_f = float(to_call)
        except (TypeError, ValueError):
            return False, 'to_call_unknown'
        if to_call_f <= 1e-9:
            return False, 'to_call_zero_or_negative'
        hero_bet_raw = state.get(f'{hero_pid}_bet')
        if hero_bet_raw is None:
            return False, 'hero_bet_unknown'
        max_bet, aggressor = self._max_bet(state)
        try:
            hero_bet = float(hero_bet_raw)
        except (TypeError, ValueError):
            hero_bet = 0.0
        if max_bet <= hero_bet + 1e-9:
            return False, 'no_rival_bet'
        if aggressor == hero_pid:
            return False, 'self_aggression'
        if (plan is not None and getattr(plan, 'vs_pos', None)
                and hero_pos and plan.vs_pos == hero_pos):
            return False, 'node_self_aggression'
        return True, None

    def _preflop_contribution_state(self, hand, street='preflop'):
        """Contribución preflop reconstruida desde acciones observadas.

        `amount` es el nivel absoluto comprometido en la calle; la
        contribución de un jugador es el máximo de sus niveles (un fold
        posterior con 0 no borra lo ya aportado). Devuelve None si no hay
        historial con procedencia `amount_type='observed'`: sin esa evidencia
        no se compara un estado desconocido como si fuera cero.
        """
        if not isinstance(hand, dict):
            return None
        actions = (((hand.get('streets') or {}).get(street) or {})
                   .get('actions') or [])
        if not actions:
            return None
        if not any(a.get('amount_type') == 'observed' for a in actions):
            return None
        contributions = {}
        for action in actions:
            pos = action.get('pos')
            amount = _norm_amount(action.get('amount'))
            if not pos or amount is None or amount < 0:
                continue
            contributions[pos] = max(contributions.get(pos, 0.0), amount)
        if not contributions:
            return None
        return {
            'contributions': contributions,
            'max_bet': max(contributions.values()),
            'pot': sum(contributions.values()),
            'actions': len(actions),
        }

    def _hand_instance_key(self):
        hand = getattr(getattr(self, 'rec', None), 'hand', None) or {}
        return [hand.get('hand_id'), hand.get('date')]

    def _actions_signature(self, hand, street):
        actions = (((hand.get('streets') or {}).get(street) or {})
                   .get('actions') or [])
        return [
            {'pos': a.get('pos'), 'action': a.get('action'),
             'amount': _norm_amount(a.get('amount'))}
            for a in actions
        ]

    def _decision_fingerprint(self, state, hero_pid, street):
        """Identidad estable: instancia de mano + calle + secuencia + turno.

        No incluye el bote observado (ruido OCR): dos capturas del mismo
        estado producen la misma huella; una acción nueva cambia la secuencia
        y sí genera una decisión distinta.
        """
        hand = getattr(getattr(self, 'rec', None), 'hand', None) or {}
        try:
            hero_pos = self._pos_of(hero_pid, state)
        except Exception:
            hero_pos = None
        bets = {pid: _norm_amount(state.get(f'{pid}_bet'))
                for pid in PLAYER_IDS}
        max_bet = max([b for b in bets.values() if b is not None] or [0.0])
        return _stable_fingerprint({
            'hand': self._hand_instance_key(),
            'street': street,
            'hero_pos': hero_pos,
            'actions': self._actions_signature(hand, street),
            'bets': bets,
            'stacks': {pid: _norm_amount(state.get(f'{pid}_stake'))
                       for pid in PLAYER_IDS},
            'active': {pid: state.get(f'{pid}_state')
                       for pid in PLAYER_IDS},
            'hero_bet': bets.get(hero_pid),
            'max_bet': max_bet,
        })

    def _jerarquia(self, hero_pid, state):
        """Contexto de rivales para el modo sombra (motor/hierarchy.py).

        Todo se traduce a POSICIONES antes de llamar a hierarchy.py: los
        pids ('hero', 'p1'...) y las posiciones ('BTN', 'CO'...) son
        espacios distintos y mezclarlos hacía que el hero acabara en su
        propia lista de pendientes.

        Los pendientes son los jugadores activos que NO han acted en esta
        calle. Estar activo no significa tener una decisión pendiente.

        No cambia la recomendación: solo alimenta el registro sombra.
        """
        h = self.rec.hand
        if h is None:
            return None
        hero_pos = self._pos_of(hero_pid, state) or ''
        if not hero_pos:
            return None
        n_coms = len(_board_codes(state))
        street = _street_of(n_coms)
        acts = ((h.get('streets', {}) or {}).get(street, {}) or {}).get(
            'actions', []) or []
        if not acts:
            return None
        # F6.1.b: aquí solo se declara QUIÉN SIGUE EN LA MANO. El filtro de
        # "aún no ha actuado en esta calle" lo hace `pending_positions()`, la
        # única implementación. Antes esta función repetía ese filtro y
        # `classify_villains` lo repetía otra vez: el mismo dato, tres veces.
        activos = []
        for pid in PLAYER_IDS:
            # Defensa en profundidad: el hero se excluye por PID y por
            # posición. Las dos comprobaciones no son redundantes si
            # `_pos_of` falla (OCR, posición sin asignar) y devuelve otra
            # cosa para el hero: la primera lo captura igualmente.
            if pid == hero_pid:              # comparación entre PIDS
                continue
            if state.get(f'{pid}_state') != 'activo':
                continue
            pos = self._pos_of(pid, state)
            if pos and pos != hero_pos:
                activos.append(pos)
        return classify_villains(acts, hero_pos, activos)

    # ------------------------------------------------------------------
    # F6.2.b — rango del rival PRINCIPAL de la jerarquía
    # ------------------------------------------------------------------
    def _rango_main(self, state, jer, villain, hero, board, blockers,
                    rs_villain):
        """RangeState del rival `jer['main']`, para la `equity_main` del sombra.

        `jer['main']` es una POSICION, no un pid. Resolverla es el trabajo
        real de F6.2.b, y tiene que ser exacto:

          - cero candidatos  -> no hay nadie en esa posición (no se inventa)
          - varios candidatos-> la posición es ambigua (no se elige uno)

        Un rival puede haber hecho fold en una calle ANTERIOR y seguir
        `activo` ahora; por eso se exige `estado == 'activo'` además de que la
        posición case. `jer['main']` no puede ser un fold de ESTA calle
        (`classify_villains` saca `main` de agresores o de checkers, y un
        fold no está en ninguna de las dos listas), pero la comprobación se
        hace igual: es una defensa, no una suposición.

        Devuelve (range_state | None, codigo_motivo, detalle | None). El
        código va en `equity_main_note` y el detalle en
        `equity_main_note_detail`: el primero es estable y agregable, el
        segundo cambia caso a caso.
        """
        main_pos = jer.get('main')
        if not main_pos:
            return None, 'main_position_unresolved', 'sin posicion principal'

        candidatos = [pid for pid in PLAYER_IDS
                      if self._pos_of(pid, state) == main_pos
                      and state.get(f'{pid}_state') == 'activo']
        if len(candidatos) != 1:
            # `main_position_unresolved` es el CÓDIGO estable; el detalle
            # variable va aparte. Mezclarlos hacía imposible agrupar por
            # motivo (revision_2).
            return (None, 'main_position_unresolved',
                    '%d candidatos para %s' % (len(candidatos), main_pos))
        pid = candidatos[0]

        # Si el principal ES el rival de producción, el rango ya está
        # construido y bloqueado: reutilizarlo evita pagar `prob_vec` dos
        # veces sin cambiar el resultado.
        #
        # ACOPLAMIENTO, a propósito: reutilizar ata `equity_main` a
        # `equity_production`. Hoy es correcto (mismo jugador, mismo rango) y
        # ahorra un `prob_vec` + refinado postflop. Si algún día producción
        # cambia cómo construye su rango, esta equity cambia con ella sin que
        # nada lo diga. Por eso `position` se fija SIEMPRE, también aquí: así
        # `equity_main_source` sigue diciendo contra quién se calculó, y no
        # queda atado a lo que devuelva el rango reutilizado.
        #
        # `rs_villain` puede ser None si quien llama no construyó el rango de
        # producción (un test, por ejemplo). No es un error: en ese caso se
        # construye desde cero, que es lo correcto.
        if pid == villain and rs_villain is not None:
            rs_villain.position = main_pos
            return rs_villain, None, pid

        perfil = self._perfil_for(pid, state)
        rs, range_info = self._initial_range_for_villain(
            perfil, main_pos, player_id=pid)
        if rs is None:
            return None, 'main_range_unavailable', range_info.get('reason')
        # Sin esto, `_equity_vs_rival` devuelve `getattr(rs,'position','') or
        # 'main'` y `equity_main_source` valía siempre 'main'. MEDIDO: así era.
        rs.position = main_pos
        rs.set_known_cards(list(hero) + list(board) + list(blockers))
        if rs.is_empty:
            return None, 'empty_range_after_blockers', 'sin combos legales'
        usable, _trace, reason = self._replay_postflop_range(
            rs, perfil, main_pos)
        if not usable:
            return None, 'main_range_unavailable', reason
        return rs, None, pid

    def _equity_main_sombra(self, state, jer, villain, hero, board, blockers,
                            rs_villain, reg):
        """Escribe las cuatro claves de `equity_main` sobre `reg`.

        `reg` es el dict del registro sombra. ES LO UNICO que se escribe: por
        eso la accion no puede cambiar. Cualquier fallo se anota con su
        motivo y se sigue, nunca se propaga.

        Contrato:

          - `equity_main`           float o None. Nunca 0.0 como sustituto.
          - `equity_main_available` bool. False = no se pudo calcular.
          - `equity_main_source`    la POSICION del rival principal contra
                                    cuyo rango se calculo. Antes valia siempre
                                    `'main'`, porque `RangeState.position`
                                    nace vacio y nadie la fijaba: el campo
                                    no llevaba ninguna identidad.
          - `equity_main_note`      CÓDIGO estable del motivo, o None. Es lo
                                    agregable; no lleva texto variable.
          - `equity_main_note_detail` el detalle que cambia caso a caso, para
                                    leerlo sin parsear el código.

        La separación código/detalle es deliberada (revision_2): mezclar
        identificadores estables con texto libre impide agrupar por motivo.
        """
        def _dejar(codigo, detalle=None):
            reg['equity_main'] = None
            reg['equity_main_available'] = False
            reg['equity_main_source'] = None
            reg['equity_main_note'] = codigo
            reg['equity_main_note_detail'] = detalle

        # El try envuelve TODO el cuerpo, no solo el cálculo: un fallo al
        # construir el rango tampoco debe propagarse. El bloque sombra tiene
        # su propia guarda, pero un método que se protege a sí mismo es seguro
        # para cualquier llamador futuro.
        # El import va FUERA del try a proposito (revision_1 §3): si
        # `recommend_loop` no se puede importar, eso no es un fallo de
        # `equity_main`, es un fallo estructural del modulo, y debe verse en
        # la traza en vez de quedar anotado como "no se pudo calcular".
        from .recommend_loop import _equity_vs_rival

        try:
            rs_main, codigo, detalle = self._rango_main(
                state, jer, villain, hero, board, blockers, rs_villain)

            if rs_main is None:
                # No se sustituye por `villain_pos`: justo se quiere medir un
                # rival que puede ser DISTINTO del de producción.
                _dejar(codigo, detalle)
                return

            eq_main, src_main, err_main = _equity_vs_rival(
                rs_main, hero, board)
        except Exception as e:          # no debe tumbar la recomendación
            _dejar('error', str(e))
            return

        reg['equity_main'] = eq_main
        reg['equity_main_available'] = eq_main is not None
        reg['equity_main_source'] = src_main
        # `err_main` llega como `'equity_calculation_failed: <texto>'`: se
        # separa en código y detalle para que el primero sea agregable.
        if err_main is None:
            reg['equity_main_note'] = None
            reg['equity_main_note_detail'] = None
        else:
            cod, _, det = err_main.partition(':')
            cod, det = cod.strip(), det.strip() or None
            if cod not in CODIGOS_EQUITY_MAIN:
                # Sin esta comprobacion, el campo "estable" se volveria texto
                # libre en cuanto `_equity_vs_rival` anadiera un motivo nuevo,
                # y nada lo notaria. Se marca como desconocido CONSERVANDO el
                # texto: ni se pierde la informacion ni se finge que sea un
                # codigo del vocabulario.
                reg['equity_main_note'] = 'unknown'
                reg['equity_main_note_detail'] = (
                    cod + (': ' + det if det else ''))
                return
            reg['equity_main_note'] = cod
            reg['equity_main_note_detail'] = det

    def _state_key(self, state):
        """Firma completa de decisión para ignorar frames repetidos.

        Incluye cartas, apuestas/stacks/estados y acciones observadas para que
        dos decisiones distintas de una misma mano/calle no colisionen aunque
        el bote o la apuesta máxima coincidan.
        """
        hand = self.rec.hand if self.rec.hand is not None else {}
        players = tuple(
            (pid, state.get(f'{pid}_state'), state.get(f'{pid}_stake'),
             state.get(f'{pid}_bet')) for pid in PLAYER_IDS)
        actions = []
        for street, data in (hand.get('streets') or {}).items():
            for action in (data or {}).get('actions') or []:
                actions.append((street, action.get('pos'), action.get('action'),
                                action.get('amount'),
                                action.get('amount_type')))
        return (
            hand.get('hand_id'),
            hand.get('current_street'),
            tuple(_board_codes(state)),
            tuple(self._hero_cards_of(state)),
            state.get('pot'),
            players,
            tuple(actions),
        )

    # ------------------------------------------------------------------

    def _hero_cards_fallback(self):
        """Cartas del hero registradas al INICIO de la mano (fuente de verdad).

        Se congelan en `start_hand` y no cambian (ni siquiera con el OCR en
        vivo) hasta que la mano anterior se haya guardado (`rec.hand` None):
        tras un fold el OCR pueda leer basura que NO debe reescribir la mano."""
        h = self.rec.hand
        if h is None:
            return []
        hp = self._hero_pid()
        for p in h.get('players', []):
            if p.get('_id') == hp:
                cards = p.get('cards') or ''
                return [c for c in _cards_to_codes(cards) if c][:2]
        return []

    def _board_fallback(self):
        """Board del street actual registrado (si OCR no vio comunitarias)."""
        h = self.rec.hand
        if h is None:
            return []
        st = h.get('current_street', 'flop')
        s = (h.get('streets', {}) or {}).get(st, {}) or {}
        return [c for c in _cards_to_codes(s.get('board', [])) if c][:5]

    def _abstain_preflop(self, reason, *, plan=None, coverage=None):
        """Abstención preflop explícita: no crea EvTable ni muestrea.

        Se registra en `last_reco_reason` (lo consume la GUI/paridad) y en
        `last_preflop_abstention` (detalle inspeccionable). Devolver None es
        deliberado: ningún selector puede convertir esta ausencia en fold.
        """
        self.last_reco_reason = reason
        self.last_preflop_abstention = {
            'reason': reason,
            'plan': plan.as_dict() if plan is not None else None,
            'coverage': list(coverage or ()),
        }
        ctx = getattr(self, '_diag_context', {}) or {}
        self._record_abstention(
            'preflop', reason, hero_pos=ctx.get('hero_pos'),
            street=ctx.get('street', 'preflop'), facing=ctx.get('facing'),
            pending_action=ctx.get('pending_action'),
            details={'plan': plan.as_dict() if plan is not None else None,
                     'coverage': list(coverage or ())},
            state=getattr(self, '_abstention_state', None))
        return None

    def _recom_preflop(self, state, hero, hero_pos, hero_bet, pot, to_call,
                       perfil, name, on_reco, verbose, seed=None,
                       hero_pid=HERO_PID, villain_pid=None,
                       effective_stack=None, preview=False):
        """Recomendación PREFLOP desde las matrices (data/preflop_matrices.json).

        El nodo se reconstruye con el contrato estricto
        (`preflop_contract.final_context`) a partir de TODAS las acciones
        previas, incluidas las subidas del propio héroe. No se usa el conteo
        antiguo que ignoraba al héroe.

        Antes de muestrear se resuelve la cobertura. Si falta una tabla
        necesaria (missing/unknown/impossible o coverage_gap sin fallback
        autorizado), el motor se abstiene: no crea EvTable, no muestrea y deja
        el motivo en `last_reco_reason`/`last_preflop_abstention`. Una
        ausencia de tabla NUNCA se convierte en fold 100%.

        La acción se SORTEA con las frecuencias de la matriz (incluido el fold
        implícito del residuo 1 − Σ), no un argmax seco. Devuelve un EvTable
        con `preflop=True`, la acción sorteada en `evs.chosen` y las
        frecuencias en `ev` para el panel."""
        _hand = getattr(self.rec, 'hand', None)
        _hand_id = _hand.get('hand_id') if isinstance(_hand, dict) else None
        if getattr(self, '_last_preflop_reco', None) is not None and \
                self._last_preflop_reco.get('hand_id') != _hand_id:
            self._last_preflop_reco = None
        actions = []
        if self.rec.hand is not None:
            actions = (self.rec.hand.get('streets', {}).get('preflop', {})
                       or {}).get('actions', [])
        self._abstention_state = state
        active_opponents = [
            pid for pid in PLAYER_IDS
            if pid != hero_pid and state.get(f'{pid}_state') == 'activo'
        ]
        n_players_pre = 1 + len(active_opponents)
        # Contexto diagnóstico de la abstención. No interviene en la decisión.
        self._diag_context = {
            'node': 'preflop', 'hero_pos': hero_pos, 'street': 'preflop',
            'facing': None, 'n_players': n_players_pre,
            'pending_action': ('call' if to_call and to_call > 1e-9
                               else 'check'),
        }
        # Contrato en sombra: compara el estado que van a leer las tablas con
        # la lectura contextual. No se usa para elegir tabla ni acción.
        self._preflop_shadow_hero(actions, hero_pos)
        self.last_preflop_abstention = None

        # Nodo de decisión reconstruido desde TODAS las acciones previas,
        # incluidas las subidas del propio héroe. `final_context` usa el
        # contrato estricto (`walk_preflop`): no es un conteo de caracteres.
        preflop_steps = walk_preflop(actions)
        context = (preflop_steps[-1].after if preflop_steps
                   else final_context(actions))
        plan = plan_from_context(context)
        self._diag_context['facing'] = self._preflop_facing_label(plan)
        hand_idx = _combo_index(hero)
        if hand_idx is None:
            self.last_reco_reason = 'invalid_hero_cards'
            self._record_abstention(
                'preflop', self.last_reco_reason,
                hero_pos=hero_pos, street='preflop',
                facing=self._diag_context.get('facing'))
            return None
        if plan.status != 'resolved':
            return self._abstain_preflop(
                'preflop_sequence_unresolved:%s'
                % (plan.reason or 'unknown'), plan=plan)

        # LIVE-FIX-1 §2: la subida que define el nodo no puede ser del héroe.
        # Si el último agresor es el propio héroe, no hay decisión abierta:
        # la acción pendiente pertenece a otro jugador. Abstenerse, no
        # resolver `Call_OR_*` con la posición del héroe.
        if plan.raises_before > 0 and plan.vs_pos and hero_pos \
                and plan.vs_pos == hero_pos:
            return self._abstain_preflop(
                'preflop_node_self_aggression:last_aggressor_is_hero',
                plan=plan)

        # LIVE-FIX-1 §1: un nodo con subida previa exige una cantidad a
        # igualar. `to_call == 0` con `raises_before > 0` es una contradicción
        # (H_1581/H_1386): no se acepta la tabla ni la política provisional.
        if plan.raises_before > 0 and (to_call is None or to_call <= 1e-9):
            return self._abstain_preflop(
                'preflop_economic_inconsistent:raise_node_without_to_call',
                plan=plan)
        # Stack efectivo 0.0 es el centinela legado de desconocido, no un
        # stack real de cero. Solo se contrasta cuando hay un valor positivo
        # verificable.
        try:
            _stack_value = (float(effective_stack)
                            if effective_stack is not None else None)
        except (TypeError, ValueError):
            _stack_value = None
        try:
            _to_call_value = (float(to_call)
                              if to_call is not None else None)
        except (TypeError, ValueError):
            _to_call_value = None
        if (_stack_value is not None and _stack_value > 1e-9
                and _to_call_value is not None
                and _to_call_value > _stack_value + 0.01):
            return self._abstain_preflop(
                'preflop_economic_inconsistent:to_call_exceeds_effective_stack('
                'to_call=%.2f,stack=%.2f)' % (_to_call_value, _stack_value),
                plan=plan)

        # LIVE-FIX-1 §3: contraste del estado económico con el historial
        # observado (solo si el historial tiene procedencia `observed`).
        _recon = self._preflop_contribution_state(_hand)
        if _recon is not None:
            _hero_contrib = _recon['contributions'].get(hero_pos)
            if _hero_contrib is None:
                # El ledger puede no haber registrado la ciega del héroe
                # (p.ej. modo hu_in_6max renombra el SB como BTN). El bet
                # observado del héroe es la mejor fuente para su propia
                # contribución: no se inventa un 0.
                try:
                    _obs_hero_bet = (float(hero_bet)
                                     if hero_bet is not None else 0.0)
                except (TypeError, ValueError):
                    _obs_hero_bet = 0.0
                if _obs_hero_bet > 0:
                    _hero_contrib = _obs_hero_bet
                elif hero_pos in ('SB', 'BB'):
                    _hero_contrib = None   # ciega no registrada: incompleto
                else:
                    _hero_contrib = 0.0
            if _hero_contrib is not None:
                _recon_to_call = max(_recon['max_bet'] - _hero_contrib, 0.0)
                if to_call is None:
                    return self._abstain_preflop(
                        'preflop_economic_inconsistent:to_call_unknown_with_observed_history',
                        plan=plan)
                try:
                    _obs_to_call = float(to_call)
                except (TypeError, ValueError):
                    _obs_to_call = 0.0
                if abs(_recon_to_call - _obs_to_call) > 0.15:
                    return self._abstain_preflop(
                        'preflop_economic_inconsistent:to_call_mismatch('
                        'observed=%.2f,reconstructed=%.2f)'
                        % (_obs_to_call, _recon_to_call), plan=plan)
            if pot is not None and _recon['pot'] > 0:
                try:
                    _obs_pot = float(pot)
                except (TypeError, ValueError):
                    _obs_pot = 0.0
                if abs(_obs_pot - _recon['pot']) > max(
                        2.0, 0.15 * _recon['pot']):
                    return self._abstain_preflop(
                        'preflop_economic_inconsistent:pot_mismatch('
                        'observed=%.2f,reconstructed=%.2f)'
                        % (_obs_pot, _recon['pot']), plan=plan)

        squeeze_in_history = any(
            step.classification.category == 'squeeze'
            for step in preflop_steps)
        if squeeze_in_history and plan.raises_before == 2:
            return self._abstain_preflop(
                'preflop_distribution_unavailable:'
                'response_after_squeeze', plan=plan)

        # Nodo squeeze/over-call: hay apertura y caller(es) previos.
        # Politica restringida SQ_OC: solo BB (ambas tablas) y SB (solo SQUEEZE).
        sq_oc_node = (plan.raises_before == 1 and plan.callers_before > 0
                      and hero_pos in ('BB', 'SB'))
        provisional_node = (
            (plan.table_call == 'Call_OR' and hero_pos == 'SB'
             and plan.limps_before == 0 and plan.callers_before == 0)
            or (plan.table_call == 'Call_3B' and plan.limps_before == 0))
        if plan.raises_before == 1 and plan.callers_before > 0:
            callers = []
            raise_seen = False
            for x in actions:
                act = x.get('action')
                pos = x.get('pos')
                _amt = x.get('amount')
                amt = float(_amt) if _amt is not None else 0.0
                if pos == hero_pos:
                    continue
                if act in ('b', 'r') and amt > 1.0 + 1e-9:
                    raise_seen = True
                elif act == 'c' and raise_seen and pos not in callers:
                    callers.append(pos)
            if hero_pos == 'BB':
                vs_key = '%s+BTN' % plan.vs_pos
                exact = (len(callers) == 1 and callers[0] == 'BTN')
                tag = ('[SQ_OC_RESTRICTED]' if exact else '[SQ_OC_PROXY_CALLER]')
                f_sq = _pf_freq('SQUEEZE', hero_pos, vs_key, hand_idx)
                f_oc = _pf_freq('Over_Call', hero_pos, vs_key, hand_idx)
                if f_sq is None or f_oc is None:
                    return self._abstain_preflop(
                        'preflop_distribution_unavailable:'
                        'squeeze_or_overcall_node', plan=plan)
                if f_sq >= 1.0:
                    ev = {'subir': 1.0}
                    label_spot = ('vs squeeze (%s): squeeze 100%% %s'
                                  % (plan.vs_pos, tag))
                elif f_oc >= 1.0:
                    ev = {'igualar': 1.0}
                    label_spot = ('vs squeeze (%s): over-call 100%% %s'
                                  % (plan.vs_pos, tag))
                else:
                    ev = {'retirar': 1.0}
                    label_spot = ('vs squeeze (%s): fold 100%% %s'
                                  % (plan.vs_pos, tag))
            elif hero_pos == 'SB':
                vs_key = '%s+BTN' % plan.vs_pos
                exact = (len(callers) == 1 and callers[0] == 'BTN')
                tag = ('[SQ_OC_RESTRICTED]' if exact else '[SQ_OC_PROXY_CALLER]')
                f_sq = _pf_freq('SQUEEZE', hero_pos, vs_key, hand_idx)
                if f_sq is None:
                    return self._abstain_preflop(
                        'preflop_distribution_unavailable:'
                        'squeeze_or_overcall_node', plan=plan)
                if f_sq >= 1.0:
                    ev = {'subir': 1.0}
                    label_spot = ('vs squeeze (%s): squeeze 100%% %s'
                                  % (plan.vs_pos, tag))
                else:
                    ev = {'retirar': 1.0}
                    label_spot = ('vs squeeze (%s): fold 100%% %s'
                                  % (plan.vs_pos, tag))
            else:
                return self._abstain_preflop(
                    'preflop_distribution_unavailable:'
                    'squeeze_or_overcall_node', plan=plan)

        # BB sin apuesta: la tabla OR_BB no existe por contrato
        # (`intentional_check_option`). No es un fold: la única acción
        # modelada es pasar. Se declara la razón estructural.
        structural_bb_check = (
            plan.raises_before == 0
            and plan.limps_before == 0
            and hero_pos == 'BB'
            and to_call <= 0
        )
        queries = [(q, hero_pos, plan.vs_pos)
                   for q in ([plan.table_raise] if plan.raises_before == 1
                             else [plan.table_raise, plan.table_call])
                   if q]
        source_context = {
            'sequence_status': ('valid' if plan.context.state_valid
                                else 'incomplete'),
            'raises_before': plan.raises_before,
            'limps_before': plan.limps_before,
            'callers_before': plan.callers_before,
            'aggressors': list(plan.context.aggressors),
            'aggressor_amounts': list(plan.context.aggressor_amounts),
            # Evidencia de secuencia: el héroe ya subió y vuelve a decidir
            # frente a un 3-bet/4-bet. Sin esto, el clasificador estático
            # marcaría como imposible un 4-bet válido (BTN abre, SB 3-betea).
            'hero_prior_aggressor': bool(
                hero_pos and hero_pos in plan.context.aggressors),
            # El héroe ya actuó (call/raise/check): puede volver a decidir
            # frente a una subida de un asiento posterior en el orden.
            'hero_already_acted': bool(
                hero_pos and hero_pos in plan.context.players_acted),
        }
        coverage = []
        if not structural_bb_check and not sq_oc_node and not provisional_node:
            for base, _pos, _vs in queries:
                _probs, _source, _status, resolution = _pf_coverage_lookup(
                    base, hero_pos, plan.vs_pos,
                    source_context=source_context)
                usable = (
                    resolution.coverage_state in ('exact', 'alias')
                    or (resolution.coverage_state == 'coverage_gap'
                        and resolution.fallback_used))
                coverage.append({
                    'key': table_key(base, hero_pos, plan.vs_pos),
                    'action': base,
                    'coverage_state': resolution.coverage_state,
                    'source_key': resolution.source_key,
                    'reason': resolution.reason,
                    'fallback_used': resolution.fallback_used,
                    'approximation_used': resolution.approximation_used,
                    'usable': bool(usable),
                })
            unusable = [item for item in coverage if not item['usable']]
            if unusable:
                detail = ','.join(
                    '%s=%s%s' % (
                        item['key'], item['coverage_state'],
                        ('/' + item['reason'])
                        if item['reason']
                        and item['reason'] != item['coverage_state'] else '')
                    for item in unusable)
                return self._abstain_preflop(
                    'preflop_coverage_unusable:' + detail,
                    plan=plan, coverage=coverage)

        # Las frecuencias se construyen SOLO con cobertura usable. Nunca se
        # sustituye una tabla ausente por 0.0: si falta, se abstiene arriba.
        _provisional_policy_id = None
        _provisional_audit = None
        _provisional_active = False
        _provisional_pot_odds = None
        _provisional_node_id = None
        _provisional_vs_pos = None
        _provisional_to_call = None
        _provisional_effective_stack = None
        if sq_oc_node:
            pass
        elif plan.raises_before == 0:
            if structural_bb_check:
                ev = {'pasar': 1.0, 'subir': 0.0}
                label_spot = 'opcion de pasar (BB sin apuesta)'
            elif plan.limps_before > 0:
                f_rol = _pf_freq('ROL', hero_pos, '', hand_idx)
                if f_rol is None:
                    return self._abstain_preflop(
                        'preflop_coverage_unusable:ROL_%s' % hero_pos,
                        plan=plan, coverage=coverage)
                # Politica restringida ROL_FOLD: no se recomienda overlimp ni
                # completar SB. La tabla ROL es binaria (0/1).
                if hero_pos == 'BB':
                    if f_rol >= 1.0:
                        ev = {'subir': 1.0}
                        label_spot = 'vs limp (BB: ROL 100% [ROL_FOLD])'
                    else:
                        if to_call and to_call > 1e-9:
                            return self._abstain_preflop(
                                'preflop_distribution_incomplete:'
                                'ROL_BB_check_not_legal_to_call=%.3f' % to_call,
                                plan=plan, coverage=coverage)
                        ev = {'pasar': 1.0}
                        label_spot = 'vs limp (BB: check 100% [ROL_FOLD])'
                elif hero_pos in ('MP', 'CO', 'BTN', 'SB'):
                    if f_rol >= 1.0:
                        ev = {'subir': 1.0}
                        label_spot = ('vs limp (%s: ROL 100%% [ROL_FOLD])'
                                      % hero_pos)
                    elif f_rol <= 0.0:
                        ev = {'retirar': 1.0}
                        label_spot = ('vs limp (%s: fold 100%% [ROL_FOLD])'
                                      % hero_pos)
                    else:
                        return self._abstain_preflop(
                            'preflop_distribution_incomplete:'
                            'ROL_%s_non_binary_value=%.3f' % (hero_pos, f_rol),
                            plan=plan, coverage=coverage)
                else:
                    return self._abstain_preflop(
                        'preflop_distribution_unavailable:'
                        'ROL_%s_not_covered_by_policy' % hero_pos,
                        plan=plan, coverage=coverage)
            else:
                f_open = _pf_freq('OR', hero_pos, '', hand_idx)
                if f_open is None:
                    return self._abstain_preflop(
                        'preflop_coverage_unusable:OR_%s' % hero_pos,
                        plan=plan, coverage=coverage)
                ev = {'retirar': max(0.0, 1.0 - f_open),
                      'subir': f_open}
                label_spot = 'apertura (sin raise previo)'
        elif (provisional_node and plan.table_call == 'Call_OR'
              and hero_pos == 'SB'):
            # Politica provisional Call_OR_SB (HU-READY-8).
            provisional = self._provisional_call_policy(
                hero_pos, pot, to_call, effective_stack, 'Call_OR_SB',
                plan.vs_pos)
            if provisional is None:
                return self._abstain_preflop(
                    'preflop_coverage_unusable:Call_OR_SB_%s' % hero_pos,
                    plan=plan, coverage=coverage)
            ev = provisional['ev']
            label_spot = provisional['label']
            _provisional_policy_id = provisional['policy_id']
            _provisional_audit = provisional['audit']
            _provisional_active = True
            _provisional_pot_odds = provisional.get('pot_odds')
            _provisional_node_id = provisional.get('node')
            _provisional_vs_pos = provisional.get('vs_pos')
            _provisional_to_call = provisional.get('to_call')
            _provisional_effective_stack = provisional.get('effective_stack')
        elif (plan.raises_before == 1 and not sq_oc_node):
            f_r = _pf_freq('3B', hero_pos, plan.vs_pos, hand_idx)
            if f_r is None:
                return self._abstain_preflop(
                    'preflop_coverage_unusable:3B_%s_vs_%s'
                    % (hero_pos, plan.vs_pos), plan=plan, coverage=coverage)
            # Politica restringida 3B_FOLD: se decide solo entre 3-bet y Fold.
            # Call_OR se ignora en esta etapa aunque exista tabla.
            if f_r >= 1.0:
                ev = {'subir': 1.0}
                label_spot = ('vs apertura %s (%.1f): 3-bet 100%% [3B_FOLD]'
                              % (plan.vs_pos, plan.vs_amount))
            elif f_r <= 0.0:
                ev = {'retirar': 1.0}
                label_spot = ('vs apertura %s (%.1f): fold 100%% [3B_FOLD]'
                              % (plan.vs_pos, plan.vs_amount))
            else:
                return self._abstain_preflop(
                    'preflop_distribution_incomplete:'
                    '3B_%s_non_binary_value=%.3f' % (hero_pos, f_r),
                    plan=plan, coverage=coverage)
        elif plan.raises_before == 2:
            f_r = _pf_freq('4B', hero_pos, plan.vs_pos, hand_idx)
            f_c = _pf_freq('Call_3B', hero_pos, plan.vs_pos, hand_idx)
            if provisional_node and f_c is None:
                # Politica provisional Call_3B (HU-READY-8).
                provisional = self._provisional_call_policy(
                    hero_pos, pot, to_call, effective_stack, 'Call_3B',
                    plan.vs_pos)
                if provisional is None:
                    return self._abstain_preflop(
                        'preflop_coverage_unusable:Call_3B_%s' % hero_pos,
                        plan=plan, coverage=coverage)
                ev = provisional['ev']
                label_spot = provisional['label']
                _provisional_policy_id = provisional['policy_id']
                _provisional_audit = provisional['audit']
                _provisional_active = True
                _provisional_pot_odds = provisional.get('pot_odds')
                _provisional_node_id = provisional.get('node')
                _provisional_vs_pos = provisional.get('vs_pos')
                _provisional_to_call = provisional.get('to_call')
                _provisional_effective_stack = provisional.get('effective_stack')
            elif f_r is None or f_c is None:
                return self._abstain_preflop(
                    'preflop_coverage_unusable:4B/Call_3B_%s_vs_%s'
                    % (hero_pos, plan.vs_pos), plan=plan, coverage=coverage)
            else:
                ev = _pf_evs(f_r, f_c)
                label_spot = 'vs 3-bet %s (%.1f)' % (
                    plan.vs_pos, plan.vs_amount)
        elif plan.raises_before == 3:
            f_r = _pf_freq('5B', hero_pos, plan.vs_pos, hand_idx)
            f_c = _pf_freq('Call_4B', hero_pos, plan.vs_pos, hand_idx)
            if f_r is None or f_c is None:
                return self._abstain_preflop(
                    'preflop_coverage_unusable:5B/Call_4B_%s_vs_%s'
                    % (hero_pos, plan.vs_pos), plan=plan, coverage=coverage)
            ev = _pf_evs(f_r, f_c)
            label_spot = 'vs 4-bet %s (%.1f)' % (
                plan.vs_pos, plan.vs_amount)
        elif plan.raises_before == 4:
            f_c = _pf_freq('Call_5B', hero_pos, plan.vs_pos, hand_idx)
            if f_c is None:
                return self._abstain_preflop(
                    'preflop_coverage_unusable:Call_5B_%s_vs_%s'
                    % (hero_pos, plan.vs_pos), plan=plan, coverage=coverage)
            ev = {'igualar': f_c, 'retirar': max(0.0, 1.0 - f_c)}
            label_spot = 'vs 5-bet %s (%.1f)' % (
                plan.vs_pos, plan.vs_amount)
        else:
            return self._abstain_preflop(
                'preflop_sequence_unresolved:unsupported_%d_raises'
                % plan.raises_before, plan=plan, coverage=coverage)

        # Tipo y tamaño de la subida, cuando la matriz respalda una subida.
        # El tamaño se deriva de la legalidad mecánica (subida mínima legal y
        # stack efectivo), no de una estrategia de sizing inexistente: si no
        # hay evidencia de sizing se abstiene de inventar un número.
        _raise_type_map = {
            'OR': 'OR (Open Raise)',
            'ROL': 'ROL (Raise Over Limpers)',
            '3B': '3-bet',
            '4B': '4-bet',
            '5B': '5-bet',
        }
        raise_code = plan.table_raise
        raise_type = _raise_type_map.get(raise_code) if raise_code else None
        raise_to = None
        if raise_type is not None:
            ctx = plan.context
            bb = float(getattr(ctx, 'bb', 1.0) or 1.0)
            aggressors = list(getattr(ctx, 'aggressor_amounts', ()) or ())
            if aggressors:
                current = float(aggressors[-1])
                prev = float(aggressors[-2]) if len(aggressors) >= 2 else bb
                increment = max(current - prev, bb)
                min_raise_to = current + increment
            else:
                current = float(getattr(ctx, 'current_level', bb) or bb)
                min_raise_to = current + bb
            eff = effective_stack
            if eff is None:
                eff = float('inf')
            if min_raise_to > eff + 1e-9:
                if eff > (to_call if to_call is not None else 0.0) + 1e-9:
                    raise_to = round(float(eff), 1)
                else:
                    raise_to = None
            else:
                raise_to = round(float(min_raise_to), 1)
            if raise_to is not None and raise_to <= (to_call if to_call is not None else 0.0) + 1e-9:
                raise_to = None

        # Sorteo ponderado por las frecuencias de la matriz (incluye el fold
        # implícito del residuo): la recomendación sigue la distribución del
        # spot, no el argmax seco. La semilla se registra para poder repetir
        # la decisión sin convertir la estrategia en determinista.
        action, sampling = _sample_preflop_action(ev, seed)
        # LIVE-FIX-1 §1: validación final del CALL sorteado. Aunque la matriz
        # lo contemple, si el estado no ofrece una apuesta rival pendiente el
        # CALL es ilegal: se abstiene (no se re-sortea ni se convierte en fold).
        if action == 'igualar':
            _legal, _why = self._call_action_legality(
                state, hero_pid, to_call, 'preflop', hero_pos, plan=plan)
            if not _legal:
                return self._abstain_preflop(
                    'illegal_call_rejected:%s' % _why, plan=plan,
                    coverage=coverage)
        table_audit = _pf_table_audit(queries, source_context=source_context)
        problematic = [
            item for item in table_audit
            if item['status'] == 'fallback_other_vs'
            or item.get('classification') in ('coverage_gap', 'unclassified')
        ]
        if problematic:
            detail = ', '.join(
                f"{item['key']}={item['status']}"
                + (f"/{item['reason']}" if item.get('reason') else '')
                for item in problematic)
            label_spot += f'  [⚠ cobertura preflop: {detail}]'

        evs = EvTable(ev=ev, pot=pot, hero_equity=0.0,
                      decision_scope='preflop')
        evs.preflop = True
        evs.chosen = action
        evs.candidate_actions = sampling['candidates'] or ['retirar']
        evs.preflop_sampling = sampling
        evs.preflop_table_audit = table_audit
        evs.preflop_raise_type = raise_type
        evs.preflop_raise_to = raise_to
        if _provisional_active:
            evs.preflop_table_audit = _provisional_audit
            evs.model_evidence = {
                'decision_scope': 'preflop',
                'policy': _provisional_policy_id,
                'provisional': True,
                'uncertainty': 'high',
                'pot_odds': _provisional_pot_odds,
                'node': _provisional_node_id,
                'vs_pos': _provisional_vs_pos,
                'to_call': _provisional_to_call,
                'effective_stack': _provisional_effective_stack,
            }
        # LIVE-FIX-1 §8: con MULTIWAY_SOPORTADO=False, una tabla pensada para
        # el nodo (normalmente HU) no se presenta como estrategia multiway
        # exacta. Se conserva la procedencia real y se marca la aproximación.
        if n_players_pre > 2:
            _me = dict(getattr(evs, 'model_evidence', None) or {})
            _me.update({
                'multiway_hu_approximation': True,
                'multiway_soportado': False,
                'n_players': n_players_pre,
                'provisional': True,
                'uncertainty': 'high',
                'table_provenance': [
                    {'key': item.get('key'), 'source_key': item.get('source_key'),
                     'status': item.get('status')}
                    for item in (getattr(evs, 'preflop_table_audit', None)
                                 or [])
                ],
            })
            evs.model_evidence = _me
            label_spot += ' [APROX HU MULTIWAY n=%d]' % n_players_pre
        self._last_preflop_reco = {
            'hand_id': _hand_id,
            'hero_pid': hero_pid,
            'chosen': getattr(evs, 'chosen', None),
            'ev': dict(getattr(evs, 'ev', {}) or {}),
            'preflop_table_audit': _safe_json(
                getattr(evs, 'preflop_table_audit', None)),
        }
        profile_display = ('prior general (sin match histórico)'
                           if perfil == UNKNOWN_PROFILE else perfil)
        label = f'{profile_display} {name}'
        text = _format_preflop(' '.join(hero), hero_pos, label_spot, pot,
                               to_call, ev, action, label,
                               raise_type=raise_type, raise_to=raise_to,
                               hero_bet=hero_bet)
        evs.preview = bool(preview)
        if preview:
            text = '[PREVIEW — no es el turno del héroe]\n' + text
        sit = Situation(hero_codes=tuple(hero), board_codes=(),
                        street='preflop', position=hero_pos)
        n_players = sum(1 for pid in PLAYER_IDS
                        if state.get(f'{pid}_state') == 'activo')
        # Build reproducibility inputs for preflop
        _preflop_rules_inputs = {
            'street': 'preflop',
            'hero_initiator': False,
            'to_call': to_call,
            'pot': pot,
            'stack': effective_stack,
            'effective_stack': effective_stack,
            'n_players': max(1, n_players),
        }
        _preflop_situation_inputs = {
            'hero_codes': list(hero),
            'board_codes': [],
            'pot_before_call': pot,
            'to_call': to_call,
            'stack_effective': effective_stack,
            'position': hero_pos,
            'street': 'preflop',
        }
        _preflop_ev_inputs = {
            'pot': pot,
            'to_call': to_call,
            'stack': effective_stack,
            'runout': False,
        }
        self._log_recommendation(
            state, hero_pid, villain_pid, sit, evs, label,
            to_call=to_call, effective_stack=effective_stack,
            rules_inputs=_preflop_rules_inputs,
            situation_inputs=_preflop_situation_inputs,
            ev_inputs=_preflop_ev_inputs,
            villain_range_inputs=None,
            response_model_inputs=None,
            motor_settings={'runout': False, 'n_runouts': 0, 'tree': False},
            runout=False, preview=preview)
        if on_reco is not None:
            on_reco(text, evs, sit, label)
        elif verbose or self.verbose:
            print(text)
        return evs

    def recomendaciones(self, state, verbose=None, on_reco=None, runout=None,
                        seed=None, preview=None):
        """[(pid, evs)] con una recomendación INDEPENDIENTE por hero activo.

        `preview=None` calcula por hero si es su turno; `preview=False` las
        trata como accionables; `preview=True` las marca todas como PREVIEW.

        Cada hero tiene su propio villano: `_villain_id(state, hero_pid)`
        compara las apuestas contra la de ESE hero, no contra la del hero
        principal. Con dos heroes en situaciones distintas, el agresor
        relevante puede no ser el mismo.

        Solo entran los heroes ELEGIBLES: activos y con una decisión
        abierta. Si ninguno lo está (los dos folded, o la mano en
        showdown), devuelve [] y no se calcula nada — el bucle `step()`
        sigue registrando la mano igualmente.

        Las cartas de los jugadores conocidos que NO son hero (porque se
        han folded o la mano terminó) siguen bloqueando los rangos: son
        manos imposibles para cualquier villano, recomendada o no.
        """
        self.last_reco_reason = None
        self.last_reco_abstention = None
        self._abstention_recorded = False
        heroes = self._heroes_conocidos(state)
        if not heroes:
            self.last_reco_reason = 'sin héroes activos con cartas'
            self._record_state_abstention(
                state, self.last_reco_reason, hero_pid=None)
            return []
        board = _board_codes(state) or self._board_fallback()
        known_pids = [pid for pid, _cards in heroes]
        # Bloqueadores: todo lo conocido salvo las cartas de este hero, que
        # ya se añaden dentro. Incluye a los conocidos que ya no juegan.
        bloqueantes = [c for c in self._cartas_bloqueantes(state)
                       if c not in set(board)]

        out = []
        for hero_pid, hero in heroes:
            if self._hero_folded(state, hero_pid):
                continue
            villano = self._villain_id(state, hero_pid=hero_pid,
                                       known_pids=known_pids)
            if villano is None:
                continue
            otros = [c for c in bloqueantes if c not in set(hero)]
            if preview is None:
                try:
                    hero_preview = not self._next_to_act(state, hero_pid)
                except Exception:
                    hero_preview = True
            else:
                hero_preview = bool(preview)
            evs = self._recomendacion_para(
                state, hero_pid, hero, board, villano, otros,
                verbose=verbose, on_reco=on_reco, runout=runout, seed=seed,
                preview=hero_preview)
            if evs is not None:
                out.append((hero_pid, evs))
        if not out and self.last_reco_reason is None:
            self.last_reco_reason = 'sin rival activo'
            self._record_state_abstention(
                state, self.last_reco_reason, hero_pid=None)
        return out

    def _recomendacion_para(self, state, hero_pid, hero, board, villain,
                            blockers, verbose=None, on_reco=None, runout=None,
                            seed=None, preview=False):
        """Recomendación de un hero concreto contra `villain`.

        `blockers` son las cartas de los OTROS jugadores conocidos (el
        segundo hero). Se añaden a las del propio hero y al board para
        estimar el rango del rival. `preview=True` identifica un cálculo
        hecho fuera del turno real (no accionable).
        """
        self._abstention_state = state
        contenders = self._active_contenders(state)
        rivals_in_hand = [pid for pid in contenders if pid != hero_pid]
        # Grupo histórico por identidad exacta; rival no enlazado → prior general.
        perfil = self._perfil_for(villain, state)
        villain_pos = self._pos_of(villain, state) or 'UTG'

        pot = state.get('pot') or 0.0
        hero_bet = state.get(f'{hero_pid}_bet') or 0.0
        max_bet, _aggr = self._max_bet(state)
        to_call = max(max_bet - hero_bet, 0.0)
        hero_stake = state.get(f'{hero_pid}_stake')
        villain_stake = state.get(f'{villain}_stake')
        try:
            stack = float(hero_stake) if hero_stake is not None else None
        except (TypeError, ValueError):
            stack = None
        try:
            villain_stack = (float(villain_stake)
                             if villain_stake is not None else None)
        except (TypeError, ValueError):
            villain_stack = None
        # Desconocido no se convierte en cero: 0 solo permanece si fue un
        # valor observado (p.ej. jugador all-in).
        effective_stack = (min(stack, villain_stack)
                           if stack is not None and villain_stack is not None
                           else None)
        street = _street_of(len(board))
        hero_pos = self._pos_of(hero_pid, state) or ''
        if street != 'preflop':
            # Contexto diagnóstico de abstención postflop (no decide nada).
            self._diag_context = {
                'node': 'postflop', 'hero_pos': hero_pos, 'street': street,
                'facing': self._postflop_facing_label(
                    state, street, to_call),
                'pending_action': ('call' if to_call > 1e-9 else 'check'),
            }
        # LIVE-FIX-1 §2: el rival y el héroe no pueden compartir posición.
        if villain_pos and hero_pos and villain_pos == hero_pos:
            return self._abstain_postflop(
                'attribution_inconsistent:villain_position_equals_hero')
        if verbose is None:
            verbose = self.verbose
        name = self._villain_name(villain)

        if street == 'preflop':
            return self._recom_preflop(state, hero, hero_pos, hero_bet, pot,
                                       to_call, perfil, name, on_reco,
                                       verbose, seed=seed,
                                       hero_pid=hero_pid,
                                       villain_pid=villain,
                                       effective_stack=effective_stack,
                                       preview=preview)

        if len(rivals_in_hand) > 1 and not MULTIWAY_SOPORTADO:
            reason = ('multiway_no_soportado: %d rivales siguen en la mano; '
                      'se bloquea evaluación HU contra %s' %
                      (len(rivals_in_hand), villain))
            hand = getattr(getattr(self, 'rec', None), 'hand', None) or {}
            recorded_positions = {
                action.get('pos')
                for street_data in (hand.get('streets') or {}).values()
                for action in (street_data or {}).get('actions') or []
                if action.get('action') in ('p', 'x', 'b', 'c', 'r')
            }
            invested_positions = {
                action.get('pos')
                for street_data in (hand.get('streets') or {}).values()
                for action in (street_data or {}).get('actions') or []
                if action.get('action') in ('p', 'b', 'c', 'r')
            }
            return self._abstain_postflop(reason, details={
                'hero': hero_pid, 'selected_villain': villain,
                'active_contenders': [
                    {'pid': pid, 'position': self._pos_of(pid, state),
                     'state': state.get(f'{pid}_state'),
                     'bet': state.get(f'{pid}_bet'),
                     'stake': state.get(f'{pid}_stake'),
                     'recorded_action_or_blind':
                         self._pos_of(pid, state) in recorded_positions,
                     'recorded_investment':
                         self._pos_of(pid, state) in invested_positions}
                    for pid in contenders
                ],
                'rivals_in_hand': list(rivals_in_hand),
                'rivals_can_act': [
                    pid for pid in rivals_in_hand
                    if state.get(f'{pid}_state') == 'activo'],
                'rivals_with_recorded_investment': [
                    pid for pid in rivals_in_hand
                    if self._pos_of(pid, state) in invested_positions],
                'multiway_supported': MULTIWAY_SOPORTADO,
                'selection_blocked_before': 'range/equity/compute_evs/select_best',
            })

        # Rango inicial del rival según su preflop + blockers de todos los
        # heroes conocidos (no solo el propio: el segundo hero tampoco puede
        # estar en el rango de nadie).
        rs, _initial_range_info = self._initial_range_for_villain(
            perfil, villain_pos, player_id=villain)
        if rs is None:
            fb = self._postflop_facing_bet_fallback(
                hero, board, pot, to_call, effective_stack,
                hand=getattr(self.rec, 'hand', None))
            if fb is not None:
                self._log_provisional_postflop(
                    state, hero_pid, villain, hero, board, pot, to_call,
                    effective_stack, fb, perfil, name, street,
                    preview=preview)
                return fb
            _fb_reason = getattr(self, '_last_postflop_fb_reason', None)
            if _fb_reason:
                self._last_postflop_fb_reason = None
                return self._abstain_postflop(
                    'postflop_provisional_abstained:%s' % _fb_reason,
                    details={'initial_range': _initial_range_info})
            fallback = self._preflop_only_fallback(
                hero_pid, getattr(self.rec, 'hand', None))
            if fallback is not None:
                return fallback
            return self._abstain_postflop(
                'initial_range_unresolved_or_uncovered:%s' %
                _initial_range_info.get('reason'),
                details={'initial_range': _initial_range_info})
        spot = _initial_range_info['query']['denom']
        action = _initial_range_info['query']['category']
        rs.set_known_cards(list(hero) + list(board) + list(blockers))
        if rs.is_empty:
            fb = self._postflop_facing_bet_fallback(
                hero, board, pot, to_call, effective_stack,
                hand=getattr(self.rec, 'hand', None))
            if fb is not None:
                self._log_provisional_postflop(
                    state, hero_pid, villain, hero, board, pot, to_call,
                    effective_stack, fb, perfil, name, street,
                    preview=preview)
                return fb
            _fb_reason = getattr(self, '_last_postflop_fb_reason', None)
            if _fb_reason:
                self._last_postflop_fb_reason = None
                return self._abstain_postflop(
                    'postflop_provisional_abstained:%s' % _fb_reason,
                    details={'initial_range': _initial_range_info})
            fallback = self._preflop_only_fallback(
                hero_pid, getattr(self.rec, 'hand', None))
            if fallback is not None:
                return fallback
            _initial_range_info['status'] = 'distribution_unavailable'
            return self._abstain_postflop(
                'initial_range_empty_after_blockers',
                details={'initial_range': _initial_range_info,
                         'blockers': list(hero) + list(board) + list(blockers)})

        # Refina el rango con las acciones postflop ya observadas del rival.
        # Ojo: `street` y `board` NO se reasignan aquí; antes este bucle los
        # sobrescribía y la situación/EV se calculaban sobre el board de la
        # última acción del rival en vez del board real.
        postflop = self.models.postflop_model
        replay_complete, _postflop_evidence, replay_reason = \
            self._replay_postflop_range(rs, perfil, villain_pos)
        if not replay_complete:
            fb = self._postflop_facing_bet_fallback(
                hero, board, pot, to_call, effective_stack,
                hand=getattr(self.rec, 'hand', None))
            if fb is not None:
                self._log_provisional_postflop(
                    state, hero_pid, villain, hero, board, pot, to_call,
                    effective_stack, fb, perfil, name, street,
                    preview=preview)
                return fb
            _fb_reason = getattr(self, '_last_postflop_fb_reason', None)
            if _fb_reason:
                self._last_postflop_fb_reason = None
                return self._abstain_postflop(
                    'postflop_provisional_abstained:%s' % _fb_reason,
                    details={'initial_range': _initial_range_info})
            fallback = self._preflop_only_fallback(
                hero_pid, getattr(self.rec, 'hand', None))
            if fallback is not None:
                return fallback
            return self._abstain_postflop(
                'postflop_range_incomplete:%s' % replay_reason,
                details={
                    'initial_range': _initial_range_info,
                    'range_status': 'observed_action_without_usable_likelihood',
                    'postflop_actions': _postflop_evidence,
                })

        sit = situation(hero, board, villain_reach=rs,
                        pot_before_call=pot, to_call=to_call,
                        stack_effective=effective_stack, position=hero_pos,
                        street=street)
        # Respuesta del rival vs la apuesta del hero: P(A|C) del perfil
        # (funde el Oracle con la heurística según la n de la celda).
        is_initiator = _hero_is_initiator(self.rec.hand, hero_pos)
        resp = OracleResponse(
            self.oracle, perfil,
            (street, _hero_bet_facing(street, is_initiator,
                                      _hand_was_raised(self.rec.hand)),
             _texture_class(board)))
        # Capturar el estado efectivo de OracleResponse para el registro.
        # Se almacena en una variable temporal porque _postflop_response_inputs
        # se construye mas adelante (despues de rules.plan).
        _oracle_response_state = {
            'pf_p': getattr(resp, 'pf_p', None),
            'pc_p': getattr(resp, 'pc_p', None),
            'pr_p': getattr(resp, 'pr_p', None),
            'alpha': getattr(resp, 'alpha', None),
            'source': getattr(resp, 'source', None),
            'sizing': getattr(resp, 'sizing', None),
            'evidence': getattr(resp, 'evidence', None),
        }
        # Reglas postflop (pegar.txt §2-§22): la situación fija los
        # candidatos y sizings; el EV solo se considera sobre ellos (§21).
        n_players = len(contenders)
        acts_this = ((self.rec.hand or {}).get('streets', {}).get(street, {})
                     or {}).get('actions', []) or []
        villain_here = [a for a in acts_this if a.get('pos') == villain_pos]
        facing_raise = bool(villain_here
                            and villain_here[-1].get('action') == 'r')
        flop_acts = ((self.rec.hand or {}).get('streets', {}).get('flop', {})
                     or {}).get('actions', []) or []
        hero_bet_flop = any(a.get('pos') == hero_pos
                            and a.get('action') in ('b', 'r')
                            for a in flop_acts)
        villain_bet_flop = any(a.get('pos') == villain_pos
                               and a.get('action') in ('b', 'r')
                               for a in flop_acts)
        flop_checked = not any(a.get('action') in ('b', 'r')
                               for a in flop_acts)
        hero_oop = _hero_oop(hero_pos, villain_pos, flop_acts)
        # Mano del hero: hand_role para los filtros §§4/6/18, y las ventajas
        # de rango/nuts (§3) a partir de la equity vs el rango rival.
        hs = hand_classify(hero, board)
        rp = rules_plan(street, is_initiator, to_call, board, pot,
                        effective_stack,
                        n_players=max(1, n_players),
                        facing_raise=facing_raise,
                        hero_bet_flop=hero_bet_flop,
                        hero_oop=hero_oop,
                        flop_checked=flop_checked,
                        villain_bet_flop=villain_bet_flop,
                        hand_role=hs.role,
                        range_advantage=range_adv(sit.equity),
                        nut_advantage=hs.nut_advantage())
        evs = compute_evs(hero, board, villain_reach=rs, pot=pot,
                          to_call=to_call, stack=stack,
                          villain_stack=villain_stack, response_fn=resp,
                          runout=(self.runout if runout is None else runout),
                          bet_sizes=rp.bet_sizes,
                          raise_to=rp.raise_to,
                          candidates=rp.candidates)
        profile_display = ('prior general (sin match histórico)'
                           if perfil == UNKNOWN_PROFILE else perfil)
        label = f'{profile_display} {name}'

        # Modo sombra: se CALCULA antes (no depende de la acción) pero se
        # REGISTRA después, cuando ya existe `action`. Persistir antes
        # dejaría action_production vacío y el log no serviría para
        # comparar predicción contra decisión (pegar_3 §1, P1).
        _shadow_ctx = None
        if getattr(self, 'shadow', True):
            jer = self._jerarquia(hero_pid, state)
            # Se registra cualquier situación con rivales clasificados,
            # no solo las que tienen penalización: para medir la
            # jerarquía completa interesa también la penalización cero.
            if jer and jer.get('main'):
                _reg = shadow_equity(sit.equity, board, street, jer,
                                     equity_source=villain_pos)
                # F6.2.b: equity contra el rango del rival PRINCIPAL de la
                # jerarquía, que puede no ser `villain_pos`. EsCRIBE SOLO
                # sobre `_reg`: `evs`, `rp` y `rules_select_best` quedan
                # intactos, así que la acción no puede cambiar.
                try:
                    self._equity_main_sombra(state, jer, villain, hero, board,
                                             blockers, rs, _reg)
                except Exception as e:      # el registro nunca rompe la reco
                    _reg['equity_main'] = None
                    _reg['equity_main_available'] = False
                    _reg['equity_main_source'] = None
                    _reg['equity_main_note'] = 'error: %s' % e
                # F7.2.b: el alcance. Se escribe sobre `_reg`, igual que las
                # claves de `equity_main`: `evs`, `rp` y `rules_select_best`
                # quedan intactos, así que la acción no puede cambiar.
                #
                # Sin estas cinco líneas, el log de este camino —que es el que
                # corre en PRODUCCIÓN— escribía `multiway_soportado: None` en
                # todas las manos. El tri-estato que lo hace inconfundible
                # ("nadie miró") acabaría diciendo la verdad equivocada: no es
                # que nadie mirara, es que este camino no miraba. Y eso es
                # justo lo que T3 prohíbe: n_players > 2 pasando sin marcar.
                #
                # Los valores salen de `rp`, que los tiene porque
                # `rules.plan()` ya recibe `n_players`. No es lógica nueva: es
                # propagar lo que ya estaba calculado dos líneas más arriba.
                _reg['multiway'] = rp.multiway
                _reg['multiway_soportado'] = rp.multiway_soportado
                _reg['multiway_motivo'] = rp.multiway_motivo
                _reg['politica_multiway'] = POLITICA_MULTIWAY
                _reg['n_players'] = max(1, n_players)
                _shadow_ctx = (jer, _reg)
                label += (f' | jerarquía: principal={jer.get("main")}'
                          f' ({jer.get("main_reason")})'
                          f', {len(jer.get("checkers_secondary") or ())} checker(s)'
                          f', {len(jer.get("callers") or ())} caller(s)'
                          f', {len(jer.get("pending") or ())} pendiente(s)'
                          f' [ajuste NO validado, sombra]')

        evs.spot = rp.spot
        evs.rule_note = rp.note
        evs.candidate_actions = list(rp.candidates)
        action = rules_select_best(evs, rp)[0]
        evs.chosen = action
        # LIVE-FIX-1 §1: un CALL postflop exige una apuesta rival pendiente.
        if action == 'call':
            _legal, _why = self._call_action_legality(
                state, hero_pid, to_call, street, hero_pos)
            if not _legal:
                return self._abstain_postflop(
                    'illegal_call_rejected:%s' % _why,
                    details={'to_call': to_call, 'pot': pot,
                             'street': street})

        if _shadow_ctx is not None:
            try:
                self._shadow_log().append(shadow_record(
                    hand_id=(self.rec.hand or {}).get('hand_id', ''),
                    street=street, board_codes=board,
                    hero_codes=hero, hierarchy=_shadow_ctx[0],
                    shadow=_shadow_ctx[1], pot=pot, to_call=to_call,
                    stack=stack, action_production=action))
            except Exception:
                pass       # el log nunca rompe la recomendación

        text = format_insight(sit, evs, villain_label=label, plan=rp)
        evs.preview = bool(preview)
        if preview:
            text = '[PREVIEW — no es el turno del héroe]\n' + text
        # Build reproducibility inputs for postflop
        _postflop_rules_inputs = {
            'street': street,
            'hero_initiator': is_initiator,
            'to_call': to_call,
            'pot': pot,
            'stack': effective_stack,
            'effective_stack': effective_stack,
            'n_players': max(1, n_players),
            'facing_raise': facing_raise,
            'hero_bet_flop': hero_bet_flop,
            'hero_oop': hero_oop,
            'flop_checked': flop_checked,
            'villain_bet_flop': villain_bet_flop,
            'hand_role': hs.role,
            'range_advantage': range_adv(sit.equity),
            'nut_advantage': hs.nut_advantage(),
        }
        _postflop_situation_inputs = {
            'hero_codes': list(hero),
            'board_codes': list(board),
            'pot_before_call': pot,
            'to_call': to_call,
            'stack_effective': effective_stack,
            'position': hero_pos,
            'street': street,
        }
        _postflop_ev_inputs = {
            'pot': pot,
            'to_call': to_call,
            'stack': stack,
            'villain_stack': villain_stack,
            'bet_sizes': list(rp.bet_sizes) if rp.bet_sizes else [],
            'raise_to': rp.raise_to,
            'candidates': list(rp.candidates) if rp.candidates else [],
            'runout': (self.runout if runout is None else runout),
            'n_runouts': 100,
            'tree': False,
        }
        _postflop_range_inputs = {
            'profile': perfil,
            'spot': spot,
            'action': action,
            'pos': villain_pos,
            'villain_pos_for_prior': _initial_range_info['query']['villain_pos'],
            'initial_range': _initial_range_info,
            'blockers': list(hero) + list(board) + list(blockers),
            'postflop_actions': [
                {key: event.get(key) for key in
                 ('street', 'facing', 'action', 'board', 'provenance',
                  'event_id', 'status', 'applied', 'reason')}
                for event in _postflop_evidence
            ],
            'range_model_params': {
                'alpha': getattr(self.models.postflop_model, 'alpha', 2.0),
                'flat_prior': None,
                'note': 'compatible facing prior or empirical exact-bucket rate; no uniform substitute',
                'live_fallback_policy': 'blocked_without_supported_likelihood',
            },
            'preflop_range_params': {
                'flat_prior': 0.15,
                'note': 'ProfileRangeModel; distinct from postflop fallback',
                'live_fallback_policy': 'blocked_without_exact_or_declared_alias_table',
            },
            'postflop_evidence': _postflop_evidence,
        }
        _postflop_response_inputs = {
            'profile': perfil,
            'street': street,
            'facing': _hero_bet_facing(street, is_initiator,
                                       _hand_was_raised(self.rec.hand)),
            'texture': _texture_class(board),
            'fade_n': 20.0,
            # Estado efectivo de OracleResponse (calculado en __init__).
            # Necesario para reproducir response_fn sin acceso al Oracle.
            'pf_p': _oracle_response_state.get('pf_p'),
            'pc_p': _oracle_response_state.get('pc_p'),
            'pr_p': _oracle_response_state.get('pr_p'),
            'alpha': _oracle_response_state.get('alpha'),
            'source': _oracle_response_state.get('source'),
            'sizing': _oracle_response_state.get('sizing'),
            'evidence': _oracle_response_state.get('evidence'),
        }
        _postflop_motor_settings = {
            'runout': (self.runout if runout is None else runout),
            'n_runouts': 100,
            'tree': False,
            'tree_n_street': 60,
            'tree_n_finals': 6,
            'tree_frac': 0.5,
        }
        self._log_recommendation(
            state, hero_pid, villain, sit, evs, label,
            villain_range=rs, to_call=to_call,
            effective_stack=effective_stack,
            rules_inputs=_postflop_rules_inputs,
            situation_inputs=_postflop_situation_inputs,
            ev_inputs=_postflop_ev_inputs,
            villain_range_inputs=_postflop_range_inputs,
            response_model_inputs=_postflop_response_inputs,
            motor_settings=_postflop_motor_settings,
            runout=(self.runout if runout is None else runout),
            preview=preview)
        # El sidecar acompaña a la respuesta retornada y al callback, pero no
        # se usa para formatear, calcular EV ni seleccionar la acción.
        evs.model_evidence = {
            'contract': 'live_model_evidence_v1',
            'range_status': ('valid_updated' if _postflop_evidence else
                             'valid_initial_no_postflop_observations'),
            'initial_range': _initial_range_info,
            'postflop_range_queries': _postflop_evidence,
            'oracle_response': _oracle_response_state.get('evidence'),
            'confidence': 'not_quantified',
        }
        if on_reco is not None:
            on_reco(text, evs, sit, label)
        elif self.verbose or verbose:
            print(text)
        return evs

    def _preflop_shadow_log(self):
        """Log del contrato preflop, perezoso y SIN fichero por defecto.

        El log de jerarquía escribe en `data/` porque acumula sesiones. Este
        todavía es una comparación de activación: guarda en memoria y solo
        escribe si el que arranca lo pide con `POKER_PREFLOP_SHADOW_LOG`.
        Así la suite no toca `data/` por accidente.
        """
        lg = getattr(self, '_preflop_shadow_log_obj', None)
        if lg is None:
            lg = ShadowPreflopLog(
                path=os.environ.get('POKER_PREFLOP_SHADOW_LOG') or None,
                enabled=bool(getattr(self, 'shadow', True)))
            self._preflop_shadow_log_obj = lg
        return lg

    @staticmethod
    def _preflop_shadow_sequence(actions):
        """Acciones crudas en forma estable para el registro."""
        out = []
        for a in actions or []:
            if not isinstance(a, dict):
                continue
            out.append({'pos': a.get('pos'), 'action': a.get('action'),
                        'amount': a.get('amount')})
        return out

    @staticmethod
    def _preflop_shadow_vs(context, denom):
        """Rival relevante del prior, con la misma convención que
        `_pf_rival_pos`: primer agresor para facing_open, segundo para
        facing_3bet."""
        if denom == 'facing_open':
            return context.aggressors[0] if context.aggressors else ''
        if denom == 'facing_3bet':
            return context.aggressors[1] if len(context.aggressors) >= 2 else ''
        return ''

    def _preflop_shadow_spot(self, consumer, player_pos, old_spot, old_action):
        """Compara `_preflop_spot` con la primera decisión del contrato.

        No devuelve ni escribe nada que el motor lea: solo anota en el log.
        Cualquier fallo se traga para que una instrumentación no pueda cambiar
        una recomendación.
        """
        try:
            hand = self.rec.hand
            new = first_decision(hand, player_pos)
            legacy = first_decision(hand, player_pos, legacy=True)
            old_vs = _pf_rival_pos(hand, player_pos, old_spot)
            new_vs = (self._preflop_shadow_vs(new.context, new.denom)
                      if new.resolved else '')
            old_key = (old_spot, old_action, old_vs)
            new_key = ((new.denom, new.category, new_vs)
                       if new.resolved else (None, None, None))
            fields = []
            if old_key[:2] != new_key[:2]:
                fields.append('spot_accion')
            if old_vs != new_vs:
                fields.append('vs_pos')
            if not new.resolved:
                fields.append('no_resuelto')
            self._preflop_shadow_log().append({
                'contract': 'preflop_context_v1',
                'mode': 'shadow',
                'consumer': consumer,
                'hand_id': (hand or {}).get('hand_id', ''),
                'player_pos': player_pos,
                'old': {'spot': old_spot, 'action': old_action,
                        'vs_pos': old_vs},
                'new': {
                    'spot': new.denom,
                    'action': new.category if new.resolved else None,
                    'training_category': new.training_category,
                    'training_denom': new.training_denom,
                    'status': new.status,
                    'reason': new.reason,
                    'vs_pos': new_vs,
                    'classification': new.as_dict(),
                },
                'legacy_training': {
                    'spot': legacy.denom,
                    'action': legacy.category,
                    'status': legacy.status,
                    'reason': legacy.reason,
                },
                'difference': bool(fields),
                'difference_fields': fields,
                'unresolved': not new.resolved,
                'sequence': self._preflop_shadow_sequence(actions_of(hand)),
            })
        except Exception:
            pass       # la sombra nunca rompe la recomendación

    def _preflop_shadow_hero(self, actions, hero_pos):
        """Compara el estado que usan las tablas del héroe con el contrato."""
        try:
            old_n, old_vs, old_amount = _preflop_raises(actions, hero_pos)
            old_limp = False
            raise_seen = False
            for a in actions:
                if a.get('pos') == hero_pos:
                    continue
                if a.get('action') == 'r':
                    raise_seen = True
                elif a.get('action') == 'c' and not raise_seen:
                    old_limp = True
            plan = table_plan(actions, hero_pos)
            old_key = (old_n, bool(old_limp), old_vs)
            new_key = (plan.raises_before, plan.limps_before > 0, plan.vs_pos)
            fields = []
            if old_key[0] != new_key[0]:
                fields.append('n_raises')
            if old_key[1] != new_key[1]:
                fields.append('limp')
            if old_key[2] != new_key[2]:
                fields.append('vs_pos')
            if plan.status != 'resolved':
                fields.append('no_resuelto')
            self._preflop_shadow_log().append({
                'contract': 'preflop_context_v1',
                'mode': 'shadow',
                'consumer': 'hero_preflop_tables',
                'hand_id': (self.rec.hand or {}).get('hand_id', ''),
                'player_pos': hero_pos,
                'old': {'n_raises': old_n, 'limp': bool(old_limp),
                        'vs_pos': old_vs, 'vs_amount': old_amount},
                'new': {
                    'raises_before': plan.raises_before,
                    'limps_before': plan.limps_before,
                    'callers_before': plan.callers_before,
                    'vs_pos': plan.vs_pos,
                    'vs_amount': plan.vs_amount,
                    'table_raise': plan.table_raise,
                    'table_call': plan.table_call,
                    'status': plan.status,
                    'reason': plan.reason,
                    'plan': plan.as_dict(),
                },
                'legacy_training': None,
                'difference': bool(fields),
                'difference_fields': fields,
                'unresolved': plan.status != 'resolved',
                'sequence': self._preflop_shadow_sequence(actions),
            })
        except Exception:
            pass       # la sombra nunca rompe la recomendación

    def _shadow_log(self):
        """ShadowLog perezoso: no se crea hasta la primera escritura."""
        lg = getattr(self, '_shadow_log_obj', None)
        if lg is None:
            lg = ShadowLog(enabled=bool(getattr(self, 'shadow', True)))
            self._shadow_log_obj = lg
        return lg

    def recomendacion(self, state, verbose=None, on_reco=None, runout=None,
                      seed=None, preview=False):
        """Calcula la recomendación actual (None si el hero no está en mano).

        Devuelve solo la del hero principal. Para recomendar a varios heroes
        conocidos a la vez usar `recomendaciones()`.

        `on_reco(texto, evs, sit, label)` se invoca con el panel formateado;
        si no, se imprime en consola (según `verbose`). `seed` fijo →
        determinista el sorteo preflop (tests). `preview=True` identifica un
        cálculo fuera del turno real: se muestra como PREVIEW y no se registra
        como recomendación accionable."""
        self.last_reco_reason = None
        self.last_reco_abstention = None
        self.last_preflop_abstention = None
        self._abstention_recorded = False
        hero_pid = self._hero_pid()
        if self._hero_folded(state, hero_pid):
            self.last_reco_reason = 'el héroe ya se retiró'
            self._record_state_abstention(
                state, self.last_reco_reason, hero_pid=hero_pid)
            return None
        hero = self._hero_cards_fallback()
        if len(hero) < 2:
            hero = self._hero_cards_of(state)
        if len(hero) < 2:
            self.last_reco_reason = 'faltan cartas del héroe'
            self._record_state_abstention(
                state, self.last_reco_reason, hero_pid=hero_pid)
            return None
        board = _board_codes(state)
        if not board:
            board = self._board_fallback()
        conocidos = [p for p, _ in self._heroes_conocidos(state)]
        villanos = self._villain_id(state, hero_pid=hero_pid,
                                    known_pids=conocidos)
        if villanos is None:
            self.last_reco_reason = 'sin rival activo'
            self._record_state_abstention(
                state, self.last_reco_reason, hero_pid=hero_pid)
            return None
        others = self._otros_heroes(state, hero_pid, board)
        return self._recomendacion_para(
            state, hero_pid, hero, board, villanos, others,
            verbose=verbose, on_reco=on_reco, runout=runout, seed=seed,
            preview=preview)

    def _otros_heroes(self, state, hero_pid, board):
        """Cartas de los heroes conocidos distintos de `hero_pid`.

        Si no hay un segundo hero, devuelve []. Suficiente para que el
        rango del villano excluya a los dos sin duplicar trabajo.
        """
        fuera = set(board) | set(self._hero_cards_of(state))
        out = []
        for other_pid, other_cards in self._heroes_conocidos(state):
            if other_pid == hero_pid:
                continue
            out.extend(c for c in other_cards if c not in fuera)
        return out

    # ------------------------------------------------------------------

    def _no_reco_reason(self, state):
        """Motivo legible de por qué este frame no produce recomendación."""
        hero_pid = self._hero_pid()
        if self._hero_folded(state, hero_pid):
            return 'el héroe ya se retiró'
        hero = self._hero_cards_fallback() or self._hero_cards_of(state)
        if len(hero) < 2:
            return 'faltan cartas del héroe'
        conocidos = [p for p, _ in self._heroes_conocidos(state)]
        if self._villain_id(state, hero_pid=hero_pid,
                            known_pids=conocidos) is None:
            return 'sin rival activo'
        return 'sin candidatos'

    def step(self, state, img_arr, pil, log=print, on_reco=None,
             require_turn=True, force_reco=False, runout=None,
             all_heroes=False):
        """Procesa UN fotograma: registro continuo + recomendación (si toca a
        hero y la situación cambió). Lo usan `run()` y la GUI.

        require_turn=True  → solo recomienda si `_hero_act` (botón visible o
                            turno reconstruido desde la mano grabada).
                            require_turn=False (manual) → recomienda en cada
                            frame si cambió la situación (salvo que el héroe
                            ya se haya retirado).
force_reco=True    → ignora el dedupe (un clic manual = una reconsulta).
        runout             → True: EV a showdown con sorteo de runout en ramas
                             pasivas (modo manual, ~1-2 s); None: usa self.runout.
        all_heroes=True    → devuelve [(pid, EvTable)] con una recomendación
                             por cada hero conocido y activo (ver
                             `recomendaciones`). False (defecto) devuelve
                             solo la EvTable del hero principal.
        Devuelve la EvTable de la recomendación o None."""
        try:
            self.rec.process_frame(state, img_arr, log=log)
            self._observe_stacks(state)

            if all_heroes:
                # Turno de CUALQUIER hero conocido y activo. Si ninguno
                # tiene decisión abierta, no se calcula nada pero el
                # registro de la mano continúa (fold, showdown, etc.).
                turn = self._alguna_hero_act(state, pil) \
                    if require_turn else True
            else:
                turn = self._hero_act(state, pil) if require_turn else True
            res = None
            self.last_reco_reason = None
            if turn:
                key = self._state_key(state)
                if force_reco or key != self.last_reco_key:
                    try:
                        # LIVE-FIX-1 §7: en modo manual (require_turn=False)
                        # el cálculo puede hacerse, pero si no es el turno
                        # real se muestra/registra como PREVIEW, nunca como
                        # recomendación accionable.
                        if require_turn:
                            preview = False
                        else:
                            try:
                                preview = not self._next_to_act(state)
                            except Exception:
                                preview = True
                        if all_heroes:
                            res = self.recomendaciones(
                                state, verbose=False, on_reco=on_reco,
                                preview=(False if require_turn else None))
                        else:
                            res = self.recomendacion(state, verbose=False,
                                                     on_reco=on_reco,
                                                     preview=preview)
                        if res:
                            # §7: un preview no marca el estado como ya
                            # recomendado; cuando llegue el turno real debe
                            # poder calcularse la recomendación accionable.
                            if all_heroes:
                                actionable = any(
                                    not getattr(evs, 'preview', False)
                                    for _pid, evs in res)
                            else:
                                actionable = not getattr(
                                    res, 'preview', False)
                            if actionable:
                                self.last_reco_key = key
                                self._last_reco_log = None
                        else:
                            # No marcar el estado como "ya recomendado": si el
                            # fallo fue transitorio (cartas sin leer, rival no
                            # detectado) el siguiente frame debe reintentarlo.
                            self.last_reco_key = None
                            if self.last_reco_reason is None:
                                self.last_reco_reason = self._no_reco_reason(state)
                            if not getattr(self, '_abstention_recorded', False):
                                self._record_state_abstention(
                                    state, self.last_reco_reason,
                                    hero_pid=self._hero_pid())
                            msg = ('  [rec] sin recomendación: '
                                   + self.last_reco_reason)
                            # No repetir el mismo aviso en cada frame.
                            if msg != getattr(self, '_last_reco_log', None):
                                self._last_reco_log = msg
                                log(msg)
                    except Exception as e:
                        self.last_reco_key = None
                        self.last_reco_reason = f'error: {e}'
                        self._record_state_abstention(
                            state, self.last_reco_reason,
                            hero_pid=self._hero_pid())
                        log(f'  [rec] error: {e}')
            else:
                self.last_reco_key = None   # hero ya actuó: nueva vez
                self.last_reco_reason = (
                    'el héroe ya se retiró' if self._hero_folded(state)
                    else 'no es el turno del héroe')

            self.last_state = state
            self.last_img = img_arr
            return res
        except Exception as e:
            self.last_reco_reason = f'error: {e}'
            self._record_state_abstention(
                state, self.last_reco_reason, hero_pid=self._hero_pid())
            log(f'  [capture] error: {e}')
            return None

    def run(self, stop_event=None, log=print):
        log('AsistenteLive iniciado — leyendo pantalla cada '
            f'{self.poll:.1f} s...')
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            try:
                state, img_arr, pil = capture()
                self.step(state, img_arr, pil, log=log)
            except KeyboardInterrupt:
                if self.rec.hand is not None:
                    log('Guardando mano en curso...')
                    self.rec.finalize_hand(self.last_state)
                log('Detenido.')
                break
            except Exception as e:
                log(f'  [capture] error: {e}')
            time.sleep(self.poll)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description='Asistente de póker en vivo')
    parser.add_argument('--poll', type=float, default=POLL_DEFAULT,
                        help='segundos entre pantallazos (default 0.5)')
    parser.add_argument('--hero-nombre', default=HERO_NAME_DEFAULT,
                        help='nombre de tu jugador (default Jarduan)')
    parser.add_argument('--quiet', action='store_true',
                        help='no imprimir el panel completo en cada turno')
    args = parser.parse_args(argv)

    models = build_models()
    asis = Asistente(models=models, hero_name=args.hero_nombre,
                     poll_s=args.poll, verbose=not args.quiet)
    asis.run()


if __name__ == '__main__':
    main()
