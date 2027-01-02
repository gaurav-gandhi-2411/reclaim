import { renderTreemap } from "./treemap.js";
import { categoryColorVar } from "./categories.js";

const THEME_KEY = "reclaim-theme";

// --- Theme toggle -----------------------------------------------------------------------------

function initTheme() {
  const stored = localStorage.getItem(THEME_KEY);
  if (stored === "light" || stored === "dark") {
    document.documentElement.setAttribute("data-theme", stored);
  }
  updateThemeButtonLabel();
}

function toggleTheme() {
  const prefersDark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
  const current =
    document.documentElement.getAttribute("data-theme") ?? (prefersDark ? "dark" : "light");
  const next = current === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem(THEME_KEY, next);
  updateThemeButtonLabel();
}

function updateThemeButtonLabel() {
  const btn = document.getElementById("theme-toggle");
  if (!btn) return;
  const prefersDark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
  const current =
    document.documentElement.getAttribute("data-theme") ?? (prefersDark ? "dark" : "light");
  btn.textContent = current === "dark" ? "Switch to light" : "Switch to dark";
}

// --- SIMPLE / ADVANCED dashboard mode toggle (feat/simple-advanced-mode) ------------------------
//
// Mirrors initTheme/toggleTheme/updateThemeButtonLabel above exactly: a data-* attribute on
// <html>, persisted in localStorage, with a single header button whose label names the OTHER
// mode (matching "Switch to light/dark"'s own convention). Unlike theme (which has a CSS-only
// prefers-color-scheme default), dashboard mode has no analogous user-agent signal to fall back
// on, so index.html's <html data-mode="simple"> hardcodes the default directly in markup --
// this only ever overrides it from a stored "advanced" preference, never the reverse, so first
// run is never a flash of the wrong UI.

const DASHBOARD_MODE_KEY = "reclaim-dashboard-mode";

function initDashboardMode() {
  const stored = localStorage.getItem(DASHBOARD_MODE_KEY);
  if (stored === "advanced") {
    document.documentElement.setAttribute("data-mode", "advanced");
  }
  updateDashboardModeButtonLabel();
}

function toggleDashboardMode() {
  const current = document.documentElement.getAttribute("data-mode") === "advanced"
    ? "advanced"
    : "simple";
  const next = current === "advanced" ? "simple" : "advanced";
  document.documentElement.setAttribute("data-mode", next);
  localStorage.setItem(DASHBOARD_MODE_KEY, next);
  updateDashboardModeButtonLabel();
}

function updateDashboardModeButtonLabel() {
  const btn = document.getElementById("dashboard-mode-toggle");
  if (!btn) return;
  const current = document.documentElement.getAttribute("data-mode") === "advanced"
    ? "advanced"
    : "simple";
  btn.textContent = current === "advanced" ? "Switch to Simple" : "Switch to Advanced";
}

// --- Fetch helper -------------------------------------------------------------------------------

// Read once at module load from the <meta> tag reclaim.api.app's index() route renders — a
// cross-origin page can't read this tag (same-origin policy), so it can't forge the header
// reclaim.api.security requires on every mutating request either. See CSRF_HEADER_NAME there.
const CSRF_HEADER_NAME = "X-Reclaim-CSRF-Token";
const CSRF_TOKEN = document.querySelector('meta[name="reclaim-csrf-token"]')?.content ?? "";

// The app's name and its terminal command, as the server knows them (reclaim.branding). Texts take
// them from here and never spell them out.
const APP_NAME = document.querySelector('meta[name="app-name"]')?.content || "this app";
const APP_COMMAND = document.querySelector('meta[name="app-command"]')?.content || "";

class ApiError extends Error {
  constructor(message, status, body = null) {
    super(message);
    this.status = status;
    this.code = body?.code ?? null; // e.g. "candidates_not_warm"
    this.staleReason = body?.stale_reason ?? null;
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: {
      "Content-Type": "application/json",
      [CSRF_HEADER_NAME]: CSRF_TOKEN,
      ...(options.headers ?? {}),
    },
    ...options,
  });
  const isJson = response.headers.get("content-type")?.includes("application/json");
  const body = isJson ? await response.json() : null;
  if (!response.ok) {
    const detail = body?.detail ?? response.statusText;
    throw new ApiError(
      typeof detail === "string" ? detail : JSON.stringify(detail),
      response.status,
      body
    );
  }
  return body;
}

// --- Batch progress / time estimate (fix/apply-progress-feedback) -------------------------------
//
// ADR-0026's measured ~9x per-item fsync cost turns a large apply/restore into a multi-minute
// operation. `MEASURED_MS_PER_ITEM_WITH_FSYNC` mirrors `executor.py`'s own real, measured
// constant for THIS locally-derived estimate (same "mirror the server's real numbers" convention
// `formatFromBytes` above already follows for `format_bytes`) -- never a guessed number.

const MEASURED_MS_PER_ITEM_WITH_FSYNC = 8.088; // see docs/architecture/adr/0026-crash-safe-two-phase-manifest.md
const LARGE_BATCH_WARNING_SECONDS = 10.0;
const BATCH_POLL_INTERVAL_MS = 1000;

function estimateBatchSeconds(itemCount) {
  return (itemCount * MEASURED_MS_PER_ITEM_WITH_FSYNC) / 1000;
}

function batchWarningLine(itemCount) {
  const seconds = estimateBatchSeconds(itemCount);
  if (seconds < LARGE_BATCH_WARNING_SECONDS) return null;
  const minutes = seconds / 60;
  const timePhrase =
    minutes < 1 ? `${Math.ceil(seconds)} second(s)` : `${minutes.toFixed(1)} minute(s)`;
  return (
    `This will process ${itemCount.toLocaleString()} item(s) and may take approximately ` +
    `${timePhrase} (measured ~8ms/item durability cost). It's safe to close this tab or stop ` +
    `the server at any point during this — nothing is lost; run "${APP_COMMAND} recover" from a ` +
    "terminal afterward if needed."
  );
}

// Renders the apply/restore loading state WHILE a background task is running (house rule 15a:
// this component's own "loading" state) -- the surrounding view's existing renderState() covers
// the error state on failure, and there is no empty state here (it only ever shows mid-run).
function renderBatchProgress(container, status) {
  container.innerHTML = "";
  const panel = document.createElement("div");
  panel.className = "rc-progress";
  panel.setAttribute("role", "status");
  panel.setAttribute("aria-live", "polite");

  const total = status.items_total ?? 0;
  const processed = status.items_processed ?? 0;
  const pct = total > 0 ? Math.min(100, Math.round((processed / total) * 100)) : 0;

  const track = document.createElement("div");
  track.className = "rc-progress-track";
  const fill = document.createElement("div");
  fill.className = "rc-progress-fill";
  fill.style.width = `${pct}%`;
  track.appendChild(fill);
  panel.appendChild(track);

  const label = document.createElement("p");
  label.className = "rc-progress-label";
  label.textContent =
    total > 0
      ? `${processed.toLocaleString()} / ${total.toLocaleString()} item(s) processed` +
        (status.current_category ? ` — current category: ${status.current_category}` : "")
      : "Starting…";
  panel.appendChild(label);

  const safety = document.createElement("p");
  safety.className = "rc-progress-safety-note";
  safety.textContent =
    "It's safe to close this tab or stop the server at any point — nothing is lost; run " +
    `"${APP_COMMAND} recover" from a terminal afterward if needed.`;
  panel.appendChild(safety);

  container.appendChild(panel);
}

// Polls an ApplyStatusOut/RestoreStatusOut-shaped endpoint until it leaves "running", rendering
// live progress via renderBatchProgress on every tick -- generalizes the scan bar's own
// refreshScanStatus/pollScanStatus poll-and-render loop for apply/restore's two status objects.
async function pollUntilDone(statusPath, resultEl) {
  for (;;) {
    const status = await api(statusPath);
    if (status.status !== "running") return status;
    renderBatchProgress(resultEl, status);
    await new Promise((resolve) => setTimeout(resolve, BATCH_POLL_INTERVAL_MS));
  }
}

// --- Generic loading / empty / error state panel ------------------------------------------------

function renderState(container, kind, { title, message, actionLabel, onAction } = {}) {
  container.innerHTML = "";
  const panel = document.createElement("div");
  panel.className = "rc-state-panel";
  panel.dataset.kind = kind;
  panel.setAttribute("role", kind === "error" ? "alert" : "status");

  if (kind === "loading") {
    // v3: skeleton bars instead of a spinner -- shape-carrying, not just "something is
    // happening" (see styles.css's .rc-skeleton-group comment). aria-hidden because the
    // panel's own role="status" + the title text below already carries the accessible meaning;
    // the bars are decoration, not additional information.
    const skeleton = document.createElement("div");
    skeleton.className = "rc-skeleton-group";
    skeleton.setAttribute("aria-hidden", "true");
    for (const width of ["92%", "76%", "58%"]) {
      const bar = document.createElement("div");
      bar.className = "rc-skeleton-bar";
      bar.style.width = width;
      skeleton.appendChild(bar);
    }
    panel.appendChild(skeleton);
  }

  const strong = document.createElement("strong");
  strong.textContent = title;
  panel.appendChild(strong);

  if (message) {
    const p = document.createElement("p");
    p.textContent = message;
    p.style.margin = "0";
    panel.appendChild(p);
  }

  if (actionLabel && onAction) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "rc-btn rc-btn-primary";
    btn.textContent = actionLabel;
    btn.addEventListener("click", onAction);
    panel.appendChild(btn);
  }

  container.appendChild(panel);
}

// --- Tabs --------------------------------------------------------------------------------------

const VIEW_LOADERS = {
  overview: loadOverview,
  treemap: loadTreemapView,
  review: loadReviewQueue,
  "ai-suggestions": loadAISuggestions,
  quarantine: loadQuarantineView,
  relocate: loadRelocateView,
  settings: loadSettingsView,
};

function initTabs() {
  const tabs = document.querySelectorAll(".rc-tab");
  for (const tab of tabs) {
    tab.addEventListener("click", () => activateTab(tab.dataset.view));
  }
}

function activateTab(viewName) {
  for (const tab of document.querySelectorAll(".rc-tab")) {
    tab.setAttribute("aria-selected", String(tab.dataset.view === viewName));
  }
  for (const section of document.querySelectorAll(".rc-view")) {
    section.dataset.active = String(section.id === `view-${viewName}`);
  }
  VIEW_LOADERS[viewName]?.();
}

// --- Scan bar ------------------------------------------------------------------------------------

let pollHandle = null;

async function loadQuickRoots() {
  // Server-resolved default scan-root suggestions (Downloads, home folder) for non-technical
  // users who can't be expected to type a path — the free-text input right below stays
  // available regardless. Non-fatal on failure: same "fail open, advanced path always works"
  // posture as loadModeStatus below.
  const container = document.getElementById("quick-roots");
  const list = document.getElementById("quick-roots-list");
  try {
    const data = await api("/api/scan/suggested-roots");
    if (!data.roots || data.roots.length === 0) {
      container.hidden = true;
      return;
    }
    list.innerHTML = "";
    for (const root of data.roots) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "rc-btn rc-btn-secondary rc-quick-root-btn";
      btn.textContent = root.label;
      btn.dataset.path = root.path;
      btn.addEventListener("click", () => {
        document.getElementById("scan-path").value = root.path;
        document.getElementById("scan-form").requestSubmit();
      });
      list.appendChild(btn);
    }
    container.hidden = false;
  } catch {
    container.hidden = true;
  }
}

// Target-confirmation dialog: an incident during development found a quick-scan shortcut could
// resolve to a real, unintended path (the OS's actual home directory, not a test/demo path) with
// no visible pause before the scan started. Every manual-path scan -- typed or a "Downloads"/
// "Home folder" quick-root shortcut -- now routes through this dialog, which shows the exact
// resolved path prominently before `startManualScan` ever fires. See PLAN.md for the incident
// this closes.
let pendingScanPath = null;

function openScanConfirmDialog(path) {
  pendingScanPath = path;
  document.getElementById("scan-confirm-path").textContent = path;
  document.getElementById("scan-confirm-dialog").hidden = false;
}

function closeScanConfirmDialog() {
  document.getElementById("scan-confirm-dialog").hidden = true;
  pendingScanPath = null;
}

async function startManualScan(path) {
  const statusEl = document.getElementById("scan-status");
  const submitBtn = document.querySelector("#scan-form button[type=submit]");
  submitBtn.disabled = true;
  statusEl.dataset.tone = "";
  statusEl.textContent = "Starting scan…";
  try {
    // AO1 (2026-08-23 audit): minted unconditionally, right at this confirmed click -- the
    // server only requires/consumes it when `path` actually resolves outside home, but this
    // function has no reliable way to know that in advance (short-name aliases, symlinks,
    // relative segments -- exactly what the server's own resolve()-based check exists to get
    // right), so it's simplest and safest to always mint one rather than guess client-side.
    const { token } = await api("/api/scan/full-drive/confirm-intent", { method: "POST" });
    await api("/api/scan", { method: "POST", body: JSON.stringify({ path, token }) });
    // refreshScanStatus (not pollScanStatus) — it's the one that arms the repeating
    // setInterval when it observes "running"; pollScanStatus alone only ever checks once,
    // so a scan caught mid-flight here would otherwise freeze the UI on "Scanning…" forever.
    refreshScanStatus();
  } catch (err) {
    statusEl.dataset.tone = "error";
    statusEl.textContent = `Scan failed to start: ${err.message}`;
    submitBtn.disabled = false;
  }
}

// Scan cancellation: POST /api/scan/cancel is a safe no-op when nothing is running (see the
// route's own docstring), so this never needs to guard against double-clicking or a stale
// button state -- the button is disabled immediately either way to avoid a confusing double
// request while the first one is in flight.
async function cancelScan() {
  const cancelBtn = document.getElementById("scan-cancel-btn");
  cancelBtn.disabled = true;
  try {
    await api("/api/scan/cancel", { method: "POST" });
  } catch {
    // Best-effort: the next status poll (1.5s cadence, already running) reflects reality
    // regardless of whether this particular request succeeded.
  } finally {
    cancelBtn.disabled = false;
  }
}

function initScanBar() {
  const form = document.getElementById("scan-form");
  loadQuickRoots();
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const input = document.getElementById("scan-path");
    const path = input.value.trim();
    if (!path) return;
    openScanConfirmDialog(path);
  });
  document
    .getElementById("scan-confirm-cancel")
    .addEventListener("click", closeScanConfirmDialog);
  document.getElementById("scan-confirm-go").addEventListener("click", () => {
    const path = pendingScanPath;
    closeScanConfirmDialog();
    if (path) startManualScan(path);
  });
  document.getElementById("scan-cancel-btn").addEventListener("click", cancelScan);
  refreshScanStatus();
}

async function refreshScanStatus() {
  const statusEl = document.getElementById("scan-status");
  const submitBtn = document.querySelector("#scan-form button[type=submit]");
  const cancelBtn = document.getElementById("scan-cancel-btn");
  try {
    const status = await api("/api/scan/status");
    renderScanStatus(status);
    if (status.status === "running") {
      submitBtn.disabled = true;
      cancelBtn.hidden = false;
      if (!pollHandle) pollHandle = setInterval(pollScanStatus, 1500);
    } else {
      submitBtn.disabled = false;
      cancelBtn.hidden = true;
    }
  } catch (err) {
    statusEl.dataset.tone = "error";
    statusEl.textContent = `Could not reach the ${APP_NAME} server: ${err.message}`;
  }
}

function renderScanStatus(status) {
  const statusEl = document.getElementById("scan-status");
  if (status.status === "idle") {
    statusEl.dataset.tone = "";
    statusEl.textContent = "No scan yet — enter a path and click Scan to begin.";
  } else if (status.status === "running") {
    statusEl.dataset.tone = "";
    statusEl.textContent = `Scanning ${status.root}…`;
  } else if (status.status === "completed") {
    statusEl.dataset.tone = "success";
    statusEl.textContent =
      `Scan of ${status.root} complete: ${status.entries_total} entries ` +
      `(${status.files_written} written, ${status.files_unchanged} unchanged, ` +
      `${status.files_pruned} pruned) in ${status.elapsed_seconds?.toFixed(2)}s.` +
      (status.skipped_unreadable_count
        ? ` ${status.skipped_unreadable_count} path(s) skipped (unreadable).`
        : "");
  } else if (status.status === "cancelled") {
    // Scan cancellation: a user-requested stop, not an error -- "warning" tone (same one
    // renderSkippedUnreadableNote already uses for a non-fatal caveat), never "error". Reports
    // whatever was genuinely indexed before the stop, honestly labeled as partial.
    statusEl.dataset.tone = "warning";
    statusEl.textContent =
      `Scan cancelled — ${status.entries_total ?? 0} entries indexed so far ` +
      `(${status.files_written ?? 0} written, ${status.files_unchanged ?? 0} unchanged) ` +
      `before it was stopped.` +
      (status.error ? ` ${status.error}` : ""); // set when it was not the user who stopped it
  } else if (status.status === "failed") {
    statusEl.dataset.tone = "error";
    statusEl.textContent = `Scan of ${status.root} failed: ${status.error}`;
  }
}

async function pollScanStatus() {
  const status = await api("/api/scan/status").catch(() => null);
  if (!status) return;
  renderScanStatus(status);
  const submitBtn = document.querySelector("#scan-form button[type=submit]");
  const cancelBtn = document.getElementById("scan-cancel-btn");
  if (status.status !== "running") {
    clearInterval(pollHandle);
    pollHandle = null;
    submitBtn.disabled = false;
    cancelBtn.hidden = true;
    const activeView = document.querySelector('.rc-tab[aria-selected="true"]')?.dataset.view;
    if (activeView) VIEW_LOADERS[activeView]?.();
  }
}

// --- Overview: summary stats + category cards -----------------------------------------------------
//
// AE3 (P0 finding, this session): `/api/summary` draws from a shared candidate cache
// (`_all_candidates`) that, on a large persisted index (real-observed: 82.1 GB / 13,998
// candidates), can take several MINUTES to compute on a cold cache -- previously nothing here
// distinguished that from a hang: the Overview tab just sat on "Loading summary…" indefinitely
// while the server process itself went "Not Responding". `ensureCandidatesWarm` below checks
// readiness first and, on a cold cache, triggers a background warm-up (`POST /api/candidates/
// warm`) and polls it with a real elapsed-time message instead of blocking silently. Deliberately
// NOT a percentage progress bar -- the underlying detector/dedup pass has no cheap way to report
// fine-grained progress within this fix's scope (the fix is "stop blocking silently", not "make
// the algorithm itself instrumented or faster"). EVERY view that reads the candidate cache goes
// through `readCandidateCache` below (Overview, Quick Clean, treemap, review queue, SIMPLE-mode
// results), and the server itself now answers a cold/stale read with a typed 409 instead of
// blocking (fix/warm-check-all-views), so no screen can show data from before a mode switch or
// category toggle.

const CANDIDATES_WARM_POLL_INTERVAL_MS = 1500;

// The server recomputes the cache key on every warm-status read (scan / mode / config / scope),
// so "ready" is trustworthy and anything else -- "idle", "failed", or "stale" (a mode switch,
// category toggle, new scan or scope change since the last warm-up) -- re-starts the warm job
// exactly once here (then polls it); never a loop, never a silent slow call on a "ready" that
// quietly went cold.
const STALE_REASON_TEXT = {
  mode: "You switched modes",
  config: "Your settings changed",
  scan: "A new scan finished",
  scope: "The scan scope changed",
};

async function ensureCandidatesWarm(stateEl) {
  let status = await api("/api/candidates/warm-status");
  if (status.status === "ready") return;
  const staleCause = status.status === "stale" ? STALE_REASON_TEXT[status.stale_reason] : null;
  if (status.status !== "computing") {
    status = await api("/api/candidates/warm", { method: "POST" });
  }
  while (status.status === "computing") {
    const elapsed = status.elapsed_seconds != null ? Math.round(status.elapsed_seconds) : 0;
    renderState(stateEl, "loading", {
      title: "Indexing your files…",
      message: staleCause
        ? `${staleCause} — refreshing the file index (${elapsed}s so far). ` +
          "The page is not stuck; this runs in the background."
        : `This can take a few minutes the first time after a large scan — ${elapsed}s so far. ` +
          "The page is not stuck; this runs in the background.",
    });
    await new Promise((resolve) => setTimeout(resolve, CANDIDATES_WARM_POLL_INTERVAL_MS));
    status = await api("/api/candidates/warm-status");
  }
  if (status.status === "failed") {
    throw new ApiError(status.error ?? "candidates warm-up failed", 500);
  }
}

// The single entry point every candidate-cache view uses: warm check first (one re-warm per
// stale detection, with the loading state + inert stale cause in `stateEl`), then the read. If
// the cache went stale in the gap between the check and the read, the server answers 409
// `candidates_not_warm` (and has already started the warm-up): wait for it and read ONCE more --
// bounded, never a loop; a second 409 surfaces as the view's normal error state.
async function readCandidateCache(stateEl, path) {
  await ensureCandidatesWarm(stateEl);
  try {
    return await api(path);
  } catch (err) {
    if (err.code !== "candidates_not_warm") throw err;
    await ensureCandidatesWarm(stateEl);
    return await api(path);
  }
}

