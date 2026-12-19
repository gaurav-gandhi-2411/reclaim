from __future__ import annotations

import builtins
import contextlib
import ctypes
import io
import json
import nt
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import hard_exclusion as hx
import measure_uv_cache as muc

REAL_PREFIXES = hx.EXCLUDED_PREFIXES


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\gaura\ml-projects\fr-en-wt-eval",
        r"C:\Users\gaura\ml-projects\fr-en-wt-eval\.venv\pyvenv.cfg",
        r"C:\Users\gaura\ml-projects\fr-en-transformer",
        r"C:\Users\gaura\ml-projects\fr-en-transformer-staging",
        r"C:\Users\gaura\ml-projects\fr-en-transformer-wt-v022\x",
        r"C:\Users\gaura\ml-projects\intent-router-prep",
        r"C:\Users\gaura\ml-projects\Intent-Router",
        r"c:/users/gaura/ml-projects/INTENT-ROUTER/venv/",
        r"C:\Users\gaura\ml-projects\shipdoc-extract\a\b",
        r"\\?\C:\Users\gaura\ml-projects\fr-en-wt-x\venv",
        r"\\?\C:\Users\gaura\ml-projects\fr-en-wt-x\venv" + "\\",
        "C:/Users/gaura/ml-projects/FR-EN-WT-1/",
        r"D:\anything\deep\shipdoc-extract-old",
    ],
)
def test_is_excluded_true(path: str) -> None:
    assert hx.is_excluded(path)


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\gaura\ml-projects\reclaim",
        r"C:\Users\gaura\ml-projects\reclaim-wt-work\.venv",
        r"C:\Users\gaura\ml-projects\french-notes",
        r"C:\Users\gaura\ml-projects\frontend",
        r"\\?\C:\Users\gaura\AppData\Local\uv\cache",
        r"C:\Users\gaura\ml-projects\my-fr-en-notes",  # prefix must start a component
        "",
    ],
)
def test_is_excluded_false(path: str) -> None:
    assert not hx.is_excluded(path)


def test_is_excluded_checks_every_component_not_only_the_last() -> None:
    assert hx.is_excluded(r"C:\a\fr-en-wt-eval\deeply\nested\file.txt")


