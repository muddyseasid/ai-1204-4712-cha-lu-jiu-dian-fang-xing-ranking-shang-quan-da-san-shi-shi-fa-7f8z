"""Unit tests for the post-backfill final-slate spread guard and single-hotel de-duplication.

Covers the business rules:
  - 差标补位落定后最终榜单仍守住打散，同店多房型不得连占前列；
  - 单店默认只留一间，保留低价/异店备选；
  - 配额与打散冲突时保档位配额、放宽打散并显式标出放宽展位；
  - 对账回执按最终榜单重算商圈熵值、品牌覆盖与档位核验。
"""

from __future__ import annotations

import unittest

from hotel_offer_rank.booking_scorer import ScoredHotelOffer
from hotel_offer_rank.calibration_head import CalibratedOffer, CalibrationBatch
from hotel_offer_rank.district_spread import (
    DistrictSpreadService,
    DiversifiedOffer,
    SpreadConfig,
)
from hotel_offer_rank.itinerary_norm import ItineraryNormService, ItineraryRequest
from hotel_offer_rank.policy_capper import (
    FinalSpreadGuard,
    PolicyCapperService,
    TravelPolicyRule,
)
from hotel_offer_rank.rate_freshness import FreshOfferCandidate, RawRoomOffer
from hotel_offer_rank.stay_reconciler import StayReconcilerService


def _itinerary(requested_slots: int = 6, grade_cap: float = 620.0):
    req = ItineraryRequest(
        request_id="REQ-GUARD-1",
        traveler_id="EMP-9001",
        employee_grade="P6",
        city_code="SHA",
        city_tier="tier1",
        target_district="lujiazui",
        check_in="2026-05-20",
        check_out="2026-05-23",
        rooms_needed=1,
        requested_slots=requested_slots,
        request_ts="2026-05-18T09:30:00Z",
    )
    return ItineraryNormService().normalize(
        req, grade_caps_override={"tier1": {"P6": grade_cap}}
    )


def _cal(oid: str, hid: str, chain: str, district: str, tier: str, rate: float,
         prob: float = 0.7, room: str = "business_king") -> CalibratedOffer:
    raw = RawRoomOffer(
        offer_id=oid, hotel_id=hid, hotel_name=f"Hotel {hid}", chain_group=chain,
        district=district, room_type=room, tier=tier, nightly_rate=rate, available_rooms=5,
        valid_from="2026-05-20", valid_until="2026-05-23",
        observed_at="2026-05-18T09:28:00Z",
    )
    cand = FreshOfferCandidate(raw, 120.0, 0.85, 0.95, 0.0, rate / 620.0, False)
    scored = ScoredHotelOffer(cand, 0.5, 0.7, 0.8, rrf_score=0.015, raw_booking_logit=1.0)
    return CalibratedOffer(scored, prob, prob, 1.5, False)


def _spread(offers: list[CalibratedOffer], cfg: SpreadConfig):
    batch = CalibrationBatch("REQ-GUARD-1", 1.5, tuple(offers), (), None)
    return DistrictSpreadService(cfg).spread(batch)


def _hotels(slots) -> list[str]:
    return [s.diversified.calibrated.scored.candidate.offer.hotel_id for s in slots]


class TestFinalSpreadGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = SpreadConfig(window_size=4)

    def test_single_hotel_keeps_only_one_room_when_inventory_sufficient(self) -> None:
        """同店多房型在异店库存充足时，单店只留一间，低价/异店备选不被藏掉。"""
        offers = [
            _cal("A1", "H1", "ChainX", "lujiazui", "economy", 400, 0.80, "standard_queen"),
            _cal("A2", "H1", "ChainX", "lujiazui", "comfort", 500, 0.79),
            _cal("A3", "H1", "ChainX", "lujiazui", "upscale", 600, 0.78, "executive_king"),
            _cal("B1", "H2", "ChainY", "zhangjiang", "economy", 420, 0.70),
            _cal("B2", "H3", "ChainZ", "jingan", "comfort", 560, 0.69),
            _cal("B3", "H4", "ChainW", "xujiahui", "upscale", 610, 0.68),
            _cal("C1", "H5", "ChainV", "hongqiao_hub", "economy", 430, 0.67),
            _cal("C2", "H6", "ChainU", "jingan", "comfort", 570, 0.66),
        ]
        spread = _spread(offers, self.cfg)
        res = PolicyCapperService(spread_config=self.cfg).enforce_and_allocate(
            _itinerary(requested_slots=6),
            spread,
            rules_override=[TravelPolicyRule("R-CAP", "grade_cap", "all", "*", "CAP_CHECK", 60)],
            tier_weights_override={"economy": 1, "comfort": 1, "upscale": 1},
        )
        hotels = _hotels(res.allocated_slots)
        # 6 个展位对应 6 家不同酒店，H1 仅保留一间
        self.assertEqual(len(hotels), len(set(hotels)))
        self.assertEqual(hotels.count("H1"), 1)
        guard: FinalSpreadGuard = res.final_spread_guard
        self.assertTrue(guard.same_hotel_streak_guarded)
        self.assertEqual(guard.max_consecutive_hotel, 1)
        self.assertEqual(guard.single_hotel_relaxed_slots, 0)
        self.assertFalse(any(s.single_hotel_relaxed for s in res.allocated_slots))
        self.assertFalse(any(s.spread_relaxed for s in res.allocated_slots))

    def test_quota_conflict_relaxes_single_hotel_and_flags_slots(self) -> None:
        """库存稀疏致配额无法用异店补齐时，放宽单店约束并显式标出放宽展位，配额仍守恒。"""
        offers = [
            _cal("A1", "H1", "ChainX", "lujiazui", "economy", 400, 0.80, "standard_queen"),
            _cal("A2", "H1", "ChainX", "lujiazui", "comfort", 500, 0.79),
            _cal("A3", "H1", "ChainX", "lujiazui", "upscale", 600, 0.78, "executive_king"),
            _cal("B1", "H2", "ChainY", "zhangjiang", "economy", 420, 0.70),
            _cal("B2", "H3", "ChainZ", "jingan", "comfort", 560, 0.69),
            _cal("B3", "H4", "ChainW", "xujiahui", "upscale", 610, 0.68),
        ]
        spread = _spread(offers, self.cfg)
        res = PolicyCapperService(spread_config=self.cfg).enforce_and_allocate(
            _itinerary(requested_slots=6),
            spread,
            tier_weights_override={"economy": 1, "comfort": 1, "upscale": 1},
        )
        # 6 个展位全部补齐（配额守恒），但只有 4 家酒店，同店放宽被标记
        self.assertEqual(len(res.allocated_slots), 6)
        self.assertEqual(sum(res.actual_tier_slots.values()), 6)
        guard = res.final_spread_guard
        self.assertEqual(guard.single_hotel_relaxed_slots, 2)
        self.assertEqual(guard.quota_priority_relaxations, 2)
        relaxed_slots = [s for s in res.allocated_slots if s.single_hotel_relaxed]
        self.assertEqual(len(relaxed_slots), 2)
        for slot in relaxed_slots:
            self.assertTrue(slot.backfilled)
            self.assertIn(
                slot.diversified.calibrated.scored.candidate.offer.offer_id,
                guard.relaxation_reasons,
            )
        # 业务取舍：保配额 -> 同店连排可能出现，但守卫如实记录未误报为「守住」
        self.assertGreaterEqual(guard.max_consecutive_hotel, 2)
        self.assertFalse(guard.same_hotel_streak_guarded)

    def test_final_respread_breaks_chain_and_district_runs(self) -> None:
        """补位后二次打散降低品牌连排，且不改变入榜成员与档位计数。"""
        offers = [
            _cal("X1", "H1", "ChainX", "lujiazui", "economy", 400, 0.80),
            _cal("X2", "H2", "ChainX", "lujiazui", "comfort", 500, 0.79),
            _cal("X3", "H3", "ChainX", "lujiazui", "upscale", 590, 0.78),
            _cal("Y1", "H4", "ChainY", "zhangjiang", "economy", 420, 0.70),
            _cal("Z1", "H5", "ChainZ", "jingan", "comfort", 560, 0.69),
            _cal("W1", "H6", "ChainW", "xujiahui", "upscale", 600, 0.68),
        ]
        spread = _spread(offers, self.cfg)
        res = PolicyCapperService(spread_config=self.cfg).enforce_and_allocate(
            _itinerary(requested_slots=6),
            spread,
            tier_weights_override={"economy": 1, "comfort": 1, "upscale": 1},
        )
        chains = [
            s.diversified.calibrated.scored.candidate.offer.chain_group
            for s in res.allocated_slots
        ]
        # 最终榜单无相邻同品牌连排（窗口上限=2 允许间隔重复），且成员仍是这 6 个 offer
        self.assertTrue(all(chains[i] != chains[i - 1] for i in range(1, len(chains))))
        self.assertEqual(res.final_spread_guard.final_metrics.max_consecutive_chain, 1)
        member_ids = {
            s.diversified.calibrated.scored.candidate.offer.offer_id
            for s in res.allocated_slots
        }
        self.assertEqual(member_ids, {o.scored.candidate.offer.offer_id for o in offers})
        # slot_index 连续且从 1 开始
        self.assertEqual([s.slot_index for s in res.allocated_slots], [1, 2, 3, 4, 5, 6])

    def test_reconciler_recomputes_metrics_on_final_slate_with_warn(self) -> None:
        """对账回执按最终榜单重算熵值/品牌覆盖/档位核验，放宽同店连排降级为 WARN 而非 ERROR。"""
        offers = [
            _cal("A1", "H1", "ChainX", "lujiazui", "economy", 400, 0.80, "standard_queen"),
            _cal("A2", "H1", "ChainX", "lujiazui", "comfort", 500, 0.79),
            _cal("A3", "H1", "ChainX", "lujiazui", "upscale", 600, 0.78, "executive_king"),
            _cal("B1", "H2", "ChainY", "zhangjiang", "economy", 420, 0.70),
            _cal("B2", "H3", "ChainZ", "jingan", "comfort", 560, 0.69),
            _cal("B3", "H4", "ChainW", "xujiahui", "upscale", 610, 0.68),
        ]
        spread = _spread(offers, self.cfg)
        itinerary = _itinerary(requested_slots=6)
        res = PolicyCapperService(spread_config=self.cfg).enforce_and_allocate(
            itinerary, spread,
            tier_weights_override={"economy": 1, "comfort": 1, "upscale": 1},
        )
        # 用最小桩件构造对账：freshness/calibration 仅用于泄漏计数，这里给空批次
        from hotel_offer_rank.rate_freshness import RateFreshnessBatch, WelfordRateDistribution
        from hotel_offer_rank.calibration_head import CalibrationBatch as CB
        fresh = RateFreshnessBatch(
            rate_revision=1, fresh_candidates=(), dropped_offers=(),
            rate_distribution=WelfordRateDistribution(0, 0.0, 0.0, 0.0, True),
        )
        cal_batch = CB("REQ-GUARD-1", 1.5, (), (), None)
        receipt = StayReconcilerService().reconcile(
            itinerary, fresh, cal_batch, res, persist=False
        )
        audit = receipt.final_slate_audit
        self.assertIsNotNone(audit)
        self.assertTrue(audit.tier_verified)
        self.assertEqual(audit.actual_tier_slots, res.actual_tier_slots)
        self.assertEqual(audit.distinct_hotels, 4)
        self.assertGreater(audit.district_entropy, 0.0)
        self.assertGreater(audit.chain_coverage_ratio, 0.0)
        self.assertEqual(audit.single_hotel_relaxed_slots, 2)
        # 放宽场景：WARN 且整体仍通过（无 ERROR）
        codes = {f.code for f in receipt.findings}
        self.assertIn("SAME_HOTEL_STREAK_RELAXED", codes)
        self.assertNotIn("SAME_HOTEL_STREAK_VIOLATION", codes)
        self.assertTrue(receipt.passed_all_checks)


if __name__ == "__main__":
    unittest.main()
