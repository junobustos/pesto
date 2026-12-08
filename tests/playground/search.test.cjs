const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

test("Clear search hides a populated inspector before restoring the empty drawer", async () => {
  const elements = new Map();
  const createElement = () => ({
    hidden: true, style: {}, children: [], listeners: {},
    append(...children) { this.children.push(...children); },
    appendChild(child) { this.children.push(child); return child; },
    set innerHTML(value) { assert.equal(value, ""); this.children = []; },
    addEventListener(type, listener) { this.listeners[type] = listener; },
  });
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, createElement());
    return elements.get(id);
  };
  let graphClears = 0;
  let drawerOpen = false;
  const playground = {
    panels: {}, DOMAINS: [], DOMAIN_COLORS: {}, DOMAIN_LABELS: {},
    graph: { showSearch() {}, clearSearch() { graphClears++; } },
    ui: { openDrawer() { drawerOpen = true; }, closeDrawer() { drawerOpen = false; } },
  };
  const context = {
    window: { Playground: playground },
    document: { getElementById: element, createElement, createTextNode: (text) => text },
  };
  for (const script of ["search", "inspector"]) {
    vm.runInNewContext(readFileSync(`pesto_server/playground/js/panels/${script}.js`, "utf8"), context);
  }
  const app = {
    scope: () => ({}),
    toast(message) { assert.fail(message); },
    client: {
      searchExplain: async () => ({ trace: { domain_weights: {}, candidates: [] }, results: [] }),
      getMemoryTrace: async (id) => ({
        id, text: "Synthetic memory", agent_id: "test", salience: 1,
        reference_frame: {}, retrievals: [], linked_memories: [],
      }),
    },
  };
  playground.panels.search.init(app);
  playground.panels.inspector.init(app);
  element("topk-select").value = "3";

  await playground.panels.search.runQuery("Synthetic query");
  assert.equal(element("why-panel").hidden, false);
  assert.equal(element("clear-search-btn").hidden, false);
  await playground.panels.inspector.show(2);
  assert.equal(element("inspector").hidden, false);
  assert.ok(element("inspector").children.length > 0);
  assert.equal(element("drawer-empty").hidden, true);
  assert.equal(drawerOpen, true);

  element("clear-search-btn").listeners.click();

  assert.equal(element("inspector").hidden, true, "Clear must hide the populated inspector");
  assert.equal(element("drawer-empty").hidden, false);
  assert.equal(element("why-panel").hidden, true);
  assert.equal(element("clear-search-btn").hidden, true);
  assert.equal(graphClears, 1);
  assert.equal(drawerOpen, false);

  // Clearing does not prevent inspecting a memory again.
  await playground.panels.inspector.show(2);
  assert.equal(element("inspector").hidden, false);
  assert.equal(element("drawer-empty").hidden, true);
  assert.equal(drawerOpen, true);
});
