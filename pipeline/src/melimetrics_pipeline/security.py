import base64
import hashlib
import hmac
import time
from dataclasses import dataclass


class SignatureError(ValueError):
    pass


@dataclass(frozen=True)
class VerifiedSignature:
    nonce: str
    nonce_hash: str
    key_id: str


def body_hash(body: bytes) -> str:
    return base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")


def canonical_request(
    method: str, path: str, timestamp: str, nonce: str, payload: bytes, audience: str
) -> str:
    return "\n".join((method.upper(), path, timestamp, nonce, body_hash(payload), audience))


def sign(secret: str, canonical: str) -> str:
    return (
        base64.urlsafe_b64encode(
            hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).digest()
        )
        .decode("ascii")
        .rstrip("=")
    )


def verify_signature(
    *,
    method: str,
    path: str,
    body: bytes,
    signature: str | None,
    timestamp: str | None,
    nonce: str | None,
    audience: str | None,
    key_id: str | None,
    current_secret: str,
    previous_secret: str | None,
    expected_audience: str = "melimetrics-pipeline",
    clock_skew_seconds: int = 300,
) -> VerifiedSignature:
    if not signature or not timestamp or not nonce or not audience or not key_id:
        raise SignatureError("signature_headers_required")
    if audience != expected_audience or key_id not in {"current", "previous"}:
        raise SignatureError("signature_audience_or_key_invalid")
    try:
        timestamp_value = int(timestamp)
    except ValueError as error:
        raise SignatureError("signature_timestamp_invalid") from error
    if abs(time.time() - timestamp_value) > clock_skew_seconds:
        raise SignatureError("signature_timestamp_expired")
    secret = current_secret if key_id == "current" else previous_secret
    if not secret:
        raise SignatureError("signature_key_unavailable")
    expected = sign(secret, canonical_request(method, path, timestamp, nonce, body, audience))
    if not hmac.compare_digest(expected, signature):
        raise SignatureError("signature_invalid")
    return VerifiedSignature(
        nonce=nonce, nonce_hash=hashlib.sha256(nonce.encode("utf-8")).hexdigest(), key_id=key_id
    )
