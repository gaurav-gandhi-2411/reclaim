from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

# Windows FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS — set by cloud-sync filter drivers
# (OneDrive/Dropbox/Google Drive) on files that are placeholders only, not synced locally.
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000

# Windows FILE_ATTRIBUTE_REPARSE_POINT — junctions/symlinks. The scanner gates recursion on
# this bit alone (never on DirEntry.is_dir()), since junctions carry FILE_ATTRIBUTE_DIRECTORY
# alongside this bit and some Python/Windows combinations still report them as traversable.
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400

# Windows FILE_ATTRIBUTE_DIRECTORY.
FILE_ATTRIBUTE_DIRECTORY = 0x00000010

# The only attribute bits any decision in Reclaim reads (is-directory, reparse point,
# cloud placeholder; every read is a bitwise `&`, none compares a whole value). Windows
# builds add bits we never asked about: on the owner's machine (Windows 11 build 26300)
# `os.stat()` reports 0x10000010 for a directory while `FindFirstFile`/the directory
# listing reports 0x10, so the same directory was stored with two different values
# depending on which walk saw it. Recorded values are masked to these bits so a record is
# the same whichever way it was read, and an unknown future bit can never leak into the
# index.
RECORDED_ATTRIBUTE_MASK = (
    FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)


# ADR-0042: directories with one of these names (case-insensitive) are recorded as ONE row carrying
# aggregates of everything below them; their contents are walked only to compute those aggregates.
# One constant so a kind can be dropped (the venv family is conditional, ADR-0042 decision 5)
# without touching the machinery.
OPAQUE_DIR_NAMES = frozenset(
    {"node_modules", "__pycache__", ".git", ".venv", "venv", "site-packages"}
)


def is_below_opaque_dir(path: Path) -> bool:
    """True when a folder ABOVE `path` is a dependency tree (`OPAQUE_DIR_NAMES`).

    Such a tree is normally one row, so nothing in it can be offered on its own. When it cannot be
    measured as one (a file that cannot be read, an excluded folder inside: ADR-0058) its files are
    rows, and offering them one by one would take an installed package or a repository apart."""
    return any(part.lower() in OPAQUE_DIR_NAMES for part in path.parts[:-1])


def recorded_attributes(attributes: int) -> int:
    """`attributes` reduced to the bits Reclaim reads (see `RECORDED_ATTRIBUTE_MASK`)."""
    return attributes & RECORDED_ATTRIBUTE_MASK


class Verdict(StrEnum):
    """Outcome of a SafetyValidator evaluation. Only ELIGIBLE files may ever reach Tier A."""

    BLOCKED = "blocked"
    REVIEW_ONLY = "review_only"
    ELIGIBLE = "eligible"


@dataclass(frozen=True, slots=True)
class FileRecord:
    """What the future scanner will produce for a single filesystem entry.

    Frozen dataclass (not pydantic) so SafetyValidator stays allocation-cheap and
    I/O-free — the spec's ≥100K files/min scan budget rules out per-record validation
    overhead on the hot path.
    """

    path: Path
    is_dir: bool
    size_bytes: int
    attributes: int
    ext: str
    git_repo_root: Path | None
    git_repo_clean: bool
    # Stage 2 additions (scanner-populated; default to 0 so Stage 1 call sites that predate
    # the scanner — SafetyValidator tests, the golden-tree fixture builder — keep working
    # unchanged, since none of them need real dev/ino/mtime/ctime values).
    mtime: float = 0.0
    ctime: float = 0.0
    dev: int = 0
    ino: int = 0
    # ADR-0042 opaque dependency tree: a directory row (`is_dir` stays True, `size_bytes` stays
    # what the directory itself reports) standing for everything below it. `agg_files` counts the
    # non-directory entries below (reparse entries included), `agg_bytes` their logical sizes,
    # `agg_newest_mtime` the newest mtime of any non-directory entry below, `agg_physical_bytes`
    # the sizes counting each file id once. All zero/None for every ordinary record.
    opaque: bool = False
    agg_files: int = 0
    agg_bytes: int = 0
    agg_newest_mtime: float | None = None
    agg_physical_bytes: int = 0
    # Newest mtime of any DIRECTORY in the tree, the root included. A directory's mtime moves
    # when an entry is added, removed or renamed in it, which no file mtime shows (a rename
    # keeps the file's own mtime). `agg_newest_mtime` stays "newest non-directory entry".
    agg_newest_dir_mtime: float | None = None
    # ADR-0058: set only on the one row that stands for a folder the user excluded. The scan
    # never looks inside it, so its `agg_*` sizes are the last ones known and this is when they
    # were measured; 0.0 = never measured (the sizes read 0, which means unknown, not empty).
    excluded_measured_at: float | None = None

    @property
    def is_cloud_placeholder(self) -> bool:
        return bool(self.attributes & FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)

    @property
    def is_reparse_point(self) -> bool:
        return bool(self.attributes & FILE_ATTRIBUTE_REPARSE_POINT)