async function loadOverview() {
  loadGrowthPanel(); // reads the growth store, not the scan: independent of everything below
  loadDigestPanel(); // same: the clean audit log and the growth store only
  loadAlertsPanel();
  const stateEl = document.getElementById("overview-state");
  const contentEl = document.getElementById("overview-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading summary…" });

  try {
    const summary = await readCandidateCache(stateEl, "/api/summary");
    if (!summary.has_scan) {
      renderState(stateEl, "empty", {
        title: "No scan yet",
        message: "Run a scan from the bar above to see reclaimable space here.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    renderSummaryStats(summary);
    renderSkippedUnreadableNote(summary);
    renderInaccessibleNote(summary);
    renderCategoryCards(summary.categories);
    loadQuickClean();
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load summary",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadOverview,
    });
  }
}

// --- "What changed" panel (disk growth attribution, ADR-0046) -----------------------------------
//
// Read-only: renders GET /api/growth and never offers a delete/apply. Every string from the server
// (labels, volume names) goes through textContent. The only action is a link that opens the
// existing Review tab pre-filtered to the row's category; the API's `review_link` is a query for
// /api/candidates, which the dashboard has no route for, so it is translated into the Review
// tab's own tier/category selects.

let growthWindow = "1d";
const GROWTH_WINDOW_LABEL = { "1d": "the last day", "7d": "the last 7 days" };

// {tier, category} for a row's `review_link`, or null when the row has no link or the Review tab
// has no matching filter option (then no link is shown rather than a link that filters nothing).
function reviewFilterFromLink(link) {
  if (!link) return null;
  let params;
  try {
    params = new URL(link, "http://reclaim.invalid").searchParams;
  } catch {
    return null;
  }
  const category = params.get("category");
  const tier = params.get("tier") ?? "both";
  const categorySelect = document.getElementById("review-category-filter");
  const tierSelect = document.getElementById("review-tier-filter");
  const has = (select, value) => !!select && [...select.options].some((o) => o.value === value);
  if (!category || !has(categorySelect, category) || !has(tierSelect, tier)) return null;
  return { tier, category };
}

function openReviewFiltered({ tier, category }) {
  document.getElementById("review-tier-filter").value = tier;
  document.getElementById("review-category-filter").value = category;
  activateTab("review"); // its loader reads the two selects just set
}

function signedBytes(bytes) {
  return `${bytes < 0 ? "−" : "+"}${formatFromBytes(Math.abs(bytes))}`;
}

// " (as of 14:05)" for the newest snapshot a figure rests on, in local time; "" when unknown.
// Snapshots are 4-hourly, so the figure can be hours old and the panel says so.
function growthAsOf(iso) {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return "";
  const two = (n) => String(n).padStart(2, "0");
  return ` (as of ${two(d.getHours())}:${two(d.getMinutes())})`;
}

function renderGrowthVolumes(volumes, windowLabel) {
  const list = document.getElementById("growth-volumes");
  list.innerHTML = "";
  for (const v of volumes) {
    const li = document.createElement("li");
    if (v.status !== "ok") {
      li.textContent = `${v.volume} — not enough snapshots for ${windowLabel} yet${growthAsOf(v.as_of)}.`;
    } else {
      li.textContent =
        `${v.volume} ${v.change_bytes < 0 ? "shrank" : "grew"} ` +
        `${formatFromBytes(Math.abs(v.change_bytes))} in ${windowLabel}: ` +
        `${formatFromBytes(v.attributed_bytes)} attributed to the folders below, ` +
        `${signedBytes(v.not_attributed_bytes)} not attributed${growthAsOf(v.as_of)}.`;
    }
    list.appendChild(li);
  }
}