def test_is_excluded_makes_no_filesystem_call(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("filesystem touched")

    for name in ("stat", "lstat", "scandir", "listdir", "open"):
        monkeypatch.setattr(os, name, boom)
    assert hx.is_excluded(r"C:\x\fr-en-wt-eval")
    assert not hx.is_excluded(r"C:\x\reclaim")


# ---------------------------------------------------------------- fake tree + instrumentation

SIZES = {"f1": 100, "f2": 200, "f3": 300, "f4": 400, "f5": 500, "f6": 600}


def _mk(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build(tmp: Path) -> dict[str, Path]:
    """Fake home with a uv cache, two normal venvs and three excluded venvs, all hardlinked."""
    home = tmp / "home"
    cache = home / "AppData" / "Local" / "uv" / "cache"
    blobs = {k: _mk(cache / "archive-v0" / k / "blob.bin", "x" * n) for k, n in SIZES.items()}
    ml = home / "ml-projects"
    ok1, ok2 = ml / "reclaim" / ".venv", ml / "other" / "venv"
    bad = [
        ml / "fr-en-fake" / ".venv",
        ml / "intent-router-fake" / "venv",
        ml / "shipdoc-extract-fake" / "sub" / ".venv",
    ]
    for v in (ok1, ok2, *bad):
        _mk(v / "pyvenv.cfg", "home = x")
    links = {
        ok1: ["f1", "f2"],
        ok2: ["f2"],
        bad[0]: ["f3"],
        bad[1]: ["f4"],
        bad[2]: ["f5"],
    }
    for v, names in links.items():
        for n in names:
            dst = v / "Lib" / "site-packages" / f"{n}.bin"
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.link(blobs[n], dst)
    return {"home": home, "cache": cache, "ok1": ok1, "ok2": ok2, "bad0": bad[0]}


class _Recorder:
    def __init__(self) -> None:
        self.paths: list[str] = []
        self.entry_calls: list[tuple[str, str]] = []
        self.apis: list[str] = []

    def add(self, p: Any) -> None:
        with contextlib.suppress(TypeError):  # file descriptors etc. are not paths
            self.paths.append(os.fspath(p))

    def excluded(self, predicate: Any) -> list[str]:
        return [p for p in self.paths if predicate(p)]


class _EntryProxy:
    def __init__(self, entry: os.DirEntry[str], rec: _Recorder) -> None:
        self._e, self._rec = entry, rec
        self.name, self.path = entry.name, entry.path

    def _call(self, what: str, *a: Any, **k: Any) -> Any:
        self._rec.entry_calls.append((what, self.path))
        self._rec.add(self.path)
        return getattr(self._e, what)(*a, **k)

    def stat(self, *a: Any, **k: Any) -> Any:
        return self._call("stat", *a, **k)

    def is_dir(self, *a: Any, **k: Any) -> Any:
        return self._call("is_dir", *a, **k)

    def is_file(self, *a: Any, **k: Any) -> Any:
        return self._call("is_file", *a, **k)

    def is_symlink(self) -> Any:
        return self._call("is_symlink")

    def inode(self) -> Any:
        return self._call("inode")


class _ScanProxy:
    def __init__(self, it: Any, rec: _Recorder) -> None:
        self._it, self._rec = it, rec

    def __iter__(self) -> Iterator[_EntryProxy]:
        return (_EntryProxy(e, self._rec) for e in self._it)

    def __enter__(self) -> _ScanProxy:
        return self

    def __exit__(self, *exc: Any) -> None:
        self._it.close()


@contextmanager
def _instrument() -> Iterator[_Recorder]:
    """Record every path handed to the filesystem entry points (patches undone on exit)."""
    with pytest.MonkeyPatch.context() as mp:
        yield from _instrument_with(mp)


def _instrument_with(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Recorder]:
    rec = _Recorder()
    real = {
        "scandir": os.scandir,
        "stat": os.stat,
        "lstat": os.lstat,
        "os_open": os.open,
        "open": builtins.open,
        "io_open": io.open,
        "nt_stat": nt.stat,
        "isfile": os.path.isfile,
        "islink": os.path.islink,
        "disk_usage": shutil.disk_usage,
        "exists": os.path.exists,
        "isdir": os.path.isdir,
        "listdir": os.listdir,
        "access": os.access,
        "realpath": os.path.realpath,
        "p_stat": Path.stat,
        "p_exists": Path.exists,
        "p_is_dir": Path.is_dir,
        "p_iterdir": Path.iterdir,
    }

    def scandir(path: Any = ".") -> _ScanProxy:
        rec.apis.append("scandir")
        rec.add(path)
        return _ScanProxy(real["scandir"](path), rec)

    def wrap(fn: Any, api: str) -> Any:
        def inner(*a: Any, **k: Any) -> Any:
            rec.apis.append(api)
            if a:
                rec.add(a[0])
            return fn(*a, **k)

        return inner

    kernel32 = ctypes.windll.kernel32
    monkeypatch.setattr(
        kernel32, "GetFileAttributesW", wrap(kernel32.GetFileAttributesW, "GetFileAttributesW")
    )
    # A fresh ctypes.WinDLL('kernel32') loads its own function objects and is NOT covered.
    for fn in ("FindFirstFileW", "CreateFileW"):
        monkeypatch.setattr(kernel32, fn, wrap(getattr(kernel32, fn), fn))
    monkeypatch.setattr(io, "open", wrap(real["io_open"], "io_open"))
    monkeypatch.setattr(nt, "stat", wrap(real["nt_stat"], "nt_stat"))
    monkeypatch.setattr(os.path, "isfile", wrap(real["isfile"], "isfile"))
    monkeypatch.setattr(os.path, "islink", wrap(real["islink"], "islink"))
    monkeypatch.setattr(shutil, "disk_usage", wrap(real["disk_usage"], "disk_usage"))
    monkeypatch.setattr(os, "listdir", wrap(real["listdir"], "listdir"))
    monkeypatch.setattr(os, "access", wrap(real["access"], "access"))
    monkeypatch.setattr(os.path, "realpath", wrap(real["realpath"], "realpath"))
    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "stat", wrap(real["stat"], "stat"))
    monkeypatch.setattr(os, "lstat", wrap(real["lstat"], "lstat"))
    monkeypatch.setattr(os, "open", wrap(real["os_open"], "os_open"))
    monkeypatch.setattr(builtins, "open", wrap(real["open"], "open"))
    monkeypatch.setattr(os.path, "exists", wrap(real["exists"], "exists"))
    monkeypatch.setattr(os.path, "isdir", wrap(real["isdir"], "isdir"))
    for attr in ("p_stat", "p_exists", "p_is_dir", "p_iterdir"):
        orig = real[attr]
        name = attr[2:]

        def method(self: Path, *a: Any, _o: Any = orig, **k: Any) -> Any:
            rec.add(self)
            return _o(self, *a, **k)

        monkeypatch.setattr(Path, name, method)
    yield rec


FAKE_EXCLUDED = ("fr-en-fake", "intent-router-fake", "shipdoc-extract-fake")


def _is_fake_excluded(path: str) -> bool:
    """Oracle independent of hx: does the path mention one of the fixture's excluded dirs?"""
    low = path.lower()
    return any(name in low for name in FAKE_EXCLUDED)


def test_instrumentation_records_each_wrapped_call(tmp_path: Path) -> None:
    """Each wrapper really records: removing one (e.g. os.listdir) must fail this test."""
    probe = _mk(tmp_path / "probe.txt", "x")
    calls = {
        "listdir": lambda: os.listdir(tmp_path),  # noqa: PTH208 -- the call under test
        "access": lambda: os.access(probe, os.R_OK),
        "realpath": lambda: os.path.realpath(probe),
        "exists": lambda: os.path.exists(probe),  # noqa: PTH110
        "isdir": lambda: os.path.isdir(tmp_path),  # noqa: PTH112
        "stat": lambda: os.stat(probe),  # noqa: PTH116
        "lstat": lambda: os.lstat(probe),
        "GetFileAttributesW": lambda: ctypes.windll.kernel32.GetFileAttributesW(str(probe)),
        "FindFirstFileW": lambda: ctypes.windll.kernel32.FindFirstFileW(
            str(probe), ctypes.create_string_buffer(600)
        ),
        "CreateFileW": lambda: ctypes.windll.kernel32.CreateFileW(
            str(probe), 0, 7, None, 3, 0x02000000, None
        ),
        "io_open": lambda: io.open(probe, "rb").close(),  # noqa: UP020
        "nt_stat": lambda: nt.stat(probe),
        "isfile": lambda: os.path.isfile(probe),  # noqa: PTH113
        "islink": lambda: os.path.islink(probe),  # noqa: PTH114
        "disk_usage": lambda: shutil.disk_usage(tmp_path),
    }
    with _instrument() as rec:
        for name, call in calls.items():
            before = rec.apis.count(name)
            call()
            assert rec.apis.count(name) > before, f"os call {name} is not recorded by the tripwire"


def _run_measure(tree: dict[str, Path], out: Path) -> tuple[int, dict[str, Any]]:
    rc = muc.main([str(tree["cache"]), str(out), "--home", str(tree["home"])])
    return rc, json.loads((out / "result.json").read_text(encoding="utf-8"))


def test_tripwire_no_excluded_path_is_touched(tmp_path: Path) -> None:
    tree = _build(tmp_path)
    out = tmp_path / "out"
    assert not hx.is_excluded(str(tmp_path)), "pytest tmp dir must not look excluded"
    with _instrument() as rec:
        rc, result = _run_measure(tree, out)
    assert rc == 0
    assert rec.paths, "recorder saw nothing: instrumentation is broken"
    assert any(str(tree["ok1"]) in p for p in rec.paths), "normal venv was never scanned"
    assert rec.excluded(hx.is_excluded) == []
    assert [c for c in rec.entry_calls if hx.is_excluded(c[1])] == []
    # Independent oracle: the fake excluded fixture names, not hx.is_excluded.
    assert rec.excluded(_is_fake_excluded) == []
    assert [c for c in rec.entry_calls if _is_fake_excluded(c[1])] == []

    assert sorted(result["venvs_scanned"]) == sorted([str(tree["ok1"]), str(tree["ok2"])])
    assert not any(hx.is_excluded(v) for v in result["venvs_scanned"])
    assert result["excluded_prefixes"] == list(REAL_PREFIXES)
    assert result["excluded_entries_skipped"] > 0
    # f1+f2 are held by scanned venvs; f3/f4/f5 are held only by excluded venvs -> unattributed.
    assert result["held_attributed_to_scanned_venvs_bytes"] == SIZES["f1"] + SIZES["f2"]
    assert result["held_unattributed_bytes"] == SIZES["f3"] + SIZES["f4"] + SIZES["f5"]
    assert result["estimator_freeable_bytes"] == SIZES["f6"]
    assert set(result["per_venv"]) == {str(tree["ok1"]), str(tree["ok2"])}


def test_tripwire_bites_when_prefix_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-vacuous: without the fr-en- prefix the recorder DOES see an fr-en path."""
    tree = _build(tmp_path)
    monkeypatch.setattr(hx, "EXCLUDED_PREFIXES", ("intent-router", "shipdoc-extract"))
    with _instrument() as rec:
        _, result = _run_measure(tree, tmp_path / "out")
    seen = [p for p in rec.paths if "fr-en-fake" in p.lower()]
    assert seen, "tripwire is vacuous: dropping the prefix did not expose fr-en paths"
    assert str(tree["bad0"]) in result["venvs_scanned"]


def test_guarded_walk_refuses_excluded_root(tmp_path: Path) -> None:
    root = tmp_path / "fr-en-fake"
    root.mkdir()
    with pytest.raises(hx.ExcludedPathError):
        list(hx.guarded_walk(str(root)))
    with pytest.raises(hx.ExcludedPathError):
        hx.find_venvs(str(root))


def test_guarded_walk_never_lists_or_probes_excluded_children(tmp_path: Path) -> None:
    _mk(tmp_path / "keep" / "a.txt", "aa")
    _mk(tmp_path / "intent-router-fake" / "secret.txt", "s")
    _mk(tmp_path / "Shipdoc-Extract-Fake" / "x" / "y.txt", "s")
    counters: hx.Counters = defaultdict(int)
    with _instrument() as rec:
        got = [(e.name, e.size) for e in hx.guarded_walk(str(tmp_path), counters=counters)]
    assert got == [("a.txt", 2)]
    assert counters["excluded_entries_skipped"] == 2
    assert rec.excluded(hx.is_excluded) == []
    dirs = sorted(e.name for e in hx.guarded_walk(str(tmp_path), include_dirs=True))
    assert dirs == ["a.txt", "keep"]


def test_find_venvs_skips_excluded_and_skip_prefixes(tmp_path: Path) -> None:
    tree = _build(tmp_path)
    found = hx.find_venvs(str(tree["home"]), skip=[str(tree["cache"])])
    assert found == sorted([str(tree["ok1"]), str(tree["ok2"])])


# ------------------------------------------------ B1/B2/M1/L1: out_dir, canonical roots, links


@pytest.fixture
def junction(tmp_path: Path) -> Iterator[Any]:
    """Factory for NTFS junctions inside tmp_path; each link (only the link) is rmdir'd after."""
    made: list[Path] = []

    def make(link: Path, target: Path) -> Path:
        link.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(  # noqa: S603 -- fixed argv, tmp_path arguments
            [os.path.expandvars(r"%ComSpec%"), "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            pytest.skip(f"mklink /J unavailable: {r.stderr or r.stdout}")
        made.append(link)
        return link

    yield make
    for link in made:
        os.rmdir(link)  # noqa: PTH106 -- removes the junction itself, never the target


def test_measure_refuses_excluded_out_dir_before_creating_anything(tmp_path: Path) -> None:
    tree = _build(tmp_path)
    out = tmp_path / "intent-router-fake" / "out"
    with _instrument() as rec, pytest.raises(hx.ExcludedPathError):
        muc.measure(str(tree["cache"]), out, str(tree["home"]))
    assert not (tmp_path / "intent-router-fake").exists()
    assert rec.excluded(_is_fake_excluded) == []


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\x\INTENT~1\a",
        r"C:\Users\x\SHIPDO~1",
        r"C:\Users\x\FR-EN-~1\venv",
        r"C:\Users\x\PROJ~12.D\a",
        "C:/Users/x/ml~3/a",
        r"C:\Users\x\.~1",
        "C:\\fx\\INTENT~1 \\proj-venv",  # trailing blank/dot on a middle component
        "C:\\fx\\INTENT~1. .\\proj-venv",
    ],
)
def test_short_name_component_refused_by_string_alone(path: str) -> None:
    with (
        _instrument() as rec,
        pytest.raises(hx.ExcludedPathError, match=r"long name|hard-excluded"),
    ):
        hx.require_not_excluded(path)
    assert rec.apis == [], "a filesystem call was made to refuse a ~N path"


def test_short_name_check_ignores_ordinary_tildes() -> None:
    assert not hx.has_short_name_component(r"C:\a\~tmp\b~c\v1~x")
    hx.require_not_excluded(r"C:\a\~tmp\b~c")


def test_real_8_3_name_of_excluded_dir_is_refused(tmp_path: Path) -> None:

    long_dir = tmp_path / "intent-router-fake-long-name"
    long_dir.mkdir()
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(long_dir), buf, 1024)
    if n == 0 or "~" not in buf.value:
        pytest.skip("8.3 name generation is disabled on this volume")
    with pytest.raises(hx.ExcludedPathError):
        hx.require_safe_root(buf.value)
    with pytest.raises(hx.ExcludedPathError):
        list(hx.guarded_walk(buf.value))


