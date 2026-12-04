"""Post-backfill final-slate spread guard and single-hotel de-duplication.

Business rule (see docs/SPEC.md §5):
  1. 差标拦截与提权补位后，同品牌/同商圈/同店房型容易挤成连排；同一酒店默认只保留一间，
     避免单店刷屏并藏掉低价备选。
  2. 差标补位落定后，对「最终榜单」再做一次约束感知 MMR 重排，守住同店多房型不得连占前列。
  3. 当补齐档位配额与守住打散冲突时，按业务条件取舍：优先保证档位配额守恒，其次放宽打散
     硬约束，并把放宽展位显式标出（spread_relaxed / single_hotel_relaxed）。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Sequence

from hotel_offer_rank.district_spread import SpreadConfig
from hotel_offer_rank.district_spread.mmr_shuffler import (
    compute_slate_metrics,
    constraint_aware_reorder,
    max_consecutive_hotel,
)
from hotel_offer_rank.policy_capper.contracts import (
    AllocatedHotelSlot,
    FinalSpreadGuard,
    RuleDecision,
)


def _slot_utility(pair: tuple) -> float:
    """Ranking utility for a (DiversifiedOffer, RuleDecision) pair; boost gives a small lift."""
    item, dec = pair
    return item.rank_position - (0.35 if dec.boost_applied else 0.0)


def _offer_id(pair: tuple) -> str:
    return pair[0].calibrated.scored.candidate.offer.offer_id


def select_slots_with_guard(
    diversified_offers: Sequence,
    decisions_by_offer: dict[str, RuleDecision],
    target_tier_slots: dict[str, int],
    requested_total_slots: int,
    config: SpreadConfig,
) -> tuple[list[AllocatedHotelSlot], dict[str, int], FinalSpreadGuard]:
    """Fill the slate with single-hotel de-duplication, then re-spread the final ranking.

    Returns the re-ordered allocated slots, actual per-tier counts, and a spread guard audit.
    """
    eligible: list[tuple] = []
    for item in diversified_offers:
        oid = item.calibrated.scored.candidate.offer.offer_id
        dec = decisions_by_offer[oid]
        if dec.allowed:
            eligible.append((item, dec))

    # 保留 M5 打散后的相对次序（叠加提权微扰），作为同档内的确定性优先级
    eligible.sort(key=lambda pair: (_slot_utility(pair), _offer_id(pair)))

    by_tier: dict[str, list[tuple]] = defaultdict(list)
    for pair in eligible:
        tier = pair[0].calibrated.scored.candidate.offer.tier
        by_tier[tier].append(pair)

    max_total = max(0, int(requested_total_slots))
    picked_ids: set[str] = set()
    hotel_pick_count: dict[str, int] = defaultdict(int)
    # 记录每个入选 offer 的来源标记：(backfilled, single_hotel_relaxed)
    flags_by_offer: dict[str, tuple[bool, bool]] = {}
    chosen: list[tuple] = []
    single_hotel_relaxed = 0
    quota_priority_relaxations = 0
    relaxation_reasons: dict[str, str] = {}

    def _take(pair: tuple, backfilled: bool, hotel_relaxed: bool) -> None:
        nonlocal single_hotel_relaxed, quota_priority_relaxations
        item, _dec = pair
        offer = item.calibrated.scored.candidate.offer
        oid = offer.offer_id
        picked_ids.add(oid)
        hotel_pick_count[offer.hotel_id] += 1
        flags_by_offer[oid] = (backfilled, hotel_relaxed)
        chosen.append(pair)
        if hotel_relaxed:
            single_hotel_relaxed += 1
            quota_priority_relaxations += 1
            relaxation_reasons[oid] = (
                f"single_hotel_quota_relax:{offer.hotel_id} 同店多房型为补齐档位配额入榜"
            )

    # ---- 阶段 1：按目标档位配额填坑，单店只留一间（严格） ----
    for tier, quota in target_tier_slots.items():
        bucket = by_tier.get(tier, [])
        strict_taken = 0
        for pair in bucket:
            if strict_taken >= quota:
                break
            oid = _offer_id(pair)
            if oid in picked_ids:
                continue
            hotel_id = pair[0].calibrated.scored.candidate.offer.hotel_id
            if hotel_pick_count[hotel_id] >= max(1, config.max_hotel_in_window):
                continue  # 该店已占一间，先跳过，保留低价/异店备选
            _take(pair, backfilled=False, hotel_relaxed=False)
            strict_taken += 1

    # ---- 阶段 2：档位欠供回填。先尝试异店（守单店），不足再放宽单店约束（标出） ----
    if len(chosen) < max_total:
        # 2a. 仍守单店去重的回填
        for pair in eligible:
            if len(chosen) >= max_total:
                break
            oid = _offer_id(pair)
            if oid in picked_ids:
                continue
            hotel_id = pair[0].calibrated.scored.candidate.offer.hotel_id
            if hotel_pick_count[hotel_id] >= max(1, config.max_hotel_in_window):
                continue
            _take(pair, backfilled=True, hotel_relaxed=False)

        # 2b. 库存稀疏：为保档位配额，放宽单店约束，显式标记
        for pair in eligible:
            if len(chosen) >= max_total:
                break
            oid = _offer_id(pair)
            if oid in picked_ids:
                continue
            _take(pair, backfilled=True, hotel_relaxed=True)

    # ---- 阶段 3：对最终榜单做约束感知二次 MMR 重排（成员不变，只换次序） ----
    cal_offers = [pair[0].calibrated for pair in chosen]

    def _utility(cal) -> float:
        # 用入选时的相对优先级作为相关度效用，保证提权/原次序信息不丢
        target = cal.scored.candidate.offer.offer_id
        for idx, pair in enumerate(chosen):
            if _offer_id(pair) == target:
                return -float(idx)
        return 0.0

    ordered_cal, reorder_relaxed = constraint_aware_reorder(cal_offers, config, _utility)
    relaxed_offer_ids = {
        cal.scored.candidate.offer.offer_id
        for cal, flag in zip(ordered_cal, reorder_relaxed)
        if flag
    }

    pair_by_offer = {_offer_id(pair): pair for pair in chosen}
    ordered_pairs = [
        pair_by_offer[cal.scored.candidate.offer.offer_id] for cal in ordered_cal
    ]

    # ---- 组装最终展位 ----
    actual_counts: dict[str, int] = {tier: 0 for tier in target_tier_slots}
    slots: list[AllocatedHotelSlot] = []
    for idx, pair in enumerate(ordered_pairs, start=1):
        item, dec = pair
        offer = item.calibrated.scored.candidate.offer
        tier = offer.tier
        actual_counts[tier] = actual_counts.get(tier, 0) + 1
        oid = offer.offer_id
        backfilled, hotel_relaxed = flags_by_offer[oid]
        spread_relaxed = oid in relaxed_offer_ids
        if spread_relaxed and oid not in relaxation_reasons:
            relaxation_reasons[oid] = (
                "window_cap_relax: 同品牌/商圈/同店库存稀疏，放宽滑窗打散上限以保配额"
            )
        slots.append(
            AllocatedHotelSlot(
                slot_index=idx,
                tier_bucket=tier,
                backfilled=backfilled,
                diversified=item,
                decision=dec,
                spread_relaxed=spread_relaxed,
                single_hotel_relaxed=hotel_relaxed,
            )
        )

    final_metrics = compute_slate_metrics(ordered_cal, reorder_relaxed)
    streak = max_consecutive_hotel(ordered_cal)
    guard = FinalSpreadGuard(
        same_hotel_streak_guarded=streak <= max(1, config.max_hotel_in_window),
        max_consecutive_hotel=streak,
        single_hotel_relaxed_slots=single_hotel_relaxed,
        spread_relaxed_slots=sum(1 for flag in reorder_relaxed if flag),
        quota_priority_relaxations=quota_priority_relaxations,
        final_metrics=final_metrics,
        relaxation_reasons=dict(sorted(relaxation_reasons.items())),
    )
    return slots, actual_counts, guard
