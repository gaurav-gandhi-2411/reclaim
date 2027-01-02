"""The owner's demand of 2 January 2027: "Git stayed broken and the app didn't say so" must be
impossible. The restore of a git worktree is stopped at every single step, by a kill and by a full
disk, and each time git must work in the folder, or the page must say that it does not."""

from __future__ import annotations

import _winapi
import contextlib
import os
import shutil
import stat
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest
from agent_fixtures import commit_file, git
from test_agent_artifacts_flow import Setup, _apply, _detect, setup  # noqa: F401
from test_worktree_restore_whole import (
    _count,
    _not_recorded_as_connected,
    _other,
    _other_is_untouched,
    _restore,
    _state,
    _vaulted,
    _works,
)

from reclaim import agent_artifacts as aa
from reclaim import executor
from reclaim.api.schemas import QuarantineBatchOut
from reclaim.api.service import list_quarantine_batches
from reclaim.scanner import scan_tree

pytestmark = [
    pytest.mark.skipif(shutil.which("git") is None, reason="git is required"),
    pytest.mark.usefixtures("setup"),
]


class Killed(BaseException):
    pass


class _Stopper:
    """Python tells an audit hook about every file it changes and every program it starts."""

    def __init__(self) -> None:
        self.on = False
        self.mode = "kill"
        self.at = self.seen = 0
        self.where = ""

    def __call__(self, event: str, args: tuple[object, ...]) -> None:
        if not self.on or not self._changes(event, args):
            return
        step, self.seen = self.seen, self.seen + 1
        if step == self.at:
            self.where = f"{event} {args[:2]}"
        # A killed process does nothing more, a full disk stays full.
        if step >= self.at:
            raise Killed if self.mode == "kill" else OSError(28, "No space left on device")

    def _changes(self, event: str, args: tuple[object, ...]) -> bool:
        if event == "open":
            mode, flags = args[1], args[2]
            if str(args[0]).lower() in ("nul", "\\\\.\\nul"):
                return False
            if isinstance(mode, str):
                return any(c in mode for c in "wax+")
            return isinstance(flags, int) and bool(flags & (os.O_WRONLY | os.O_RDWR))
        needs_space = event in ("os.mkdir", "test.line")
        if self.mode != "kill":
            return needs_space
        return needs_space or event in (
            *("os.rename", "os.remove", "os.rmdir", "os.chmod", "subprocess.Popen"),
        )


_stopper = _Stopper()


@pytest.fixture(scope="module", autouse=True)
def _hooked() -> None:
    sys.addaudithook(_stopper)  # it cannot be taken away again, only switched off


@contextlib.contextmanager
def _stopping(mode: str, at: int) -> Iterator[None]:
    _stopper.on, _stopper.mode, _stopper.at, _stopper.seen = True, mode, at, 0
    _stopper.where = ""
    try:
        yield
    finally:
        _stopper.on = False


def _batch(s: Setup) -> QuarantineBatchOut:
    (shown,) = list_quarantine_batches(_state(s)).batches
    return shown


def _git_answers(folder: Path) -> bool:
    asked = git(folder, "status", "--porcelain", check=False)
    return asked.returncode == 0 and git(folder, "log", "-1", check=False).returncode == 0


def _says_it(shown: QuarantineBatchOut) -> bool:
    """What the page turns into "Connect git again", with a reason beside it."""
    return shown.without_git_count == 1 and any(i.git_note for i in shown.items)


def _swap(aside: Path, back: Path) -> None:
    def writable(function: Callable[[str], object], path: str, _exc: BaseException) -> None:
        Path(path).chmod(stat.S_IWRITE)
        function(path)

    if back.is_dir():
        shutil.rmtree(back, onexc=writable)
        shutil.copytree(aside, back)
    else:
        shutil.copy2(aside, back)


