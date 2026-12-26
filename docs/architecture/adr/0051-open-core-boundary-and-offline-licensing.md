# ADR-0051: Open-core boundary and offline licensing

Status: accepted (roadmap item 2e; the owner confirmed it on 26 Dec 2026, see the addendum). Scope: `docs/open-core.md`,
`src/reclaim/licensing.py`, `tests/test_licensing.py`.

## Context

- The roadmap (D5) makes the product open core: the free core stays open source, Pro and Team
  features are closed and paid. ADR-0049 licenses the core Apache-2.0.
- Paid essentials (code signing, payment provider) are approved only after the beta passes its
  gates (D6). Until then no paid service of any kind, and every feature is unlocked.
- The project has no server, no accounts and no telemetry, and says so in its privacy statement.
  A licensing scheme must not change that.
- `uv.lock` already contains `cryptography` 50.0.0, pulled in transitively by `mcp` via
  `pyjwt[crypto]`. `pynacl` is not present. It is not a direct dependency in `pyproject.toml`.

## Decision

1. **The boundary** is documented feature by feature in `docs/open-core.md`. Core: scan, safe
   one-click, weekly auto-clean, the deletion manifest, vault/restore, the 80% alert, and every
   safety mechanism (manifest, vault, exclusions, validator, the assistant approval gate, safe/power
   mode). Pro: relocate, growth report/forecast, cause alerts, weekly digest, AI-assistant (MCP)
   control, agent-leftovers cleanup. Team: policy and reporting. Four features that do not fit
   cleanly are flagged there with recommendations.
2. **Safety is never paywalled.** A lapsed or absent license never reduces what a user can restore
   or protect.
3. **Pro/Team code lives outside this repository**, in a private package that the core discovers
   through a Python entry-point group. The public repo never imports it, and builds and runs
   without it. The loader is not part of this change.
4. **Licensing is offline.** A key is a base64url payload plus an Ed25519 signature, verified
   locally against an embedded public key. No activation, no license server, no network call, no
   telemetry.
5. **The scaffold is inert.** `src/reclaim/licensing.py` provides `verify_license()` and
   `entitlements()`. `BETA_ALL_UNLOCKED = True` makes `entitlements()` return every feature
   whatever the key. No existing module imports it, and a test pins that.
6. **Crypto library: `cryptography`, imported lazily**, because it is already in `uv.lock`. A
   missing library makes every key invalid (fail closed) and the core still runs. Making it a
   direct dependency (a `pyproject.toml` and lock change) is deferred to the owner. The embedded
   public key is a placeholder with a discarded private half. A test fails if a private key is
   tracked.

## Consequences

- Nothing changes for any user in this release: no feature is gated and no code path calls the
  verifier.
- A key can be shared. Offline verification cannot stop that, and this ADR accepts it: the target
  buyers are individual developers and small teams, and the cost of piracy defenses (accounts,
  servers, tracking) is higher than the loss, and conflicts with the product's privacy stance.
  Team/IT sales are handled by contract, not by software.
- A key cannot be revoked. Keys carry an expiry, so the mitigation is short-lived keys for paid
  tiers.
- Before gating starts, the owner must: generate and safeguard the real signing key and replace the
  placeholder public key; decide the direct dependency on `cryptography`; update the product id to
  the renamed product; build the plugin loader; and set the grandfathering terms.
- If `cryptography` were ever dropped from the dependency tree, verification would fail closed
  (every key invalid) rather than open, so the dependency must be promoted before gating ships.

## Alternatives

- **No licensing at all** (trust, donations, or a separate paid build). Simplest, and it keeps the
  code smallest. Rejected for Pro/Team: with no key there is nothing to distinguish a paying
  customer, and a separate build forks the release process. The scaffold is small and inert, so
  the option stays open at low cost.
- **Online activation** (the app calls home to validate a key). Gives revocation and seat counts,
  but needs a server to run and secure, adds a failure mode to a disk-cleaning tool, and breaks the
  no-network, no-telemetry posture. Rejected.
- **A license server with accounts.** The same costs as above plus personal data to protect (GDPR
  exposure) and a payment-provider integration, which D6 forbids before the beta passes. Rejected
  for now; revisit if Team/IT demand centrally managed seats.
- **Hand-rolled or RSA signatures, or a new dependency (`pynacl`).** Hand-rolled crypto is out of
  the question. A new direct dependency was not needed because `cryptography` is already locked.

## Addendum (26 Dec 2026, owner decisions and review)

- **The Core/Pro split is confirmed as proposed** in `docs/open-core.md`.
- **Beta testers get Pro free for one year.** `scripts/issue_license.py issue` makes such a key by
  default (Pro, 12 months). It is an owner-only tool, is not part of the product, refuses a private key
  stored inside the repository, and checks each key with the product's own verifier.
- **The verifier is stricter.** It rejects input that is not text, characters outside the base64
  alphabet, a deeply nested payload, an expiry before the issue date, and a key issued more than a day in
  the future. Before, the first and third raised an error and the second was ignored.
- **Known limit:** setting the PC's clock back revives an expired key. An offline check cannot prevent it.
- Still open for the owner: making `cryptography` a direct dependency, and creating the real signing
  key, both before anything is gated.
