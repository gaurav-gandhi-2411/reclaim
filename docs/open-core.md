# Open-core boundary

Status: confirmed by the owner, 26 Dec 2026 (proposed 21 Dec 2026). Decision record: ADR-0051
(`docs/architecture/adr/0051-open-core-boundary-and-offline-licensing.md`). Roadmap: item 2e
(`docs/specs/product-roadmap.md` §4), decision D5. The core license (Apache-2.0) is settled by
ADR-0049 and is not revisited here.

**Nothing is gated today.** The beta ships with every feature unlocked (see "The beta" below). This
document says where the line will go, so the code can be arranged for it before anyone pays.

## Principles

1. **The core must be genuinely useful and safe on its own.** A person who never pays can scan,
   find what is safe to remove, clean it, and get everything back.
2. **Safety is never paywalled.** These are always Core: the deletion manifest, the vault and
   restore/undo, crash recovery, exclusions, the safety validator, the approval gate that stops an
   AI assistant deleting anything without a person's click, and safe/power mode. A paid tier may add
   capability. It may never remove or weaken a protection.
3. **Paid features add reach, not safety.** Pro and Team features are either operations on other
   drives and other systems (relocate), analysis over time (growth, forecast, digest), or
   management at scale (policy, reporting).
4. **No lock-in on the user's data.** Manifests, the vault and the index stay readable and
   restorable with the core alone, even after a Pro license lapses.
5. **The public repo never imports private code.** See "How Pro and Team plug in".

## Feature table

Inventory source (read from the code on `main`, not from memory): CLI subcommands in
`src/reclaim/cli.py` and `relocate_cli.py`; dashboard routes in `src/reclaim/api/routes.py`,
`relocate_routes.py`, `approval_routes.py`, `assistant_routes.py`; MCP tools in
`src/reclaim/mcp/server.py`.

| Feature | Surfaces | Edition | Note |
| --- | --- | --- | --- |
| Scan, index, treemap, summary | `scan`; `/api/scan*`, `/summary`, `/treemap`, `/candidates` | Core | |
| Safe one-click clean, candidate tiers, duplicate review | `apply`; `/api/apply`, `/clean/*`, `/duplicate-clusters/review` | Core | |
| Weekly auto-clean (regenerable tier only) | `auto-clean`; `/settings/autoclean` | Core | |
| Deletion manifest, vault, restore, undo, purge, crash recovery | `undo`, `purge`, `recover`; `/api/quarantine`, `/restore/*`, `/recovery/status` | Core | Safety: always Core |
| Exclusions and the safety validator | config; MCP `list_exclusions` | Core | Safety: always Core |
| Safe/power mode | `mode`; `/api/mode*` | Core | Safety: always Core |
| 80% free-space alert, notification settings | `check-disk-space`; `/settings/notifications` | Core | |
| Index maintenance and checks | `index-prune`, `reconcile`; `/health/scheduled-tasks`, `/diagnostics`, `/update-check` | Core | |
| Dashboard, first-run, license and notices pages | `serve`, `dashboard`; `/`, `/first-run*`, `/LICENSE`, `/NOTICES` | Core | |
| Relocate a folder to another drive (junction) | `relocate *`; `/api/relocate/*` | Pro | |
| Growth attribution, report and forecast | `growth snapshot/report`; `/api/growth`, `/settings/growth-alert` | Pro | Fit issue 1 |
| Cause-named growth alerts | 80% and growth alerts (ADR-0050) | Pro | |
| Weekly digest | `/api/digest`, the toast after the weekly clean (ADR-0053) | Pro | |
| AI-assistant (MCP) control | `mcp-serve`; MCP tools `scan`, `scan_status`, `list_candidates`, `preview_apply`, `plan_free_space`, `get_disk_status`, `explain_disk_usage`, `list_relocation_options`, `plan_relocation`, `request_relocation`, `relocation_status`, `delete`, `delete_status`, `delete_requests`; `/api/assistant/setup` | Pro | Fit issue 2 |
| MCP approval gate (human click before any assistant deletion) | `/api/mcp/approvals*`, `/api/mcp-channel/approvals*` | Core | Safety: always Core |
| Agent-leftovers cleanup | `agent-artifacts` (dry-run listing) | Pro | |
| Policy and reporting for teams | not built (roadmap §7) | Team | |
| Built-in AI analysis with the user's own Anthropic key | `/api/ai/*`, `/settings/anthropic-key` | Core | Fit issue 3 |
| Unused ML-model finder | MCP `find_unused_models` | Pro (with MCP) | Fit issue 2 |

