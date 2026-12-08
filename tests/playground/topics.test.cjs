const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

function loadTopics() {
  const elements = new Map();
  const createElement = (tag) => ({
    tag,
    hidden: false,
    className: "",
    type: "",
    textContent: "",
    children: [],
    listeners: {},
    append(...nodes) { this.children.push(...nodes); },
    appendChild(child) { this.children.push(child); return child; },
    addEventListener(type, listener) { this.listeners[type] = listener; },
    set innerHTML(value) {
      assert.equal(value, "");
      this.children = [];
    },
  });
  const playground = { panels: {} };
  const context = {
    window: { Playground: playground },
    document: {
      getElementById() { return null; },
      createElement,
    },
  };
  vm.runInNewContext(
    readFileSync("pesto_server/playground/js/panels/topics.js", "utf8"),
    context
  );
  return { playground, createElement };
}

test("topic page shows the gist, history, provenance, pins, and relations", () => {
  const { playground, createElement } = loadTopics();
  const root = createElement("div");
  const page = {
    slug: "entities/rover",
    title: "Rover",
    pinned: true,
    gist_revision: 2,
    gist_origin: "dream",
    allow_dream_overwrite: false,
    rebuild_state: "idle",
    rebuild_error: null,
    gist: {
      action_id: 9,
      text: "The rover inspects the pond.",
      pinned: true,
      archived: false,
      provenance: { source_type: "derived", source_id: "wiki:entities/rover" },
      relations: [],
    },
    versions: [
      {
        revision: 1,
        action_id: 4,
        text: "Yellow wheels.",
        superseded_at: "2026-11-01T00:00:00+00:00",
      },
      {
        revision: 2,
        action_id: 9,
        text: "The rover inspects the pond.",
        superseded_at: null,
      },
    ],
    evidence: [
      {
        action_id: 3,
        text: "Wheel encoder reads 12 ticks.",
        agent_id: "writer",
        pinned: true,
        archived: false,
        superseded: false,
        contradicted: true,
        provenance: { source_type: "observed", source_id: "wiki:entities/rover" },
        relations: [
          { type: "contradicts", direction: "outgoing", other_action_id: 5 },
        ],
      },
      {
        action_id: 5,
        text: "Wheel encoder reads 9 ticks.",
        agent_id: "writer",
        pinned: false,
        archived: false,
        superseded: true,
        contradicted: false,
        provenance: { source_type: "observed" },
        relations: [
          { type: "supersedes", direction: "incoming", other_action_id: 8 },
        ],
      },
    ],
  };

  playground.panels.topics.renderPage(root, page);
  const text = JSON.stringify(root.children.map((node) => node.textContent));
  const nested = JSON.stringify(root);

  assert.match(nested, /The rover inspects the pond/);
  assert.match(nested, /Yellow wheels/);
  assert.match(nested, /revision 1/);
  assert.match(nested, /revision 2/);
  assert.match(nested, /Wheel encoder reads 12 ticks/);
  assert.match(nested, /source derived/);
  assert.match(nested, /wiki:entities\/rover/);
  assert.match(nested, /pinned/);
  assert.match(nested, /contradicts to #5/);
  assert.match(nested, /supersedes from #8/);
  assert.match(nested, /superseded/);
  assert.equal(text.includes("undefined"), false);
});
