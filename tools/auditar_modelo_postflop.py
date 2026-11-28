"""Auditoría empírica del modelo postflop de rangos/respuestas.

No modifica datos ni artefactos. Solo lectura.
"""
import json
import os
import random
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from motor.learn import load_hands
from motor.postflop_ranges import PostflopRangeModel
from motor.observations import extract_hands
from motor.cards import card_id
from motor.profile import Profiles

ACTIONS = ('f', 'x', 'c', 'b', 'r')


def audit_likelihood_trace(model, board, combo_a, combo_b):
    """Trace combo -> strength -> bucket -> stats -> action prob."""
    from motor.postflop_ranges import _strength_buckets
    scores, buckets = _strength_buckets(
        [card_id(c) for c in board], model.n_buckets)
    ia = int(np.where((model._combo_index(combo_a[0], combo_a[1]) if hasattr(model, '_combo_index') else 0) == 0)[0][0]) if False else None
    # combo index via COMBO arrays
    from motor.ranges import COMBO0, COMBO1
    def combo_idx(cards):
        a, b = sorted(card_id(c) for c in cards)
        return int(np.flatnonzero((COMBO0 == a) & (COMBO1 == b))[0])
    ia = combo_idx(combo_a)
    ib = combo_idx(combo_b)
    ba = int(buckets[ia]); bb = int(buckets[ib])
    out = {
        'board': board,
        'combo_a': combo_a, 'bucket_a': ba,
        'combo_b': combo_b, 'bucket_b': bb,
        'same_bucket': ba == bb,
    }
    for action in ACTIONS:
        pa = model.p_action('TIBURON', 'flop', 'bet', ba, action)
        pb = model.p_action('TIBURON', 'flop', 'bet', bb, action)
        out[f'p_{action}_a'] = pa
        out[f'p_{action}_b'] = pb
    return out


def bet_sizing_inventory(hands):
    obs = extract_hands(hands)
    sizes = defaultdict(list)
    for o in obs:
        if o.street not in ('flop', 'turn', 'river'):
            continue
        if o.action not in ('b', 'r'):
            continue
        if o.amount is None or not o.pot_before:
            continue
        sizes[(o.street, o.action)].append(
            (o.amount, o.pot_before, o.sizing or o.amount / o.pot_before))
    out = {}
    for key, vals in sizes.items():
        rels = [v[2] for v in vals]
        out[key] = {
            'n': len(vals),
            'abs_min': round(min(v[0] for v in vals), 3),
            'abs_max': round(max(v[0] for v in vals), 3),
            'rel_min': round(min(rels), 3),
            'rel_max': round(max(rels), 3),
            'rel_mean': round(sum(rels) / len(rels), 3),
        }
    return out


