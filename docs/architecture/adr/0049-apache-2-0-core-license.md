# ADR-0049: The core is licensed Apache-2.0

Status: accepted (owner decision, 20 Dec 2026). Scope: `LICENSE`, `NOTICE`, `pyproject.toml`
metadata, the installer (`packaging/reclaim.iss`) and the dashboard's `/LICENSE` route.

## Context

The roadmap (`docs/specs/product-roadmap.md`, D5) makes the product open core: the core stays
public and Pro/Team features are paid. `docs/specs/licensing-analysis.md` (#273) found:

- `LICENSE` was the MIT text with an appended "ADDITIONAL NOTICE — DATA-DELETION SOFTWARE".
  GitHub reported the license as `NOASSERTION`, so the repo page, package indexes and license
  scanners showed no known license.
- Every commit on `main` is the owner's, so the relicensing needs no one else's consent.
- No dependency forces a license on the core. The one copyleft-family component, `libgfortran`
  in scipy's wheel (the `[ai]` extra only), carries the GCC Runtime Library Exception.

The owner chose Apache-2.0 for the core on 20 Dec 2026, as the analysis recommended.

## Decision

1. `LICENSE` is the verbatim Apache-2.0 text, byte-identical to
   https://www.apache.org/licenses/LICENSE-2.0.txt (SHA-256 `cfc7749b…3d30`, pinned by
   `tests/test_license_files.py`).
2. `NOTICE` carries the copyright line and the data-deletion notice that used to sit inside
   `LICENSE`. The notice is unchanged except for two edits:
   - it says "this software" instead of the product name, because the product is being renamed
     (D4);
   - its closing clause now says it adds to Apache-2.0 §7–8. The old clause said it "governs"
     over the MIT text. Apache-2.0 §4(d) makes `NOTICE` informational: it cannot modify the
     license. The warranty disclaimer and liability limit come from §7–8 themselves.
3. `pyproject.toml` declares `license = "Apache-2.0"` and `license-files = ["LICENSE", "NOTICE"]`
   (PEP 639).
4. The installer shows `NOTICE` before the license page (`InfoBeforeFile`), so the backup warning
   is still read before install. It also copies `LICENSE` and `NOTICE` into `{app}`.
   - Before this, no installer copied `LICENSE`, so the first-run "License & no-warranty terms"
     link (`/LICENSE`) had nothing to serve on installed builds. The file was confirmed absent
     from the build 17 install folder on 20 Dec 2026.
5. `/LICENSE` serves `NOTICE` first and then `LICENSE`, so the link's "no-warranty terms" are what
   the reader sees first. It serves `LICENSE` alone when there is no `NOTICE`.
6. No per-file license headers. Apache-2.0 does not require them, and the analysis found no reason
   to add them.
7. **Pro and Team code will live outside this repository**, in a private repo or package under its
   own terms. Everything in this public repository is Apache-2.0. The public core must build and
   run without the Pro package; the Phase 2e boundary document defines the seam.

## Consequences

- GitHub should now detect `Apache-2.0`. That can only be checked after merge, with
  `gh api repos/gaurav-gandhi-2411/reclaim --jq .license.spdx_id`.
- Apache-2.0 §6 grants no trademark rights. Forks may use the code, not the new name, which makes
  the name, not the code, the moat (D4).
- Team/IT buyers get the explicit patent grant (§3).
- **Not yet in effect for any shipped build.** Build 17 (1.4.0, never published) was built with the
  MIT `LICENSE`. The first build cut after this ADR carries Apache-2.0. The analysis recommends that
  the first public release under the new name be that cut.
- **Outside contributions:** none are accepted today. Before the first outside PR is merged, adopt
  a CLA or contributor assignment. A DCO alone would not keep the open-core relicensing option
  (analysis §4.6).

## Alternatives

- **MIT, cleaned up** (the disclaimer moved out of `LICENSE`). Acceptable per the analysis, but it
  has no patent grant, says nothing on trademarks, and has no `NOTICE` mechanism.
- **AGPL-3.0 or a source-available license (BSL-style).** These would deter the Team/IT buyers D1
  and Phase 5 target. A source-available license is also not open source, which works against
  the open-core positioning.