@pytest.mark.parametrize("rel", [".", "..", r"..\..", "<drive>fr-en-fake", "<drive>"])
def test_relative_roots_resolve_against_cwd_inside_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rel: str
) -> None:
    deep = tmp_path / "fr-en-fake" / "sub" / "deeper"
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)
    rel = rel.replace("<drive>", os.path.splitdrive(Path.cwd())[0])
    for call in (hx.require_not_excluded, hx.require_safe_root, lambda r: list(hx.guarded_walk(r))):
        with pytest.raises(hx.ExcludedPathError):
            call(rel)
    with pytest.raises(hx.ExcludedPathError):
        hx.find_venvs(rel)


def test_relative_root_outside_a_project_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "plain").mkdir()
    monkeypatch.chdir(tmp_path / "plain")
    assert hx.require_safe_root(".") == str(tmp_path / "plain")


def test_junction_root_and_junction_ancestor_are_refused(tmp_path: Path, junction: Any) -> None:
    target = tmp_path / "fr-en-fake"
    _mk(target / "sub" / "secret.txt", "s")
    link = junction(tmp_path / "innocent", target)
    with _instrument() as rec:
        for root in (link, link / "sub"):
            with pytest.raises(hx.ExcludedPathError, match="junction"):
                list(hx.guarded_walk(str(root)))
            with pytest.raises(hx.ExcludedPathError):
                hx.find_venvs(str(root))
            with pytest.raises(hx.ExcludedPathError):
                hx.guarded_listdir(str(root))
        with pytest.raises(hx.ExcludedPathError):
            muc.measure(str(link), tmp_path / "o1", str(tmp_path / "plain"))
        with pytest.raises(hx.ExcludedPathError):
            muc.measure(str(tmp_path / "plain"), link / "out", str(tmp_path / "plain"))
        with pytest.raises(hx.ExcludedPathError):
            muc.measure(str(tmp_path / "plain"), tmp_path / "o3", str(link))
    # only the (innocent-named) link was lstat'ed, nothing was listed through it
    assert not (target / "out").exists()
    assert "scandir" not in rec.apis


