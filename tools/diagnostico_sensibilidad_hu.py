"""Diagnóstico de sensibilidad estratégica HU postflop (solo lectura/ejecución)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from motor.mw_state import interpret_mw_state
from motor.hu_mw_adapter import hu_state_to_mw_input
from motor.hu_range_contracts import EstimatedRange
from motor.evidence_response_provider import EvidenceResponseProvider
from motor.bet_sizing import fit_bet_sizing
from motor.mw_response_tree import ActionSpec, MWTreeLimits, evaluate_mw_action_tree
from motor.cards import card_id
from motor.learn import load_hands
from motor.observations import extract_hands
from motor.postflop_ranges import PostflopRangeModel
from motor.profile import Profiles
from motor.mw_ranges import N_COMBOS, COMBO0, COMBO1, ActionLikelihood


def _est_range(board, hero):
    weights = np.ones(N_COMBOS)
    hero_ids = set(card_id(c) for c in hero)
    board_ids = set(card_id(c) for c in board)
    for i in range(N_COMBOS):
        a, b = int(COMBO0[i]), int(COMBO1[i])
        if a in hero_ids or b in hero_ids or a in board_ids or b in board_ids or a == b:
            weights[i] = 0
    if weights.sum() <= 0:
        return None
    post = weights / weights.sum()
    return EstimatedRange(
        player='v1', street='flop', board=tuple(board),
        prior_key='uniform', prior_source='manual', coverage='alias',
        likelihood_model='none', unnormalized_weights=weights.copy(),
        posterior=post, reach=None, reach_role='none',
        n_obs=1, n_opp=1, n_eff=None, empty_status='usable',
        empty_reason=None)


def _run(board, hero, to_call, stack_hero=50.0, stack_rival=50.0,
         contrib_hero=20.0, contrib_rival=20.0, pot=None, profile='TIBURON',
         seed=7):
    if pot is None:
        pot = contrib_hero + contrib_rival
    est = _est_range(board, hero)
    hands = load_hands(reliable_only=True)
    model = PostflopRangeModel.from_hands(hands)
    likelihood_vec = model.prob_vec(profile, 'flop', 'none' if to_call == 0 else 'bet',
                                   board, 'b' if to_call == 0 else 'b')
    # facing for likelihood: 'none' if no prior bet, 'bet' if facing a bet
    # The rival's bet was made facing 'none' (first bet), regardless of hero's to_call.
    facing_ll = 'none'
    likelihood_vec = model.prob_vec(profile, 'flop', facing_ll, board, 'b')
    raw = {
        'hero_id': 'hero', 'street': 'flop', 'board': board, 'pot': pot,
        'players': [
            {'identity': 'hero', 'position': 'BTN', 'status': 'active',
             'hole_cards': hero, 'stack': stack_hero, 'contribution': contrib_hero},
            {'identity': 'v1', 'position': 'BB', 'status': 'active',
             'stack': stack_rival, 'contribution': contrib_rival},
        ],
        'actions': [] if to_call == 0 else [
            {'index': 0, 'player_id': 'v1', 'action': 'bet',
             'street': 'flop', 'amount': to_call, 'facing': None}],
        'sequence_complete': True,
        'decision': {'actor_id': 'hero', 'to_call': to_call,
                     'facing_action': None if to_call == 0 else
                     {'player_id': 'v1', 'action': 'bet', 'amount': to_call}},
    }
    state = interpret_mw_state(raw)
    if not state.ready:
        return {'status': 'not_ready', 'issues': state.issues}
    # Build range with likelihood if facing a bet
    from motor.mw_ranges import OpponentRangeState, update_range_for_action
    r = OpponentRangeState.from_estimated('v1', 'BB', est)
    ranges = {'v1': r}
    if to_call and to_call > 0:
        al = {0: ActionLikelihood(
            source='postflop_range_model', coverage='exact',
            weights=likelihood_vec, player_id='v1', action='bet',
            street='flop', position='BB', board=tuple(board),
            facing=None, amount=to_call, context_key='test')}
        from motor.mw_ranges import build_ranges_from_state
        try:
            ranges = build_ranges_from_state(state, {'v1': est}, al)
        except Exception as e:
            ranges = None
    if ranges is None:
        return {'status': 'range_failed'}
    from motor.mw_response_tree import MWTreeInput
    mi = MWTreeInput(
        state=state, ranges=ranges,
        street_bets={'hero': 0.0, 'v1': to_call},
        action_order=('v1',), pending_opponents=(),
        min_bet=5.0, min_raise=5.0,
        action_order_source='observed', pending_source='observed',
        response_sizes={}, hero_future_sizes={},
        profiles={}, action_space_complete=False,
        action_space_scope=None)
    profs = Profiles.from_hands(load_hands(reliable_only=True))
    labels = {name: p.label for name, p in profs.profiles.items()}
    dists = fit_bet_sizing(extract_hands(load_hands(reliable_only=True)),
                           profile_map=labels)
    provider = EvidenceResponseProvider(
        model=model, profile_map={'v1': profile}, sizing_dists=dists,
        min_support=1)
    import motor.mw_response_tree as mw_tree
    from unittest.mock import patch
    # monkeypatch equity to a fixed value for determinism
    def fake_eq(*a, **k):
        return __import__('types').SimpleNamespace(
            equity=0.45, exact=True, standard_error=0.0,
            limitations=(), model='synthetic_exact',
            opponents=('v1',))
    mw_tree.calculate_multiway_equity = fake_eq
    mw_tree.equity_to_showdown = lambda *a, **k: __import__('types').SimpleNamespace(
        value=0.45, method='river_exact', uncertainty_reason=None)
    result = evaluate_mw_action_tree(
        mi, (ActionSpec('fold', 0.0), ActionSpec('call', to_call) if to_call > 0 else ActionSpec('check', 0.0)),
        provider, limits=MWTreeLimits(max_nodes=200, max_branches_per_node=64,
                                     timeout_seconds=30.0))
    actions = [(a.action.action, a.action.amount, a.ev, a.status, a.reason)
               for a in result.actions]
    return {'status': result.status, 'actions': actions, 'nodes': result.nodes}


def main():
    print('=== MATRIZ DE SENSIBILIDAD HU POSTFLOP ===')
    base = dict(board=['2c', '7d', 'Jh'], hero=['As', 'Ad'], to_call=0.0)
    scenarios = [
        ('base_check', {**base}),
        ('bet_small', {**base, 'to_call': 3.0}),
        ('bet_medium', {**base, 'to_call': 5.0}),
        ('bet_large', {**base, 'to_call': 15.0}),
        ('weak_hand', {'board': ['2c', '7d', 'Jh'], 'hero': ['7c', '6c'], 'to_call': 5.0}),
        ('strong_hand', {'board': ['2c', '7d', 'Jh'], 'hero': ['Ah', 'Kh'], 'to_call': 5.0}),
        ('monotone_board', {'board': ['5h', '9h', 'Kh'], 'hero': ['As', 'Ad'], 'to_call': 5.0}),
        ('paired_board', {'board': ['Kc', 'Kd', '2h'], 'hero': ['As', 'Ad'], 'to_call': 5.0}),
    ]
    for name, params in scenarios:
        r = _run(**params)
        print(f"\n{name}:")
        print(f"  status={r.get('status')} nodes={r.get('nodes')}")
        for a in r.get('actions', []):
            print(f"    {a[0]} {a[1]}: ev={a[2]} status={a[3]} reason={a[4]}")
    print()
    print('Conclusiones:')
    print('- Todos los escenarios resultan incomplete (sizing space + inferred order/pending).')
    print('- El EV no se calcula completamente por falta de distribución de tamaños.')
    print('- La equity se fija en 0.45 (monkeypatch) para demostrar el pipeline.')
    print('- Sin tamaños respaldados, no se puede comparar fold/call/raise en un mismo escenario.')


if __name__ == '__main__':
    main()
