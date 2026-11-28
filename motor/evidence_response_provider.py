"""Response provider backed by the traceable postflop evidence model.

This provider does not invent probabilities. It consumes
``PostflopRangeModel`` (which itself blends empirical counts with an explicit
prior and reports its source) and abstains when support is insufficient.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

import numpy as np

from .cards import card_id
from .mw_response_tree import (
    ResponseAssessment, ResponseContext, ResponseDistribution, ResponseOutcome,
)
from .postflop_ranges import PostflopRangeModel


_ACTION_MAP = {
    'fold': 'f', 'check': 'x', 'call': 'c',
    'bet': 'b', 'raise': 'r',
    # all-in is not an independently supported category in the model.
}


def _facing_from_context(context: ResponseContext) -> str:
    if context.to_call is not None and float(context.to_call) > 1e-9:
        # Prefer the most specific label available in history.
        for street, _actor, action, _amount, _facing in reversed(context.history):
            if street == context.street and action in ('bet', 'raise', 'all_in'):
                return 'raise' if action == 'raise' else 'bet'
        return 'bet'
    return 'none'


def _profile_for(context: ResponseContext,
                 profile_map: Mapping[str, str]) -> Optional[str]:
    profile = profile_map.get(context.player_id)
    if profile is None:
        # Fall back to the model's own label map when available.
        return None
    return profile


class EvidenceResponseProvider:
    """Wrap a ``PostflopRangeModel`` as a ``ResponseProvider``."""

    def __init__(self, model: Optional[PostflopRangeModel] = None,
                 profile_map: Optional[Mapping[str, str]] = None,
                 min_support: int = 3,
                 sizing_dists: Optional[Mapping] = None):
        self.model = model
        self.profile_map = dict(profile_map or {})
        self.min_support = int(min_support)
        self.sizing_dists = dict(sizing_dists or {})
        self.calls = []

    def assess(self, context: ResponseContext) -> ResponseAssessment:
        self.calls.append(context)
        if self.model is None:
            return ResponseAssessment(
                'unavailable', None, 'response_provider_unavailable',
                {'reason': 'no_postflop_model'})
        if context.street not in ('flop', 'turn', 'river'):
            return ResponseAssessment(
                'unavailable', None, 'unsupported_street',
                {'street': context.street})
        profile = _profile_for(context, self.profile_map)
        if profile is None:
            profile = self.model.labels.get(context.player_id)
        if profile is None:
            # Last resort: use the model's first label, but mark it.
            if self.model.labels:
                profile = next(iter(self.model.labels.values()))
            else:
                return ResponseAssessment(
                    'unavailable', None, 'profile_unknown',
                    {'player_id': context.player_id})
        facing = _facing_from_context(context)
        if facing not in ('barrel', 'bet', 'cbet', 'donk', 'none', 'raise'):
            facing = 'bet' if context.to_call and context.to_call > 1e-9 else 'none'
        try:
            board = [card_id(str(c)) for c in context.board]
        except (TypeError, ValueError):
            return ResponseAssessment(
                'unavailable', None, 'invalid_board',
                {'board': list(context.board)})
        try:
            scores, buckets = self.model._board_buckets(
                np.asarray(board, dtype=np.intp))
        except Exception as exc:
            return ResponseAssessment(
                'unavailable', None, f'board_bucket_error:{type(exc).__name__}',
                {'reason': str(exc)})
        reach = np.asarray(context.range_state.posterior, dtype=np.float64)
        if reach.shape != (len(reach),) or float(reach.sum()) <= 0:
            return ResponseAssessment(
                'unavailable', None, 'range_unusable',
                {'identity': context.player_id})

        # Weighted action probabilities and observation counts.
        action_specs = list(context.legal_actions)
        model_actions = [_ACTION_MAP.get(spec.action) for spec in action_specs]
        supported_mask = [ma is not None for ma in model_actions]
        raw_weights = []
        action_counts = []
        action_evidence = []
        reasons = []
        for spec, ma in zip(action_specs, model_actions):
            if ma is None:
                raw_weights.append(None)
                action_counts.append(0)
                action_evidence.append(None)
                reasons.append(f'{spec.action}_not_independently_supported')
                continue
            try:
                vec = self.model.prob_vec(profile, context.street, facing,
                                          context.board, ma)
                vec = np.asarray(vec, dtype=np.float64)
            except Exception as exc:
                raw_weights.append(None)
                action_counts.append(0)
                action_evidence.append(None)
                reasons.append(f'prob_vec_error:{type(exc).__name__}')
                continue
            w = float(np.dot(reach, vec))
            if not np.isfinite(w) or w < 0:
                raw_weights.append(None)
                action_counts.append(0)
                action_evidence.append(None)
                reasons.append(f'{spec.action}_invalid_weight')
                continue
            try:
                ev = self.model.evidence_for_vector(
                    profile, context.street, facing, context.board, ma)
                n = int(ev.get('observations_total', 0))
            except Exception:
                n = 0
                ev = None
            # Size conditioning for bet/raise branches.
            size_factor = 1.0
            size_bucket = None
            if spec.action in ('bet', 'raise') and spec.amount and spec.amount > 0:
                from .bet_sizing import sizing_for_group, categorize_size
                dist = sizing_for_group(
                    self.sizing_dists, context.street, spec.action, facing, profile)
                if dist is None:
                    # Fall back to any profile for this street/action/facing.
                    for key, d in self.sizing_dists.items():
                        if (key[0] == context.street and key[1] == spec.action
                                and key[2] == facing):
                            dist = d
                            break
                if dist is not None:
                    rel = spec.amount / max(context.pot, 1e-9) if context.pot else None
                    if rel is not None:
                        size_bucket = categorize_size(dist, rel)
                        if size_bucket is not None:
                            bf = next((b.frequency for b in dist.buckets
                                       if b.label == size_bucket), None)
                            if bf is not None:
                                size_factor = float(bf)
                        else:
                            reasons.append(
                                f'{spec.action}_size_not_in_observed_buckets')
                            raw_weights.append(None)
                            action_counts.append(n)
                            action_evidence.append(ev)
                            continue
                else:
                    reasons.append(f'{spec.action}_no_size_distribution')
            w = w * size_factor
            raw_weights.append(w)
            action_counts.append(n)
            action_evidence.append(ev)
            if n < self.min_support:
                reasons.append(
                    f'{spec.action}_thin_support_n={n}')

        supported_indices = [i for i, w in enumerate(raw_weights)
                             if w is not None]
        if not supported_indices:
            return ResponseAssessment(
                'unavailable', None, 'no_supported_actions',
                {'reasons': reasons})
        total_weight = sum(raw_weights[i] for i in supported_indices)
        if total_weight <= 0:
            return ResponseAssessment(
                'unavailable', None, 'zero_supported_weight',
                {'reasons': reasons})

        # Range likelihood per action: P(action | hand).
        outcomes = []
        for i, spec in enumerate(action_specs):
            ma = model_actions[i]
            if ma is None or raw_weights[i] is None:
                outcomes.append(ResponseOutcome(
                    spec=spec, probability=None, numerator=None,
                    denominator=None, source='postflop_range_model',
                    coverage='impossible', uncertainty='not_quantified',
                    range_likelihood=None, range_source=None,
                    range_coverage=None))
                continue
            try:
                likelihood = np.asarray(
                    self.model.prob_vec(profile, context.street, facing,
                                        context.board, ma),
                    dtype=np.float64)
            except Exception:
                likelihood = None
            ev = action_evidence[i]
            n_cell = int(action_counts[i])
            if n_cell >= 20:
                coverage = 'exact'
            elif n_cell > 0:
                coverage = 'incomplete'
            elif ev is not None and ev.get('prior_available'):
                coverage = 'prior_only'
            else:
                coverage = 'unknown'
            outcomes.append(ResponseOutcome(
                spec=spec,
                probability=float(raw_weights[i] / total_weight),
                numerator=int(action_counts[i]) if action_counts[i] > 0 else None,
                denominator=(int(sum(action_counts[j]
                                     for j in supported_indices))
                            if any(action_counts[j] for j in supported_indices)
                            else None),
                source='postflop_range_model',
                coverage=coverage,
                uncertainty='not_quantified',
                range_likelihood=likelihood,
                range_source='postflop_range_model',
                range_coverage=coverage))

        # Completeness: only if every legal action is supported and has support.
        all_supported = all(supported_mask)
        enough_support = all(
            action_counts[i] >= self.min_support
            for i in supported_indices) and all_supported
        coverage_label = ('exact' if enough_support and all_supported
                          else 'incomplete')
        distribution = ResponseDistribution(
            player_id=context.player_id,
            context_key=context.context_key,
            source='postflop_range_model',
            source_kind='empirical',
            outcomes=tuple(outcomes),
            conditional_on_history=True,
            action_space_complete=all_supported,
            coverage=coverage_label,
            reasons=tuple(sorted(set(reasons))) if reasons else
            ('no_calibrated_uncertainty_interval',))
        return ResponseAssessment(
            'available', distribution, None,
            {'profile': profile, 'street': context.street,
             'facing': facing, 'min_support': self.min_support,
             'conditioning_variables': ['profile', 'street', 'facing',
                                        'board_bucket', 'range', 'size']})