def test_walk_skips_junction_met_while_walking_and_never_follows(
    tmp_path: Path, junction: Any
) -> None:
    target = tmp_path / "fr-en-fake"
    _mk(target / "secret.txt", "s")
    root = tmp_path / "root"
    _mk(root / "keep.txt", "kk")
    junction(root / "link", target)
    counters: hx.Counters = defaultdict(int)
    with _instrument() as rec:
        got = sorted(e.name for e in hx.guarded_walk(str(root), counters=counters))
    assert got == ["keep.txt"]
    assert counters["reparse_points_skipped"] == 1
    assert rec.excluded(_is_fake_excluded) == []


def test_file_symlink_met_while_walking_is_skipped(tmp_path: Path) -> None:
    secret = _mk(tmp_path / "fr-en-fake" / "secret.txt", "s")
    root = tmp_path / "root"
    _mk(root / "keep.txt", "kk")
    try:
        (root / "flink").symlink_to(secret)
    except OSError as exc:
        pytest.skip(f"file symlinks need privilege or developer mode: {exc}")
    counters: hx.Counters = defaultdict(int)
    assert [e.name for e in hx.guarded_walk(str(root), counters=counters)] == ["keep.txt"]
    assert counters["reparse_points_skipped"] == 1


def test_find_venvs_skip_is_component_aware(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cache = home / "cache"
    _mk(cache / "v" / "pyvenv.cfg")
    _mk(home / "cache2" / "v" / "pyvenv.cfg")  # sibling sharing the prefix characters
    _mk(home / "cache-old" / "pyvenv.cfg")
    found = hx.find_venvs(str(home), skip=[str(cache), str(cache) + "\\"])
    assert found == sorted([str(home / "cache2" / "v"), str(home / "cache-old")])
    assert hx.find_venvs(str(home), skip=[str(cache).upper()]) == found


def test_measure_stat_helper_refuses_excluded_path(tmp_path: Path) -> None:
    with pytest.raises(hx.ExcludedPathError):
        muc._stat(str(tmp_path / "shipdoc-extract-fake" / "x"))


# ------------------------------------------------ F1: NTFS stream suffix on a path component

STREAM_PATHS = [
    r"C:\fx\INTENT~1::$INDEX_ALLOCATION",
    r"C:\fx\INTENT~1:$I30:$INDEX_ALLOCATION",
    r"C:\fx\INTENT~1::$INDEX_ALLOCATION\proj-venv",  # mid-path
    r"C:\fx\INTENT~1:$I30:$INDEX_ALLOCATION\proj-venv\pyvenv.cfg",
    r"C:\fx\ok\sub::$INDEX_ALLOCATION\INTENT~1",
    r"\\?\C:\fx\INTENT~1::$INDEX_ALLOCATION",
    r"\\?\UNC\srv\share\INTENT~1::$INDEX_ALLOCATION",
    r"\\srv\share\INTENT~1:$I30:$INDEX_ALLOCATION",
    "C:/fx/INTENT~1::$INDEX_ALLOCATION",
    r"C:\fx\plain:stream",  # not an 8.3 name at all: any colon is refused
    r"C:\fx\file.txt::$DATA",
    r"C:name:stream",
]


@pytest.mark.parametrize("path", STREAM_PATHS)
def test_colon_in_component_refused_by_string_alone(path: str) -> None:
    with _instrument() as rec, pytest.raises(hx.ExcludedPathError, match=r"':'|hard-excluded"):
        hx.require_not_excluded(path)
    assert rec.apis == [], "a filesystem call was made to refuse a colon path"
    assert hx.has_colon_component(path)


@pytest.mark.parametrize(
    "path",
    [
        r"C:\fx\ok",
        r"C:",
        "C:\\",
        r"c:name",
        r"\\?\C:\fx\ok",
        r"\\.\C:\fx\ok",
        r"\\?\UNC\srv\share\fx\ok",
        r"\\srv\share\ok",
        "C:/fx/ok/",
        "relative\\path",
    ],
)
def test_drive_colon_alone_is_allowed(path: str) -> None:
    assert not hx.has_colon_component(path)


def test_real_8_3_name_with_stream_suffix_is_refused(tmp_path: Path) -> None:
    proj = tmp_path / "intent-router-fake-long-name"
    _mk(proj / "proj-venv" / "pyvenv.cfg", "home = x")
    buf = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.kernel32.GetShortPathNameW(str(proj), buf, 1024) == 0 or "~" not in buf.value:
        pytest.skip("8.3 name generation is disabled on this volume")
    short = buf.value
    for suffix in ("::$INDEX_ALLOCATION", ":$I30:$INDEX_ALLOCATION"):
        for tail in ("", "\\proj-venv"):
            p = short + suffix + tail
            with pytest.raises(hx.ExcludedPathError):
                hx.require_safe_root(p)
            with pytest.raises(hx.ExcludedPathError):
                list(hx.guarded_walk(p))
            with pytest.raises(hx.ExcludedPathError):
                hx.find_venvs(p)
    parent_short = str(Path(short).parent)
    with pytest.raises(hx.ExcludedPathError):  # stream on a middle component
        hx.require_safe_root(parent_short + "::$INDEX_ALLOCATION\\" + Path(short).name)


# ------------------------------------------------ F2: subst drives (QueryDosDeviceW)


SUBST = shutil.which("subst") or "subst"


def _free_letter() -> str | None:
    used = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(25, 2, -1):  # Z down to D
        if not used & (1 << i):
            return chr(ord("A") + i)
    return None


@pytest.fixture
def subst() -> Iterator[Any]:
    """Factory for `subst X: <dir>` mappings on free letters; each is removed with `subst X: /D`."""
    made: list[str] = []

    def make(target: Path) -> str:
        letter = _free_letter()
        if letter is None:
            pytest.skip("no free drive letter for subst")
        r = subprocess.run(  # noqa: S603 -- fixed argv, tmp_path argument
            [SUBST, f"{letter}:", str(target)], capture_output=True, text=True
        )
        if r.returncode != 0:
            pytest.skip(f"subst unavailable: {r.stderr or r.stdout}")
        made.append(letter)
        return letter

    yield make
    for letter in made:  # removes the mapping only; no data is deleted
        subprocess.run([SUBST, f"{letter}:", "/D"], capture_output=True, text=True)  # noqa: S603


def test_subst_drive_onto_excluded_dir_is_refused(tmp_path: Path, subst: Any) -> None:
    target = tmp_path / "fr-en-fake"
    _mk(target / ".venv" / "pyvenv.cfg", "home = x")
    _mk(target / "secret.txt", "s")
    letter = subst(target)
    root = f"{letter}:\\"
    with _instrument() as rec:
        for call in (
            hx.require_safe_root,
            lambda r: list(hx.guarded_walk(r)),
            hx.find_venvs,
            hx.guarded_listdir,
        ):
            with pytest.raises(hx.ExcludedPathError, match="subst target"):
                call(root)
            with pytest.raises(hx.ExcludedPathError, match="subst target"):
                call(f"{letter}:\\.venv")
        with pytest.raises(hx.ExcludedPathError):
            muc.measure(root, tmp_path / "o1", str(tmp_path / "plain"))
        with pytest.raises(hx.ExcludedPathError):
            muc.measure(str(tmp_path / "plain"), tmp_path / "o2", root)
        with pytest.raises(hx.ExcludedPathError):
            muc.measure(str(tmp_path / "plain"), Path(root) / "out", str(tmp_path / "plain"))
    assert "scandir" not in rec.apis
    assert not (target / "out").exists()


def test_subst_drive_onto_plain_dir_is_accepted(tmp_path: Path, subst: Any) -> None:
    target = tmp_path / "plain-dir"
    _mk(target / "keep.txt", "kk")
    letter = subst(target)
    assert hx.require_safe_root(f"{letter}:\\") == f"{letter}:\\"
    assert [e.name for e in hx.guarded_walk(f"{letter}:\\")] == ["keep.txt"]


def test_relative_root_on_a_subst_drive_is_checked(
    tmp_path: Path, subst: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "intent-router-fake"
    _mk(target / "sub" / "x.txt", "s")
    letter = subst(target)
    monkeypatch.chdir(f"{letter}:\\sub")
    for rel in (".", "..", "x.txt", f"{letter}:", f"{letter}:sub"):
        with pytest.raises(hx.ExcludedPathError):
            hx.require_safe_root(rel)
    with pytest.raises(hx.ExcludedPathError):
        list(hx.guarded_walk("."))


def test_subst_target_under_a_junction_gets_the_ancestor_checks(
    tmp_path: Path, subst: Any, junction: Any
) -> None:
    secret = tmp_path / "fr-en-fake"
    _mk(secret / "s.txt", "s")
    link = junction(tmp_path / "innocent", secret)
    letter = subst(link)
    with pytest.raises(hx.ExcludedPathError, match=r"junction|subst target"):
        hx.require_safe_root(f"{letter}:\\")


@pytest.mark.parametrize(
    ("target", "match"),
    [
        (r"\Device\LanmanRedirector\;Z:000000000001a\srv\share", "network/redirector"),
        (r"\Device\Mup\srv\share", "network/redirector"),
        (r"\??\UNC\srv\share", "network/redirector"),
        (r"\Device\CdRom0", "network/redirector"),
        (None, "cannot resolve"),
    ],
)
def test_non_local_drive_targets_are_refused(
    monkeypatch: pytest.MonkeyPatch, target: str | None, match: str
) -> None:
    monkeypatch.setattr(hx, "_query_dos_device", lambda letter: target)
    with pytest.raises(hx.ExcludedPathError, match=match):
        hx.require_safe_root(r"Z:\anything\ok")


def test_local_volume_target_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hx, "_query_dos_device", lambda letter: r"\Device\HarddiskVolume12")
    assert hx.require_safe_root(r"Z:\anything\ok") == r"Z:\anything\ok"


def test_subst_chain_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hx, "_query_dos_device", lambda letter: r"\??\Z:\loop")
    with pytest.raises(hx.ExcludedPathError):
        hx.require_safe_root(r"Z:\x")


