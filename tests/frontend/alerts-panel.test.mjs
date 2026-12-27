// ADR-0057 item 5: the alerts panel shows its loading, empty and error states, sends the mark that
// was clicked, takes it back on a second click, and says so when a mark was not saved.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const page = readFileSync(
  new URL("../../src/reclaim/api/templates/index.html", import.meta.url),
  "utf8"
);
const dom = new JSDOM(page, { url: "http://127.0.0.1:8420/" });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.localStorage = dom.window.localStorage;
const { loadAlertsPanel } = await import("../../src/reclaim/api/static/app.js");
const el = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const reply = (body, status = 200) => ({
  ok: status < 400,
  status,
  statusText: "",
  headers: { get: () => "application/json" },
  json: async () => body,
});
const list = (useful) => ({
  days: 30,
  alerts: [{ id: 7, kind: "growth", shown_at: "2026-12-27T08:00:00+00:00", useful }],
});
const button = (text) =>
  [...el("alerts-rows").querySelectorAll("button")].find((b) => b.textContent === text);
const pressed = (text) => button(text).getAttribute("aria-pressed");

test("loading, empty and error", async () => {
  globalThis.fetch = async () => reply({ days: 30, alerts: [] });
  const loading = loadAlertsPanel();
  assert.match(el("alerts-state").textContent, /Loading alerts/);
  await loading;
  assert.match(el("alerts-state").textContent, /No alerts in the last 30 days/);
  assert.equal(el("alerts-content").hidden, true);
  globalThis.fetch = async () => reply({ detail: "no" }, 500);
  await loadAlertsPanel();
  assert.match(el("alerts-state").textContent, /Could not load the alerts/);
});

test("a click marks, a second click takes the mark back", async () => {
  const sent = [];
  globalThis.fetch = async (url, options) => {
    if (!String(url).endsWith("/mark")) return reply(list(null));
    const body = JSON.parse(options.body);
    sent.push(body);
    return reply(list(body.useful));
  };
  await loadAlertsPanel();
  assert.match(el("alerts-rows").textContent, /Fast growth/);
  button("Not useful").click();
  await settle();
  assert.deepEqual([pressed("Useful"), pressed("Not useful")], ["false", "true"]);
  assert.equal(document.activeElement, button("Not useful"));
  button("Not useful").click();
  await settle();
  assert.deepEqual([pressed("Useful"), pressed("Not useful")], ["false", "false"]);
  assert.deepEqual(sent, [
    { id: 7, useful: false },
    { id: 7, useful: null },
  ]);
});

test("a second click while saving sends nothing", async () => {
  let sent = 0;
  globalThis.fetch = async (url) => {
    if (!String(url).endsWith("/mark")) return reply(list(null));
    sent += 1;
    return reply(list(true));
  };
  await loadAlertsPanel();
  button("Useful").click();
  button("Useful").click();
  button("Not useful").click();
  await settle();
  assert.equal(sent, 1);
  assert.equal(pressed("Useful"), "true");
});

test("a mark that was not saved is said and not shown as chosen", async () => {
  globalThis.fetch = async (url) =>
    String(url).endsWith("/mark") ? reply({ detail: "disk full" }, 500) : reply(list(null));
  await loadAlertsPanel();
  button("Useful").click();
  await settle();
  assert.match(el("alerts-status").textContent, /not saved/);
  assert.equal(button("Useful").disabled, false);
  assert.equal(document.activeElement, button("Useful"));
  assert.equal(pressed("Useful"), "false");
});
