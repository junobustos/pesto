const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, existsSync } = require("node:fs");
const vm = require("node:vm");

test("API client uses only the key for JSON and document requests", async () => {
  const requests = [];
  const context = {
    window: { location: { origin: "http://localhost:8080" } }, URL, FormData,
    fetch: async (url, options) => {
      requests.push({ url: String(url), options });
      return { ok: true, json: async () => ({ tenant_id: "local" }) };
    },
  };
  vm.runInNewContext(readFileSync("pesto_server/playground/js/api.js", "utf8"), context);
  const client = new context.window.Playground.ApiClient({
    apiKey: "synthetic-key",
    getToken: () => { throw new Error("Hosted token callbacks must not run"); },
  });
  await client.getTenant();
  await client.addDocument("synthetic text", { agentId: "example" });
  assert.equal(requests.length, 2);
  for (const request of requests) {
    assert.equal(request.options.headers["X-API-Key"], "synthetic-key");
    assert.equal(request.options.headers.Authorization, undefined);
  }
  assert.equal(typeof client.getConfig, "undefined");
});

test("old mock query parameter still requires a key session", async () => {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, {
      hidden: true, classList: { add() {}, remove() {} },
      addEventListener() {}, querySelectorAll: () => [], focus() {},
    });
    return elements.get(id);
  };
  let restored = 0;
  const context = {
    URLSearchParams, setTimeout, clearTimeout,
    localStorage: { getItem: () => null },
    document: { documentElement: { dataset: {} }, getElementById: element },
    window: {
      location: { search: "?mock=1", hostname: "localhost" },
      matchMedia: () => ({ matches: false }), sessionStorage: {},
      Playground: {
        graph: { init() {}, getSpacing: () => 1 },
        keySession: () => ({ restore: async () => { restored++; return null; } }),
      },
    },
  };
  vm.runInNewContext(readFileSync("pesto_server/playground/js/app.js", "utf8"), context);
  await new Promise(setImmediate);
  assert.equal(restored, 1);
  assert.equal(element("signin-overlay").hidden, false);
});

test("minting a key sends the agent id, and graph requests name the agent", async () => {
  const requests = [];
  const context = {
    window: { location: { origin: "http://localhost:8080" } }, URL, FormData,
    fetch: async (url, options) => {
      requests.push({ url: String(url), body: options.body });
      return { ok: true, json: async () => ({ api_key: "lk_new", key: {} }) };
    },
  };
  vm.runInNewContext(readFileSync("pesto_server/playground/js/api.js", "utf8"), context);
  const client = new context.window.Playground.ApiClient({ apiKey: "synthetic-key" });
  await client.mintKey({ label: "rover-mcp", agentId: "rover" });
  await client.getGraph({ agentId: "rover", namespaceId: "ns-1" });
  const minted = JSON.parse(requests[0].body);
  assert.equal(minted.agent_id, "rover");
  assert.equal(minted.label, "rover-mcp");
  const graph = new URL(requests[1].url);
  assert.equal(graph.searchParams.get("agent_id"), "rover");
  assert.equal(graph.searchParams.get("namespace_id"), "ns-1");
});

test("every bundled script exists and no demo script ships", () => {
  const root = "pesto_server/playground/";
  const html = readFileSync(root + "index.html", "utf8");
  assert.equal(html.includes("mock.js"), false);
  for (const [, script] of html.matchAll(/<script src="([^"?]+)/g)) {
    assert.ok(existsSync(root + script), script);
  }
});
