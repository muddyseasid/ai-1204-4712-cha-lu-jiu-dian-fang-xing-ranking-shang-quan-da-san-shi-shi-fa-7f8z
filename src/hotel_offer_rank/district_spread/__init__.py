"""Public facade for M5 sliding-window MMR district and hotel-chain diversity re-ranking."""

from hotel_offer_rank.district_spread.contracts import (
    DistrictSpreadResult,
    DiversifiedOffer,
    DiversityMetrics,
    SpreadConfig,
)
from hotel_offer_rank.district_spread.mmr_shuffler import (
    compute_slate_metrics,
    constraint_aware_reorder,
    max_consecutive_hotel,
    window_violates_caps,
)
from hotel_offer_rank.district_spread.service import DistrictSpreadService

__all__ = [
    "DistrictSpreadResult",
    "DistrictSpreadService",
    "DiversifiedOffer",
    "DiversityMetrics",
    "SpreadConfig",
    "compute_slate_metrics",
    "constraint_aware_reorder",
    "max_consecutive_hotel",
    "window_violates_caps",
]
