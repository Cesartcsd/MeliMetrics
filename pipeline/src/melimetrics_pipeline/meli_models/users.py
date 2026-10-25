from .common import ExternalId, MeliApiModel, MeliDecimal, NonNegativeInt, UtcDateTime


class MeliReputationRatings(MeliApiModel):
    negative: MeliDecimal | None = None
    neutral: MeliDecimal | None = None
    positive: MeliDecimal | None = None


class MeliReputationTransactions(MeliApiModel):
    canceled: NonNegativeInt | None = None
    completed: NonNegativeInt | None = None
    period: str | None = None
    ratings: MeliReputationRatings | None = None
    total: NonNegativeInt | None = None


class MeliReputationExcludedMetric(MeliApiModel):
    real_value: NonNegativeInt | None = None
    real_rate: MeliDecimal | None = None


class MeliReputationMetric(MeliApiModel):
    period: str | list[str] | None = None
    rate: MeliDecimal | None = None
    value: NonNegativeInt | None = None
    completed: NonNegativeInt | None = None
    excluded: MeliReputationExcludedMetric | None = None


class MeliReputationMetrics(MeliApiModel):
    sales: MeliReputationMetric | None = None
    claims: MeliReputationMetric | None = None
    delayed_handling_time: MeliReputationMetric | None = None
    cancellations: MeliReputationMetric | None = None


class MeliSellerReputation(MeliApiModel):
    level_id: str | None = None
    power_seller_status: str | None = None
    real_level: str | None = None
    protection_end_date: UtcDateTime | None = None
    transactions: MeliReputationTransactions | None = None
    metrics: MeliReputationMetrics | None = None


class MeliUser(MeliApiModel):
    id: ExternalId
    nickname: str | None = None
    site_id: str | None = None
    country_id: str | None = None
    seller_reputation: MeliSellerReputation | None = None
