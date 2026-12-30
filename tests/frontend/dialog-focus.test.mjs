// A dialog opens at its title. Focus goes to its first control, and in a small window that one can
// lie far down: the browser then scrolled there and the first-run screen opened at its end.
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
globalThis.MutationObserver = dom.window.MutationObserver;
// jsdom does no layout: without this every control counts as not visible.
Object.defineProperty(dom.window.HTMLElement.prototype, "offsetParent", { get: () => document.body });
const { initDialogKeyboardBehavior } = await import("../../src/reclaim/api/static/app.js");
initDialogKeyboardBehavior();

for (const id of ["first-run-overlay", "how-it-works-dialog", "power-mode-dialog"]) {
  test(`${id}: focus moves in without scrolling`, async () => {
    const calls = [];
    const focus = dom.window.HTMLElement.prototype.focus;
    dom.window.HTMLElement.prototype.focus = function (options) {
      calls.push([this, options]);
      focus.call(this, options);
    };
    const dialog = document.getElementById(id);
    dialog.hidden = false;
    await new Promise((resolve) => setTimeout(resolve, 5));
    dom.window.HTMLElement.prototype.focus = focus;
    assert.equal(calls.length, 1);
    assert.ok(dialog.contains(document.activeElement), "focus is inside");
    assert.equal(calls[0][1]?.preventScroll, true);
    dialog.hidden = true;
    await new Promise((resolve) => setTimeout(resolve, 5));
  });
}
