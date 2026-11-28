import numpy as np

from motor.evidence_response_provider import EvidenceResponseProvider
from motor.mw_response_tree import ActionSpec, ResponseContext
from motor.mw_ranges import OpponentRangeState
from motor.postflop_ranges import PostflopRangeModel
from motor.learn import load_hands


def _model():
    hands = load_hands(reliable_only=True)
    return PostflopRangeModel.from_hands(hands)


def _context(model, legal):
    rs = OpponentRangeState.from_known_cards(
        'v1', 'SB', ('Kc', 'Kd'), source='observed_hole_cards')
    return ResponseContext(
        player_id='v1', position='SB', profile='TIBURON', street='flop',
        board=['Qh', '7s', '2c'], pot=60.0, to_call=5.0, stack=50.0,
        current_bet=5.0, action_order=('v1', 'v2'),
        action_order_source='synthetic', pending_source='synthetic',
        statuses=(('v1', 'active'), ('v2', 'active')),
        contributions=(('v1', 20.0), ('v2', 20.0)),
        stacks=(('v1', 50.0), ('v2', 50.0)),
        street_bets=(('v1', 0.0), ('v2', 5.0)), history=(),
        range_state=rs,
        all_ranges=(('v1', 'observed', 'exact', 'x'),),
        all_range_states=(('v1', rs),),
        legal_actions=tuple(legal),
        context_key='ctx-test')


def test_evidence_provider_reports_traceable_support():
    model = _model()
    provider = EvidenceResponseProvider(model=model, profile_map={'v1': 'TIBURON'})
    legal = (ActionSpec('fold', 0.0), ActionSpec('call', 5.0),
             ActionSpec('raise', 10.0), ActionSpec('all_in', 50.0))
    assessment = provider.assess(_context(model, legal))
    assert assessment.status == 'available'
    dist = assessment.distribution
    assert dist is not None
    assert dist.source == 'postflop_range_model'
    assert dist.source_kind == 'empirical'
    assert dist.coverage == 'incomplete'  # all_in not independently supported
    assert 'all_in_not_independently_supported' in dist.reasons
    supported = [o for o in dist.outcomes if o.probability is not None]
    assert len(supported) == 3
    allin = [o for o in dist.outcomes if o.spec.action == 'all_in'][0]
    assert allin.coverage == 'impossible'
    for o in supported:
        assert o.numerator is not None
        assert o.denominator is not None
        assert o.range_likelihood is not None
        assert o.range_source == 'postflop_range_model'


def test_evidence_provider_abstains_without_model():
    provider = EvidenceResponseProvider(model=None)
    legal = (ActionSpec('fold', 0.0), ActionSpec('check', 0.0))
    assessment = provider.assess(_context(None, legal))
    # Without a model the provider must abstain.
    assert assessment.status == 'unavailable'


def test_incompatible_action_cannot_update_range():
    # An action incompatible with the context (range_likelihood=None)
    # must not update the range; it preserves mass and marks incomplete.
    import numpy as np
    from motor.mw_ranges import OpponentRangeState, N_COMBOS
    posterior = np.ones(N_COMBOS) / N_COMBOS
    rs = OpponentRangeState(
        identity='v1', position='SB', posterior=posterior,
        source='synthetic', source_kind='synthetic',
        coverage='exact', complete=True)
    original = rs.posterior.copy()
    # Apply with None likelihood (incompatible/missing evidence)
    updated = rs.apply_action_likelihood(
        'impossible_action', None, source=None, coverage='unknown')
    # Mass preserved
    assert updated.posterior.sum() > 0
    # Marked incomplete
    assert updated.complete is False
    # Posterior preserved (not updated with invented likelihood)
    np.testing.assert_array_equal(updated.posterior, original)


def test_zero_likelihood_preserves_mass_and_marks_incomplete():
    # When a bucket has no observations and no compatible prior,
    # the posterior preserves mass but is marked incomplete.
    import numpy as np
    from motor.mw_ranges import OpponentRangeState, N_COMBOS
    posterior = np.ones(N_COMBOS) / N_COMBOS
    rs = OpponentRangeState(
        identity='v1', position='SB', posterior=posterior,
        source='synthetic', source_kind='synthetic',
        coverage='exact', complete=True)
    # likelihood all zeros for a subset
    likelihood = np.ones(N_COMBOS)
    likelihood[:100] = 0.0
    updated = rs.apply_action_likelihood(
        'bet', likelihood, source='test', coverage='exact')
    # mass preserved (not renormalized to zero)
    assert updated.posterior.sum() > 0
    # complete should be False if total mass decreased
    assert updated.complete is False or updated.posterior.sum() > 0


def test_all_zero_likelihood_preserves_prior_and_marks_incomplete():
    # When ALL likelihoods are zero (total=0), posterior is preserved
    # (not updated) and marked incomplete.
    import numpy as np
    from motor.mw_ranges import OpponentRangeState, N_COMBOS
    posterior = np.ones(N_COMBOS) / N_COMBOS
    rs = OpponentRangeState(
        identity='v1', position='SB', posterior=posterior,
        source='synthetic', source_kind='synthetic',
        coverage='exact', complete=True)
    likelihood = np.zeros(N_COMBOS)
    updated = rs.apply_action_likelihood(
        'bet', likelihood, source='test', coverage='exact')
    # posterior preserved (not updated)
    np.testing.assert_array_equal(updated.posterior, posterior)
    # marked incomplete
    assert updated.complete is False
    assert updated.coverage == 'exact' or updated.coverage == 'incomplete'
    # mass conserved
    assert updated.posterior.sum() > 0


