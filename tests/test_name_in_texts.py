from __future__ import annotations

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "reclaim"

# The product's name, or the command the user types, spelled out in a text. Names of files,
# headers, packages and modules ("X-Reclaim-...", ".reclaim-moved", "reclaim.cli") do not match.
SPELLED_OUT = re.compile(
    r"(?<![\w./*\\-])(?:Reclaim(?![\w/*-]|\.\w)|reclaim(?=[ :`'\"),*]|\.exe|\.?$|\.\s))"
)

ALLOWED = {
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
