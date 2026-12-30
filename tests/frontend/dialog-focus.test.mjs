// A dialog opens at its title, with focus on it. Focus used to go to the first control, which in a
// small window can lie far down: the browser scrolled there and the first-run screen opened at its
// end. The one dialog that wants something typed opens at its input.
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

const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const press = (key, shiftKey = false) => {
  const event = new dom.window.KeyboardEvent("keydown", { key, shiftKey, bubbles: true, cancelable: true });
  document.activeElement.dispatchEvent(event);
  return event.defaultPrevented;
};
const dialogs = [...document.querySelectorAll('.rc-overlay[role="dialog"]')];

test("every dialog of the page is covered", () => {
  assert.equal(dialogs.length, 8);
});

for (const dialog of dialogs) {
  test(`${dialog.id}: focus starts in sight, stays inside and returns`, async () => {
    const opener = document.getElementById("theme-toggle");
    opener.focus();
    dialog.hidden = false;
    await settle();
    const title = document.getElementById(dialog.getAttribute("aria-labelledby"));
    const typed = dialog.id === "power-mode-dialog";
    assert.equal(document.activeElement, typed ? document.getElementById("power-mode-input") : title);
    if (!typed) {
      assert.equal(title.tabIndex, -1);
      assert.equal(press("Tab"), false, "the browser goes on to the first control");
    }
    assert.equal(press("Tab", true), true, "backwards it must not leave the dialog");
    assert.ok(dialog.contains(document.activeElement) && document.activeElement !== title);
    dialog.hidden = true;
    await settle();
    assert.equal(document.activeElement, opener);
  });
}

test("no opener moves the focus itself: the way back would be lost", () => {
  const script = readFileSync(new URL("../../src/reclaim/api/static/app.js", import.meta.url), "utf8");
  for (const name of ["openPowerModeDialog", "openRelocateDialog", "openRelocateDeleteDialog"]) {
    const at = script.indexOf(`function ${name}(`);
    assert.ok(at > 0, name);
    assert.ok(!script.slice(at, script.indexOf("\n}\n", at)).includes(".focus("), name);
  }
  assert.match(script, /^ {2}initDialogKeyboardBehavior\(\);$/m);
});
