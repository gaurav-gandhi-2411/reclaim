"""A restored git worktree always gets its files back, and git is connected to it only once its own
entry is in the repository again. Until then git refuses to work in the folder."""

from __future__ import annotations

import _winapi
import dataclasses
import json
import os
import shutil
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import BinaryIO, TextIO

import pytest
from agent_fixtures import commit_file, git, worktree_listed
from test_agent_artifacts_flow import Setup, _apply, _build, _detect, setup  # noqa: F401

from reclaim import agent_artifacts as aa
from reclaim import cli, executor
from reclaim.api.service import list_quarantine_batches, restore_response
from reclaim.api.state import AppState
from reclaim.config import SafetyConfig
from reclaim.executor import RestoreReport, restore_batch
from reclaim.safety import SafetyValidator

pytestmark = [
    pytest.mark.skipif(shutil.which("git") is None, reason="git is required"),
    pytest.mark.usefixtures("setup"),
]


def _vaulted(s: Setup) -> tuple[str, Path, Path]:
    report = _apply(s, [_detect(s)[aa.CAT_WORKTREE]])
    vaulted = next(i.vault_path for i in report.items if i.category == aa.CAT_WORKTREE)
    assert vaulted is not None and vaulted.is_dir()
    return report.batch_id, vaulted, s.repo / ".git" / "worktrees" / s.wt.name


def _restore(s: Setup, batch: str, safety: SafetyValidator | None = None) -> RestoreReport:
    return restore_batch(
        batch, manifest_path=s.manifest, vault_dir=s.vault, safety=safety or s.safety
    )


def _other(s: Setup) -> Path:
    """Another worktree gets the same entry name, on its own branch and with staged work."""
    other = s.root / "elsewhere" / s.wt.name
    git(s.repo, "worktree", "add", "-q", "-b", "other", str(other))
    (other / "staged.txt").write_text("staged work", encoding="utf-8")
    git(other, "add", "staged.txt")
    return other


def _other_is_untouched(s: Setup, other: Path) -> None:
    assert worktree_listed(s.repo, other)
    assert git(other, "branch", "--show-current").stdout.strip() == "other"
    assert git(other, "status", "--porcelain").stdout == "A  staged.txt\n"


def _no_debris(s: Setup) -> None:
    assert [p.name for p in (s.repo / ".git").iterdir() if p.name.startswith("reclaim-")] == []


def _works(s: Setup) -> None:
    assert worktree_listed(s.repo, s.wt)
    assert git(s.wt, "status", "--porcelain").stdout == ""
    assert git(s.wt, "branch", "--show-current").stdout.strip() == "feat"
    assert not (s.wt / aa.ADMIN_BACKUP_DIR).exists()
    assert not aa.is_disconnected(s.wt)
    assert not (s.wt / aa.DETACHED_POINTER).exists()
    _no_debris(s)


def _back_without_git(s: Setup) -> None:
    """The files are there, git does not use the folder, and a repair by hand is possible."""
    assert (s.wt / "README.md").is_file()
    assert aa.is_disconnected(s.wt)
    assert git(s.wt, "status", check=False).returncode != 0
    assert (s.wt / aa.DETACHED_POINTER).is_file()
    assert (s.wt / aa.ADMIN_BACKUP_DIR / "admin" / "HEAD").is_file()
    assert (s.wt / aa.ADMIN_BACKUP_DIR / "admin" / "index").is_file()
    _no_debris(s)


def _at_rename(
    monkeypatch: pytest.MonkeyPatch, when: Callable[[Path, Path], bool], act: Callable[[], None]
) -> None:
    """Another program does something right before one of our renames, once."""
    real, done = aa._rename_patiently, []

    def rename(source: Path, target: Path, *, replace: bool = False) -> None:
        if not done and when(source, target):
            done.append(1)
            act()
        real(source, target, replace=replace)

    monkeypatch.setattr(aa, "_rename_patiently", rename)


def _into_place(_source: Path, target: Path) -> bool:
    return target.parent.name == "worktrees"


def _gets_its_name_back(source: Path, target: Path) -> bool:
    return target.name == ".git" and source.name.startswith(aa.DETACHED_POINTER)


def test_an_ordinary_restore_connects_git_again(setup: Setup) -> None:  # noqa: F811
    batch, _vault, _admin = _vaulted(setup)
    assert _restore(setup, batch).files_succeeded == 1
    _works(setup)
    commit_file(setup.wt, "after.txt", "x", "after")


