// The background-task health line and banner (initTaskHealth in app.js). Every string, including
// the server's own warning sentence, must land via textContent; the banner is a role="alert" that
// shows exactly while some task is stale and has no dismiss control.
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM(`<!doctype html><html><body>
  <div id="task-health-banner" role="alert" hidden><div id="task-health-warnings"></div></div>
  <span id="task-health-disk"></span><span id="task-health-growth"></span>
</body></html>`);
globalThis.window = dom.window;
globalThis.document = dom.window.document;

const { renderTaskHealth } = await import("../../src/reclaim/api/static/app.js");

const els = () => ({
  disk: document.getElementById("task-health-disk"),
  growth: document.getElementById("task-health-growth"),
  warnings: document.getElementById("task-health-warnings"),
  banner: document.getElementById("task-health-banner"),
});

function task(over = {}) {
  return {
    key: "disk_check",
    label: "4-hourly disk check",
    stale: false,
    warning: null,
    recorded: {
      time_utc: "2026-12-17T09:00:03+00:00",
      result: "ok",
      result_label: "disk space is fine",
      ok: true,
      percent_used: 61.4,
    },
    ...over,
  };
}

test("healthy: shows the last-check line with local time, result and percent; banner stays hidden", () => {
  renderTaskHealth({ disk_check: task(), growth_snapshot: task({ recorded: null }) }, els());
  const expected = new Date("2026-12-17T09:00:03+00:00").toLocaleString();
  assert.equal(
    document.getElementById("task-health-disk").textContent,
    `Last disk check: ${expected}, disk space is fine, 61% used`,
  );
  assert.equal(
    document.getElementById("task-health-growth").textContent,
    "Last growth snapshot: not recorded yet",
  );
  assert.equal(document.getElementById("task-health-banner").hidden, true);
});

test("stale: the banner is shown with the server's sentence, one paragraph per stale task", () => {
  const stale = task({ stale: true, warning: "The 4-hourly disk check has not completed since X." });
  renderTaskHealth({ disk_check: stale, growth_snapshot: task() }, els());
  const banner = document.getElementById("task-health-banner");
  assert.equal(banner.hidden, false);
  assert.equal(banner.getAttribute("role"), "alert");
  const paragraphs = banner.querySelectorAll("p");
  assert.equal(paragraphs.length, 1);
  assert.equal(paragraphs[0].textContent, "The 4-hourly disk check has not completed since X.");
  assert.equal(banner.querySelectorAll("button").length, 0, "must not be dismissable");
});

test("recovering clears the banner again", () => {
  const stale = task({ stale: true, warning: "w" });
  renderTaskHealth({ disk_check: stale, growth_snapshot: stale }, els());
  assert.equal(document.querySelectorAll("#task-health-warnings p").length, 2);
  renderTaskHealth({ disk_check: task(), growth_snapshot: task() }, els());
  assert.equal(document.querySelectorAll("#task-health-warnings p").length, 0);
  assert.equal(document.getElementById("task-health-banner").hidden, true);
});

test("a markup payload in the warning or the result label renders as inert text", () => {
  const payload = '<img src=x onerror="window.__taskHealthXss = true">';
  const evil = task({
    stale: true,
    warning: payload,
    recorded: {
      time_utc: "2026-12-17T09:00:03+00:00",
      result: "x",
      result_label: payload,
      ok: false,
      percent_used: null,
    },
  });
  renderTaskHealth({ disk_check: evil, growth_snapshot: task() }, els());
  assert.equal(document.querySelectorAll("img").length, 0);
  assert.equal(globalThis.window.__taskHealthXss, undefined);
  assert.equal(document.querySelector("#task-health-warnings p").textContent, payload);
  assert.ok(document.getElementById("task-health-disk").textContent.includes(payload));
  assert.equal(document.getElementById("task-health-banner").innerHTML.includes("<img"), false);
});

test("a stale task without a server sentence still gets a fallback warning", () => {
  renderTaskHealth({ disk_check: task({ stale: true }), growth_snapshot: task() }, els());
  assert.equal(
    document.querySelector("#task-health-warnings p").textContent,
    "The 4-hourly disk check is not running.",
  );
});

test("an unchanged warning is not re-rendered, so a screen reader does not re-announce it", () => {
  const stale = task({ stale: true, warning: "same sentence" });
  const data = () => ({ disk_check: stale, growth_snapshot: task() });
  renderTaskHealth(data(), els());
  const first = document.querySelector("#task-health-warnings p");
  renderTaskHealth(data(), els());
  assert.equal(document.querySelector("#task-health-warnings p"), first, "same DOM node kept");
  renderTaskHealth(
    { disk_check: task({ stale: true, warning: "changed" }), growth_snapshot: task() },
    els(),
  );
  assert.equal(document.querySelector("#task-health-warnings p").textContent, "changed");
});

test("a running task's neutral note is shown on its line and never raises the banner", () => {
  renderTaskHealth(
    { disk_check: task({ note: "Running now: it is catching up." }), growth_snapshot: task() },
    els(),
  );
  assert.ok(document.getElementById("task-health-disk").textContent.endsWith(
    "(Running now: it is catching up.)",
  ));
  assert.equal(document.getElementById("task-health-banner").hidden, true);
});

test("a failed first fetch shows a neutral unavailable line and keeps an existing warning", async () => {
  const { loadTaskHealth } = await import("../../src/reclaim/api/static/app.js");
  renderTaskHealth(
    { disk_check: task({ stale: true, warning: "dead" }), growth_snapshot: task() },
    els(),
  );
  globalThis.CSRF_TOKEN = "x";
  globalThis.fetch = async () => {
    throw new Error("connection refused");
  };
  await loadTaskHealth();
  assert.equal(
    document.getElementById("task-health-disk").textContent,
    "Background task status unavailable: connection refused",
  );
  assert.equal(document.getElementById("task-health-banner").hidden, false, "warning kept");
  assert.equal(document.querySelector("#task-health-warnings p").textContent, "dead");
});