// "30 Dec, 00:30 to 31 Dec, 16:30" in local time.
function growthPeriod(row) {
  const show = (iso) =>
    new Date(iso).toLocaleString([], {
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
  return `${show(row.measured_from)} to ${show(row.measured_to)}`;
}

function renderOlderGrowth(rows) {
  const box = document.getElementById("growth-older");
  if (!box) return;
  box.hidden = rows.length === 0;
  renderGrowthRows(rows, document.getElementById("growth-older-rows"));
}

function renderGrowthRows(rows, list = document.getElementById("growth-rows")) {
  list.innerHTML = "";
  for (const row of rows) {
    const li = document.createElement("li");
    li.className = "rc-growth-row";
    const label = document.createElement("span");
    label.className = "rc-growth-label";
    label.textContent = row.label;
    label.title = row.path;
    const bytes = document.createElement("span");
    bytes.className = "rc-growth-bytes";
    bytes.textContent = signedBytes(row.growth_bytes);
    li.appendChild(label);
    li.appendChild(bytes);
    if (row.measured_from) {
      const period = document.createElement("span");
      period.className = "rc-growth-period";
      period.textContent = growthPeriod(row);
      li.appendChild(period);
    }
    if (row.partial) {
      const partial = document.createElement("span");
      partial.className = "rc-growth-partial";
      partial.textContent = "partial";
      partial.title =
        "The latest size of this folder was cut off by the snapshot's time budget, so its growth may be understated.";
      li.appendChild(partial);
    }
    if (row.note) {
      // ADR-0061: the "unseen" row says where the rest of the growth can be.
      li.classList.add("rc-growth-unseen");
      const note = document.createElement("span");
      note.className = "rc-growth-note";
      note.textContent = row.note;
      li.appendChild(note);
    }
    const link = reviewLinkElement(row);
    if (link) li.appendChild(link);
    list.appendChild(li);
  }
}

// A link that opens the Review tab filtered to the row's category, or null when it has none.
function reviewLinkElement(row) {
  const filter = reviewFilterFromLink(row.review_link);
  if (!filter) return null;
  const link = document.createElement("a");
  link.className = "rc-growth-link";
  link.href = `#review-${filter.category}`;
  link.textContent = "Review in Review Queue";
  link.setAttribute("aria-label", `Review ${row.label} in the Review Queue`);
  link.addEventListener("click", (event) => {
    event.preventDefault();
    openReviewFiltered(filter);
  });
  return link;
}

// --- "Your week" panel (weekly digest, ADR-0053): GET /api/digest, read-only ----------------------

// The weekly notification's button opens the page at #digest. The panel only exists in the advanced
// view, so that view is shown for this visit; the saved choice stays what it was.
async function showDigestFromLink() {
  if (window.location.hash !== "#digest") return;
  document.documentElement.setAttribute("data-mode", "advanced");
  updateDashboardModeButtonLabel();
  activateTab("overview");
  const heading = document.getElementById("digest-heading");
  const show = () => {
    // The header stays on top of the page and is taller on a narrow window.
    const header = document.querySelector(".rc-header");
    heading.style.scrollMarginTop = `${header.offsetHeight + 16}px`;
    heading.scrollIntoView({ block: "start" });
  };
  heading.focus({ preventScroll: true });
  show();
  await loadDigestPanel();
  show(); // the panels above it have grown meanwhile
  if (!window.ResizeObserver) return;
  // Some of them are still loading: stay on the heading until they are done or the user moves.
  const observer = new ResizeObserver(show);
  const stop = () => observer.disconnect();
  observer.observe(document.body);
  for (const move of ["wheel", "pointerdown", "keydown"]) {
    window.addEventListener(move, stop, { once: true, passive: true });
  }
  setTimeout(stop, 5000);
}

function digestRow(label, value) {
  const li = document.createElement("li");
  li.className = "rc-growth-row";
  const name = document.createElement("span");
  name.className = "rc-growth-label";
  name.textContent = label;
  const figure = document.createElement("span");
  figure.textContent = value;
  li.append(name, figure);
  return li;
}

function digestSummaryText(d) {
  if (d.runs === 0) return "No clean ran in the last 7 days.";
  const parts = [
    `Freed ${formatFromBytes(d.bytes_removed)} in ${d.runs} ${d.runs === 1 ? "clean" : "cleans"} over the last 7 days.`,
  ];
  const left = [];
  if (d.files_in_use > 0) left.push(`${d.files_in_use} in use`);
  if (d.excluded_entries > 0) left.push(`${d.excluded_entries} excluded by you`);
  if (left.length > 0) parts.push(`Left alone: ${left.join(", ")}.`);
  if (d.entries_failed > 0) parts.push(`${d.entries_failed} could not be removed.`);
  if (d.unfinished > 0) {
    parts.push("The last clean stopped at its time limit; the rest is left for the next one.");
  }
  if (d.stopped_for_exclusions > 0) {
    parts.push(
      "The last clean stopped because your excluded folders changed; the rest is left for the next one.",
    );
  }
  return parts.join(" ");
}

// The snapshot behind the sentence can be older than the last clean: say when it was taken, so
// "grew 20 GiB" next to "Freed 5 GB" is not read as one moment.
function digestGrowthText(d) {
  if (!d.growth) {
    return "Growth this week: too few snapshots yet, or no folder grew by 1 GB or more.";
  }
  const taken = d.growth_as_of ? new Date(d.growth_as_of) : null;
  if (!taken || Number.isNaN(taken.getTime())) return `${d.growth}.`;
  const when = taken.toLocaleString(undefined, {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  const before = d.last_run_at && taken < new Date(d.last_run_at) ? ", before the last clean" : "";
  return `${d.growth} (measured ${when}${before}).`;
}

async function loadDigestPanel() {
  const stateEl = document.getElementById("digest-state");
  const contentEl = document.getElementById("digest-content");
  if (!stateEl || !contentEl) return; // a page without the panel (e.g. a trimmed test DOM)
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading your week…" });
  try {
    const d = await api("/api/digest");
    if (d.runs === 0 && !d.growth && d.review.length === 0) {
      renderState(stateEl, "empty", {
        title: "Nothing to report yet",
        message: "This fills in after the first weekly clean and a few days of size snapshots.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    document.getElementById("digest-summary").textContent = digestSummaryText(d);
    document
      .getElementById("digest-cleaned")
      .replaceChildren(...d.cleaned.map((c) => digestRow(c.label, formatFromBytes(c.bytes_removed))));
    document
      .getElementById("digest-skipped")
      .replaceChildren(...d.skipped.map((s) => digestRow(s.label, `Skipped: ${s.reason}`)));
    document.getElementById("digest-growth").textContent = digestGrowthText(d);
    document.getElementById("digest-review").replaceChildren(
      ...d.review.map((r) => {
        const li = digestRow(r.label, signedBytes(r.growth_bytes));
        const link = reviewLinkElement(r);
        if (link) li.appendChild(link);
        return li;
      })
    );
    document.getElementById("digest-forecast").textContent = d.forecast;
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load your week",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadDigestPanel,
    });
  }
}

// --- Recent alerts, and whether they were useful (ADR-0057) --------------------------------------

const ALERT_KINDS = { low_space: "Low disk space", growth: "Fast growth" };

function alertRow(alert) {
  const li = document.createElement("li");
  li.className = "rc-growth-row";
  const when = new Date(alert.shown_at).toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  const text = `${ALERT_KINDS[alert.kind] || "Alert"}, ${when}`;
  const label = document.createElement("span");
  label.className = "rc-growth-label";
  label.textContent = text;
  const group = document.createElement("div");
  group.className = "rc-growth-toggle";
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", text);
  for (const [answer, useful] of [["Useful", true], ["Not useful", false]]) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "rc-btn rc-btn-secondary";
    button.textContent = answer;
    button.dataset.alert = `${alert.id}:${useful}`;
    button.setAttribute("aria-pressed", String(alert.useful === useful));
    // A second click on the chosen answer takes it back.
    button.addEventListener("click", () =>
      markAlert(alert.id, alert.useful === useful ? null : useful, button.dataset.alert)
    );
    group.appendChild(button);
  }
  li.append(label, group);
  return li;
}

function renderAlerts(alerts) {
  document.getElementById("alerts-rows").replaceChildren(...alerts.map(alertRow));
}

async function markAlert(id, useful, buttonKey) {
  const status = document.getElementById("alerts-status");
  const buttons = document.querySelectorAll("#alerts-rows button");
  // One answer at a time: two replies out of order would show the wrong one.
  for (const button of buttons) button.disabled = true;
  try {
    const body = JSON.stringify({ id, useful });
    const saved = await api("/api/alerts/mark", { method: "POST", body });
    renderAlerts(saved.alerts);
    status.textContent = useful === null ? "Answer removed." : "Answer saved.";
  } catch (err) {
    status.textContent = `Your answer was not saved: ${err.message}`;
    for (const button of buttons) button.disabled = false;
  }
  // The rows were drawn again, or the button was disabled: either way it lost the focus.
  document.querySelector(`[data-alert="${buttonKey}"]`)?.focus();
}

async function loadAlertsPanel() {
  const stateEl = document.getElementById("alerts-state");
  const contentEl = document.getElementById("alerts-content");
  if (!stateEl || !contentEl) return; // a page without the panel (e.g. a trimmed test DOM)
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading alerts…" });
  try {
    const { alerts, days } = await api("/api/alerts");
    if (alerts.length === 0) {
      renderState(stateEl, "empty", {
        title: `No alerts in the last ${days} days`,
        message: "Alerts are switched on and off in Settings.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    renderAlerts(alerts);
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load the alerts",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadAlertsPanel,
    });
  }
}

async function loadGrowthPanel() {
  const stateEl = document.getElementById("growth-state");
  const contentEl = document.getElementById("growth-content");
  if (!stateEl || !contentEl) return; // a page without the panel (e.g. a trimmed test DOM)
  const windowAtStart = growthWindow;
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading what changed…" });
  for (const btn of document.querySelectorAll("#growth-panel [data-window]")) {
    btn.setAttribute("aria-pressed", String(btn.dataset.window === windowAtStart));
  }

  try {
    const data = await api(`/api/growth?window=${encodeURIComponent(windowAtStart)}`);
    if (windowAtStart !== growthWindow) return; // a newer toggle click owns the panel now
    const older = data.older_rows ?? [];
    if (data.status !== "ok" && older.length === 0) {
      renderState(stateEl, "empty", {
        title: "Not enough snapshots yet",
        message: `Not enough snapshots yet — ${APP_NAME} takes one every 4 hours.`,
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    const windowLabel = GROWTH_WINDOW_LABEL[windowAtStart];
    renderGrowthVolumes(data.volumes, windowLabel);
    // ADR-0061: growth no measured folder accounts for is ranked with the folders by size.
    const unseen = data.unseen_rows ?? [];
    renderGrowthRows([...data.rows, ...unseen].sort((a, b) => b.growth_bytes - a.growth_bytes));
    renderOlderGrowth(older);
    const excluded = document.getElementById("growth-excluded");
    excluded.textContent =
      `${data.excluded_aggregate.label}: ` +
      (data.excluded_aggregate.bytes > 0
        ? `${signedBytes(data.excluded_aggregate.bytes)} in total, not itemised.`
        : "no change measured, never itemised.");
  } catch (err) {
    if (windowAtStart !== growthWindow) return;
    renderState(stateEl, "error", {
      title: "Could not load what changed",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadGrowthPanel,
    });
  }
}

function initGrowthPanel() {
  for (const btn of document.querySelectorAll("#growth-panel [data-window]")) {
    btn.addEventListener("click", () => {
      growthWindow = btn.dataset.window;
      loadGrowthPanel();
    });
  }
}

// --- SIMPLE mode: one-line disk-growth summary (same GET /api/growth data as the panel above) -----
//
// One line under the Clean My Computer buttons, e.g. "C: grew 6.2 GB this week, mostly Docker".
// It is read-only and never blocks or breaks the page: a failed request just hides the line.
// Only the row `label` is ever named (never `path`), and an excluded project can only appear as
// the aggregate's own label (the server never itemises one, this also guards the client side).

const SIMPLE_GROWTH_STEADY_BYTES = 0.05 * 1024 ** 3; // tiny changes read as noise, not as growth

// The text for GET /api/growth?window=7d, or null when there is no figure to show yet.
function simpleGrowthLineText(data) {
  if (!data || data.status !== "ok") return null;
  const ok = (data.volumes ?? []).filter((v) => v.status === "ok");
  if (ok.length === 0) return null;
  // The system drive when it has data, else whichever volume changed most.
  const vol =
    ok.find((v) => /^c:/i.test(v.volume)) ??
    ok.reduce((a, b) => (Math.abs(b.change_bytes) > Math.abs(a.change_bytes) ? b : a));
  const name = vol.volume.replace(/[\\/]+$/, "");
  if (Math.abs(vol.change_bytes) < SIMPLE_GROWTH_STEADY_BYTES) {
    return `${name} held steady this week.`;
  }
  if (vol.change_bytes < 0) {
    return `${name} shrank ${formatFromBytes(-vol.change_bytes)} this week.`;
  }
  // The cause is worded by the server, by the same rule as the alerts (ADR-0050): the page must not
  // decide on its own what "mostly" means.
  const cause = data.cause_line;
  if (typeof cause === "string" && cause.startsWith(`${name} `)) return `${cause}.`;
  return `${name} grew ${formatFromBytes(vol.change_bytes)} this week.`;
}

async function loadSimpleGrowthLine(el) {
  el.hidden = false;
  el.textContent = "Checking disk growth…";
  try {
    const data = await api("/api/growth?window=7d");
    if (!el.isConnected) return; // the idle screen was replaced while the request ran
    el.textContent = simpleGrowthLineText(data) ?? "Disk growth: not enough snapshots yet.";
  } catch {
    if (!el.isConnected) return;
    el.textContent = "";
    el.hidden = true; // quiet: a missing summary is never worth an error on the Simple page
  }
}

function renderSummaryStats(summary) {
  const row = document.getElementById("stat-row");
  row.innerHTML = "";
  const stats = [
    ["Total indexed", summary.total_indexed_human, `${summary.total_indexed_bytes.toLocaleString()} bytes`],
    [
      "Tier A — auto-quarantine eligible",
      `${summary.tier_a_bytes ? formatFromBytes(summary.tier_a_bytes) : "0 B"}`,
      `${summary.tier_a_count.toLocaleString()} items`,
    ],
    [
      "Tier B — review queue",
      `${summary.tier_b_bytes ? formatFromBytes(summary.tier_b_bytes) : "0 B"}`,
      `${summary.tier_b_count.toLocaleString()} items`,
    ],
  ];
  for (const [label, big, small] of stats) {
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.innerHTML = `${big} <small>${small}</small>`;
    const stat = document.createElement("div");
    stat.className = "rc-stat";
    stat.appendChild(dt);
    stat.appendChild(dd);
    row.appendChild(stat);
  }
}

// D12: visible (not just logged) accounting of paths the last scan couldn't stat/list --
// permission errors and real I/O faults, never a long-path-only failure (every scandir/stat
// call in the scan walk is now long-path-safe -- see reclaim.scanner's D12 module note).
function renderSkippedUnreadableNote(summary) {
  const note = document.getElementById("skipped-unreadable-note");
  if (!summary.skipped_unreadable_count) {
    note.hidden = true;
    note.textContent = "";
    return;
  }
  note.hidden = false;
  note.dataset.tone = "warning";
  const sample = summary.skipped_unreadable_paths.slice(0, 5).join(", ");
  const more = summary.skipped_unreadable_count > 5 ? ", …" : "";
  note.textContent =
    `${summary.skipped_unreadable_count} path(s) could not be read during the last scan ` +
    "(permission denied or a real I/O error) and were skipped" +
    (sample ? `: ${sample}${more}` : ".");
}

// P0-5: persisted (survives an app restart, unlike the last-scan-only note above) accounting of
// inaccessible directories, plus -- when the last completed scan covered a whole drive -- how
// that compares against the OS's own real used-bytes figure for that drive.
function renderInaccessibleNote(summary) {
  const note = document.getElementById("inaccessible-note");
  const excludedText = excludedFoldersText(summary);
  if (!summary.inaccessible_path_count) {
    note.hidden = !excludedText;
    note.textContent = excludedText;
    delete note.dataset.tone;
    return;
  }
  note.hidden = false;
  note.dataset.tone = "warning";
  let text =
    `${formatFromBytes(summary.inaccessible_known_bytes)} across ` +
    `${summary.inaccessible_path_count} path(s) were inaccessible and not counted in the totals above` +
    (summary.inaccessible_unknown_count
      ? ` (${summary.inaccessible_unknown_count} of those have no size estimate at all, so the ` +
        "true gap is larger than the bytes shown here)."
      : ".");
  if (summary.reconciliation_volume && summary.reconciliation_delta_bytes != null) {
    text +=
      ` Reconciliation against ${summary.reconciliation_volume}: ` +
      `${formatFromBytes(Math.abs(summary.reconciliation_delta_bytes))} ` +
      `(${summary.reconciliation_delta_pct.toFixed(2)}%) ` +
      `${summary.reconciliation_delta_bytes >= 0 ? "unaccounted for" : "over-counted"} vs. real disk usage.`;
  }
  note.textContent = excludedText ? `${text} ${excludedText}` : text;
}

// Excluded folders are never looked inside, so their sizes are as old as the last measurement.
function excludedFoldersText(summary) {
  const count = summary.excluded_folder_count || 0;
  if (!count) return "";
  const unmeasured = summary.excluded_unmeasured_count || 0;
  const folders = count === 1 ? "1 excluded folder was" : `${count} excluded folders were`;
  let text = `${folders} not looked inside.`;
  if (summary.excluded_measured_at) {
    const day = new Date(summary.excluded_measured_at * 1000).toLocaleDateString();
    text += ` The totals use sizes last measured on ${day} or later.`;
  }
  if (unmeasured) {
    const which = count === 1 ? "It has" : unmeasured === 1 ? "1 of them has" : `${unmeasured} of them have`;
    text += ` ${which} never been measured, so the totals count nothing for ${unmeasured === 1 ? "it" : "them"}.`;
  }
  return text;
}

function formatFromBytes(bytes) {
  // Mirrors the server's format_bytes rounding rules for locally-derived numbers (e.g. summed
  // display strings) that don't already come pre-formatted from the API.
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let value = bytes;
  for (const unit of units) {
    if (Math.abs(value) < 1024 || unit === units[units.length - 1]) {
      return unit === "B" ? `${value.toFixed(0)} ${unit}` : `${value.toFixed(1)} ${unit}`;
    }
    value /= 1024;
  }
  return `${value.toFixed(1)} PB`;
}

function renderCategoryCards(categories) {
  const grid = document.getElementById("category-grid");
  grid.innerHTML = "";
  if (categories.length === 0) {
    const p = document.createElement("p");
    p.className = "rc-scan-status";
    p.textContent = "No candidate categories found in this scan.";
    grid.appendChild(p);
    return;
  }
  for (const card of categories) {
    const el = document.createElement("article");
    el.className = "rc-category-card";
    el.style.borderLeftColor = categoryColorVar(card.category_group);
    el.innerHTML = `
      <h3>${card.category_label}</h3>
      <div class="rc-bytes">${card.total_bytes_human}</div>
      <div class="rc-meta">${card.file_count.toLocaleString()} item(s) exactly measured</div>
      <span class="rc-badge" data-tier="${card.tier}">Tier ${card.tier}</span>
    `;
    // R2: recommend-only, never a delete action -- see reclaim.ai.category_explainer's module
    // docstring. Rendered per-card rather than fetched eagerly for every category on page load,
    // so a user with no Anthropic key configured (the common case) never pays an unnecessary
    // request for something they haven't asked for.
    const explainBtn = document.createElement("button");
    explainBtn.type = "button";
    explainBtn.className = "rc-btn rc-btn-secondary rc-explain-btn";
    explainBtn.textContent = "Explain this category";
    const resultEl = document.createElement("p");
    resultEl.className = "rc-category-explanation";
    resultEl.hidden = true;
    explainBtn.addEventListener("click", () =>
      explainCategory(card.category_group, explainBtn, resultEl)
    );
    el.appendChild(explainBtn);
    el.appendChild(resultEl);
    grid.appendChild(el);
  }
}

// R2: fetches and renders a per-category prose explanation. `resultEl.textContent` only (never
// innerHTML) -- matches renderClusterTable/renderCategoryCards' existing path-rendering
// discipline for anything derived from server data, even though `explanation` here is prose
// text, not a raw filesystem path (defense in depth, same convention applied uniformly).
async function explainCategory(categoryGroup, buttonEl, resultEl) {
  buttonEl.disabled = true;
  resultEl.hidden = false;
  resultEl.dataset.tone = "muted";
  resultEl.textContent = "Asking Anthropic…";
  try {
    // Reads the warm candidates cache server-side: a cold/stale cache is a typed 409, so go
    // through the shared wait-and-retry-once path (a wait, not a red error).
    const data = await readCandidateCache(
      resultEl,
      `/api/ai/category-explanation/${encodeURIComponent(categoryGroup)}`
    );
    if (data.status === "ok") {
      resultEl.dataset.tone = "";
      resultEl.textContent = data.explanation;
      buttonEl.textContent = "Refresh explanation";
    } else if (data.status === "unavailable") {
      resultEl.dataset.tone = "muted";
      resultEl.textContent = data.message;
    } else {
      resultEl.dataset.tone = "error";
      resultEl.textContent = data.message ?? "Could not generate an explanation.";
    }
  } catch (err) {
    resultEl.dataset.tone = "error";
    resultEl.textContent = `Could not generate an explanation: ${err.message}`;
  } finally {
    buttonEl.disabled = false;
  }
}

// --- Quick Clean (one-click, categorically-safe groups only) -----------------------------------

// Populated by the last successful `/api/clean/one-click-summary` fetch — the confirm dialog
// and the apply call both read from this rather than re-deriving group -> paths themselves, so
// there is exactly one source for "what one-click clean is about to touch."
let lastQuickCleanGroups = [];

async function loadQuickClean() {
  const stateEl = document.getElementById("quick-clean-state");
  const contentEl = document.getElementById("quick-clean-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Checking for safe-to-clean items…" });

  try {
    lastQuickCleanGroups = []; // never let a stale list reach the confirm dialog / apply body
    const data = await readCandidateCache(stateEl, "/api/clean/one-click-summary");
    if (!data.has_scan) {
      renderState(stateEl, "empty", {
        title: "No scan yet",
        message: "Run a scan from the bar above to see what's safe to clean automatically.",
      });
      return;
    }
    lastQuickCleanGroups = data.groups;
    if (data.groups.length === 0) {
      renderState(stateEl, "empty", {
        title: "Nothing categorically safe to clean yet",
        message:
          "No package caches, temp/browser caches, crash reports, or rebuildable developer " +
          "files were found in this scan. Check the Review Queue for everything else.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    renderQuickCleanGroups(data.groups);
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not check for safe-to-clean items",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadQuickClean,
    });
  }
}

// `group.plain_label`/`safety_reason`/`total_bytes_human` are all server-formatted strings from
// a fixed lookup table (schemas.py::_PLAIN_LANGUAGE_CATEGORY), never a raw filesystem path —
// safe to template into innerHTML the same way renderCategoryCards does above. `group.paths`
// (raw filesystem paths) is NEVER rendered here at all — it only ever feeds the apply request
// body (see runOneClickClean) and the dialog's group-name list (openQuickCleanDialog, which
// uses plain_label/counts via textContent, not paths). Shared by the Overview tab's Quick Clean
// grid (renderQuickCleanGroups, below) and SIMPLE mode's own results screen (renderSimpleGroups)
// (feat/simple-advanced-mode) so the two never drift into two different renderings of the same
// server data.
function buildQuickCleanGroupCard(group) {
  const card = document.createElement("article");
  card.className = "rc-quick-clean-card";
  card.style.borderLeftColor = categoryColorVar(group.category_group);
  card.innerHTML = `
    <div class="rc-quick-clean-card-head">
      <h3>${group.plain_label}</h3>
      <span class="rc-bytes">${group.total_bytes_human}</span>
    </div>
    <div class="rc-meta">${group.file_count.toLocaleString()} item(s)</div>
    ${group.safety_reason ? `<p class="rc-candidate-rationale">${group.safety_reason}</p>` : ""}
  `;
  return card;
}

function renderQuickCleanGroups(groups) {
  const container = document.getElementById("quick-clean-groups");
  container.innerHTML = "";
  for (const group of groups) {
    container.appendChild(buildQuickCleanGroupCard(group));
  }

  const totalCount = groups.reduce((sum, g) => sum + g.file_count, 0);
  const totalBytes = groups.reduce((sum, g) => sum + g.total_bytes, 0);
  document.getElementById("quick-clean-total-count").textContent = String(totalCount);
  document.getElementById("quick-clean-total-bytes").textContent = formatFromBytes(totalBytes);
  document.getElementById("quick-clean-btn").disabled = groups.length === 0;
}

// `target` records which caller opened the dialog -- "overview" (the Overview tab's Quick Clean
// button, the original/default caller) or "simple" (SIMPLE mode's "Clean now" button, feat/
// simple-advanced-mode) -- so the SHARED confirm button (#quick-clean-confirm) knows where to
// route the result once the user confirms. The dialog itself is genuinely one piece of global
// UI, not duplicated per mode: same one-confirmation-then-clean safety behavior either way.
let quickCleanResultTarget = "overview";

function openQuickCleanDialog(target) {
  quickCleanResultTarget = target;
  const list = document.getElementById("quick-clean-dialog-groups");
  list.innerHTML = "";
  let totalBytes = 0;
  let totalCount = 0;
  for (const group of lastQuickCleanGroups) {
    const li = document.createElement("li");
    li.textContent =
      `${group.plain_label}: ${group.file_count.toLocaleString()} item(s), ` +
      `${group.total_bytes_human}`;
    list.appendChild(li);
    totalBytes += group.total_bytes;
    totalCount += group.file_count;
  }
  document.getElementById("quick-clean-dialog-total").textContent = formatFromBytes(totalBytes);
  const warningEl = document.getElementById("quick-clean-dialog-warning");
  const warning = batchWarningLine(totalCount);
  warningEl.textContent = warning || "";
  warningEl.hidden = !warning;
  document.getElementById("quick-clean-dialog").hidden = false;
}

// The groups behind the dialog (and the apply body) were fetched earlier; if a mode switch,
// category toggle or new scan has made the cache stale since, reload through the shared warm
// check instead of confirming a pre-switch list.
async function openQuickCleanDialogIfFresh(target) {
  let status;
  try {
    status = await api("/api/candidates/warm-status");
  } catch {
    status = { status: "unknown" };
  }
  if (status.status === "ready") {
    openQuickCleanDialog(target);
    return;
  }
  await (target === "simple" ? loadSimpleResults() : loadQuickClean());
}

function closeQuickCleanDialog() {
  document.getElementById("quick-clean-dialog").hidden = true;
}

// Shared apply+poll+render sequence behind BOTH the Overview tab's Quick Clean button and SIMPLE
// mode's "Clean now" button (feat/simple-advanced-mode) -- identical API call and safety scoping
// either way (tier "both" + the explicit, one-click-summary-resolved `paths`; "vault" only
// matters in power mode, safe mode's apply_batch forces recycle_bin regardless); only the result
// container and what happens next differ per caller.
async function runOneClickClean(resultEl, { onSuccess, onError } = {}) {
  const paths = lastQuickCleanGroups.flatMap((group) => group.paths);
  if (paths.length === 0) return;

  renderState(resultEl, "loading", { title: "Cleaning…" });
  try {
    // tier: "both" — safe mode forces every candidate's tier to B (ADR-0023 guarantee 3), and
    // an explicit `paths` list is what makes this a valid safe-mode apply at all (apply_
    // selection refuses a blanket tier/category-group selection with no paths regardless of
    // this call's tier value). method: "vault" only matters in power mode — safe mode's
    // apply_batch forces recycle_bin unconditionally no matter what's requested here.
    //
    // fix/apply-progress-feedback: POST /api/apply returns 202 immediately and runs in the
    // background — pollUntilDone renders live progress (this view's loading state) until it
    // completes or fails.
    await api("/api/apply", {
      method: "POST",
      body: JSON.stringify({ tier: "both", paths, method: "vault", dry_run: false }),
    });
    const status = await pollUntilDone("/api/apply/status", resultEl);
    if (status.status === "failed") {
      throw new ApiError(status.error || "apply failed", 500);
    }
    renderQuickCleanResult(resultEl, status.result);
    onSuccess?.(status.result);
  } catch (err) {
    if (onError) onError(err);
    else renderState(resultEl, "error", { title: "Clean failed", message: err.message });
  }
}

async function confirmQuickClean() {
  closeQuickCleanDialog();
  if (quickCleanResultTarget === "simple") {
    await runOneClickClean(simpleViewEl(), {
      onSuccess: (report) => renderSimpleCleanSuccess(report),
      onError: (err) => renderSimpleCleanError(err),
    });
    return;
  }
  const resultEl = document.getElementById("quick-clean-result");
  await runOneClickClean(resultEl, { onSuccess: () => loadQuickClean() });
}

function renderQuickCleanResult(container, report) {
  container.innerHTML = "";
  const panel = document.createElement("div");
  panel.className = "rc-state-panel";
  panel.dataset.kind = "success";
  panel.setAttribute("role", "status");

  const heading = document.createElement("strong");
  heading.textContent = `Cleaned — batch ${report.batch_id}`;
  panel.appendChild(heading);

  // The wording states what ACTUALLY happened to the bytes — `bytes_moved` (recycle_bin/vault
  // moves, recoverable) is never described as "freed"; only `bytes_freed` (direct delete or a
  // synchronously purged vault copy) really frees space. See house rule: never claim space was
  // freed when it was only moved.
  const summary = document.createElement("p");
  summary.style.margin = "0";
  summary.textContent = applyReportBytesPhrase(report);
  panel.appendChild(summary);

  const detail = document.createElement("p");
  detail.style.margin = "0";
  detail.textContent =
    `${report.files_succeeded}/${report.files_processed} item(s) succeeded, ` +
    `${report.files_failed} failed.`;
  panel.appendChild(detail);

  const failures = report.items.filter((item) => !item.succeeded || item.vault_copy_note);
  if (failures.length > 0) {
    const failList = document.createElement("ul");
    for (const item of failures) {
      const li = document.createElement("li");
      li.textContent = applyItemLine(item);
      failList.appendChild(li);
    }
    panel.appendChild(failList);
  }

  container.appendChild(panel);
}

function initQuickClean() {
  document
    .getElementById("quick-clean-btn")
    .addEventListener("click", () => openQuickCleanDialogIfFresh("overview"));
  document.getElementById("quick-clean-cancel").addEventListener("click", closeQuickCleanDialog);
  document.getElementById("quick-clean-confirm").addEventListener("click", confirmQuickClean);
}

// --- SIMPLE mode: "Clean My Computer" (feat/simple-advanced-mode) -------------------------------
//
// One screen, one primary action, for a user who understands nothing about disk cleanup: full-
// drive scan (POST /api/scan/full-drive, full-drive-scan-eta) with a live ETA, then the exact
// same categorically-safe, safe-mode-enforced, Recycle-Bin-only apply flow ADVANCED mode's Quick
// Clean already uses (runOneClickClean/openQuickCleanDialog above -- no new deletion logic, no
// new category scoping decided here). Never surfaces Review Queue, AI Suggestions, or anything
// needing a keep/delete judgment call -- see styles.css's html[data-mode="simple"] rules, which
// hide those entirely rather than this module choosing not to render them.
//
// Every state (idle/scanning/results/cleaning/success/error) is rendered into the single
// #simple-view-content container -- simpleViewEl() below -- by fully replacing its contents, the
// same "one container, swap what's inside" convention loadOverview/loadReviewQueue/etc. already
// use for their own state/content split.

const SIMPLE_SCAN_POLL_INTERVAL_MS = 1500; // matches the existing ADVANCED scan bar's own cadence

let simplePollHandle = null;
let simpleLastCleanedNote = null; // session-only "last cleaned: X" note for the idle screen
// True while SIMPLE mode's results screen is what's showing, so a mode switch can refresh it.
let simpleResultsShown = false;

function simpleViewEl() {
  return document.getElementById("simple-view-content");
}

function clearSimplePoll() {
  if (simplePollHandle) {
    clearInterval(simplePollHandle);
    simplePollHandle = null;
  }
}

// Plain-language time estimate from `eta_seconds` -- `null` (not yet computable, e.g. the very
// first progress tick or the "estimating" phase) must never render as a raw "null" to the user,
// and a raw seconds count would read as false precision this project doesn't actually have (same
// "no fabricated confidence" posture format_bytes's docstring states for size reporting).
function formatEtaSeconds(etaSeconds) {
  if (etaSeconds === null || etaSeconds === undefined) return "Checking…";
  if (etaSeconds < 10) return "Almost done";
  if (etaSeconds < 60) return "Less than a minute remaining";
  const minutes = Math.round(etaSeconds / 60);
  return `About ${minutes} minute${minutes === 1 ? "" : "s"} remaining`;
}

function renderSimpleIdle() {
  clearSimplePoll();
  simpleResultsShown = false;
  const container = simpleViewEl();
  container.innerHTML = "";

  // P0 fix (2026-08-22 real-disk finding): "Clean My Computer" scans only the invoking user's
  // own files (POST /api/scan/my-files) by default -- never a whole-drive traversal. A real
  // smoke-test scan found a full-drive default reached other local accounts' profile
  // directories on a real multi-project dev machine, deletable only because of broad ACLs at
  // the volume root -- see service.user_scan_roots's docstring for the full incident.
  const intro = document.createElement("p");
  intro.className = "rc-simple-intro";
  intro.textContent =
    "Frees space right away from things that rebuild themselves: package caches, old temp " +
    "files, crash dumps and closed browsers' caches. Nothing else is touched.";
  container.appendChild(intro);

  // ADR-0034: one click runs the closed regenerable-tier allow-list (no scan first, no paths
  // chosen by this page) and reports what it actually freed. Everything outside that list is
  // still reviewed through the scan below, never auto-cleaned.
  const scanBtn = document.createElement("button");
  scanBtn.type = "button";
  scanBtn.className = "rc-btn rc-btn-success rc-simple-primary-btn";
  scanBtn.textContent = "Clean My Computer";
  scanBtn.addEventListener("click", startSimpleOneClick);
  container.appendChild(scanBtn);

  const reviewBtn = document.createElement("button");
  reviewBtn.type = "button";
  reviewBtn.className = "rc-btn rc-btn-secondary rc-simple-review-btn";
  reviewBtn.textContent = "Scan my files for more to review";
  reviewBtn.addEventListener("click", startSimpleScan);
  container.appendChild(reviewBtn);

  // Whole-drive scan stays available, but only as a deliberate, separately-surfaced opt-in --
  // never the one-click default. openFullDriveConfirmDialog warns explicitly that this can
  // reach other users' files before anything starts.
  const advancedBtn = document.createElement("button");
  advancedBtn.type = "button";
  advancedBtn.className = "rc-btn rc-btn-secondary rc-simple-advanced-btn";
  advancedBtn.textContent = "Scan the whole drive (advanced)";
  advancedBtn.addEventListener("click", openFullDriveConfirmDialog);
  container.appendChild(advancedBtn);

  const excludeBtn = document.createElement("button");
  excludeBtn.type = "button";
  excludeBtn.className = "rc-btn rc-btn-secondary rc-simple-exclude-btn";
  excludeBtn.textContent = "Choose folders it must never touch";
  excludeBtn.addEventListener("click", openExclusionSettings);
  container.appendChild(excludeBtn);

  if (simpleLastCleanedNote) {
    const note = document.createElement("p");
    note.className = "rc-scan-status";
    note.textContent = `Last cleaned this session: ${simpleLastCleanedNote}.`;
    container.appendChild(note);
  }

  // Last, so nothing above it (the buttons) can shift when the figure arrives.
  const growthLine = document.createElement("p");
  growthLine.id = "simple-growth-line";
  growthLine.className = "rc-scan-status rc-simple-growth";
  growthLine.setAttribute("aria-live", "polite");
  container.appendChild(growthLine);
  loadSimpleGrowthLine(growthLine);
}

// Human wording per regenerable item status. "Skipped" outcomes are surfaced, never hidden: a
// one-click clean that silently skipped the biggest cache would look like it worked.
const REGENERABLE_STATUS_TEXT = {
  cleaned: "Cleaned",
  nothing_to_clean: "Nothing to clean",
  would_clean: "Would clean",
  skipped_not_present: "Not on this computer",
  skipped_tool_missing: "Tool not installed",
  skipped_in_use: "Skipped — in use right now",
  skipped_browser_running: "Skipped — browser is open",
  skipped_no_access: "Skipped — needs administrator rights",
  partial: "Partly cleaned — some files could not be removed",
  stopped_time_limit: "Not finished — the clean reached its time limit",
  stopped_exclusions_changed: "Not finished — the excluded folders changed during the clean",
  failed: "Failed",
};

const REGENERABLE_POLL_INTERVAL_MS = 2000;

// The real clean is a background job on the server (uv's prune can wait up to 30 minutes for its
// cache lock), so this only starts it and then polls /api/clean/regenerable/status.
async function startSimpleOneClick() {
  const container = simpleViewEl();
  clearSimplePoll();
  renderState(container, "loading", {
    title: "Starting the clean…",
    message: "Anything that's in use is left alone.",
  });
  try {
    await api("/api/clean/regenerable", {
      method: "POST",
      body: JSON.stringify({ apply: true }),
    });
  } catch (err) {
    // 409: a clean is already running (e.g. this page was reloaded) -- watch that one instead.
    if (err.status !== 409) {
      renderState(container, "error", {
        title: "Clean failed",
        message: err.message,
        actionLabel: "Back to start",
        onAction: renderSimpleIdle,
      });
      return;
    }
  }
  await pollRegenerableStatus();
}

async function pollRegenerableStatus() {
  const container = simpleViewEl();
  let status;
  try {
    status = await api("/api/clean/regenerable/status");
  } catch (err) {
    clearSimplePoll();
    renderState(container, "error", {
      title: "Could not check the clean's progress",
      message: err.message,
      actionLabel: "Check again",
      onAction: pollRegenerableStatus,
    });
    return;
  }

  if (status.status === "running") {
    renderSimpleOneClickProgress(status);
    if (!simplePollHandle) {
      simplePollHandle = setInterval(pollRegenerableStatus, REGENERABLE_POLL_INTERVAL_MS);
    }
    return;
  }

  clearSimplePoll();
  if (status.status === "done" && status.report) {
    renderSimpleOneClickResult(status.report);
    return;
  }
  renderState(container, "error", {
    title: status.status === "failed" ? "Clean failed" : "No clean is running",
    message: status.error || "Nothing was reported. Try again.",
    actionLabel: "Back to start",
    onAction: renderSimpleIdle,
  });
}

function formatElapsedSeconds(seconds) {
  const total = Math.max(0, Math.round(seconds ?? 0));
  const minutes = Math.floor(total / 60);
  return minutes >= 1 ? `${minutes} min ${total % 60} s` : `${total} s`;
}

// Live view while the job runs: finished items appear as they complete, and the item in progress
// (uv, which may be waiting for its cache lock, is always last) is named with its own wording.
// Server-supplied text goes in via textContent only.
function renderSimpleOneClickProgress(status) {
  const container = simpleViewEl();
  renderState(container, "loading", {
    title: status.current_item || "Finishing up…",
    message: `Running for ${formatElapsedSeconds(status.elapsed_seconds)}. Anything that's in use is left alone.`,
  });
  if (status.items && status.items.length > 0) {
    container.appendChild(buildRegenerableItemList(status.items));
  }
}

function buildRegenerableItemList(items) {
  const list = document.createElement("ul");
  list.className = "rc-regenerable-items";
  for (const item of items) {
    if (item.status === "skipped_not_present" || item.status === "skipped_tool_missing") continue;
    const li = document.createElement("li");
    const status = REGENERABLE_STATUS_TEXT[item.status] ?? item.status;
    const size = item.bytes_removed > 0 ? ` — ${item.bytes_removed_human}` : "";
    li.textContent = `${item.label}: ${status}${size}`;
    if (item.detail) {
      const detail = document.createElement("div");
      detail.className = "rc-scan-status";
      detail.textContent = item.detail;
      li.appendChild(detail);
    }
    list.appendChild(li);
  }
  return list;
}

// Every value here that traces back to disk (labels carry real root paths, details can carry
// tool output) goes in via textContent only -- same XSS-safe-rendering rule as the rest of this
// file.
function renderSimpleOneClickResult(report) {
  simpleLastCleanedNote = `freed ${report.bytes_removed_human}`;
  const container = simpleViewEl();
  container.innerHTML = "";

  const panel = document.createElement("div");
  panel.className = "rc-state-panel";
  panel.dataset.kind = "success";
  panel.setAttribute("role", "status");

  const heading = document.createElement("strong");
  heading.textContent = `Freed ${report.bytes_removed_human}`;
  panel.appendChild(heading);

  const lines = [];
  if (report.percent_used_after !== null && report.percent_used_after !== undefined) {
    lines.push(`C: is now ${Math.round(report.percent_used_after)}% used.`);
  }
  if (report.disk_free_delta_bytes !== null && report.disk_free_delta_bytes !== undefined) {
    const delta = report.disk_free_delta_bytes;
    const sign = delta >= 0 ? "+" : "−";
    lines.push(
      `Measured free-space change on C: ${sign}${formatFromBytes(Math.abs(delta))} ` +
        "(includes anything else writing to the disk at the same time)."
    );
  }
  lines.push(`Took ${report.duration_seconds} s.`);
  for (const text of lines) {
    const p = document.createElement("p");
    p.style.margin = "0";
    p.textContent = text;
    panel.appendChild(p);
  }
  container.appendChild(panel);

  const list = buildRegenerableItemList(report.items);
  container.appendChild(list);

  if (report.files_skipped_in_use > 0) {
    const note = document.createElement("p");
    note.className = "rc-scan-status";
    note.textContent =
      `${report.files_skipped_in_use.toLocaleString()} file(s) were in use and left alone — ` +
      "run it again after closing those programs.";
    container.appendChild(note);
  }

  if (report.entries_failed > 0) {
    const note = document.createElement("p");
    note.className = "rc-scan-status";
    note.textContent =
      `${report.entries_failed.toLocaleString()} item(s) could not be removed and are still on ` +
      "your disk — they are not counted as cleaned.";
    container.appendChild(note);
  }

  const reviewBtn = document.createElement("button");
  reviewBtn.type = "button";
  reviewBtn.className = "rc-btn rc-btn-secondary";
  reviewBtn.textContent = "Scan my files for more to review";
  reviewBtn.addEventListener("click", startSimpleScan);
  container.appendChild(reviewBtn);

  const doneBtn = document.createElement("button");
  doneBtn.type = "button";
  doneBtn.className = "rc-btn rc-btn-primary";
  doneBtn.textContent = "Done";
  doneBtn.addEventListener("click", renderSimpleIdle);
  container.appendChild(doneBtn);
}

async function startSimpleScan() {
  const container = simpleViewEl();
  try {
    await api("/api/scan/my-files", { method: "POST" });
  } catch (err) {
    renderState(container, "error", {
      title: "Could not start the scan",
      message: err.message,
      actionLabel: "Try again",
      onAction: renderSimpleIdle,
    });
    return;
  }
  pollSimpleScan();
}

// --- Whole-drive scan opt-in (P0 fix, 2026-08-22) -----------------------------------------------
//
// "Scan the whole drive" is deliberately gated behind its own confirmation dialog, mirroring
// openScanConfirmDialog's "pause before a real, unbounded-looking operation starts" pattern --
// the dialog names the actual risk (other users' files may be reachable) rather than a generic
// "are you sure?".

function openFullDriveConfirmDialog() {
  document.getElementById("full-drive-confirm-dialog").hidden = false;
}

function closeFullDriveConfirmDialog() {
  document.getElementById("full-drive-confirm-dialog").hidden = true;
}

async function startFullDriveScanConfirmed() {
  closeFullDriveConfirmDialog();
  const container = simpleViewEl();
  container.innerHTML = "";
  try {
    // AN1 (2026-08-23 audit): a single-use token minted right here, at the moment of this real
    // click -- not the general CSRF_TOKEN constant, which is valid for this whole page load and
    // was, before this fix, the ONLY thing the server checked before starting a whole-drive scan.
    const { token } = await api("/api/scan/full-drive/confirm-intent", { method: "POST" });
    await api("/api/scan/full-drive", { method: "POST", body: JSON.stringify({ token }) });
  } catch (err) {
    renderState(container, "error", {
      title: "Could not start the scan",
      message: err.message,
      actionLabel: "Try again",
      onAction: renderSimpleIdle,
    });
    return;
  }
  pollSimpleScan();
}

async function pollSimpleScan() {
  const container = simpleViewEl();
  let status;
  try {
    status = await api("/api/scan/status");
  } catch (err) {
    clearSimplePoll();
    renderState(container, "error", {
      title: "Could not check scan progress",
      message: err.message,
      actionLabel: "Try again",
      onAction: renderSimpleIdle,
    });
    return;
  }

  if (status.status === "running") {
    renderSimpleScanning(status);
    if (!simplePollHandle) {
      simplePollHandle = setInterval(pollSimpleScan, SIMPLE_SCAN_POLL_INTERVAL_MS);
    }
    return;
  }

  clearSimplePoll();

  if (status.status === "failed") {
    renderState(container, "error", {
      title: "Scan failed",
      message: status.error || "Unknown error.",
      actionLabel: "Try again",
      onAction: renderSimpleIdle,
    });
    return;
  }

  if (status.status === "cancelled") {
    // Scan cancellation: a user-requested stop, never an error -- "empty" is this codebase's
    // neutral (non-alarming) renderState kind, same one renderSimpleEmpty already uses for a
    // non-error informational message, not "error"'s alert-styled panel.
    renderState(container, "empty", {
      title: "Scan cancelled",
      message:
        `${status.entries_total ?? 0} items indexed so far before it was stopped.` +
        (status.error ? ` ${status.error}` : ""),
      actionLabel: "Scan again",
      onAction: renderSimpleIdle,
    });
    return;
  }

  await loadSimpleResults();
}

// `status.current_drive` is a raw OS drive path (e.g. "D:/") — plain text only via textContent,
// never innerHTML (mirrors renderClusterTable/renderAISuggestionCard's XSS-safe-rendering
// discipline for any value that ultimately traces back to something on disk).
function renderSimpleScanning(status) {
  const container = simpleViewEl();
  container.innerHTML = "";

  const panel = document.createElement("div");
  panel.className = "rc-progress";
  panel.setAttribute("role", "status");
  panel.setAttribute("aria-live", "polite");

  const heading = document.createElement("strong");
  heading.textContent =
    status.phase === "scanning" ? "Scanning your computer…" : "Checking your computer…";
  panel.appendChild(heading);

  if (status.phase === "scanning") {
    // Real progress bar/percentage — only once entries_estimated_total is known (guard
    // division by zero/null: a null/zero total renders 0%, never a crash or NaN width).
    const total = status.entries_estimated_total;
    const processed = status.entries_processed ?? 0;
    const pct = total && total > 0 ? Math.min(100, Math.round((processed / total) * 100)) : 0;

    const track = document.createElement("div");
    track.className = "rc-progress-track";
    const fill = document.createElement("div");
    fill.className = "rc-progress-fill";
    fill.style.width = `${pct}%`;
    track.appendChild(fill);
    panel.appendChild(track);

    const etaLine = document.createElement("p");
    etaLine.className = "rc-progress-label";
    etaLine.textContent = formatEtaSeconds(status.eta_seconds);
    panel.appendChild(etaLine);
  } else {
    // "estimating" (or phase not yet populated on the very first tick) — the total isn't known
    // yet, so no fake progress bar; the raw counted-so-far number is still honest, live feedback.
    const countLine = document.createElement("p");
    countLine.className = "rc-progress-label";
    const counted = status.entries_processed ?? 0;
    countLine.textContent = `Checking your computer… (${counted.toLocaleString()} items so far)`;
    panel.appendChild(countLine);
  }

  if (status.drives_total && status.drives_total > 1) {
    const driveLine = document.createElement("p");
    driveLine.className = "rc-progress-label";
    const driveNumber = (status.drives_done ?? 0) + 1;
    const driveSuffix = status.current_drive ? ` (${status.current_drive})` : "";
    driveLine.textContent = `Drive ${driveNumber} of ${status.drives_total}${driveSuffix}`;
    panel.appendChild(driveLine);
  }

  const safety = document.createElement("p");
  safety.className = "rc-progress-safety-note";
  safety.textContent = "It's safe to close this tab or stop the server at any point.";
  panel.appendChild(safety);

  // Scan cancellation: same POST /api/scan/cancel every surface uses -- pollSimpleScan's next
  // tick (already running, SIMPLE_SCAN_POLL_INTERVAL_MS cadence) picks up the resulting
  // "cancelled" status and renders it, same "poll reflects reality" posture cancelScan() itself
  // documents for the ADVANCED scan bar.
  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "rc-btn rc-btn-secondary";
  cancelBtn.textContent = "Cancel scan";
  cancelBtn.addEventListener("click", () => {
    cancelBtn.disabled = true;
    api("/api/scan/cancel", { method: "POST" }).catch(() => {
      cancelBtn.disabled = false;
    });
  });
  panel.appendChild(cancelBtn);

  container.appendChild(panel);
}

async function loadSimpleResults() {
  const container = simpleViewEl();
  renderState(container, "loading", { title: "Checking what's safe to clean…" });
  try {
    simpleResultsShown = false;
    lastQuickCleanGroups = [];
    const summary = await readCandidateCache(container, "/api/clean/one-click-summary");
    simpleResultsShown = true;
    if (!summary.has_scan || summary.total_file_count === 0) {
      renderSimpleEmpty();
      return;
    }
    lastQuickCleanGroups = summary.groups;
    renderSimpleGroups(summary);
  } catch (err) {
    renderState(container, "error", {
      title: "Could not check what's safe to clean",
      message: err.message,
      actionLabel: "Try again",
      onAction: renderSimpleIdle,
    });
  }
}

function renderSimpleEmpty() {
  renderState(simpleViewEl(), "empty", {
    title: "Your computer's already pretty tidy",
    message:
      "Nothing safe to clean up right now — check back after using your computer for a while.",
    actionLabel: "Scan again",
    onAction: renderSimpleIdle,
  });
}

function renderSimpleGroups(summary) {
  const container = simpleViewEl();
  container.innerHTML = "";

  const intro = document.createElement("p");
  intro.className = "rc-simple-summary-line";
  intro.textContent =
    `Found ${summary.total_file_count.toLocaleString()} item(s) safe to clean up — ` +
    `${summary.total_bytes_human} total.`;
  container.appendChild(intro);

  const groupsEl = document.createElement("div");
  groupsEl.className = "rc-quick-clean-groups";
  for (const group of summary.groups) {
    groupsEl.appendChild(buildQuickCleanGroupCard(group));
  }
  container.appendChild(groupsEl);

  const cleanBtn = document.createElement("button");
  cleanBtn.type = "button";
  cleanBtn.className = "rc-btn rc-btn-success rc-simple-primary-btn";
  cleanBtn.textContent = "Clean now";
  cleanBtn.addEventListener("click", () => openQuickCleanDialogIfFresh("simple"));
  container.appendChild(cleanBtn);
}

// Appends to (never replaces) whatever runOneClickClean already rendered into #simple-view-
// content (the same renderQuickCleanResult success panel Quick Clean shows, matched wording) —
// just adds the way back to a fresh idle screen the spec requires ("a fresh scan next time, not
// stale data").
function simpleCleanedNote(report) {
  const freed = report.bytes_freed || 0;
  const moved = report.bytes_moved || 0;
  if (moved === 0) {
    return `${report.bytes_freed_human} freed`;
  }
  const where = report.method === "vault" ? `${APP_NAME} vault` : "Recycle Bin";
  const movedPart = `${report.bytes_moved_human} moved to the ${where} (not yet freed)`;
  return freed > 0 ? `${report.bytes_freed_human} freed, ${movedPart}` : movedPart;
}

function renderSimpleCleanSuccess(report) {
  // B7: describe moved bytes as moved, never "freed" — the idle-screen note renders this string
  // after "Last cleaned this session:", so it carries its own verb when anything was only moved.
  simpleLastCleanedNote = simpleCleanedNote(report);
  const backBtn = document.createElement("button");
  backBtn.type = "button";
  backBtn.className = "rc-btn rc-btn-primary";
  backBtn.textContent = "Done";
  backBtn.addEventListener("click", renderSimpleIdle);
  simpleViewEl().appendChild(backBtn);
}

function renderSimpleCleanError(err) {
  renderState(simpleViewEl(), "error", {
    title: "Clean failed",
    message: err.message,
    actionLabel: "Back to start",
    onAction: renderSimpleIdle,
  });
}

function initSimpleMode() {
  renderSimpleIdle();
  document
    .getElementById("full-drive-confirm-cancel")
    .addEventListener("click", closeFullDriveConfirmDialog);
  document
    .getElementById("full-drive-confirm-go")
    .addEventListener("click", startFullDriveScanConfirmed);
}

// --- Shared dialog behavior: focus trap + Escape-to-close ---------------------------------------
//
// Every `.rc-overlay[role="dialog"]` (first-run-overlay, scan-confirm-dialog, quick-clean-dialog,
// how-it-works-dialog, power-mode-dialog, full-drive-confirm-dialog) is opened/closed by its own
// function setting `.hidden` directly rather than through a shared helper -- aria-modal="true"
// alone gets none of Tab-trapping, initial-focus-move, or Esc-to-close for free from the browser,
// so this one global listener covers all six by watching for whichever dialog is currently open,
// instead of threading the same fix through every open()/close() pair above.
// Two can be open: the Move dialog waits for a check, and "How this works" may be opened meanwhile.
// The later one in the page covers the other, and only what the user sees may take the keys.
function openDialogEl() {
  return [...document.querySelectorAll('.rc-overlay[role="dialog"]:not([hidden])')].at(-1) ?? null;
}

function focusableElements(container) {
  return Array.from(
    container.querySelectorAll(
      'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
    )
  ).filter((el) => !el.disabled && el.offsetParent !== null);
}

// first-run-overlay has no cancel action (only "I understand, continue", which also POSTs
// /api/first-run/acknowledge) -- Escape just hides it without acknowledging, same as initFirstRun's
// existing "worst case it reappears next launch" posture on a failed acknowledge call.
const DIALOG_ESCAPE_CLOSE_BUTTON_IDS = {
  "scan-confirm-dialog": "scan-confirm-cancel",
  "quick-clean-dialog": "quick-clean-cancel",
  "how-it-works-dialog": "how-it-works-close",
  "power-mode-dialog": "power-mode-cancel",
  "full-drive-confirm-dialog": "full-drive-confirm-cancel",
  "relocate-dialog": "relocate-dialog-cancel",
  "relocate-delete-dialog": "relocate-delete-cancel",
};

function initDialogKeyboardBehavior() {
  document.addEventListener("keydown", (event) => {
    const dialog = openDialogEl();
    if (!dialog) return;

    if (event.key === "Escape") {
      const closeBtnId = DIALOG_ESCAPE_CLOSE_BUTTON_IDS[dialog.id];
      if (closeBtnId) {
        document.getElementById(closeBtnId).click();
      } else {
        dialog.hidden = true;
      }
      return;
    }

    if (event.key === "Tab") {
      const focusable = focusableElements(dialog);
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const atStart = [first, document.getElementById(dialog.getAttribute("aria-labelledby"))];
      // A click on plain text takes focus out of the dialog without a sign of it.
      const outside = !dialog.contains(document.activeElement);
      if (event.shiftKey && (outside || atStart.includes(document.activeElement))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (outside || document.activeElement === last)) {
        event.preventDefault();
        first.focus();
      }
    }
  });

  // Moves focus into whichever dialog becomes visible, and back to whatever triggered it once it
  // closes -- a MutationObserver on `hidden` (a reflected attribute, so `dialog.hidden = false`
  // above is observable here) covers every open()/close() pair without editing each of them.
  let lastFocusedBeforeDialog = null;
  for (const dialog of document.querySelectorAll('.rc-overlay[role="dialog"]')) {
    new MutationObserver(() => {
      if (dialog.hidden) {
        lastFocusedBeforeDialog?.focus();
      } else {
        lastFocusedBeforeDialog = document.activeElement;
        // At its title, unless it is there to be typed into: in a small window the first control can
        // lie far down, and focus must never be on something out of sight.
        const start =
          dialog.querySelector("[data-initial-focus]") ??
          document.getElementById(dialog.getAttribute("aria-labelledby"));
        if (!start.matches("input")) start.tabIndex = -1;
        start.focus();
      }
    }).observe(dialog, { attributes: true, attributeFilter: ["hidden"] });
  }
}

// --- "How this works" ----------------------------------------------------------------------------

function initHowItWorks() {
  document.getElementById("how-it-works-btn").addEventListener("click", () => {
    document.getElementById("how-it-works-dialog").hidden = false;
  });
  document.getElementById("how-it-works-close").addEventListener("click", () => {
    document.getElementById("how-it-works-dialog").hidden = true;
  });
}

// --- Beta report (ADR-0057) ---------------------------------------------------------------------
//
// Shows the whole file first; what is saved is exactly the text on screen. Nothing is sent.

function initBetaReport() {
  const button = document.getElementById("beta-report-btn");
  const status = document.getElementById("beta-report-status");
  const result = document.getElementById("beta-report-result");
  const text = document.getElementById("beta-report-text");
  let fileName = null;

  button.addEventListener("click", async () => {
    button.disabled = true;
    result.hidden = true;
    status.textContent = "Collecting…";
    try {
      const report = await api("/api/beta-report");
      fileName = report.file_name;
      text.textContent = report.text;
      result.hidden = false;
      status.textContent = "This is the whole file. Nothing has been saved or sent yet.";
    } catch (err) {
      status.textContent = `The report could not be made: ${err.message}`;
    } finally {
      button.disabled = false;
    }
  });

  document.getElementById("beta-report-save").addEventListener("click", () => {
    const blob = new Blob([text.textContent], { type: "application/json" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = fileName;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    status.textContent = `Your browser is saving ${fileName}. It has not been sent.`;
  });
}

// --- Copy diagnostics (G25) ----------------------------------------------------------------------

// Paths/counts/metadata only, never file contents -- see DiagnosticsResponse's docstring and
// PRIVACY.md. This just formats what /api/diagnostics already returned; it adds nothing of its
// own that could leak anything the server didn't already decide was safe to send.
function formatDiagnosticsText(diagnostics) {
  return [
    `${APP_NAME} version: ${diagnostics.reclaim_version}`,
    `Mode: ${diagnostics.mode}`,
    `AI extra installed: ${diagnostics.ai_extra_installed}`,
    `OS: ${diagnostics.os_version}`,
    `Log file: ${diagnostics.log_path}`,
    "",
    "--- recent log lines ---",
    diagnostics.log_tail,
  ].join("\n");
}

function initDiagnostics() {
  const btn = document.getElementById("copy-diagnostics-btn");
  const statusEl = document.getElementById("copy-diagnostics-status");
  const defaultLabel = btn.textContent;
  let resetHandle = null;

  btn.addEventListener("click", async () => {
    clearTimeout(resetHandle);
    try {
      const diagnostics = await api("/api/diagnostics");
      await navigator.clipboard.writeText(formatDiagnosticsText(diagnostics));
      btn.textContent = "Copied!";
      statusEl.textContent = "Diagnostics copied to clipboard.";
    } catch (err) {
      btn.textContent = "Copy failed";
      statusEl.textContent = `Could not copy diagnostics: ${err.message}`;
    } finally {
      resetHandle = setTimeout(() => {
        btn.textContent = defaultLabel;
      }, 2000);
    }
  });
}

// --- Treemap -----------------------------------------------------------------------------------

async function loadTreemapView() {
  const stateEl = document.getElementById("treemap-state");
  const contentEl = document.getElementById("treemap-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading treemap…" });

  try {
    const data = await readCandidateCache(stateEl, "/api/treemap");
    if (!data.has_scan) {
      renderState(stateEl, "empty", {
        title: "No scan yet",
        message: "Run a scan from the bar above to see the storage treemap here.",
      });
      return;
    }
    if (data.nodes.length === 0) {
      renderState(stateEl, "empty", {
        title: "No directory data for this session",
        message: data.root
          ? `No sized entries found directly under ${data.root}.`
          : "This server process hasn't recorded a scan root yet this session — run a new scan.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    document.getElementById("treemap-root-label").textContent =
      `${data.root} — ${data.total_bytes_human} total`;
    const svg = document.getElementById("treemap-svg");
    const tooltip = document.getElementById("treemap-tooltip");
    renderTreemap(svg, tooltip, data.nodes);
    renderTreemapLegend(data.nodes);
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load treemap",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadTreemapView,
    });
  }
}

function renderTreemapLegend(nodes) {
  const legend = document.getElementById("treemap-legend");
  legend.innerHTML = "";
  const seen = new Map();
  for (const node of nodes) {
    if (!seen.has(node.category_group)) seen.set(node.category_group, node.category_label);
  }
  for (const [group, label] of seen) {
    const span = document.createElement("span");
    span.className = "rc-legend-swatch";
    span.style.setProperty("--dot-color", categoryColorVar(group));
    span.textContent = label;
    legend.appendChild(span);
  }
}

// --- Review queue --------------------------------------------------------------------------------

const selectedPaths = new Set();
let lastCandidates = [];

async function loadReviewQueue() {
  // Back to the loading state now (as before this panel waited on the warm-up), so it never
  // keeps showing the previous clusters while the cache re-warms.
  const clustersStateEl = document.getElementById("duplicate-review-state");
  document.getElementById("duplicate-review-content").hidden = true;
  renderState(clustersStateEl, "loading", { title: "Loading largest duplicate clusters…" });

  const stateEl = document.getElementById("review-state");
  const contentEl = document.getElementById("review-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading review queue…" });

  const tier = document.getElementById("review-tier-filter").value;
  const category = document.getElementById("review-category-filter").value;
  const params = new URLSearchParams({ tier });
  if (category) params.set("category", category);

  try {
    const data = await readCandidateCache(stateEl, `/api/candidates?${params.toString()}`);
    // After the warm-up, not concurrently with it: the cluster panel reads the same warm cache,
    // and two loaders racing `ensureCandidatesWarm` would each start/poll a warm-up.
    loadDuplicateClusterReview();
    if (!data.has_scan) {
      renderState(stateEl, "empty", {
        title: "No scan yet",
        message: "Run a scan from the bar above to populate the review queue.",
      });
      return;
    }
    lastCandidates = data.candidates;
    if (data.candidates.length === 0) {
      renderState(stateEl, "empty", {
        title: "Nothing matches this filter",
        message: "No candidates in this tier/category. Try “both” tiers or clear the category filter.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    renderCandidateList(data.candidates);
    updateApplyBar();
  } catch (err) {
    loadDuplicateClusterReview(); // its own panel still reports its own state (loading/error)
    renderState(stateEl, "error", {
      title: "Could not load the review queue",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadReviewQueue,
    });
  }
}

async function loadDuplicateClusterReview() {
  const stateEl = document.getElementById("duplicate-review-state");
  const contentEl = document.getElementById("duplicate-review-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading largest duplicate clusters…" });

  try {
    // Draws from the same warm candidate cache as the other views (clusters are computed in the
    // warm-up pass), so it waits for the warm-up instead of triggering its own dedup pass.
    const data = await readCandidateCache(stateEl, "/api/duplicate-clusters/review");
    if (!data.has_scan) {
      renderState(stateEl, "empty", {
        title: "No scan yet",
        message: "Run a scan from the bar above to see the largest duplicate clusters.",
      });
      return;
    }
    if (data.clusters.length === 0) {
      renderState(stateEl, "empty", {
        title: "No duplicate clusters to review",
        message: "Either no exact duplicates were found, or every cluster was excluded because a member sits under a protected path.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    renderDuplicateClusterReview(contentEl, data.clusters);
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load the largest duplicate clusters",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadDuplicateClusterReview,
    });
  }
}

function renderDuplicateClusterReview(container, rows) {
  container.innerHTML = "";
  for (const row of rows) {
    const card = document.createElement("article");
    card.className = "rc-candidate-card";

    const head = document.createElement("div");
    head.className = "rc-candidate-card-head";
    head.innerHTML = `
      <span class="rc-candidate-path">${row.reclaimable_bytes_human} reclaimable (${row.reclaimable_bytes.toLocaleString()} bytes)</span>
      ${
        row.needs_review
          ? '<span class="rc-badge" data-tier="B" title="The kept copy sits in a less durable location than a copy being deleted">Flagged for review</span>'
          : ""
      }
    `;
    card.appendChild(head);

    const rationale = document.createElement("p");
    rationale.className = "rc-candidate-rationale";
    rationale.textContent = row.rationale;
    card.appendChild(rationale);

    card.appendChild(renderClusterTable(row.cluster));
    container.appendChild(card);
  }
}

function renderCandidateList(candidates) {
  const list = document.getElementById("candidate-list");
  list.innerHTML = "";
  for (const candidate of candidates) {
    list.appendChild(renderCandidateCard(candidate));
  }
}

function renderCandidateCard(candidate) {
  const card = document.createElement("article");
  card.className = "rc-candidate-card";

  const head = document.createElement("div");
  head.className = "rc-candidate-card-head";

  const label = document.createElement("label");
  label.className = "rc-checkbox-row";
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.checked = selectedPaths.has(candidate.path);
  checkbox.setAttribute("aria-label", `Select ${candidate.path} for apply`);
  checkbox.addEventListener("change", () => {
    if (checkbox.checked) selectedPaths.add(candidate.path);
    else selectedPaths.delete(candidate.path);
    updateApplyBar();
  });
  const pathSpan = document.createElement("span");
  pathSpan.className = "rc-candidate-path";
  pathSpan.textContent = candidate.path;
  label.appendChild(checkbox);
  label.appendChild(pathSpan);
  head.appendChild(label);

  const badges = document.createElement("div");
  badges.innerHTML = `
    <span class="rc-badge" data-tier="${candidate.tier}">Tier ${candidate.tier}</span>
    <span class="rc-badge" data-kind="heuristic" title="Not a probability — a category label only">
      ${candidate.category_label}
    </span>
  `;
  head.appendChild(badges);
  card.appendChild(head);

  const meta = document.createElement("p");
  meta.className = "rc-candidate-rationale";
  meta.textContent = `${candidate.size_human} (${candidate.size_bytes.toLocaleString()} bytes) — ${candidate.rationale}`;
  card.appendChild(meta);

  if (candidate.rebuild_instruction) {
    const rebuild = document.createElement("p");
    rebuild.className = "rc-candidate-rationale";
    rebuild.textContent = `Rebuild: ${candidate.rebuild_instruction}`;
    card.appendChild(rebuild);
  }

  if (candidate.recovery_cost_note) {
    const cost = document.createElement("p");
    cost.className = "rc-candidate-rationale rc-candidate-recovery-cost";
    cost.textContent = `Recovery cost: ${candidate.recovery_cost_note}`;
    card.appendChild(cost);
  }

  if (candidate.duplicate_cluster) {
    card.appendChild(renderClusterTable(candidate.duplicate_cluster));
  }

  return card;
}

// `cluster.full_hash` is a BLAKE3 hex digest and every other field on this path is a
// server-formatted number/enum — safe to template into innerHTML. `member.path` is a raw
// filesystem path (attacker-controllable: this tool's whole job is walking a real disk, so a
// file/directory literally named e.g. `<img src=x onerror=...>` is real, reachable input) and
// MUST NEVER be interpolated into innerHTML — it goes through `textContent` only, below.
function renderClusterTable(cluster) {
  const table = document.createElement("table");
  table.className = "rc-cluster-table";
  table.innerHTML = `
    <caption>Duplicate cluster (BLAKE3 full-hash match, exact byte-identical) — hash ${cluster.full_hash.slice(0, 12)}…</caption>
    <thead>
      <tr><th scope="col">Path</th><th scope="col">Size</th><th scope="col">Created</th><th scope="col">Status</th></tr>
    </thead>
  `;
  const tbody = document.createElement("tbody");
  for (const member of cluster.members) {
    const row = document.createElement("tr");
    row.dataset.keep = String(member.is_keep);

    const pathCell = document.createElement("td");
    pathCell.className = "rc-candidate-path";
    pathCell.textContent = member.path;
    row.appendChild(pathCell);

    const sizeCell = document.createElement("td");
    sizeCell.textContent = member.size_human;
    row.appendChild(sizeCell);

    const createdCell = document.createElement("td");
    createdCell.textContent = new Date(member.ctime * 1000).toLocaleString();
    row.appendChild(createdCell);

    const statusCell = document.createElement("td");
    if (member.is_keep) {
      const badge = document.createElement("span");
      badge.className = "rc-badge";
      badge.dataset.kind = "heuristic";
      badge.textContent = "Kept — heuristic pick";
      statusCell.appendChild(badge);
    } else {
      statusCell.textContent = "Proposed for removal";
    }
    row.appendChild(statusCell);

    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  return table;
}

export {
  renderRelocateCandidates,
  renderRelocateMoves,
  openRelocateDialog,
  confirmRelocate,
  loadAssistantSetup,
  loadGrowthAlertSettings,
  renderClusterTable,
  renderAISuggestionCard,
  formatEtaSeconds,
  renderScanStatus,
  renderSimpleScanning,
  renderSimpleGroups,
  renderSimpleEmpty,
  buildQuickCleanGroupCard,
  openScanConfirmDialog,
  closeScanConfirmDialog,
  openFullDriveConfirmDialog,
  closeFullDriveConfirmDialog,
  renderSimpleIdle,
  renderSimpleOneClickResult,
  renderSimpleOneClickProgress,
  renderApplyReport,
  ensureCandidatesWarm,
  readCandidateCache,
  loadOverview,
  loadGrowthPanel,
  initGrowthPanel,
  loadDigestPanel,
  loadAlertsPanel,
  showDigestFromLink,
  initBetaReport,
  initDialogKeyboardBehavior,
  simpleGrowthLineText,
  reviewFilterFromLink,
  loadQuickClean,
  loadTreemapView,
  loadReviewQueue,
  loadSimpleResults,
  loadDuplicateClusterReview,
  explainCategory,
  openQuickCleanDialogIfFresh,
  refreshActiveView,
  switchToSafeMode,
  confirmPowerMode,
  loadAutoCleanSettings,
  loadNotificationsSettings,
  describeAutoCleanTask,
  renderTaskHealth,
  loadTaskHealth,
  renderMcpApprovalCard,
};

function updateApplyBar() {
  const countEl = document.getElementById("apply-selected-count");
  const bytesEl = document.getElementById("apply-selected-bytes");
  const selected = lastCandidates.filter((c) => selectedPaths.has(c.path));
  const totalBytes = selected.reduce((sum, c) => sum + c.size_bytes, 0);
  countEl.textContent = String(selected.length);
  bytesEl.textContent = formatFromBytes(totalBytes);
  const previewBtn = document.getElementById("apply-preview-btn");
  const realBtn = document.getElementById("apply-real-btn");
  previewBtn.disabled = selected.length === 0;
  realBtn.disabled = true; // re-enabled only after a fresh preview of the current selection
}

async function runApply(dryRun) {
  const resultEl = document.getElementById("apply-result");
  const method = document.getElementById("apply-method").value;
  const paths = [...selectedPaths];
  if (paths.length === 0) return;

  if (!dryRun) {
    let message = `This will really quarantine ${paths.length} item(s) via ${method}. Continue?`;
    const warning = batchWarningLine(paths.length);
    if (warning) message = `${warning}\n\n${message}`;
    if (!window.confirm(message)) return;
  }

  renderState(resultEl, "loading", { title: dryRun ? "Running dry-run preview…" : "Applying…" });
  try {
    // fix/apply-progress-feedback: POST /api/apply returns 202 immediately and runs in the
    // background — pollUntilDone renders live progress until it completes or fails.
    await api("/api/apply", {
      method: "POST",
      body: JSON.stringify({ tier: "both", paths, method, dry_run: dryRun }),
    });
    const status = await pollUntilDone("/api/apply/status", resultEl);
    if (status.status === "failed") {
      throw new ApiError(status.error || "apply failed", 500);
    }
    renderApplyReport(resultEl, status.result);
    if (dryRun) document.getElementById("apply-real-btn").disabled = false;
    if (!dryRun) {
      selectedPaths.clear();
      loadReviewQueue();
    }
  } catch (err) {
    renderState(resultEl, "error", { title: "Apply failed", message: err.message });
  }
}

// Same house rule as renderQuickCleanResult above: recycle_bin/vault are both moves
// (recoverable), never described as "freed"; only direct_delete really frees the space
// immediately. Advanced mode's Review Queue apply lets the user pick the quarantine method
// (see the #apply-method dropdown), so this has to branch the same way Simple mode already does.
//
// P0 residual-gap fix (2026-08, Z5): the old code's third branch was a bare `else`, so ANY
// method value it didn't recognize — not just the real `direct_delete` — silently fell through
// to "permanently freed." `QuarantineMethod` (src/reclaim/executor.py) is a closed 3-value
// Python Literal today, but a future 4th value added there with no matching frontend update
// would have been mislabeled as "freed" with nothing to catch it — the exact silent-wrong-
// answer shape this whole engagement exists to close. `direct_delete` now has its own explicit
// branch; anything else (including a genuinely unrecognized method) gets a neutral, honest
// phrase that commits to no specific outcome, rather than an unverified "freed" claim.
function applyReportBytesPhrase(report) {
  // B7: `bytes_freed` is genuinely freed space (direct delete / synchronously purged);
  // `bytes_moved` is a recoverable Recycle Bin / vault move whose space is still held. They are
  // phrased separately, from the report's own fields, never inferred from `report.method`.
  const freed = report.bytes_freed || 0;
  const moved = report.bytes_moved || 0;
  const freedText = `${report.bytes_freed_human} (${freed.toLocaleString()} bytes)`;
  const movedText = `${report.bytes_moved_human} (${moved.toLocaleString()} bytes)`;
  const knownMethod =
    report.method === "recycle_bin" || report.method === "vault" || report.method === "direct_delete";
  if (!knownMethod) {
    const total = freed + moved;
    return report.apply
      ? `${total.toLocaleString()} bytes processed (unrecognized method "${report.method}" — outcome not confirmed).`
      : `${total.toLocaleString()} bytes would be processed (unrecognized method "${report.method}" — outcome not confirmed).`;
  }
  const parts = [];
  if (moved > 0) {
    if (report.method === "recycle_bin") {
      parts.push(
        report.apply
          ? `${movedText} moved to the Recycle Bin — empty the Recycle Bin to free the space.`
          : `${movedText} would be moved to the Recycle Bin.`
      );
    } else {
      parts.push(
        report.apply
          ? `${movedText} moved to the ${APP_NAME} vault — restorable from the Quarantine & Restore ` +
              "tab; the space is held until purged."
          : `${movedText} would be moved to the ${APP_NAME} vault.`
      );
    }
  }
  if (freed > 0) {
    parts.push(report.apply ? `${freedText} permanently freed.` : `${freedText} would be permanently freed.`);
  }
  if (parts.length === 0) {
    return report.apply ? "No space was moved or freed." : "No space would be moved or freed.";
  }
  return parts.join(" ");
}

function applyItemLine(item) {
  if (item.vault_copy_note) return `PARTLY REMOVED: ${item.path} — ${item.vault_copy_note}`;
  return item.skip_reason
    ? `SKIPPED: ${item.path} — ${item.skip_reason}`
    : `FAILED: ${item.path} — ${item.error}`;
}

function renderApplyReport(container, report) {
  container.innerHTML = "";
  const panel = document.createElement("div");
  panel.className = "rc-state-panel";
  panel.dataset.kind = report.apply ? "success" : "info";
  panel.setAttribute("role", "status");

  const heading = document.createElement("strong");
  heading.textContent = report.apply
    ? `Applied — batch ${report.batch_id}`
    : `Dry-run preview — batch ${report.batch_id} (nothing on disk was touched)`;
  panel.appendChild(heading);

  const summary = document.createElement("p");
  summary.style.margin = "0";
  summary.textContent =
    `${report.files_succeeded}/${report.files_processed} succeeded, ` +
    `${report.files_failed} failed — ${applyReportBytesPhrase(report)}`;
  panel.appendChild(summary);

  if (report.category_breakdown.length > 0) {
    const list = document.createElement("ul");
    for (const entry of report.category_breakdown) {
      const li = document.createElement("li");
      const breakdownParts = [];
      if ((entry.bytes_freed || 0) > 0) breakdownParts.push(`${entry.bytes_freed_human} freed`);
      if ((entry.bytes_moved || 0) > 0) {
        breakdownParts.push(`${entry.bytes_moved_human} moved (not yet freed)`);
      }
      if (breakdownParts.length === 0) breakdownParts.push(`${entry.bytes_freed_human} freed`);
      li.textContent = `${entry.category_label}: ${entry.count} item(s), ${breakdownParts.join(", ")}`;
      list.appendChild(li);
    }
    panel.appendChild(list);
  }

  if (report.disk_free_delta_bytes !== null && report.disk_free_delta_bytes !== undefined) {
    const disk = document.createElement("p");
    disk.textContent = `Measured disk free: before ${report.disk_free_before_bytes.toLocaleString()} bytes, after ${report.disk_free_after_bytes.toLocaleString()} bytes, delta ${report.disk_free_delta_bytes.toLocaleString()} bytes.`;
    panel.appendChild(disk);
  }

  const failures = report.items.filter((item) => !item.succeeded || item.vault_copy_note);
  if (failures.length > 0) {
    const failList = document.createElement("ul");
    for (const item of failures) {
      const li = document.createElement("li");
      li.textContent = applyItemLine(item);
      failList.appendChild(li);
    }
    panel.appendChild(failList);
  }

  container.appendChild(panel);
}

function initReviewQueue() {
  document.getElementById("review-tier-filter").addEventListener("change", loadReviewQueue);
  document.getElementById("review-category-filter").addEventListener("change", loadReviewQueue);
  document.getElementById("apply-preview-btn").addEventListener("click", () => runApply(true));
  document.getElementById("apply-real-btn").addEventListener("click", () => runApply(false));
}

// --- AI Suggestions (recommend-only; ADR-0025) ---------------------------------------------------
//
// Clearly separate from the deterministic Quick Clean / Review Queue flows: this view's apply
// bar sends selected paths to the exact same `/api/apply` every other apply path uses (see
// `runAIApply` below) -- there is no second, AI-specific apply mechanism. Every raw filesystem
// path here (member.path) is rendered via `textContent`/`dataset` only, mirroring
// `renderClusterTable`'s XSS-safe discipline -- a file literally named `<img onerror=...>` is
// real, reachable input for this tool.

let aiPollHandle = null;
const aiSelectedPaths = new Set();

async function loadAISuggestions() {
  const stateEl = document.getElementById("ai-suggestions-state");
  const contentEl = document.getElementById("ai-suggestions-content");
  const analyzeBtn = document.getElementById("ai-analyze-btn");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Checking AI availability…" });

  let status;
  try {
    status = await api("/api/ai/status");
  } catch (err) {
    analyzeBtn.disabled = true;
    renderState(stateEl, "error", {
      title: "Could not reach the AI status endpoint",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadAISuggestions,
    });
    return;
  }

  if (status.status === "unavailable") {
    analyzeBtn.disabled = true;
    renderState(stateEl, "unavailable", {
      title: "AI features aren't installed",
      message: status.unavailable_reason,
    });
    return;
  }

  analyzeBtn.disabled = false;

  if (status.status === "running") {
    renderState(stateEl, "loading", {
      title: "Analyzing with AI…",
      message:
        "This can take a while the first time (image hashing, document text extraction, and " +
        "— if installed — a one-time model download).",
    });
    if (!aiPollHandle) aiPollHandle = setInterval(pollAIStatus, 2000);
    return;
  }
  if (aiPollHandle) {
    clearInterval(aiPollHandle);
    aiPollHandle = null;
  }

  if (status.status === "idle") {
    renderState(stateEl, "empty", {
      title: "No AI analysis yet",
      message:
        'Run a scan, then click "Analyze with AI" to look for near-duplicate photos, possible ' +
        "document drafts, screenshot bursts, and similar-scene photo groups.",
    });
    return;
  }

  if (status.status === "failed") {
    renderState(stateEl, "error", {
      title: "AI analysis failed",
      message: status.error || "Unknown error.",
      actionLabel: "Try again",
      onAction: startAIAnalysis,
    });
    return;
  }

  await loadAISuggestionsList(status);
}

async function pollAIStatus() {
  const status = await api("/api/ai/status").catch(() => null);
  if (!status || status.status === "running") return;
  clearInterval(aiPollHandle);
  aiPollHandle = null;
  loadAISuggestions();
}

async function startAIAnalysis() {
  const analyzeBtn = document.getElementById("ai-analyze-btn");
  const stateEl = document.getElementById("ai-suggestions-state");
  analyzeBtn.disabled = true;
  try {
    await api("/api/ai/analyze", { method: "POST" });
  } catch (err) {
    analyzeBtn.disabled = false;
    renderState(stateEl, "error", {
      title: "Could not start AI analysis",
      message: err.message,
      actionLabel: "Try again",
      onAction: startAIAnalysis,
    });
    return;
  }
  loadAISuggestions();
}

async function loadAISuggestionsList(status) {
  const stateEl = document.getElementById("ai-suggestions-state");
  const contentEl = document.getElementById("ai-suggestions-content");
  const staleNote = document.getElementById("ai-suggestions-stale-note");
  try {
    const data = await api("/api/ai/suggestions");
    if (data.suggestions.length === 0) {
      renderState(stateEl, "empty", {
        title: "No AI suggestions found",
        message:
          "The last analysis didn't find any near-duplicate photos, draft documents, " +
          "screenshot bursts, or similar-scene groups in this scan.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    staleNote.hidden = !data.stale;
    renderAISuggestionsList(data.suggestions);
    updateAIApplyBar();
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load AI suggestions",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadAISuggestions,
    });
  }
}

// `suggestion.headline`/`detail_lines`/`browse_only_note`/`technical_detail` are all fixed,
// server-authored prose from `reclaim.ai.presentation` (no user/filesystem data interpolated
// into them) -- safe as plain text via `textContent`. Every `member.path` below is a raw
// filesystem path and is rendered via `textContent` ONLY, never innerHTML.
function renderAISuggestionsList(suggestions) {
  const list = document.getElementById("ai-suggestions-list");
  list.innerHTML = "";
  for (const suggestion of suggestions) {
    list.appendChild(renderAISuggestionCard(suggestion));
  }
}

function renderAISuggestionCard(suggestion) {
  const card = document.createElement("article");
  card.className = "rc-candidate-card";
  card.dataset.track = suggestion.track;

  const head = document.createElement("div");
  head.className = "rc-candidate-card-head";
  const heading = document.createElement("strong");
  heading.textContent = suggestion.headline;
  head.appendChild(heading);
  if (!suggestion.is_suggestion) {
    const badge = document.createElement("span");
    badge.className = "rc-badge";
    badge.dataset.kind = "heuristic";
    badge.textContent = "Browse only";
    head.appendChild(badge);
  }
  card.appendChild(head);

  for (const line of suggestion.detail_lines) {
    const p = document.createElement("p");
    p.className = "rc-candidate-rationale";
    p.textContent = line;
    card.appendChild(p);
  }

  if (suggestion.browse_only_note) {
    const note = document.createElement("p");
    note.className = "rc-candidate-rationale rc-ai-browse-only-note";
    note.textContent = suggestion.browse_only_note;
    card.appendChild(note);
  }

  card.appendChild(renderAIMemberList(suggestion));

  const details = document.createElement("details");
  details.className = "rc-ai-technical-detail";
  const summary = document.createElement("summary");
  summary.textContent = "Technical detail";
  details.appendChild(summary);
  const detailText = document.createElement("p");
  detailText.textContent = suggestion.technical_detail;
  details.appendChild(detailText);
  card.appendChild(details);

  return card;
}

// SEMANTIC_IMAGE clusters get NO checkbox, NO apply affordance at all -- structural, not just a
// visual convention: this function never even constructs a checkbox element for that track, so
// there is nothing for a future change to accidentally leave clickable (ADR-0025 decision 6/7).
function renderAIMemberList(suggestion) {
  const allowSelection = suggestion.track !== "semantic_image";
  const list = document.createElement("ul");
  list.className = "rc-ai-member-list";

  for (const member of suggestion.members) {
    const li = document.createElement("li");
    li.className = "rc-ai-member-row";

    if (allowSelection) {
      const label = document.createElement("label");
      label.className = "rc-checkbox-row";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = aiSelectedPaths.has(member.path);
      checkbox.setAttribute("aria-label", `Select ${member.path} for apply`);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) aiSelectedPaths.add(member.path);
        else aiSelectedPaths.delete(member.path);
        updateAIApplyBar();
      });
      const pathSpan = document.createElement("span");
      pathSpan.className = "rc-candidate-path";
      pathSpan.textContent = member.path;
      label.appendChild(checkbox);
      label.appendChild(pathSpan);
      li.appendChild(label);
    } else {
      const pathSpan = document.createElement("span");
      pathSpan.className = "rc-candidate-path";
      pathSpan.textContent = member.path;
      li.appendChild(pathSpan);
    }

    const meta = document.createElement("span");
    meta.className = "rc-ai-member-meta";
    meta.textContent =
      member.position !== null && member.position !== undefined
        ? `${member.size_human} — position ${member.position + 1}`
        : member.size_human;
    li.appendChild(meta);

    if (member.is_recommended_keep) {
      const badge = document.createElement("span");
      badge.className = "rc-badge";
      badge.dataset.kind = "heuristic";
      badge.textContent = "Recommended keep";
      li.appendChild(badge);
    }

    list.appendChild(li);
  }
  return list;
}

function updateAIApplyBar() {
  document.getElementById("ai-apply-selected-count").textContent = String(aiSelectedPaths.size);
  document.getElementById("ai-apply-preview-btn").disabled = aiSelectedPaths.size === 0;
  document.getElementById("ai-apply-real-btn").disabled = true; // re-enabled only after a
  // fresh preview of the current selection, same discipline as the Review Queue's apply bar.
}

async function runAIApply(dryRun) {
  const resultEl = document.getElementById("ai-apply-result");
  const paths = [...aiSelectedPaths];
  if (paths.length === 0) return;

  if (!dryRun) {
    let message = `This will really apply ${paths.length} selected item(s). Continue?`;
    const warning = batchWarningLine(paths.length);
    if (warning) message = `${warning}\n\n${message}`;
    if (!window.confirm(message)) return;
  }

  renderState(resultEl, "loading", { title: dryRun ? "Running dry-run preview…" : "Applying…" });
  try {
    // Sent to the exact same /api/apply every other apply path uses -- an AI-suggested,
    // explicitly-selected path is safety-validated independently there (ADR-0025 decision 6),
    // never a separate AI-only apply mechanism. fix/apply-progress-feedback: same background-
    // task + polling pattern as runApply above.
    await api("/api/apply", {
      method: "POST",
      body: JSON.stringify({ tier: "both", paths, method: "vault", dry_run: dryRun }),
    });
    const status = await pollUntilDone("/api/apply/status", resultEl);
    if (status.status === "failed") {
      throw new ApiError(status.error || "apply failed", 500);
    }
    renderApplyReport(resultEl, status.result);
    if (dryRun) document.getElementById("ai-apply-real-btn").disabled = false;
    if (!dryRun) {
      aiSelectedPaths.clear();
      loadAISuggestions();
    }
  } catch (err) {
    renderState(resultEl, "error", { title: "Apply failed", message: err.message });
  }
}

function initAISuggestions() {
  document.getElementById("ai-analyze-btn").addEventListener("click", startAIAnalysis);
  document.getElementById("ai-apply-preview-btn").addEventListener("click", () => runAIApply(true));
  document.getElementById("ai-apply-real-btn").addEventListener("click", () => runAIApply(false));
}

// --- Quarantine / restore ------------------------------------------------------------------------

async function loadQuarantineView() {
  const stateEl = document.getElementById("quarantine-state");
  const contentEl = document.getElementById("quarantine-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading quarantine batches…" });

  try {
    const data = await api("/api/quarantine");
    if (data.batches.length === 0) {
      renderState(stateEl, "empty", {
        title: "No quarantined batches yet",
        message: "Apply Tier A/B candidates from the Review Queue to see batches here.",
      });
      return;
    }
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    renderBatchList(data.batches);
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load quarantine batches",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadQuarantineView,
    });
  }
}

export function renderBatchList(batches) {
  const list = document.getElementById("batch-list");
  list.innerHTML = "";
  for (const batch of batches) {
    const card = document.createElement("article");
    card.className = "rc-batch-card";

    const head = document.createElement("div");
    head.className = "rc-batch-head";
    head.innerHTML = `
      <div>
        <span class="rc-batch-id">${batch.batch_id}</span> — ${batch.method} —
        ${new Date(batch.quarantined_at * 1000).toLocaleString()}
      </div>
      <div>${batch.item_count} item(s), ${batch.bytes_total_human}, ${batch.restored_count} restored</div>
    `;
    card.appendChild(head);

    const restoreBtn = document.createElement("button");
    restoreBtn.type = "button";
    restoreBtn.className = "rc-btn rc-btn-secondary";
    const left = batch.left_count ?? batch.item_count - batch.restored_count;
    const withoutGit = batch.without_git_count ?? 0;
    restoreBtn.textContent =
      withoutGit === 0 ? "Restore batch" : left === 0 ? "Connect git again" : "Restore the rest and connect git again";
    restoreBtn.disabled = !batch.can_restore || (left === 0 && withoutGit === 0);
    restoreBtn.addEventListener("click", () => restoreBatch(batch.batch_id));
    card.appendChild(restoreBtn);

    if (!batch.can_restore) {
      const blocked = document.createElement("p");
      blocked.className = "rc-restore-blocked";
      blocked.textContent = batch.restore_blocked_reason;
      card.appendChild(blocked);
    }

    for (const item of batch.items ?? []) {
      for (const text of [item.note, item.git_note].filter(Boolean)) {
        const note = document.createElement("p");
        note.className = "rc-restore-blocked";
        note.textContent = `${item.original_path}: ${text}`;
        card.appendChild(note);
      }
    }

    list.appendChild(card);
  }
}

// A restore can finish with some items still in the vault: say which and why. It has its own
// place, so a reload of the list does not take it away; the next restore does.
export function renderRestoreFailures(report) {
  const items = report?.items ?? [];
  const failed = items.filter((item) => !item.succeeded && !item.restore_unsupported);
  const noted = items.filter((item) => item.succeeded && item.note);
  const box = document.getElementById("restore-failures");
  box.replaceChildren();
  for (const item of items.filter((each) => each.incomplete)) {
    const note = document.createElement("p");
    note.className = "rc-restore-blocked";
    note.textContent = `${item.original_path}: ${item.incomplete}`;
    box.appendChild(note);
  }
  listRestoreItems(box, failed, (n) => (n === 1 ? "1 item" : `${n.toLocaleString()} items`) + " could not be restored:", "error");
  listRestoreItems(box, noted, (n) => (n === 1 ? "1 folder is" : `${n.toLocaleString()} folders are`) + " back, but not everything worked:", "note");
}

function listRestoreItems(box, found, titleFor, field) {
  if (found.length === 0) return;
  const title = document.createElement("p");
  title.className = "rc-restore-blocked";
  title.textContent = titleFor(found.length);
  const list = document.createElement("ul");
  for (const item of found.slice(0, 10)) {
    const row = document.createElement("li");
    row.textContent = `${item.path ?? item.original_path}: ${item[field]}`;
    list.appendChild(row);
  }
  box.append(title, list);
  if (found.length > 10) {
    const more = document.createElement("p");
    more.textContent = `and ${(found.length - 10).toLocaleString()} more.`;
    box.appendChild(more);
  }
}

async function restoreBatch(batchId) {
  const stateEl = document.getElementById("quarantine-state");
  const contentEl = document.getElementById("quarantine-content");
  try {
    // fix/apply-progress-feedback: POST /api/restore/{batch_id} returns 202 immediately and
    // runs in the background — pollUntilDone renders live progress (this view's loading state)
    // in place of the batch list until the restore completes or fails.
    await api(`/api/restore/${encodeURIComponent(batchId)}`, { method: "POST" });
    renderRestoreFailures(null);
    contentEl.hidden = true;
    const status = await pollUntilDone("/api/restore/status", stateEl);
    if (status.status === "failed") {
      throw new ApiError(status.error || "restore failed", 500);
    }
    renderRestoreFailures(status.result);
    loadQuarantineView();
  } catch (err) {
    renderState(stateEl, "error", {
      title: `Restore failed for ${batchId}`,
      message: err.message,
      actionLabel: "Back to quarantine",
      onAction: loadQuarantineView,
    });
    contentEl.hidden = true;
  }
}

// --- Settings: per-category enable/disable toggles (P0-2 fix, 2026-08 audit), plus R2's
// Anthropic API key status (see loadAnthropicKeyStatus below) -- both live under the same
// Settings tab, so the one VIEW_LOADERS.settings entry refreshes both on tab activation. --------

async function loadSettingsView() {
  const stateEl = document.getElementById("settings-state");
  const contentEl = document.getElementById("settings-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", { title: "Loading settings…" });

  try {
    const data = await api("/api/settings/categories");
    if (data.categories.length === 0) {
      renderState(stateEl, "empty", {
        title: "No categories to configure",
        message: "This build defines no cleanup categories.",
      });
    } else {
      stateEl.innerHTML = "";
      contentEl.hidden = false;
      renderSettingsCategories(data.categories);
    }
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load settings",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadSettingsView,
    });
  }

  // Independent of the category-toggle fetch above (separate endpoint, separate status element)
  // -- fire-and-forget, same "non-fatal status refresh" posture as loadModeStatus elsewhere.
  loadExclusionSettings();
  loadAnthropicKeyStatus();
  loadNotificationsSettings();
  loadGrowthAlertSettings();
  loadAssistantSetup();
  loadAutoCleanSettings();
}

// --- ADR-0059: excluded folders. Paths are only ever set as text. -------------------------------

// What a change did, in the words shown under the list.
export function describeExclusionChange(data, removed) {
  const parts = [];
  if (removed) {
    parts.push(
      data.covered_by
        ? `Removed from the list. ${data.folder} stays excluded because of ${data.covered_by}.`
        : `${data.folder} is no longer excluded. Scans and cleans will look inside it again.`,
    );
    if (data.real_place) {
      parts.push(`It leads to ${data.real_place}; that folder is no longer excluded.`);
    }
  } else {
    parts.push(
      data.changed
        ? `${data.folder} is now excluded.`
        : `${data.folder} was already excluded by ${data.covered_by}. Nothing was changed.`,
    );
    if (data.real_place) {
      parts.push(`The folder is really at ${data.real_place}; that is excluded too.`);
    }
  }
  return [...parts, ...(data.notes ?? [])].join(" ");
}

function setExclusionStatus(text, isError = false) {
  const statusEl = document.getElementById("exclusions-status");
  statusEl.className = isError ? "rc-settings-card-status rc-form-error" : "rc-settings-card-status";
  statusEl.textContent = text;
}

function setExclusionFormEnabled(enabled) {
  document.getElementById("exclusions-input").disabled = !enabled;
  document.getElementById("exclusions-add-btn").disabled = !enabled;
}

function renderExclusions(data) {
  const stateEl = document.getElementById("exclusions-state");
  const list = document.getElementById("exclusions-list");
  const locked = Boolean(data.problem);
  stateEl.innerHTML = "";
  if (locked) {
    renderState(stateEl, "error", {
      title: "The list cannot be changed right now",
      message: data.problem,
      actionLabel: "Retry",
      onAction: loadExclusionSettings,
    });
  } else if (data.entries.length === 0) {
    renderState(stateEl, "empty", {
      title: "No excluded folders",
      message: "Add a folder below.",
    });
  }
  list.innerHTML = "";
  for (const entry of data.entries) {
    const item = document.createElement("li");
    const name = document.createElement("span");
    name.className = "rc-exclusion-path";
    name.textContent = entry.is_name ? `Any folder named like "${entry.shown}"` : entry.shown;
    item.appendChild(name);
    if (entry.removable) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "rc-btn rc-btn-secondary";
      button.textContent = "Remove";
      button.setAttribute("aria-label", `Remove ${entry.shown} from the excluded folders`);
      button.disabled = locked;
      button.addEventListener("click", () => removeExclusion(entry, button));
      item.appendChild(button);
    } else {
      const note = document.createElement("span");
      note.className = "rc-meta";
      note.textContent = "Set in config.toml";
      item.appendChild(note);
    }
    list.appendChild(item);
  }
  setExclusionFormEnabled(!locked);
}

export async function loadExclusionSettings() {
  const stateEl = document.getElementById("exclusions-state");
  const form = document.getElementById("exclusions-form");
  if (!form) return;
  if (!form.dataset.listenerAttached) {
    form.dataset.listenerAttached = "true";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      addExclusion();
    });
  }
  setExclusionFormEnabled(false);
  document.getElementById("exclusions-list").innerHTML = "";
  setExclusionStatus("");
  renderState(stateEl, "loading", { title: "Loading excluded folders…" });
  try {
    renderExclusions(await api("/api/settings/exclusions"));
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not load the excluded folders",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadExclusionSettings,
    });
  }
}

// From Simple mode, which has no Settings tab: the list must be in reach before the first scan.
export function openExclusionSettings() {
  if (document.documentElement.getAttribute("data-mode") !== "advanced") toggleDashboardMode();
  activateTab("settings");
  const heading = document.getElementById("exclusions-heading");
  heading.scrollIntoView({ block: "center" });
  heading.focus({ preventScroll: true });
}

async function addExclusion() {
  const input = document.getElementById("exclusions-input");
  // Sent as typed: trim() would also take a no-break space, which can be part of a folder's name.
  const path = input.value;
  if (!path.trim()) {
    setExclusionStatus("Type the full path of a folder, for example D:\\Photos.", true);
    input.focus();
    return;
  }
  setExclusionFormEnabled(false);
  setExclusionStatus("Saving…");
  try {
    const data = await api("/api/settings/exclusions", {
      method: "POST",
      body: JSON.stringify({ path }),
    });
    input.value = "";
    renderExclusions(data);
    setExclusionStatus(describeExclusionChange(data, false));
  } catch (err) {
    setExclusionFormEnabled(true);
    setExclusionStatus(err.message, true);
  }
  input.focus();
}

async function removeExclusion(entry, button) {
  const sure = window.confirm(
    `Stop excluding ${entry.shown}?\n\nScans and cleans will look inside it again.`,
  );
  if (!sure) return;
  button.disabled = true;
  setExclusionStatus("Saving…");
  try {
    const data = await api("/api/settings/exclusions/remove", {
      method: "POST",
      body: JSON.stringify({ entry: entry.entry }),
    });
    renderExclusions(data);
    setExclusionStatus(describeExclusionChange(data, true));
    // the row and its button are gone: keep the keyboard in the panel
    document.getElementById("exclusions-input").focus();
  } catch (err) {
    button.disabled = false;
    setExclusionStatus(err.message, true);
  }
}

// --- BH5 (2026-08-26 audit): low disk space alert toggle -- R5 shipped with no way for a real
// user to turn this on at all (no config.default.toml section, no UI). Same
// fetch/render/toggle-with-optimistic-rollback shape as the category cards above. ---------------

async function loadNotificationsSettings() {
  const checkbox = document.getElementById("notifications-enabled-checkbox");
  const toggleText = document.getElementById("notifications-enabled-text");
  const thresholdNote = document.getElementById("notifications-threshold-note");
  const statusEl = document.getElementById("notifications-status");
  if (!checkbox) return;
  try {
    const data = await api("/api/settings/notifications");
    checkbox.checked = data.enabled;
    toggleText.textContent = data.enabled ? "On" : "Off";
    thresholdNote.textContent = `Fires when the system drive is at or above ${data.disk_threshold_percent}% used. Edit disk_threshold_percent in config.toml to change it.`;
    checkbox.disabled = false;
  } catch (err) {
    statusEl.className = "rc-settings-card-status rc-form-error";
    statusEl.textContent = `Could not load: ${err.message}`;
  }
  // loadSettingsView re-runs this on every Settings-tab activation. The category cards avoid a
  // stale/duplicate listener by fully destroying and recreating their DOM nodes each load; this
  // panel's checkbox is static markup instead, so attach the listener exactly once per element
  // (a dataset flag, not `{once: true}` -- the latter would also strip the listener after the
  // FIRST real user click, silently breaking every toggle after that within the same page load).
  if (!checkbox.dataset.listenerAttached) {
    checkbox.dataset.listenerAttached = "true";
    checkbox.addEventListener("change", () => {
      toggleText.textContent = checkbox.checked ? "On" : "Off";
      updateNotificationsSetting(checkbox, toggleText, statusEl);
    });
  }
}

// The change was saved, but the Windows task did not follow: say so, and leave the switch alone.
function showTaskProblem(statusEl, problem) {
  statusEl.className = problem ? "rc-settings-card-status rc-form-error" : "rc-settings-card-status";
  statusEl.textContent = problem || "";
}

async function updateNotificationsSetting(checkbox, toggleText, statusEl) {
  const nextEnabled = checkbox.checked;
  checkbox.disabled = true;
  statusEl.className = "rc-settings-card-status";
  statusEl.textContent = "Saving…";
  try {
    const data = await api("/api/settings/notifications", {
      method: "POST",
      body: JSON.stringify({ enabled: nextEnabled }),
    });
    showTaskProblem(statusEl, data.task_problem);
  } catch (err) {
    checkbox.checked = !nextEnabled;
    toggleText.textContent = checkbox.checked ? "On" : "Off";
    statusEl.className = "rc-settings-card-status rc-form-error";
    statusEl.textContent = `Could not save: ${err.message}`;
  } finally {
    checkbox.disabled = false;
  }
}

// --- Opt-in growth-anomaly alert (ADR-0046 addendum 2026-11-02). Same fetch/render/toggle-with-
// rollback shape as the notifications toggle above; the GET also says whether history collection
// ([growth] enabled) is on, because the alert cannot fire without it. ---------------------------

async function loadGrowthAlertSettings() {
  const checkbox = document.getElementById("growth-alert-enabled-checkbox");
  const toggleText = document.getElementById("growth-alert-enabled-text");
  const collectionNote = document.getElementById("growth-alert-collection-note");
  const statusEl = document.getElementById("growth-alert-status");
  if (!checkbox) return;
  try {
    const data = await api("/api/settings/growth-alert");
    checkbox.checked = data.enabled;
    toggleText.textContent = data.enabled ? "On" : "Off";
    collectionNote.textContent = data.collection_enabled
      ? ""
      : "Collection of folder sizes is turned off in config.toml, so this alert cannot fire.";
    statusEl.className = "rc-settings-card-status";
    statusEl.textContent = "";
    checkbox.disabled = false;
  } catch (err) {
    statusEl.className = "rc-settings-card-status rc-form-error";
    statusEl.textContent = `Could not load: ${err.message}`;
  }
  // Static markup re-used on every Settings activation: attach the listener once (see
  // loadNotificationsSettings for why a dataset flag and not `{once: true}`).
  if (!checkbox.dataset.listenerAttached) {
    checkbox.dataset.listenerAttached = "true";
    checkbox.addEventListener("change", () => {
      toggleText.textContent = checkbox.checked ? "On" : "Off";
      updateGrowthAlertSetting(checkbox, toggleText, statusEl);
    });
  }
}

async function updateGrowthAlertSetting(checkbox, toggleText, statusEl) {
  const nextEnabled = checkbox.checked;
  checkbox.disabled = true;
  statusEl.className = "rc-settings-card-status";
  statusEl.textContent = "Saving…";
  try {
    await api("/api/settings/growth-alert", {
      method: "POST",
      body: JSON.stringify({ enabled: nextEnabled }),
    });
    statusEl.textContent = "";
  } catch (err) {
    checkbox.checked = !nextEnabled;
    toggleText.textContent = checkbox.checked ? "On" : "Off";
    statusEl.className = "rc-settings-card-status rc-form-error";
    statusEl.textContent = `Could not save: ${err.message}`;
  } finally {
    checkbox.disabled = false;
  }
}

// --- ADR-0034: weekly auto-clean toggle. Same fetch/render/toggle-with-rollback shape as the
// notifications toggle above; the task facts shown under it come from a live Task Scheduler
// query, so "on" with no task (or a task left behind while off) is visible, not hidden. ---------

// The API sends ISO-8601 (locale-independent); format with the viewer's own locale here.
function formatTaskTime(iso) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? String(iso) : date.toLocaleString();
}

