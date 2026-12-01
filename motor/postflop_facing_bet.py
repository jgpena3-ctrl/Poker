"""Política provisional postflop facing-bet sin rango rival (HU-READY-13).

Componente del motor live. No calcula equity ni EV. No inventa rangos.

Uso:
    from motor.postflop_facing_bet import (
        classify_hand, postflop_facing_bet_provisional)
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

RANKS = "23456789TJQKA"
SUITS = "shdc"


def _parse_card(code: str) -> Tuple[int, str]:
    code = str(code).strip()
    if len(code) < 2:
        raise ValueError("carta invalida: %r" % code)
    rank = code[0].upper()
    suit = code[1].lower()
    if rank not in RANKS or suit not in SUITS:
        raise ValueError("carta invalida: %r" % code)
    return RANKS.index(rank), suit


def classify_hand(hero: List[str], board: List[str]) -> Dict[str, Any]:
    """Clasifica la mano de Hero contra el board."""
    hc = [_parse_card(c) for c in hero]
    bc = [_parse_card(c) for c in board]
    all_cards = hc + bc

    ranks = [r for r, _ in all_cards]
    suits = [s for _, s in all_cards]
    rank_counts = Counter(ranks)
    suit_counts = Counter(suits)

    pairs = [r for r, c in rank_counts.items() if c >= 2]
    trips = [r for r, c in rank_counts.items() if c >= 3]
    quads = [r for r, c in rank_counts.items() if c >= 4]

    board_ranks = sorted(set(r for r, _ in bc), reverse=True)
    hero_ranks = [r for r, _ in hc]

    def has_straight(card_set):
        s = sorted(set(card_set))
        if 12 in s:
            s = s + [-1]
        for i in range(len(s) - 4):
            if s[i + 4] - s[i] == 4 and len(set(s[i:i + 5])) == 5:
                return True
        return False

    made = "high_card"
    category = "no_pair"
    if len(set(ranks)) < len(ranks):
        if quads:
            made = "quads"; category = "quads"
        elif trips and len(pairs) >= 2:
            made = "full_house"; category = "full_house"
        elif trips and len(pairs) >= 1:
            made = "full_house"; category = "full_house"
        elif len(suit_counts) == 1 and len(all_cards) >= 5 and has_straight(ranks):
            made = "straight_flush"; category = "straight_flush"
        elif max(suit_counts.values()) >= 5:
            made = "flush"; category = "flush"
        elif has_straight(ranks):
            made = "straight"; category = "straight"
        elif trips:
            made = "trips"; category = "trips"
        elif len(pairs) >= 2:
            made = "two_pair"; category = "two_pair"
        elif pairs:
            pair_rank = max(pairs)
            if len(bc) >= 3:
                top_board = max(r for r, _ in bc)
                if pair_rank == top_board:
                    category = "top_pair"
                elif len(board_ranks) > 1 and pair_rank == board_ranks[1]:
                    category = "middle_pair"
                elif board_ranks and pair_rank == min(board_ranks):
                    category = "bottom_pair"
                else:
                    if pair_rank > top_board:
                        category = "overpair"
                    else:
                        category = "underpair"
            else:
                category = "pair"
            made = "pair"
    else:
        made = "high_card"
        category = "no_pair"

    flush_draw = False
    straight_draw = False
    backdoor_flush = False
    if len(bc) in (3, 4):
        for s in SUITS:
            hero_suit_count = sum(1 for _, su in hc if su == s)
            board_suit_count = sum(1 for _, su in bc if su == s)
            total = hero_suit_count + board_suit_count
            if total == 4:
                flush_draw = True
            elif total == 3 and hero_suit_count >= 1:
                backdoor_flush = True
        combined = sorted(set(r for r, _ in all_cards))
        for r in combined:
            window = [x for x in combined if r - 3 <= x <= r]
            if len(window) >= 4 and (window[-1] - window[0]) <= 4:
                straight_draw = True
                break

    has_showdown_value = made in ("pair", "two_pair", "trips", "straight",
                                 "flush", "full_house", "quads",
                                 "straight_flush") or category in (
        "top_pair", "middle_pair", "bottom_pair", "overpair")

    return {
        "made": made,
        "category": category,
        "has_flush_draw": flush_draw,
        "has_straight_draw": straight_draw,
        "has_backdoor_flush_draw": backdoor_flush,
        "has_showdown_value": has_showdown_value,
    }


def postflop_facing_bet_provisional(
    hero: List[str],
    board: List[str],
    pot: Optional[float],
    to_call: Optional[float],
    stack: Optional[float],
) -> Dict[str, Any]:
    """Política provisional postflop facing-bet sin rango rival."""
    result = {
        "strategy_basis": "heuristic_no_range",
        "range_available": False,
        "equity": None,
        "ev": None,
        "uncertainty": "high",
        "decision_scope": "postflop",
        "policy_provenance": "postflop_policy:provisional:facing_bet_no_range",
        "pot_odds": None,
        "economic_state_validated": False,
        "economic_reason": None,
        "action": None,
        "hand_classification": None,
        "candidate_actions": ["fold", "call", "raise"],
    }

    if pot is None or to_call is None or stack is None:
        result["economic_reason"] = "economic_state_incomplete"
        return result
    try:
        pot = float(pot)
        to_call = float(to_call)
        stack = float(stack)
    except (TypeError, ValueError):
        result["economic_reason"] = "economic_state_incomplete"
        return result
    if pot <= 0 or to_call < 0 or stack <= 0:
        result["economic_reason"] = "economic_state_invalid"
        return result
    if to_call == 0:
        result["economic_reason"] = "not_facing_bet"
        return result

    pot_odds = to_call / (pot + to_call)
    result["pot_odds"] = pot_odds
    result["economic_state_validated"] = True

    try:
        hc = classify_hand(hero, board)
    except (ValueError, Exception):
        result["economic_reason"] = "hand_classification_failed"
        result["economic_state_validated"] = False
        return result
    result["hand_classification"] = hc

    made = hc["made"]
    category = hc["category"]
    is_strong = made in ("two_pair", "trips", "straight", "flush",
                         "full_house", "quads", "straight_flush") or \
        category in ("top_pair", "overpair")
    is_made = made != "high_card"

    if is_strong:
        if pot_odds >= 0.30:
            result["action"] = "call"
        else:
            result["action"] = "fold"
    elif is_made:
        result["action"] = "fold"
    else:
        result["action"] = "fold"

    return result