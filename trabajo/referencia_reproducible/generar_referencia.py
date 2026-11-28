#!/usr/bin/env python
"""Genera una NUEVA_REFERENCIA_REPRODUCIBLE de PostflopRangeModel.

Objetivo
--------
Construir y persistir una referencia determinista usando exclusivamente la
ventana historica fiable H_0001-H_0926:

  - split: sorted(set(hand_ids)) -> random.Random(42).shuffle -> 80/20
  - modelo: alpha=2.0, 5 buckets, perfiles PEZ/TIBURON
  - prior Oracle por facing/poblacion construido SOLO con train
  - test determinista para metricas retrospectivas
  - modelo y Oracle persistidos por separado
  - hashes de datos, codigo, scripts y artefactos

No ejecuta la evaluacion temporal. No modifica data/hands_db.jsonl,
data/preflop_matrices.json ni data/postflop_ranges.json. Solo escribe dentro
del directorio de salida (por defecto, el directorio de este script).

Uso:
    python generar_referencia.py
    python generar_referencia.py --out otra_carpeta

Para el run canonico se recomienda:
    PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1 python generar_referencia.py
"""

import argparse
import datetime
import glob
import hashlib
import json
import os
import platform
import random
import subprocess
import sys
from collections import defaultdict

import numpy as np

# ---------------------------------------------------------------------------
# Rutas e imports del motor
# ---------------------------------------------------------------------------

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(SCRIPT_DIR, '..', '..'))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from motor.behavior import Oracle, build  # noqa: E402
from motor.cards import card_id  # noqa: E402
from motor.learn import load_hands  # noqa: E402
from motor.mw_ranges import COMBO0, COMBO1, N_COMBOS  # noqa: E402
from motor.observations import extract_hands  # noqa: E402
from motor.postflop_ranges import PostflopRangeModel  # noqa: E402
from motor.profile import Profiles  # noqa: E402

LABEL = 'NUEVA_REFERENCIA_REPRODUCIBLE'
WINDOW_START = 'H_0001'
WINDOW_END = 'H_0926'
RELIABLE_HANDS = 877
ALPHA = 2.0
N_BUCKETS = 5
SPLIT_SEED = 42
TRAIN_FRACTION = 0.8
BOOTSTRAP_SEED = 42
BOOTSTRAP_REPLICATES = 1000
FACINGS = ('none', 'bet', 'cbet', 'barrel', 'raise', 'donk')
STREETS = ('flop', 'turn', 'river')

DB_REL = 'data/hands_db.jsonl'
MATRICES_REL = 'data/preflop_matrices.json'
HISTORICAL_PF_REL = 'data/postflop_ranges.json'
LEGACY_AUDIT_REL = 'tools/auditar_calidad_rango_posterior.py'
FREEZE_MANIFEST_REL = 'tools/evaluacion_temporal_rango.py'


# ---------------------------------------------------------------------------
# Utilidades de hash / JSON
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode('utf-8'))


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'))


def sha256_canonical(obj) -> str:
    return sha256_text(canonical_json(obj))


def write_json(path: str, obj) -> None:
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=False)
        f.write('\n')


def relpath(path: str) -> str:
    try:
        return os.path.relpath(path, REPO).replace('\\', '/')
    except ValueError:
        return path


def git(args):
    try:
        return subprocess.check_output(
            ['git'] + args, cwd=REPO, text=True, encoding='utf-8',
            stderr=subprocess.DEVNULL).strip()
    except Exception as exc:  # pragma: no cover - entorno sin git
        return 'ERROR: %s' % exc


def hash_if_exists(path: str):
    return sha256_file(path) if os.path.exists(path) else None


# ---------------------------------------------------------------------------
# Serializacion exacta del Oracle
# ---------------------------------------------------------------------------

def serialize_oracle(data: dict) -> dict:
    """Serializa el dict de `build()` preservando el orden de insercion.

    `Oracle` usa claves tuple y el orden de `por_facing` interviene en los
    agregados poblacionales. Por eso no se usa `sort_keys=True` al persistir:
    se guardan listas ordenadas de registros y el orden original de perfiles.
    """
    return {
        'format': 'oracle_build_v1',
        'hands': data.get('hands'),
        'observaciones': data.get('observaciones'),
        'profiles': [[k, v] for k, v in data.get('profiles', {}).items()],
        'granular': [
            {'key': list(k), 'cell': v}
            for k, v in data.get('granular', {}).items()
        ],
        'por_facing': [
            {'key': list(k), 'cell': v}
            for k, v in data.get('por_facing', {}).items()
        ],
    }


def deserialize_oracle(obj: dict) -> dict:
    """Reconstruye el dict que consume `Oracle.__init__`."""
    return {
        'hands': obj.get('hands'),
        'observaciones': obj.get('observaciones'),
        'profiles': {k: v for k, v in obj.get('profiles', [])},
        'granular': {tuple(r['key']): r['cell']
                     for r in obj.get('granular', [])},
        'por_facing': {tuple(r['key']): r['cell']
                       for r in obj.get('por_facing', [])},
    }


def oracle_outputs_hash(oracle: Oracle) -> str:
    """Hash de las salidas de Oracle para celdas y consultas de fallback."""
    h = hashlib.sha256()
    for key in oracle.facing:
        label, street, facing = key
        out = oracle.p_action(label, street, facing)
        h.update(canonical_json(
            {'kind': 'por_facing', 'key': list(key), 'out': out}
        ).encode('utf-8'))
    for key in oracle.granular:
        label, street, texture, facing = key
        out = oracle.p_action(label, street, facing, texture=texture)
        h.update(canonical_json(
            {'kind': 'granular', 'key': list(key), 'out': out}
        ).encode('utf-8'))
    for label in sorted(oracle.labels):
        for street in STREETS:
            for facing in FACINGS:
                out = oracle.p_action(label, street, facing)
                h.update(canonical_json(
                    {'kind': 'query', 'key': [label, street, facing],
                     'out': out}
                ).encode('utf-8'))
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Hashes de contenido del modelo
# ---------------------------------------------------------------------------