def test_the_name_is_taken_right_before_our_entry_gets_there(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    others: list[Path] = []
    _at_rename(monkeypatch, _into_place, lambda: others.append(_other(setup)))
    assert _restore(setup, batch).files_succeeded == 1
    _back_without_git(setup)
    _other_is_untouched(setup, others[0])


def test_the_name_was_taken_while_the_folder_was_in_the_vault(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    other = _other(setup)
    real, seen = executor._atomic_move, []

    def move(src: Path, dst: Path, **kw: object) -> None:
        seen.append(aa.is_disconnected(src))
        real(src, dst, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(executor, "_atomic_move", move)
    assert _restore(setup, batch).files_succeeded == 1
    assert seen == [True], "for a moment git in the folder would have used the other's entry"
    _back_without_git(setup)
    _other_is_untouched(setup, other)


@pytest.mark.parametrize("command", [("worktree", "prune"), ("gc", "-q", "--prune=now")])
def test_git_cleaning_up_before_the_pointer_is_back_does_not_take_the_entry(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    command: tuple[str, ...],
) -> None:
    batch, vaulted, _admin = _vaulted(setup)
    # Older than the three months after which `git gc` drops the entry of a missing folder.
    for file in (vaulted / aa.ADMIN_BACKUP_DIR / "admin").rglob("*"):
        os.utime(file, (1_600_000_000, 1_600_000_000))
    ran: list[int] = []

    def clean_up() -> None:
        ran.append(git(setup.repo, *command).returncode)

    _at_rename(monkeypatch, _gets_its_name_back, clean_up)
    assert _restore(setup, batch).files_succeeded == 1
    assert ran == [0]
    _works(setup)


def test_the_entry_changes_hands_before_the_pointer_is_back(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even an entry removed by hand and given to another worktree."""
    batch, _vault, admin = _vaulted(setup)
    others: list[Path] = []

    def take() -> None:
        shutil.rmtree(admin)
        others.append(_other(setup))

    _at_rename(monkeypatch, _gets_its_name_back, take)
    assert _restore(setup, batch).files_succeeded == 1
    _back_without_git(setup)
    _other_is_untouched(setup, others[0])


def test_the_entry_is_gone_before_the_pointer_is_back(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, admin = _vaulted(setup)
    _at_rename(monkeypatch, _gets_its_name_back, lambda: shutil.rmtree(admin))
    assert _restore(setup, batch).files_succeeded == 1
    _back_without_git(setup)


def test_a_kept_entry_that_changes_hands_after_the_look_loses_nothing(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The entry was still there and changes hands by hand: no file of the other's is changed, and
    the folder is not connected to it."""
    batch, vaulted, admin = _vaulted(setup)
    shutil.copytree(vaulted / aa.ADMIN_BACKUP_DIR / "admin", admin)
    real, others = aa._Entry.is_of, []

    def is_of(self: aa._Entry, restored: Path) -> bool:
        answer = real(self, restored)
        if not others:
            assert answer
            shutil.rmtree(admin)
            others.append(setup.root / "elsewhere" / setup.wt.name)
            git(setup.repo, "worktree", "add", "-q", "-b", "o", str(others[0]))
            others.append({p.name: p.read_bytes() for p in admin.iterdir() if p.is_file()})
        return answer

    monkeypatch.setattr(aa._Entry, "is_of", is_of)
    assert _restore(setup, batch).files_succeeded == 1
    _back_without_git(setup)
    assert {n: (admin / n).read_bytes() for n in others[1]} == others[1]
    assert aa._admin_owned_by(admin, others[0])


@pytest.mark.parametrize("entry", ["built by us", "still there"])
def test_the_pointer_does_not_go_back_even_for_a_moment_when_the_entry_is_anothers(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    """The entry changes hands right after it was put in place or filled from our copy. Putting the
    pointer back and taking it away again would end in the same state, but git run in the folder in
    between would work on the other worktree's index."""
    batch, vaulted, admin = _vaulted(setup)
    others: list[Path] = []
    put_back: list[Path] = []
    real_rename, real_copy = aa._rename_patiently, aa._copy_entry

    def take() -> None:
        if not others:
            shutil.rmtree(admin)
            others.append(_other(setup))

    def rename(source: Path, target: Path, *, replace: bool = False) -> None:
        if _gets_its_name_back(source, target):
            put_back.append(target)
        real_rename(source, target, replace=replace)
        if _into_place(source, target):
            take()

    def copy(saved: Path, target: Path) -> None:
        real_copy(saved, target)
        if target == admin:
            take()

    monkeypatch.setattr(aa, "_rename_patiently", rename)
    if entry == "still there":
        shutil.copytree(vaulted / aa.ADMIN_BACKUP_DIR / "admin", admin)
        monkeypatch.setattr(aa, "_copy_entry", copy)
    assert _restore(setup, batch).files_succeeded == 1
    assert len(others) == 1, "the entry never changed hands: this test would prove nothing"
    assert aa._admin_owned_by(admin, others[0])
    assert put_back == []
    _back_without_git(setup)
    _other_is_untouched(setup, others[0])


def test_a_move_that_fails_leaves_the_vault_and_the_repository_as_they_were(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, vaulted, admin = _vaulted(setup)
    real, calls = executor._atomic_move, []

    def move(src: Path, dst: Path, **kw: object) -> None:
        calls.append(admin.exists())
        raise PermissionError(13, "in use")

    monkeypatch.setattr(executor, "_atomic_move", move)
    assert _restore(setup, batch).files_failed == 1
    assert calls == [False]
    assert not aa.is_disconnected(vaulted) and not (vaulted / aa.DETACHED_POINTER).exists()
    assert not admin.exists()
    monkeypatch.setattr(executor, "_atomic_move", real)
    assert _restore(setup, batch).files_succeeded == 1
    _works(setup)


@pytest.mark.parametrize("gone", [False, True])
def test_a_restore_cut_off_after_the_pointer_was_renamed_can_be_repeated(
    setup: Setup,  # noqa: F811
    gone: bool,
) -> None:
    batch, vaulted, _admin = _vaulted(setup)
    assert aa.detach_pointer(vaulted)  # and here the PC loses power
    assert aa.is_disconnected(vaulted)
    if gone:  # or between the two renames
        (vaulted / ".git").unlink()
    assert _restore(setup, batch).files_succeeded == 1
    _works(setup)


def test_the_name_for_the_pointer_is_taken(setup: Setup) -> None:  # noqa: F811
    batch, vaulted, _admin = _vaulted(setup)
    (vaulted / aa.DETACHED_POINTER).write_text("from an earlier restore", encoding="utf-8")
    assert _restore(setup, batch).files_succeeded == 1
    assert worktree_listed(setup.repo, setup.wt)
    assert git(setup.wt, "branch", "--show-current").stdout.strip() == "feat"
    text = (setup.wt / aa.DETACHED_POINTER).read_text(encoding="utf-8")
    assert text == "from an earlier restore"


def _full(path: Path, _data: bytes) -> None:
    raise OSError(28, "No space left on device", str(path))


@pytest.mark.parametrize("nested", [False, True])
def test_a_full_disk_never_leaves_the_folder_on_another_worktrees_entry(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    nested: bool,
) -> None:
    """No placeholder can be written. Inside another repository the pointer has to stay, because
    `git clean` there would take a folder without one; the user is told, and can try again."""
    batch, _vault, _admin = _vaulted(setup)
    other = _other(setup)
    if nested:  # not right above it: git looks at every folder on the way up
        (setup.root.parent / ".git").mkdir()

    with monkeypatch.context() as m:
        m.setattr(aa, "_write_ours", _full)
        (item,) = _restore(setup, batch).items
    assert item.succeeded and (setup.wt / "README.md").is_file()
    assert item.note is not None and "belongs to another worktree" in item.note
    assert (setup.wt / ".git").exists() is nested
    assert ("do not run git in it" in item.note) is nested
    assert item.note.endswith("The undo command for the same batch tries again")
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert shown.without_git_count == 1
    (again,) = _restore(setup, batch).items  # there is space now
    assert again.note is not None and "belongs to another worktree" in again.note
    _back_without_git(setup)
    _other_is_untouched(setup, other)
    git(setup.repo, "worktree", "remove", "--force", str(other))
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)


def test_an_entry_that_is_still_ours_never_loses_its_pointer(
    setup: Setup,  # noqa: F811
) -> None:
    """Without a `.git` in the folder, `git worktree prune` would drop the entry, and with it a
    commit that is nowhere else."""
    for above in setup.wt.parents:
        assert not (above / ".git").exists()  # else this test would say nothing
    assert not aa._put_aside(setup.wt, lambda _p: False)
    assert (setup.wt / ".git").is_file()


def test_a_pointer_that_cannot_be_renamed_never_costs_the_files(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    other = _other(setup)
    real = aa._rename_patiently

    def rename(source: Path, target: Path, *, replace: bool = False) -> None:
        if source.name in ("pointer", ".git"):
            raise PermissionError(13, "denied")
        real(source, target, replace=replace)

    monkeypatch.setattr(aa, "_rename_patiently", rename)
    assert _restore(setup, batch).files_succeeded == 1
    assert (setup.wt / "README.md").is_file()
    _other_is_untouched(setup, other)
    note = aa.after_restore(setup.wt, repo_excluded=lambda _p: False)
    assert note is not None and "could NOT be renamed: do not run git in it" in note


@pytest.mark.parametrize("what", ["full disk", "no access"])
def test_an_entry_that_cannot_be_written_never_costs_the_files(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    what: str,
) -> None:
    """The reviewed version kept the folder in the vault, where it would have been purged."""
    batch, _vault, admin = _vaulted(setup)
    real = shutil.copytree

    def copytree(*args: object, **kw: object) -> object:
        if what == "no access":
            raise PermissionError(13, "Access is denied")
        real(*args, **kw)  # type: ignore[arg-type]
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(aa.shutil, "copytree", copytree)
    assert _restore(setup, batch).files_succeeded == 1
    assert not admin.exists()
    _back_without_git(setup)


@pytest.mark.parametrize("where", ["own name", "inside"])
def test_a_folder_excluded_since_it_was_vaulted_goes_back_without_git(
    setup: Setup,  # noqa: F811
    tmp_path: Path,
    where: str,
) -> None:
    (setup.wt / "inner-secret").mkdir()
    batch, _vault, admin = _vaulted(setup)
    name = setup.wt.name if where == "own name" else "inner-secret"
    (tmp_path / "again").mkdir()
    later = _build(
        tmp_path / "again", setup.root, setup.repo, setup.wt, setup.clone, setup.session,
        exclusions=(name,),
    )  # fmt: skip
    assert _restore(setup, batch, later.safety).files_succeeded == 1
    assert not admin.exists()
    _back_without_git(setup)


def test_the_guard_reads_a_renamed_pointer(setup: Setup) -> None:  # noqa: F811
    """What the pointer names decides whether git may run, whatever the pointer is called."""
    _batch, vaulted, _admin = _vaulted(setup)
    # By its path: the vault's name for the folder holds the repository's name.
    config = setup.config.model_copy(update={"safety": SafetyConfig(deny=[setup.repo.as_posix()])})
    later = aa.repo_guard(SafetyValidator(config))
    assert aa.detach_pointer(vaulted)
    assert aa.repo_guard(setup.safety)(vaulted) is False
    assert later(vaulted) is True
    (vaulted / aa.DETACHED_POINTER).unlink()  # now nothing says whose it is
    assert aa.repo_guard(setup.safety)(vaulted) is True


def test_a_git_that_cannot_answer_is_not_called_another_repository(
    setup: Setup,  # noqa: F811
) -> None:
    _batch, vaulted, _admin = _vaulted(setup)
    shutil.move(str(vaulted), str(setup.wt))

    def no_git(args: object, cwd: Path) -> aa.GitResult:
        return aa.GitResult(124, "", "timed out")

    note = aa.after_restore(setup.wt, no_git, repo_excluded=lambda _p: False)
    assert note is not None and "could not say" in note and "different" not in note
    _back_without_git(setup)
    # Once git works again the same step finishes the job.
    assert aa.after_restore(setup.wt, repo_excluded=lambda _p: False) is None
    _works(setup)


@pytest.fixture
def kept(setup: Setup) -> Iterator[tuple[Setup, Path, Path]]:  # noqa: F811
    """Moved into the vault while its entry stayed in the repository: there is no saved copy."""
    admin = setup.repo / ".git" / "worktrees" / setup.wt.name
    vaulted = setup.vault / "manual"
    vaulted.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(setup.wt), str(vaulted))
    yield setup, vaulted, admin


@pytest.mark.parametrize("locked", [False, True])
def test_without_a_saved_copy_an_entry_that_is_still_ours_is_used(
    kept: tuple[Setup, Path, Path], locked: bool
) -> None:
    s, vaulted, admin = kept
    if locked:
        (admin / "locked").write_text("by the user", encoding="utf-8")
    shutil.move(str(vaulted), str(s.wt))
    assert aa.after_restore(s.wt, repo_excluded=lambda _p: False) is None
    assert git(s.wt, "branch", "--show-current").stdout.strip() == "feat"
    assert (admin / "locked").exists() is locked  # the user's lock stays, ours does not


def test_without_a_saved_copy_another_worktrees_entry_is_not_used(
    kept: tuple[Setup, Path, Path],
) -> None:
    s, vaulted, _admin = kept
    git(s.repo, "worktree", "prune")
    other = _other(s)
    shutil.move(str(vaulted), str(s.wt))
    note = aa.after_restore(s.wt, repo_excluded=lambda _p: False)
    assert note is not None and "belongs to another worktree" in note
    assert "saved admin data" not in note  # there is none
    assert aa.is_disconnected(s.wt) and (s.wt / aa.DETACHED_POINTER).is_file()
    _other_is_untouched(s, other)


@pytest.mark.parametrize("taken", [True, False])
def test_the_repository_is_away_and_comes_back(setup: Setup, taken: bool) -> None:  # noqa: F811
    batch, _vault, _admin = _vaulted(setup)
    away = setup.repo.parent / "proj-away"
    setup.repo.rename(away)
    assert _restore(setup, batch).files_succeeded == 1
    assert not setup.repo.exists()
    assert aa.is_disconnected(setup.wt)
    away.rename(setup.repo)
    if taken:
        other = _other(setup)
        _back_without_git(setup)
        _other_is_untouched(setup, other)
    else:  # asked to restore again, it finishes the job
        again = _restore(setup, batch)
        assert [i.already_restored for i in again.items] == [True]
        _works(setup)


def test_a_saved_file_reaches_the_disk_before_our_copy_goes(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, vaulted, admin = _vaulted(setup)
    saved = [p for p in (vaulted / aa.ADMIN_BACKUP_DIR / "admin").rglob("*") if p.is_file()]
    real, flushed = os.fsync, []

    def fsync(handle: int) -> None:
        if not admin.exists():
            flushed.append(handle)
        real(handle)

    monkeypatch.setattr(aa.os, "fsync", fsync)
    assert _restore(setup, batch).files_succeeded == 1
    assert len(flushed) >= len(saved)
    _works(setup)


def test_a_file_that_is_there_is_never_written_over(tmp_path: Path) -> None:
    source, target = tmp_path / "s", tmp_path / "t"
    source.write_text("saved", encoding="utf-8")
    target.write_text("newer", encoding="utf-8")
    aa._copy_if_missing(str(source), str(target))
    assert target.read_text(encoding="utf-8") == "newer"


def test_a_worktree_with_relative_links_is_vaulted_and_restored_whole(
    setup: Setup,  # noqa: F811
) -> None:
    git(setup.repo, "config", "worktree.useRelativePaths", "true")
    git(setup.repo, "worktree", "repair", str(setup.wt))
    admin = setup.repo / ".git" / "worktrees" / setup.wt.name
    if Path((admin / "gitdir").read_text(encoding="utf-8").strip()).is_absolute():
        pytest.skip("this git writes no relative links")
    pointer = (setup.wt / ".git").read_bytes()
    batch, vaulted, _admin = _vaulted(setup)
    assert not admin.exists() and (vaulted / aa.ADMIN_BACKUP_DIR / "admin" / "index").is_file()
    assert _restore(setup, batch).files_succeeded == 1
    _works(setup)
    assert (setup.wt / ".git").read_bytes() == pointer


def test_git_in_a_disconnected_folder_never_reaches_the_repository_around_it(
    setup: Setup,  # noqa: F811
) -> None:
    """`<repo>/.claude/worktrees/x`: without any `.git` there, git goes on to the main checkout,
    and `git reset --hard` threw its uncommitted work away (review, 31 Dec 2026)."""
    inner = setup.repo / ".claude" / "worktrees" / "inner"
    git(setup.repo, "worktree", "add", "-q", "-b", "inner", str(inner))
    (setup.repo / "README.md").write_text("uncommitted work", encoding="utf-8")
    assert aa.detach_pointer(inner)
    for command in (("reset", "--hard"), ("add", "-A"), ("status",)):
        assert git(inner, *command, check=False).returncode != 0
    assert (setup.repo / "README.md").read_text(encoding="utf-8") == "uncommitted work"
    # And the other way round: git in the main checkout leaves the folder alone.
    (inner / "loose.txt").write_text("not in git", encoding="utf-8")
    git(setup.repo, "worktree", "prune")
    git(setup.repo, "clean", "-fdx")
    git(setup.repo, "stash", "-u")
    git(setup.repo, "add", "-A", check=False)
    assert "inner" not in git(setup.repo, "diff", "--cached", "--name-only").stdout
    assert (inner / "loose.txt").read_text(encoding="utf-8") == "not in git"
    aa.reattach_pointer(inner)
    assert sorted(p.name for p in inner.iterdir()) == [".git", "README.md", "loose.txt"]
    assert git(inner, "branch", "--show-current").stdout.strip() == "inner"


def test_an_entry_kept_for_its_commit_survives_git_cleaning_up(
    kept: tuple[Setup, Path, Path],
) -> None:
    """Restored without git, because the repository has been excluded since."""
    s, vaulted, admin = kept
    head = (admin / "HEAD").read_bytes()
    assert aa.detach_pointer(vaulted)
    shutil.move(str(vaulted), str(s.wt))
    note = aa.after_restore(s.wt, repo_excluded=lambda p: p == s.repo)
    assert note is not None and "excluded" in note
    git(s.repo, "worktree", "prune")
    git(s.repo, "gc", "-q", "--prune=now")
    assert (admin / "HEAD").read_bytes() == head
    assert aa.after_restore(s.wt, repo_excluded=lambda _p: False) is None
    assert git(s.wt, "branch", "--show-current").stdout.strip() == "feat"


@pytest.mark.parametrize("forged", ["another entry", "outside the repository"])
def test_a_saved_note_that_does_not_fit_the_pointer_connects_nothing(
    setup: Setup,  # noqa: F811
    forged: str,
) -> None:
    batch, vaulted, admin = _vaulted(setup)
    other = _other(setup)
    meta_file = vaulted / aa.ADMIN_BACKUP_DIR / "meta.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    target = admin.parent / "elsewhere" if forged == "another entry" else setup.root / "x" / "y"
    meta["admin"] = str(target)
    meta_file.write_text(json.dumps(meta), encoding="utf-8")
    assert _restore(setup, batch).files_succeeded == 1
    assert not target.exists()
    _back_without_git(setup)
    _other_is_untouched(setup, other)


def test_a_pointer_with_a_very_long_path_is_put_aside(tmp_path: Path) -> None:
    folder = tmp_path / ("d" * 120) / ("e" * 120)
    os.makedirs("\\\\?\\" + str(folder))  # noqa: PTH103 -- over 260 characters
    pointer = Path("\\\\?\\" + str(folder / ".git"))
    pointer.write_text("gitdir: D:/r/.git/worktrees/x", encoding="utf-8")
    assert len(str(folder / ".git")) > 260
    assert aa.detach_pointer(folder) and aa.is_disconnected(folder)
    aa.reattach_pointer(folder)
    assert pointer.read_text(encoding="utf-8") == "gitdir: D:/r/.git/worktrees/x"


def test_a_folder_without_a_pointer_is_left_alone(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    assert aa.detach_pointer(folder) and list(folder.iterdir()) == []
    (folder / ".git").mkdir()
    assert not aa.detach_pointer(folder)
    assert [p.name for p in folder.iterdir()] == [".git"]


@pytest.mark.parametrize("entry_left", [True, False])
def test_a_copy_cut_off_by_a_full_disk_is_not_taken_for_the_index_later(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    entry_left: bool,
) -> None:
    """Data-safety pass, 1 Jan 2027: the second try found a file named `index`, 20 bytes of it, and
    deleted our good copy."""
    batch, vaulted, admin = _vaulted(setup)
    saved = vaulted / aa.ADMIN_BACKUP_DIR / "admin"
    index = (saved / "index").read_bytes()
    if entry_left:  # a removal by an older version stopped halfway
        shutil.copytree(saved, admin, ignore=shutil.ignore_patterns("index"))
    real = shutil.copyfileobj

    def full(reader: BinaryIO, writer: BinaryIO, *args: int) -> None:
        if Path(reader.name).name == "index":
            writer.write(reader.read(20))
            raise OSError(28, "No space left on device")
        real(reader, writer, *args)

    with monkeypatch.context() as m:
        m.setattr(aa.shutil, "copyfileobj", full)
        assert _restore(setup, batch).files_succeeded == 1
    _back_without_git(setup)
    assert (setup.wt / aa.ADMIN_BACKUP_DIR / "admin" / "index").read_bytes() == index
    _restore(setup, batch)
    assert (admin / "index").read_bytes() == index
    assert [p.name for p in admin.iterdir() if "reclaim" in p.name] == []
    _works(setup)


def test_a_note_cut_off_while_it_was_written_does_not_stop_the_restore(
    setup: Setup,  # noqa: F811
) -> None:
    """The power went while the folder was vaulted: the entry is still whole."""
    batch, vaulted, admin = _vaulted(setup)
    backup = vaulted / aa.ADMIN_BACKUP_DIR
    shutil.copytree(backup / "admin", admin)
    (backup / "meta.json").write_text("", encoding="utf-8")
    assert _restore(setup, batch).files_succeeded == 1
    assert not aa.is_disconnected(setup.wt)
    assert git(setup.wt, "branch", "--show-current").stdout.strip() == "feat"


def test_a_worktree_that_works_is_left_alone_when_its_batch_is_restored_again(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vaulted_at, _admin = _vaulted(setup)
    _restore(setup, batch)
    monkeypatch.setattr(aa, "after_restore", lambda *_a, **_k: pytest.fail("touched"))
    assert [i.already_restored for i in _restore(setup, batch).items] == [True]
    _works(setup)


def test_the_folder_has_a_git_file_at_every_moment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gap between two renames left none, and git went on to the repository around."""
    folder = tmp_path / "wt"
    folder.mkdir()
    text = "gitdir: D:/r/.git/worktrees/x"
    (folder / ".git").write_text(text, encoding="utf-8")
    (folder / ".git").chmod(0o444)

    def refuse(source: Path, target: Path, *, replace: bool = False) -> None:
        assert (folder / ".git").read_text(encoding="utf-8") == text and replace
        raise PermissionError(13, "denied")

    with monkeypatch.context() as m:
        m.setattr(aa, "_rename_patiently", refuse)
        assert not aa.detach_pointer(folder)
    assert [p.name for p in folder.iterdir()] == [".git"]
    assert (folder / ".git").read_text(encoding="utf-8") == text
    # Cut off right before that step: the next run uses what is there.
    (folder / aa.DETACHED_POINTER).write_text(text, encoding="utf-8")
    (folder / ".git.reclaim-none").mkdir()
    (folder / ".git.reclaim-none" / "config").write_text("[core]", encoding="utf-8")
    assert aa.detach_pointer(folder) and aa.is_disconnected(folder)
    aa.reattach_pointer(folder)
    assert [p.name for p in folder.iterdir()] == [".git"]


def test_somebody_elses_folder_of_our_name_is_not_written_into(tmp_path: Path) -> None:
    folder = tmp_path / "wt"
    (folder / ".git.reclaim-none").mkdir(parents=True)
    (folder / ".git.reclaim-none" / "config").write_text("mine", encoding="utf-8")
    (folder / ".git").write_text("gitdir: D:/r/.git/worktrees/x", encoding="utf-8")
    assert not aa.detach_pointer(folder)
    assert (folder / ".git.reclaim-none" / "config").read_text(encoding="utf-8") == "mine"
    assert not aa.is_disconnected(folder)


def test_a_forged_note_and_pointer_never_write_into_another_repository(
    setup: Setup,  # noqa: F811
) -> None:
    """The note names a harmless repository, which is all the exclusion guard looks at; the entry
    and the pointer lead into another one."""
    batch, vaulted, _admin = _vaulted(setup)
    victim = setup.root / "victim"
    victim.mkdir()
    git(victim, "init", "-q", "-b", "main")
    commit_file(victim, "a.txt", "a")
    (victim / ".git" / "worktrees").mkdir()
    before = {f: f.read_bytes() for f in victim.rglob("*") if f.is_file()}
    entry = victim / ".git" / "worktrees" / setup.wt.name
    meta_file = vaulted / aa.ADMIN_BACKUP_DIR / "meta.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    meta_file.write_text(json.dumps(meta | {"admin": str(entry)}), encoding="utf-8")
    (vaulted / ".git").unlink()  # hidden: Windows does not open it for writing
    (vaulted / ".git").write_text(f"gitdir: {entry.as_posix()}\n", encoding="utf-8")
    assert _restore(setup, batch).files_succeeded == 1
    assert list((victim / ".git" / "worktrees").iterdir()) == []
    assert {f: f.read_bytes() for f in victim.rglob("*") if f.is_file()} == before
    _back_without_git(setup)


def test_a_note_that_cannot_be_parsed_never_stops_the_rest_of_the_batch(
    setup: Setup,  # noqa: F811
) -> None:
    """Such a note raises a `RecursionError`. It ended the restore at the worktree, each time."""
    found = _detect(setup)
    batch = _apply(setup, [found[aa.CAT_WORKTREE], found[aa.CAT_CLONE]])
    vaulted = next(i.vault_path for i in batch.items if i.category == aa.CAT_WORKTREE)
    assert vaulted is not None and not setup.clone.exists()
    (vaulted / aa.ADMIN_BACKUP_DIR / "meta.json").write_text("[" * 200_000, encoding="utf-8")
    for _ in range(2):
        assert _restore(setup, batch.batch_id).files_failed == 0
        assert (setup.clone / ".git").is_dir()
        assert (setup.wt / "README.md").is_file() and aa.is_disconnected(setup.wt)


def test_a_folder_that_lost_its_pointer_is_not_called_connected(
    setup: Setup,  # noqa: F811
) -> None:
    _batch, vaulted, _admin = _vaulted(setup)
    assert aa.detach_pointer(vaulted)
    (vaulted / aa.DETACHED_POINTER).unlink()
    shutil.rmtree(vaulted / aa.ADMIN_BACKUP_DIR)
    assert "is missing" in str(aa.after_restore(vaulted, repo_excluded=lambda _p: False))


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("gone", ["HEAD", "commondir", "gitdir", "index", "index never there"])
def test_a_saved_copy_that_lost_a_part_builds_no_entry(
    setup: Setup,  # noqa: F811
    gone: str,
    empty: bool,
) -> None:
    """A purge that was stopped can have taken it, or a power cut left it empty. The repository
    kept an entry of no use, and our copy went."""
    batch, vaulted, admin = _vaulted(setup)
    never = gone == "index never there"
    if never:
        gone = "index"
        note = vaulted / aa.ADMIN_BACKUP_DIR / "meta.json"
        meta = json.loads(note.read_text(encoding="utf-8"))
        assert meta["had_index"] is True
        note.write_text(json.dumps(meta | {"had_index": False}), encoding="utf-8")
    (vaulted / aa.ADMIN_BACKUP_DIR / "admin" / gone).unlink()
    if empty:
        (vaulted / aa.ADMIN_BACKUP_DIR / "admin" / gone).touch()
    (item,) = _restore(setup, batch).items
    if never and not empty:
        assert item.note is None and worktree_listed(setup.repo, setup.wt)
        return
    assert item.note is not None and "no longer complete" in item.note
    assert not admin.exists()
    _no_debris(setup)
    assert aa.is_disconnected(setup.wt)


def test_what_git_does_not_need_may_be_missing_from_our_copy(
    setup: Setup,  # noqa: F811
) -> None:
    batch, vaulted, _admin = _vaulted(setup)
    for name in ("logs", "ORIG_HEAD"):
        path = vaulted / aa.ADMIN_BACKUP_DIR / "admin" / name
        shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)


@pytest.mark.parametrize("gone", [["commondir"], ["gitdir"], ["commondir", "gitdir", "index"]])
def test_an_entry_that_was_never_taken_out_needs_no_whole_copy(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    gone: list[str],
) -> None:
    """A program held the entry when the folder was vaulted, and a purge was stopped later."""
    real = aa._rename_patiently

    def held(source: Path, target: Path, *, replace: bool = False) -> None:
        if target.name.startswith("reclaim-removed-"):
            raise PermissionError(13, "in use")
        real(source, target, replace=replace)

    with monkeypatch.context() as m:
        m.setattr(aa, "_rename_patiently", held)
        batch, vaulted, admin = _vaulted(setup)
    assert admin.is_dir()
    for name in gone:
        (vaulted / aa.ADMIN_BACKUP_DIR / "admin" / name).unlink()
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)


def test_a_copy_without_its_note_is_not_called_missing(setup: Setup) -> None:  # noqa: F811
    batch, vaulted, _admin = _vaulted(setup)
    (vaulted / aa.ADMIN_BACKUP_DIR / "meta.json").unlink()
    (item,) = _restore(setup, batch).items
    assert item.note is not None and "cannot be used without its meta.json" in item.note
    assert "neither" not in item.note
    _back_without_git(setup)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("away", [False, True])
def test_a_pointer_to_an_entry_that_is_gone_is_told_and_tried_again(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    away: bool,
    nested: bool,
) -> None:
    """No space for the placeholder nor for the entry. A second restore said all was well, while
    git did not work and our copy lay there unused."""
    batch, _vault, _admin = _vaulted(setup)
    moved = setup.repo.with_name("away")
    if nested:
        (setup.root.parent / ".git").mkdir()
    if away:
        setup.repo.rename(moved)

    def no_space(*_a: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(aa, "_write_ours", _full)
        m.setattr(aa, "_build_entry", no_space)
        (item,) = _restore(setup, batch).items
    assert item.note is not None
    assert item.note.endswith("The undo command for the same batch tries again")
    stays = nested or away
    assert (setup.wt / ".git").exists() is stays
    assert ("do not run git in it" in item.note) is stays
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert shown.without_git_count == 1
    # the same for a restore by an older version, which kept no record
    assert aa.git_state(setup.wt, setup.safety) == ("repository away" if away else "lacks git")
    if away:  # perhaps its drive is only not plugged in: nothing is touched
        before = _content(setup.wt)
        assert [i.note for i in _restore(setup, batch).items] == [aa.AWAY_NOTE]
        assert _content(setup.wt) == before
        moved.rename(setup.repo)
        (shown,) = list_quarantine_batches(_state(setup)).batches
        assert shown.without_git_count == 1
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)


def test_an_entry_left_by_another_worktree_at_this_path_is_not_used(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It names our path, but its HEAD is not ours: git would work here with its index."""
    batch, _vault, admin = _vaulted(setup)
    git(setup.repo, "worktree", "add", "-q", "-b", "other", str(setup.wt))
    shutil.rmtree(setup.wt)
    assert admin.is_dir()
    with monkeypatch.context() as m:
        m.setattr(aa, "_write_ours", _full)
        (item,) = _restore(setup, batch).items
    assert item.note is not None and "belongs to another worktree" in item.note
    assert not (setup.wt / ".git").exists()
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert shown.without_git_count == 1


def test_an_entry_at_our_path_is_not_given_up_for_half_a_copy(
    setup: Setup,  # noqa: F811
) -> None:
    """Git drops the entry of a folder without a `.git`; then our copy must have everything."""
    saved = setup.wt / aa.ADMIN_BACKUP_DIR / "admin"
    shutil.copytree(setup.repo / ".git" / "worktrees" / setup.wt.name, saved)
    (saved / "HEAD").write_text("ref: refs/heads/renamed-since\n", encoding="utf-8")
    (saved / "index").write_bytes(b"")
    assert not aa._put_aside(setup.wt, lambda _p: False)
    assert (setup.wt / ".git").is_file()
    (saved / "index").unlink()
    assert not aa._put_aside(setup.wt, lambda _p: False)
    (saved / "index").write_bytes(b"ours")
    assert aa._put_aside(setup.wt, lambda _p: False)


@pytest.mark.parametrize("first_name_taken", [False, True])
def test_putting_the_pointer_aside_asks_first_and_overwrites_nothing(
    setup: Setup,  # noqa: F811
    first_name_taken: bool,
) -> None:
    _batch, vaulted, _admin = _vaulted(setup)
    assert not aa._put_aside(vaulted, lambda _p: True)  # an excluded repository
    assert (vaulted / ".git").is_file()
    if first_name_taken:
        (vaulted / aa.DETACHED_POINTER).write_text("somebody's", encoding="utf-8")
    pointer = (vaulted / ".git").read_bytes()
    assert aa._put_aside(vaulted, lambda _p: False)
    assert not (vaulted / ".git").exists()
    name = aa.DETACHED_POINTER + ("-2" if first_name_taken else "")
    assert (vaulted / name).read_bytes() == pointer
    if first_name_taken:
        assert (vaulted / aa.DETACHED_POINTER).read_text(encoding="utf-8") == "somebody's"


def test_a_moved_worktree_seen_through_a_junction_keeps_its_git(
    setup: Setup,  # noqa: F811
) -> None:
    """Connected, with our copy left over; then moved, with a junction at the old path. Its entry
    names the new path."""
    batch, _vault, _admin = _vaulted(setup)
    _restore(setup, batch)
    (setup.wt / aa.ADMIN_BACKUP_DIR).mkdir()
    new = setup.root / "moved-to"
    git(setup.repo, "worktree", "move", str(setup.wt), str(new))
    _winapi.CreateJunction(str(new), str(setup.wt))
    (setup.wt / "staged.txt").write_text("x", encoding="utf-8")
    git(setup.wt, "add", "staged.txt")
    assert aa.git_state(setup.wt, setup.safety) == "fine"
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert "A  staged.txt" in git(new, "status", "--porcelain").stdout


@pytest.mark.parametrize("pattern", ["**/.git", "entries", "one entry"])
def test_an_excluded_git_folder_is_not_read(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    pattern: str,
) -> None:
    (setup.wt / aa.ADMIN_BACKUP_DIR).mkdir()
    entries = setup.repo / ".git" / "worktrees"
    config = setup.config.model_copy(deep=True)
    config.safety.deny = [
        {"entries": entries.as_posix(), "one entry": (entries / setup.wt.name).as_posix()}.get(
            pattern, pattern
        )
    ]
    monkeypatch.setattr(aa, "_gone", lambda _p: pytest.fail("looked"))
    monkeypatch.setattr(aa, "_admin_owned_by", lambda *_a: pytest.fail("read"))
    if pattern == "**/.git":  # the worktree's own one too
        monkeypatch.setattr(aa, "is_disconnected", lambda _p: pytest.fail("read"))
    expected = "excluded" if pattern == "**/.git" else "fine"
    assert aa.git_state(setup.wt, SafetyValidator(config)) == expected


@pytest.mark.parametrize("host", ["//host/share", "//?/UNC/host/share"])
def test_the_list_does_not_wait_for_a_network_path(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    host: str,
) -> None:
    (setup.wt / aa.ADMIN_BACKUP_DIR).mkdir()
    (setup.wt / ".git").unlink()  # hidden: Windows does not let it be written over
    (setup.wt / ".git").write_text(f"gitdir: {host}/r/.git/worktrees/x\n", encoding="utf-8")
    monkeypatch.setattr(aa, "_gone", lambda _p: pytest.fail("looked"))
    asked: list[Path] = []
    real = SafetyValidator.path_exclusion

    def recorded(self: SafetyValidator, path: Path, *, is_dir: bool = False) -> str | None:
        asked.append(path)
        return real(self, path, is_dir=is_dir)

    monkeypatch.setattr(SafetyValidator, "path_exclusion", recorded)
    assert aa.git_state(setup.wt, setup.safety) == "fine"
    assert not [p for p in asked if "host" in str(p)]


def test_a_lost_pointer_is_not_blamed_on_an_exclusion(setup: Setup) -> None:  # noqa: F811
    batch, _vaulted_at, _admin = _vaulted(setup)
    setup.repo.rename(setup.repo.with_name("away"))
    _restore(setup, batch)
    setup.repo.with_name("away").rename(setup.repo)
    (setup.wt / ".git").unlink()
    (setup.wt / aa.DETACHED_POINTER).unlink()
    (item,) = _restore(setup, batch).items
    assert item.note is not None and "is missing" in item.note and "exclu" not in item.note


# ------------------------------------------------- the user is told, and can try again


def _state(s: Setup) -> AppState:
    state = AppState.__new__(AppState)
    state.manifest_path = s.manifest
    state.vault_dir = s.vault
    state.safety = s.safety
    return state


def test_the_report_says_that_a_folder_came_back_without_git(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vaulted_at, _admin = _vaulted(setup)
    away = setup.repo.with_name("away")
    setup.repo.rename(away)
    (first,) = _restore(setup, batch).items
    assert first.succeeded and not first.already_restored
    assert first.note is not None and "no longer at" in first.note
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert (shown.restored_count, shown.item_count, shown.without_git_count) == (1, 1, 1)
    (again,) = _restore(setup, batch).items  # still not: and it still says so
    assert again.already_restored and again.note == first.note
    assert restore_response(_restore(setup, batch)).items[0].note == first.note
    away.rename(setup.repo)
    (last,) = _restore(setup, batch).items
    assert last.succeeded and last.note is None
    _works(setup)
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert shown.without_git_count == 0


def test_an_ordinary_restore_has_nothing_to_say(setup: Setup) -> None:  # noqa: F811
    batch, _vaulted_at, _admin = _vaulted(setup)
    assert [i.note for i in _restore(setup, batch).items] == [None]


def test_a_removed_placeholder_can_be_connected_again(setup: Setup) -> None:  # noqa: F811
    batch, _vaulted_at, _admin = _vaulted(setup)
    away = setup.repo.with_name("away")
    setup.repo.rename(away)
    _restore(setup, batch)
    away.rename(setup.repo)
    (setup.wt / ".git").unlink()
    assert aa.lacks_git(setup.wt)
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)


def test_a_worktree_that_moved_on_is_not_connected_a_second_time(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connected, but our copy could not be removed; then the user changed the branch. The old copy
    no longer matches, and another try would take the folder's git away."""
    batch, _vaulted_at, _admin = _vaulted(setup)
    real = aa._rename_patiently

    def held(source: Path, target: Path, *, replace: bool = False) -> None:
        if source.name == aa.ADMIN_BACKUP_DIR:
            raise OSError(32, "in use")
        real(source, target, replace=replace)

    monkeypatch.setattr(aa, "_rename_patiently", held)
    (first,) = _restore(setup, batch).items
    assert first.note is not None and "restored and connected" in first.note
    git(setup.wt, "switch", "-c", "later")
    assert not aa.lacks_git(setup.wt)
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert git(setup.wt, "branch", "--show-current").stdout.strip() == "later"


def _lines(s: Setup) -> list[dict[str, object]]:
    return [json.loads(x) for x in s.manifest.read_text(encoding="utf-8").splitlines()]


def _rewrite(s: Setup, lines: list[dict[str, object]]) -> None:
    s.manifest.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def _forget_the_record(s: Setup) -> None:
    """As a version before the record wrote it."""
    _rewrite(s, [{k: v for k, v in x.items() if k != "git_connected"} for x in _lines(s)])


def _not_recorded_as_connected(s: Setup) -> None:
    """As after a kill between the last step in the folder and the line that says so."""
    _rewrite(s, [x for x in _lines(s) if x.get("git_connected") is not True])


def _count(s: Setup) -> int:
    (shown,) = list_quarantine_batches(_state(s)).batches
    return shown.without_git_count


def test_the_record_says_not_connected_from_before_the_move_until_it_is_proven(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    events: list[object] = []
    move, write = executor._atomic_move, executor._append_and_sync

    def moved(*args: object, **kwargs: object) -> None:
        events.append("moved")
        move(*args, **kwargs)  # type: ignore[arg-type]

    def written(handle: TextIO, entry: executor.QuarantineManifestEntry) -> None:
        events.append((entry.phase, entry.restored, entry.git_connected))
        write(handle, entry)

    monkeypatch.setattr(executor, "_atomic_move", moved)
    monkeypatch.setattr(executor, "_append_and_sync", written)
    _restore(setup, batch)
    assert events == [
        ("intent", False, False),
        "moved",
        ("done", True, False),
        ("done", True, True),
    ]
    assert _count(setup) == 0


def test_only_a_worktree_gets_a_record_about_git(setup: Setup) -> None:  # noqa: F811
    found = _detect(setup)
    batch = _apply(setup, [found[aa.CAT_WORKTREE], found[aa.CAT_CLONE]]).batch_id
    _restore(setup, batch)
    said: dict[str, set[object]] = {}
    for line in _lines(setup):
        said.setdefault(str(line["category"]), set()).add(line.get("git_connected"))
    assert said[aa.CAT_CLONE] == {None}
    assert said[aa.CAT_WORKTREE] == {None, False, True}


@pytest.mark.parametrize("step", ["after_restore", "git_works", "_append_connected"])
def test_a_kill_after_the_move_leaves_it_visible_and_another_try_finishes(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    class Killed(BaseException):
        pass

    def killed(*_a: object, **_k: object) -> None:
        raise Killed

    batch, _vault, _admin = _vaulted(setup)
    with monkeypatch.context() as m:
        if step == "_append_connected":
            m.setattr(executor, "_record_git", killed)
        else:
            m.setattr(aa, step, killed)
        with pytest.raises(Killed):
            _restore(setup, batch)
    assert _count(setup) == 1
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert _count(setup) == 0
    _works(setup)


def test_a_restore_finished_by_the_recovery_is_listed_as_not_connected(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cut off right after the move: the recovery writes the line that the folder is back."""
    from reclaim.recovery import reconcile_manifest

    class Killed(BaseException):
        pass

    batch, _vault, _admin = _vaulted(setup)
    real = executor._atomic_move

    def move(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)  # type: ignore[arg-type]
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(executor, "_atomic_move", move)
        with pytest.raises(Killed):
            _restore(setup, batch)
    reconcile_manifest(setup.manifest, vault_dir=setup.vault)
    assert _count(setup) == 1
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert _count(setup) == 0
    _works(setup)


def test_a_connection_that_cannot_be_recorded_is_told(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    real = executor._append_and_sync

    def full(handle: TextIO, entry: executor.QuarantineManifestEntry) -> None:
        if entry.git_connected:
            raise OSError(28, "No space left on device")
        real(handle, entry)

    with monkeypatch.context() as m:
        m.setattr(executor, "_append_and_sync", full)
        (item,) = _restore(setup, batch).items
    assert item.succeeded and item.note is not None and "could not be recorded" in item.note
    assert _count(setup) == 1
    _works(setup)
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert _count(setup) == 0
    _works(setup)


def test_git_that_does_not_work_is_never_recorded_as_connected(
    setup: Setup,  # noqa: F811
) -> None:
    """Everything is in its place and git lists the folder, but it cannot read the index."""
    batch, vaulted, _admin = _vaulted(setup)
    (vaulted / aa.ADMIN_BACKUP_DIR / "admin" / "index").write_bytes(b"not an index")
    for _ in range(2):
        (item,) = _restore(setup, batch).items
        assert item.note == aa.UNPROVEN_NOTE
        assert _count(setup) == 1
        assert (setup.wt / aa.ADMIN_BACKUP_DIR / "admin" / "HEAD").is_file()  # kept
    index = setup.repo / ".git" / "worktrees" / setup.wt.name / "index"
    index.unlink()
    git(setup.wt, "reset", "-q")
    (setup.wt / aa.ADMIN_BACKUP_DIR / "admin" / "index").unlink()
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert _count(setup) == 0


def test_work_done_since_is_not_undone_for_a_missing_record(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connected, with our copy left over and no record of it; then the user changed the branch.
    It looks like another worktree's entry at our path: visible, but not touched."""
    batch, _vault, _admin = _vaulted(setup)
    real = aa._rename_patiently

    def held(source: Path, target: Path, *, replace: bool = False) -> None:
        if source.name == aa.ADMIN_BACKUP_DIR:
            raise OSError(32, "in use")
        real(source, target, replace=replace)

    with monkeypatch.context() as m:
        m.setattr(aa, "_rename_patiently", held)
        (item,) = _restore(setup, batch).items
    assert item.note is not None and "restored and connected" in item.note
    assert _count(setup) == 0  # it is connected, and recorded
    _not_recorded_as_connected(setup)
    git(setup.wt, "switch", "-q", "-c", "later")
    (item,) = _restore(setup, batch).items
    assert item.note is not None and "your own work since" in item.note
    assert _count(setup) == 1
    assert git(setup.wt, "branch", "--show-current").stdout.strip() == "later"
    shutil.rmtree(setup.wt / aa.ADMIN_BACKUP_DIR)  # as the note says
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert _count(setup) == 0
    assert git(setup.wt, "branch", "--show-current").stdout.strip() == "later"


@pytest.mark.parametrize("why", ["excluded", "unreadable", "no pointer", "folder gone"])
def test_what_cannot_be_checked_stays_visible_and_untouched(
    setup: Setup,  # noqa: F811
    why: str,
) -> None:
    batch, _vault, admin = _vaulted(setup)
    _restore(setup, batch)
    _not_recorded_as_connected(setup)
    safety = setup.safety
    if why == "excluded":
        safety = _excluding(setup, setup.repo)
    elif why == "unreadable":
        (admin / "gitdir").unlink()
    elif why == "no pointer":
        (setup.wt / ".git").unlink()
    else:
        setup.wt.rename(setup.wt.with_name("taken-away"))
    before = _content(setup.wt)
    state = _state(setup)
    state.safety = safety
    (shown,) = list_quarantine_batches(state).batches
    (item,) = _restore(setup, batch, safety).items
    assert _content(setup.wt) == before
    if why == "folder gone":  # there is nothing left to connect
        assert shown.without_git_count == 0 and item.note is None
        return
    assert shown.without_git_count == 1
    assert item.note is not None
    assert ("could not be checked" in item.note) is (why != "no pointer")
    assert ("nothing is left that could be put back" in item.note) is (why == "no pointer")


def test_a_restore_by_an_older_version_is_judged_by_what_is_there(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    moved = setup.repo.with_name("away")
    setup.repo.rename(moved)
    _restore(setup, batch)
    moved.rename(setup.repo)
    _forget_the_record(setup)
    assert _count(setup) == 1
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)
    _forget_the_record(setup)
    monkeypatch.setattr(aa, "after_restore", lambda *_a, **_k: pytest.fail("touched"))
    assert _count(setup) == 0
    assert [i.note for i in _restore(setup, batch).items] == [None]


def test_what_is_recorded_as_connected_is_not_looked_at_again(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    _restore(setup, batch)
    (setup.wt / ".git").unlink()  # the user's own decision
    monkeypatch.setattr(aa, "_there", lambda _p: pytest.fail("looked"))
    assert _count(setup) == 0
    assert [i.note for i in _restore(setup, batch).items] == [None]


def test_an_empty_head_proves_nothing(setup: Setup) -> None:  # noqa: F811
    """A power cut can leave both empty: equal, and yet no worktree of anybody."""
    admin = setup.repo / ".git" / "worktrees" / setup.wt.name
    saved = setup.wt / aa.ADMIN_BACKUP_DIR / "admin"
    shutil.copytree(admin, saved)
    assert aa._same_head(admin, saved)
    for head in (admin / "HEAD", saved / "HEAD"):
        head.write_bytes(b"")
    assert not aa._same_head(admin, saved)
    assert not aa.git_works(setup.wt, repo_excluded=lambda _p: False)


def test_an_entry_of_ours_is_not_given_up_for_a_whole_copy(
    setup: Setup,  # noqa: F811
) -> None:
    saved = setup.wt / aa.ADMIN_BACKUP_DIR / "admin"
    shutil.copytree(setup.repo / ".git" / "worktrees" / setup.wt.name, saved)
    assert not aa._put_aside(setup.wt, lambda _p: False)
    assert (setup.wt / ".git").is_file()


def test_the_proof_refuses_anothers_entry_and_an_excluded_folder(
    setup: Setup,  # noqa: F811
) -> None:
    free = lambda _p: False  # noqa: E731
    assert aa.git_works(setup.wt, repo_excluded=free)
    assert not aa.git_works(setup.wt, repo_excluded=lambda p: p == setup.wt)
    assert not aa.git_works(setup.wt, repo_excluded=lambda p: p == setup.repo)
    saved = setup.wt / aa.ADMIN_BACKUP_DIR / "admin"
    saved.mkdir(parents=True)
    (saved / "HEAD").write_text("ref: refs/heads/another\n", encoding="utf-8")
    assert not aa.git_works(setup.wt, repo_excluded=free)  # git itself would say yes


def _excluding(s: Setup, folder: Path) -> SafetyValidator:
    config = s.config.model_copy(deep=True)
    config.safety.deny = [folder.as_posix()]
    return SafetyValidator(config)


def _content(folder: Path) -> dict[str, tuple[int, bytes | None]]:
    return {
        str(p.relative_to(folder)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
        for p in folder.rglob("*")
    }


@pytest.mark.parametrize("placeholder", [True, False])
@pytest.mark.parametrize("what", ["the folder", "one above it", "one in it"])
def test_nothing_is_done_in_a_folder_excluded_since_it_was_restored(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    placeholder: bool,
) -> None:
    """Another restore of the batch wrote our placeholder into it again."""
    (setup.wt / "inner").mkdir()
    batch, _vaulted_at, _admin = _vaulted(setup)
    setup.repo.rename(setup.repo.with_name("away"))
    _restore(setup, batch)
    setup.repo.with_name("away").rename(setup.repo)
    if not placeholder:
        (setup.wt / ".git").unlink()
        shutil.rmtree(setup.wt / ".git.reclaim-none")
    before = _content(setup.wt)
    excluded = {"the folder": setup.wt, "one above it": setup.wt.parent}.get(
        what, setup.wt / "inner"
    )
    state = _state(setup)
    state.safety = _excluding(setup, excluded)
    with monkeypatch.context() as m:
        m.setattr(aa, "after_restore", lambda *_a, **_k: pytest.fail("started"))
        if what != "one in it":  # decided from the path: not even looked at
            m.setattr(aa, "_there", lambda _p: pytest.fail("looked"))
            m.setattr(aa, "is_disconnected", lambda _p: pytest.fail("looked"))
        (shown,) = list_quarantine_batches(state).batches
        (item,) = _restore(setup, batch, state.safety).items
    assert shown.without_git_count == 1  # from the record: git is still missing there
    assert item.note == aa.EXCLUDED_SINCE_NOTE
    assert _content(setup.wt) == before
    assert [i.note for i in _restore(setup, batch).items] == [None]  # the exclusion has ended
    _works(setup)


def test_a_folder_that_works_is_not_walked_for_the_list(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With an exclusion set, opening the page walked every restored worktree completely."""
    batch, _vaulted_at, _admin = _vaulted(setup)
    _restore(setup, batch)
    state = _state(setup)
    state.safety = _excluding(setup, setup.root / "unrelated")
    monkeypatch.setattr(SafetyValidator, "exclusion_match", lambda *_a, **_k: pytest.fail("walked"))
    (shown,) = list_quarantine_batches(state).batches
    assert shown.without_git_count == 0


def test_a_check_that_fails_changes_nothing_and_the_batch_goes_on(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vaulted_at, _admin = _vaulted(setup)
    _restore(setup, batch)

    def broken(*_a: object, **_k: object) -> str | None:
        raise RuntimeError("the excluded folders could not be read")

    monkeypatch.setattr(SafetyValidator, "path_exclusion", broken)
    assert aa.git_state(setup.wt, setup.safety) == "excluded"
    _forget_the_record(setup)
    assert [i.note for i in _restore(setup, batch).items] == [aa.EXCLUDED_SINCE_NOTE]


@pytest.mark.parametrize("record", [True, False])
def test_an_excluded_folder_is_listed_only_if_the_record_says_that_git_is_missing(
    setup: Setup,  # noqa: F811
    record: bool,
) -> None:
    """Nothing is looked at there, so without a record there is nothing to say."""
    batch, _vault, _admin = _vaulted(setup)
    _restore(setup, batch)
    if record:
        _not_recorded_as_connected(setup)
    else:
        _forget_the_record(setup)
    state = _state(setup)
    state.safety = _excluding(setup, setup.wt)
    (shown,) = list_quarantine_batches(state).batches
    assert shown.without_git_count == (1 if record else 0)


@pytest.mark.parametrize("repository", ["open", "excluded"])
def test_a_repository_excluded_since_is_not_looked_into(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    repository: str,
) -> None:
    """Our copy is still in the folder, so the entry its pointer names is looked at."""
    (setup.wt / aa.ADMIN_BACKUP_DIR).mkdir()
    asked: list[Path] = []

    def owned(admin: Path, _folder: Path) -> bool:
        asked.append(admin)
        return True

    monkeypatch.setattr(aa, "_admin_owned_by", owned)
    safety = _excluding(setup, setup.repo) if repository == "excluded" else setup.safety
    assert aa.git_state(setup.wt, safety) == "fine"
    assert len(asked) == (0 if repository == "excluded" else 1)


def test_a_folder_that_holds_nothing_of_ours_is_left_to_git(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connected, and our copy is gone: whatever its entry says since is not our business."""
    monkeypatch.setattr(aa, "_pointer_leads", lambda *_a: pytest.fail("asked"))
    assert aa.git_state(setup.wt, setup.safety) == "fine"


def test_a_restore_that_went_well_but_is_not_proven_says_so(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last look at git fails right after everything was put back."""
    batch, _vault, _admin = _vaulted(setup)
    with monkeypatch.context() as m:
        m.setattr(aa, "git_works", lambda *_a, **_k: False)
        assert [i.note for i in _restore(setup, batch).items] == [aa.UNPROVEN_NOTE]
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert shown.without_git_count == 1
    assert [i.note for i in _restore(setup, batch).items] == [None]
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert shown.without_git_count == 0
    _works(setup)


def test_git_itself_must_name_this_entry(setup: Setup) -> None:  # noqa: F811
    """We read `.git` ourselves too, but what counts is which entry git takes."""

    def says(answer: str | None) -> bool:
        def run(args: Sequence[str], cwd: Path) -> aa.GitResult:
            real = aa.run_git(args, cwd)
            if args[0] != "rev-parse" or answer is None:
                return real
            return dataclasses.replace(real, out=answer)

        return aa.git_works(setup.wt, run, repo_excluded=lambda _p: False)

    assert says(None) is True
    assert says((setup.repo / ".git" / "worktrees" / "other").as_posix() + "\n") is False
    assert says("") is False


def test_a_pointer_to_the_entry_of_another_worktree_is_told_without_a_record(
    setup: Setup,  # noqa: F811
) -> None:
    """Restored by an older version, which connected the folder to whatever had the name."""
    other = setup.root / "other"
    git(setup.repo, "worktree", "add", "-q", "-b", "other", str(other))
    (setup.wt / aa.ADMIN_BACKUP_DIR).mkdir()
    assert aa.git_state(setup.wt, setup.safety) == "fine"
    pointer = (other / ".git").read_bytes()
    (setup.wt / ".git").unlink()  # hidden: Windows does not let it be written over
    (setup.wt / ".git").write_bytes(pointer)
    assert aa.git_state(setup.wt, setup.safety) == "lacks git"


def test_an_entry_that_cannot_be_read_just_now_is_not_called_anothers(
    setup: Setup,  # noqa: F811
) -> None:
    """Else another try would take the git of a worktree that works."""
    (setup.wt / aa.ADMIN_BACKUP_DIR).mkdir()
    (setup.repo / ".git" / "worktrees" / setup.wt.name / "gitdir").unlink()
    assert aa.git_state(setup.wt, setup.safety) == "fine"


@pytest.mark.parametrize(
    ("there", "lacks"),
    [
        ([], False),  # nothing of ours: the user removed `.git`
        ([aa.ADMIN_BACKUP_DIR], True),
        ([aa.DETACHED_POINTER], True),
        ([aa.ADMIN_BACKUP_DIR, ".git"], False),
        ([aa.DETACHED_POINTER, ".git"], False),
    ],
)
def test_what_counts_as_a_folder_without_git(tmp_path: Path, there: list[str], lacks: bool) -> None:
    for name in there:
        if name == aa.ADMIN_BACKUP_DIR:
            (tmp_path / name).mkdir()
        else:
            (tmp_path / name).write_text("gitdir: D:/r/.git/worktrees/x", encoding="utf-8")
    assert aa.lacks_git(tmp_path) is lacks


def test_an_unexpected_error_while_connecting_is_told(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vaulted_at, _admin = _vaulted(setup)

    def broken(*_a: object, **_k: object) -> str | None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(aa, "after_restore", broken)
    (item,) = _restore(setup, batch).items
    assert item.succeeded and item.note is not None and "RuntimeError" in item.note


def test_the_list_counts_each_folder_without_git(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vaulted_at, _admin = _vaulted(setup)
    _restore(setup, batch)
    line = [e for e in executor.read_manifest_entries(setup.manifest) if e.restored][-1]
    with setup.manifest.open("a", encoding="utf-8") as handle:
        second = line.model_copy(update={"original_path": setup.root / "second"})
        handle.write(second.model_dump_json() + "\n")
    monkeypatch.setattr(aa, "git_state", lambda _p, _s, _recorded: "lacks git")
    (shown,) = list_quarantine_batches(_state(setup)).batches
    assert (shown.item_count, shown.without_git_count) == (2, 2)


def test_undo_on_the_command_line_prints_the_note(
    setup: Setup,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = RestoreReport(
        batch_id="b",
        started_at=0.0,
        finished_at=1.0,
        items=(executor.RestoreItemResult(setup.wt, 1, True, False, None, note="no git: why"),),
        files_processed=1,
        files_succeeded=1,
        files_failed=0,
        files_unsupported=0,
        bytes_restored=1,
    )
    monkeypatch.setattr(cli, "restore_batch", lambda *_a, **_k: report)
    config = setup.repo.parent / "config.toml"
    config.write_text('[safety]\ndeny = ["D:/x"]\n', encoding="utf-8")
    assert cli.main(["undo", "b", "--config", str(config), "--manifest", str(setup.manifest)]) == 0
    assert "no git: why" in capsys.readouterr().err