@dataclass(frozen=True, slots=True)
class SafetyResult:
    """A validator verdict plus the rationale the UI will eventually show the user."""

    record: FileRecord
    verdict: Verdict
    reason_code: str
    rationale: str


class Mode(StrEnum):
    """Application-wide operating mode (Stage 2 / public release). SAFE is the default for
    every fresh install — a safety BOUNDARY, not a preference. `config.load_config` forces
    dangerous categories off whenever the live mode is SAFE (see
    `SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS`), `detectors.generate_candidates`/`dedup.
    generate_duplicate_candidates` force every candidate to Tier B (never auto-quarantine) in
    SAFE mode, and `executor.apply_batch`/`purge.purge_expired` structurally refuse to ever
    reach a permanent-delete code path while SAFE — see their own docstrings. POWER is
    deliberate opt-in only (`reclaim.mode.switch_to_power_mode`'s typed-confirmation gate),
    logged, and reversible back to SAFE at any time with no gate (becoming more conservative
    is never the dangerous direction)."""

    SAFE = "safe"
    POWER = "power"


# Stage 2: categories forced off in SAFE mode regardless of what config.toml requests —
# `duplicates` (exact-duplicate detection reaches into environments, the same .venv-class risk
# ADR-0009/0010 exist to catch), `model_caches` (large, sometimes gated/unrecoverable
# checkpoints), `dev_artifacts` (node_modules/.venv/target — runtime-adjacent by definition).
# Every other category (package_caches, temp_and_browser_caches, crash_dumps, old_installers,
# archive_pairs, large_logs) may still be enabled in SAFE mode — see `config.
# apply_safe_mode_category_overrides` — but every deletion for any of them still goes through
# SAFE mode's other two structural guarantees (recycle-bin-only, review-only) regardless.
# `agent_artifacts` (stale agent worktrees/clones/scratch): other tools' data, removed by a vault
# move that SAFE mode (recycle-bin-only) never performs.
SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS = frozenset(
    {"duplicates", "model_caches", "dev_artifacts", "agent_artifacts"}
)


class Tier(StrEnum):
    """Final disposition tier for a candidate that has passed `SafetyValidator`.

    Spec: "No Tier for silent permanent deletion. It does not exist in v1" — the corollary
    (Stage 3) is that nothing non-blocked is ever silently dropped either: every candidate
    that isn't BLOCKED lands in exactly one of these two tiers.
    """

    A = "A"  # auto-quarantine eligible
    B = "B"  # review queue


