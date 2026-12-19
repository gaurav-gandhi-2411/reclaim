# Licensing analysis for the open-core split (roadmap Phase 2e)

Status: analysis and recommendation, 20 Dec 2026. **GG decides the core license.** Nothing has been relicensed.
Evidence was read from `origin/main` at `6e7700d` and from the GitHub API on 20 Dec 2026. Counts are as of that SHA and drift as work lands; the conclusions do not depend on them. Every finding below is tagged VERIFIED or BELIEVED.

## 1. Current license

- **`LICENSE` is the standard MIT text** ("Copyright (c) 2026 Gaurav Gandhi"). An "ADDITIONAL NOTICE — DATA-DELETION SOFTWARE" follows it in the same file: a warranty and liability disclaimer that says it governs where it conflicts with MIT on warranty. VERIFIED (`git show origin/main:LICENSE`, 53 lines).
- **GitHub reports the license as `NOASSERTION`, not `MIT`.** VERIFIED (`gh api repos/gaurav-gandhi-2411/reclaim` → `license: NOASSERTION`). The appended notice is what makes the file unrecognisable to GitHub's license detector (licensee); that cause is BELIEVED, not tested. Effect: the repo page, package indexes and license scanners don't show a known license, which is a real adoption cost for an open core.
- **`pyproject.toml` declares no `license` field or license classifier.** VERIFIED (the grep for `^license` and `License ::` found nothing). Package metadata therefore carries no license either.
- **Third-party packages and weights are permissive, with one runtime-exception library.** VERIFIED from `NOTICES.md`, which was itself verified against installed package metadata (`importlib.metadata`).
  - Core dependencies are MIT, BSD-3-Clause, MIT-or-Apache, or CC0-or-Apache.
  - The `[ai]` extra packages are MIT, BSD and Apache-2.0.
  - The bundled CLIP ONNX weights are Apache-2.0.
  - No package dependency is GPL or AGPL.
  - **One exception:** scipy's Windows wheel (`[ai]` extra only, not in the standard installer) bundles `libgfortran`. It is GPL-3.0-or-later WITH the GCC Runtime Library Exception 3.1 (`NOTICES.md` lines 77–85).

  That exception exists so that programs linking the GCC runtime are not bound by the GPL. So, BELIEVED (licensing reasoning, not legal advice): no dependency forces a license choice on the core, and a closed Pro package can depend on all of them. A Pro build that ships the `[ai]` extra must carry scipy's notices (`NOTICES.md` already lists them).

## 2. Contributors: can the core be relicensed?

- **Commit authors: one person.** VERIFIED.
  - **On `main` (6e7700d):** all 899 commits are authored by GG (`git log origin/main --format='%an <%ae>'`, grouped). There are two addresses: the former personal address (891) and, since 19 Dec, the GitHub noreply address (8).
  - **Across every ref:** the same holds. Two commits on side branches carry the author name `gaurav-gandhi-2411`, which is GG's GitHub login, with the same noreply address.
  - 249 commits on `main` have `GitHub <noreply@github.com>` as committer. These are web-UI merges and squashes of GG's own PRs; the author is still GG.
  - The only `Co-authored-by` trailers (2) name GG's own noreply address.
- **GitHub contributors API: one contributor,** `gaurav-gandhi-2411`. VERIFIED.
- **PR authors: every PR in the repo (all states) was opened by `gaurav-gandhi-2411`.** VERIFIED (`gh pr list --state all --limit 1000`). No outside PR was ever merged.
- **Forks: 0.** VERIFIED.
- **AI-assisted code.** Commits written with Claude Code are authored and committed by GG. Under Anthropic's terms the output belongs to the user. BELIEVED: this is legal reasoning, not legal advice. The copyright status of AI-generated code is unsettled in some jurisdictions, and nobody else holds a claim to it.

**Conclusion: GG is the sole copyright holder of record and can relicense the core, or split it into open and closed parts, without anyone's consent.** VERIFIED, as far as the repository can show.

One caveat that applies to every option (BELIEVED, standard licensing practice): code already published under MIT stays available under MIT to anyone who has a copy. Relicensing affects future versions only.