function describeAutoCleanTask(data) {
  if (data.task_registered === null) return "Saved. Windows did not say how the scheduled task is doing.";
  if (!data.task_registered) {
    return data.enabled
      ? "Turned on, but no scheduled task was found. Switch it off and on again to re-create it."
      : "No weekly task is scheduled.";
  }
  const parts = [`Scheduled task: ${data.task_state || "unknown state"}`];
  parts.push(data.last_run_time ? `last run ${formatTaskTime(data.last_run_time)}` : "has not run yet");
  if (data.last_run_time && data.last_result !== null && data.last_result !== 0) {
    parts.push(`last result code ${data.last_result}`);
  }
  if (data.next_run_time) parts.push(`next run ${formatTaskTime(data.next_run_time)}`);
  return parts.join(" · ") + ".";
}

async function loadAutoCleanSettings() {
  const checkbox = document.getElementById("autoclean-enabled-checkbox");
  const taskNote = document.getElementById("autoclean-task-note");
  const statusEl = document.getElementById("autoclean-status");
  if (!checkbox) return;
  taskNote.textContent = "Checking the scheduled task…";
  try {
    const data = await api("/api/settings/autoclean");
    checkbox.checked = data.enabled;
    taskNote.textContent = describeAutoCleanTask(data);
    statusEl.className = "rc-settings-card-status";
    statusEl.textContent = "";
    checkbox.disabled = false;
  } catch (err) {
    taskNote.textContent = "";
    statusEl.className = "rc-settings-card-status rc-form-error";
    statusEl.textContent = `Could not load: ${err.message}`;
  }
  // Static markup, re-entered on every Settings activation: attach the listener exactly once
  // (see loadNotificationsSettings for why a dataset flag and not `{once: true}`).
  if (!checkbox.dataset.listenerAttached) {
    checkbox.dataset.listenerAttached = "true";
    checkbox.addEventListener("change", () => {
      updateAutoCleanSetting(checkbox, taskNote, statusEl);
    });
  }
}

