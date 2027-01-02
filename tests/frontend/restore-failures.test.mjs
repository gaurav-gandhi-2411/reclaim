// An Undo can finish with some items still in the vault. The page used to reload the list and say
// nothing about them (src/reclaim/api/static/app.js, renderRestoreFailures).
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html><body><div id="restore-failures" role="alert"></div><div id="batch-list"></div></body></html>');
globalThis.window = dom.window;
globalThis.document = dom.window.document;

const { renderBatchList, renderRestoreFailures } = await import("../../src/reclaim/api/static/app.js");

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

test("a folder that came back without git is named, apart from the failures", () => {
  const noted = { ...ok, original_path: "C:/<i>wt</i>", note: "git refuses to work in the folder" };
  renderRestoreFailures({ items: [ok, noted] });
  assert.ok(box().textContent.includes("1 folder is back, but not everything worked:"));
  assert.ok(box().textContent.includes("C:/<i>wt</i>: git refuses to work in the folder"));
  assert.equal(box().querySelector("i"), null);
  assert.ok(!box().textContent.includes("could not be restored"));
  renderRestoreFailures({ items: [failed("C:/held"), noted] });
  assert.equal(box().querySelectorAll("li").length, 2);
});

test("a restored batch can be tried again only while a folder is without git", () => {
  const batch = {
    batch_id: "b", method: "vault", quarantined_at: 1, item_count: 2, bytes_total_human: "1 B",
    restored_count: 2, without_git_count: 0, can_restore: true, restore_blocked_reason: null,
  };
  const button = (changes) => {
    renderBatchList([{ ...batch, ...changes }]);
    const found = document.querySelector("#batch-list button");
    return [found.textContent, found.disabled];
  };
  assert.deepEqual(button({}), ["Restore batch", true]);
  assert.deepEqual(button({ without_git_count: 1 }), ["Connect git again", false]);
  assert.deepEqual(button({ restored_count: 1, without_git_count: 1 }), ["Restore batch", false]);
  assert.deepEqual(button({ without_git_count: 1, can_restore: false }), ["Connect git again", true]);
});