## 3. Recommended core license: Apache-2.0

| | MIT (current) | Apache-2.0 | AGPL-3.0 / BSL-style |
|---|---|---|---|
| Permissive, familiar to developers | yes | yes | no (deters companies; BSL is not OSI-approved) |
| Explicit patent grant and patent-retaliation clause | no | yes | AGPL yes |
| Says the license grants no trademark rights | no | yes (§6) | no |
| NOTICE-file mechanism for attribution and disclaimers | no | yes | no |
| Fits Team/IT buyers' legal review (D1, D2) | yes | yes, often preferred | AGPL is often banned |
| Stops a competitor from reselling the core | no | no | yes |

**Recommendation: Apache-2.0 for the core.** Reasons:

1. **The rename (D4) makes trademark the moat, not the code.** Apache-2.0 §6 says plainly that the license grants no trademark rights. Forks may use the code but not the new name. MIT is silent on this.
2. **Patent grant.** Team/IT buyers (D1 and Phase 5) are used to Apache-2.0 and often prefer it for the explicit patent grant.
3. **The deletion disclaimer has a proper home.** Apache-2.0's `NOTICE` file carries it, and Apache-2.0 §7–8 already disclaim warranty and liability. `LICENSE` can then be the verbatim license text, which fixes the `NOASSERTION` detection.
4. **Copyleft or source-available would undercut D5.** The goal is adoption of the free core, and the value that is held back lives in the closed Pro/Team code. Protecting the core with AGPL or BSL deters exactly the developer and company users D1 targets.

MIT would also be acceptable. In that case, move the data-deletion notice out of `LICENSE` into `DISCLAIMER.md` and keep `LICENSE` byte-identical to the standard MIT text.

## 4. What the switch would take (after GG decides; not done)

1. **Release the new license with the first release under the new name.** No 1.4.0 has been published (D4), so that release is the natural cut.
2. **Replace `LICENSE` with the verbatim Apache-2.0 text.** Move the data-deletion notice into `NOTICE`, and reference it from the README, the installer's license page and the first-run notice.
3. **Add license metadata to `pyproject.toml`.** Set `license = "Apache-2.0"` and `license-files = ["LICENSE", "NOTICE"]`.
4. **Confirm GitHub detects it.** After merge, check that `gh api repos/... --jq .license.spdx_id` returns `Apache-2.0`.
5. **Keep Pro/Team code out of the public repo** (Phase 2e): a private repo or package under a proprietary EULA. The public core must build and run without it, which needs a CI job that builds the core with the Pro package absent.
6. **Optional, for future outside contributions:** a DCO sign-off or a CLA. With a sole author today, this is only needed once outside PRs are accepted. A CLA (or contributor copyright assignment) keeps the open-core relicensing option open later; a DCO alone does not grant relicensing rights.

## 5. Mapping the proposed boundary to today's modules (first pass, for the Phase 2e design)

The tiers are the ones proposed in the roadmap. Module names are from `src/reclaim/` on `1aa2e51`. The mapping is BELIEVED, not yet checked against imports.

- **Core (OSS):** `scanner`, `index*`, `detectors`, `regenerable`, `executor`, `safety*`, `preflight`, `recovery`, `deletion_manifest`, `autoclean_*`, `notifications` (80% alert), `config`, `mode`, `first_run`, `drives`, `fsverify`, `linkinfo`, `dirlist`, `freshstat`, `procscan`, `elevation`, `app_paths`, `task_health`, `purge`, `reconciliation`, the core dashboard `api/`.
- **Pro:** `relocate*`, `growth`, `growth_alerts`, `growth_schedule` (attribution, forecast and cause alerts), the weekly digest (not built yet), `mcp/` and `assistant_setup` (AI-assistant control), `agent_artifacts` (agent leftovers), and probably `ai/`, `dedup`, `approvals`.
- **Open questions for the design:**
  - `cli.py` and `api/` import from both sides today, so they need a plug-in seam (entry points) before the split.
  - `growth_schedule` produces the snapshots that the core's own disk check may want.
