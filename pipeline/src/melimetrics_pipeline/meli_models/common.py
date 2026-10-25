from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]


class MeliApiModel(BaseModel):
    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        populate_by_name=True,
        validate_assignment=True,
    )


def _external_id(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("meli_external_id_invalid")
    normalized = str(value).strip()
    if not normalized:
        raise ValueError("meli_external_id_empty")
    return normalized


def _decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("meli_decimal_invalid")
    try:
        decimal = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("meli_decimal_invalid") from error
    if not decimal.is_finite() or len(decimal.as_tuple().digits) > 38:
        raise ValueError("meli_decimal_invalid")
    return decimal


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("meli_timestamp_timezone_required")
    return value.astimezone(UTC)


def _non_negative_int(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("meli_integer_invalid")
    if isinstance(value, str):
        if not value.strip().isdigit():
            raise ValueError("meli_integer_invalid")
        value = int(value.strip())
    if not isinstance(value, int) or value < 0:
        raise ValueError("meli_integer_invalid")
    return value


def _positive_int(value: object) -> int:
    parsed = _non_negative_int(value)
    if parsed == 0:
        raise ValueError("meli_positive_integer_required")
    return parsed


type ExternalId = Annotated[
    str,
    BeforeValidator(_external_id),
    Field(min_length=1, max_length=120),
]
type MeliDecimal = Annotated[Decimal, BeforeValidator(_decimal)]
type UtcDateTime = Annotated[datetime, AfterValidator(_utc)]
type NonNegativeInt = Annotated[int, BeforeValidator(_non_negative_int), Field(ge=0)]
type PositiveInt = Annotated[int, BeforeValidator(_positive_int), Field(gt=0)]


class MeliHttpResult(MeliApiModel):
    data: JsonValue
    status_code: int = Field(alias="statusCode", ge=200, le=299)
    content_missing: tuple[str, ...] = Field(default=(), alias="contentMissing")
    received_at: UtcDateTime = Field(alias="receivedAt")
