const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");

function setup(getTenant) {
  const context = { window: { Playground: {} } };
  vm.runInNewContext(readFileSync("pesto_server/playground/js/auth.js", "utf8"), context);
  const values = new Map();
  const storage = {
    getItem: (key) => values.get(key),
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  };
  const keysSent = [];
  const session = context.window.Playground.keySession({
    storage,
    createClient: (key) => { keysSent.push(key); return { getTenant }; },
  });
  return { session, values, keysSent };
}

test("only validated keys are saved; disconnect removes the session", async () => {
  const { session, values, keysSent } = setup(async () => ({ tenant_id: "local" }));
  const result = await session.connect("  fixture-key  ");
  assert.equal(result.tenant.tenant_id, "local");
  assert.equal(values.size, 1);
  assert.deepEqual(keysSent, ["fixture-key"]);
  assert.equal((await session.restore()).tenant.tenant_id, "local");
  session.disconnect();
  assert.equal(values.size, 0);
  assert.equal(await session.restore(), null);
});

test("invalid keys are never persisted", async () => {
  const { session, values } = setup(async () => { throw Object.assign(new Error("invalid"), { status: 401 }); });
  await assert.rejects(session.connect("invalid-key"));
  assert.equal(values.size, 0);
});

test("restoring a revoked key clears it", async () => {
  let revoked = false;
  const { session, values } = setup(async () => {
    if (revoked) throw Object.assign(new Error("revoked"), { status: 401 });
    return { tenant_id: "local" };
  });
  await session.connect("fixture-key");
  revoked = true;
  await assert.rejects(session.restore());
  assert.equal(values.size, 0);
});

test("temporary server failures do not discard the saved key", async () => {
  let offline = false;
  const { session, values } = setup(async () => {
    if (offline) throw new Error("offline");
    return { tenant_id: "local" };
  });
  await session.connect("fixture-key");
  offline = true;
  await assert.rejects(session.restore());
  assert.equal(values.size, 1);
});