def model_tables_from_json(data: dict) -> dict:
    return {
        'labels': data['labels'],
        'opp': data['opp'],
        'cnt': data['cnt'],
        'evidence': data['evidence'],
    }


def model_tables_hash(model: PostflopRangeModel) -> str:
    return sha256_canonical(model_tables_from_json(model.to_json()))


def prob_vec_grid_hash(model: PostflopRangeModel) -> str:
    """Hash de comportamiento sobre una rejilla fija de consultas."""
    boards = [
        ['Qh', '7s', '2c'],
        ['2c', '3d', '4h', '5s'],
        ['As', 'Kd', 'Qh', 'Jc', '2s'],
    ]
    h = hashlib.sha256()
    for board in boards:
        for profile in ('PEZ', 'TIBURON'):
            for street in STREETS:
                for facing in FACINGS:
                    for action in ('x', 'b', 'c', 'f', 'r'):
                        try:
                            vec = model.prob_vec(
                                profile, street, facing, board, action)
                            arr = np.asarray(vec, dtype=np.float64)
                            h.update(arr.tobytes())
                        except Exception as exc:
                            h.update((
                                'ERR:%s' % type(exc).__name__
                            ).encode('utf-8'))
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Evaluacion retrospectiva sobre el test determinista
# ---------------------------------------------------------------------------

def _combo_index(cards):
    a, b = sorted(card_id(c) for c in cards)
    idx = np.flatnonzero((COMBO0 == a) & (COMBO1 == b))
    return int(idx[0]) if len(idx) else None


def _cards_of_observation(o):
    raw = o.cards
    if isinstance(raw, (list, tuple)):
        return [str(c) for c in raw]
    return [raw[i:i + 2] for i in range(0, len(raw), 2)]


def _board_of_observation(o):
    if not o.board:
        return []
    if isinstance(o.board, (list, tuple)):
        return [str(c) for c in o.board]
    return [c for c in o.board.split(',') if c.strip()]