@pytest.mark.parametrize("taken", [False, True])
@pytest.mark.parametrize("mode", ["kill", "full"])
def test_stopped_at_every_step_git_works_or_the_page_says_it_does_not(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
    taken: bool,
) -> None:
    batch, vaulted, _admin = _vaulted(setup)
    other = _other(setup) if taken else None
    places = [setup.root, setup.vault, setup.manifest]
    for n, place in enumerate(places):
        aside = tmp_path / f"as-vaulted-{n}"
        shutil.copytree(place, aside) if place.is_dir() else shutil.copy2(place, aside)
    real = executor._append_and_sync

    def line(handle: object, entry: executor.QuarantineManifestEntry) -> None:
        sys.audit("test.line")
        real(handle, entry)  # type: ignore[arg-type]

    monkeypatch.setattr(executor, "_append_and_sync", line)
    step = 0
    while True:
        refused = False
        with _stopping(mode, step), contextlib.suppress(Killed):
            try:
                _restore(setup, batch)
            except OSError:
                refused = True
        if not _stopper.where:
            break
        why = f"step {step}: {_stopper.where}"
        back = (setup.wt / "README.md").is_file()
        # Only a record that cannot be opened at all ends a restore, and before anything is moved.
        assert not refused or (step <= 1 and not back), why  # its folder, then the file
        assert back is not (vaulted / "README.md").is_file(), why  # in one place, never in two
        if back:
            works = _git_answers(setup.wt)
            assert works or _says_it(_batch(setup)), why
            if other is not None:
                assert not works, why  # it would be the other worktree's git
        if other is not None:
            _other_is_untouched(setup, other)
        # Known and harmless: half an entry we were building, under a name git does not look at.
        for half in (setup.repo / ".git").glob("reclaim-*"):
            assert mode == "kill", why
            shutil.rmtree(half)
        # Pressing the button is enough; no recovery by hand is needed.
        (item,) = _restore(setup, batch).items
        assert item.succeeded, (why, item.error)
        if other is None:
            assert item.note is None and _batch(setup).without_git_count == 0, (why, item.note)
            _works(setup)
        else:
            assert item.note is not None and _says_it(_batch(setup)), why
            assert not _git_answers(setup.wt), why
            _other_is_untouched(setup, other)
        for n, place in enumerate(places):
            _swap(tmp_path / f"as-vaulted-{n}", place)
        step += 1
    assert step > (30 if mode == "kill" and not taken else 5)  # it did stop it all along


def _cut_off_before_the_proof(s: Setup, monkeypatch: pytest.MonkeyPatch, batch: str) -> None:
    """The pointer is back and git works; nothing has been recorded."""

    def killed(*_a: object) -> bool:
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(aa, "_git_uses", killed)
        with pytest.raises(Killed):
            _restore(s, batch)
    assert _git_answers(s.wt) and _count(s) == 1


