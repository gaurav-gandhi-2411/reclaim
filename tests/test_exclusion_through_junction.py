from __future__ import annotations

# ADR-0058 addendum: an exclusion covers the folder it leads to, and a folder is excluded however
# it is reached. Real junctions throughout.
import _winapi
import contextlib
import dataclasses
import os
import sys
import time
import unicodedata
from collections.abc import Iterator
from pathlib import Path

import pytest

from reclaim import exclusion_locations, growth, regenerable, safety
from reclaim.config import Config, exclusion_patterns
from reclaim.dedup import find_duplicate_clusters
from reclaim.excluded_rows import collapse_excluded_rows
from reclaim.exclusion_locations import CurrentPatterns, place_below, with_real_locations
from reclaim.executor import (
    QuarantineManifestEntry,
    SafetyInvariantError,
    append_manifest_entries,
)
from reclaim.index import ScanIndex
from reclaim.index_prune import prune_dead_rows
from reclaim.mcp.unused_models import find_unused_models
from reclaim.models import FileRecord, Tier, Verdict
from reclaim.purge import PurgeReport, purge_expired
from reclaim.safety import (
    UNREADABLE_PREFIX,
    RealFolders,
    SafetyValidator,
    first_matching_pattern,
    root_exclusion,
)
from reclaim.scanner import ExcludedScanRootError, scan_tree
from tests.agent_fixtures import make_junction

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")


@pytest.fixture
def place(tmp_path: Path) -> Path:
    """`real/secret/a.bin` with `link` a junction to `real`, and an ordinary `other/b.bin`."""
    for name in ("real/secret/a.bin", "real/open/c.bin", "other/b.bin"):
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 5000)
    make_junction(tmp_path / "link", tmp_path / "real")
    return tmp_path


def _config(*deny: str) -> Config:
    return Config.model_validate(
        {"safety": {"deny": list(deny)}, "exclusions": {"project_names": ["zz-unused"]}}
    )


def _verdict(validator: SafetyValidator, path: Path) -> Verdict:
    is_dir = path.is_dir()
    return validator.evaluate(
        FileRecord(
            path=path, is_dir=is_dir, size_bytes=1, attributes=0, ext="",
            git_repo_root=None, git_repo_clean=False, mtime=1.0, ctime=1.0,
        )
    ).verdict  # fmt: skip


def _deny(folder: Path) -> str:
    return folder.as_posix() + "/*"


# ------------------------------------------------------------------ an exclusion via a junction


def test_exclusion_through_a_junction_covers_the_target(place: Path) -> None:
    config = _config(_deny(place / "link"))
    validator = SafetyValidator(config)

    assert _verdict(validator, place / "real/secret/a.bin") is Verdict.BLOCKED
    assert _verdict(validator, place / "real") is Verdict.BLOCKED
    assert _verdict(validator, place / "link/secret/a.bin") is Verdict.BLOCKED
    assert _verdict(validator, place) is Verdict.BLOCKED  # it contains both
    assert _verdict(validator, place / "other/b.bin") is not Verdict.BLOCKED


def test_a_scan_of_the_target_is_refused_and_its_parent_does_not_look_inside(place: Path) -> None:
    patterns = exclusion_patterns(_config(_deny(place / "link/secret")))
    with ScanIndex(place.parent / "i.sqlite3") as index:
        with pytest.raises(ExcludedScanRootError):
            scan_tree(place / "real/secret", index, excluded_patterns=patterns)
        scan_tree(place, index, excluded_patterns=patterns)
        rows = {p for p, _ in index.iter_paths(None)}

    base = place.as_posix()
    assert f"{base}/real/secret" in rows  # its one row
    assert f"{base}/real/secret/a.bin" not in rows
    assert f"{base}/real/open/c.bin" in rows


def test_rows_an_older_build_wrote_in_the_target_are_folded(place: Path) -> None:
    with ScanIndex(place.parent / "i.sqlite3") as index:
        scan_tree(place, index, excluded_patterns=("*zz-unused*",))
        patterns = exclusion_patterns(_config(_deny(place / "link/secret")))

        assert collapse_excluded_rows(index, patterns) == (1, 1)