def predictive_eval(hands, train_frac=0.8, seed=42):
    rng = random.Random(seed)
    ids = [h.get('hand_id') for h in hands]
    unique = list(set(ids))
    rng.shuffle(unique)
    cut = int(len(unique) * train_frac)
    train_ids = set(unique[:cut])
    train = [h for h in hands if h.get('hand_id') in train_ids]
    test = [h for h in hands if h.get('hand_id') not in train_ids]
    model = PostflopRangeModel.from_hands(train)
    try:
        profs = Profiles.from_hands(train)
        labels = {name: p.label for name, p in profs.profiles.items()}
    except Exception:
        labels = model.labels
    train_obs = extract_hands(train)
    postflop_train = [o for o in train_obs
                      if o.street in ('flop', 'turn', 'river')]
    action_counts = Counter(o.action for o in postflop_train)
    total = sum(action_counts.values())
    pop_freq = {a: action_counts.get(a, 0) / total for a in ACTIONS}

    obs = extract_hands(test)
    postflop_obs = [o for o in obs if o.street in ('flop', 'turn', 'river')]
    results = defaultdict(lambda: {'n': 0, 'logloss': 0.0, 'brier': 0.0,
                                  'correct': 0})
    evaluated = []
    skip_reasons = Counter()
    n_eval = 0
    for o in postflop_obs:
        profile = model.labels.get(o.player) or labels.get(o.player)
        if profile is None:
            skip_reasons['no_profile'] += 1
            continue
        board = [c for c in o.board.split(',') if c.strip()] if o.board else []
        if len(board) not in (3, 4, 5):
            skip_reasons['invalid_board'] += 1
            continue
        facing = o.facing if o.facing in ('none', 'bet', 'cbet', 'barrel',
                                          'raise', 'donk') else 'bet'
        act_map = {'f': 'f', 'x': 'x', 'c': 'c', 'b': 'b', 'r': 'r'}
        a = act_map.get(o.action)
        if a is None:
            skip_reasons['unknown_action'] += 1
            continue
        try:
            scores, buckets = model._board_buckets(
                np.asarray([card_id(c) for c in board], dtype=np.intp))
        except Exception:
            skip_reasons['bucket_error'] += 1
            continue
        if not o.hand_known or not o.cards:
            skip_reasons['no_hand_known'] += 1
            continue
        try:
            cards = [o.cards[i:i + 2] for i in range(0, len(o.cards), 2)]
            if len(cards) != 2:
                raise ValueError('bad cards')
            combo = tuple(sorted(card_id(c) for c in cards))
            from motor.ranges import COMBO0, COMBO1
            idx = int(np.flatnonzero(
                (COMBO0 == combo[0]) & (COMBO1 == combo[1]))[0])
            bucket = int(buckets[idx])
        except Exception:
            skip_reasons['combo_error'] += 1
            continue
        p = model.p_action(profile, o.street, facing, bucket, a)
        p = min(max(p, 1e-12), 1 - 1e-12)
        ll_model = -np.log(p)
        ps = [model.p_action(profile, o.street, facing, bucket, act)
              for act in ACTIONS]
        s = sum(ps)
        if s <= 0:
            skip_reasons['zero_prob'] += 1
            continue
        ps = [x / s for x in ps]
        obs_idx = ACTIONS.index(a)
        brier_model = sum(((1 if i == obs_idx else 0) - ps[i]) ** 2
                          for i in range(len(ACTIONS)))
        p_base = max(pop_freq.get(a, 1e-12), 1e-12)
        ll_base = -np.log(p_base)
        ps_base = [pop_freq.get(act, 1e-12) for act in ACTIONS]
        sb = sum(ps_base)
        ps_base = [x / sb for x in ps_base]
        brier_base = sum(((1 if i == obs_idx else 0) - ps_base[i]) ** 2
                         for i in range(len(ACTIONS)))
        key = (o.street, profile, facing, o.action)
        r = results[key]
        r['n'] += 1
        r['logloss'] += ll_model
        r['brier'] += brier_model
        r['correct'] += 1 if ps[obs_idx] == max(ps) else 0
        n_eval += 1
        evaluated.append({
            'hand_id': o.hand_id,
            'll_model': float(ll_model),
            'll_base': float(ll_base),
            'brier_model': float(brier_model),
            'brier_base': float(brier_base),
            'profile': profile,
            'street': o.street,
            'facing': facing,
            'action': a,
        })
    agg = {'n_eval': n_eval, 'by_key': {}, 'skip_reasons': dict(skip_reasons)}
    for key, r in results.items():
        if r['n'] == 0:
            continue
        agg['by_key'][str(key)] = {
            'n': r['n'],
            'logloss': round(r['logloss'] / r['n'], 4),
            'brier': round(r['brier'] / r['n'], 4),
            'accuracy': round(r['correct'] / r['n'], 4),
        }
    if evaluated:
        ll_m = np.array([e['ll_model'] for e in evaluated])
        ll_b = np.array([e['ll_base'] for e in evaluated])
        diff = ll_b - ll_m
        hands_u = list(set(e['hand_id'] for e in evaluated))
        hand_to_idx = {h: [i for i, e in enumerate(evaluated)
                           if e['hand_id'] == h] for h in hands_u}
        rngb = np.random.default_rng(42)
        boot = []
        for _ in range(1000):
            sampled = rngb.choice(hands_u, size=len(hands_u), replace=True)
            idx = []
            for h in sampled:
                idx.extend(hand_to_idx[h])
            if not idx:
                continue
            boot.append(float(np.mean(diff[idx])))
        boot = np.array(boot)
        agg['paired'] = {
            'n_obs': len(evaluated),
            'n_hands': len(hands_u),
            'model_logloss': round(float(np.mean(ll_m)), 4),
            'baseline_logloss': round(float(np.mean(ll_b)), 4),
            'model_brier': round(float(np.mean(
                [e['brier_model'] for e in evaluated])), 4),
            'baseline_brier': round(float(np.mean(
                [e['brier_base'] for e in evaluated])), 4),
            'mean_diff_logloss': round(float(np.mean(diff)), 4),
            'ci95_low': round(float(np.percentile(boot, 2.5)), 4),
            'ci95_high': round(float(np.percentile(boot, 97.5)), 4),
        }
    agg['evaluated'] = evaluated
    agg['skip_reasons'] = dict(skip_reasons)

    # Marginal prediction (no known cards): integrate over uniform range.
    marginal = {'n': 0, 'logloss': 0.0, 'brier': 0.0, 'correct': 0}
    for o in postflop_obs:
        profile = model.labels.get(o.player) or labels.get(o.player)
        if profile is None:
            continue
        board = [c for c in o.board.split(',') if c.strip()] if o.board else []
        if len(board) not in (3, 4, 5):
            continue
        facing = o.facing if o.facing in ('none', 'bet', 'cbet', 'barrel',
                                          'raise', 'donk') else 'bet'
        a = act_map.get(o.action) if 'act_map' in dir() else None
        if a is None:
            act_map = {'f': 'f', 'x': 'x', 'c': 'c', 'b': 'b', 'r': 'r'}
            a = act_map.get(o.action)
        if a is None:
            continue
        try:
            scores, buckets = model._board_buckets(
                np.asarray([card_id(c) for c in board], dtype=np.intp))
        except Exception:
            continue
        # uniform reach over legal combos
        legal_mask = buckets >= 0
        reach = np.ones(len(buckets), dtype=np.float64)
        # zero out illegal (bucket 0 but combo illegal) — buckets for illegal are 0
        # We use legal_hands to be safe
        from motor.hand_evaluator import legal_hands
        known_mask = 0
        for c in board:
            known_mask |= 1 << card_id(c)
        legal_ids = legal_hands(known_mask)
        reach = np.zeros(len(buckets))
        reach[legal_ids] = 1.0
        if reach.sum() <= 0:
            continue
        reach /= reach.sum()
        # P(action | situation) = sum_h reach[h] * p_action(bucket(h), action)
        ps = []
        for act in ACTIONS:
            vec = np.array([model.p_action(profile, o.street, facing,
                                          int(buckets[h]), act)
                           for h in range(len(buckets))])
            ps.append(float(np.dot(reach, vec)))
        s = sum(ps)
        if s <= 0:
            continue
        ps = [x / s for x in ps]
        obs_idx = ACTIONS.index(a) if a in ACTIONS else -1
        if obs_idx < 0:
            continue
        p = max(ps[obs_idx], 1e-12)
        ll = -np.log(p)
        brier = sum(((1 if i == obs_idx else 0) - ps[i]) ** 2
                    for i in range(len(ACTIONS)))
        marginal['n'] += 1
        marginal['logloss'] += ll
        marginal['brier'] += brier
        marginal['correct'] += 1 if ps[obs_idx] == max(ps) else 0
        marginal.setdefault('obs', []).append({
            'hand_id': o.hand_id, 'll_model': float(ll),
            'll_base': float(ll_base)})
        # baseline for same observation
        p_base = max(pop_freq.get(a, 1e-12), 1e-12)
        ll_base = -np.log(p_base)
        ps_base = [pop_freq.get(act, 1e-12) for act in ACTIONS]
        sb = sum(ps_base)
        ps_base = [x / sb for x in ps_base]
        brier_base = sum(((1 if i == obs_idx else 0) - ps_base[i]) ** 2
                         for i in range(len(ACTIONS)))
        marginal.setdefault('ll_base_sum', 0.0)
        marginal.setdefault('brier_base_sum', 0.0)
        marginal.setdefault('hand_ids', [])
        marginal['ll_base_sum'] += ll_base
        marginal['brier_base_sum'] += brier_base
        marginal['hand_ids'].append(o.hand_id)
    if marginal['n'] > 0:
        obs_list = marginal['obs']
        ll_m = np.array([e['ll_model'] for e in obs_list])
        ll_b = np.array([e['ll_base'] for e in obs_list])
        diff = ll_b - ll_m
        hands_u = list(set(e['hand_id'] for e in obs_list))
        hand_to_idx = {h: [i for i, e in enumerate(obs_list)
                           if e['hand_id'] == h] for h in hands_u}
        rngb = np.random.default_rng(42)
        boot = []
        for _ in range(1000):
            sampled = rngb.choice(hands_u, size=len(hands_u), replace=True)
            idx = []
            for h in sampled:
                idx.extend(hand_to_idx[h])
            if not idx:
                continue
            boot.append(float(np.mean(diff[idx])))
        boot = np.array(boot)
        agg['marginal'] = {
            'n': marginal['n'],
            'logloss': round(float(np.mean(ll_m)), 4),
            'brier': round(marginal['brier'] / marginal['n'], 4),
            'accuracy': round(marginal['correct'] / marginal['n'], 4),
            'baseline_logloss': round(float(np.mean(ll_b)), 4),
            'baseline_brier': round(marginal['brier_base_sum'] / marginal['n'], 4),
            'n_hands': len(hands_u),
            'mean_diff_logloss': round(float(np.mean(diff)), 4),
            'ci95_low': round(float(np.percentile(boot, 2.5)), 4),
            'ci95_high': round(float(np.percentile(boot, 97.5)), 4),
        }
    return agg, train, test