def test_a_repository_that_was_moved_and_repaired_since_keeps_its_git(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The button took the pointer away first and then found the repository gone from its place."""
    batch, _vault, _admin = _vaulted(setup)
    _cut_off_before_the_proof(setup, monkeypatch, batch)
    new = setup.repo.with_name("renamed")
    setup.repo.rename(new)
    git(new, "worktree", "repair", str(setup.wt))
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert _git_answers(setup.wt) and _count(setup) == 0


def test_a_git_that_does_not_answer_once_costs_nothing(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    _cut_off_before_the_proof(setup, monkeypatch, batch)
    (setup.wt / "new.txt").write_text("mine", encoding="utf-8")
    git(setup.wt, "add", "new.txt")
    with monkeypatch.context() as m:
        silent = aa.GitResult(-1, "", "timed out")
        for function in (aa.after_restore, aa.git_works):
            m.setattr(function, "__defaults__", (lambda _a, _c: silent,))
        (item,) = _restore(setup, batch).items
    assert item.note is not None and "tries again" in item.note
    assert git(setup.wt, "status", "--porcelain", "-uno").stdout.strip() == "A  new.txt"
    assert _count(setup) == 1
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert git(setup.wt, "status", "--porcelain", "-uno").stdout.strip() == "A  new.txt"


def test_the_next_try_records_a_cut_off_restore_even_when_nothing_else_is_written(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fault X8: with the repository away, the next try writes no git line. The line that the
    files are back must still be written, or the open intent stays for ever."""
    import time

    from reclaim.recovery import cut_off_worktrees

    batch, _vault, _admin = _vaulted(setup)
    real = executor._append_and_sync

    def cut(handle: object, entry: executor.QuarantineManifestEntry) -> None:
        if entry.restored:
            raise Killed  # the files are back; the line that says so is never written
        real(handle, entry)  # type: ignore[arg-type]

    with monkeypatch.context() as m:
        m.setattr(executor, "_append_and_sync", cut)
        with pytest.raises(Killed):
            _restore(setup, batch)
    assert (setup.wt / "README.md").is_file()
    setup.repo.rename(setup.repo.with_name("away"))
    assert cut_off_worktrees(setup.manifest, setup.vault, time.time())
    (item,) = _restore(setup, batch).items
    assert item.note is not None and "repository" in item.note
    assert cut_off_worktrees(setup.manifest, setup.vault, time.time()) == []


def test_a_record_that_cannot_be_closed_still_gives_the_result(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fault X9: a full disk at the close of the record must not turn a done restore into an error
    the page shows instead of what happened to each folder."""
    batch, _vault, _admin = _vaulted(setup)
    real = executor._close_manifest_for_sync

    def full(handle: object) -> None:
        real(handle)  # type: ignore[arg-type]
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(executor, "_close_manifest_for_sync", full)
    (item,) = _restore(setup, batch).items
    assert item.succeeded
    _works(setup)


def test_git_is_there_all_the_time_when_it_works_already(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    _cut_off_before_the_proof(setup, monkeypatch, batch)
    monkeypatch.setattr(aa, "detach_pointer", lambda _f: pytest.fail("taken away"))
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)


@pytest.mark.parametrize("collected", [False, True])
def test_a_branch_deleted_meanwhile_is_told(setup: Setup, collected: bool) -> None:  # noqa: F811
    """A pull request was squash-merged, and its branch deleted on the server and here. Git then
    takes the folder for a new branch without commits; that was recorded as connected."""
    commit_file(setup.wt, "only.txt", "only on feat", "feat work")
    tip = git(setup.wt, "rev-parse", "HEAD").stdout.strip()
    git(setup.repo, "update-ref", "refs/remotes/origin/feat", "feat")
    scan_tree(setup.root, setup.index)
    batch, _vault, admin = _vaulted(setup)
    git(setup.repo, "update-ref", "-d", "refs/remotes/origin/feat")
    git(setup.repo, "branch", "-D", "feat")
    if collected:
        git(setup.repo, "reflog", "expire", "--expire=now", "--all")
        git(setup.repo, "gc", "-q", "--prune=now")
    for _ in range(2):
        (item,) = _restore(setup, batch).items
        assert item.note is not None and "its branch feat is no longer in" in item.note
        assert _says_it(_batch(setup)) and not admin.exists()
        assert not _git_answers(setup.wt)
    assert (f'branch "feat" {tip}' in item.note) is not collected
    assert ("not there any more either" in item.note) is collected
    if not collected:
        git(setup.repo, "branch", "feat", tip)  # as the note says
        assert [i.note for i in _restore(setup, batch).items] == [None]
        _works(setup)


def test_a_worktree_reached_through_a_junction_is_not_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git knows such a worktree by its real path, so it is never vaulted. That is why fault A17
    (the worktree list compared by the restored path only) has no case to fail in: the comparison by
    real path in `_connect` is a second line that no restore reaches."""
    import tempfile

    from agent_fixtures import add_worktree, make_repo
    from test_agent_artifacts_flow import _build

    from reclaim.procscan import fake_scan

    base = tmp_path / "through-a-junction"  # beside what the module's own fixture made
    real = base / "real-home"
    real.mkdir(parents=True)
    root = base / "home"
    _winapi.CreateJunction(str(real), str(root))
    temp = root / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp))
    monkeypatch.setattr(aa, "scan_processes", lambda: fake_scan())
    monkeypatch.setattr(aa, "default_vault_dir", lambda: base / "vault")
    repo = make_repo(root, "proj")
    wt = add_worktree(repo, "proj-wt-feat", "feat")
    s = _build(base, root, repo, wt, make_repo(root, "proj-verify1"), temp)
    listed = git(repo, "worktree", "list", "--porcelain").stdout
    assert "real-home" in listed and "/home/" not in listed.replace("real-home", "")  # as git does
    offered, verdicts = aa.detect_agent_artifacts(
        s.index, s.safety, retention_days=14, vault_dir=s.vault
    )
    assert offered == []
    (held,) = [v for v in verdicts if v.kind == "worktree"]
    assert held.failed_rule == "W1" and "real-home" in held.failed_detail


