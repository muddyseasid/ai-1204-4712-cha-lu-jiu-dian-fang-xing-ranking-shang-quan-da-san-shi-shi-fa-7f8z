"""Sliding-window Maximal Marginal Relevance (MMR) shuffler for hotel chain and district diversity."""

from __future__ import annotations

import math
from collections import Counter
from typing import Callable, Sequence

from hotel_offer_rank.calibration_head.contracts import CalibratedOffer
from hotel_offer_rank.district_spread.contracts import (
    DiversifiedOffer,
    DiversityMetrics,
    SpreadConfig,
)


def offer_of(item: CalibratedOffer | DiversifiedOffer):
    """Return the underlying RawRoomOffer for either a calibrated or diversified item."""
    if isinstance(item, DiversifiedOffer):
        return item.calibrated.scored.candidate.offer
    return item.scored.candidate.offer


def compute_offer_similarity(
    left: CalibratedOffer,
    right: CalibratedOffer,
    config: SpreadConfig,
) -> float:
    """Measure redundancy between two hotel offers across hotel, chain group, district, and tier."""
    lo = left.scored.candidate.offer
    ro = right.scored.candidate.offer

    if lo.hotel_id == ro.hotel_id:
        return 1.0

    sim = 0.0
    if lo.chain_group == ro.chain_group:
        sim += 0.58
        if lo.commission_rate >= config.commission_flood_threshold:
            sim += config.commission_repeat_penalty
    if lo.district == ro.district:
        sim += 0.34
    if lo.tier == ro.tier:
        sim += 0.08
    return min(1.0, sim)


def window_violates_caps(
    candidate: CalibratedOffer,
    recent_window: Sequence[CalibratedOffer],
    config: SpreadConfig,
) -> bool:
    """Return True when placing ``candidate`` after ``recent_window`` breaks chain/district/hotel caps."""
    if not recent_window:
        return False
    offer = candidate.scored.candidate.offer
    chain_hits = sum(
        1 for item in recent_window if item.scored.candidate.offer.chain_group == offer.chain_group
    )
    district_hits = sum(
        1 for item in recent_window if item.scored.candidate.offer.district == offer.district
    )
    hotel_hits = sum(
        1 for item in recent_window if item.scored.candidate.offer.hotel_id == offer.hotel_id
    )
    if chain_hits >= max(1, config.max_chain_in_window):
        return True
    if district_hits >= max(1, config.max_district_in_window):
        return True
    if hotel_hits >= max(1, config.max_hotel_in_window):
        return True
    return False


# Backwards-compatible private alias used by earlier call sites/tests.
_window_violates_caps = window_violates_caps


def _relevance_utility(item: CalibratedOffer) -> float:
    return 0.72 * item.calibrated_prob + 0.28 * min(1.0, item.scored.rrf_score * 45.0)


def _max_consecutive(values: Sequence[str]) -> int:
    if not values:
        return 0
    max_streak = 1
    current_streak = 1
    for idx in range(1, len(values)):
        if values[idx] == values[idx - 1]:
            current_streak += 1
            if current_streak > max_streak:
                max_streak = current_streak
        else:
            current_streak = 1
    return max_streak


def compute_diversity_metrics(ranked: Sequence[DiversifiedOffer]) -> DiversityMetrics:
    total = len(ranked)
    if total == 0:
        return DiversityMetrics(
            total_ranked=0,
            distinct_chains=0,
            distinct_districts=0,
            chain_coverage_ratio=0.0,
            district_entropy=0.0,
            max_consecutive_chain=0,
            relaxed_slots=0,
        )

    chains = [item.calibrated.scored.candidate.offer.chain_group for item in ranked]
    districts = [item.calibrated.scored.candidate.offer.district for item in ranked]

    district_counts = Counter(districts)
    entropy = 0.0
    for count in district_counts.values():
        p = count / total
        if p > 0.0:
            entropy -= p * math.log2(p)

    relaxed = sum(1 for item in ranked if item.diversity_relaxed)
    return DiversityMetrics(
        total_ranked=total,
        distinct_chains=len(set(chains)),
        distinct_districts=len(set(districts)),
        chain_coverage_ratio=round(len(set(chains)) / total, 6),
        district_entropy=round(entropy, 6),
        max_consecutive_chain=_max_consecutive(chains),
        relaxed_slots=relaxed,
    )


def compute_slate_metrics(
    ranked: Sequence[CalibratedOffer],
    relaxed_flags: Sequence[bool] | None = None,
) -> DiversityMetrics:
    """Compute the same diversity metrics for an arbitrary final slate of calibrated offers.

    Used downstream (M6/M7) to recompute district entropy, brand coverage and same-hotel
    streaks against the *final* ranking rather than the intermediate M5 ordering.
    """
    total = len(ranked)
    if total == 0:
        return DiversityMetrics(
            total_ranked=0,
            distinct_chains=0,
            distinct_districts=0,
            chain_coverage_ratio=0.0,
            district_entropy=0.0,
            max_consecutive_chain=0,
            relaxed_slots=0,
        )

    chains = [item.scored.candidate.offer.chain_group for item in ranked]
    districts = [item.scored.candidate.offer.district for item in ranked]

    district_counts = Counter(districts)
    entropy = 0.0
    for count in district_counts.values():
        p = count / total
        if p > 0.0:
            entropy -= p * math.log2(p)

    flags = relaxed_flags or [False] * total
    relaxed = sum(1 for flag in flags[:total] if flag)
    return DiversityMetrics(
        total_ranked=total,
        distinct_chains=len(set(chains)),
        distinct_districts=len(set(districts)),
        chain_coverage_ratio=round(len(set(chains)) / total, 6),
        district_entropy=round(entropy, 6),
        max_consecutive_chain=_max_consecutive(chains),
        relaxed_slots=relaxed,
    )


