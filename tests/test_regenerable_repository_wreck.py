from __future__ import annotations

# Windows' own Temp cleaning (Storage Sense) deletes the ordinary files of an old repository and
# leaves its folders and git's read-only objects. Such a wreck is not a repository any more, yet the
# folder named `.git` kept it in %TEMP% for ever: 6,861 of them on 30 Dec 2026.
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from reclaim import regenerable as rg
from tests.test_regenerable import DAY, NOW, FakeMachine, _age_dirs, _item, _write

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Temp")

OBJECT = "ab/" + "c" * 38


@pytest.fixture
def machine(tmp_path: Path) -> FakeMachine:
    return FakeMachine(tmp_path)


def _wreck(top: Path, *, age_days: float = 40.0) -> Path:
    """What Storage Sense leaves of `<top>/work`, cloned from `<top>/remote.git`."""
    for rel in ("work/.git/refs/heads", "work/.git/hooks", "work/app", "remote.git/refs/heads"):
        (top / rel).mkdir(parents=True)
    for repo in ("work/.git", "remote.git"):
        obj = _write(top / repo / "objects" / OBJECT, 60, age_days=age_days)
        obj.chmod(stat.S_IREAD)
    _write(top / "remote.git/objects/pack" / f"pack-{'d' * 40}.idx", 9, age_days=age_days)
    _age_dirs(top, age_days)
    return top


def _clean(machine: FakeMachine, **env: object) -> rg.RegenerableItemResult:
    report = rg.run_regenerable_clean(machine.env(**env), apply=True, audit_log_path=None)
    return _item(report, "temp0")


def test_a_wreck_goes_after_thirty_days(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "vignore-1")
    result = _clean(machine)
    assert not top.exists()
    assert (result.status, result.files_removed, result.entries_failed) == ("cleaned", 3, 0)


@pytest.mark.parametrize(("age_days", "gone"), [(8, False), (29.99, False), (30.01, True)])
def test_a_wreck_waits_longer_than_other_old_files(
    machine: FakeMachine, age_days: float, gone: bool
) -> None:
    top = _wreck(machine.temp / "w", age_days=age_days)
    result = _clean(machine)
    assert top.exists() is not gone
    assert ("remains of a git repo" in result.detail) is not gone