def test_a_branch_deleted_while_its_entry_stayed_is_told(setup: Setup) -> None:  # noqa: F811
    """Fault A12: the entry was still in its place (up to build 22 a vault move could stop halfway),
    so none was built, and the branch was not asked about there."""
    commit_file(setup.wt, "only.txt", "only on feat", "feat work")
    git(setup.repo, "update-ref", "refs/remotes/origin/feat", "feat")
    scan_tree(setup.root, setup.index)
    batch, vault, admin = _vaulted(setup)
    saved = vault / aa.ADMIN_BACKUP_DIR / "admin"
    assert saved.is_dir() and not admin.exists()
    shutil.copytree(saved, admin)  # what the stopped removal left
    git(setup.repo, "update-ref", "-d", "refs/remotes/origin/feat")
    git(setup.repo, "update-ref", "-d", "refs/heads/feat")  # `branch -D` refuses: it is in use
    (item,) = _restore(setup, batch).items
    assert item.note is not None and "its branch feat is no longer in" in item.note
    assert _says_it(_batch(setup))


def test_a_git_error_about_the_commit_is_no_answer(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fault A11: rc 128 (a locked or damaged repository) was taken for "the commit is there"."""
    batch, _vault, _admin = _vaulted(setup)

    def failing(args: Sequence[str], cwd: Path) -> aa.GitResult:
        if tuple(args[:2]) == ("rev-parse", "--verify") and args[-1].endswith("^{commit}"):
            return aa.GitResult(128, "", "fatal: bad object")
        return aa.run_git(args, cwd)

    with monkeypatch.context() as m:
        for function in (aa.after_restore, aa.git_works):
            m.setattr(function, "__defaults__", (failing,))
        (item,) = _restore(setup, batch).items
    assert item.note is not None and "could not say whether" in item.note, item.note
    assert _says_it(_batch(setup))
    assert [i.note for i in _restore(setup, batch).items] == [None]  # git answers again
    _works(setup)


@pytest.mark.parametrize("head", [b"", b"\x00" * 41, b"ref: \n"])
def test_an_empty_head_is_told_as_such_and_nothing_is_changed(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    head: bytes,
) -> None:
    """A power cut left git's own HEAD of the folder empty after the pointer was back. It used to be
    called "another commit or branch", with advice to delete our copy: the only good HEAD left."""
    batch, _vault, _admin = _vaulted(setup)
    _cut_off_before_the_proof(setup, monkeypatch, batch)
    live = setup.repo / ".git" / "worktrees" / setup.wt.name / "HEAD"
    ours = setup.wt / aa.ADMIN_BACKUP_DIR / "admin" / "HEAD"
    live.write_bytes(head)
    pointer = (setup.wt / ".git").read_bytes()
    for _ in range(2):
        (item,) = _restore(setup, batch).items
        assert item.note is not None and "is empty or damaged" in item.note, item.note
        assert str(ours) in item.note and "another commit" not in item.note
        assert _says_it(_batch(setup)) and not _git_answers(setup.wt)
        assert live.read_bytes() == head and ours.is_file()  # nothing changed
        assert (setup.wt / ".git").read_bytes() == pointer
    shutil.copyfile(ours, live)  # as the note says
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)


def test_an_entry_whose_head_is_empty_is_not_connected_without_our_copy(
    setup: Setup,  # noqa: F811
) -> None:
    admin = setup.repo / ".git" / "worktrees" / setup.wt.name
    (admin / "HEAD").write_bytes(b"")
    with pytest.raises(aa._NotConnectedError, match="is empty or damaged"):
        aa._Entry(setup.repo, admin, None).must_have_its_commit(aa.run_git)


def test_staged_content_that_is_gone_is_not_called_connected(
    setup: Setup,  # noqa: F811
) -> None:
    (setup.wt / "staged.txt").write_text("staged and then lost", encoding="utf-8")
    assert aa.git_works(setup.wt, repo_excluded=lambda _p: False)
    git(setup.wt, "add", "staged.txt")
    assert aa.git_works(setup.wt, repo_excluded=lambda _p: False)
    blob = git(setup.wt, "rev-parse", ":staged.txt").stdout.strip()
    lost = setup.repo / ".git" / "objects" / blob[:2] / blob[2:]
    lost.chmod(stat.S_IWRITE)
    lost.unlink()
    assert not aa.git_works(setup.wt, repo_excluded=lambda _p: False)


def test_a_repository_behind_a_junction_is_proven_connected(
    setup: Setup,  # noqa: F811
) -> None:
    """Git answers with the real path, and the pointer names the one through the junction."""
    new = setup.repo.with_name("relocated")
    setup.repo.rename(new)
    _winapi.CreateJunction(str(new), str(setup.repo))
    batch, _vault, _admin = _vaulted(setup)
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert _count(setup) == 0 and _git_answers(setup.wt)
    assert not (setup.wt / aa.ADMIN_BACKUP_DIR).exists()


@pytest.mark.parametrize("left", ["nothing", "a new repository", "a fresh clone"])
def test_a_user_who_went_on_without_our_git_is_not_asked_for_ever(
    setup: Setup,  # noqa: F811
    left: str,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    setup.repo.rename(setup.repo.with_name("away"))
    _restore(setup, batch)
    assert _says_it(_batch(setup))
    if left == "a fresh clone":
        shutil.rmtree(setup.wt)
        git(setup.root, "clone", "-q", str(setup.clone), str(setup.wt))
    else:
        for name in (".git", aa.DETACHED_POINTER):
            (setup.wt / name).unlink()
        shutil.rmtree(setup.wt / ".git.reclaim-none")
        shutil.rmtree(setup.wt / aa.ADMIN_BACKUP_DIR)
        if left == "a new repository":
            git(setup.wt, "init", "-q")
    if left == "nothing":  # said once more, when asked; git is missing there after all
        assert _count(setup) == 1
        assert [i.note for i in _restore(setup, batch).items] == [aa.NOTHING_LEFT_NOTE]
        last = executor.read_manifest_entries(setup.manifest)[-1]
        assert last.git_closed and not last.git_connected  # closed, never written as connected
    assert _count(setup) == 0
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert (setup.wt / ".git").is_dir() is (left != "nothing")


def test_an_item_that_stays_in_the_vault_does_not_hide_missing_git(
    setup: Setup,  # noqa: F811
) -> None:
    found = _detect(setup)
    batch = _apply(setup, [found[aa.CAT_WORKTREE], found[aa.CAT_CLONE]]).batch_id
    setup.clone.mkdir()
    (setup.clone / "x").write_text("something new", encoding="utf-8")
    setup.repo.rename(setup.repo.with_name("away"))
    _restore(setup, batch)
    shown = _batch(setup)
    assert (shown.restored_count, shown.left_count) == (1, 1) and _says_it(shown)


def test_a_purged_or_deleted_item_is_not_waited_for(setup: Setup) -> None:  # noqa: F811
    batch, _vault, _admin = _vaulted(setup)
    _restore(setup, batch)
    line = [e for e in executor.read_manifest_entries(setup.manifest) if e.restored][-1]
    gone = {"restored": False, "category": "x", "git_connected": None}
    with setup.manifest.open("a", encoding="utf-8") as handle:
        for name, more in (("purged", {"purged": True}), ("deleted", {"method": "direct_delete"})):
            update = {"original_path": setup.root / name, **gone, **more}
            handle.write(line.model_copy(update=update).model_dump_json() + "\n")
    shown = _batch(setup)
    assert (shown.item_count, shown.restored_count, shown.left_count) == (3, 1, 0)


def test_an_older_try_that_was_cut_off_does_not_undo_what_a_later_one_proved(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _vault, _admin = _vaulted(setup)
    with monkeypatch.context() as m:

        def killed(*_a: object, **_k: object) -> None:
            raise Killed

        m.setattr(executor, "_atomic_move", killed)  # the first try: nothing was moved
        with pytest.raises(Killed):
            _restore(setup, batch)
    assert _batch(setup).restored_count == 0
    _restore(setup, batch)
    assert _count(setup) == 0
    before = setup.manifest.read_bytes()
    assert [i.note for i in _restore(setup, batch).items] == [None]
    assert setup.manifest.read_bytes() == before


def test_a_copy_that_could_not_be_removed_is_out_of_the_way(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Half of it under its own name was taken for another worktree's: the folder lost its git."""
    batch, _vault, _admin = _vaulted(setup)
    real = aa._remove_tree

    def half(path: Path) -> None:
        if path.name == aa.ADMIN_DONE_DIR:
            (path / "admin" / "HEAD").unlink()
            raise OSError(32, "in use")
        real(path)

    with monkeypatch.context() as m:
        m.setattr(aa, "_remove_tree", half)
        (item,) = _restore(setup, batch).items
    assert item.note is not None and aa.ADMIN_DONE_DIR in item.note
    _not_recorded_as_connected(setup)
    assert [i.note for i in _restore(setup, batch).items] == [None]
    _works(setup)
    assert not (setup.wt / aa.ADMIN_DONE_DIR).exists()


def test_connect_again_says_when_our_copy_still_cannot_be_removed(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fault X3: git could not be proven at the restore and works at the next try, while our copy
    is in use. That try must say the copy is left, not stay silent about it."""
    batch, _vault, _admin = _vaulted(setup)
    with monkeypatch.context() as m:
        m.setattr(aa, "git_works", lambda *_a, **_k: False)
        _restore(setup, batch)
    _not_recorded_as_connected(setup)
    left = setup.wt / aa.ADMIN_BACKUP_DIR  # a copy left by a try that was stopped, say
    (left / "admin").mkdir(parents=True)
    (left / "meta.json").write_text("{}", encoding="utf-8")

    def busy(path: Path) -> None:
        raise OSError(32, "in use")

    with monkeypatch.context() as m:
        m.setattr(aa, "_remove_tree", busy)
        (item,) = _restore(setup, batch).items
    assert item.note is not None and "could not be removed" in item.note
    assert _git_answers(setup.wt)


def test_a_folder_of_that_name_with_something_else_in_it_stays(
    setup: Setup,  # noqa: F811
) -> None:
    mine = setup.wt / aa.ADMIN_DONE_DIR / "mine.txt"
    mine.parent.mkdir()
    mine.write_text("mine", encoding="utf-8")
    assert "not ours" in str(aa.drop_copy(setup.wt))
    assert mine.read_text(encoding="utf-8") == "mine"


def test_an_error_while_looking_does_not_stop_the_rest_of_the_batch(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = _detect(setup)
    batch = _apply(setup, [found[aa.CAT_WORKTREE], found[aa.CAT_CLONE]]).batch_id
    setup.clone.mkdir()
    _restore(setup, batch)
    setup.clone.rmdir()
    _not_recorded_as_connected(setup)
    (setup.repo / ".git" / "worktrees" / setup.wt.name / "HEAD").write_text("x", encoding="utf-8")

    def broken(*_a: object, **_k: object) -> str | None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(aa, "untouchable", broken)
    items = {i.original_path: i for i in _restore(setup, batch).items}
    assert "RuntimeError" in str(items[setup.wt].note)
    assert items[setup.clone].succeeded and (setup.clone / ".git").is_dir()


def test_the_recovery_carries_the_record_on(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from reclaim.recovery import reconcile_manifest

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
    last = executor.read_manifest_entries(setup.manifest)[-1]
    assert (last.phase, last.restored, last.git_connected) == ("done", True, False)


def test_each_saved_file_is_flushed_before_it_counts(
    setup: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, target = setup.root / "a", setup.root / "b"
    source.write_bytes(b"x" * 10)
    events: list[str] = []
    flush, rename = os.fsync, aa._rename_patiently

    def fsync(handle: int) -> None:
        events.append("flushed")
        flush(handle)

    def renamed(a: Path, b: Path, *, replace: bool = False) -> None:
        events.append("in place")
        rename(a, b, replace=replace)

    monkeypatch.setattr(aa.os, "fsync", fsync)
    monkeypatch.setattr(aa, "_rename_patiently", renamed)
    aa._copy_if_missing(str(source), str(target))
    assert events == ["flushed", "in place"] and target.read_bytes() == source.read_bytes()


def test_the_proof_asks_git_for_the_commit_and_not_only_for_a_difference(
    setup: Setup,  # noqa: F811
) -> None:
    asked: list[Sequence[str]] = []

    def run(args: Sequence[str], cwd: Path) -> aa.GitResult:
        asked.append(args)
        return aa.run_git(args, cwd)

    assert aa.git_works(setup.wt, run, repo_excluded=lambda _p: False)
    assert any("HEAD^{commit}" in args for args in asked)
    git(setup.wt, "symbolic-ref", "HEAD", "refs/heads/no-such-branch")
    assert not aa.git_works(setup.wt, run, repo_excluded=lambda _p: False)
