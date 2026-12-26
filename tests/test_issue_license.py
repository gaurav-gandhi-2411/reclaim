"""The owner's key-issuing tool: a beta tester's key is Pro, lasts a year, and then stops."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from reclaim import licensing
from reclaim.licensing import Edition, Feature, Invalid, License, verify_license

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import issue_license as tool


def _public(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out.split()[-1]


def test_a_beta_testers_key_is_pro_for_one_year(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pem = tmp_path / "signing.pem"
    assert tool.main(["keygen", "--private-key", str(pem)]) == 0
    public = _public(capsys)
    assert tool.main(["issue", "--private-key", str(pem), "--licensee", "T-017"]) == 0
    printed = capsys.readouterr()
    text = printed.out.strip()
    assert "will reject the license key" in printed.err  # the product ships a placeholder key

    today = datetime.now(UTC).date()
    lic = verify_license(text, now=today, public_key_hex=public)
    assert isinstance(lic, License)
    assert (lic.edition, lic.licensee) == (Edition.PRO, "T-017")
    assert lic.features == {f for f in Feature if not f.value.startswith("team_")}
    assert lic.expires == tool.add_months(today, 12)
    assert isinstance(verify_license(text, now=lic.expires, public_key_hex=public), License)
    after = lic.expires + timedelta(days=1)
    assert verify_license(text, now=after, public_key_hex=public) == Invalid(
        "This license has expired."
    )
    # and it opens nothing against the key the product ships today
    assert isinstance(verify_license(text, now=today), Invalid)


def test_the_private_key_may_not_live_in_the_repository(tmp_path: Path) -> None:
    # The other checkout stands for a worktree beside this one, whose .git is a file.
    other = tmp_path / "other"
    (other / "docs").mkdir(parents=True)
    (other / ".git").write_text("gitdir: elsewhere")
    here = tool.ROOT / "signing.pem"
    for inside in (str(here), "\\\\?\\" + str(here), str(other / "docs" / "signing.pem")):
        with pytest.raises(SystemExit, match="inside a repository"):
            tool.main(["keygen", "--private-key", inside])
        assert not Path(inside).exists()


def test_an_existing_private_key_is_never_overwritten(tmp_path: Path) -> None:
    pem = tmp_path / "signing.pem"
    tool.main(["keygen", "--private-key", str(pem)])
    before = pem.read_bytes()
    with pytest.raises(FileExistsError):
        tool.main(["keygen", "--private-key", str(pem)])
    assert pem.read_bytes() == before


@pytest.mark.parametrize(
    ("start", "months", "end"),
    [
        (date(2027, 2, 1), 12, date(2028, 2, 1)),
        (date(2028, 2, 29), 12, date(2029, 2, 28)),
        (date(2027, 1, 31), 1, date(2027, 2, 28)),
        (date(2027, 12, 31), 2, date(2028, 2, 29)),
        (date(2027, 12, 5), 1, date(2028, 1, 5)),
    ],
)
def test_months_end_on_a_real_day(start: date, months: int, end: date) -> None:
    assert tool.add_months(start, months) == end


def test_no_expiry_must_be_asked_for(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pem = tmp_path / "signing.pem"
    tool.main(["keygen", "--private-key", str(pem)])
    public = _public(capsys)
    base = ["issue", "--private-key", str(pem), "--licensee", "x"]
    tool.main([*base, "--no-expiry"])
    lic = verify_license(capsys.readouterr().out.strip(), public_key_hex=public)
    assert isinstance(lic, License) and lic.expires is None
    with pytest.raises(SystemExit):
        tool.main([*base, "--months", "0"])
    with pytest.raises(SystemExit):
        tool.main([*base, "--months", "100000"])
    with pytest.raises(SystemExit):
        tool.main([*base, "--licensee", " "])


def test_the_product_never_imports_the_issuing_tool() -> None:
    assert licensing.BETA_ALL_UNLOCKED is True
    for path in (tool.ROOT / "src").rglob("*.py"):
        assert "issue_license" not in path.read_text(encoding="utf-8")


def test_no_warning_when_the_signing_key_is_the_products(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = tmp_path / "signing.pem"
    tool.main(["keygen", "--private-key", str(pem)])
    monkeypatch.setattr(licensing, "PUBLIC_KEY_HEX", _public(capsys))
    tool.main(["issue", "--private-key", str(pem), "--licensee", "T-017"])
    assert capsys.readouterr().err == ""