async function updateAutoCleanSetting(checkbox, taskNote, statusEl) {
  const nextEnabled = checkbox.checked;
  checkbox.disabled = true;
  statusEl.className = "rc-settings-card-status";
  statusEl.textContent = nextEnabled ? "Scheduling…" : "Removing the scheduled task…";
  try {
    const data = await api("/api/settings/autoclean", {
      method: "POST",
      body: JSON.stringify({ enabled: nextEnabled }),
    });
    taskNote.textContent = describeAutoCleanTask(data);
    showTaskProblem(statusEl, data.task_problem);
  } catch (err) {
    // The server rolls the setting back when it cannot register the task (e.g. a non-installed
    // build), so mirror that here rather than leaving the box ticked.
    checkbox.checked = !nextEnabled;
    statusEl.className = "rc-settings-card-status rc-form-error";
    statusEl.textContent = `Could not save: ${err.message}`;
  } finally {
    checkbox.disabled = false;
  }
}

function renderSettingsCategories(categories) {
  const grid = document.getElementById("settings-category-grid");
  grid.innerHTML = "";
  for (const category of categories) {
    grid.appendChild(renderSettingsCard(category));
  }
}

function renderSettingsCard(category) {
  const card = document.createElement("article");
  card.className = "rc-category-card rc-settings-card";
  card.style.borderLeftColor = categoryColorVar(category.category_group);

  const head = document.createElement("div");
  head.className = "rc-settings-card-head";
  head.innerHTML = `<h3>${category.category_label}</h3>`;

  const toggleLabel = document.createElement("label");
  toggleLabel.className = "rc-checkbox-row";
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.checked = category.enabled;
  checkbox.setAttribute("aria-label", `Turn ${category.category_label} on or off`);
  const toggleText = document.createElement("span");
  toggleText.textContent = category.enabled ? "On" : "Off";
  toggleLabel.appendChild(checkbox);
  toggleLabel.appendChild(toggleText);
  head.appendChild(toggleLabel);
  card.appendChild(head);

  const description = document.createElement("p");
  description.className = "rc-meta";
  description.textContent = category.description;
  card.appendChild(description);

  if (category.forced_off_in_safe_mode) {
    const note = document.createElement("span");
    note.className = "rc-badge";
    note.dataset.tier = "B";
    note.textContent = "No effect until you switch to Power mode";
    card.appendChild(note);
  }

  const status = document.createElement("p");
  status.className = "rc-settings-card-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  card.appendChild(status);

  checkbox.addEventListener("change", () => {
    toggleText.textContent = checkbox.checked ? "On" : "Off";
    updateCategorySetting(category.category_group, checkbox, toggleText, status);
  });

  return card;
}

