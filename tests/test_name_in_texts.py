from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reclaim.api import app as api_app
from reclaim.config import Config

SRC = Path(__file__).resolve().parents[1] / "src" / "reclaim"

# The product's name, or the command the user types, spelled out in a text. Names of files,
# headers, packages and modules ("X-Reclaim-...", ".reclaim-moved", "reclaim.cli") do not match.
SPELLED_OUT = re.compile(
    r"(?<![\w./*\\-])(?:Reclaim(?![\w/*-]|\.\w)|reclaim(?=[ :`'\"),*]|\.exe|\.?$|\.\s))"
)

ALLOWED = {
    "identity.py": "Reclaim",  # which name is the installed app's, whatever PRODUCT_NAME says
    "branding.py": "Reclaim",  # the one place
    "ai/labeling_app.py": "Gold-Set Labeling",  # a developer's tool, not in the installer
    "cli.py": "exact_duplicate reclaim estimate",  # the verb
    "api/service.py": "reclaim",  # the Python package, whose version it asks for
    "procscan.py": "reclaim*",  # copies from before a new name, beside the current one
}


def _allowed(name: str, text: str) -> bool:
    allowed = ALLOWED.get(name)
    # A short exception must be the whole text, or it would excuse any sentence with the name.
    return allowed is not None and (allowed == text or (" " in allowed and allowed in text))


def _texts(path: Path) -> list[tuple[int, str]]:
    """Every string, but not the docstrings; those of a function registered as an assistant's
    tool or a web address, and of an answer's model, do count: they are its description."""
    tree = ast.parse(path.read_text("utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and not re.search(
            r"\b(?:mcp\.tool|(?:router|app)\.(?:get|post|put|delete))\b",
            " ".join(ast.unparse(d) for d in getattr(node, "decorator_list", [])),
        )
        and not (isinstance(node, ast.ClassDef) and path.name == "schemas.py")
    }
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def test_no_text_spells_the_products_name_out() -> None:
    """A renamed app must not call itself by its old name, nor tell the user to run a command that
    is not there any more. Use `branding.PRODUCT_NAME` or `branding.COMMAND_NAME`."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        name = path.relative_to(SRC).as_posix()
        for line, text in _texts(path):
            if SPELLED_OUT.search(text) and not _allowed(name, text):
                found.append(f"{name}:{line}: {text[:90]!r}")
    assert found == []


def test_no_text_shows_the_name_of_the_constant() -> None:
    """A string that lost its `f` would show the user `{PRODUCT_NAME}`."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for line, text in _texts(path):
            if re.search(r"\{(?:\w+\.)?(?:PRODUCT_NAME|COMMAND_NAME)\}", text):
                found.append(f"{path.relative_to(SRC).as_posix()}:{line}: {text[:90]!r}")
    assert found == []


def test_the_scan_sees_what_it_should() -> None:
    for text in ("Open Reclaim.", "run `reclaim undo x`", "Reclaim's window", "reclaim scan: 3"):
        assert SPELLED_OUT.search(text), text
    for text in ("(reclaim.exe)", "reclaim ", "`reclaim`", "run reclaim.", "reclaim --json"):
        assert SPELLED_OUT.search(text), text
    for text in (
        "X-Reclaim-CSRF-Token",
        ".reclaim-moved",
        "reclaim.cli",
        "reclaimable",
        "a/reclaim",
    ):
        assert not SPELLED_OUT.search(text), text


def _dashboard(tmp_path: Path) -> TestClient:
    app = api_app.create_app(
        db_path=tmp_path / "index.sqlite3",
        config=Config(),
        config_path=tmp_path / "config.toml",
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "vault" / "manifest.jsonl",
        log_path=tmp_path / "app.log",
    )
    return TestClient(app)


def test_the_dashboard_page_carries_another_name_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_app, "PRODUCT_NAME", "Testname")
    monkeypatch.setattr(api_app, "COMMAND_NAME", "testname")
    page = _dashboard(tmp_path).get("/").text
    assert "<title>Testname — Disk Cleanup</title>" in page
    assert '<meta name="app-command" content="testname" />' in page
    page = re.sub(r"<!--.*?-->", "", page, flags=re.DOTALL)
    assert [page[m.start() - 40 : m.end() + 20] for m in SPELLED_OUT.finditer(page)] == []


def test_the_name_is_text_on_the_page_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_app, "PRODUCT_NAME", 'A&B"<i>')
    page = _dashboard(tmp_path).get("/").text
    assert "<title>A&amp;B&#34;&lt;i&gt;" in page and 'B"<i>' not in page
    assert "product_name" not in page and "command_name" not in page


def test_the_page_carries_what_the_script_reads(tmp_path: Path) -> None:
    page = _dashboard(tmp_path).get("/").text
    script = (SRC / "api" / "static" / "app.js").read_text("utf-8")
    asked = re.findall(r"""meta\[name="([^"]+)"\]""", script)
    assert {"app-name", "app-command"} <= set(asked)
    assert [name for name in asked if f'<meta name="{name}"' not in page] == []


def test_a_browser_asks_again_for_the_script_after_an_update(tmp_path: Path) -> None:
    client = _dashboard(tmp_path)
    first = client.get("/static/app.js")
    assert first.status_code == 200 and first.headers["cache-control"] == "no-cache"
    again = client.get("/static/app.js", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"


def test_a_text_in_quotes_shows_no_placeholder() -> None:
    """`"${APP_NAME}"` in plain quotes would show just that."""
    for script in sorted((SRC / "api" / "static").glob("*.js")):
        for line in script.read_text("utf-8").splitlines():
            outside = re.sub(r"`[^`]*`", "", line)
            assert not re.search(r"""["'][^"'`]*\$\{APP_(?:NAME|COMMAND)\}""", outside), line


@pytest.mark.parametrize("name", ["app.js", "categories.js", "treemap.js"])
def test_the_dashboards_script_does_not_spell_the_name_out(name: str) -> None:
    script = (SRC / "api" / "static" / name).read_text("utf-8")
    found = [
        f"{number}: {line.strip()[:90]}"
        for number, line in enumerate(script.splitlines(), 1)
        if not line.lstrip().startswith(("//", "*", "/*"))
        and SPELLED_OUT.search(re.sub(r"\s//\s.*", "", line))
    ]
    assert found == []
