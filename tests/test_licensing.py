"""ADR-0051: the offline license scaffold works, is inert, and no private key is committed."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from reclaim import licensing
from reclaim.licensing import Edition, Feature, Invalid, License, entitlements, verify_license

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2027, 1, 15)

# Generated per test run, never written to disk or committed.
_PRIVATE = Ed25519PrivateKey.generate()
_PUBLIC_HEX = (
    _PRIVATE.public_key()
    .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    .hex()
)


def _payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "product": licensing.PRODUCT_ID,
        "edition": "pro",
        "licensee": "Test User",
        "issued": "2027-01-01",
        "expires": "2028-01-01",
        "features": ["relocate", "weekly_digest"],
    }
    data.update(overrides)
    return data


def _sign(payload: bytes, key: Ed25519PrivateKey = _PRIVATE) -> str:
    return f"{licensing._b64url_encode(payload)}.{licensing._b64url_encode(key.sign(payload))}"


def _key(**overrides: Any) -> str:
    return _sign(json.dumps(_payload(**overrides)).encode())


def _verify(text: str) -> License | Invalid:
    return verify_license(text, now=TODAY, public_key_hex=_PUBLIC_HEX)


def test_valid_key_verifies() -> None:
    result = _verify(_key())
    assert isinstance(result, License)
    assert result.edition is Edition.PRO
    assert result.features == {Feature.RELOCATE, Feature.WEEKLY_DIGEST}
    assert result.expires == date(2028, 1, 1)


def test_key_without_expiry_is_perpetual() -> None:
    assert isinstance(_verify(_key(expires=None)), License)


def test_tampered_payload_is_rejected() -> None:
    body, sig = _key().split(".")
    forged = json.dumps(_payload(features=["team_policy"])).encode()
    result = _verify(f"{licensing._b64url_encode(forged)}.{sig}")
    assert result == Invalid("The license signature does not match.")
    assert body != licensing._b64url_encode(forged)


def test_tampered_signature_is_rejected() -> None:
    body, sig = _key().split(".")
    raw = bytearray(licensing._b64url_decode(sig))
    raw[0] ^= 0xFF
    result = _verify(f"{body}.{licensing._b64url_encode(bytes(raw))}")
    assert isinstance(result, Invalid)


def test_key_signed_by_another_key_is_rejected() -> None:
    other = Ed25519PrivateKey.generate()
    assert isinstance(_verify(_sign(json.dumps(_payload()).encode(), other)), Invalid)


def test_expired_key_is_rejected() -> None:
    result = _verify(_key(expires="2027-01-14"))
    assert result == Invalid("This license has expired.")


def test_key_expiring_today_is_still_valid() -> None:
    assert isinstance(_verify(_key(expires="2027-01-15")), License)


def test_unknown_feature_is_rejected() -> None:
    assert isinstance(_verify(_key(features=["relocate", "time_travel"])), Invalid)


def test_unknown_edition_is_rejected() -> None:
    assert isinstance(_verify(_key(edition="enterprise")), Invalid)


def test_wrong_product_is_rejected() -> None:
    assert _verify(_key(product="some-other-product")) == Invalid(
        "This license is for a different product."
    )


@pytest.mark.parametrize(
    "text",
    ["", "no-dot", "a.b.c", ".sig", "payload.", "!!!.???", "%%%.%%%"],
)
def test_malformed_key_text_is_rejected_without_raising(text: str) -> None:
    assert isinstance(_verify(text), Invalid)


@pytest.mark.parametrize("text", [None, b"a.b", 7, ["a.b"]])
def test_a_key_that_is_not_text_is_rejected_without_raising(text: Any) -> None:
    assert isinstance(_verify(text), Invalid)


def test_characters_outside_the_alphabet_are_not_ignored() -> None:
    body, sig = _key().split(".")
    assert _verify(f"{body[:5]}!{body[5:]}.{sig}") == Invalid(
        "The license key is not valid base64."
    )


def test_a_deeply_nested_signed_payload_is_rejected_without_raising() -> None:
    assert isinstance(_verify(_sign(b"[" * 200_000)), Invalid)


def test_a_key_from_the_future_is_rejected_but_a_time_zone_is_not() -> None:
    assert isinstance(_verify(_key(issued="2027-01-16")), License)  # already tomorrow elsewhere
    assert "future" in _verify(_key(issued="2027-01-17")).reason  # type: ignore[union-attr]
    backwards = _verify(_key(issued="2027-01-16", expires="2027-01-15"))
    assert backwards == Invalid("The license dates are malformed.")  # not merely expired


def test_without_the_crypto_library_no_key_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives.asymmetric.ed25519", None)
    assert _verify(_key()) == Invalid("License verification is unavailable on this install.")


def test_the_payload_is_not_parsed_before_its_signature_checked_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed: list[bytes] = []
    monkeypatch.setattr(licensing, "_parse_payload", parsed.append)
    body, sig = _key().split(".")
    raw = bytearray(licensing._b64url_decode(sig))
    raw[0] ^= 0xFF
    assert isinstance(_verify(f"{body}.{licensing._b64url_encode(bytes(raw))}"), Invalid)
    assert parsed == []


def test_validly_signed_but_malformed_json_is_rejected() -> None:
    assert isinstance(_verify(_sign(b"not json")), Invalid)
    assert isinstance(_verify(_sign(b"[1, 2]")), Invalid)
    assert isinstance(_verify(_sign(b'{"product": "%s"}' % licensing.PRODUCT_ID.encode())), Invalid)
    assert isinstance(_verify(_sign(json.dumps(_payload(features="relocate")).encode())), Invalid)
    assert isinstance(_verify(_sign(json.dumps(_payload(issued="yesterday")).encode())), Invalid)


def test_placeholder_public_key_rejects_test_keys() -> None:
    # Nothing signed in a test can unlock anything against the shipped placeholder key.
    assert isinstance(verify_license(_key(), now=TODAY), Invalid)


def test_beta_switch_is_on_and_unlocks_every_feature_whatever_the_key() -> None:
    assert licensing.BETA_ALL_UNLOCKED is True
    everything = set(Feature)
    assert entitlements() == everything
    assert entitlements("garbage") == everything
    assert entitlements(_key(features=[]), public_key_hex=_PUBLIC_HEX) == everything


def test_with_beta_off_only_a_valid_key_unlocks_its_features(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(licensing, "BETA_ALL_UNLOCKED", False)
    assert entitlements() == set()
    assert entitlements("garbage") == set()
    got = entitlements(_key(), now=TODAY, public_key_hex=_PUBLIC_HEX)
    assert got == {Feature.RELOCATE, Feature.WEEKLY_DIGEST}
    assert entitlements(_key(expires="2020-01-01"), now=TODAY, public_key_hex=_PUBLIC_HEX) == set()


def test_no_module_imports_licensing_yet() -> None:
    """Inertness: nothing gates on licensing until a later, owner-approved change."""
    offenders: list[str] = []
    for path in (ROOT / "src" / "reclaim").rglob("*.py"):
        if path.name == "licensing.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
                if node.level and node.module is None:
                    names = [a.name for a in node.names]
            if any(n == "licensing" or n.endswith(".licensing") for n in names):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_no_private_key_material_is_tracked() -> None:
    # Built in pieces so this file does not contain the marker it searches for.
    # Matches every PEM flavour (PKCS8, OpenSSH, RSA, EC) by the shared tail of the header.
    markers = [b"-----BEGIN ", b"PRIVATE " + b"KEY-----"]
    listed = subprocess.run(  # noqa: S603
        ["git", "-C", str(ROOT), "ls-files", "-z"],  # noqa: S607
        capture_output=True,
        check=True,
    ).stdout.split(b"\0")
    hits = []
    for rel in filter(None, listed):
        path = ROOT / rel.decode("utf-8")
        if not path.is_file() or path.stat().st_size > 5_000_000:
            continue
        data = path.read_bytes()
        if all(m in data for m in markers):
            hits.append(rel.decode("utf-8"))
    assert hits == []
