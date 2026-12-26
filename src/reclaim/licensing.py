"""Offline license keys for the future Pro/Team editions (ADR-0051). INERT in this release.

Nothing in the product imports this module for gating: `tests/test_licensing.py` pins that.
While `BETA_ALL_UNLOCKED` is True, `entitlements()` returns every feature whatever key is given.

Key format: ``<payload>.<signature>``, both base64url without padding. The payload is UTF-8 JSON
``{"product", "edition", "licensee", "issued", "expires", "features"}``; the signature is Ed25519
over the raw payload bytes, checked against `PUBLIC_KEY_HEX`. Verification is local: no network
call, no telemetry, no license server. Keys are signed with a private key that never lives in this
repository (a test generates a throwaway one).

The signature check uses `cryptography`, in uv.lock only transitively (mcp -> pyjwt[crypto]).
It is imported lazily; a missing library makes every key Invalid (fail closed), so the core
runs without it. Promoting it to a direct dependency is an owner decision recorded in ADR-0051.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any

# Signed into every key, so it is neutral on purpose: a rename must not invalidate issued keys.
PRODUCT_ID = "disk-cleaner"

# Flip to False only when paid editions ship (after the beta gates pass, roadmap D6). While True,
# `entitlements()` ignores the key entirely.
BETA_ALL_UNLOCKED = True

# PLACEHOLDER public key: its private half was generated and discarded, so no key signed for
# release can verify against it. Replace with the real release public key before gating anything.
PUBLIC_KEY_HEX = "cbcd197f36d18b0494e60511747bb238621537b104bb80831dc192d5d4af08ab"

# A key is issued on the owner's date and checked against UTC, so it may read as issued
# tomorrow. Further ahead means this PC's clock is wrong, and then the expiry cannot be
# trusted either.
_ISSUED_SKEW = timedelta(days=1)


class Feature(StrEnum):
    """Paid capabilities (the boundary is in docs/open-core.md). Core features are never listed."""

    RELOCATE = "relocate"
    GROWTH_FORECAST = "growth_forecast"
    CAUSE_ALERTS = "cause_alerts"
    WEEKLY_DIGEST = "weekly_digest"
    ASSISTANT_CONTROL = "assistant_control"
    AGENT_LEFTOVERS = "agent_leftovers"
    TEAM_POLICY = "team_policy"
    TEAM_REPORTING = "team_reporting"


class Edition(StrEnum):
    PRO = "pro"
    TEAM = "team"


@dataclass(frozen=True)
class License:
    """A license whose signature, product and dates all checked out."""

    product: str
    edition: Edition
    licensee: str
    issued: date
    expires: date | None
    features: frozenset[Feature]


@dataclass(frozen=True)
class Invalid:
    """A key that was rejected; `reason` is safe to show the user."""

    reason: str


def _b64url_decode(text: str) -> bytes:
    """Strict: `urlsafe_b64decode` silently skips characters outside the alphabet."""
    padded = text + "=" * (-len(text) % 4)
    return base64.b64decode(padded, altchars=b"-_", validate=True)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def encode_key(payload: bytes, signature: bytes) -> str:
    """The key text for a signed payload (used by the owner's issuing tool)."""
    return f"{_b64url_encode(payload)}.{_b64url_encode(signature)}"


def _signature_ok(payload: bytes, signature: bytes, public_key_hex: str) -> bool | None:
    """True/False for a checked signature; None when the crypto library is unavailable."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )
    except ImportError:
        return None
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).verify(signature, payload)
    except (InvalidSignature, ValueError):
        return False
    return True


def _parse_payload(raw: bytes) -> License | Invalid:
    try:
        data: Any = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return Invalid("The license payload is not an object.")
        if data["product"] != PRODUCT_ID:
            return Invalid("This license is for a different product.")
        edition = Edition(data["edition"])
        expires_raw = data.get("expires")
        features_raw = data["features"]
        if not isinstance(features_raw, list):
            return Invalid("The license feature list is malformed.")
        return License(
            product=data["product"],
            edition=edition,
            licensee=str(data["licensee"]),
            issued=date.fromisoformat(data["issued"]),
            expires=None if expires_raw is None else date.fromisoformat(expires_raw),
            features=frozenset(Feature(f) for f in features_raw),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, RecursionError):
        return Invalid("The license payload is malformed.")
    except ValueError:
        # Unknown edition/feature value or a bad date: an unknown feature is rejected rather than
        # ignored, so a key from a newer version never half-works.
        return Invalid("The license contains an unknown edition or feature, or a bad date.")


def verify_license(
    text: str, *, now: date | None = None, public_key_hex: str = PUBLIC_KEY_HEX
) -> License | Invalid:
    """Check a license key offline. Never raises, whatever `text` is; never touches the
    network. The payload is parsed only after its signature checked out."""
    if not isinstance(text, str):
        return Invalid("The license key is not in the expected format.")
    parts = text.strip().split(".")
    if len(parts) != 2 or not all(parts):
        return Invalid("The license key is not in the expected format.")
    try:
        payload, signature = _b64url_decode(parts[0]), _b64url_decode(parts[1])
    except (binascii.Error, ValueError):
        return Invalid("The license key is not valid base64.")
    checked = _signature_ok(payload, signature, public_key_hex)
    if checked is None:
        return Invalid("License verification is unavailable on this install.")
    if not checked:
        return Invalid("The license signature does not match.")
    parsed = _parse_payload(payload)
    if isinstance(parsed, Invalid):
        return parsed
    today = now or datetime.now(UTC).date()
    if parsed.expires is not None and parsed.expires < parsed.issued:
        return Invalid("The license dates are malformed.")
    if parsed.issued > today + _ISSUED_SKEW:
        return Invalid("This license starts in the future. Is this PC's date right?")
    if parsed.expires is not None and parsed.expires < today:
        return Invalid("This license has expired.")
    return parsed


def entitlements(
    text: str | None = None, *, now: date | None = None, public_key_hex: str = PUBLIC_KEY_HEX
) -> set[Feature]:
    """The paid features currently unlocked. Every feature while `BETA_ALL_UNLOCKED`."""
    if BETA_ALL_UNLOCKED:
        return set(Feature)
    if not text:
        return set()
    result = verify_license(text, now=now, public_key_hex=public_key_hex)
    return set(result.features) if isinstance(result, License) else set()
