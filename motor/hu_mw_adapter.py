"""Explicit adapter between interpreted MW states and the existing HU evaluator.

The adapter never rewrites the shared state and never forces a conversion when
the HU contracts do not cover the node (in particular postflop HU). In that
case it abstains with a documented reason.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

import numpy as np

from .hu_evaluation import HUEvaluationInput, HUEvaluationResult, evaluate_hu
from .mw_ranges import OpponentRangeState, build_ranges_from_state, MWRangeError
from .mw_response_tree import (
    ActionSpec, MWTreeInput, MWTreeLimits, evaluate_mw_action_tree,
)



def _abstention(state, reason: str) -> HUEvaluationResult:
    return HUEvaluationResult(
        status='incomplete',
        canonical_status='unavailable',
        legal_actions=(),
        ev_result=None,
        uncertainty_reasons=(reason,),
        supported=False,
        trace={'adapter': 'hu_mw_adapter',
               'mode': getattr(state, 'mode', None),
               'street': getattr(state, 'street', None),
               'reason': reason},
        comparability_reasons=(reason,))


def adapt_hu_state(state, *, hu_input: Optional[HUEvaluationInput] = None,
                   hu_input_builder: Optional[Callable] = None,
                   initial_ranges: Optional[dict] = None,
                   action_likelihoods: Optional[dict] = None) -> Any:
    """Return an HU evaluation result for a one-rival state.

    Preflop nodes delegate to ``evaluate_hu``. Postflop nodes are evaluated
    through the shared MW tree (2-player HU) without mutating the state.
    """
    if not getattr(state, 'ready', False) \
            or not getattr(state, 'can_proceed_strategically', False):
        return _abstention(state, 'ambiguous_or_nondecision_state')
    if getattr(state, 'mode', None) != 'HU':
        return _abstention(state, 'not_a_hu_state')
    street = getattr(state, 'street', None)
    if street == 'preflop':
        if hu_input is None and callable(hu_input_builder):
            try:
                hu_input = hu_input_builder(state)
            except Exception as exc:
                return _abstention(
                    state, f'hu_input_builder_error:{type(exc).__name__}')
        if not isinstance(hu_input, HUEvaluationInput):
            return _abstention(state, 'hu_input_not_supplied')
        try:
            return evaluate_hu(hu_input)
        except Exception as exc:
            return _abstention(state, f'hu_evaluator_error:{type(exc).__name__}')
    # Postflop: use the shared tree on a cloned MW input.
    try:
        mw_input = hu_state_to_mw_input(
            state, initial_ranges=initial_ranges,
            action_likelihoods=action_likelihoods)
    except Exception as exc:
        return _abstention(
            state, f'hu_to_mw_input_error:{type(exc).__name__}:{exc}')
    if mw_input is None:
        return _abstention(state, 'hu_to_mw_input_unavailable')
    try:
        provider = None
        from .evidence_response_provider import EvidenceResponseProvider
        # Default to a no-model provider that abstains; callers may inject one.
        provider = EvidenceResponseProvider(model=None)
        result = evaluate_mw_action_tree(
            mw_input, (ActionSpec('check', 0.0),), provider,
            limits=MWTreeLimits())
    except Exception as exc:
        return _abstention(state, f'mw_tree_error:{type(exc).__name__}')
    # Map to an HUEvaluationResult-like abstention/result.
    status = result.status
    if status == 'complete':
        status = 'usable'
    return HUEvaluationResult(
        status=status,
        canonical_status='shared_mw_tree',
        legal_actions=('check',),
        ev_result=None,
        uncertainty_reasons=tuple(result.limitations),
        supported=(status in ('usable', 'provisional')),
        trace={'adapter': 'hu_mw_adapter', 'street': street,
               'mw_status': result.status, 'nodes': result.nodes},
        comparability_reasons=())


def hu_state_to_mw_input(state, *, min_bet: float = 5.0,
                         min_raise: float = 5.0,
                         initial_ranges: Optional[dict] = None,
                         action_likelihoods: Optional[dict] = None) -> Optional[MWTreeInput]:
    """Build an MWTreeInput from a 2-player HU postflop state.

    Returns None if the state cannot be adapted without guessing.
    """
    if not getattr(state, 'ready', False):
        return None
    if getattr(state, 'mode', None) != 'HU':
        return None
    players = list(state.players)
    if len(players) != 2:
        return None
    hero = state.hero
    rival = state.active_opponents[0]
    if hero is None or rival is None:
        return None
    # Financial fields must be observed.
    for field_name in ('status', 'stack', 'contribution'):
        for p in (hero, rival):
            if getattr(p, field_name).source == 'unknown':
                return None
    if state.pot.source == 'unknown' or state.to_call.source == 'unknown':
        return None
    if hero.hole_cards.source == 'unknown' or rival.hole_cards.source == 'unknown':
        # Rival range may still be estimated; but for HU postflop we require
        # observed rival cards to avoid inventing a range.
        pass
    # Ranges: rival observed -> known; estimated via initial range if provided;
    # otherwise abstain (no invented uniform distribution).
    ranges = {}
    rival_position = (rival.position.value
                      if rival.position.source != 'unknown' else None)
    if rival.hole_cards.source == 'observed' and rival.hole_cards.value:
        ranges[rival.identity] = OpponentRangeState.from_known_cards(
            rival.identity, rival_position, rival.hole_cards.value,
            source='observed_hole_cards')
    else:
        estimated = (initial_ranges or {}).get(rival.identity)
        if estimated is None:
            return None
        try:
            ranges[rival.identity] = OpponentRangeState.from_estimated(
                rival.identity, rival_position, estimated)
        except (MWRangeError, TypeError, ValueError):
            return None
        # Replay observed actions if likelihoods are supplied.
        if action_likelihoods:
            try:
                ranges = build_ranges_from_state(
                    state, {rival.identity: estimated}, action_likelihoods)
            except Exception as e:
                import sys
                print('build_ranges err:', type(e).__name__, e, file=sys.stderr)
                return None
    # street_bets: hero 0, rival to_call (so to_call matches).
    to_call = float(state.to_call.value)
    street_bets = {hero.identity: 0.0, rival.identity: to_call}
    # contributions from state
    contributions = {p.identity: float(p.contribution.value) for p in players}
    if not __import__('math').isclose(sum(contributions.values()),
                                     float(state.pot.value),
                                     rel_tol=1e-9, abs_tol=1e-6):
        return None
    # action_order holds only active rivals; the tree appends the hero.
    action_order = (rival.identity,)
    if to_call > 1e-9:
        pending = ()
    else:
        pending = (rival.identity,)
    # Validate min_bet
    if min_bet <= 0 or min_raise <= 0:
        return None
    try:
        mw_input = MWTreeInput(
            state=state, ranges=ranges,
            street_bets=street_bets,
            action_order=action_order, pending_opponents=pending,
            min_bet=min_bet, min_raise=min_raise,
            action_order_source='inferred', pending_source='inferred',
            response_sizes={}, hero_future_sizes={},
            profiles={}, action_space_complete=False,
            action_space_scope=None)
    except Exception:
        return None
    return mw_input


def make_hu_runner(*, hu_input: Optional[HUEvaluationInput] = None,
                   hu_input_builder: Optional[Callable] = None,
                   initial_ranges: Optional[dict] = None,
                   action_likelihoods: Optional[dict] = None,
                   use_shared_tree: bool = True) -> Callable:
    """Build a router-compatible ``hu_runner(state)``."""
    def runner(state):
        if getattr(state, 'street', None) == 'preflop':
            return adapt_hu_state(
                state, hu_input=hu_input, hu_input_builder=hu_input_builder)
        if use_shared_tree:
            return adapt_hu_state(
                state, initial_ranges=initial_ranges,
                action_likelihoods=action_likelihoods)
        return _abstention(state, 'postflop_hu_not_supported_by_hu_evaluator')
    return runner
