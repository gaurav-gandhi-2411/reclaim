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
    const last = document.activeElement;
    assert.equal(press("Tab"), true, "nor forwards from the last control");
    const first = document.activeElement;
    assert.ok(dialog.contains(first) && (first !== last || dialog.querySelectorAll("button").length === 1));
    for (const backwards of [false, true]) {
      document.activeElement.blur(); // what a click on plain text does
      assert.equal(press("Tab", backwards), true);
      assert.equal(document.activeElement, backwards ? last : first);
    }
    dialog.hidden = true;
    await settle();
    assert.equal(document.activeElement, opener);
  });
}

test("Escape closes every dialog", async () => {
  // The buttons' own handlers are wired by the page's start, which does not run here.
  const script = readFileSync(new URL("../../src/reclaim/api/static/app.js", import.meta.url), "utf8").replaceAll("\r\n", "\n");
  const list = script.slice(script.indexOf("const DIALOG_ESCAPE_CLOSE_BUTTON_IDS"));
  for (const dialog of dialogs) {
    const id = list.slice(0, list.indexOf("};")).match(new RegExp(`"${dialog.id}": "([^"]+)"`))?.[1];
    if (dialog.id === "first-run-overlay") {
      assert.equal(id, undefined, "it has nothing to cancel, so it is only hidden");
    } else {
      assert.ok(dialog.contains(document.getElementById(id)), dialog.id);
      assert.match(id, /-(cancel|close)$/, "Escape must never confirm");
    }
    dialog.hidden = false;
    await settle();
    let clicked = null;
    if (id) document.getElementById(id).addEventListener("click", () => (clicked = id), { once: true });
    press("Escape");
    assert.equal(id ? clicked : dialog.hidden, id ?? true, dialog.id);
    dialog.hidden = true;
    await settle();
  }
});

test("with two dialogs open the keys go to the one that covers the other", async () => {
  // The Move dialog opens when its check is done, also below "How this works" opened meanwhile.
  const [below, above] = ["relocate-dialog", "how-it-works-dialog"]
    .map((id) => document.getElementById(id))
    .sort((a, b) => (a.compareDocumentPosition(b) & 4 ? -1 : 1));
  above.hidden = false;
  await settle();
  below.hidden = false;
  await settle();
  press("Tab");
  assert.ok(above.contains(document.activeElement), document.activeElement.id);
  let closed = null;
  for (const d of [above, below]) {
    d.querySelector('[id$="-cancel"], [id$="-close"]').addEventListener("click", () => (closed ??= d), { once: true });
  }
  press("Escape");
  assert.equal(closed, above);
  above.hidden = below.hidden = true;
  await settle();
});

test("the Move dialog gives focus back to the button that opened it", () => {
  const script = readFileSync(new URL("../../src/reclaim/api/static/app.js", import.meta.url), "utf8").replaceAll("\r\n", "\n");
  const body = script.slice(script.indexOf("async function planRelocate("));
  const steps = ["button.disabled = false;", "button.focus();", "openRelocateDialog(plan);"].map((s) => body.indexOf(s));
  assert.ok(steps[0] > 0 && steps[0] < steps[1] && steps[1] < steps[2], String(steps));
  const back = "button.disabled = false;\n    if (document.activeElement === document.body) button.focus();";
  const plan = body.slice(0, body.indexOf("\n}\n"));
  assert.equal(plan.split(back).length, 3, "also when the check is refused");
});

test("no opener moves the focus itself: the way back would be lost", () => {
  const script = readFileSync(new URL("../../src/reclaim/api/static/app.js", import.meta.url), "utf8").replaceAll("\r\n", "\n");
  const openers = [...script.matchAll(/^(?:async )?function (\w*(?:open\w*Dialog|Confirm\w*Dialog)\w*)\(/gm)].map((m) => m[1]);
  assert.ok(openers.length >= 4, openers.join());
  for (const name of openers.filter((n) => !/^(close|initDialog)/.test(n))) {
    const at = script.indexOf(`function ${name}(`);
    assert.ok(at > 0, name);
    assert.ok(!script.slice(at, script.indexOf("\n}\n", at)).includes(".focus("), name);
  }
  assert.match(script, /^ {2}initDialogKeyboardBehavior\(\);$/m);
});