def test_query_dos_device_touches_no_target(tmp_path: Path, subst: Any) -> None:
    target = tmp_path / "plain-dir"
    _mk(target / "f.txt", "x")
    letter = subst(target)
    with _instrument() as rec:
        got = hx._query_dos_device(letter)
    assert got is not None
    assert got.lower().startswith("\\??\\") and got.lower().endswith("plain-dir")
    assert rec.apis == []


# ------------------------------------------------ F3: TOCTOU, directory swapped for a junction


def test_dir_swapped_for_junction_after_listing_is_not_followed(
    tmp_path: Path, junction: Any
) -> None:
    target = tmp_path / "fr-en-fake"
    _mk(target / "secret-excluded.txt", "s")
    root = tmp_path / "R"
    _mk(root / "a" / "plain.txt", "p")
    _mk(root / "z.txt", "z")
    counters: hx.Counters = defaultdict(int)
    gen = hx.guarded_walk(str(root), counters=counters)
    first = next(gen)  # R is listed; R\a is queued as a plain directory
    assert first.name == "z.txt"
    (root / "a").rename(root / "a_old")
    junction(root / "a", target)
    rest = [e.path for e in gen]
    assert not any("secret-excluded" in p for p in rest)
    assert counters["reparse_points_skipped"] == 1


