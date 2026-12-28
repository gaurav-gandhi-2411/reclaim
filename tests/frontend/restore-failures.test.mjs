// An Undo can finish with some items still in the vault. The page used to reload the list and say
// nothing about them (src/reclaim/api/static/app.js, renderRestoreFailures).
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html><body><div id="restore-failures" role="alert"></div></body></html>');
globalThis.window = dom.window;
globalThis.document = dom.window.document;

const { renderRestoreFailures } = await import("../../src/reclaim/api/static/app.js");

const box = () => document.getElementById("restore-failures");
const ok = { original_path: "C:/a", succeeded: true, error: null, restore_unsupported: false };
const failed = (path) => ({
  original_path: path,
  succeeded: false,
  error: "It is still safe in the vault.",
  restore_unsupported: false,
});

test("a restore with a held folder says which one and why", () => {
  renderRestoreFailures({ items: [ok, failed("C:/<b>x</b>")] });
  const alert = box();
  assert.ok(alert.textContent.includes("1 item could not be restored"));
  assert.ok(alert.textContent.includes("C:/<b>x</b>: It is still safe in the vault."));
  assert.equal(alert.querySelector("b"), null, "a path is shown as text, never as markup");
});

test("a complete restore, or items that were never restorable, say nothing", () => {
  renderRestoreFailures({ items: [ok, { ...failed("C:/r"), restore_unsupported: true }] });
  assert.equal(box().textContent, "");
  renderRestoreFailures({ items: [failed("C:/old")] });
  renderRestoreFailures(null); // the next restore starts
  assert.equal(box().textContent, "");
});

test("a long list is cut with a count", () => {
  renderRestoreFailures({ items: Array.from({ length: 14 }, (_, n) => failed(`C:/${n}`)) });
  assert.equal(box().querySelectorAll("li").length, 10);
  assert.ok(box().textContent.includes("and 4 more."));
});