def evaluate(model: PostflopRangeModel, test_hands, labels: dict) -> dict:
    """Evalua prior/posterior/baseline sobre observaciones postflop.

    Misma logica de evaluacion que el auditor historico: prior uniforme
    sobre combos legales dado el board, likelihood `prob_vec`, posterior
    normalizado y P(mano real) en el combo conocido del actor.
    """
    prior_probs = []
    post_probs = []
    base_probs = []
    hand_ids = []
    by_street = defaultdict(list)
    rows = []
    n_zero_post = 0

    for hand in test_hands:
        for o in extract_hands([hand]):
            if o.street not in STREETS:
                continue
            if not o.hand_known or not o.cards:
                continue
            board = _board_of_observation(o)
            if len(board) not in (3, 4, 5):
                continue
            cards = _cards_of_observation(o)
            if len(cards) != 2:
                continue
            ci = _combo_index(cards)
            if ci is None:
                continue

            board_ids = {card_id(c) for c in board}
            legal = (COMBO0 != COMBO1)
            for b in board_ids:
                legal &= (COMBO0 != b) & (COMBO1 != b)
            if not legal.any():
                continue
            n_legal = int(legal.sum())
            weights = legal.astype(np.float64)
            prior = weights / weights.sum()
            baseline_p = 1.0 / n_legal

            profile = model.labels.get(o.player) or labels.get(o.player)
            if profile is None:
                continue
            facing = o.facing if o.facing in FACINGS else 'bet'
            try:
                lk = model.prob_vec(profile, o.street, facing, board,
                                    o.action)
            except Exception:
                continue
            lk = np.asarray(lk, dtype=np.float64)
            if lk.sum() <= 0:
                continue
            posterior = prior * lk
            if posterior.sum() <= 0:
                continue
            posterior /= posterior.sum()

            p_prior = float(prior[ci])
            p_post = float(posterior[ci])
            p_base = float(baseline_p)
            if p_post <= 1e-12:
                n_zero_post += 1

            prior_probs.append(p_prior)
            post_probs.append(p_post)
            base_probs.append(p_base)
            hand_ids.append(o.hand_id)
            by_street[o.street].append((p_prior, p_post, p_base))
            rows.append({
                'hand_id': o.hand_id,
                'street': o.street,
                'player': o.player,
                'profile': profile,
                'action': o.action,
                'facing': facing,
                'p_prior': p_prior,
                'p_posterior': p_post,
                'p_baseline': p_base,
                'logloss_prior': float(-np.log(max(p_prior, 1e-12))),
                'logloss_posterior': float(-np.log(max(p_post, 1e-12))),
                'logloss_baseline': float(-np.log(max(p_base, 1e-12))),
            })

    if not prior_probs:
        raise RuntimeError('No hay observaciones evaluables en el test')

    pp = np.asarray(prior_probs, dtype=np.float64)
    po = np.asarray(post_probs, dtype=np.float64)
    pb = np.asarray(base_probs, dtype=np.float64)
    ll_prior = -np.log(np.clip(pp, 1e-12, 1.0))
    ll_post = -np.log(np.clip(po, 1e-12, 1.0))
    ll_base = -np.log(np.clip(pb, 1e-12, 1.0))
    paired_prior = ll_prior - ll_post
    paired_base = ll_base - ll_post

    # Bootstrap agrupado por hand_id. El orden de hands_u se fija con sorted()
    # para que no dependa de PYTHONHASHSEED.
    hands_u = sorted(set(hand_ids))
    by_hand = {}
    for h in hands_u:
        by_hand[h] = np.flatnonzero(np.asarray(hand_ids) == h)
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    boot_prior = []
    boot_base = []
    for _ in range(BOOTSTRAP_REPLICATES):
        sampled = rng.choice(hands_u, size=len(hands_u), replace=True)
        idx = np.concatenate([by_hand[str(h)] for h in sampled])
        boot_prior.append(float(np.mean(paired_prior[idx])))
        boot_base.append(float(np.mean(paired_base[idx])))

    def ci95(values):
        return [float(np.percentile(values, 2.5)),
                float(np.percentile(values, 97.5))]

    def paired_summary(paired):
        return {
            'mean': float(np.mean(paired)),
            'median': float(np.median(paired)),
            'ci95': ci95(boot_prior if paired is paired_prior else boot_base),
            'pct_obs_improved': float(np.mean(paired > 0) * 100.0),
            'n_improved': int(np.sum(paired > 0)),
            'n_worsened': int(np.sum(paired < 0)),
            'n_tied': int(np.sum(paired == 0)),
        }

    street_out = {}
    for street in sorted(by_street):
        arr = np.asarray(by_street[street], dtype=np.float64)
        sp, so, sb = arr[:, 0], arr[:, 1], arr[:, 2]
        slp = -np.log(np.clip(sp, 1e-12, 1.0))
        slo = -np.log(np.clip(so, 1e-12, 1.0))
        slb = -np.log(np.clip(sb, 1e-12, 1.0))
        street_out[street] = {
            'n': int(len(arr)),
            'mean_p_real_prior': float(np.mean(sp)),
            'mean_p_real_posterior': float(np.mean(so)),
            'mean_p_real_baseline': float(np.mean(sb)),
            'mean_logloss_prior': float(np.mean(slp)),
            'mean_logloss_posterior': float(np.mean(slo)),
            'mean_logloss_baseline': float(np.mean(slb)),
            'mean_paired_diff_prior_minus_posterior':
                float(np.mean(slp - slo)),
            'mean_paired_diff_baseline_minus_posterior':
                float(np.mean(slb - slo)),
            'pct_obs_improved': float(np.mean((slp - slo) > 0) * 100.0),
        }

    metrics = {
        'label': LABEL,
        'reference_kind': 'deterministic_retrospective_reference',
        'not_comparable_to_previous': True,
        'comparison_note': (
            'El modelo de 7.0354/6.9545 fue declarado NO_RECUPERABLE. '
            'Estas metricas son una NUEVA_REFERENCIA_REPRODUCIBLE y no una '
            'reproduccion ni una comparacion directa con aquellas.'
        ),
        'split': {
            'method': ('sorted(set(hand_ids)) -> '
                       'random.Random(42).shuffle -> '
                       'primer int(0.8*n) train'),
            'seed': SPLIT_SEED,
            'train_fraction': TRAIN_FRACTION,
            'n_window': len(hands_u) + 0,  # se sobreescribe abajo
            'n_train': None,
            'n_test': None,
        },
        'n_eval': int(len(pp)),
        'n_hands': int(len(hands_u)),
        'n_zero_post': int(n_zero_post),
        'mean_p_real_prior': float(np.mean(pp)),
        'mean_p_real_posterior': float(np.mean(po)),
        'mean_p_real_baseline': float(np.mean(pb)),
        'mean_logloss_prior': float(np.mean(ll_prior)),
        'mean_logloss_posterior': float(np.mean(ll_post)),
        'mean_logloss_baseline': float(np.mean(ll_base)),
        'improvement_logloss_prior_minus_posterior':
            float(np.mean(ll_prior) - np.mean(ll_post)),
        'improvement_logloss_baseline_minus_posterior':
            float(np.mean(ll_base) - np.mean(ll_post)),
        'paired_diff_prior_minus_posterior': paired_summary(paired_prior),
        'paired_diff_baseline_minus_posterior':
            paired_summary(paired_base),
        'bootstrap': {
            'unit': 'hand_id',
            'replicates': BOOTSTRAP_REPLICATES,
            'seed': BOOTSTRAP_SEED,
            'hand_order': 'sorted',
            'ci95_method': 'percentile',
        },
        'by_street': street_out,
        'evaluated_hand_ids': hands_u,
    }
    return {'metrics': metrics, 'rows': rows}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Genera la NUEVA_REFERENCIA_REPRODUCIBLE de '
                    'PostflopRangeModel.')
    parser.add_argument('--out', default=SCRIPT_DIR,
                        help='Directorio de salida (default: el del script)')
    args = parser.parse_args(argv)
    outdir = os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)

    created_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

    # ------------------------------------------------------------------
    # 1. Datos: ventana fiable H_0001-H_0926, sin manos nuevas
    # ------------------------------------------------------------------
    hands = load_hands(reliable_only=True)
    if len(hands) != RELIABLE_HANDS:
        raise RuntimeError('Ventana fiable inesperada: %d manos' % len(hands))
    window_ids = sorted({h['hand_id'] for h in hands})
    if len(window_ids) != RELIABLE_HANDS:
        raise RuntimeError('IDs duplicados en la ventana fiable')
    if window_ids[0] != WINDOW_START or window_ids[-1] != WINDOW_END:
        raise RuntimeError('Ventana inesperada: %s..%s'
                           % (window_ids[0], window_ids[-1]))
    if not all(1 <= int(h.split('_')[1]) <= 926 for h in window_ids):
        raise RuntimeError('Hay IDs fuera de H_0001-H_0926')

    all_hands = load_hands(reliable_only=False)
    all_ids = {h['hand_id'] for h in all_hands}
    outside_ids = sorted(
        (h for h in all_ids if int(h.split('_')[1]) > 926),
        key=lambda x: int(x.split('_')[1]))
    new_ids = [h for h in outside_ids
               if 1375 <= int(h.split('_')[1]) <= 1458]
    if set(window_ids) & set(outside_ids):
        raise RuntimeError('Solapamiento ventana/manos fuera de ventana')
    if new_ids:
        if len(new_ids) != 84:
            raise RuntimeError('Se esperaban 84 manos nuevas H_1375-H_1458; '
                               'hay %d' % len(new_ids))
        if new_ids[0] != 'H_1375' or new_ids[-1] != 'H_1458':
            raise RuntimeError('Rango de manos nuevas inesperado')

    # ------------------------------------------------------------------
    # 2. Split determinista
    # ------------------------------------------------------------------
    shuffled = list(window_ids)
    rng = random.Random(SPLIT_SEED)
    rng.shuffle(shuffled)
    n_train = int(len(shuffled) * TRAIN_FRACTION)
    train_ids = shuffled[:n_train]
    test_ids = shuffled[n_train:]
    if len(train_ids) != 701 or len(test_ids) != 176:
        raise RuntimeError('Split inesperado: %d/%d'
                           % (len(train_ids), len(test_ids)))
    train_set = set(train_ids)
    test_set = set(test_ids)
    if train_set & test_set or (train_set | test_set) != set(window_ids):
        raise RuntimeError('Split no partitiona la ventana')
    if set(new_ids) & (train_set | test_set):
        raise RuntimeError('Manos nuevas dentro del split')

    train = [h for h in hands if h['hand_id'] in train_set]
    test = [h for h in hands if h['hand_id'] in test_set]
    if len(train) != len(train_ids) or len(test) != len(test_ids):
        raise RuntimeError('Seleccion train/test inconsistente')

    # ------------------------------------------------------------------
    # 3. Persistir listas exactas
    # ------------------------------------------------------------------
    train_ids_path = os.path.join(outdir, 'train_ids.json')
    test_ids_path = os.path.join(outdir, 'test_ids.json')
    train_ids_txt_path = os.path.join(outdir, 'train_ids.txt')
    test_ids_txt_path = os.path.join(outdir, 'test_ids.txt')
    split_path = os.path.join(outdir, 'split.json')

    write_json(train_ids_path, train_ids)
    write_json(test_ids_path, test_ids)
    with open(train_ids_txt_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(train_ids) + '\n')
    with open(test_ids_txt_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(test_ids) + '\n')

    split_obj = {
        'label': LABEL,
        'method': ('sorted(set(hand_ids)) -> random.Random(42).shuffle -> '
                   'primer int(0.8*n) train'),
        'seed': SPLIT_SEED,
        'train_fraction': TRAIN_FRACTION,
        'window_start': WINDOW_START,
        'window_end': WINDOW_END,
        'n_total': len(window_ids),
        'n_train': len(train_ids),
        'n_test': len(test_ids),
        'train_ids': train_ids,
        'test_ids': test_ids,
        'train_ids_sorted': sorted(train_ids),
        'test_ids_sorted': sorted(test_ids),
        'sha256_train_ids': sha256_canonical(train_ids),
        'sha256_test_ids': sha256_canonical(test_ids),
        'sha256_train_ids_sorted': sha256_canonical(sorted(train_ids)),
        'sha256_test_ids_sorted': sha256_canonical(sorted(test_ids)),
        'sha256_train_ids_txt': sha256_file(train_ids_txt_path),
        'sha256_test_ids_txt': sha256_file(test_ids_txt_path),
    }
    write_json(split_path, split_obj)

    # ------------------------------------------------------------------
    # 4. Modelo + Oracle
    # ------------------------------------------------------------------
    model = PostflopRangeModel.from_hands(train, alpha=ALPHA,
                                          n_buckets=N_BUCKETS)
    if model.alpha != ALPHA or model.n_buckets != N_BUCKETS:
        raise RuntimeError('Parametros del modelo inesperados')
    if model.n_hands_input != len(train):
        raise RuntimeError('n_hands_input inesperado')

    model_path = os.path.join(outdir, 'model.json')
    oracle_path = os.path.join(outdir, 'oracle.json')
    model.save(model_path)

    oracle_data = build(train, labels=model.labels)
    if oracle_data['granular'] != model._oracle.granular:
        raise RuntimeError('Oracle granular no coincide con el modelo')
    if oracle_data['por_facing'] != model._oracle.facing:
        raise RuntimeError('Oracle por_facing no coincide con el modelo')
    oracle_ser = serialize_oracle(oracle_data)
    write_json(oracle_path, oracle_ser)

    model_json = json.load(open(model_path, encoding='utf-8'))
    model_tables_sha = sha256_canonical(model_tables_from_json(model_json))
    model_file_sha = sha256_file(model_path)
    oracle_data_sha = sha256_canonical(oracle_ser)
    oracle_file_sha = sha256_file(oracle_path)
    oracle_outputs_sha = oracle_outputs_hash(model._oracle)
    prob_vec_sha = prob_vec_grid_hash(model)

    # ------------------------------------------------------------------
    # 5. Metricas retrospectivas
    # ------------------------------------------------------------------
    profs = Profiles.from_hands(train)
    labels = {name: p.label for name, p in profs.profiles.items()}
    if labels != model.labels:
        raise RuntimeError('Labels de Profiles no coinciden con el modelo')
    evaluated = evaluate(model, test, labels)
    metrics = evaluated['metrics']
    metrics['split']['n_window'] = len(window_ids)
    metrics['split']['n_train'] = len(train_ids)
    metrics['split']['n_test'] = len(test_ids)
    metrics['split']['train_ids_sha256'] = split_obj['sha256_train_ids']
    metrics['split']['test_ids_sha256'] = split_obj['sha256_test_ids']

    metrics_path = os.path.join(outdir, 'metrics.json')
    observations_path = os.path.join(outdir, 'observations.json')
    write_json(metrics_path, metrics)
    write_json(observations_path, evaluated['rows'])

    # ------------------------------------------------------------------
    # 6. Reconstruccion exacta desde IDs y desde artefactos
    # ------------------------------------------------------------------
    train_ids_reloaded = json.load(open(train_ids_path, encoding='utf-8'))
    train2 = [h for h in hands if h['hand_id'] in set(train_ids_reloaded)]
    model2 = PostflopRangeModel.from_hands(train2, alpha=ALPHA,
                                           n_buckets=N_BUCKETS)
    model2_tables_sha = model_tables_hash(model2)
    oracle2_ser = serialize_oracle(build(train2, labels=model2.labels))
    oracle2_data_sha = sha256_canonical(oracle2_ser)
    model2_prob_sha = prob_vec_grid_hash(model2)

    model_loaded = PostflopRangeModel.load(model_path)
    oracle_loaded_data = deserialize_oracle(
        json.load(open(oracle_path, encoding='utf-8')))
    model_loaded._oracle = Oracle(oracle_loaded_data)
    model_loaded._oracle_injection_source = 'serialized reference Oracle'
    model_loaded_prob_sha = prob_vec_grid_hash(model_loaded)
    metrics_loaded = evaluate(model_loaded, test, labels)['metrics']
    metrics_loaded['split'] = metrics['split']

    checks = {
        'model_tables_match_rebuild_from_train_ids':
            model2_tables_sha == model_tables_sha,
        'oracle_data_match_rebuild_from_train_ids':
            oracle2_data_sha == oracle_data_sha,
        'prob_vec_match_rebuild_from_train_ids':
            model2_prob_sha == prob_vec_sha,
        'prob_vec_match_loaded_model_plus_oracle':
            model_loaded_prob_sha == prob_vec_sha,
        'metrics_match_loaded_model_plus_oracle':
            canonical_json(metrics_loaded) == canonical_json(metrics),
        'model_file_loads': model_loaded.alpha == ALPHA
                            and model_loaded.n_buckets == N_BUCKETS,
        'oracle_file_loads': len(model_loaded._oracle.facing) > 0,
    }
    reconstruction = {
        'label': LABEL,
        'model_tables_sha256': model_tables_sha,
        'oracle_data_sha256': oracle_data_sha,
        'prob_vec_grid_sha256': prob_vec_sha,
        'rebuild_from_train_ids': {
            'train_ids_path': relpath(train_ids_path),
            'model_tables_sha256': model2_tables_sha,
            'oracle_data_sha256': oracle2_data_sha,
            'prob_vec_grid_sha256': model2_prob_sha,
        },
        'loaded_from_artifacts': {
            'model_path': relpath(model_path),
            'oracle_path': relpath(oracle_path),
            'prob_vec_grid_sha256': model_loaded_prob_sha,
            'metrics_sha256': sha256_canonical(metrics_loaded),
        },
        'checks': checks,
        'all_checks_pass': all(checks.values()),
    }
    reconstruction_path = os.path.join(outdir, 'reconstruction_check.json')
    write_json(reconstruction_path, reconstruction)

    # ------------------------------------------------------------------
    # 7. Hashes de datos, codigo y entorno
    # ------------------------------------------------------------------
    db_path = os.path.join(REPO, DB_REL)
    matrices_path = os.path.join(REPO, MATRICES_REL)
    historical_pf_path = os.path.join(REPO, HISTORICAL_PF_REL)
    legacy_audit_path = os.path.join(REPO, LEGACY_AUDIT_REL)
    freeze_manifest_path = os.path.join(REPO, FREEZE_MANIFEST_REL)

    def hands_hash(seq):
        h = hashlib.sha256()
        for hand in seq:
            h.update(canonical_json(hand).encode('utf-8'))
            h.update(b'\n')
        return h.hexdigest()

    data_hashes = {
        'hands_db': {
            'path': DB_REL,
            'sha256': hash_if_exists(db_path),
            'n_hands_total_loaded': len(all_hands),
            'n_hands_reliable_window': len(hands),
            'n_hands_outside_window': len(outside_ids),
            'outside_window_first': outside_ids[0] if outside_ids else None,
            'outside_window_last': outside_ids[-1] if outside_ids else None,
            'window_sha256': hands_hash(hands),
            'train_window_sha256': hands_hash(train),
            'test_window_sha256': hands_hash(test),
        },
        'preflop_matrices': {
            'path': MATRICES_REL,
            'sha256': hash_if_exists(matrices_path),
            'role': 'dependencia de Profiles/preflop; no modificada',
        },
        'historical_postflop_ranges': {
            'path': HISTORICAL_PF_REL,
            'sha256': hash_if_exists(historical_pf_path),
            'role': ('artefacto historico; NO es el modelo evaluado y NO se '
                     'usa en esta referencia'),
        },
    }

    code_files = {}
    for path in sorted(glob.glob(os.path.join(REPO, 'motor', '**', '*.py'),
                                 recursive=True)):
        code_files[relpath(path)] = sha256_file(path)
    for rel in (LEGACY_AUDIT_REL, FREEZE_MANIFEST_REL):
        p = os.path.join(REPO, rel)
        if os.path.exists(p):
            code_files[rel] = sha256_file(p)

    git_head = git(['rev-parse', 'HEAD'])
    git_status = git(['status', '--porcelain'])
    generator_path = os.path.abspath(__file__)

    env_info = {
        'python_version': platform.python_version(),
        'python_full_version': sys.version,
        'numpy_version': np.__version__,
        'platform': platform.platform(),
        'executable': sys.executable,
        'cwd': os.getcwd(),
        'PYTHONHASHSEED': os.environ.get('PYTHONHASHSEED'),
        'PYTHONDONTWRITEBYTECODE': os.environ.get(
            'PYTHONDONTWRITEBYTECODE'),
        'hash_randomization_flag': int(sys.flags.hash_randomization),
    }

    model_counts = {
        'n_hands_input': model.n_hands_input,
        'n_hands_used': model.n_hands_used,
        'n_hands_with_known_cards': model.n_hands_with_known_cards,
        'n_hands_with_postflop_observation':
            model.n_hands_with_postflop_observation,
        'n_observations_used': model.n_observations_used,
        'n_opp_cells': len(model.opp),
        'n_cnt_cells': len(model.cnt),
        'n_labels': len(model.labels),
    }
    oracle_counts = {
        'hands': oracle_ser.get('hands'),
        'observaciones': oracle_ser.get('observaciones'),
        'n_profiles': len(oracle_ser.get('profiles', [])),
        'n_granular': len(oracle_ser.get('granular', [])),
        'n_por_facing': len(oracle_ser.get('por_facing', [])),
    }

    # ------------------------------------------------------------------
    # 8. Manifiesto
    # ------------------------------------------------------------------
    artifact_names = [
        'generar_referencia.py',
        'split.json',
        'train_ids.json',
        'test_ids.json',
        'train_ids.txt',
        'test_ids.txt',
        'model.json',
        'oracle.json',
        'metrics.json',
        'observations.json',
        'reconstruction_check.json',
    ]
    artifacts = {}
    for name in artifact_names:
        p = os.path.join(outdir, name)
        if os.path.exists(p):
            artifacts[name] = sha256_file(p)

    manifest = {
        'label': LABEL,
        'created_at_utc': created_at,
        'generator': {
            'path': relpath(generator_path),
            'sha256': sha256_file(generator_path),
            'command': ' '.join([sys.executable] + sys.argv),
        },
        'environment': env_info,
        'source': {
            'window_start': WINDOW_START,
            'window_end': WINDOW_END,
            'n_window_hands': len(hands),
            'reliable_only': True,
            'new_hands_excluded': {
                'range': 'H_1375-H_1458',
                'count': len(new_ids),
                'ids': new_ids,
                'loaded_into_training': False,
            },
            'hands_outside_window_in_db': {
                'count': len(outside_ids),
                'first': outside_ids[0] if outside_ids else None,
                'last': outside_ids[-1] if outside_ids else None,
            },
        },
        'data': data_hashes,
        'split': {
            'method': split_obj['method'],
            'seed': SPLIT_SEED,
            'train_fraction': TRAIN_FRACTION,
            'n_total': len(window_ids),
            'n_train': len(train_ids),
            'n_test': len(test_ids),
            'train_ids_path': relpath(train_ids_path),
            'test_ids_path': relpath(test_ids_path),
            'train_ids_txt_path': relpath(train_ids_txt_path),
            'test_ids_txt_path': relpath(test_ids_txt_path),
            'split_path': relpath(split_path),
            'sha256_train_ids': split_obj['sha256_train_ids'],
            'sha256_test_ids': split_obj['sha256_test_ids'],
            'sha256_train_ids_txt': split_obj['sha256_train_ids_txt'],
            'sha256_test_ids_txt': split_obj['sha256_test_ids_txt'],
        },
        'model': {
            'path': relpath(model_path),
            'sha256': model_file_sha,
            'content_sha256': model_tables_sha,
            'alpha': ALPHA,
            'n_buckets': N_BUCKETS,
            'meta': model_json.get('meta', {}),
            'counts': model_counts,
        },
        'oracle': {
            'path': relpath(oracle_path),
            'sha256': oracle_file_sha,
            'content_sha256': oracle_data_sha,
            'outputs_sha256': oracle_outputs_sha,
            'format': oracle_ser.get('format'),
            'counts': oracle_counts,
            'note': ('Oracle sidecar; PostflopRangeModel.load() no lo inyecta. '
                     'Usar deserialize_oracle()+Oracle() para reconstruir el '
                     'comportamiento completo.'),
        },
        'metrics': {
            'path': relpath(metrics_path),
            'sha256': sha256_file(metrics_path),
            'observations_path': relpath(observations_path),
            'observations_sha256': sha256_file(observations_path),
            'summary': {
                'n_eval': metrics['n_eval'],
                'n_hands': metrics['n_hands'],
                'n_zero_post': metrics['n_zero_post'],
                'mean_p_real_prior': metrics['mean_p_real_prior'],
                'mean_p_real_posterior': metrics['mean_p_real_posterior'],
                'mean_logloss_prior': metrics['mean_logloss_prior'],
                'mean_logloss_posterior': metrics['mean_logloss_posterior'],
                'mean_logloss_baseline': metrics['mean_logloss_baseline'],
                'improvement_logloss_prior_minus_posterior':
                    metrics['improvement_logloss_prior_minus_posterior'],
                'improvement_logloss_baseline_minus_posterior':
                    metrics['improvement_logloss_baseline_minus_posterior'],
                'paired_diff_prior_ci95':
                    metrics['paired_diff_prior_minus_posterior']['ci95'],
                'paired_diff_baseline_ci95':
                    metrics['paired_diff_baseline_minus_posterior']['ci95'],
            },
        },
        'code': {
            'git_head': git_head,
            'git_dirty': bool(git_status),
            'git_status_porcelain': git_status.splitlines() if git_status
            else [],
            'files': code_files,
        },
        'scripts': {
            'generator': {
                'path': relpath(generator_path),
                'sha256': sha256_file(generator_path),
            },
            'legacy_audit': {
                'path': LEGACY_AUDIT_REL,
                'sha256': hash_if_exists(legacy_audit_path),
                'role': 'referencia metodologica historica; no usado para '
                        'producir estas metricas',
            },
            'freeze_manifest': {
                'path': FREEZE_MANIFEST_REL,
                'sha256': hash_if_exists(freeze_manifest_path),
                'role': 'manifiesto de la evaluacion temporal congelada',
            },
        },
        'reconstruction_check': {
            'path': relpath(reconstruction_path),
            'sha256': sha256_file(reconstruction_path),
            'all_checks_pass': reconstruction['all_checks_pass'],
            'checks': checks,
        },
        'artifacts': artifacts,
        'temporal_evaluation': {
            'executed': False,
            'new_hands_in_training': False,
            'new_hands_range': 'H_1375-H_1458',
            'authorization_required': True,
            'note': ('No se ejecuto la evaluacion temporal. Las 84 manos '
                     'nuevas y cualquier mano futura quedan fuera de '
                     'entrenamiento y seleccion.'),
        },
        'restrictions': {
            'live': False,
            'MULTIWAY_SOPORTADO': False,
            'existing_matrices_modified': False,
            'existing_data_modified': False,
            'commits_or_push': False,
            'pending_changes_preserved': True,
            'additional_model_tuning': False,
        },
    }
    manifest_path = os.path.join(outdir, 'manifest.json')
    write_json(manifest_path, manifest)
    manifest_sha = sha256_file(manifest_path)
    manifest_sha_path = os.path.join(outdir, 'manifest.sha256')
    with open(manifest_sha_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(manifest_sha + '\n')

    # ------------------------------------------------------------------
    # 9. Informe legible
    # ------------------------------------------------------------------
    m = metrics
    pd_prior = m['paired_diff_prior_minus_posterior']
    pd_base = m['paired_diff_baseline_minus_posterior']
    ci_includes_zero = (pd_prior['ci95'][0] <= 0.0
                        <= pd_prior['ci95'][1])
    street_rows = []
    for street in ('flop', 'turn', 'river'):
        s = m['by_street'].get(street)
        if s is None:
            continue
        street_rows.append(
            '| {st} | {n} | {pp:.6f} | {po:.6f} | {lp:.4f} | {lo:.4f} | '
            '{imp:+.4f} |'.format(
                st=street, n=s['n'],
                pp=s['mean_p_real_prior'],
                po=s['mean_p_real_posterior'],
                lp=s['mean_logloss_prior'],
                lo=s['mean_logloss_posterior'],
                imp=s['mean_paired_diff_prior_minus_posterior']))

    report = f'''# Nueva referencia reproducible - PostflopRangeModel

**Etiqueta:** `{LABEL}`

**Fecha UTC:** {created_at}

**Ventana de datos:** `{WINDOW_START}`-`{WINDOW_END}` (877 manos fiables).
No se cargaron `H_1375`-`H_1458` ni ninguna mano posterior en el
entrenamiento ni en el split.

## Split determinista

- Metodo: `sorted(set(hand_ids))` -> `random.Random({SPLIT_SEED}).shuffle()`
  -> primer `int(0.8*n)` como train.
- Total: {len(window_ids)} manos; train: {len(train_ids)}; test: {len(test_ids)}.
- Listas exactas: `train_ids.json`, `test_ids.json` (y `.txt`).
- SHA256 train IDs: `{split_obj['sha256_train_ids']}`
- SHA256 test IDs: `{split_obj['sha256_test_ids']}`

## Modelo y Oracle

- `alpha={ALPHA}`, `n_buckets={N_BUCKETS}`, perfiles PEZ/TIBURON.
- Modelo: `model.json` (`PostflopRangeModel.save()`).
- Oracle: `oracle.json` (sidecar serializado desde `build(train, labels)`).
- `PostflopRangeModel.load()` NO inyecta el Oracle. Para reconstruir el
  comportamiento completo hay que cargar `oracle.json` y hacer
  `model._oracle = Oracle(deserialize_oracle(data))`.
- El modelo persistido incluye `labels`, `opp`, `cnt` y `evidence`
  (incluido `cell_distinct_hands`).

## Metricas retrospectivas (test determinista)

Estas metricas son una **nueva referencia**. No son una reproduccion ni una
comparacion directa de las metricas historicas 7.0354/6.9545, cuyo modelo fue
declarado `NO_RECUPERABLE`.

| Metrica | Valor |
|---|---:|
| `n_eval` | {m['n_eval']} |
| `n_hands` | {m['n_hands']} |
| `n_zero_post` | {m['n_zero_post']} |
| P(mano real) prior | {m['mean_p_real_prior']:.6f} |
| P(mano real) posterior | {m['mean_p_real_posterior']:.6f} |
| P(mano real) baseline | {m['mean_p_real_baseline']:.6f} |
| Logloss prior | {m['mean_logloss_prior']:.4f} |
| Logloss posterior | {m['mean_logloss_posterior']:.4f} |
| Logloss baseline | {m['mean_logloss_baseline']:.4f} |
| Mejora prior - posterior | {m['improvement_logloss_prior_minus_posterior']:+.4f} |
| Mejora baseline - posterior | {m['improvement_logloss_baseline_minus_posterior']:+.4f} |
| Diferencia pareada media (prior - posterior) | {pd_prior['mean']:+.4f} |
| Diferencia pareada mediana (prior - posterior) | {pd_prior['median']:+.4f} |
| IC95 bootstrap por hand_id (prior - posterior) | [{pd_prior['ci95'][0]:+.4f}, {pd_prior['ci95'][1]:+.4f}] |
| Observaciones con mejora | {pd_prior['pct_obs_improved']:.2f}% |

Bootstrap: {BOOTSTRAP_REPLICATES} replicas, semilla {BOOTSTRAP_SEED}, unidad
`hand_id`, orden de manos fijado con `sorted()`, IC percentil 2.5/97.5.

### Por calle

| Calle | n | P(real) prior | P(real) posterior | Logloss prior | Logloss posterior | Mejora |
|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(street_rows)}

### Lectura estadistica

- La mejora descriptiva en logloss es {m['improvement_logloss_prior_minus_posterior']:+.4f}.
- El IC95 agrupado por `hand_id` es [{pd_prior['ci95'][0]:+.4f}, {pd_prior['ci95'][1]:+.4f}].
- {'El IC95 incluye 0: no hay evidencia suficiente al 95% en este test determinista.' if ci_includes_zero else 'El IC95 no incluye 0.'}
- No se afirma calidad estrategica ni equivalencia con el modelo historico.

## Reconstruccion

- `all_checks_pass`: `{reconstruction['all_checks_pass']}`.
- Modelo reconstruido desde `train_ids.json` + DB: tablas
  `{reconstruction['checks']['model_tables_match_rebuild_from_train_ids']}`,
  Oracle `{reconstruction['checks']['oracle_data_match_rebuild_from_train_ids']}`,
  `prob_vec` `{reconstruction['checks']['prob_vec_match_rebuild_from_train_ids']}`.
- Modelo cargado desde `model.json` + `oracle.json`: `prob_vec`
  `{reconstruction['checks']['prob_vec_match_loaded_model_plus_oracle']}`,
  metricas `{reconstruction['checks']['metrics_match_loaded_model_plus_oracle']}`.

## Hashes principales

- DB: `{data_hashes['hands_db']['sha256']}`
- Ventana 877: `{data_hashes['hands_db']['window_sha256']}`
- Train 701: `{data_hashes['hands_db']['train_window_sha256']}`
- Test 176: `{data_hashes['hands_db']['test_window_sha256']}`
- Matrices: `{data_hashes['preflop_matrices']['sha256']}`
- Modelo (`model.json`): `{model_file_sha}`
- Modelo contenido (sin meta): `{model_tables_sha}`
- Oracle (`oracle.json`): `{oracle_file_sha}`
- Oracle contenido: `{oracle_data_sha}`
- Metricas (`metrics.json`): `{sha256_file(metrics_path)}`
- Manifiesto (`manifest.json`): `{manifest_sha}`
- Manifiesto sidecar: `manifest.sha256`

## Entorno

- Python: {env_info['python_version']}
- NumPy: {env_info['numpy_version']}
- Plataforma: {env_info['platform']}
- `PYTHONHASHSEED`: `{env_info['PYTHONHASHSEED']}`
- `PYTHONDONTWRITEBYTECODE`: `{env_info['PYTHONDONTWRITEBYTECODE']}`
- Git HEAD: `{git_head}`; arbol sucio: `{bool(git_status)}`.

## Evaluacion temporal

**No ejecutada.** Las 84 manos `H_1375`-`H_1458` quedan fuera de
entrenamiento y seleccion. Cualquier mano nueva tambien quedara fuera. Se
requiere autorizacion explicita antes de ejecutar la evaluacion temporal.

## Restricciones respetadas

- Live no activado.
- `MULTIWAY_SOPORTADO=False`.
- No se modificaron matrices ni datos existentes.
- No se hicieron commits ni push.
- Cambios pendientes preservados.
- No se iniciaron ajustes adicionales del modelo.

## Artefactos

- `generar_referencia.py`: generador reproducible.
- `split.json`, `train_ids.json`, `test_ids.json`, `.txt`.
- `model.json`, `oracle.json`.
- `metrics.json`, `observations.json`.
- `reconstruction_check.json`.
- `manifest.json`, `manifest.sha256`, `HASHES.txt`.
- `INFORME_REPRODUCIBILIDAD.md` (este informe).
'''
    report_path = os.path.join(outdir, 'INFORME_REPRODUCIBILIDAD.md')
    with open(report_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(report)

    # HASHES.txt: incluye el manifiesto y el informe, que no pueden entrar en
    # el propio manifiesto sin circularidad.
    hashes_path = os.path.join(outdir, 'HASHES.txt')
    hash_lines = ['%s  %s' % (manifest_sha, 'manifest.json'),
                  '%s  %s' % (sha256_file(manifest_sha_path),
                              'manifest.sha256'),
                  '%s  %s' % (sha256_file(report_path),
                              'INFORME_REPRODUCIBILIDAD.md')]
    for name in artifact_names:
        p = os.path.join(outdir, name)
        if os.path.exists(p):
            hash_lines.append('%s  %s' % (sha256_file(p), name))
    with open(hashes_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(hash_lines) + '\n')

    print('Referencia generada en: %s' % outdir)
    print('  n_train=%d n_test=%d n_eval=%d n_hands=%d'
          % (len(train_ids), len(test_ids), m['n_eval'], m['n_hands']))
    print('  logloss prior=%.4f posterior=%.4f mejora=%+.4f'
          % (m['mean_logloss_prior'], m['mean_logloss_posterior'],
             m['improvement_logloss_prior_minus_posterior']))
    print('  IC95 pareado prior-posterior=[%+.4f, %+.4f]'
          % (pd_prior['ci95'][0], pd_prior['ci95'][1]))
    print('  reconstruccion all_checks_pass=%s'
          % reconstruction['all_checks_pass'])
    print('  manifest sha256=%s' % manifest_sha)

    if not reconstruction['all_checks_pass']:
        print('ERROR: fallaron checks de reconstruccion', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