def test_dir_replaced_by_another_dir_after_listing_is_skipped(tmp_path: Path) -> None:
    root = tmp_path / "R"
    _mk(root / "a" / "old.txt", "o")
    _mk(root / "z.txt", "z")
    counters: hx.Counters = defaultdict(int)
    gen = hx.guarded_walk(str(root), counters=counters)
    assert next(gen).name == "z.txt"
    (root / "a").rename(root / "a_old")
    _mk(root / "a" / "new.txt", "n")  # a different directory object under the same name
    assert [e.name for e in gen] == []
    assert counters["reparse_points_skipped"] == 1


def test_root_swapped_for_junction_after_validation_is_not_followed(
    tmp_path: Path, junction: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "fr-en-fake"
    _mk(target / "secret-excluded.txt", "s")
    root = tmp_path / "R"
    _mk(root / "plain.txt", "p")
    real_safe = hx.require_safe_root

    def swap_after_validation(path: str) -> str:
        out = real_safe(path)  # the root is a plain directory here ...
        (tmp_path / "R_old").mkdir()
        root.rename(tmp_path / "R_old" / "R")
        junction(root, target)  # ... and a junction by the time it is scanned
        return out

    monkeypatch.setattr(hx, "require_safe_root", swap_after_validation)
    counters: hx.Counters = defaultdict(int)
    assert list(hx.guarded_walk(str(root), counters=counters)) == []
    assert counters["reparse_points_skipped"] == 1


def test_subst_target_under_a_junction_is_refused_by_the_ancestor_check(
    tmp_path: Path, junction: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = tmp_path / "plain-target"
    _mk(plain / "sub" / "f.txt", "x")
    link = junction(tmp_path / "innocent", plain)
    # What QueryDosDeviceW would report for `subst X: <link>\sub` (subst itself may resolve links).
    mapping = {"Z": "\\??\\" + str(link / "sub")}
    monkeypatch.setattr(
        hx, "_query_dos_device", lambda letter: mapping.get(letter, r"\Device\HarddiskVolume1")
    )
    with pytest.raises(hx.ExcludedPathError, match="junction"):
        hx.require_safe_root(r"Z:\anything")


def test_find_venvs_does_not_follow_dir_swapped_for_junction(
    tmp_path: Path, junction: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "fr-en-fake"
    _mk(target / "venv" / "pyvenv.cfg", "home = x")
    home = tmp_path / "home"
    _mk(home / "a" / "pyvenv.cfg", "home = x")
    real_listdir = hx._listdir
    swapped: list[bool] = []

    def swapping(directory: str, counters: Any = None, expected_id: Any = None) -> Any:
        out = real_listdir(directory, counters, expected_id)
        if directory == str(home) and not swapped:  # after the home listing, before its child scan
            swapped.append(True)
            (home / "a").rename(home / "a_old")
            junction(home / "a", target / "venv")
        return out

    monkeypatch.setattr(hx, "_listdir", swapping)
    assert hx.find_venvs(str(home)) == []


# ------------------------------------------------ F5: ancestor lstat error fails closed


def test_ancestor_lstat_error_other_than_not_found_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_lstat = os.lstat
    ancestor = str(tmp_path)

    def flaky(path: Any, *a: Any, **k: Any) -> Any:
        if os.fspath(path) == ancestor:
            raise PermissionError(13, "Access is denied")
        return real_lstat(path, *a, **k)

    monkeypatch.setattr(os, "lstat", flaky)
    with pytest.raises(hx.ExcludedPathError, match="cannot verify"):
        hx.require_safe_root(str(tmp_path / "child"))
    with pytest.raises(hx.ExcludedPathError, match="cannot verify"):
        list(hx.guarded_walk(str(tmp_path / "child")))


def test_ancestor_lstat_not_found_ends_the_walk_without_refusing(tmp_path: Path) -> None:
    missing = tmp_path / "not-yet" / "out"
    assert hx.require_safe_root(str(missing)) == str(missing)
