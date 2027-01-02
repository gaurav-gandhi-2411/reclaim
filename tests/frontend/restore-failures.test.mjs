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
  const both = "Restore the rest and connect git again";
  assert.deepEqual(button({ restored_count: 1, without_git_count: 1 }), [both, false]);
  assert.deepEqual(button({ restored_count: 1, left_count: 1, without_git_count: 1 }), [both, false]);
  // The other item is in the Recycle Bin, deleted or purged: it never counts as restored.
  const noneLeft = { restored_count: 1, left_count: 0 };
  assert.deepEqual(button({ ...noneLeft, without_git_count: 1 }), ["Connect git again", false]);
  assert.deepEqual(button(noneLeft), ["Restore batch", true]);
  assert.deepEqual(button({ without_git_count: 1, can_restore: false }), ["Connect git again", true]);
});

test("the list says which folder is without git, and why, also after a reload", () => {
  renderBatchList([{
    batch_id: "b", method: "vault", quarantined_at: 1, item_count: 2, bytes_total_human: "1 B",
    restored_count: 1, left_count: 1, without_git_count: 1, can_restore: true,
    restore_blocked_reason: null,
    items: [{ original_path: "C:/<i>wt</i>", note: null, git_note: "git does not work here" }],
  }]);
  const list = document.getElementById("batch-list");
  assert.ok(list.textContent.includes("C:/<i>wt</i>: git does not work here"));
  assert.equal(list.querySelector("i"), null);
});

test("an incomplete copy is told, beside a folder without git and a failure", () => {
  const part = { ...ok, original_path: "C:/<i>p</i>", incomplete: "2 files had been deleted", note: "no git" };
  renderRestoreFailures({ items: [part, failed("C:/held")] });
  assert.ok(box().textContent.includes("C:/<i>p</i>: 2 files had been deleted"));
  assert.ok(box().textContent.includes("C:/<i>p</i>: no git"));
  assert.ok(box().textContent.includes("1 item could not be restored"));
  assert.equal(box().querySelector("i"), null);
});

test("Connect git again asks for a restore of that batch", async () => {
  const asked = [];
  const before = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    asked.push([String(url), options?.method]);
    throw new Error("stop here");
  };
  try {
    renderBatchList([{
      batch_id: "b 1", method: "vault", quarantined_at: 1, item_count: 1, bytes_total_human: "1 B",
      restored_count: 1, without_git_count: 1, can_restore: true, restore_blocked_reason: null,
    }]);
    document.body.insertAdjacentHTML("beforeend", '<div id="quarantine-state"></div><div id="quarantine-content"></div>');
    document.querySelector("#batch-list button").click();
    await new Promise((done) => setTimeout(done, 20));
  } finally {
    globalThis.fetch = before;
  }
  assert.deepEqual(asked[0], ["/api/restore/b%201", "POST"]);
});
