// "Your week" panel (ADR-0053): renders GET /api/digest read-only. Same harness as
// growth-panel.test.mjs: a real JSDOM + the real app.js module, fetch faked on globalThis.
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM(
  "<!doctype html><html><body>" +
    '<div id="digest-state"></div><div id="digest-content" hidden>' +
    '<p id="digest-summary"></p><ul id="digest-cleaned"></ul><ul id="digest-skipped"></ul>' +
    '<p id="digest-growth"></p><ul id="digest-review"></ul><p id="digest-forecast"></p></div>' +
    '<select id="review-tier-filter"><option value="both">both</option></select>' +
    '<select id="review-category-filter"><option value="temp_and_browser_caches">Temp</option></select>' +
    "</body></html>"
);
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { loadDigestPanel } = await import("../../src/reclaim/api/static/app.js");

const GIB = 1024 ** 3;
const reply = (body, status = 200) => ({
  ok: status < 400,
  status,
  statusText: "",
  headers: { get: () => "application/json" },
  json: async () => body,
});
const el = (id) => document.getElementById(id);
const BODY = {
  generated_at: "2026-12-26T00:00:00+00:00",
  runs: 1,
  last_run_at: "2026-12-26T00:00:00+00:00",
  bytes_removed: 4 * GIB,
  files_in_use: 2,
  entries_failed: 0,
  excluded_entries: 8,
  cleaned: [{ label: "Chrome <img src=x onerror=alert(1)>", bytes_removed: 4 * GIB }],
  skipped: [{ label: "Edge cache", reason: "the browser was open" }],
  growth: "C: grew 18.0 GiB in 7 days, mostly sess",
  forecast: "No forecast yet: x",
  review: [
    {
      label: "sess",
      growth_bytes: 18 * GIB,
      review_link: "/api/candidates?tier=both&category=temp_and_browser_caches",
    },
  ],
};

test("a week is rendered as text, with one review link", async () => {
  globalThis.fetch = async () => reply(BODY);
  await loadDigestPanel();
  assert.equal(el("digest-content").hidden, false);
  assert.match(el("digest-summary").textContent, /^Freed 4\.0 GB in 1 clean over the last 7 days\./);
  assert.match(el("digest-summary").textContent, /Left alone: 2 in use, 8 excluded by you\.$/);
  assert.equal(document.querySelectorAll("img").length, 0);
  assert.match(el("digest-cleaned").textContent, /<img src=x/);
  assert.match(el("digest-skipped").textContent, /Skipped: the browser was open/);
  assert.equal(el("digest-growth").textContent, `${BODY.growth}.`);
  assert.equal(el("digest-review").querySelectorAll("a").length, 1);
  assert.equal(el("digest-forecast").textContent, BODY.forecast);
});

test("no runs, no growth and nothing to review is the empty state", async () => {
  globalThis.fetch = async () =>
    reply({ ...BODY, runs: 0, cleaned: [], skipped: [], growth: null, review: [] });
  await loadDigestPanel();
  assert.equal(el("digest-content").hidden, true);
  assert.match(el("digest-state").textContent, /Nothing to report yet/);
});

test("growth without a clean still shows, and says no clean ran", async () => {
  globalThis.fetch = async () => reply({ ...BODY, runs: 0, cleaned: [], skipped: [] });
  await loadDigestPanel();
  assert.equal(el("digest-summary").textContent, "No clean ran in the last 7 days.");
  assert.equal(el("digest-content").hidden, false);
});

test("a failed request shows an error with a working Retry", async () => {
  globalThis.fetch = async () => reply({ detail: "boom" }, 500);
  await loadDigestPanel();
  assert.match(el("digest-state").textContent, /Could not load your week/);
  globalThis.fetch = async () => reply(BODY);
  el("digest-state").querySelector("button").click();
  await new Promise((r) => setTimeout(r, 0));
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(el("digest-content").hidden, false);
});


test("the growth sentence says when it was measured, and that it predates the clean", async () => {
  const at = (growth_as_of) => ({ ...BODY, growth_as_of });
  globalThis.fetch = async () => reply(at("2026-12-25T20:00:00+00:00"));
  await loadDigestPanel();
  assert.match(el("digest-growth").textContent, /mostly sess \(measured .+, before the last clean\)\.$/);
  globalThis.fetch = async () => reply(at("2026-12-26T04:00:00+00:00"));
  await loadDigestPanel();
  assert.match(el("digest-growth").textContent, /\(measured [^)]+\)\.$/);
  assert.doesNotMatch(el("digest-growth").textContent, /before the last clean/);
  globalThis.fetch = async () => reply(at("not a date"));
  await loadDigestPanel();
  assert.equal(el("digest-growth").textContent, `${BODY.growth}.`);
});
