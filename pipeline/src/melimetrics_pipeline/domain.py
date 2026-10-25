from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

Reconciliation = Literal["reconciled", "provisional", "incomplete"]


def money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class FinancialComponents:
    gmv: Decimal
    cancellations: Decimal = Decimal("0")
    returns: Decimal = Decimal("0")
    allowances: Decimal = Decimal("0")
    fees: Decimal | None = None
    shipping: Decimal | None = None
    variable_costs: Decimal | None = None
    cogs: Decimal | None = None


@dataclass(frozen=True)
class FinancialResult:
    net_revenue: Decimal
    contribution_margin: Decimal | None
    reconciliation: Reconciliation
    cost_coverage_percent: Decimal


def calculate_financial_result(parts: FinancialComponents) -> FinancialResult:
    net = money(parts.gmv - parts.cancellations - parts.returns - parts.allowances)
    required = (parts.fees, parts.shipping, parts.variable_costs, parts.cogs)
    coverage = Decimal(sum(value is not None for value in required)) / Decimal(len(required))
    percent = money(coverage * Decimal("100"))
    if coverage < 1:
        return FinancialResult(net, None, "incomplete", percent)
    deductions = sum((value for value in required if value is not None), Decimal("0"))
    return FinancialResult(net, money(net - deductions), "reconciled", percent)


def classify_abc(net_revenues: list[tuple[str, Decimal]]) -> dict[str, Literal["A", "B", "C"]]:
    positive = sorted(
        ((sku, max(value, Decimal("0"))) for sku, value in net_revenues),
        key=lambda item: (-item[1], item[0]),
    )
    total = sum((value for _, value in positive), Decimal("0"))
    if total == 0:
        return {}
    cumulative = Decimal("0")
    result: dict[str, Literal["A", "B", "C"]] = {}
    for sku, value in positive:
        cumulative += value
        ratio = cumulative / total
        result[sku] = "A" if ratio <= Decimal("0.80") else "B" if ratio <= Decimal("0.95") else "C"
    return result


def coverage_days(
    usable_stock: Decimal | None,
    quantity_sold: Decimal,
    covered_days: int,
    lead_time_days: int | None,
) -> Decimal | None:
    if usable_stock is None or quantity_sold <= 0 or covered_days <= 0 or lead_time_days is None:
        return None
    return money(usable_stock / (quantity_sold / Decimal(covered_days)))
