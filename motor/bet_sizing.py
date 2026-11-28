"""Empirical postflop bet/raise sizing distribution.

Built exclusively from observed sizings (amount / pot_before). Bucket boundaries
are derived from the training set; they are never fixed a priori and never
informed by the evaluation set.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .observations import Observation


@dataclass(frozen=True)
class BetSizingBucket:
    label: str
    low: float
    high: float
    count: int
    frequency: float


@dataclass(frozen=True)
class BetSizingDistribution:
    street: str
    action: str
    facing: str
    profile: str
    n: int
    denominator: int
    buckets: Tuple[BetSizingBucket, ...]
    source: str
    coverage: str
    limitations: Tuple[str, ...] = field(default_factory=tuple)


def _quantile_edges(values: Sequence[float], n_bins: int) -> List[float]:
    if len(values) < n_bins:
        return []
    qs = np.linspace(0, 1, n_bins + 1)
    edges = list(np.quantile(values, qs))
    # de-duplicate
    uniq = [edges[0]]
    for e in edges[1:]:
        if e > uniq[-1]:
            uniq.append(e)
    if len(uniq) < 2:
        return []
    return uniq


def fit_bet_sizing(observations: Sequence[Observation],
                   profile_map: Optional[Mapping[str, str]] = None,
                   *, n_bins: int = 3,
                   min_support: int = 5) -> Dict[Tuple[str, str, str, str],
                                                BetSizingDistribution]:
    """Fit sizing distributions grouped by (street, action, facing, profile).

    Bucket edges come from the training observations of each group.
    ``profile_map`` maps player -> profile; if None, the player name is used.
    """
    from collections import defaultdict
    from typing import Mapping
    groups = defaultdict(list)
    for o in observations:
        if o.street not in ('flop', 'turn', 'river'):
            continue
        if o.action not in ('b', 'r'):
            continue
        if o.sizing is None or not np.isfinite(o.sizing):
            continue
        action = 'bet' if o.action == 'b' else 'raise'
        profile = (profile_map or {}).get(o.player, o.player)
        key = (o.street, action, o.facing, profile)
        groups[key].append(float(o.sizing))

    out = {}
    for key, vals in groups.items():
        n = len(vals)
        if n < min_support:
            continue
        edges = _quantile_edges(vals, n_bins)
        if len(edges) < 2:
            continue
        # bin counts
        counts = [0] * (len(edges) - 1)
        for v in vals:
            for i in range(len(edges) - 1):
                if i == len(edges) - 2:
                    if edges[i] <= v <= edges[i + 1]:
                        counts[i] += 1
                        break
                else:
                    if edges[i] <= v < edges[i + 1]:
                        counts[i] += 1
                        break
        total = sum(counts)
        if total == 0:
            continue
        buckets = []
        for i in range(len(edges) - 1):
            buckets.append(BetSizingBucket(
                label=f'size_bin_{i}',
                low=round(edges[i], 4),
                high=round(edges[i + 1], 4),
                count=counts[i],
                frequency=round(counts[i] / total, 4)))
        limitations = []
        if n < 20:
            limitations.append('limited_support_n_lt_20')
        if len(set(vals)) < n_bins:
            limitations.append('few_distinct_sizes')
        coverage = 'exact' if n >= 20 else 'incomplete'
        out[key] = BetSizingDistribution(
            street=key[0], action=key[1], facing=key[2], profile=key[3],
            n=n, denominator=total, buckets=tuple(buckets),
            source='historical_sizing_observation',
            coverage=coverage, limitations=tuple(limitations))
    return out


def sizing_for_group(dists, street, action, facing, profile):
    key = (street, action, facing, profile)
    return dists.get(key)


def categorize_size(dist: BetSizingDistribution, size: float) -> Optional[str]:
    if dist is None:
        return None
    for b in dist.buckets:
        if b.low <= size <= b.high:
            return b.label
    return None
