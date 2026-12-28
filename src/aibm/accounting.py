from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext


def require_decimal(value: Decimal, *, nonnegative: bool = True) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("A finite Decimal is required")
    if nonnegative and value < 0:
        raise ValueError("A nonnegative Decimal is required")
    return value


def add_exact(*values: Decimal) -> Decimal:
    if not values:
        return Decimal(0)
    for value in values:
        require_decimal(value, nonnegative=False)
    integer_places = max([0, *(value.adjusted() + 1 for value in values if value)])
    fraction_places = max([0, *(max(-int(value.as_tuple().exponent), 0) for value in values)])
    with localcontext() as context:
        context.prec = max(28, integer_places + fraction_places + len(str(len(values))) + 1)
        return sum(values, Decimal(0))


def multiply_exact(left: Decimal, right: Decimal) -> Decimal:
    require_decimal(left, nonnegative=False)
    require_decimal(right, nonnegative=False)
    with localcontext() as context:
        context.prec = max(28, len(left.as_tuple().digits) + len(right.as_tuple().digits))
        return left * right


@dataclass(frozen=True)
class CreditUsage:
    base_used: Decimal
    flex_used: Decimal
    over_allowance: Decimal
    remaining: Decimal


def split_credit_usage(used: Decimal, base: Decimal, flex: Decimal) -> CreditUsage:
    for value in (used, base, flex):
        require_decimal(value)
    total = add_exact(base, flex)
    base_used = min(used, base)
    after_base = max(add_exact(used, base.copy_negate()), Decimal(0))
    return CreditUsage(
        base_used=base_used,
        flex_used=min(after_base, flex),
        over_allowance=max(add_exact(used, total.copy_negate()), Decimal(0)),
        remaining=max(add_exact(total, used.copy_negate()), Decimal(0)),
    )


def credit_usage_value(credits: Decimal, usd_per_credit: Decimal) -> Decimal:
    require_decimal(credits)
    require_decimal(usd_per_credit)
    return multiply_exact(credits, usd_per_credit)


@dataclass(frozen=True)
class BillingPeriod:
    start: datetime
    end: datetime


def calendar_month(instant: datetime) -> BillingPeriod:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("A timezone-aware datetime is required")
    utc = instant.astimezone(UTC)
    start = datetime(utc.year, utc.month, 1, tzinfo=UTC)
    if utc.month == 12:
        end = datetime(utc.year + 1, 1, 1, tzinfo=UTC)
    else:
        end = datetime(utc.year, utc.month + 1, 1, tzinfo=UTC)
    return BillingPeriod(start=start, end=end)