async function updateCategorySetting(group, checkbox, toggleText, statusEl) {
  const nextEnabled = checkbox.checked;
  checkbox.disabled = true;
  statusEl.className = "rc-settings-card-status";
  statusEl.textContent = "Saving…";
  try {
    await api(`/api/settings/categories/${encodeURIComponent(group)}`, {
      method: "POST",
      body: JSON.stringify({ enabled: nextEnabled }),
    });
    statusEl.textContent = "";
  } catch (err) {
    checkbox.checked = !nextEnabled;
    toggleText.textContent = checkbox.checked ? "On" : "Off";
    statusEl.className = "rc-settings-card-status rc-form-error";
    statusEl.textContent = `Could not save: ${err.message}`;
  } finally {
    checkbox.disabled = false;
  }
}

// --- Stage 2: mode badge + power-mode dialog --------------------------------------------------

function renderModeBadge(mode) {
  const badge = document.getElementById("mode-badge");
  if (!badge) return;
  badge.dataset.mode = mode;
  badge.textContent = mode === "power" ? "Power mode" : "Safe mode";
}

async function loadModeStatus() {
  try {
    const status = await api("/api/mode");
    renderModeBadge(status.mode);
    document.getElementById("power-mode-phrase").textContent = status.required_power_confirmation;
  } catch {
    // Non-fatal: the badge just stays in its loading state if this fails.
  }
}