# ADR-0005: the category groups whose `retention_days` defaults to `None` (direct-delete,
# ADR-0001) precisely because the owning tool redownloads/regenerates them deterministically —
# `dev_artifacts`, `package_caches`, `temp_and_browser_caches`, `crash_dumps`. Shared between
# `detectors.py` (resolves `Candidate.rebuildable` at candidate-generation time) and `purge.py`
# (scopes a `--rebuildable-only` purge to just these categories) so the "is this category
# deterministically rebuildable" concept has exactly one definition, not two that could drift.
# `model_caches`/`duplicates`/`old_installers`/`archive_pairs`/`large_logs` are deliberately
# excluded: each either isn't reliably rebuildable (a duplicate's bytes exist nowhere else once
# the kept copy is gone; an old installer or archive may need a fresh download; a log has no
# rebuild command at all) or is already vaulted-by-default specifically because of that
# (model_caches: ADR-0003 — a 100+GB, possibly gated/unrecoverable checkpoint).
REBUILDABLE_CATEGORY_GROUPS = frozenset(
    {"dev_artifacts", "package_caches", "temp_and_browser_caches", "crash_dumps"}
)


@dataclass(frozen=True, slots=True)
class RawCandidate:
    """One rule detector's raw proposal, before `SafetyValidator` has evaluated it.

    `category` is the fine-grained id surfaced in rationale/UI text (e.g.
    "dev_artifact_node_modules"); `category_group` is the coarser id used to look up the
    matching `config.categories.*` enable flag (e.g. "dev_artifacts") — kept distinct because
    several fine-grained categories (node_modules, .venv, target/, ...) share one config
    toggle.
    """

    path: Path
    is_dir: bool
    category: str
    category_group: str
    suggested_tier: Tier
    rationale: str
    rebuild_instruction: str | None = None
    # ADR-0003: a per-candidate recovery-cost caveat shown alongside `rebuild_instruction` —
    # "rebuildable" alone doesn't say whether that rebuild is a free `npm ci` or a multi-hour,
    # possibly-unrecoverable model redownload. `None` for categories whose rebuild is already
    # cheap enough that no extra caveat is warranted.
    recovery_cost_note: str | None = None


@dataclass(frozen=True, slots=True)
class DuplicateCluster:
    """A group of byte-identical files (same size + full BLAKE3 hash) found by the Stage 4
    exact-duplicate pipeline. `keep` is the member chosen by the keep-heuristic and is never
    itself proposed as a candidate; every other member in `duplicates` becomes one.

    Kept as its own value object (not folded into `Candidate`) so a later stage can attach a
    per-cluster keep override without re-running clustering: `members` preserves the full
    original group, so an override just needs to pick a different element from it.
    """

    full_hash: str
    size_bytes: int
    keep: FileRecord
    duplicates: tuple[FileRecord, ...]

    @property
    def members(self) -> tuple[FileRecord, ...]:
        return (self.keep, *self.duplicates)


@dataclass(frozen=True, slots=True)
class HashSkip:
    """One file the Stage 4 dedup pipeline could not hash — read timed out (hang guard) or
    raised `OSError` (locked file, permission denied, vanished mid-scan). Recorded rather than
    silently dropped or allowed to wedge the whole pipeline: the file is simply excluded from
    duplicate-cluster consideration, and the skip is surfaced to the caller so a report can show
    it under "skipped/unreadable" instead of the run just looking incomplete."""

    path: Path
    stage: str  # "partial" | "full"
    reason: str  # "timeout" or str(OSError)


@dataclass(frozen=True, slots=True)
class MaterialityExclusionStats:
    """How many duplicate-size buckets were excluded by the materiality gate
    (`config.categories.duplicates.min_reclaim_bytes`) before any hashing ran, and their
    summed *theoretical* best-case reclaim — every member of every excluded bucket turning out
    to be an exact duplicate. Labeled "theoretical" deliberately: these buckets were never
    hashed, so this is an upper bound, never a claim about real, measured reclaim (spec: no
    fabricated confidence). Surfaced to the report so the exclusion is visible, not silent."""

    excluded_bucket_count: int
    theoretical_bytes: int