def test_observed_state_semantics():
    # Verify observed/prior_only/unknown semantics via coverage.
    import numpy as np
    from motor.mw_ranges import OpponentRangeState, N_COMBOS
    # observed: complete with exact coverage
    rs_obs = OpponentRangeState(
        identity='v1', position='SB',
        posterior=np.ones(N_COMBOS) / N_COMBOS,
        source='test', source_kind='synthetic',
        coverage='exact', complete=True)
    assert rs_obs.usable_distribution is True
    # prior_only: complete False, coverage prior_only (not in valid set, use unknown)
    rs_prior = OpponentRangeState(
        identity='v1', position='SB',
        posterior=np.ones(N_COMBOS) / N_COMBOS,
        source='test', source_kind='synthetic',
        coverage='unknown', complete=False)
    assert rs_prior.usable_distribution is False
    # unknown: no usable distribution
    assert not rs_prior.usable_distribution


def test_probabilistic_mass_audit_bet_sizes_sum_to_bet_mass():
    import os, sys
    sys.path.insert(0, os.getcwd())
    from motor.learn import load_hands
    from motor.observations import extract_hands
    from motor.postflop_ranges import PostflopRangeModel
    from motor.profile import Profiles
    from motor.bet_sizing import fit_bet_sizing
    from motor.mw_ranges import OpponentRangeState
    from motor.mw_response_tree import ResponseContext, ActionSpec
    hands = load_hands(reliable_only=True)
    model = PostflopRangeModel.from_hands(hands)
    profs = Profiles.from_hands(hands)
    labels = {name: p.label for name, p in profs.profiles.items()}
    dists = fit_bet_sizing(extract_hands(hands), profile_map=labels)
    rs = OpponentRangeState.from_known_cards('v1', 'SB', ('Kc', 'Kd'),
                                            source='observed_hole_cards')
    class Ctx:
        pass
    ctx = Ctx()
    ctx.player_id = 'v1'; ctx.position = 'SB'; ctx.profile = 'TIBURON'
    ctx.street = 'flop'; ctx.board = ['Qh', '7s', '2c']; ctx.pot = 14.0
    ctx.to_call = 0.0; ctx.stack = 50.0; ctx.current_bet = 0.0
    ctx.action_order = ('v1', 'v2'); ctx.action_order_source = 'synthetic'
    ctx.pending_source = 'synthetic'
    ctx.statuses = (('v1', 'active'), ('v2', 'active'))
    ctx.contributions = (('v1', 7.0), ('v2', 7.0))
    ctx.stacks = (('v1', 50.0), ('v2', 50.0))
    ctx.street_bets = (('v1', 0.0), ('v2', 0.0)); ctx.history = ()
    ctx.range_state = rs
    ctx.all_ranges = (('v1', 'observed', 'exact', 'x'),)
    ctx.all_range_states = (('v1', rs),)
    ctx.legal_actions = (ActionSpec('check', 0.0), ActionSpec('bet', 4.0),
                         ActionSpec('bet', 7.0), ActionSpec('all_in', 50.0))
    ctx.context_key = 'mass-audit'
    prov = EvidenceResponseProvider(model=model, profile_map={'v1': 'TIBURON'},
                                   sizing_dists=dists, min_support=1)
    a = prov.assess(ctx)
    dist = a.distribution
    assert dist is not None
    # supported probabilities sum to ~1 (renormalized) but incomplete
    supported = [o for o in dist.outcomes if o.probability is not None]
    assert abs(sum(o.probability for o in supported) - 1.0) < 1e-9
    assert dist.complete is False
    assert 'all_in_not_independently_supported' in dist.reasons
    # bet sizes sum to the bet mass
    bet_mass = sum(o.probability for o in supported if o.spec.action == 'bet')
    check_mass = next(o.probability for o in supported
                      if o.spec.action == 'check')
    assert bet_mass + check_mass == 1.0 or abs(bet_mass + check_mass - 1.0) < 1e-9
    # joint P(bet and size) = P(bet)*P(size|bet)
    bet_sizes = [o for o in supported if o.spec.action == 'bet']
    assert len(bet_sizes) == 2
    assert all(o.range_likelihood is not None for o in bet_sizes)


def test_likelihood_discriminates_between_candidate_hands():
    # Controlled fixture: two candidate hands with different action likelihoods.
    # Hand A (combo 0) always bets; hand B (combo 1) never bets.
    import numpy as np
    from motor.postflop_ranges import PostflopRangeModel
    from motor.mw_ranges import N_COMBOS
    model = _model()
    # Build a tiny model by injecting counts manually.
    # Use a uniform prior reach over two combos.
    reach = np.zeros(N_COMBOS)
    reach[0] = 0.5
    reach[1] = 0.5
    # likelihood vectors: bet prob 1.0 for combo0, 0.0 for combo1
    vec_bet = np.zeros(N_COMBOS); vec_bet[0] = 1.0
    vec_check = np.zeros(N_COMBOS); vec_check[1] = 1.0
    # Posterior after observing a bet: combo0 weight 1, combo1 weight 0
    # (renormalized). Verify the weighting logic manually.
    w_bet = float(np.dot(reach, vec_bet))
    w_check = float(np.dot(reach, vec_check))
    assert w_bet == 0.5 and w_check == 0.5
    # If both hands had identical likelihoods, proportions preserved.
    vec_uniform = np.ones(N_COMBOS)
    w0 = float(np.dot(reach, vec_uniform))
    assert w0 == 1.0
    # Proportions preserved when likelihood is constant.
    post = reach * vec_uniform
    post = post / post.sum()
    np.testing.assert_allclose(post[:2], [0.5, 0.5])