def test_one_folder_that_changed_lately_keeps_the_wreck(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    recent = NOW - 3 * DAY
    os.utime(top / "work" / "app", (recent, recent))
    assert _clean(machine).files_removed == 0
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


@pytest.mark.parametrize(
    "extra",
    [
        "work/.git/HEAD",
        "work/.git/config",
        "work/.git/index",
        "work/.git/packed-refs",
        "work/.git/refs/heads/main",
        "work/.git/logs/refs/heads/main",
        "work/app/page.tsx",
        "notes.txt",
        "work/.git/objects/ab/notes.txt",
        "work/.venv/pyvenv.cfg",
        "other/.git",
        # look like git's own files, but are not
        f"work/.git/objects/{OBJECT}.notes.txt",
        f"work/.git/objects/pack/pack-{'d' * 40}.idx.bak",
        "work/.git/objects/pack/pack-2024.docx",
        "work/.git/objects/pack/letter.txt",
        f"work/thesis/objects/pack/pack-{'d' * 40}.pack",
        "work/objects/info/commit-graph",
        f"work/data/objects/{OBJECT}",
        f"work/data/{OBJECT}",
        f"work/.git/refs/heads/objects/pack/pack-{'d' * 40}.pack",
    ],
)
def test_any_other_file_keeps_everything(machine: FakeMachine, extra: str) -> None:
    top = _wreck(machine.temp / "w")
    _write(top / extra, 5, age_days=400)
    _age_dirs(top, 400)
    before = sorted(top.rglob("*"))
    result = _clean(machine)
    assert sorted(top.rglob("*")) == before
    assert "for review: w" in result.detail


def test_a_second_guarded_folder_keeps_the_wreck(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    (top / "node_modules" / "left-pad").mkdir(parents=True)
    _age_dirs(top, 400)
    assert "for review: w" in _clean(machine).detail
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


def test_a_link_keeps_the_wreck_and_its_target(machine: FakeMachine, tmp_path: Path) -> None:
    import _winapi

    kept = _write(tmp_path / "elsewhere" / "keep.txt", 5, age_days=400)
    top = _wreck(machine.temp / "w")
    _winapi.CreateJunction(str(kept.parent), str(top / "work" / "link"))
    result = _clean(machine, now=lambda: NOW + 5000 * DAY)  # the link itself is new
    assert kept.exists() and (top / "work" / "link").exists()
    assert "for review: w" in result.detail


def test_a_git_folder_that_is_a_link_is_not_a_wreck(machine: FakeMachine, tmp_path: Path) -> None:
    import _winapi

    (tmp_path / "elsewhere").mkdir()
    top = machine.temp / "w"
    _write(top / "objects" / OBJECT, 5)
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(top / ".git"))
    assert "for review: w" in _clean(machine, now=lambda: NOW + 5000 * DAY).detail
    assert (top / ".git").exists()


def test_a_folder_that_cannot_be_read_keeps_the_wreck(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    top = _wreck(machine.temp / "w")
    real = os.scandir

    def refuse(path: object) -> object:
        if str(path).endswith("\\work\\app"):
            raise PermissionError(5, "Access is denied")
        return real(path)  # type: ignore[call-overload]

    monkeypatch.setattr(os, "scandir", refuse)
    assert _clean(machine).files_removed == 0
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


def test_an_open_object_is_left(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    held = top / "work" / ".git" / "objects" / OBJECT
    machine.locked.add(str(held))
    assert _clean(machine).files_skipped_in_use == 1
    assert held.exists()


def test_an_excluded_name_inside_keeps_the_wreck(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    (top / "work" / "my-secret-project").mkdir()
    _age_dirs(top, 40)
    before = sorted(top.rglob("*"))
    _clean(machine, excluded_patterns=("**/my-secret-project*", "**/my-secret-project*/**"))
    assert sorted(top.rglob("*")) == before


@pytest.mark.parametrize("name", [".git", ".venv", "node_modules", "site-packages"])
def test_empty_folders_alone_go_after_seven_days(machine: FakeMachine, name: str) -> None:
    top = machine.temp / "shell"
    (top / name / "a" / "b").mkdir(parents=True)
    _age_dirs(top, 8)
    _clean(machine)
    assert not top.exists()


def test_a_real_repository_is_kept_until_windows_wrecks_it(
    machine: FakeMachine, tmp_path: Path
) -> None:
    # The real git, not a hand-made imitation: every file it writes, and which ones are read-only.
    top = machine.temp / "real"
    repo = top / "repo"
    repo.mkdir(parents=True)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    (repo / "a.txt").write_text("a", encoding="utf-8")
    for args in (["init", "-q"], ["add", "a.txt"], ["commit", "-q", "-m", "a"], ["gc", "-q"]):
        subprocess.run([*git, *args], check=True)  # noqa: S603 -- fixed arguments
    (repo / "b.txt").write_text("b", encoding="utf-8")
    for args in (["add", "b.txt"], ["commit", "-q", "-m", "b"]):
        subprocess.run([*git, *args], check=True)  # noqa: S603
    later: dict[str, object] = {"now": lambda: NOW + 5000 * DAY}

    before = sorted(top.rglob("*"))
    assert "for review: real" in _clean(machine, **later).detail
    assert sorted(top.rglob("*")) == before

    for path in before:
        if path.is_file() and path.stat().st_mode & stat.S_IWRITE:
            path.unlink()
    assert any(p.is_file() for p in top.rglob("*")), "git's own objects are read-only"
    _clean(machine, **later)
    assert not top.exists()


def _git(cwd: Path, *args: str) -> str:
    git = ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    return subprocess.run([*git, *args], check=True, capture_output=True, text=True).stdout  # noqa: S603


def _repo(where: Path, *init: str) -> Path:
    where.mkdir(parents=True)
    _git(where, "init", "-q", *init)
    (where / "a.txt").write_text("a", encoding="utf-8")
    _git(where, "add", "a.txt")
    _git(where, "commit", "-q", "-m", "a")
    return where


def _storage_sense(top: Path) -> None:
    for path in sorted(top.rglob("*")):
        if path.is_file() and path.stat().st_mode & stat.S_IWRITE:
            path.unlink()


LATER: dict[str, object] = {"now": lambda: NOW + 5000 * DAY}


@pytest.mark.parametrize(
    "where", [".git", "x.git", "holder/x.git", "node_modules", "site-packages"]
)
def test_the_entry_itself_can_be_what_must_stay(
    machine: FakeMachine, tmp_path: Path, where: str
) -> None:
    # Before 30 Dec 2026 only the names INSIDE a Temp entry counted: `git init` in %TEMP% itself, or
    # a bare clone there, was deleted after 7 days.
    target = machine.temp / where
    if "git" in where:
        source = _repo(tmp_path / "source")
        target.parent.mkdir(parents=True, exist_ok=True)
        _git(tmp_path, "clone", "-q", "--bare", str(source), str(target))
    else:
        _write(target / "pkg" / "index.js", 5)
    before = sorted(machine.temp.rglob("*"))
    assert "for review" in _clean(machine, **LATER).detail
    assert sorted(machine.temp.rglob("*")) == before


def test_a_git_folder_with_only_its_settings_left_stays(machine: FakeMachine) -> None:
    kept = _write(machine.temp / ".git" / "config", 5)
    _age_dirs(machine.temp / ".git", 400)
    assert "for review: .git" in _clean(machine).detail
    assert kept.exists()


@pytest.mark.parametrize("name", [".git", "x.git"])
@pytest.mark.parametrize(("age_days", "gone"), [(29.99, False), (30.01, True)])
def test_a_wreck_that_is_the_entry_itself_waits_as_long(
    machine: FakeMachine, name: str, age_days: float, gone: bool
) -> None:
    top = machine.temp / name
    (top / "refs" / "heads").mkdir(parents=True)
    _write(top / "objects" / OBJECT, 5, age_days=age_days)
    _age_dirs(top, age_days)
    _clean(machine)
    assert top.exists() is not gone


@pytest.mark.parametrize("init", [("--object-format=sha256",), ("--ref-format=reftable",)])
def test_other_kinds_of_repositories(machine: FakeMachine, init: tuple[str, ...]) -> None:
    try:
        _repo(machine.temp / "r" / "repo", *init)
    except subprocess.CalledProcessError:
        pytest.skip("this git does not know the format")
    before = sorted((machine.temp / "r").rglob("*"))
    assert "for review: r" in _clean(machine, **LATER).detail
    assert sorted((machine.temp / "r").rglob("*")) == before


def test_objects_shared_with_a_repository_elsewhere_stay_read_only(
    machine: FakeMachine, tmp_path: Path
) -> None:
    # A local clone hard-links its objects. The read-only mark is what keeps Storage Sense, and
    # everybody else, from deleting them in the user's own repository.
    mine = _repo(tmp_path / "projects" / "mine")
    (machine.temp / "c").mkdir()
    _git(tmp_path, "clone", "-q", str(mine), str(machine.temp / "c" / "repo"))
    objects = [p for p in (mine / ".git" / "objects").rglob("*") if p.is_file()]
    assert all(p.stat().st_nlink == 2 for p in objects), "the clone shares its objects"
    _storage_sense(machine.temp / "c")
    result = _clean(machine, **LATER)
    assert not (machine.temp / "c").exists()
    assert result.entries_failed == 0
    assert all(not p.stat().st_mode & stat.S_IWRITE for p in objects)
    _git(mine, "fsck", "--strict")


def test_a_wreck_in_a_pytest_folder_waits_as_long(machine: FakeMachine) -> None:
    root = machine.temp / "pytest-of-u"
    young, old = (
        _wreck(root / "pytest-1", age_days=29.99),
        _wreck(root / "pytest-2", age_days=30.01),
    )
    before = sorted(young.rglob("*"))
    env = machine.env(pytest_temp_roots=(root,), pytest_temp_mode="delete")
    rg.run_regenerable_clean(env, apply=True, audit_log_path=None)
    assert sorted(young.rglob("*")) == before and not old.exists()


def test_each_file_is_asked_for_the_same_age(machine: FakeMachine) -> None:
    # While the first object is looked at, the ones in the other folders turn 10 days old.
    top = _wreck(machine.temp / "w")
    asked: list[str] = []

    def probe(path: str) -> bool:
        if not asked:
            for other in top.rglob("*"):
                if other.is_file() and str(other) != path:
                    other.chmod(stat.S_IWRITE)
                    os.utime(other, (NOW - 10 * DAY, NOW - 10 * DAY))
        asked.append(path)
        return False

    assert _clean(machine, has_open_handle=probe).files_removed == 1
    assert len([p for p in top.rglob("*") if p.is_file()]) == 2


@pytest.mark.parametrize("guard", ["node_modules", "venv"])
def test_a_kept_tree_is_not_read_to_its_end(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, guard: str
) -> None:
    for n in range(60):
        _write(machine.temp / "w" / guard / f"pkg{n}" / "sub" / "index.js", 1)
    listed: list[str] = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: (listed.append(str(p)), real(p))[1])
    result = rg._aged_children(machine.temp, machine.env(), "aged_temp", "temp0", "x", apply=False)
    assert "for review: w" in result.detail
    # TEMP, the entry, and the bounded first look
    assert len(listed) <= 2 + rg._FIRST_LOOK_FOLDERS


@pytest.mark.parametrize("name", [".git", "pyvenv.cfg"])
def test_a_guarded_file_that_is_the_entry_itself_stays(machine: FakeMachine, name: str) -> None:
    kept = _write(machine.temp / name, 5)
    assert f"for review: {name}" in _clean(machine).detail
    assert kept.exists()


def test_a_guarded_link_that_is_the_entry_itself_stays(
    machine: FakeMachine, tmp_path: Path
) -> None:
    import _winapi

    kept = _write(tmp_path / "elsewhere" / "a.js", 5)
    _winapi.CreateJunction(str(kept.parent), str(machine.temp / "node_modules"))
    assert "for review: node_modules" in _clean(machine, **LATER).detail
    assert (machine.temp / "node_modules" / "a.js").exists()


@pytest.mark.parametrize("late", ["zz/thesis.docx", "work/.git/HEAD", "work/objects/" + OBJECT])
def test_a_file_that_came_after_the_look_stays_whatever_its_date(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    """Moving or unpacking a file keeps its old date."""
    top = _wreck(machine.temp / "w")
    look = rg._scan_tree

    def look_then_come(*args: object, **kwargs: object) -> object:
        info = look(*args, **kwargs)  # type: ignore[arg-type]
        _write(top / late, 7, age_days=400)
        return info

    monkeypatch.setattr(rg, "_scan_tree", look_then_come)
    result = _clean(machine)
    assert (top / late).exists()
    kept = 1 if late.endswith("HEAD") else 0  # the objects of a repository that is back
    assert (result.files_removed, result.files_skipped_in_use) == (3 - kept, 1)


@pytest.mark.parametrize("folder", ["w/.git/refs", "w/plain", "pytest-of-me/pytest-3/x/.git"])
def test_a_file_that_came_into_an_empty_tree_stays(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    (machine.temp / folder).mkdir(parents=True)
    _age_dirs(machine.temp, 400)
    late = machine.temp / folder / "thesis.docx"
    remove = rg._delete_tree_contents

    def come_then_remove(*args: object, **kwargs: object) -> None:
        _write(late, 7, age_days=400)
        remove(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rg, "_delete_tree_contents", come_then_remove)
    pytest_roots = (machine.temp / "pytest-of-me",)
    rg.run_regenerable_clean(
        machine.env(pytest_temp_roots=pytest_roots, pytest_temp_mode="delete"),
        apply=True,
        audit_log_path=None,
    )
    assert late.exists()


def test_a_bare_repository_that_lost_its_empty_refs_stays(machine: FakeMachine) -> None:
    """After `git pack-refs` its `refs` is empty; a copy without empty folders has none, and one
    `mkdir refs` brings the repository back."""
    source = _repo(machine.temp.parent / "source")
    bare = machine.temp / "copy"
    _git(machine.temp.parent, "clone", "-q", "--bare", str(source), str(bare))
    _git(bare, "pack-refs", "--all")
    for folder in sorted((bare / "refs").rglob("*"), reverse=True):
        folder.rmdir()
    (bare / "refs").rmdir()
    for path in bare.rglob("*"):
        os.utime(path, (NOW - 400 * DAY, NOW - 400 * DAY))
    _age_dirs(machine.temp, 400)
    assert "for review: copy" in _clean(machine).detail
    (bare / "refs").mkdir()
    _git(bare, "fsck", "--strict")


def test_a_network_path_is_recognised_in_the_first_look(tmp_path: Path) -> None:
    share = "\\\\srv\\share\\t"

    class Listing(list[object]):
        def __enter__(self) -> Listing:
            return self

        def __exit__(self, *_a: object) -> None: ...

    class Entry:
        def __init__(self, path: str) -> None:
            self.path, self.name = path, path.rsplit("\\", 1)[1]

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return True

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            return tmp_path.stat()

    opened: list[str] = []

    def scandir(path: str) -> Listing:
        opened.append(path)
        return Listing([Entry(f"{path}\\secret")])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rg.os, "scandir", scandir)
        entry = Entry(f"{share}\\node_modules")
        assert rg._surely_guards(entry, ("//srv/share/t/node_modules/secret",)) is False  # type: ignore[arg-type]
    assert len(opened) == 1, "the folder itself, not the excluded one in it"


def test_the_first_look_does_not_go_through_a_link(
    machine: FakeMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its target can be an excluded folder under another name."""
    import _winapi

    target = tmp_path / "elsewhere"
    _write(target / "a.txt", 3, age_days=400)
    link = machine.temp / "w" / "node_modules" / "pkg"
    link.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(target), str(link))
    opened: list[str] = []
    real = os.scandir
    monkeypatch.setattr(rg.os, "scandir", lambda p: (opened.append(str(p)), real(p))[1])
    assert "for review: w" in _clean(machine).detail
    assert not [p for p in opened if "pkg" in p or "elsewhere" in p]
    assert (target / "a.txt").exists()


def test_each_file_in_a_pytest_folder_is_asked_for_thirty_days(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = machine.temp / "pytest-of-me"
    changed = _wreck(root / "pytest-3") / "work" / ".git" / "objects" / OBJECT
    remove = rg._delete_tree_contents

    def change_then_remove(*args: object, **kwargs: object) -> None:
        changed.chmod(stat.S_IWRITE)
        os.utime(changed, (NOW - 20 * DAY, NOW - 20 * DAY))
        remove(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rg, "_delete_tree_contents", change_then_remove)
    rg.run_regenerable_clean(
        machine.env(pytest_temp_roots=(root,), pytest_temp_mode="delete"),
        apply=True,
        audit_log_path=None,
    )
    assert changed.exists(), "20 days old by then, younger than the 30 a wreck waits"


def test_a_git_folder_whose_head_is_a_folder_stays(machine: FakeMachine) -> None:
    """Git never makes that, so nobody knows what it is."""
    top = _wreck(machine.temp / "w")
    (top / "work" / ".git" / "HEAD").mkdir()
    _age_dirs(top, 400)
    assert "for review: w" in _clean(machine).detail
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


@pytest.mark.parametrize("left", ["config", "packed-refs", "refs/heads/main"])
def test_a_bare_repository_with_more_than_objects_left_stays(
    machine: FakeMachine, left: str
) -> None:
    top = _wreck(machine.temp / "w")
    _write(top / "remote.git" / left, 5)
    _age_dirs(top, 400)
    before = sorted(top.rglob("*"))
    assert "for review: w" in _clean(machine).detail
    assert sorted(top.rglob("*")) == before


def test_the_first_look_never_opens_an_excluded_folder(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(machine.temp / "w" / "node_modules" / "secret-proj" / "a" / "x.js", 5)
    _age_dirs(machine.temp / "w", 400)
    listed: list[str] = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: (listed.append(str(p)), real(p))[1])
    result = _clean(machine, excluded_patterns=("**/secret-proj", "**/secret-proj/**"))
    assert listed and not [p for p in listed if "secret-proj" in p]
    assert len(result.excluded) == 1


def test_a_repository_that_comes_back_in_a_pytest_folder_stays(machine: FakeMachine) -> None:
    # While the first file is looked at, `HEAD` returns and every date is set back.
    root = machine.temp / "pytest-of-u"
    top = _wreck(root / "pytest-3")
    before = sorted(top.rglob("*"))
    head = top / "work" / ".git" / "HEAD"

    def probe(_path: str) -> bool:
        if not head.exists():
            _write(head, 7, age_days=40)
            _age_dirs(top, 40)
        return False

    env = machine.env(pytest_temp_roots=(root,), pytest_temp_mode="delete", has_open_handle=probe)
    rg.run_regenerable_clean(env, apply=True, audit_log_path=None)
    assert sorted(top.rglob("*")) == sorted([*before, head])


def test_a_shared_object_somebody_opened_is_reported_as_failed(
    machine: FakeMachine, tmp_path: Path
) -> None:
    (tmp_path / "mine").mkdir()
    top = _wreck(machine.temp / "w")
    shared = top / "work" / ".git" / "objects" / OBJECT
    os.link(shared, tmp_path / "mine" / "object")
    with shared.open("rb"):
        result = _clean(machine)
    assert result.entries_failed >= 1
    assert shared.exists()
    assert not shared.stat().st_mode & stat.S_IWRITE


def _after_the_look(monkeypatch: pytest.MonkeyPatch, change: object) -> None:
    """Runs `change` when the look at the tree is over and before the first delete."""
    remove = rg._delete_tree_contents

    def change_then_remove(*args: object, **kwargs: object) -> None:
        change()  # type: ignore[operator]
        remove(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rg, "_delete_tree_contents", change_then_remove)


@pytest.mark.parametrize("back", ["HEAD", "config", "refs/heads/main"])
def test_a_repository_that_is_back_before_the_first_delete_keeps_its_objects(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, back: str
) -> None:
    git = _wreck(machine.temp / "w") / "work" / ".git"
    files = [git / "HEAD", git / back]
    _after_the_look(monkeypatch, lambda: [_write(f, 7, age_days=400) for f in files])
    _clean(machine)
    assert (git / "objects" / OBJECT).exists() and (git / "refs" / "heads").exists()
    assert all(f.exists() for f in files)


def test_a_head_that_comes_back_at_the_first_object_keeps_them_all(machine: FakeMachine) -> None:
    git = _wreck(machine.temp / "w") / "work" / ".git"
    (git / "objects" / OBJECT).chmod(stat.S_IWRITE)
    for i in range(3):
        _write(git / "objects" / "ab" / f"{i}{'e' * 37}", 5, age_days=40)
    _age_dirs(machine.temp / "w", 40)
    probed: list[str] = []

    def probe(path: str) -> bool:
        if ".git\\objects" in str(path) and "remote.git" not in str(path):
            probed.append(str(path))
            _write(git / "HEAD", 7, age_days=400)
        return False

    _clean(machine, has_open_handle=probe)
    assert len(probed) == 1
    assert len(list((git / "objects" / "ab").iterdir())) == 4
    assert (git / "HEAD").exists()


@pytest.mark.parametrize("deep", [False, True])
@pytest.mark.parametrize("kind", ["wreck", "plain"])
def test_a_waiting_folder_swapped_for_a_link_is_not_followed(
    machine: FakeMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, deep: bool
) -> None:
    import _winapi

    top = machine.temp / "w"
    live = tmp_path / "live"
    if kind == "wreck":
        _wreck(top)
        names, inside = ("work", "remote.git"), f"objects/{OBJECT}"
        kept = [_write(live / (".git/" + inside), 5, age_days=400), live / ".git" / "refs"]
        kept += [_write(live / inside, 5, age_days=400)]
        (live / ".git" / "refs").mkdir()
    else:
        names, inside = ("a", "b"), "x/y/1.txt" if deep else "1.txt"
        for name in names:
            _write(top / name / inside, 5, age_days=40)
        _age_dirs(top, 40)
        kept = [_write(live / inside, 5, age_days=40), live / "x" / "empty"]
        (live / "x" / "empty").mkdir(parents=True)
    swapped: list[Path] = []
    opened: list[str] = []
    real = os.scandir
    monkeypatch.setattr(rg.os, "scandir", lambda p: (opened.append(str(p)), real(p))[1])

    def probe(path: str) -> bool:
        if not swapped:
            waiting = top / next(n for n in names if f"\\w\\{n}\\" not in str(path))
            waiting.rename(tmp_path / "moved")
            _winapi.CreateJunction(str(live), str(waiting))
            swapped.append(waiting)
            opened.clear()
        return False

    _clean(machine, has_open_handle=probe)
    assert swapped and all(p.exists() for p in kept)
    assert not [p for p in opened if str(swapped[0]) in p], "not even listed: it can be excluded"


@pytest.mark.parametrize("where", ["w/.git", "w/plain"])
def test_an_empty_folder_behind_a_new_link_stays(
    machine: FakeMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """The link takes the place of a folder that is listed already, before it is removed."""
    import _winapi

    folder = machine.temp / where
    (folder / "a" / "b").mkdir(parents=True)
    _age_dirs(machine.temp / "w", 40)
    mine = tmp_path / "mine"
    (mine / "b").mkdir(parents=True)
    real, deleting = os.scandir, []

    class Listed(list[os.DirEntry[str]]):
        def __enter__(self) -> Listed:
            return self

        def __exit__(self, *_a: object) -> None: ...

    def scandir(path: str) -> Listed:
        with real(path) as it:
            found = Listed(it)
        if deleting and str(path).endswith("\\a\\b") and not (tmp_path / "moved").exists():
            (folder / "a").rename(tmp_path / "moved")
            _winapi.CreateJunction(str(mine), str(folder / "a"))
        return found

    _after_the_look(monkeypatch, lambda: deleting.append(1))
    monkeypatch.setattr(rg.os, "scandir", scandir)
    _clean(machine)
    assert (tmp_path / "moved").exists() and (mine / "b").exists()


def _pytest_clean(machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, change: object) -> None:
    """`change` happens between the two looks at a folder of pytest's."""
    real = rg._any_open_handle

    def probe(*args: object, **kwargs: object) -> object:
        change()  # type: ignore[operator]
        _age_dirs(machine.temp / "pytest-of-u", 8)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rg, "_any_open_handle", probe)
    env = machine.env(pytest_temp_roots=(machine.temp / "pytest-of-u",), pytest_temp_mode="delete")
    rg.run_regenerable_clean(env, apply=True, audit_log_path=None)


def test_an_old_file_that_comes_into_an_empty_pytest_folder_stays(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    late = machine.temp / "pytest-of-u" / "pytest-3" / "a" / "thesis.docx"
    late.parent.mkdir(parents=True)
    _age_dirs(machine.temp / "pytest-of-u", 8)
    _pytest_clean(machine, monkeypatch, lambda: _write(late, 7, age_days=400))
    assert late.exists()


def test_a_pytest_folder_is_judged_by_what_it_is_now(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plain at the first look, a wreck of 8 days at the second, with as many files."""
    top = machine.temp / "pytest-of-u" / "pytest-3"
    plain = _write(top / "a.txt", 5, age_days=8)
    _age_dirs(machine.temp / "pytest-of-u", 8)
    kept = top / "x.git" / "objects" / OBJECT

    def change() -> None:
        plain.unlink()
        _write(kept, 5, age_days=8)
        (top / "x.git" / "refs").mkdir()

    _pytest_clean(machine, monkeypatch, change)
    assert kept.exists()


def test_the_first_look_does_not_open_a_guarded_name_that_is_a_link(
    machine: FakeMachine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import _winapi

    _write(tmp_path / "elsewhere" / "a.txt", 3, age_days=400)
    (machine.temp / "w").mkdir()
    link = machine.temp / "w" / "node_modules"
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(link))
    opened: list[str] = []
    real = os.scandir
    monkeypatch.setattr(rg.os, "scandir", lambda p: (opened.append(str(p)), real(p))[1])
    _clean(machine)
    assert opened and not [p for p in opened if "node_modules" in p or "elsewhere" in p]
    assert link.exists()


def _at_the_first_probe(change: object) -> tuple[object, list[str]]:
    """Runs `change` while the first file is probed for open handles, after which it would go."""
    seen: list[str] = []

    def probe(path: str) -> bool:
        seen.append(path)
        if len(seen) == 1:
            change()  # type: ignore[operator]
        return False

    return probe, seen


@pytest.mark.parametrize("file", ["config", "packed-refs"])
def test_any_file_that_is_back_in_the_git_folder_keeps_the_objects(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch, file: str
) -> None:
    top = _wreck(machine.temp / "w")
    git = top / "work" / ".git"
    _after_the_look(monkeypatch, lambda: _write(git / file, 5, age_days=400))
    _clean(machine)
    assert (git / "objects" / OBJECT).exists() and (git / file).exists()


@pytest.mark.parametrize("above", ["w", "\u0130\u0130", "objects/x"])
def test_a_repository_that_is_back_during_the_probe_stays_as_it_is(
    machine: FakeMachine, above: str
) -> None:
    """The object being probed, the empty folders git needs, and a submodule's objects."""
    top = _wreck(machine.temp / above)
    git = top / "work" / ".git"
    inner = _write(git / "modules" / "sub" / "objects" / OBJECT, 60, age_days=40)
    (git / "modules" / "sub" / "refs").mkdir()
    # Only this repository: whichever object is probed first is one of its own.
    for path in sorted((top / "remote.git").rglob("*"), reverse=True):
        path.chmod(stat.S_IWRITE)
        path.rmdir() if path.is_dir() else path.unlink()
    (top / "remote.git").rmdir()
    _age_dirs(machine.temp, 40)
    probe, seen = _at_the_first_probe(lambda: _write(git / "HEAD", 23, age_days=400))
    result = _clean(machine, has_open_handle=probe)
    assert seen and result.files_removed == 0
    assert (git / "objects" / OBJECT).exists() and inner.exists()
    assert (git / "refs" / "heads").is_dir() and (git / "HEAD").exists()


@pytest.mark.parametrize("swapped", ["w", "w/a"])
def test_a_folder_swapped_for_a_link_while_it_is_emptied_is_not_followed(
    machine: FakeMachine, tmp_path: Path, swapped: str
) -> None:
    """Moved away with a link left in its place: same names, sizes and dates behind the link."""
    import _winapi

    for rel in ("w/a/1", "w/a/2", "w/b/1", "w/b/2"):
        _write(machine.temp / rel, 5, age_days=40)
    _age_dirs(machine.temp / "w", 40)
    folder = machine.temp / swapped
    moved = tmp_path / "moved"

    def swap() -> None:
        folder.rename(moved)
        _winapi.CreateJunction(str(moved), str(folder))

    order: list[str] = []

    def probe(path: str) -> bool:
        order.append(path)
        if not moved.exists() and f"{os.sep}a{os.sep}" in path:
            swap()
        return False

    _clean(machine, has_open_handle=probe)
    assert moved.exists(), order
    left = sorted(p.relative_to(moved).as_posix() for p in moved.rglob("*") if p.is_file())
    assert [x for x in left if "b/" not in x] == (["a/1", "a/2"] if swapped == "w" else ["1", "2"])


def test_a_link_inside_a_folder_swapped_for_a_link_stays(
    machine: FakeMachine, tmp_path: Path
) -> None:
    import _winapi

    folder = machine.temp / "w" / "a"
    _write(folder / "1", 5, age_days=40)
    (tmp_path / "target").mkdir()
    _winapi.CreateJunction(str(tmp_path / "target"), str(folder / "2"))
    _age_dirs(machine.temp / "w", 40)
    moved = tmp_path / "moved"

    def swap() -> None:
        folder.rename(moved)
        _winapi.CreateJunction(str(moved), str(folder))

    probe, seen = _at_the_first_probe(swap)
    _clean(machine, has_open_handle=probe, now=lambda: NOW + 400 * DAY)
    assert seen and (moved / "1").exists() and (moved / "2").is_junction()


def test_empty_folders_go_whatever_they_are_called(machine: FakeMachine) -> None:
    """An empty folder called `head` next to `objects` is not a repository that comes back."""
    top = machine.temp / "w" / "mesh"
    for name in ("objects", "head", "body"):
        (top / name).mkdir(parents=True)
    _age_dirs(machine.temp / "w", 40)
    _clean(machine)
    assert not (machine.temp / "w").exists()


def test_a_head_that_cannot_be_looked_at_counts_as_there(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    top = _wreck(machine.temp / "w")
    real = os.lstat

    def lstat(path: str) -> os.stat_result:
        if str(path).endswith("\\HEAD"):
            raise PermissionError("access denied")
        return real(path)

    _after_the_look(monkeypatch, lambda: monkeypatch.setattr(rg.os, "lstat", lstat))
    assert _clean(machine).files_removed == 0
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


@pytest.mark.parametrize("how", ["as a link", "without refs"])
def test_a_head_that_comes_back_at_the_first_object_counts(
    machine: FakeMachine, tmp_path: Path, how: str
) -> None:
    """After the folder was listed, so only the look for `HEAD` itself can notice it."""
    import _winapi

    git = _wreck(machine.temp / "w") / "work" / ".git"
    for i in range(3):
        _write(git / "objects" / "ab" / f"{i}{'e' * 37}", 5, age_days=400)
    _age_dirs(machine.temp / "w", 400)
    probed: list[str] = []

    def probe(path: str) -> bool:
        if "work\\.git\\objects" in str(path):
            probed.append(str(path))
            if len(probed) == 1 and how == "as a link":
                (tmp_path / "elsewhere").mkdir()
                _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(git / "HEAD"))
            elif len(probed) == 1:
                for folder in sorted((git / "refs").rglob("*"), reverse=True):
                    folder.rmdir()
                (git / "refs").rmdir()
                _write(git / "HEAD", 7, age_days=400)
        return False

    _clean(machine, has_open_handle=probe)
    assert len(probed) == 1
    assert len(list((git / "objects" / "ab").iterdir())) == 4