// A mode switch changes what the candidate cache holds (SAFE forces tiers / dangerous
// categories off), so reload the visible view: Overview then re-checks warm-status, sees "stale"
// and re-warms instead of calling /api/summary against a cold cache.
function refreshActiveView() {
  if (document.documentElement.getAttribute("data-mode") !== "advanced" && simpleResultsShown) {
    return loadSimpleResults();
  }
  const activeView = document.querySelector('.rc-tab[aria-selected="true"]')?.dataset.view;
  if (activeView) return VIEW_LOADERS[activeView]?.();
}

async function switchToSafeMode() {
  try {
    const status = await api("/api/mode/safe", { method: "POST" });
    renderModeBadge(status.mode);
    await refreshActiveView();
  } catch {
    // Reverting to safe mode never requires confirmation and should never fail in practice;
    // if it does, the badge simply stays on whatever it last successfully rendered.
  }
}

function openPowerModeDialog() {
  const dialog = document.getElementById("power-mode-dialog");
  const input = document.getElementById("power-mode-input");
  document.getElementById("power-mode-error").textContent = "";
  input.value = "";
  dialog.hidden = false;
}

function closePowerModeDialog() {
  document.getElementById("power-mode-dialog").hidden = true;
}

async function confirmPowerMode() {
  const input = document.getElementById("power-mode-input");
  const error = document.getElementById("power-mode-error");
  try {
    const status = await api("/api/mode/power", {
      method: "POST",
      body: JSON.stringify({ confirmation_text: input.value }),
    });
    renderModeBadge(status.mode);
    closePowerModeDialog();
    await refreshActiveView();
  } catch (err) {
    error.textContent = err.message || "That didn't match the required phrase exactly.";
  }
}

function initModeControls() {
  const badge = document.getElementById("mode-badge");
  if (badge) {
    badge.addEventListener("click", () => {
      if (badge.dataset.mode === "power") {
        switchToSafeMode();
      } else {
        openPowerModeDialog();
      }
    });
  }
  document.getElementById("power-mode-cancel").addEventListener("click", closePowerModeDialog);
  document.getElementById("power-mode-confirm").addEventListener("click", confirmPowerMode);
  loadModeStatus();
}

// --- Stage 2: first-run screen -----------------------------------------------------------------

async function initFirstRun() {
  const overlay = document.getElementById("first-run-overlay");
  try {
    const status = await api("/api/first-run");
    if (!status.acknowledged) {
      overlay.hidden = false;
    }
  } catch {
    // Fail open: a broken status check must never trap the user behind an overlay they can't
    // dismiss — the acknowledge button below still works regardless.
  }
  document.getElementById("first-run-acknowledge").addEventListener("click", async () => {
    try {
      await api("/api/first-run/acknowledge", { method: "POST" });
    } catch {
      // Non-fatal — the overlay still closes; worst case it reappears next launch.
    }
    overlay.hidden = true;
  });
}

// --- Crash recovery banner (ADR-0026) ---------------------------------------------------------
//
// Read-only: fetches GET /api/recovery/status (which itself never writes anything — it's a
// preview of what `reclaim recover --apply` would do). Fails silent-hidden on error, same
// "never trap the user" posture as initFirstRun — a broken status check must never surface as
// a false alarm banner.

async function initRecoveryBanner() {
  const banner = document.getElementById("recovery-banner");
  const message = document.getElementById("recovery-banner-message");
  document.getElementById("recovery-banner-dismiss").addEventListener("click", () => {
    banner.hidden = true;
  });

  try {
    const status = await api("/api/recovery/status");
    const kept = status.kept_copies || [];
    if (status.pending.length === 0 && kept.length === 0) {
      return;
    }
    const parts = [];
    if (status.pending.length > 0) {
      const reviewCount = status.pending.filter((item) => item.outcome === "needs_review").length;
      const suffix = reviewCount > 0
        ? ` — ${reviewCount} need manual review`
        : " — will resolve automatically";
      parts.push(
        `${status.pending.length} quarantine operation(s) were interrupted by a crash or forced ` +
        `shutdown and need reconciling${suffix}. Run "${APP_COMMAND} recover --apply" from a terminal ` +
        "to reconcile them; nothing on disk is at risk in the meantime."
      );
    }
    if (kept.length > 0) {
      parts.push(
        `${kept.length} vault copy(ies) were kept after a move that did not finish. Nothing ` +
        `is deleted automatically. Run "${APP_COMMAND} recover" from a terminal to see which: a vault ` +
        "copy may be the only copy of some files, so delete it only when recover says the " +
        "original is still there and holds everything the vault copy holds."
      );
    }
    message.textContent = parts.join(" ");
    banner.hidden = false;
  } catch {
    // Fail hidden: an unreachable/erroring status check must never itself read as "something
    // is wrong" — see initFirstRun's identical reasoning.
  }
}

// --- Background-task health (the "dead disk check" banner) ---------------------------------------
//
// GET /api/health/scheduled-tasks says, per scheduled task, what the task last recorded and what
// Windows reports, plus a server-computed `stale` verdict and a ready-made `warning` sentence.
// The status line is always shown; the banner (role="alert") stays up until no task is stale.
// Every string, including server text, goes in via textContent. A failed fetch only changes the
// status line: it never hides a warning that is already showing.

const TASK_HEALTH_POLL_MS = 10 * 60 * 1000;
// After a long sleep the banner can show before Windows' StartWhenAvailable has caught the task
// up (it runs within minutes of the wake): look again soon after the page loads, and whenever the
// tab becomes visible again, but never more often than the debounce.
const TASK_HEALTH_RECHECK_MS = 2 * 60 * 1000;
const TASK_HEALTH_VISIBLE_DEBOUNCE_MS = 30 * 1000;
let taskHealthLastLoadAt = 0;
let taskHealthNeedsRecheck = false;
// What each warnings container currently shows (a WeakMap, not a data-attribute: server text must
// never be serialised into markup).
const taskHealthRendered = new WeakMap();

function taskHealthLineText(prefix, task) {
  const rec = task.recorded;
  const note = task.note ? ` (${task.note})` : "";
  if (!rec) return `${prefix}: not recorded yet${note}`;
  const when = formatTaskTime(rec.time_utc);
  const used = rec.percent_used === null || rec.percent_used === undefined
    ? ""
    : `, ${Math.round(rec.percent_used)}% used`;
  return `${prefix}: ${when}, ${rec.result_label}${used}${note}`;
}

function renderTaskHealth(data, els) {
  els.disk.textContent = taskHealthLineText("Last disk check", data.disk_check);
  els.growth.textContent = taskHealthLineText("Last growth snapshot", data.growth_snapshot);
  const stale = [data.disk_check, data.growth_snapshot].filter((t) => t.stale);
  const sentences = stale.map((task) => task.warning || `The ${task.label} is not running.`);
  // Touch the alert's DOM only when its text changed: replacing children on every poll makes a
  // screen reader announce the same role="alert" again.
  const key = JSON.stringify(sentences);
  if (taskHealthRendered.get(els.warnings) !== key) {
    taskHealthRendered.set(els.warnings, key);
    els.warnings.replaceChildren(
      ...sentences.map((sentence) => {
        const p = document.createElement("p");
        p.textContent = sentence;
        return p;
      }),
    );
  }
  const shouldHide = stale.length === 0;
  if (els.banner.hidden !== shouldHide) els.banner.hidden = shouldHide;
  return stale.length > 0;
}

async function loadTaskHealth() {
  const els = {
    disk: document.getElementById("task-health-disk"),
    growth: document.getElementById("task-health-growth"),
    warnings: document.getElementById("task-health-warnings"),
    banner: document.getElementById("task-health-banner"),
  };
  taskHealthLastLoadAt = Date.now();
  try {
    taskHealthNeedsRecheck = renderTaskHealth(await api("/api/health/scheduled-tasks"), els);
  } catch (err) {
    // Neutral, not red: an unreachable status check is not itself evidence of a dead task. A
    // warning that is already showing stays (nothing here touches the banner); the next poll
    // (and the 2-minute recheck) tries again.
    els.disk.textContent = `Background task status unavailable: ${err.message}`;
    els.growth.textContent = "";
    taskHealthNeedsRecheck = true;
  }
}

function initTaskHealth() {
  loadTaskHealth();
  setInterval(loadTaskHealth, TASK_HEALTH_POLL_MS);
  setTimeout(() => {
    if (taskHealthNeedsRecheck) loadTaskHealth();
  }, TASK_HEALTH_RECHECK_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible"
        && Date.now() - taskHealthLastLoadAt > TASK_HEALTH_VISIBLE_DEBOUNCE_MS) {
      loadTaskHealth();
    }
  });
}

// --- Assistant (MCP) delete requests ------------------------------------------------------------
//
// An AI assistant driving Reclaim over MCP cannot delete anything by itself: its `delete` call
// creates a request that appears here, and only a click on Approve (this window) lets it run.
// Every delete it performs is reversible (vault or Recycle Bin). The cards are built with
// textContent only (file names are untrusted text). docs/specs/assistant-mcp.md section 5.

const MCP_APPROVAL_POLL_MS = 2000;
// A hidden tab is exactly where the user is NOT looking (Claude Desktop in front, Reclaim in
// the background), so it keeps polling, slowly, to put the request count in the tab title.
const MCP_APPROVAL_POLL_HIDDEN_MS = 10000;
const MCP_APPROVAL_SAMPLE_LIMIT = 5;
const MCP_BASE_TITLE = document.title;

function mcpApprovalLine(text, className = "rc-approval-line") {
  const p = document.createElement("p");
  p.className = className;
  p.textContent = text;
  return p;
}

function mcpExpiryText(approval) {
  const minutes = Math.max(0, Math.round((approval.expires_at - Date.now() / 1000) / 60));
  return `Expires in about ${minutes} min if you do nothing.`;
}

