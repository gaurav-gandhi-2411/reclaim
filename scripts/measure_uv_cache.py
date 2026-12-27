from __future__ import annotations

# Read-only measurement of the uv cache: what deleting it would truly free.
#
# Uses Reclaim's own link-aware estimator (reclaim.linkinfo.estimate_reclaimable_bytes) over every
# regular file in the cache, then attributes the cache inodes that still have a name OUTSIDE the
# cache to the venvs holding those names. Deletes nothing, writes only OUT_DIR/result.json.
#
# Every walk and venv search goes through scripts/hard_exclusion.py, which decides exclusion from
# the path string before any filesystem call; this module additionally refuses to os.stat a path
# the guard excludes. See hard_exclusion.py for why (third exclusion slip, 2026-12-18).
#
# usage: python scripts/measure_uv_cache.py CACHE_DIR OUT_DIR [--home HOME]
import argparse
import json
import os
import sys
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hard_exclusion as hx

from reclaim.linkinfo import estimate_reclaimable_bytes


def _stat(path: str) -> os.stat_result:
    """os.stat that refuses any path the exclusion guard rejects (checked before the call)."""
    hx.require_not_excluded(path)
    return Path(path).stat()


def measure(cache: str, out_dir: Path, home: str) -> dict[str, Any]:
    """Run the measurement, write OUT_DIR/result.json, return the result dict."""
    # Every path argument is validated (string, 8.3, link ancestors) before anything is created.
    cache = hx.require_safe_root(cache)
    home = hx.require_safe_root(home)
    out_dir = Path(hx.require_safe_root(out_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    # Pin OUT_DIR's identity now that it exists; the write after the long walk must find the same
    # directory (an out_dir swapped for a junction meanwhile would take the write).
    out_id = hx.require_safe_root(out_dir).file_id
    if out_id is None:
        raise hx.ExcludedPathError(f"output dir {out_dir} does not exist after mkdir; refusing")
    t0 = time.monotonic()
    counters: hx.Counters = defaultdict(int)
    search_counters: hx.Counters = defaultdict(int)
    venv_counters: hx.Counters = defaultdict(int)

    files = [(e.path, e.size) for e in hx.guarded_walk(cache, counters=counters)]
    logical = sum(s for _, s in files)
    walk_s = time.monotonic() - t0
    print(f"cache files={len(files)} logical={logical} walk_s={walk_s:.1f}", flush=True)

    est = estimate_reclaimable_bytes([(Path(p), s) for p, s in files])
    freeable = sum(e.reclaimable_bytes for e in est.values())
    unresolved = [p for p, e in est.items() if not e.resolved]
    print(f"estimator freeable={freeable} unresolved={len(unresolved)}", flush=True)

    # Inodes the estimator held back because a name outside the cache still points at them.
    held: dict[tuple[int, int], dict[str, int]] = {}
    by_top: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cache_p = Path(cache)
    for p, e in est.items():
        top = p.relative_to(cache_p).parts[0] if p != cache_p else "."
        by_top[top]["logical"] += e.logical_bytes
        by_top[top]["freeable"] += e.reclaimable_bytes
        if e.resolved and e.reclaimable_bytes == 0:
            st = _stat(str(p))
            key = (st.st_dev, st.st_ino)
            if st.st_nlink > 1 and key not in held:
                held[key] = {"size": st.st_size, "nlink": st.st_nlink, "cache_names": 0}
            if key in held:
                held[key]["cache_names"] += 1
    held_bytes = sum(h["size"] for h in held.values())
    print(f"held inodes={len(held)} bytes={held_bytes}", flush=True)

    venvs = hx.find_venvs(home, skip=[cache], counters=search_counters)
    # Fail loudly rather than report: no excluded venv may ever be scanned.
    if any(hx.is_excluded(v) for v in venvs):
        raise RuntimeError("an excluded venv was found; refusing to report")
    print(f"venvs found={len(venvs)}", flush=True)

    inode_venvs: dict[tuple[int, int], set[str]] = defaultdict(set)
    inode_ext_names: dict[tuple[int, int], int] = defaultdict(int)
    for v in venvs:
        for entry in hx.guarded_walk(v, counters=venv_counters):
            try:
                st = _stat(entry.path)
            except OSError:
                continue
            if st.st_nlink > 1:
                key = (st.st_dev, st.st_ino)
                if key in held:
                    inode_venvs[key].add(v)
                    inode_ext_names[key] += 1

    per_venv: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    attributed = 0
    fully_explained = 0
    for key, h in held.items():
        vs = inode_venvs.get(key)
        if not vs:
            continue
        attributed += h["size"]
        if h["cache_names"] + inode_ext_names[key] >= h["nlink"]:
            fully_explained += h["size"]
        for v in vs:
            per_venv[v]["bytes_linked"] += h["size"]
            per_venv[v]["inodes"] += 1
            if len(vs) == 1:
                per_venv[v]["bytes_only_this_venv"] += h["size"]

    skipped = sum(
        c.get("excluded_entries_skipped", 0) for c in (counters, search_counters, venv_counters)
    )
    result: dict[str, Any] = {
        "cache": cache,
        "cache_files": len(files),
        "logical_bytes": logical,
        "estimator_freeable_bytes": freeable,
        "estimator_unresolved_paths": len(unresolved),
        "held_by_outside_link_bytes": held_bytes,
        "held_inodes": len(held),
        "held_attributed_to_scanned_venvs_bytes": attributed,
        "held_fully_explained_by_scanned_venvs_bytes": fully_explained,
        "held_unattributed_bytes": held_bytes - attributed,
        "walk_counters": dict(counters),
        "by_cache_top_dir": {k: dict(v) for k, v in sorted(by_top.items())},
        "venvs_scanned": venvs,
        "per_venv": {
            k: dict(v) for k, v in sorted(per_venv.items(), key=lambda kv: -kv[1]["bytes_linked"])
        },
        "excluded_prefixes": list(hx.EXCLUDED_PREFIXES),
        "excluded_names_anywhere": list(hx.EXCLUDED_NAMES),
        "excluded_entries_skipped": skipped,
        "elapsed_s": round(time.monotonic() - t0, 1),
    }
    # Re-validate right before the write: the walk may have taken minutes, and the write must not
    # land in an excluded project through a junction swapped in for OUT_DIR (or an ancestor).
    if hx.require_safe_root(out_dir).file_id != out_id:
        raise hx.ExcludedPathError(f"output dir {out_dir} changed during the run; refusing")
    tmp = out_dir / f"result.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(result, indent=1), encoding="utf-8")
    tmp.replace(out_dir / "result.json")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only uv cache measurement.")
    ap.add_argument("cache_dir")
    ap.add_argument("out_dir")
    ap.add_argument("--home", default=str(Path.home()), help="where venvs are searched")
    args = ap.parse_args(argv)
    result = measure(args.cache_dir, Path(args.out_dir), args.home)
    skip = ("per_venv", "venvs_scanned", "by_cache_top_dir")
    print(json.dumps({k: v for k, v in result.items() if k not in skip}, indent=1))
    print("== DONE rc=0", flush=True)
    return 0


if __name__ == "__main__":
    from hard_exclusion import require_ready

    require_ready(*sys.argv[1:])
    raise SystemExit(main())
