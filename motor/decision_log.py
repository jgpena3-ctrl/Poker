"""Append-only JSONL log for motor recommendations and later hand outcomes.

This sidecar is intentionally separate from ``hands_db.jsonl``. A decision
event contains only information known when the recommendation was emitted;
later execution/outcome information is appended as a distinct resolution event.
"""
from __future__ import annotations

import json
import math
import os
import threading
import uuid
from collections import Counter
from datetime import datetime, timezone

from .version import motor_version


SCHEMA_VERSION = 3
DEFAULT_PATH = os.path.join(os.path.dirname(__file__), '..', 'data',
                            'decisions.jsonl')


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _norm_amount(value):
    """Normaliza un importe para comparar historiales sin ruido de formato."""
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _action_signature(action):
    """Firma de una acción independiente de `amount_type`.

    `amount_type` se excluye a propósito: una fila antigua puede no tenerlo y
    el importe seguir siendo inequívoco. El emparejamiento por multiconjunto
    conserva la multiplicidad (dos calls iguales siguen siendo dos acciones).
    """
    return (action.get('pos'), action.get('action'),
            _norm_amount(action.get('amount')))


def _clean(value):
    """Convert values to strict JSON, representing non-finite numbers as null."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_clean(v) for v in value]
    # numpy scalars/arrays and similar objects expose these conversion hooks.
    if hasattr(value, 'item'):
        try:
            return _clean(value.item())
        except (TypeError, ValueError):
            pass
    if hasattr(value, 'tolist'):
        try:
            return _clean(value.tolist())
        except (TypeError, ValueError):
            pass
    return None


class DecisionLog:
    """Append recommendation snapshots and separate hand-resolution events."""

    def __init__(self, path=None):
        self.path = os.path.abspath(path or os.environ.get(
            'POKER_DECISIONS_PATH', DEFAULT_PATH))
        self._lock = threading.Lock()
        self._pending = {}
        # Identidad estable de decisión y de abstención. Se cargan del propio
        # fichero para que un reinicio del asistente no duplique el mismo
        # estado de la misma instancia de mano.
        self._fingerprints = set()
        self._preview_fingerprints = set()
        self._abstention_fingerprints = set()
        self._load_pending()

    def _append(self, event):
        line = json.dumps(_clean(event), ensure_ascii=False,
                          allow_nan=False, separators=(',', ':'))
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with self._lock:
            with open(self.path, 'a', encoding='utf-8', newline='\n') as f:
                f.write(line + '\n')
                f.flush()
                os.fsync(f.fileno())

    def _load_pending(self):
        """Recover unresolved ids if the assistant is restarted mid-session."""
        if not os.path.isfile(self.path):
            return
        resolved = set()
        decisions = []
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                for line in f:
                    try:
                        event = json.loads(line)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    fingerprint = event.get('fingerprint')
                    if fingerprint:
                        if event.get('event_type') == 'abstention':
                            self._abstention_fingerprints.add(fingerprint)
                        elif event.get('event_type') == 'preview':
                            self._preview_fingerprints.add(fingerprint)
                        else:
                            self._fingerprints.add(fingerprint)
                    if event.get('event_type') == 'decision':
                        decisions.append(event)
                    elif event.get('event_type') == 'resolution':
                        resolved.add(event.get('decision_id'))
        except OSError:
            return
        for event in decisions:
            decision_id = event.get('decision_id')
            hand_id = event.get('hand_id')
            if not decision_id or not hand_id or decision_id in resolved:
                continue
            known = event.get('known_at_decision') or {}
            seen_actions = [a for a in known.get('actions_before_decision') or []
                            if a.get('street') == known.get('street')]
            self._pending.setdefault(hand_id, []).append({
                'decision_id': decision_id,
                'street': known.get('street'),
                'hero_position': known.get('hero_position'),
                'actions_seen_count': known.get('actions_seen_count'),
                'actions_seen': seen_actions,
            })

    def record_decision(self, snapshot, *, hand_id=None, street=None,
                        hero_position=None, actions_seen_count=None,
                        fingerprint=None, preview=False):
        """Persiste una decisión (o una vista previa) con identidad estable.

        `fingerprint` identifica el estado lógico (instancia de mano, calle,
        secuencia de acciones, turno). Si ya se registró, no se escribe otra
        decisión: una captura repetida del mismo estado no duplica el evento.
        Una decisión nueva de la misma mano cambia la secuencia y sí se
        registra. `preview=True` escribe un evento distinto y no entra en la
        cola de resoluciones: una vista previa no es una recomendación
        accionable.
        """
        if fingerprint is not None:
            fingerprints = (self._preview_fingerprints if preview
                            else self._fingerprints)
            if fingerprint in fingerprints:
                return None
        decision_id = uuid.uuid4().hex
        event = {
            'schema_version': SCHEMA_VERSION,
            'event_type': 'preview' if preview else 'decision',
            'decision_id': decision_id,
            'hand_id': hand_id,
            'recorded_at': _utc_now(),
            'motor_version': motor_version(),
            'fingerprint': fingerprint,
            'known_at_decision': snapshot,
            'execution': {'status': 'pending', 'action': None},
            'outcome': {'status': 'pending'},
        }
        self._append(event)
        if fingerprint is not None:
            fingerprints.add(fingerprint)
        if hand_id and not preview:
            self._pending.setdefault(hand_id, []).append({
                'decision_id': decision_id,
                'street': street,
                'hero_position': hero_position,
                'actions_seen_count': actions_seen_count,
                'fingerprint': fingerprint,
                'actions_seen': [a for a in
                                 snapshot.get('actions_before_decision') or []
                                 if a.get('street') == street],
            })
        return decision_id

    def record_abstention(self, snapshot, *, hand_id=None, fingerprint=None):
        """Persiste una abstención del motor, separada de las decisiones.

        No crea `decision_id` ni `execution`: no es una recomendación. La
        huella evita repetir la misma abstención en cada frame del mismo
        estado. Devuelve el id del evento o None si era un duplicado.
        """
        if fingerprint is not None:
            if fingerprint in self._abstention_fingerprints:
                return None
        abstention_id = uuid.uuid4().hex
        event = {
            'schema_version': SCHEMA_VERSION,
            'event_type': 'abstention',
            'abstention_id': abstention_id,
            'hand_id': hand_id,
            'recorded_at': _utc_now(),
            'motor_version': motor_version(),
            'fingerprint': fingerprint,
            'known_at_decision': snapshot,
        }
        self._append(event)
        if fingerprint is not None:
            self._abstention_fingerprints.add(fingerprint)
        return abstention_id

    def resolve_hand(self, hand):
        """Append later observed action/outcome events for this hand's decisions.

        El emparejamiento usa la secuencia de acciones vista en la decisión
        (multiconjunto, sin `amount_type`) y el orden de decisión. Cada acción
        del héroe se asigna como máximo a UNA decisión: dos recomendaciones no
        pueden resolverse contra la misma acción. Si el historial final ya no
        contiene lo que la decisión vio, el resultado es `ambiguous`, no una
        atribución por proximidad.
        """
        hand_id = hand.get('hand_id')
        if not hand_id:
            return 0
        pending = list(self._pending.get(hand_id, []))
        written = 0
        streets = hand.get('streets') or {}
        assigned_by_street = {}
        for item in pending:
            street = item.get('street')
            street_record = streets.get(street) or {}
            actions = street_record.get('actions') or []
            seen = Counter(_action_signature(a)
                           for a in item.get('actions_seen', []))
            new_actions = []
            for index, candidate in enumerate(actions):
                key = _action_signature(candidate)
                if seen[key]:
                    seen[key] -= 1
                else:
                    new_actions.append((index, candidate))
            leftover = sum(seen.values())
            assigned = assigned_by_street.setdefault(street, set())
            hero_position = item.get('hero_position')
            candidates = [
                (index, action) for index, action in new_actions
                if action.get('pos') == hero_position
                and index not in assigned
            ]
            matching = {
                'method': 'actions_seen_multiset_ordered',
                'new_actions': len(new_actions),
                'hero_candidates': len(candidates),
                'actions_seen_count': item.get('actions_seen_count'),
            }
            if leftover:
                execution = {
                    'status': 'ambiguous',
                    'action': None,
                    'reason': 'actions_seen_not_found_in_final_history',
                    'matching': matching,
                }
            elif not candidates:
                execution = {
                    'status': 'not_observed',
                    'action': None,
                    'matching': matching,
                }
            else:
                index, action = candidates[0]
                assigned.add(index)
                execution = {
                    'status': 'recorded',
                    'action': {k: action.get(k) for k in
                               ('pos', 'action', 'amount', 'amount_type')
                               if k in action},
                    'matching': dict(matching, assigned_index=index),
                }
            players = hand.get('players') or []
            revealed = {p.get('pos'): p.get('cards') for p in players
                        if p.get('cards')}
            outcome = {
                'status': 'recorded',
                'final_pot': hand.get('final_pot'),
                'winner_ids': hand.get('winner'),
                'showdown': hand.get('showdown'),
                'revealed_cards': revealed,
            }
            self._append({
                'schema_version': SCHEMA_VERSION,
                'event_type': 'resolution',
                'decision_id': item['decision_id'],
                'hand_id': hand_id,
                'recorded_at': _utc_now(),
                'execution': execution,
                'outcome': outcome,
            })
            remaining = self._pending.get(hand_id, [])
            self._pending[hand_id] = [
                current for current in remaining
                if current['decision_id'] != item['decision_id']]
            if not self._pending[hand_id]:
                self._pending.pop(hand_id, None)
            written += 1
        return written

    def discard_hand(self, hand_id, reason='canceled'):
        """Cierra como canceladas las decisiones de una mano no guardada.

        Evita dejar decisiones huérfanas (H_1328): la mano nunca llegará a
        `resolve_hand`, así que se emite un evento de cierre explícito.
        """
        pending = list(self._pending.pop(hand_id, []))
        for item in pending:
            self._append({
                'schema_version': SCHEMA_VERSION,
                'event_type': 'resolution',
                'decision_id': item['decision_id'],
                'hand_id': hand_id,
                'recorded_at': _utc_now(),
                'execution': {'status': 'not_observed', 'action': None},
                'outcome': {'status': 'canceled', 'reason': reason},
            })
        return len(pending)