@pytest.mark.parametrize(
    ("written", "added"),
    [
        ("{base}/link/*", "{base}/real/*"),
        ("{base}/link", "{base}/real"),
        ("{base}/link/secret/*", "{base}/real/secret/*"),
        ("{base}/link/not-there/*", "{base}/real/not-there/*"),
        ("{base}/real/*", None),
        ("*/link/*", None),
        ("re:.*/link/.*", None),
        ("//server/share/link/*", None),
    ],
)
def test_which_entries_get_a_real_location(place: Path, written: str, added: str | None) -> None:
    base = place.as_posix()
    entry = written.format(base=base)
    expected = [entry] if added is None else [entry, added.format(base=base)]

    assert with_real_locations([entry]) == expected
    if "server" not in entry and not entry.startswith("re:"):
        assert len(with_real_locations([entry.replace("/", "\\")])) == len(expected)


def test_a_bracket_in_the_real_name_is_not_a_wildcard(place: Path) -> None:
    odd = place / "real [old]"
    odd.mkdir()
    make_junction(place / "odd", odd)
    validator = SafetyValidator(_config(_deny(place / "odd")))

    assert _verdict(validator, odd) is Verdict.BLOCKED


def test_network_drives_are_never_asked(place: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def asked(path: str) -> str:
        raise AssertionError(path)

    monkeypatch.setattr(exclusion_locations, "is_remote_drive", lambda drive: True)
    monkeypatch.setattr(os.path, "realpath", asked)

    assert with_real_locations([_deny(place / "link")]) == [_deny(place / "link")]


def test_a_name_only_list_is_unchanged_and_never_touches_the_disk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def asked(path: str) -> str:
        raise AssertionError(path)

    monkeypatch.setattr(os.path, "realpath", asked)

    assert with_real_locations(["*my-proj*", "*other*"]) == ["*my-proj*", "*other*"]


# ------------------------------------------------------------------ a junction made afterwards


def test_a_junction_created_after_the_list_loaded_counts(tmp_path: Path) -> None:
    secret = tmp_path / "real/a.bin"
    secret.parent.mkdir()
    secret.write_bytes(b"x")
    config = _config(_deny(tmp_path / "later"))
    validator = SafetyValidator(config)
    assert _verdict(validator, secret) is not Verdict.BLOCKED

    make_junction(tmp_path / "later", tmp_path / "real")

    assert _deny(tmp_path / "real") in validator.exclusion_patterns  # at once
    assert _deny(tmp_path / "real") in exclusion_patterns(config)
    assert _verdict(validator, secret) is Verdict.BLOCKED


def test_the_location_is_never_older_than_a_second(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    looked: list[int] = []
    cost = [0.5]

    def slow(patterns: tuple[str, ...]) -> list[str]:
        looked.append(1)
        now[0] += cost[0]
        return list(patterns)

    monkeypatch.setattr(exclusion_locations, "with_real_locations", slow)
    current = CurrentPatterns([_deny(place / "link")])
    current.recent()
    current.recent()
    assert len(looked) == 1
    now[0] += 1.0
    cost[0] = 10.0  # a link to a server that is gone: do not wait for it again every second
    current.recent()
    assert len(looked) == 2
    now[0] += 100.0
    current.recent()
    assert len(looked) == 2


# ------------------------------------------------------------------ the target is excluded


def test_exclusion_on_the_target_covers_access_through_a_junction(place: Path) -> None:
    validator = SafetyValidator(_config(_deny(place / "real/secret")))

    assert _verdict(validator, place / "link/secret/a.bin") is Verdict.BLOCKED
    assert _verdict(validator, place / "link/secret") is Verdict.BLOCKED
    assert _verdict(validator, place / "link/open/c.bin") is not Verdict.BLOCKED


def test_stored_paths_through_a_junction_are_recognised(place: Path) -> None:
    folders = RealFolders([_deny(place / "real/secret")])
    link = (place / "link").as_posix()

    assert folders.excluded(f"{link}/secret")
    assert folders.excluded(f"{link}/secret/deep/er")
    assert folders.excluded_file(f"{link}/secret/a.bin")
    assert not folders.excluded(f"{link}/open")
    assert not folders.excluded_file(f"{link}/open/c.bin")


def test_nothing_inside_an_excluded_folder_is_asked_about(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    real_isjunction = os.path.isjunction
    monkeypatch.setattr(os.path, "isjunction", lambda p: asked.append(str(p)) or real_isjunction(p))

    assert RealFolders([_deny(place / "real/secret")]).excluded(
        (place / "link/secret/deep").as_posix()
    )

    assert asked
    assert not [p for p in asked if "secret" in p]


def test_index_rows_stored_through_a_junction_are_neither_probed_nor_read(place: Path) -> None:
    """A scan of the junction, then the target is excluded: the old rows must not lead the index
    check or the duplicate finder into it."""
    (place / "link/open/twin.bin").write_bytes(b"x" * 5000)
    with ScanIndex(place.parent / "i.sqlite3") as index:
        scan_tree(place / "link", index, excluded_patterns=("*zz-unused*",))
        patterns = exclusion_patterns(_config(_deny(place / "real/secret")))

        report = prune_dead_rows(index, deep=True, excluded_patterns=patterns)
        clusters = find_duplicate_clusters(index, min_reclaim_bytes=1, exclusion_patterns=patterns)

    assert report.excluded_rows_kept == 2  # the folder and its file
    found = [str(m.path) for c in clusters for m in c.members]
    assert found
    assert not [p for p in found if "secret" in p]


def test_the_weekly_clean_knows_a_temp_folder_behind_a_junction(place: Path) -> None:
    old = time.time() - 90 * 86400
    for d in (place / "real/open", place / "real/secret"):
        for f in d.iterdir():
            os.utime(f, (old, old))
        os.utime(d, (old, old))
    temp = place / "link"  # the junction is a parent of the folder that is cleaned
    (place / "real/temp").mkdir()
    for name in ("open", "secret"):
        (place / "real" / name).rename(place / "real/temp" / name)
    env = regenerable.RegenerableEnv.from_os_environment(
        [_deny(place / "real/temp/secret"), "*zz-unused*"]
    )

    result = regenerable._aged_children(temp / "temp", env, "aged_temp", "temp", "Temp", apply=True)

    assert (place / "real/temp/secret/a.bin").exists()
    assert not (place / "real/temp/open").exists()
    assert len(result.excluded) == 1


def test_a_growth_walk_below_a_junction_skips_the_excluded_target(place: Path) -> None:
    (place / "real/sub").mkdir()
    (place / "real/secret").rename(place / "real/sub/secret")
    listed: list[str] = []
    lister = growth.make_default_lister()

    def spy(path: str) -> list[growth.Entry]:
        listed.append(path)
        return lister(path)

    walker = growth.Walker(
        spy, growth.Budget(60.0, 10_000, time.monotonic), [_deny(place / "real/sub/secret")]
    )
    total, complete = walker.total(str(place / "link/sub"))

    assert (total, complete) == (0, True)
    assert not [p for p in listed if "secret" in p]


# ------------------------------------------------------------------ found by the data-safety review


@pytest.mark.parametrize(
    ("deny", "names"),
    [
        (["{base}/projects/*"], ["zz-unused"]),
        ([], ["myproj"]),
        (["*/myproj/*"], ["zz-unused"]),
        (["{base}/proj*"], ["zz-unused"]),
    ],
)
def test_a_file_whose_path_as_written_is_excluded_is_blocked(
    place: Path, deny: list[str], names: list[str]
) -> None:
    (place / "projects").mkdir()
    make_junction(place / "projects/myproj", place / "real")
    config = Config.model_validate(
        {
            "safety": {"deny": [d.format(base=place.as_posix()) for d in deny]},
            "exclusions": {"project_names": names},
        }
    )
    validator = SafetyValidator(config)

    assert _verdict(validator, place / "projects/myproj/secret/a.bin") is Verdict.BLOCKED
    assert validator.path_exclusion(place / "projects/myproj/secret/a.bin") is not None


def test_a_prefix_entry_covers_the_target_and_not_its_namesakes(place: Path) -> None:
    (place / "real-archive").mkdir()
    (place / "real-archive/z.bin").write_bytes(b"x")
    validator = SafetyValidator(_config((place / "link").as_posix() + "*"))

    assert _verdict(validator, place / "real/secret/a.bin") is Verdict.BLOCKED
    assert _verdict(validator, place / "real") is Verdict.BLOCKED
    assert _verdict(validator, place / "real-archive/z.bin") is not Verdict.BLOCKED


def test_odd_names_are_looked_up(place: Path) -> None:
    make_junction(place / "p [1]", place / "real")
    make_junction(place / unicodedata.normalize("NFD", "café"), place / "real")
    for entry in ("p [[]1]/*", unicodedata.normalize("NFC", "café") + "/*"):
        validator = SafetyValidator(_config(f"{place.as_posix()}/{entry}"))
        assert _verdict(validator, place / "real/secret/a.bin") is Verdict.BLOCKED, ascii(entry)


def test_junctions_at_long_paths_count_both_ways(place: Path) -> None:
    deep = place
    while len(str(deep)) < 300:
        deep = deep / ("d" * 40)
        Path(f"\\\\?\\{deep}").mkdir()
    _winapi.CreateJunction(str(place / "real"), f"\\\\?\\{deep / 'lk'}")

    through = SafetyValidator(_config(_deny(deep / "lk")))
    assert _verdict(through, place / "real/secret/a.bin") is Verdict.BLOCKED
    target = SafetyValidator(_config(_deny(place / "real/secret")))
    assert target.exclusion_match(deep / "lk/secret/a.bin") is not None
    assert target.exclusion_match(deep / "lk/secret", is_dir=True) is not None
    assert target.exclusion_match(deep / "lk/open/c.bin") is None


def test_an_entry_that_leads_to_a_drive_root_covers_the_root(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No real link: the test home is shared, and a later test that walks it followed one to the
    # drive and read 50,000 files there.
    root = Path(place.anchor)
    monkeypatch.setattr(os.path, "realpath", lambda _: f"\\\\?\\{root}")
    with_star = with_real_locations([_deny(place / "whole")])
    plain = with_real_locations([(place / "whole").as_posix()])

    assert first_matching_pattern(root, with_star, is_dir=True) is not None
    assert first_matching_pattern(root, plain, is_dir=True) is not None


def test_growth_does_not_list_a_project_root_that_leads_into_an_excluded_folder(
    place: Path,
) -> None:
    listed: list[str] = []
    lister = growth.make_default_lister()

    def spy(path: str) -> list[growth.Entry]:
        listed.append(path)
        return lister(path)

    (place / "profile").mkdir()
    env = growth.Environment(
        profile=place / "profile",
        temp=place / "temp",
        volumes=[],
        project_roots=[place / "link"],
        cache_paths=[],
        exclusions=[_deny(place / "real")],
    )
    growth.collect_snapshot(env, list_fn=spy)

    assert str(place / "profile") in listed
    assert not [p for p in listed if "link" in p or "real" in p]


def test_the_model_search_does_not_read_an_excluded_project_through_a_junction(
    place: Path,
) -> None:
    hub = place / "hub"
    (hub / "models--org--model").mkdir(parents=True)
    (place / "real/secret/use.py").write_text("org/model", encoding="utf-8")
    home = place / "home"
    home.mkdir()
    make_junction(home / "myproj", place / "real")

    def referenced(config: Config) -> list[str]:
        validator = SafetyValidator(config)
        report = find_unused_models(
            hub, [home], lambda p: validator.path_exclusion(p, is_dir=True) is not None
        )
        return [r for m in report.models for r in m.referenced_by]

    assert referenced(_config())
    assert not referenced(_config(_deny(place / "real")))
    assert not referenced(Config.model_validate({"exclusions": {"project_names": ["myproj"]}}))


def _refuses(*_a: object, **_k: object) -> None:
    raise AssertionError("must not run")


def test_a_browser_cache_with_an_excluded_folder_in_it_is_kept(place: Path) -> None:
    spec = next(s for s in regenerable.BROWSERS if s.key != "firefox")
    cache = place / "local" / spec.profile_roots[0] / "Default" / spec.cache_dir_names[0]
    (cache / "keepme").mkdir(parents=True)
    (cache / "keepme/x.bin").write_bytes(b"x")
    make_junction(place / "mine", cache / "keepme")
    env = regenerable.RegenerableEnv(
        home=place / "home",
        local_appdata=place / "local",
        temp_roots=(),
        crash_dump_roots=(),
        running_process_names=lambda: frozenset(),
        run_command=_refuses,  # type: ignore[arg-type]
        has_open_handle=lambda _p: False,
    )
    for entry in (_deny(place / "mine"), "*keepme*", "*/default/*"):
        listed = tuple(with_real_locations([entry]))
        result = regenerable._run_browser(
            spec, dataclasses.replace(env, excluded_patterns=listed), apply=True
        )
        assert (cache / "keepme/x.bin").exists(), entry
        assert result.status == "skipped_excluded"


def test_a_place_inside_a_tool_cache_is_seen_without_a_look(place: Path) -> None:
    base = place.as_posix()
    assert place_below(f"{base}/cache", [f"{base}/cache/sub/*"])
    assert place_below(f"{base}/CACHE/", [f"{base}/cache/sub"])
    assert place_below(f"{base}/cache", [f"{base}/cache-two/*", "*cache*", f"{base}/*"]) is None


# ------------------------------------------------------------------ found by the second review


def test_growth_does_not_name_a_folder_stored_through_a_junction(place: Path) -> None:
    link = place / "link"
    patterns = with_real_locations([_deny(place / "real/secret")])

    def series(path: Path) -> growth.KeySeries:
        return growth.KeySeries(
            growth.Root(path.as_posix(), "opaque", path.name), [(1.0, 5), (2.0, 9)]
        )

    stored = {p.as_posix(): series(p) for p in (link / "secret/node_modules", link / "open/x")}
    assert list(growth.hide_excluded(stored, patterns)) == [(link / "open/x").as_posix()]

    class Index:
        def opaque_aggregates(self, *_: object, **__: object) -> list[tuple[str, int, float]]:
            return [(p, 5, 1.0) for p in stored]

    env = growth.Environment(
        profile=place, temp=place, volumes=[], project_roots=[], cache_paths=[], exclusions=patterns
    )
    walker = growth.Walker(
        growth.make_default_lister(), growth.Budget(60, 1000, time.monotonic), patterns
    )
    found = growth._index_aggregates(Index(), env, walker)  # type: ignore[arg-type]
    assert [m.root.path for m in found] == [(link / "open/x").as_posix()]
    assert len(walker.excluded) == 1  # still counted, without a name


def _env(place: Path, entry: str, running: frozenset[str] = frozenset()) -> object:
    return regenerable.RegenerableEnv(
        home=place / "home",
        local_appdata=place / "local",
        temp_roots=(),
        crash_dump_roots=(),
        running_process_names=lambda: running,
        run_command=_refuses,  # type: ignore[arg-type]
        which=lambda name: name,
        has_open_handle=lambda _p: False,
        excluded_patterns=tuple(with_real_locations([entry])),
    )


def test_a_tool_does_not_run_on_a_cache_with_anything_excluded_in_it(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = place / "toolcache"
    (cache / "keepme").mkdir(parents=True)
    (cache / "keepme/x.bin").write_bytes(b"x")
    monkeypatch.setattr(regenerable, "_tool_cache_root", lambda *_: cache)
    base = place.as_posix()
    spec = next(s for s in regenerable.NATIVE_TOOLS if s.own_lock)
    for entry in (
        f"{base}/toolcache/keepme/*",
        f"{base}/*/keepme/*",
        "*/keepme/*",
        "re:/keepme/",
        "*keepme*",
    ):
        result = regenerable._run_native_tool(spec, _env(place, entry), apply=True)  # type: ignore[arg-type]
        assert result.status == "skipped_excluded", entry


def test_a_running_browser_is_reported_as_running(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = next(s for s in regenerable.BROWSERS if s.key != "firefox")
    cache = place / "local" / spec.profile_roots[0] / "Default" / spec.cache_dir_names[0]
    cache.mkdir(parents=True)
    (cache / "x.bin").write_bytes(b"x")
    monkeypatch.setattr(
        regenerable, "subtree_exclusion_match", lambda *_a, **_k: f"{UNREADABLE_PREFIX}: x>"
    )
    name = next(iter(spec.process_names))
    busy = regenerable._run_browser(spec, _env(place, "*zz*", frozenset({name})), apply=True)  # type: ignore[arg-type]
    assert (busy.status, busy.excluded) == ("skipped_browser_running", [])

    shut = regenerable._run_browser(spec, _env(place, "*zz*"), apply=True)  # type: ignore[arg-type]
    assert shut.status == "skipped_excluded"
    assert "could not be read" in shut.detail
    assert (cache / "x.bin").exists()


def test_a_long_list_stays_fast(place: Path) -> None:
    patterns = [f"{place.as_posix()}/folder-{i}/*" for i in range(3000)]
    first_matching_pattern(place / "x.bin", patterns)
    started = time.perf_counter()
    for i in range(20):
        first_matching_pattern(place / f"{i}.bin", patterns)
    assert time.perf_counter() - started < 1.0  # it was 5 s and more


def _deep(place: Path) -> Path:
    deep = place
    while len(str(deep)) < 300:
        deep = deep / ("d" * 40)
        Path(f"\\\\?\\{deep}").mkdir()
    return deep


def test_a_long_path_below_a_junction_in_a_system_folder_stays_protected(place: Path) -> None:
    deep = _deep(place)
    _winapi.CreateJunction(str(place / "real"), f"\\\\?\\{deep / 'out'}")
    config = Config.model_validate(
        {
            "safety": {
                "protected_roots": [f"{(place / ('d' * 40)).as_posix()}/*"],
                "deny": [_deny(place / ("d" * 40))],
            }
        }
    )
    validator = SafetyValidator(config)

    assert _verdict(validator, deep / "out/open/c.bin") is Verdict.BLOCKED
    # With Windows' long-path setting off, `resolve()` follows no junction this deep, and the path
    # counts as inside the system folder. With it on, its real place decides, as for a short one.
    if (deep / "out").resolve() == deep / "out":
        assert validator.path_is_protected_root(deep / "out/open/c.bin")
    dotted = Path(str(deep / "x.bin").replace("d" * 40, "d" * 40 + ".", 1))  # the same folder
    assert validator.path_is_protected_root(dotted)
    assert validator.exclusion_match(dotted) is not None


def test_undo_below_a_short_junction_in_a_system_folder_is_not_refused(place: Path) -> None:
    (place / "sys").mkdir()
    make_junction(place / "sys/out", place / "real")
    config = Config.model_validate(
        {"safety": {"protected_roots": [f"{(place / 'sys').as_posix()}/*"]}}
    )
    assert not SafetyValidator(config).path_is_protected_root(place / "sys/out/open/c.bin")


def test_a_mapped_drive_is_not_asked_about_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(safety, "is_remote_drive", lambda _: True)
    monkeypatch.setattr(os.path, "isjunction", _refuses)
    monkeypatch.setattr(os.path, "realpath", _refuses)
    folders = RealFolders(["Z:/work", "*private*"])

    assert folders.excluded("Z:/work/a/b")
    assert folders.excluded("Z:/x/private/b")
    assert not folders.excluded("Z:/x/open/b")


def test_growth_measures_nothing_below_a_long_root_that_leads_into_an_excluded_folder(
    place: Path,
) -> None:
    deep = place
    while len(str(deep)) < 300:
        deep = deep / ("d" * 40)
        Path(f"\\\\?\\{deep}").mkdir()
    _winapi.CreateJunction(str(place / "real"), f"\\\\?\\{deep / 'lk'}")
    walker = growth.Walker(
        _refuses, growth.Budget(60, 1000, time.monotonic), [_deny(place / "real")]
    )  # type: ignore[arg-type]

    assert not walker.begin(str(deep / "lk"))
    assert root_exclusion(deep / "lk/secret", [_deny(place / "real/secret")])[0] is not None


def test_the_temp_clean_keeps_a_link_that_an_exclusion_is_written_through(place: Path) -> None:
    temp = place / "temp"
    temp.mkdir()
    make_junction(temp / "lnk", place / "real")
    entry = f"{temp.as_posix()}/lnk/secret/*"
    env = dataclasses.replace(_env(place, entry), temp_roots=(temp,), min_age_seconds=-1.0)  # type: ignore[type-var]
    result = regenerable._aged_children(temp, env, "aged_temp", "t", "t", apply=True)
    assert (temp / "lnk").is_junction()
    assert result.excluded


# ------------------------------------------------------------------- found by the third review


def _clean_temp(place: Path, temp: Path, entry: str) -> object:
    env = dataclasses.replace(_env(place, entry), temp_roots=(temp,), min_age_seconds=-1.0)  # type: ignore[type-var]
    return regenerable._aged_children(temp, env, "aged_temp", "t", "t", apply=True)  # type: ignore[arg-type]


def test_a_link_is_kept_when_the_temp_folder_is_reached_another_way(place: Path) -> None:
    (place / "base/temp").mkdir(parents=True)
    make_junction(place / "alias", place / "base")
    make_junction(place / "base/temp/lnk", place / "real")
    _clean_temp(place, place / "alias/temp", _deny(place / "base/temp/lnk/secret"))
    assert (place / "base/temp/lnk").is_junction()


def test_every_link_of_a_chain_is_kept(place: Path) -> None:
    (place / "temp").mkdir()
    make_junction(place / "temp/mid", place / "real")
    make_junction(place / "first", place / "temp/mid")
    entry = _deny(place / "first/secret")
    _clean_temp(place, place / "temp", entry)
    assert (place / "temp/mid").is_junction()
    # the same for a folder that holds the middle link
    assert SafetyValidator(_config(entry)).exclusion_match(place / "temp", is_dir=True)


def test_a_folder_with_a_link_whose_target_is_away_is_kept(place: Path) -> None:
    (place / "temp/d").mkdir(parents=True)
    make_junction(place / "temp/d/lnk", place / "real")
    (place / "real").rename(place / "away")
    _clean_temp(place, place / "temp", _deny(place / "temp/d/lnk/secret"))
    assert (place / "temp/d/lnk").is_junction()


def test_a_folder_with_a_link_to_above_an_excluded_place_is_kept(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (place / "holder").mkdir()
    make_junction(place / "holder/jj", place / "real")
    listed: list[str] = []
    real_scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: listed.append(str(p)) or real_scandir(p))
    validator = SafetyValidator(_config(_deny(place / "real/secret")))

    assert validator.exclusion_match(place / "holder", is_dir=True)
    assert not [p for p in listed if "secret" in p or "jj" in p]


def test_a_link_to_an_unrelated_folder_blocks_nothing(place: Path) -> None:
    (place / "holder").mkdir()
    make_junction(place / "holder/jj", place / "other")
    validator = SafetyValidator(_config(_deny(place / "real/secret")))
    assert validator.exclusion_match(place / "holder", is_dir=True) is None


def _hold(place: Path, original: Path, held: Path) -> None:
    """A folder `held` in the vault that came from `original` and is due to go."""
    (held / "sub").mkdir(parents=True)
    (held / "sub/s.txt").write_bytes(b"v")
    entry = QuarantineManifestEntry(
        batch_id="batch_t",
        original_path=original,
        size_bytes=1,
        is_dir=True,
        category="old_installer",
        category_group="old_installers",
        rationale="t",
        rebuild_instruction="x",
        tier=Tier.A,
        method="vault",
        vault_path=held,
        retention_days=30,
        quarantined_at=1.0,
        retention_until=2.0,
    )
    append_manifest_entries(place / "vault/m.jsonl", [entry])


def _purge(place: Path, config: Config, *, apply: bool = True) -> PurgeReport:
    return purge_expired(
        apply=apply,
        manifest_path=place / "vault/m.jsonl",
        vault_dir=place / "vault",
        safety=SafetyValidator(config),
        now=100.0,
    )


def _named(name: str) -> Config:
    return Config.model_validate({"exclusions": {"project_names": [name]}})


def test_the_vault_keeps_what_was_excluded_since(place: Path) -> None:
    held = place / "vault/batch/work"
    _hold(place, place / "work", held)
    for config in (_named("sub"), _config(_deny(place / "work/sub"))):
        with pytest.raises(SafetyInvariantError):
            _purge(place, config)
        assert (held / "sub/s.txt").exists()
    _purge(place, _config(_deny(place / "work/another")))
    assert not held.exists()


@pytest.mark.parametrize(("came_from", "excluded"), [("link", "real"), ("real", "link")])
def test_the_vault_check_knows_both_places_of_a_junction(
    place: Path, came_from: str, excluded: str
) -> None:
    held = place / "vault/batch/work"
    _hold(place, place / came_from / "work", held)
    with pytest.raises(SafetyInvariantError):
        _purge(place, _config(_deny(place / excluded / "work/sub")))
    assert (held / "sub/s.txt").exists()


def test_where_the_vault_lies_does_not_stop_it_from_being_emptied(place: Path) -> None:
    for n, config in enumerate((_config(_deny(place / "vault")), _named("myapp"), _named("12ada"))):
        held = place / f"vault/myapp/12ada{n}_work"
        _hold(place, place / "work", held)
        assert _purge(place, config, apply=False).files_succeeded == 1
        assert _purge(place, config).files_succeeded == 1
        assert not held.exists()


def test_a_vault_copy_that_cannot_be_read_stays_and_the_others_go(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("one", "two", "three"):
        _hold(place, place / name, place / f"vault/batch/{name}")
    real_scandir = os.scandir

    def scandir(path: object) -> object:
        if str(path).replace("\\", "/").endswith("two/sub"):
            raise PermissionError(5, "Access is denied")
        return real_scandir(path)  # type: ignore[call-overload]

    monkeypatch.setattr(os, "scandir", scandir)
    config = _config(_deny(place / "elsewhere"))
    dry = _purge(place, config, apply=False)
    assert (dry.files_succeeded, dry.files_failed) == (2, 1)
    report = _purge(place, config)
    assert (report.files_succeeded, report.files_failed) == (2, 1)
    assert (place / "vault/batch/two/sub/s.txt").exists()
    assert not (place / "vault/batch/one").exists()
    monkeypatch.undo()
    assert _purge(place, config).files_succeeded == 1  # still due once it can be read


@pytest.mark.parametrize("away", ["the folder", "the target"])
def test_a_link_that_is_itself_the_item_is_kept(place: Path, away: str) -> None:
    config = _config(_deny(place / "link/secret"))
    gone = place / ("real/secret" if away == "the folder" else "real")
    gone.rename(place / "away")
    validator = SafetyValidator(config)
    make_junction(place / "alias", place)
    unrelated = SafetyValidator(_config(_deny(place / "linked/secret")))
    for link in (place / "link", place / "alias/link"):
        assert validator.exclusion_match(link, is_dir=True, removes_links=True)
        assert unrelated.exclusion_match(link, is_dir=True, removes_links=True) is None
        # a link that stays, as after a relocation, is judged by what is there
        assert validator.exclusion_match(link, is_dir=True) is None
    assert _verdict_of_folder(validator, place / "link") is Verdict.BLOCKED
    assert _verdict_of_folder(unrelated, place / "link") is not Verdict.BLOCKED


def _verdict_of_folder(validator: SafetyValidator, path: Path) -> Verdict:
    record = FileRecord(
        path=path, is_dir=True, size_bytes=1, attributes=0, ext="",
        git_repo_root=None, git_repo_clean=False, mtime=1.0, ctime=1.0,
    )  # fmt: skip
    return validator.evaluate(record).verdict


def test_a_link_in_a_vault_copy_goes_and_what_it_leads_to_is_not_looked_at(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = place / "vault/batch/work"
    _hold(place, place / "work", held)
    make_junction(held / "to_excluded", place / "real/secret")
    make_junction(held / "to_above", place / "real")
    _hold(place, place / "lnk", place / "vault/batch/other")
    entry_link = place / "vault/batch/other"
    (entry_link / "sub/s.txt").unlink()
    (entry_link / "sub").rmdir()
    entry_link.rmdir()
    make_junction(entry_link, place / "real/secret")
    listed: list[str] = []
    real_scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: listed.append(str(p)) or real_scandir(p))

    report = _purge(place, _config(_deny(place / "real/secret")), apply=False)
    assert (report.files_succeeded, report.files_failed) == (2, 0)
    assert not [p for p in listed if "to_" in p or "other" in p or "secret" in p]
    assert _purge(place, _config(_deny(place / "real/secret"))).files_succeeded == 2
    assert not held.exists()
    assert (place / "real/secret/a.bin").exists()


def test_a_link_in_a_vault_copy_that_is_excluded_by_name_is_kept(place: Path) -> None:
    held = place / "vault/batch/work"
    _hold(place, place / "work", held)
    make_junction(held / "myproj", place / "other")
    with pytest.raises(SafetyInvariantError):
        _purge(place, _named("myproj"))
    assert held.exists()


def test_what_is_at_the_old_path_now_does_not_stop_the_purge(place: Path) -> None:
    held = place / "vault/batch/work"
    _hold(place, place / "work", held)
    make_junction(place / "work", place / "other")  # an exclusion is written through it
    assert _purge(place, _config(_deny(place / "work/secret"))).files_succeeded == 1


class _Symlink:
    """What scandir gives for a symlink to a folder; making a real one needs a right."""

    def __init__(self, folder: str) -> None:
        self.name = "sym"
        self.path = folder + "\\sym"

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return follow_symlinks

    def is_symlink(self) -> bool:
        return True


@pytest.mark.parametrize("target", ["../real", "{place}/real", "{rooted}/real"])
def test_a_symlink_in_a_folder_is_treated_like_a_junction(
    place: Path, target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (place / "holder").mkdir()

    @contextlib.contextmanager
    def scandir(path: str) -> Iterator[list[_Symlink]]:
        yield [_Symlink(path)]

    monkeypatch.setattr(os, "scandir", scandir)
    stored = target.format(place=place, rooted=str(place)[2:]).replace("/", "\\")
    monkeypatch.setattr(os, "readlink", lambda _p: stored)

    def held_by(folder: str) -> str | None:
        return safety.subtree_exclusion_match(place / "holder", [_deny(place / folder)])

    assert held_by("real/secret")  # leads to above it
    assert held_by("real")
    assert held_by("holder/sym/secret")  # is written through it
    assert held_by("other") is None


def test_a_link_to_a_network_drive_is_not_followed_step_by_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(exclusion_locations, "is_remote_drive", lambda d: d.upper() == "Z:")
    monkeypatch.setattr(os.path, "isjunction", lambda p: asked.append(p) or p.endswith("lnk"))
    monkeypatch.setattr(os.path, "islink", lambda _p: False)
    monkeypatch.setattr(os, "readlink", lambda _p: "Z:\\a\\b")
    assert exclusion_locations._steps("C:/lnk/secret") == ["Z:/a/b/secret"]
    assert not [p for p in asked if "Z:" in p]


def test_a_long_dotted_path_still_has_its_contents_checked(place: Path) -> None:
    deep = _deep(place)
    Path(f"\\\\?\\{deep}\\myproj").mkdir()
    dotted = Path(str(deep).replace("d" * 40, "d" * 40 + ".", 1))
    assert SafetyValidator(_named("myproj")).exclusion_match(dotted, is_dir=True)