function renderMcpApprovalCard(approval, decide) {
  const card = document.createElement("article");
  card.className = "rc-approval-card";
  card.dataset.approvalId = approval.id;

  const who = approval.client_id ?? "An AI assistant";
  const heading = document.createElement("h3");
  heading.className = "rc-approval-heading";
  const relocation = approval.kind === "relocate" ? approval.relocation : null;
  heading.textContent = relocation
    ? `${who} wants to move a folder to another drive: ${approval.item_count} file(s), ${formatFromBytes(approval.bytes_total)}`
    : `${who} wants to clean ${approval.item_count} item(s), ${formatFromBytes(approval.bytes_total)}`;
  card.append(heading);

  if (relocation) {
    // Creator text, so textContent only. The executing side re-plans after the click and refuses
    // if the source, destination or figures differ from what is shown here.
    card.append(
      mcpApprovalLine(`From: ${relocation.source}`),
      mcpApprovalLine(
        `To: ${relocation.target} (${formatFromBytes(relocation.target_free_bytes)} free there)`
      ),
      mcpApprovalLine(
        `Reversible: a link is left at the old path, the old copy is kept at ${relocation.moved} until you delete it yourself, and nothing is removed by this move. To undo: ${relocation.rollback_hint}`
      )
    );
  } else {
    const rule = document.createElement("p");
    rule.className = "rc-approval-line";
    rule.append("Category: ");
    const code = document.createElement("code");
    code.textContent = approval.rule_id_or_category;
    rule.append(code);
    card.append(rule);

    card.append(
      mcpApprovalLine(
        approval.method === "recycle_bin"
          ? "Method: moved to the Windows Recycle Bin. Nothing is permanently deleted; restore from the Recycle Bin."
          : `Method: moved to ${APP_NAME}'s vault. Nothing is permanently deleted; you can restore it for at least ${approval.reversible_until_days ?? 1} day(s).`
      )
    );
  }
  card.append(
    mcpApprovalLine(
      approval.protected_names.length > 0
        ? `Never touched (your protected list): ${approval.protected_names.join(", ")}`
        : "Your protected list is empty."
    )
  );

  if (approval.sample_paths.length > 0) {
    const list = document.createElement("ul");
    list.className = "rc-approval-paths";
    for (const path of approval.sample_paths.slice(0, MCP_APPROVAL_SAMPLE_LIMIT)) {
      const li = document.createElement("li");
      li.textContent = path;
      list.append(li);
    }
    if (approval.item_count > MCP_APPROVAL_SAMPLE_LIMIT) {
      const li = document.createElement("li");
      li.className = "rc-approval-more";
      li.textContent = `and ${approval.item_count - MCP_APPROVAL_SAMPLE_LIMIT} more`;
      list.append(li);
    }
    card.append(list);
  }

  card.append(mcpApprovalLine(mcpExpiryText(approval), "rc-approval-expiry"));

  const error = mcpApprovalLine("", "rc-form-error");
  error.hidden = true;
  error.setAttribute("role", "alert");

  const actions = document.createElement("div");
  actions.className = "rc-approval-actions";
  const approve = document.createElement("button");
  approve.type = "button";
  approve.className = "rc-btn rc-btn-primary";
  approve.textContent = "Approve";
  const decline = document.createElement("button");
  decline.type = "button";
  decline.className = "rc-btn rc-btn-secondary";
  decline.textContent = "Decline";
  const answer = async (action, button, busyText) => {
    const label = button.textContent;
    approve.disabled = true;
    decline.disabled = true;
    button.textContent = busyText;
    error.hidden = true;
    try {
      await decide(approval.id, action);
    } catch (e) {
      button.textContent = label;
      approve.disabled = false;
      decline.disabled = false;
      error.textContent = `Could not send your answer: ${e.message}`;
      error.hidden = false;
    }
  };
  approve.addEventListener("click", () => answer("approve", approve, "Approving..."));
  decline.addEventListener("click", () => answer("decline", decline, "Declining..."));
  actions.append(approve, decline);
  card.append(actions, error);
  return card;
}

function initMcpApprovals() {
  const section = document.getElementById("mcp-approvals");
  const list = document.getElementById("mcp-approvals-list");
  const status = document.getElementById("mcp-approvals-status");
  if (!section || !list) return;
  let lastPendingIds = "";
  let polling = false;

  const decide = async (id, action) => {
    await api(`/api/mcp/approvals/${encodeURIComponent(id)}/${action}`, { method: "POST" });
    status.textContent =
      action === "approve"
        ? "Approved. If the assistant is still waiting it will go ahead now; an approval nobody picks up expires after 2 minutes."
        : "Declined. Nothing was changed.";
    await poll();
  };

  async function poll() {
    if (polling) return;
    polling = true;
    try {
      const body = await api("/api/mcp/approvals");
      const pending = body.approvals.filter((a) => a.status === "pending");
      // Keep the countdown honest without rebuilding the cards (which would drop focus).
      for (const a of pending) {
        const el = list.querySelector(`[data-approval-id="${CSS.escape(a.id)}"] .rc-approval-expiry`);
        if (el) el.textContent = mcpExpiryText(a);
      }
      const ids = pending.map((a) => a.id).join(",");
      if (ids !== lastPendingIds) {
        lastPendingIds = ids;
        list.replaceChildren(...pending.map((a) => renderMcpApprovalCard(a, decide)));
        section.hidden = pending.length === 0;
        document.title = pending.length > 0 ? `(${pending.length}) Assistant request - ${MCP_BASE_TITLE}` : MCP_BASE_TITLE;
        if (pending.length > 0) status.textContent = "An AI assistant is asking to change your disk. Review it below.";
      }
    } catch {
      // Fail quiet: an unreachable approvals endpoint must not read as an alarm. The assistant
      // side fails closed on its own (nothing is deleted without a click).
    } finally {
      polling = false;
    }
  }

  const loop = async () => {
    await poll();
    setTimeout(loop, document.hidden ? MCP_APPROVAL_POLL_HIDDEN_MS : MCP_APPROVAL_POLL_MS);
  };
  loop();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) poll();
  });
}

// --- Update check (opt-in; see PRIVACY.md's "Updates" section) --------------------------------
//
// GET /api/update-check never blocks initial render (called from init(), fire-and-forget, same
// "fetch after the page is already usable" posture as initRecoveryBanner). The endpoint itself
// makes zero network calls unless the user opted in via config.toml's [update_check] section --
// this call always resolves fast either way (see reclaim.update_check's cache/timeout). Fails
// silent-hidden on error, same "never trap or alarm the user over a broken status check" posture
// as initFirstRun/initRecoveryBanner -- the existing "Check for updates" link is always there as
// a manual fallback regardless of what this check finds.

async function initUpdateCheck() {
  const badge = document.getElementById("update-check-badge");
  try {
    const status = await api("/api/update-check");
    if (!status.update_available || !status.latest_version) {
      return;
    }
    badge.href = status.release_url;
    badge.textContent = `Update available: ${status.latest_version}`;
    badge.setAttribute("aria-label", `A newer ${APP_NAME} release, ${status.latest_version}, is available — opens the release page`);
    badge.hidden = false;
  } catch {
    // Fail hidden: badge just never appears; the plain "Check for updates" link still works.
  }
}

// --- Settings: R2's Anthropic API key management ------------------------------------------------
//
// The key never travels back from the server in any response — only a `configured: true/false`
// boolean (see AnthropicKeyStatusResponse's docstring). `anthropic-key-input` is cleared after a
// successful save so the plaintext key doesn't linger visible in the DOM/autofill longer than
// necessary.

async function loadAnthropicKeyStatus() {
  const statusEl = document.getElementById("anthropic-key-current-status");
  try {
    const data = await api("/api/settings/anthropic-key");
    renderAnthropicKeyStatus(data.configured);
  } catch (err) {
    statusEl.textContent = `Could not check key status: ${err.message}`;
  }
}

function renderAnthropicKeyStatus(configured) {
  const statusEl = document.getElementById("anthropic-key-current-status");
  statusEl.dataset.tone = configured ? "success" : "";
  statusEl.textContent = configured
    ? "A key is configured. “Explain this category” is available on Overview."
    : "No key configured yet — AI category explanations are unavailable until you add one.";
}

function initSettings() {
  const form = document.getElementById("anthropic-key-form");
  const input = document.getElementById("anthropic-key-input");
  const testBtn = document.getElementById("anthropic-key-test-btn");
  const removeBtn = document.getElementById("anthropic-key-remove-btn");
  const testResultEl = document.getElementById("anthropic-key-test-result");

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const apiKey = input.value.trim();
    if (!apiKey) return;
    const saveBtn = document.getElementById("anthropic-key-save-btn");
    saveBtn.disabled = true;
    try {
      const data = await api("/api/settings/anthropic-key", {
        method: "POST",
        body: JSON.stringify({ api_key: apiKey }),
      });
      input.value = ""; // never leave the plaintext key sitting in the input after a save
      renderAnthropicKeyStatus(data.configured);
      testResultEl.hidden = true;
    } catch (err) {
      testResultEl.hidden = false;
      testResultEl.textContent = `Could not save key: ${err.message}`;
    } finally {
      saveBtn.disabled = false;
    }
  });

  testBtn.addEventListener("click", async () => {
    testBtn.disabled = true;
    testResultEl.hidden = false;
    testResultEl.textContent = "Testing key…";
    try {
      const apiKey = input.value.trim();
      // Empty body -> tests the already-stored key (TestAnthropicKeyRequest.api_key is
      // optional); a non-empty input tests that candidate value before it's ever saved.
      const body = apiKey ? { api_key: apiKey } : {};
      const data = await api("/api/settings/anthropic-key/test", {
        method: "POST",
        body: JSON.stringify(body),
      });
      testResultEl.textContent = data.message;
    } catch (err) {
      testResultEl.textContent = `Could not test key: ${err.message}`;
    } finally {
      testBtn.disabled = false;
    }
  });

  removeBtn.addEventListener("click", async () => {
    removeBtn.disabled = true;
    try {
      const data = await api("/api/settings/anthropic-key", { method: "DELETE" });
      renderAnthropicKeyStatus(data.configured);
      testResultEl.hidden = true;
    } catch (err) {
      testResultEl.hidden = false;
      testResultEl.textContent = `Could not remove key: ${err.message}`;
    } finally {
      removeBtn.disabled = false;
    }
  });
}

// --- Move to another drive (relocate; docs/specs/relocate.md, ADR-0044) ------------------------
//
// Review tier: the user picks a folder, reads the dry run's figures and confirms. The confirm
// token the plan returns is bound to those figures server-side, so a move only starts for the
// plan shown. Every value from the server is rendered with textContent, never innerHTML.

function relocateFileCount(n) {
  return n === 1 ? "1 file" : `${n} files`;
}

const RELOCATE_VERDICT_LABELS = {
  movable: "Can move",
  guided: "Move with its own steps",
  already_moved: "Already moved",
  must_stay: "Must stay",
};

async function loadRelocateView() {
  const stateEl = document.getElementById("relocate-state");
  const contentEl = document.getElementById("relocate-content");
  contentEl.hidden = true;
  renderState(stateEl, "loading", {
    title: "Checking folders that could move…",
    message: "This reads folder sizes only; nothing is changed.",
  });
  try {
    const [data, moves] = await Promise.all([
      api("/api/relocate/candidates"),
      api("/api/relocate/moves"),
    ]);
    stateEl.innerHTML = "";
    contentEl.hidden = false;
    renderRelocateDrive(data);
    renderRelocateCandidates(data.candidates);
    renderRelocateMoves(moves.moves);
  } catch (err) {
    renderState(stateEl, "error", {
      title: "Could not check the folders",
      message: err.message,
      actionLabel: "Retry",
      onAction: loadRelocateView,
    });
  }
}

function renderRelocateDrive(data) {
  const el = document.getElementById("relocate-drive");
  el.textContent = data.target_drive
    ? `Folders move to ${data.target_drive} (${formatFromBytes(data.target_drive_free)} free).`
    : "There is no second fixed drive on this computer, so nothing can be moved.";
}

function renderRelocateCandidates(candidates) {
  const list = document.getElementById("relocate-candidates");
  list.innerHTML = "";
  if (candidates.length === 0) {
    renderState(list, "empty", {
      title: "No large folders found in the usual places",
      message: "None of the known model, package or browser caches exist on this computer.",
    });
    return;
  }
  for (const c of candidates) {
    const card = document.createElement("article");
    card.className = "rc-relocate-card";
    card.dataset.verdict = c.verdict;

    const head = document.createElement("div");
    head.className = "rc-relocate-head";
    const badge = document.createElement("span");
    badge.className = "rc-relocate-badge";
    badge.textContent = RELOCATE_VERDICT_LABELS[c.verdict] ?? c.verdict;
    const path = document.createElement("code");
    path.className = "rc-relocate-path";
    path.textContent = c.path;
    const size = document.createElement("span");
    size.className = "rc-relocate-size";
    size.textContent = c.verdict === "movable" ? `${formatFromBytes(c.bytes)}, ${relocateFileCount(c.files)}` : "";
    head.append(badge, path, size);
    card.appendChild(head);

    for (const reason of c.reasons) {
      const p = document.createElement("p");
      p.className = "rc-relocate-reason";
      p.textContent = reason;
      card.appendChild(p);
    }
    if (c.verdict === "movable") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "rc-btn rc-btn-secondary";
      btn.textContent = "Check this move";
      btn.addEventListener("click", () => planRelocate(c.path, btn));
      card.appendChild(btn);
    }
    list.appendChild(card);
  }
}

let relocatePendingPlan = null;

async function planRelocate(source, button) {
  button.disabled = true;
  const original = button.textContent;
  button.textContent = "Checking…";
  try {
    const plan = await api("/api/relocate/plan", {
      method: "POST",
      body: JSON.stringify({ source }),
    });
    // A disabled button loses focus: give it back, so that the dialog knows where to return to.
    button.disabled = false;
    if (document.activeElement === document.body) button.focus();
    openRelocateDialog(plan);
  } catch (err) {
    showRelocateResult("error", "Could not check this move", err.message);
    button.disabled = false;
    if (document.activeElement === document.body) button.focus();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function openRelocateDialog(plan) {
  relocatePendingPlan = plan;
  const dialog = document.getElementById("relocate-dialog");
  document.getElementById("relocate-dialog-source").textContent = plan.source;
  document.getElementById("relocate-dialog-target").textContent = plan.target;
  document.getElementById("relocate-dialog-size").textContent =
    `${formatFromBytes(plan.bytes)} in ${relocateFileCount(plan.files)}; ${formatFromBytes(plan.target_free)} free there.`;
  document.getElementById("relocate-dialog-kept").textContent =
    `The original stays at ${plan.moved} until you delete it (after 7 days, or sooner if you choose).`;
  const reasons = document.getElementById("relocate-dialog-reasons");
  reasons.innerHTML = "";
  for (const reason of plan.reasons) {
    const li = document.createElement("li");
    li.textContent = reason;
    reasons.appendChild(li);
  }
  reasons.hidden = plan.reasons.length === 0;
  document.getElementById("relocate-dialog-confirm").disabled = !plan.ok;
  dialog.hidden = false;
}

function closeRelocateDialog() {
  document.getElementById("relocate-dialog").hidden = true;
  relocatePendingPlan = null;
}

async function confirmRelocate() {
  const plan = relocatePendingPlan;
  closeRelocateDialog();
  if (!plan || !plan.ok) return;
  await runRelocateJob("Moving the folder…", "/api/relocate/move", {
    source: plan.source,
    target: plan.target,
    confirm_token: plan.confirm_token,
  });
}

async function runRelocateJob(title, path, body) {
  const stateEl = document.getElementById("relocate-state");
  const contentEl = document.getElementById("relocate-content");
  try {
    await api(path, { method: "POST", body: JSON.stringify(body ?? {}) });
    contentEl.hidden = true;
    renderState(stateEl, "loading", {
      title,
      message: "Every file is copied and checked before anything at the old place changes.",
    });
    let job;
    for (;;) {
      job = await api("/api/relocate/status");
      if (job.status !== "running") break;
      await new Promise((resolve) => setTimeout(resolve, BATCH_POLL_INTERVAL_MS));
    }
    await loadRelocateView();
    if (job.status === "failed") {
      showRelocateResult("error", "It did not complete", job.error);
    } else {
      showRelocateResult("done", "Done", [job.message, ...job.kept].filter(Boolean).join(" "));
    }
  } catch (err) {
    await loadRelocateView();
    showRelocateResult("error", "It did not start", err.message);
  }
}

function showRelocateResult(kind, title, message) {
  const el = document.getElementById("relocate-result");
  renderState(el, kind === "error" ? "error" : "empty", { title, message });
}

function renderRelocateMoves(moves) {
  const section = document.getElementById("relocate-moves-section");
  const list = document.getElementById("relocate-moves");
  list.innerHTML = "";
  section.hidden = moves.length === 0;
  for (const m of moves) {
    const card = document.createElement("article");
    card.className = "rc-relocate-card";
    const head = document.createElement("div");
    head.className = "rc-relocate-head";
    const stage = document.createElement("span");
    stage.className = "rc-relocate-badge";
    stage.textContent = m.stage.replace("_", " ");
    const path = document.createElement("code");
    path.className = "rc-relocate-path";
    path.textContent = `${m.source} → ${m.target}`;
    const size = document.createElement("span");
    size.className = "rc-relocate-size";
    size.textContent = formatFromBytes(m.bytes);
    head.append(stage, path, size);
    card.appendChild(head);

    if (m.stage === "done" || m.stage === "deleted_old") {
      const undo = document.createElement("button");
      undo.type = "button";
      undo.className = "rc-btn rc-btn-secondary";
      undo.textContent = "Move it back";
      undo.addEventListener("click", () =>
        runRelocateJob("Moving the folder back…", `/api/relocate/${encodeURIComponent(m.id)}/rollback`)
      );
      card.appendChild(undo);
    }
    if (m.stage === "done" || (m.stage === "rolled_back" && m.old_copy_kept)) {
      const early = Date.now() / 1000 < (m.delete_old_allowed_at ?? 0);
      const del = document.createElement("button");
      del.type = "button";
      del.className = "rc-btn rc-btn-secondary";
      del.textContent = "Delete the original copy";
      del.addEventListener("click", () => openRelocateDeleteDialog(m, early));
      card.appendChild(del);
    }
    list.appendChild(card);
  }
}

let relocatePendingDelete = null;

function openRelocateDeleteDialog(move, early) {
  relocatePendingDelete = { move, early };
  document.getElementById("relocate-delete-path").textContent = move.moved;
  document.getElementById("relocate-delete-early").hidden = !early;
  document.getElementById("relocate-delete-dialog").hidden = false;
}

function closeRelocateDeleteDialog() {
  document.getElementById("relocate-delete-dialog").hidden = true;
  relocatePendingDelete = null;
}

async function confirmRelocateDelete() {
  const pending = relocatePendingDelete;
  closeRelocateDeleteDialog();
  if (!pending) return;
  await runRelocateJob(
    "Checking and deleting the original copy…",
    `/api/relocate/${encodeURIComponent(pending.move.id)}/delete-old`,
    { confirm: pending.early }
  );
}

function initRelocate() {
  document.getElementById("relocate-dialog-cancel").addEventListener("click", closeRelocateDialog);
  document.getElementById("relocate-dialog-confirm").addEventListener("click", confirmRelocate);
  document.getElementById("relocate-delete-cancel").addEventListener("click", closeRelocateDeleteDialog);
  document.getElementById("relocate-delete-confirm").addEventListener("click", confirmRelocateDelete);
}

// --- Use Reclaim from your AI assistant (run spec Phase C) --------------------------------------
//
// Shows the setup text for each client with a copy button. Never writes any client's config.

async function loadAssistantSetup() {
  const box = document.getElementById("assistant-setup");
  const status = document.getElementById("assistant-setup-status");
  if (!box) return;
  try {
    const data = await api("/api/assistant/setup");
    document.getElementById("assistant-claude-desktop").textContent = data.claude_desktop_json;
    document.getElementById("assistant-claude-code").textContent = data.claude_code_command;
    document.getElementById("assistant-codex").textContent = data.codex_toml;
    status.textContent = data.installed
      ? ""
      : `This is a development copy of ${APP_NAME}: the commands below start it with this Python.`;
    box.hidden = false;
  } catch (err) {
    status.textContent = `Could not load the setup text: ${err.message}`;
  }
}

function initAssistantSetup() {
  for (const btn of document.querySelectorAll("[data-copy]")) {
    btn.addEventListener("click", async () => {
      const text = document.getElementById(btn.dataset.copy)?.textContent ?? "";
      const status = document.getElementById("assistant-setup-status");
      try {
        await navigator.clipboard.writeText(text);
        status.textContent = "Copied.";
      } catch {
        status.textContent = "Copy failed: select the text and copy it yourself.";
      }
    });
  }
}

// --- Boot ------------------------------------------------------------------------------------

function init() {
  initDialogKeyboardBehavior();
  initRelocate();
  initAssistantSetup();
  initTheme();
  document.getElementById("theme-toggle").addEventListener("click", toggleTheme);
  initDashboardMode();
  document
    .getElementById("dashboard-mode-toggle")
    .addEventListener("click", toggleDashboardMode);
  initTabs();
  initScanBar();
  initReviewQueue();
  initGrowthPanel();
  initAISuggestions();
  initQuickClean();
  initSimpleMode();
  initHowItWorks();
  initDiagnostics();
  initBetaReport();
  initModeControls();
  initFirstRun();
  initRecoveryBanner();
  initTaskHealth();
  initMcpApprovals();
  initUpdateCheck();
  initSettings();
  if (window.location.hash === "#digest") showDigestFromLink();
  else activateTab("overview");
  window.addEventListener("hashchange", showDigestFromLink);
}

document.addEventListener("DOMContentLoaded", init);