def profile_comparison(model):
    out = {}
    for profile in ('PEZ', 'TIBURON'):
        for street in ('flop', 'turn', 'river'):
            for facing in ('none', 'bet'):
                # bucket 2 (middle)
                vals = {a: round(model.p_action(profile, street, facing, 2, a), 4)
                        for a in ACTIONS}
                out[(profile, street, facing)] = vals
    return out


def main():
    hands = load_hands(reliable_only=True)
    print('hands', len(hands))
    model = PostflopRangeModel.from_hands(hands)
    print('model built; opp keys', len(model.opp))
    print('facings', sorted({k[2] for k in model.opp}))
    print('streets', sorted({k[1] for k in model.opp}))

    # likelihood trace
    board = ['Qh', '7s', '2c']
    trace = audit_likelihood_trace(model, board, ['As', 'Ad'], ['7h', '6h'])
    print('\n=== LIKELIHOOD TRACE ===')
    print(json.dumps(trace, indent=2, default=str))

    # bet sizing inventory
    inv = bet_sizing_inventory(hands)
    print('\n=== BET SIZING INVENTORY ===')
    for k in sorted(inv):
        print(k, inv[k])

    # predictive eval
    agg, train, test = predictive_eval(hands)
    print('\n=== PREDICTIVE EVAL ===')
    print('train hands', len(train), 'test hands', len(test))
    print('n_eval', agg['n_eval'])
    # top 10 by n
    items = sorted(agg['by_key'].items(), key=lambda kv: -kv[1]['n'])
    for key, v in items[:15]:
        print(key, v)
    print('skip_reasons', agg.get('skip_reasons'))
    if 'paired' in agg:
        print('\n=== PAIRED COMPARISON (same observations) ===')
        print(__import__('json').dumps(agg['paired'], indent=2))
    if 'marginal' in agg:
        print('\n=== MARGINAL PREDICTION (no known cards) ===')
        print(__import__('json').dumps(agg['marginal'], indent=2))

    # profile comparison
    pc = profile_comparison(model)
    print('\n=== PROFILE COMPARISON (bucket 2) ===')
    for k in sorted(pc):
        print(k, pc[k])

    # matrix
    print('\n=== MATRIZ DE CAPACIDADES ===')
    matrix = {
        'check': {'prob': 'si', 'likelihood': 'si (bucket)', 'sizing': 'n/a',
                  'support': 'variable', 'ev': 'si', 'abstention': 'soporte<min'},
        'bet': {'prob': 'si', 'likelihood': 'si (bucket)', 'sizing': 'parcial',
                'support': 'variable', 'ev': 'parcial', 'abstention': 'sin tamaños'},
        'call': {'prob': 'si', 'likelihood': 'si (bucket)', 'sizing': 'n/a',
                 'support': 'variable', 'ev': 'si', 'abstention': 'soporte<min'},
        'raise': {'prob': 'si', 'likelihood': 'si (bucket)', 'sizing': 'parcial',
                  'support': 'variable', 'ev': 'parcial', 'abstention': 'sin tamaños'},
        'fold': {'prob': 'si', 'likelihood': 'si (bucket)', 'sizing': 'n/a',
                 'support': 'variable', 'ev': 'si', 'abstention': 'soporte<min'},
        'all_in': {'prob': 'no independiente', 'likelihood': 'no',
                   'sizing': 'no', 'support': 'n/a', 'ev': 'no',
                   'abstention': 'sin modelo independiente'},
    }
    print(json.dumps(matrix, indent=2, ensure_ascii=False))

    # Baseline comparison
    print('\\n=== BASELINE vs PERFILES ===')
    # Population action frequency from training hands
    train_obs = extract_hands(train)
    postflop_train = [o for o in train_obs
                      if o.street in ('flop', 'turn', 'river') and o.hand_known]
    action_counts = Counter(o.action for o in postflop_train)
    total = sum(action_counts.values())
    pop_freq = {a: action_counts.get(a, 0) / total for a in ACTIONS}
    print('population freq', {a: round(pop_freq[a], 4) for a in ACTIONS})
    print('n train postflop obs', total)
    # Evaluate baseline on test
    test_obs = extract_hands(test)
    postflop_test = [o for o in test_obs
                     if o.street in ('flop', 'turn', 'river') and o.hand_known]
    baseline_ll = 0.0; baseline_n = 0
    for o in postflop_test:
        a = o.action
        if a not in ACTIONS:
            continue
        p = max(pop_freq.get(a, 1e-12), 1e-12)
        baseline_ll += -np.log(p)
        baseline_n += 1
    if baseline_n > 0:
        print('baseline logloss', round(baseline_ll / baseline_n, 4),
              'n=', baseline_n)
    # Model logloss from predictive eval
    if agg['n_eval'] > 0:
        model_ll = sum(v['logloss'] * v['n'] for v in agg['by_key'].values())
        model_n = sum(v['n'] for v in agg['by_key'].values())
        print('model logloss', round(model_ll / model_n, 4), 'n=', model_n)


if __name__ == '__main__':
    main()
