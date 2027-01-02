// ADR-0059: the excluded-folders panel in Settings. A real JSDOM and the real app.js, fetch faked.
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM(
  '<!doctype html><html data-mode="simple"><body>' +
    '<h2 id="exclusions-heading" tabindex="-1">Excluded folders</h2>' +
    '<div id="settings-state"></div><div id="settings-content"></div>' +
    '<div id="exclusions-state"></div><ul id="exclusions-list"></ul>' +
    '<form id="exclusions-form"><input id="exclusions-input" type="text" disabled />' +
    '<button id="exclusions-add-btn" type="submit" disabled>Exclude folder</button></form>' +
    '<p id="exclusions-status"></p></body></html>'
);
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { loadExclusionSettings, describeExclusionChange, openExclusionSettings, renderScanStatus } =
  await import("../../src/reclaim/api/static/app.js");

const reply = (body, status = 200) => ({
  ok: status < 400,
  status,
  statusText: "",
  headers: { get: () => "application/json" },
  json: async () => body,
});
const el = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const FOLDER = { entry: "D:/a <b>", shown: "D:\\a <b>", removable: true, is_name: false };
const NAME = { entry: "some-name", shown: "some-name", removable: false, is_name: true };
const LIST = { entries: [FOLDER, NAME], config_path: "x", problem: null };

function serve(...replies) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push([url, options.method ?? "GET", options.body]);
    return replies.shift();
  };
  return calls;
}

test("loading, then the list as text; only a folder has a Remove button", async () => {
  serve(reply(LIST));
  const loading = loadExclusionSettings();
  assert.match(el("exclusions-state").textContent, /Loading/);
  assert.equal(el("exclusions-input").disabled, true);
  await loading;

  assert.equal(el("exclusions-state").textContent, "");
  assert.equal(el("exclusions-list").querySelectorAll("li").length, 2);
  assert.equal(el("exclusions-list").querySelectorAll("b").length, 0);
  assert.equal(el("exclusions-list").querySelectorAll("button").length, 1);
  assert.match(el("exclusions-list").textContent, /Set in config\.toml/);
  assert.equal(el("exclusions-input").disabled, false);
});

test("empty, error and locked states", async () => {
  serve(reply({ ...LIST, entries: [] }));
  await loadExclusionSettings();
  assert.match(el("exclusions-state").textContent, /No excluded folders/);

  serve(reply({ detail: "boom" }, 500));
  await loadExclusionSettings();
  assert.match(el("exclusions-state").textContent, /Could not load.*boom/);
  assert.equal(el("exclusions-add-btn").disabled, true);

  serve(reply({ ...LIST, problem: "Open config.toml and correct it." }));
  await loadExclusionSettings();
  assert.match(el("exclusions-state").textContent, /cannot be changed.*correct it/);
  assert.equal(el("exclusions-add-btn").disabled, true);
  assert.equal(el("exclusions-list").querySelector("button").disabled, true);
});

test("removing asks first, names the folder, and does nothing on Cancel", async () => {
  let asked = "";
  dom.window.confirm = (text) => {
    asked = text;
    return false;
  };
  const calls = serve(reply(LIST));
  await loadExclusionSettings();
  el("exclusions-list").querySelector("button").click();
  await settle();
  assert.match(asked, /D:\\a <b>/);
  assert.match(asked, /look inside it again/);
  assert.equal(calls.length, 1);

  dom.window.confirm = () => true;
  const more = serve(
    reply({ ...LIST, entries: [NAME], folder: FOLDER.shown, changed: true, notes: [] })
  );
  el("exclusions-list").querySelector("button").click();
  await settle();
  assert.deepEqual(more[0], [
    "/api/settings/exclusions/remove",
    "POST",
    JSON.stringify({ entry: FOLDER.entry }),
  ]);
  assert.match(el("exclusions-status").textContent, /no longer excluded/);
});

test("the form adds a folder, and a refusal is shown with its reason", async () => {
  const calls = serve(reply(LIST), reply({ detail: "There is no folder at D:\\x." }, 400));
  await loadExclusionSettings();
  el("exclusions-input").value = "D:\\x";
  el("exclusions-form").requestSubmit();
  await settle();
  assert.deepEqual(calls[1], ["/api/settings/exclusions", "POST", '{"path":"D:\\\\x"}']);
  assert.equal(el("exclusions-status").textContent, "There is no folder at D:\\x.");
  assert.equal(el("exclusions-input").value, "D:\\x");
  assert.equal(el("exclusions-input").disabled, false);
});

test("the typed path is sent as it is: a no-break space can be part of a name", async () => {
  const calls = serve(reply(LIST), reply({ detail: "no" }, 400));
  await loadExclusionSettings();
  el("exclusions-input").value = "D:\\nb\u00a0";
  el("exclusions-form").requestSubmit();
  await settle();
  assert.equal(JSON.parse(calls[1][2]).path, "D:\\nb\u00a0");
});

test("a scan that an exclusion stopped says why", () => {
  document.body.insertAdjacentHTML("beforeend", '<p id="scan-status"></p>');
  renderScanStatus({ status: "cancelled", entries_total: 3, error: "The list changed." });
  assert.match(el("scan-status").textContent, /before it was stopped\. The list changed\./);
  renderScanStatus({ status: "cancelled", entries_total: 3, error: null });
  assert.match(el("scan-status").textContent, /before it was stopped\.$/);
});

test("what a change did is said in words", () => {
  assert.equal(
    describeExclusionChange({ folder: "D:\\x", changed: false, covered_by: "D:\\" }, false),
    "D:\\x was already excluded by D:\\. Nothing was changed."
  );
  assert.match(
    describeExclusionChange({ folder: "D:\\x", covered_by: "*x*", notes: ["Later."] }, true),
    /stays excluded because of \*x\*\. Later\./
  );
  const link = { folder: "D:\\p\\x", covered_by: "D:\\p", real_place: "D:\\y" };
  assert.match(
    describeExclusionChange(link, true),
    /stays excluded because of D:\\p\. It leads to D:\\y; that folder is no longer excluded\.$/
  );
  assert.match(
    describeExclusionChange({ ...link, covered_by: null }, true),
    /^D:\\p\\x is no longer excluded\..*again\. It leads to D:\\y; that folder is no longer excluded\.$/
  );
});

test("Simple mode leads straight to the list", async () => {
  const store = {};
  globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => (store[k] = v) };
  globalThis.fetch = () => new Promise(() => {}); // the rest of Settings keeps loading
  let scrolled = 0;
  el("exclusions-heading").scrollIntoView = () => (scrolled += 1);
  openExclusionSettings();
  assert.equal(document.documentElement.getAttribute("data-mode"), "advanced");
  assert.equal(document.activeElement.id, "exclusions-heading");
  // From Advanced it stays there
  openExclusionSettings();
  assert.equal(document.documentElement.getAttribute("data-mode"), "advanced");
  assert.equal(scrolled, 2);
});
