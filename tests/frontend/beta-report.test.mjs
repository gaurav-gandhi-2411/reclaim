// ADR-0057: the page shows the whole file before anything is saved, and saves exactly that text.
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
const { initBetaReport } = await import("../../src/reclaim/api/static/app.js");
const el = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const reply = (body, status = 200) => ({
  ok: status < 400,
  status,
  statusText: "",
  headers: { get: () => "application/json" },
  json: async () => body,
});
initBetaReport();

test("an error is said and nothing can be saved", async () => {
  globalThis.fetch = async () => reply({ detail: "no" }, 500);
  el("beta-report-btn").click();
  await settle();
  assert.match(el("beta-report-status").textContent, /could not be made/);
  assert.equal(el("beta-report-result").hidden, true);
  assert.equal(el("beta-report-btn").disabled, false);
});

let blob = null;
let saved = null;
URL.createObjectURL = (b) => {
  blob = b;
  return "blob:x";
};
dom.window.HTMLAnchorElement.prototype.click = function () {
  saved = this.download;
};

test("the whole file is shown first, and exactly that is saved", async () => {
  const text = '{\n  "x": "<img src=x>"\n}\n';
  globalThis.fetch = async () => reply({ file_name: "beta-report-2026-12-27.json", text });
  el("beta-report-btn").click();
  await settle();
  assert.equal(el("beta-report-result").hidden, false);
  assert.equal(el("beta-report-text").textContent, text);
  assert.equal(el("beta-report-text").querySelector("img"), null);

  assert.deepEqual([blob, saved], [null, null]); // nothing is saved before the second click
  el("beta-report-save").click();
  assert.equal(await blob.text(), text);
  assert.equal(saved, "beta-report-2026-12-27.json");
  assert.match(el("beta-report-status").textContent, /has not been sent/);
});

test("an old report is hidden when a new one fails", async () => {
  globalThis.fetch = async () => reply({ detail: "no" }, 500);
  el("beta-report-btn").click();
  await settle();
  assert.equal(el("beta-report-result").hidden, true);
});
