// The weekly notification's button opens the page at #digest: the advanced view is shown for this
// visit (the panel does not exist in the simple one) and the saved choice is left alone.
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
globalThis.fetch = async () => {
  throw new Error("offline");
};
let scrolled = 0;
dom.window.Element.prototype.scrollIntoView = () => {
  scrolled += 1;
};
const { showDigestFromLink } = await import("../../src/reclaim/api/static/app.js");
const mode = () => document.documentElement.getAttribute("data-mode");

test("without the link nothing changes", async () => {
  await showDigestFromLink();
  assert.equal(mode(), "simple");
  assert.equal(scrolled, 0);
});

test("the link shows the digest and does not change the saved view", async () => {
  dom.window.location.hash = "#digest";
  await showDigestFromLink();
  assert.equal(mode(), "advanced");
  assert.equal(document.getElementById("dashboard-mode-toggle").textContent, "Switch to Simple");
  assert.equal(document.getElementById("view-overview").dataset.active, "true");
  assert.equal(document.activeElement.id, "digest-heading");
  assert.equal(scrolled, 2);
  assert.equal(localStorage.getItem("reclaim-dashboard-mode"), null);
});