MCP tool count: 16 `@mcp.tool()` registrations on `main` (VERIFIED:
`grep -c '@mcp.tool()' src/reclaim/mcp/server.py` printed 16). The row above names 14 of them;
`list_exclusions` and `find_unused_models` are the other two, covered by fit issue 2.

### Features that do not fit the default split

1. **Growth snapshot vs growth report.** The roadmap puts "growth attribution + forecast" in Pro, but
   a scheduled snapshot task is what records the history. If recording stopped at lapse, a returning
   user would have a hole in their data. *Recommendation:* recording snapshots stays Core (it is
   cheap and local); the ranked report, forecast and alerts are Pro.
2. **MCP control as a single Pro block.** The read-only tools (`get_disk_status`,
   `list_exclusions`, `scan_status`) are harmless, and the approval gate must stay Core.
   *Recommendation:* gate only `mcp-serve` as a whole at the process entry (simple, one check), keep
   the approval gate and the dashboard approval pages Core so they are never in a half-working
   state, and defer finer splits. `find_unused_models` follows MCP.
3. **AI analysis with the user's own key.** Not in the roadmap's list. It costs the project nothing
   (the user pays their own provider) and the `[ai]` extra is already optional. *Recommendation:*
   Core.
4. **`agent-artifacts` is a dry-run listing today.** The roadmap lists "agent-leftovers cleanup" as
   Pro, but only the listing exists in the CLI. *Recommendation:* Pro, and decide whether the
   listing alone stays Core when the cleanup path ships.

## How Pro and Team plug in

- Pro/Team code lives in a **separate private package** (working name `reclaim-pro`; it follows
  the product rename), not in this repository.
- The seam is a Python **entry-point group** (`reclaim.plugins`, to be named for the product).
  At startup the core asks `importlib.metadata.entry_points(group=...)` for installed plugins and
  loads each one defensively: a missing, broken or version-incompatible plugin is logged and
  skipped, and the core carries on. A plugin registers CLI subcommands, API routers and MCP tools
  through small registration hooks that the core defines.
- **The public repo never imports private code.** It only discovers it by entry point. A test will
  pin that no module in `src/` imports the private package by name.
- Entitlement is a second, separate check: a plugin asks `licensing.entitlements()` before it
  enables a feature. Core features never ask.
- The core builds, tests and runs with no plugin installed. That is the default state of this
  repository today.

This PR adds neither the plugin loader nor any gating call. It adds only the license verifier
(`src/reclaim/licensing.py`), which nothing imports yet (pinned by `tests/test_licensing.py`).

## Offline licensing

- A key is `<payload>.<signature>`, both base64url. The payload is JSON: product id, edition,
  licensee, issued date, expiry (or none), and a feature list. The signature is Ed25519 over the
  payload bytes, checked locally against a public key embedded in the code.
- No network call, no activation, no telemetry, no license server (ADR-0051).
- A key can be limited in time; one that expires on a date still works on that date. A key issued
  more than a day in the future is refused. Setting the PC's clock back does extend an expired
  key: an offline check cannot prevent that, and it is accepted.
- An unknown feature, an unknown edition, a wrong product, an expired key or a bad signature makes
  the key invalid, and the invalid result carries a reason a person can read.
- The embedded public key is a **placeholder** whose private half was discarded. The real signing
  key is generated by the owner, kept offline, and never enters this repository. A test fails if
  private key material is tracked.
- Crypto library: `cryptography`, already in `uv.lock` transitively (`mcp` -> `pyjwt[crypto]`).
  It is imported lazily. Promoting it to a direct dependency is left to the owner (ADR-0051).

## What happens to existing users

- **Everything stays unlocked in the beta, and stays unlocked for existing installs of any beta
  build until a paid edition ships.** Nobody loses a feature by updating during the beta.
- When gating starts, it applies to builds released after that point.
- **Beta testers get Pro free for one year** (owner decision, 26 Dec 2026). Each gets a key that
  expires 12 months after it is issued. Issue it when paid editions ship: the year starts then and not
  while everything is unlocked anyway. The owner issues it with
  `python scripts/issue_license.py issue --private-key <file outside the repo> --licensee <id>`.
- Whatever happens to a license, the safety features, manifests, vault and every past restore keep
  working (principle 4). A lapsed Pro key switches off Pro features only.

## The beta

`BETA_ALL_UNLOCKED = True` in `licensing.py` makes `entitlements()` return every feature,
whatever key is supplied, including none or a bad one. Nothing in the product calls it yet. The
switch is flipped only by an owner-approved change after the beta gates pass (roadmap D6 and §5),
and that change also needs the real public key, the plugin loader and a product-id update.
