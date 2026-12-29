// Settings: a switch turned off whose Windows task could not be removed. The change is saved, so the
// switch stays off, and the page says what is left. Real JSDOM + the real app.js, fetch faked.
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM(
  "<!doctype html><html><body>" +
    '<input id="autoclean-enabled-checkbox" type="checkbox" /><p id="autoclean-task-note"></p>' +
    '<p id="autoclean-status"></p>' +
    '<input id="notifications-enabled-checkbox" type="checkbox" />' +
    '<span id="notifications-enabled-text"></span><p id="notifications-threshold-note"></p>' +
    '<p id="notifications-status"></p>' +
    "</body></html>"
);
globalThis.window = dom.window;
globalThis.document = dom.window.document;

const { loadAutoCleanSettings, loadNotificationsSettings } = await import(
  "../../src/reclaim/api/static/app.js"
);
const byId = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const PROBLEM = "It is off, but Windows did not remove the scheduled task <b>x</b>.";

for (const [name, load] of [
  ["autoclean", loadAutoCleanSettings],
  ["notifications", loadNotificationsSettings],
]) {
  test(`${name}: off stays off, the problem is shown as text, and the next change clears it`, async () => {
    let problem = PROBLEM;
    globalThis.fetch = async (_path, options = {}) => ({
      ok: true,
      status: 200,
      statusText: "",
      headers: { get: () => "application/json" },
      json: async () => ({
        enabled: options.method === "POST" ? JSON.parse(options.body).enabled : true,
        disk_threshold_percent: 80,
        task_registered: true,
        task_state: "Ready",
        task_problem: options.method === "POST" ? problem : null,
      }),
    });
    await load();
    const box = byId(`${name}-enabled-checkbox`);
    const status = byId(`${name}-status`);
    assert.equal(box.checked, true);

    box.checked = false;
    box.dispatchEvent(new dom.window.Event("change"));
    await settle();
    assert.equal(box.checked, false);
    assert.equal(status.textContent, PROBLEM);
    assert.equal(status.children.length, 0);
    assert.match(status.className, /rc-form-error/);

    problem = null;
    box.checked = true;
    box.dispatchEvent(new dom.window.Event("change"));
    await settle();
    assert.equal(status.textContent, "");
    assert.doesNotMatch(status.className, /rc-form-error/);
  });
}

test("autoclean: when Windows does not answer, the page does not claim there is no task", async () => {
  globalThis.fetch = async (_path, options = {}) => ({
    ok: true,
    status: 200,
    statusText: "",
    headers: { get: () => "application/json" },
    json: async () => ({ enabled: false, task_registered: options.method === "POST" ? null : true, task_problem: null }),
  });
  await loadAutoCleanSettings();
  const box = byId("autoclean-enabled-checkbox");
  box.checked = false;
  box.dispatchEvent(new dom.window.Event("change"));
  await settle();
  assert.match(byId("autoclean-task-note").textContent, /did not say/);
  assert.doesNotMatch(byId("autoclean-task-note").textContent, /No weekly task/);
});
