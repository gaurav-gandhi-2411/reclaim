from __future__ import annotations

# ADR-0058, random sequences of scans: the letter case of the root, the exclusion list, incremental
# or full, and new files all change between scans. Hand-picked cases missed a scan that failed for
# good; 181 of the first 240 sequences of this test found it.
import os
import random
from pathlib import Path

import pytest

from reclaim.excluded_rows import rows_inside_excluded
from reclaim.index import ScanIndex
from reclaim.safety import directory_is_excluded
from reclaim.scanner import scan_tree

pytestmark = pytest.mark.skipif(os.name != "nt", reason="one folder under two letter cases")

NAMES = ["alpha", "beta", "secret-proj", "node_modules", "gamma"]
LISTS = [("*nothing-here*",), ("*secret-proj*",), ("*secret-proj*", "*beta*"), ("*gamma*",)]


def _add_files(root: Path, rng: random.Random) -> None:
    for _ in range(14):
        folder = root.joinpath(*(rng.choice(NAMES) for _ in range(rng.randint(0, 3))))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"f{rng.randint(0, 5)}.txt").write_bytes(b"x" * rng.randint(1, 900))


def _bytes_on_disk(root: Path, patterns: tuple[str, ...]) -> int:
    total = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = [
            d for d in dirs if not directory_is_excluded(Path(folder, d).as_posix(), patterns)
        ]
        total += sum(Path(folder, f).stat().st_size for f in files)
    return total


@pytest.mark.parametrize("seed", range(24))
def test_any_order_of_scans_leaves_one_right_row_per_folder(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 -- test data
    disk = tmp_path / "Disk"
    _add_files(disk, rng)
    spellings = [str(disk), str(disk).swapcase(), str(disk).lower()]
    (tmp_path / "db").mkdir()
    with ScanIndex(tmp_path / "db" / "index.sqlite3") as index:
        for _ in range(7):
            root, patterns = Path(rng.choice(spellings)), rng.choice(LISTS)
            if rng.random() < 0.3:
                _add_files(disk, rng)
            scan_tree(root, index, excluded_patterns=patterns, incremental=rng.random() < 0.7)

            assert rows_inside_excluded(index, patterns, under=root) == {}
            rows = index.full_inventory(under=root)
            paths = [r.path.as_posix().lower() for r in rows]
            assert len(paths) == len(set(paths))
            excluded = [r for r in rows if r.excluded_measured_at is not None]
            assert all(directory_is_excluded(r.path.as_posix(), patterns) for r in excluded)
            counted = sum(
                r.agg_bytes if r.opaque else 0 if r.is_dir else r.size_bytes
                for r in rows
                if r.excluded_measured_at is None
            )
            assert counted == _bytes_on_disk(root, patterns)
