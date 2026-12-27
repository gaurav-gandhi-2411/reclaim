// An Undo can finish with some items still in the vault. The page used to reload the list and say
// nothing about them (src/reclaim/api/static/app.js, renderRestoreFailures).
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html><body><div id="batch-list"></div></body></html>');
globalThis.window = dom.window;
globalThis.document = dom.window.document;

const { renderRestoreFailures } = await import("../../src/reclaim/api/static/app.js");

const list = () => document.getElementById("batch-list");
const ok = { original_path: "C:/a", succeeded: true, error: null, restore_unsupported: false };
const failed = (path) => ({
  original_path: path,
  succeeded: false,
  error: "It is still safe in the vault.",
  restore_unsupported: false,
});

test("a restore with a held folder says which one and why", () => {
  list().innerHTML = "<article>batch</article>";
  renderRestoreFailures({ items: [ok, failed("C:/<b>x</b>")] });
  const alert = list().querySelector('[role="alert"]');
  assert.ok(alert.textContent.includes("1 item could not be restored"));
  assert.ok(alert.textContent.includes("C:/<b>x</b>: It is still safe in the vault."));
  assert.equal(alert.querySelector("b"), null, "a path is shown as text, never as markup");
  assert.equal(list().firstElementChild, alert);
});

test("a complete restore, or items that were never restorable, say nothing", () => {
  list().innerHTML = "";
  renderRestoreFailures({ items: [ok, { ...failed("C:/r"), restore_unsupported: true }] });
  renderRestoreFailures(null);
  assert.equal(list().textContent, "");
});

test("a long list is cut with a count", () => {
  list().innerHTML = "";
  renderRestoreFailures({ items: Array.from({ length: 14 }, (_, n) => failed(`C:/${n}`)) });
  assert.equal(list().querySelectorAll("li").length, 10);
  assert.ok(list().textContent.includes("and 4 more."));
});
