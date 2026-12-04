"""Data contracts for corporate travel policy tracking, quota conservation, and reconciliation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ReconciliationFinding:
    code: str
    severity: str
    message: str


@dataclass(frozen=True)
class ReconciliationDiff:
    has_previous: bool
    previous_receipt_id: str | None
    previous_policy_version: str | None
    current_policy_version: str
    policy_version_changed: bool
    previous_rate_revision: int | None
    current_rate_revision: int
    rate_revision_changed: bool
    added_offer_ids: tuple[str, ...] = ()
    removed_offer_ids: tuple[str, ...] = ()
    order_changed: bool = False


@dataclass(frozen=True)
class FinalSlateAudit:
    """Metrics recomputed from the *final* ranking slate (not the intermediate M5 output)."""

    total_slots: int
    distinct_chains: int
    distinct_districts: int
    distinct_hotels: int
    chain_coverage_ratio: float
    district_entropy: float
    max_consecutive_chain: int
    max_consecutive_hotel: int
    same_hotel_streak_guarded: bool
    tier_verified: bool
    expected_tier_slots: dict[str, int]
    actual_tier_slots: dict[str, int]
    spread_relaxed_slots: int
    single_hotel_relaxed_slots: int


@dataclass(frozen=True)
class ReconciliationReceipt:
    receipt_id: str
    request_id: str
    itinerary_key: str
    policy_version: str
    rate_revision: int
    requested_total_slots: int
    allocated_slot_count: int
    target_tier_slots: dict[str, int]
    actual_tier_slots: dict[str, int]
    quota_conserved: bool
    stale_dropped_count: int
    ood_rejected_count: int
    policy_blocked_count: int
    passed_all_checks: bool
    findings: tuple[ReconciliationFinding, ...]
    diff: ReconciliationDiff
    allocated_offer_ids: tuple[str, ...]
    digest: str
    recorded_at: str
    final_slate_audit: FinalSlateAudit | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