@dataclass(frozen=True, slots=True)
class Candidate:
    """A `RawCandidate` that has passed through `SafetyValidator.evaluate()` and been assigned
    a final tier — the only shape Stage 4+ (dedup pipeline, executor, UI) should ever consume.
    """

    path: Path
    is_dir: bool
    category: str
    category_group: str
    size_bytes: int
    tier: Tier
    rationale: str
    rebuild_instruction: str | None
    safety_verdict: Verdict
    safety_reason_code: str
    # ADR-0001: resolved from `config.categories.<group>.retention_days` at the same point
    # `_category_enabled`/`Tier.A` gating already happens. `None` -> `apply_batch` permanently
    # deletes this item on apply (no vault); an int -> vault + manifest + restore as before,
    # `purge`-eligible once that many days have passed.
    retention_days: int | None
    # ADR-0003: see `RawCandidate.recovery_cost_note`.
    recovery_cost_note: str | None = None
    # ADR-0003 addendum: resolved from `config.categories.<group>.size_guard_exempt` (where that
    # config field exists — most category groups don't have one and are never exempt) at the
    # same point `retention_days` is resolved. `True` means the executor's cost-aware size guard
    # (`direct_delete_size_guard_bytes`) never downgrades this candidate to vault regardless of
    # size — reserved for categories whose rebuild cost is genuinely negligible even at large
    # sizes (package manager caches: re-fetching public artifacts on the next build), never for
    # categories where size correlates with real recovery risk (model caches, duplicates).
    size_guard_exempt: bool = False
    # ADR-0005: `category_group in REBUILDABLE_CATEGORY_GROUPS`, resolved at the same point as
    # the other category-derived fields above. When a rebuildable candidate is guard-downgraded
    # to vault (ADR-0003) anyway, the executor gives it `retention_days=0` instead of the
    # guard's normal default — regret is impossible for a category whose only recovery path was
    # already "rebuild it," so there is no reason to hold the vault copy hostage for 30 days.
    rebuildable: bool = False
    # ADR-0006: hardlink-aware estimate of real reclaimable bytes (`linkinfo.
    # estimate_reclaimable_bytes`), distinct from `size_bytes`'s logical size. `None` means "not
    # computed for this category" (most categories today) — a caller should treat that as
    # "assume equal to size_bytes," not as a claim of zero. Populated for `duplicates` (`dedup.
    # generate_duplicate_candidates`): a "duplicate" that's actually a hardlink to the kept copy
    # shares the same blocks already and reclaims 0 bytes if deleted, and byte-identical
    # content — the cluster's whole selection criterion — is exactly what a hardlink produces,
    # so this isn't a rare edge case for this category specifically. Also populated for
    # `package_caches`/`model_caches` (audit finding E1, `detectors._reclaimable_bytes_for_
    # candidate`): the same class of tool (uv, pnpm, conda, HF hub, npm, pip) routinely
    # hardlinks cache blobs out into live venvs/node_modules/install directories, so a cache
    # root's naive logical size overclaims exactly the way ADR-0006's own uv-cache measurement
    # first found (14.3GB logical vs 5.21GB real disk-free delta).
    reclaimable_bytes: int | None = None
    # P0-K1a: the scan-time `(dev, ino, mtime)` baseline `executor._preflight_skip_reason` (via
    # `preflight.check_identity_unchanged_since_scan`) re-verifies against a fresh `os.stat()`
    # right before `apply_batch` would otherwise mutate this path -- catches a delete-and-
    # recreate/junction-repoint swap of the content at this exact path between scan and apply.
    # Defaulted to 0/0/0.0 (same "Stage 2 addition, pre-existing callers keep working unchanged"
    # convention `FileRecord.dev`/`.ino`/`.mtime` already use) rather than made required: every
    # real candidate-construction site (`detectors.generate_candidates`, `dedup.
    # generate_duplicate_candidates`, `api.service._build_user_selected_candidate`) populates
    # these from a `FileRecord` already read at candidate-generation time -- zero new
    # `os.stat()` calls needed -- but a `0, 0` pair is never treated as a confirmed match NOR a
    # confirmed mismatch by the check that reads it; see that function's own docstring for why.
    dev: int = 0
    ino: int = 0
    mtime: float = 0.0
