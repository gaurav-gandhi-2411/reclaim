# CLAUDE.md -- rules for any Claude session or subagent working in this repo

Global rules live in `C:\Users\gaura\.claude\CLAUDE.md`; these are the repo-specific ones that
bit us. Read `docs/RESUME.md` first (it is the living checkpoint).

1. **Work only in your own git worktree, never in this main checkout**:
   `git worktree add ..\reclaim-wt-<slug> -b <branch> origin/main`. A stray empty file once appeared in
   the main checkout because a subagent ran `cat > ../../../x` from a nested worktree.
2. **A deletion's check and the deletion never run in the same command; an empty check is a failed
   check.** Run the check alone, read its output, state what it showed, then delete in a separate
   command (applies to your own scratch files and index copies too). Incidents, 2026-10-01: a
   duplicate HF model copy deleted in the same command as a completeness check whose filter printed
   nothing; a second agent deleted its own scratch copy in the same command as the listing.
3. **HARD EXCLUSION (permanent, owner-set 2026-10-02): never touch `fr-en-transformer`,
   `shipdoc-extract` or `intent-router`** (under `C:\Users\gaura\ml-projects\`, incl. worktrees, venvs,
   data, models, caches): no deletions, no cache/data/model removal, no git operations, no tags, no
   worktree changes. Any reclaim cleanup run keeps them on its exclusion list and its report states
   that none appeared among applied candidates. **Backups and copies count as excluded (owner
   decision 2026-12-20)**, wherever they live: any folder whose name contains a full project name
   (e.g. `C:\Users\gaura\backup-fr-en-transformer-20261004-110527`), and any `fr-en-*` sibling. **Since 27 Dec 2026 the short names count too**: `fr-en-`, `intent-router`
   and `shipdoc` anywhere in a file or folder name, with `_` or a space read as `-` (owner decision).
   `scripts/hard_exclusion.py` (`EXCLUDED_PREFIXES` + `EXCLUDED_NAMES`) enforces this from the path
   string before any stat; a 19 Dec dry run walked such a backup before the rule existed.
3a. **Never copy the real index (`reclaim_index.sqlite3`, ~5 GB) with a bare `Copy-Item`/`shutil.copy`.**
   Use `scripts/scratch_index.py` (`with scratch_index_copy(src) as db:` or
   `python scripts/scratch_index.py SRC -- cmd {DB}`): it refuses without 2x free space and always
   removes the copy plus its `-wal`/`-shm`/`-journal` afterwards. A copy grows a WAL the moment
   anything writes to it (ANALYZE did), and an uncleaned copy is a multi-GB C: leak.
4. **Verify with `scripts/verify.py`, never bare `pytest`** (`testpaths=["tests"]` silently skips the
   `evals/` safety gates). In a worktree `uv run` would sync a new environment: run its steps through
   `.venv\Scripts\python.exe` with the worktree's `src` first on `sys.path`; the CLIP `.onnx` files must
   be real (a worktree can hold 134-byte Git LFS pointers: copy the real files from the main checkout,
   never stage them). **Run the FULL local suite (`scripts/verify.py`'s whole file list) before
   calling any PR ready, never a topic-picked subset** (owner-set 2026-12-27: a picked subset of
   2,421 passing tests missed four failures that CI then found on #306).
5. **Merge policy (owner-set 2026-10-13).** A PR that passes the global merge gate
   (`~/.claude/scripts/merge_gate.py`, rule 70a) is self-merged by the session after a
   verifier pass that tried to falsify it, with the entry added to the MERGE LOG in
   `docs/RESUME.md`. A PR that fails a gate (delete path, size, branch prefix) is verified the
   same way but NOT handed over one by one: it joins the weekly release PR
   (`release/YYYY-MM-DD`, merge commit so every change stays traceable; one paragraph per
   change, items touching the delete path, exclusions or the uninstaller first) which the
   owner merges once a week. Never rename a branch to pass gate 1; never edit
   `merge_gate.py` (prepare a patch and give the owner the apply command). Every handoff
   still includes the full table: each required check, mergeStateStatus, draft, base,
   rebased-onto-main yes/no, plus which later PRs need a rebase after their predecessors
   land. "Green at handoff" is not enough for a train: re-verify each PR after its
   predecessors merge, and run the FULL test suite (not a `-k` subset) on every conflict
   resolution before pushing (a subset missed a semantic clash between #150 and #151).
   **Merge commits only (owner-set 2026-12-27):** squash merging is switched off on the repo; use
   `gh pr merge N --merge` for your own merges too.
6. **Report VERIFIED vs BELIEVED**, with the command and output for every number.
7. **Tests are hermetic: never point a test or a probe at the real profile.** An autouse fixture
   in the repo-root `conftest.py` redirects `LOCALAPPDATA`/`APPDATA`/`TEMP`/`TMP`/`USERPROFILE`/
   `HOME`/`HOMEDRIVE`/`HOMEPATH`/`PROGRAMDATA` (and `Path.home()`, `tempfile.gettempdir()`) into
   pytest's basetemp, and `reclaim.safety_env` makes every destructive choke point (and the real
   `schtasks`/`powershell`/native-tool runners) REFUSE under pytest when the target is inside the
   real profile. `RECLAIM_TEST_ALLOW_REAL_PROFILE=1` bypasses it for deliberate manual use only.
   A verifier/executor writing its own probe must redirect EVERY root, not just `TEMP` (incident:
   a probe that redirected only `TEMP` deleted the owner's real browser caches), and must pass
   injected fakes for `run_command`/schtasks instead of the real runners.
8. **Git identity (owner decision 2026-12-19, replaces the 2026-10-20 one): new commits use the GitHub noreply address `231772129+gaurav-gandhi-2411@users.noreply.github.com`, set as the repo-local `user.email` in `.git/config`.** GitHub began rejecting pushes that expose the old address (GH007, 19 Dec). History already on origin keeps its old author address: never rewrite pushed history over it. Only unpushed local commits may be re-authored (`git rebase <base> --exec "git commit --amend --no-edit --reset-author"`, then confirm the tree diff against the old tip is empty). Before committing, `git config --show-origin user.email` should show `.git/config` and the noreply address; never override it with `-c user.email=...`.
