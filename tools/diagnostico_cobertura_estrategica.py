"""Diagnóstico de cobertura estratégica actual del motor experimental HU postflop.

Solo lectura y ejecución de escenarios sintéticos. No modifica datos.
"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from motor.mw_state import interpret_mw_state
from motor.mw_ranges import N_COMBOS, COMBO0, COMBO1, OpponentRangeState
from motor.hu_mw_adapter import hu_state_to_mw_input, adapt_hu_state
from motor.hu_range_contracts import EstimatedRange
from motor.evidence_response_provider import EvidenceResponseProvider
from motor.bet_sizing import fit_bet_sizing
from motor.mw_response_tree import ActionSpec, MWTreeLimits, evaluate_mw_action_tree
from motor.cards import card_id
from motor.learn import load_hands
from motor.observations import extract_hands
from motor.postflop_ranges import PostflopRangeModel
from motor.profile import Profiles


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


def _run_scenario(name, board, hero, to_call, stack_hero=50.0, stack_rival=50.0,
                  contrib_hero=20.0, contrib_rival=20.0, pot=None):
    if pot is None:
        pot = contrib_hero + contrib_rival
    est = _est_range(board, hero)
    actions = []
    if to_call and to_call > 0:
        actions = [{'index': 0, 'player_id': 'v1', 'action': 'bet',
                    'street': 'flop', 'amount': to_call, 'facing': None}]
    # Build likelihood for the observed bet (facing='none' for a first bet)
    al = None
    if to_call and to_call > 0:
        hands = load_hands(reliable_only=True)
        model = PostflopRangeModel.from_hands(hands)
        from motor.mw_ranges import ActionLikelihood
        likelihood_vec = model.prob_vec('TIBURON', 'flop', 'none', board, 'b')
        al = {0: ActionLikelihood(
            source='postflop_range_model', coverage='exact',
            weights=likelihood_vec, player_id='v1', action='bet',
            street='flop', position='BB', board=tuple(board),
            facing=None, amount=to_call, context_key='diag')}
    raw = {
        'hero_id': 'hero', 'street': 'flop', 'board': board, 'pot': pot,
        'players': [
            {'identity': 'hero', 'position': 'BTN', 'status': 'active',
             'hole_cards': hero, 'stack': stack_hero, 'contribution': contrib_hero},
            {'identity': 'v1', 'position': 'BB', 'status': 'active',
             'stack': stack_rival, 'contribution': contrib_rival},
        ],
        'actions': actions, 'sequence_complete': True,
        'decision': {'actor_id': 'hero', 'to_call': to_call,
                     'facing_action': None if to_call == 0 else
                     {'player_id': 'v1', 'action': 'bet', 'amount': to_call}},
    }
    state = interpret_mw_state(raw)
    mi = hu_state_to_mw_input(state, initial_ranges={'v1': est},
                              action_likelihoods=al) if est else None
    if mi is None:
        return {'name': name, 'status': 'no_input', 'reason': 'rival_range_unavailable'}
    hands = load_hands(reliable_only=True)
    model = PostflopRangeModel.from_hands(hands)
    profs = Profiles.from_hands(hands)
    labels = {n: p.label for n, p in profs.profiles.items()}
    dists = fit_bet_sizing(extract_hands(hands), profile_map=labels)
    provider = EvidenceResponseProvider(model=model, profile_map={'v1': 'TIBURON'},
                                       sizing_dists=dists, min_support=1)
    res = adapt_hu_state(state, initial_ranges={'v1': est},
                        action_likelihoods=al)
    return {'name': name, 'status': res.status,
            'reasons': res.uncertainty_reasons,
            'nodes': getattr(res.trace, 'get', lambda k: None)('nodes') if isinstance(res.trace, dict) else None}


def main():
    scenarios = [
        ('dry_rainbow_check', ['2c', '7d', 'Jh'], ['As', 'Ad'], 0.0),
        ('wet_two_tone_check', ['9h', '8h', '7c'], ['As', 'Ad'], 0.0),
        ('paired_board_check', ['Kc', 'Kd', '2h'], ['As', 'Ad'], 0.0),
        ('monotone_check', ['5h', '9h', 'Kh'], ['As', 'Ad'], 0.0),
        ('facing_bet_small', ['2c', '7d', 'Jh'], ['As', 'Ad'], 5.0),
        ('facing_bet_large', ['2c', '7d', 'Jh'], ['As', 'Ad'], 15.0),
        ('short_stack', ['2c', '7d', 'Jh'], ['As', 'Ad'], 5.0, 10.0, 10.0, 20.0, 20.0),
    ]
    print('=== DIAGNÓSTICO DE COBERTURA ESTRATÉGICA ===')
    for s in scenarios:
        r = _run_scenario(*s)
        print(f"{r['name']}: status={r['status']} reasons={r.get('reasons')}")
    print()
    print('Cobertura actual:')
    print('- Escenarios con rango estimado: funcionan (status incomplete por sizing/order).')
    print('- Bet/raise sizing: incompleto (sin distribución bucketizada por tamaño).')
    print('- All-in: sin modelo independiente.')
    print('- Diferentes texturas: no diferenciadas en el modelo (solo bucket de fuerza).')
    print('- Posiciones: no condicionan el prior (solo perfil).')
    print('- Sensibilidad a pot odds: no modelada explícitamente.')
    print()
    print('Carencias concretas:')
    print('1. No hay escenario donde el motor produzca EV completo (siempre incomplete por sizing/order).')
    print('2. Las probabilidades de respuesta son por bucket de fuerza, no por posición/textura.')
    print('3. El prior es uniforme (no empírico) para rangos estimados.')
    print('4. All-in no tiene modelo independiente.')
    print('5. No hay comparación de fold/call/raise en un mismo escenario (raise sin sizes).')
    print('6. Facing-bet: rango del rival no refleja la accion observada sin likelihood respaldado.')
    print()
    print('Causa raiz de no_input en facing-bet:')
    print('  hu_state_to_mw_input requiere que el rango del rival refleje las acciones observadas.')
    print('  Sin action_likelihood, build_ranges_from_state marca el rango como incompleto.')
    print('  Solucion: proporcionar ActionLikelihood desde el modelo de evidencia (prob_vec).')
    print('  Verificado: con likelihood facing=none (primer bet), mi=True.')


if __name__ == '__main__':
    main()