def max_consecutive_hotel(ranked: Sequence[CalibratedOffer]) -> int:
    """Longest run of consecutive offers belonging to the same physical hotel (hotel_id)."""
    return _max_consecutive([item.scored.candidate.offer.hotel_id for item in ranked])


def constraint_aware_reorder(
    offers: Sequence[CalibratedOffer],
    config: SpreadConfig,
    utility_fn: Callable[[CalibratedOffer], float],
) -> tuple[list[CalibratedOffer], list[bool]]:
    """Re-order an already-selected slate to honour window caps without changing membership.

    Greedy MMR over the fixed member set: at each step prefer the highest-utility candidate
    that does not violate chain/district/hotel window caps; if none qualifies, relax the
    caps (flagging that slot) rather than dropping a quota-required offer. Returns the new
    ordering plus a parallel ``relaxed`` flag list.
    """
    if not offers:
        return [], []

    win_size = max(1, int(config.window_size))
    remaining = list(offers)
    ordered: list[CalibratedOffer] = []
    relaxed_flags: list[bool] = []

    while remaining:
        window_slice = ordered[-win_size:]
        strict = [cand for cand in remaining if not window_violates_caps(cand, window_slice, config)]
        relaxed = not strict
        active_pool = strict or remaining

        best_cand: CalibratedOffer | None = None
        best_key: tuple[float, float, str] | None = None
        for cand in active_pool:
            rel = utility_fn(cand)
            if window_slice:
                max_sim = max(compute_offer_similarity(cand, prev, config) for prev in window_slice)
            else:
                max_sim = 0.0
            mmr_val = config.lambda_rel * rel - (1.0 - config.lambda_rel) * max_sim
            key = (mmr_val, -rel, cand.scored.candidate.offer.offer_id)
            if best_key is None or key > best_key:
                best_key = key
                best_cand = cand

        assert best_cand is not None
        ordered.append(best_cand)
        relaxed_flags.append(relaxed)
        remaining.remove(best_cand)

    return ordered, relaxed_flags


def apply_sliding_window_mmr(
    eligible_offers: Sequence[CalibratedOffer],
    config: SpreadConfig,
    max_items: int | None = None,
) -> tuple[list[DiversifiedOffer], DiversityMetrics]:
    """Re-rank calibrated offers using sliding-window MMR to prevent chain/district flooding."""
    pool = sorted(
        (item for item in eligible_offers if not item.ood_rejected),
        key=lambda c: (-_relevance_utility(c), c.scored.candidate.offer.offer_id),
    )
    if not pool:
        return [], compute_diversity_metrics([])

    target_count = len(pool) if max_items is None else min(len(pool), max(0, int(max_items)))
    lam = max(0.0, min(1.0, float(config.lambda_rel)))
    win_size = max(1, int(config.window_size))

    selected: list[DiversifiedOffer] = []
    remaining = list(pool)

    while remaining and len(selected) < target_count:
        window_slice = [item.calibrated for item in selected[-win_size:]]
        strict_candidates = [
            cand for cand in remaining if not window_violates_caps(cand, window_slice, config)
        ]
        relaxed = False
        active_pool = strict_candidates
        if not active_pool:
            active_pool = remaining
            relaxed = True

        best_cand: CalibratedOffer | None = None
        best_mmr = -1e9
        best_sim = 0.0

        for cand in active_pool:
            rel = _relevance_utility(cand)
            if window_slice:
                max_sim = max(compute_offer_similarity(cand, prev, config) for prev in window_slice)
            else:
                max_sim = 0.0
            mmr_val = lam * rel - (1.0 - lam) * max_sim
            if best_cand is None or (mmr_val > best_mmr + 1e-12) or (
                abs(mmr_val - best_mmr) <= 1e-12
                and cand.scored.candidate.offer.offer_id < best_cand.scored.candidate.offer.offer_id
            ):
                best_cand = cand
                best_mmr = mmr_val
                best_sim = max_sim

        assert best_cand is not None
        selected.append(
            DiversifiedOffer(
                calibrated=best_cand,
                rank_position=len(selected) + 1,
                mmr_score=round(best_mmr, 6),
                window_max_similarity=round(best_sim, 6),
                diversity_relaxed=relaxed,
            )
        )
        remaining.remove(best_cand)

    metrics = compute_diversity_metrics(selected)
    return selected, metrics
