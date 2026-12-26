from __future__ import annotations

# Owner-only tool: makes the signing key and issues license keys (ADR-0051). Never shipped.
#   python scripts/issue_license.py keygen --private-key D:/keys/signing.pem
#   python scripts/issue_license.py issue  --private-key D:/keys/signing.pem --licensee "T-017"
# `issue` makes a Pro key valid for one year unless told otherwise, which is what beta testers get
# (owner decision, 26 Dec 2026). The key is checked with the product's own verifier before it is
# printed. The private key stays outside every repository: such a path is refused. Nothing here
# touches the network, and no key does anything while licensing.BETA_ALL_UNLOCKED is True.
import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from reclaim import licensing  # noqa: E402

PRO_FEATURES = tuple(f for f in licensing.Feature if not f.value.startswith("team_"))


def add_months(day: date, months: int) -> date:
    """The same day `months` later, or the last day of a shorter month (31 Jan + 1 = 28/29 Feb)."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    for d in range(day.day, 27, -1):
        try:
            return date(year, month + 1, d)
        except ValueError:
            continue
    return date(year, month + 1, min(day.day, 28))


def outside_repo(path: Path) -> Path:
    """Refuses a path in this or any other checkout: a worktree next to this one pushes to the same
    public repository."""
    plain = Path(str(path).removeprefix("\\\\?\\")).resolve()
    if plain.is_relative_to(ROOT) or any((d / ".git").exists() for d in plain.parents):
        raise SystemExit(f"refused: {path} is inside a repository; keep the private key outside")
    return plain


def keygen(path: Path) -> str:
    """Writes a new private key (never over an existing file) and returns the public key in hex."""
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with path.open("xb") as fh:
        fh.write(pem)
    return public_hex(key)


def public_hex(key: Ed25519PrivateKey) -> str:
    raw = serialization.Encoding.Raw, serialization.PublicFormat.Raw
    return key.public_key().public_bytes(*raw).hex()


def issue(
    key: Ed25519PrivateKey, licensee: str, *, edition: str, months: int | None, today: date
) -> str:
    """A signed license key; `months=None` never expires. Raises if the product would reject it."""
    chosen = licensing.Edition(edition)
    features = PRO_FEATURES if chosen is licensing.Edition.PRO else tuple(licensing.Feature)
    payload = json.dumps(
        {
            "product": licensing.PRODUCT_ID,
            "edition": chosen.value,
            "licensee": licensee,
            "issued": today.isoformat(),
            "expires": None if months is None else add_months(today, months).isoformat(),
            "features": [f.value for f in features],
        },
        separators=(",", ":"),
    ).encode()
    text = licensing.encode_key(payload, key.sign(payload))
    result = licensing.verify_license(text, now=today, public_key_hex=public_hex(key))
    if isinstance(result, licensing.Invalid):
        raise SystemExit(f"refused: the product would reject this key: {result.reason}")
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Issue offline license keys (owner only).")
    sub = ap.add_subparsers(dest="action", required=True)
    make = sub.add_parser("keygen", help="create the signing key and print its public half")
    make.add_argument("--private-key", type=Path, required=True)
    new = sub.add_parser("issue", help="print a license key")
    new.add_argument("--private-key", type=Path, required=True)
    new.add_argument("--licensee", required=True, help="stored in the key; a tester id is enough")
    new.add_argument("--edition", choices=[e.value for e in licensing.Edition], default="pro")
    term = new.add_mutually_exclusive_group()
    term.add_argument("--months", type=int, default=12, help="how long it is valid (default 12)")
    term.add_argument("--no-expiry", action="store_true")
    args = ap.parse_args(argv)
    path = outside_repo(args.private_key)
    if args.action == "keygen":
        print(f"public key (licensing.PUBLIC_KEY_HEX): {keygen(path)}")
        return 0
    if not args.no_expiry and not 1 <= args.months <= 120:
        ap.error("--months must be between 1 and 120")
    if not args.licensee.strip():
        ap.error("--licensee must not be empty")
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("refused: not an Ed25519 private key")
    months = None if args.no_expiry else args.months
    today = datetime.now(UTC).date()
    if public_hex(key) != licensing.PUBLIC_KEY_HEX:
        print(
            "warning: this signing key does not belong to licensing.PUBLIC_KEY_HEX. "
            "The product as it is now will reject the license key below.",
            file=sys.stderr,
        )
    print(issue(key, args.licensee, edition=args.edition, months=months, today=today))
    return 0


if __name__ == "__main__":
    from hard_exclusion import require_ready

    require_ready(*sys.argv[1:])
    raise SystemExit(main())
