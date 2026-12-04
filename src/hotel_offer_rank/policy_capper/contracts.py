"""Data contracts for corporate travel rule arbitration and largest-remainder slot allocation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from hotel_offer_rank.district_spread.contracts import DiversifiedOffer, DiversityMetrics


@dataclass(frozen=True)
class TravelPolicyRule:
    rule_id: str
    rule_type: str
    scope_type: str
    scope_value: str
    action: str
    priority: int
    cap_override: float | None = None
    reason: str = ""

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> "TravelPolicyRule":
        return cls(
            rule_id=str(raw["rule_id"]),
            rule_type=str(raw["rule_type"]),
            scope_type=str(raw["scope_type"]),
            scope_value=str(raw["scope_value"]),
            action=str(raw["action"]),
            priority=int(raw["priority"]),
            cap_override=None if raw.get("cap_override") is None else float(raw["cap_override"]),
            reason=str(raw.get("reason", "")),
        )


@dataclass(frozen=True)
class RuleDecision:
    offer_id: str
    hotel_id: str
    allowed: bool
    verdict: str
    winning_rule_id: str | None
    winning_priority: int
    effective_cap_cny: float
    matched_rule_ids: tuple[str, ...] = ()
    advisories: tuple[str, ...] = ()
    boost_applied: bool = False


@dataclass(frozen=True)
class AllocatedHotelSlot:
    slot_index: int
    tier_bucket: str
    backfilled: bool
    diversified: DiversifiedOffer
    decision: RuleDecision
    # 该展位是否因库存不足放宽了同店/品牌/商圈滑窗打散硬约束（放宽展位显式标出）
    spread_relaxed: bool = False
    # 该展位是否因单店配额冲突而放宽了「单店只留一间」约束
    single_hotel_relaxed: bool = False


@dataclass(frozen=True)
class FinalSpreadGuard:
    """Audit of the post-backfill re-spread that protects the final ranking."""

    # 最终榜单是否守住「同店多房型不连占前列」
    same_hotel_streak_guarded: bool
    # 最终榜单中最长的同店连排长度（1 表示无连排）
    max_consecutive_hotel: int
    # 单店去重被放宽的次数（同店第二间及以上房型被迫入榜）
    single_hotel_relaxed_slots: int
    # 最终榜单二次打散时放宽滑窗硬上限的展位数
    spread_relaxed_slots: int
    # 为补齐档位配额而与打散约束冲突、最终按业务条件保配额的展位数
    quota_priority_relaxations: int
    # 基于最终榜单重算的多样性指标（商圈熵值、品牌覆盖等）
    final_metrics: DiversityMetrics
    # 每个放宽展位的可读原因（offer_id -> reason）
    relaxation_reasons: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PolicyCappingResult:
    request_id: str
    policy_version: str
    requested_total_slots: int
    target_tier_slots: dict[str, int]
    actual_tier_slots: dict[str, int]
    allocated_slots: tuple[AllocatedHotelSlot, ...]
    blocked_decisions: tuple[RuleDecision, ...]
    all_decisions: tuple[RuleDecision, ...]
    final_spread_guard: FinalSpreadGuard | None = None
