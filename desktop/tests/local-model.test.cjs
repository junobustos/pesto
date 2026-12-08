const { test } = require('node:test');
const assert = require('node:assert/strict');
require('../ui/local-model.js');

test('local model guard only permits local profiles on loopback', () => {
  assert.equal(mayManageLocalModel({ kind: 'local', base_url: 'http://127.0.0.1:8080' }), true);
  assert.equal(mayManageLocalModel({ kind: 'tailnet', base_url: 'http://100.64.0.1:8080' }), false);
  assert.equal(mayManageLocalModel({ kind: 'local', base_url: 'https://example.com' }), false);
  assert.equal(mayManageLocalModel({ kind: 'other', base_url: 'http://localhost:8080' }), false);
  assert.equal(mayManageLocalModel(null), false);
});

require('../ui/model-panel.js');

test('local model settings are copy-only and the panel is hidden for remote profiles', async () => {
  const nodes = new Map();
  globalThis.document = { getElementById(id) { if (!nodes.has(id)) nodes.set(id, { value: '', textContent: '', hidden: false, checked: false, events: {}, addEventListener(name, fn) { this.events[name] = fn; } }); return nodes.get(id); } };
  const calls = [], copies = [];
  const state = { profile: { kind: 'tailnet', base_url: 'https://example.ts.net' } };
  const panel = globalThis.PestoModelPanel.init({ state, invoke: async (name, args) => { calls.push({ name, args }); return args.request.action === 'env' ? 'PESTO_LLM_MODEL=synthetic' : 'running'; }, open: async () => null, copy: text => copies.push(text), message: () => {}, errorText: String });
  panel.sync();
  assert.equal(nodes.get('model-tab').hidden, true);
  assert.equal(calls.length, 0);
  state.profile = { kind: 'local', base_url: 'http://127.0.0.1:8080' };
  panel.sync();
  assert.equal(nodes.get('model-tab').hidden, false);
  await nodes.get('model-env').events.click();
  await new Promise(resolve => setTimeout(resolve, 0));
  nodes.get('model-copy').events.click();
  assert.deepEqual(copies, ['PESTO_LLM_MODEL=synthetic']);
  assert.ok(calls.every(call => call.name === 'local_model_command'));
  panel.reset();
});

test('install shows streamed output and elapsed time before completion', async () => {
  const nodes = new Map();
  globalThis.document = { getElementById(id) { if (!nodes.has(id)) nodes.set(id, { value: '', textContent: '', hidden: false, checked: false, events: {}, addEventListener(name, fn) { this.events[name] = fn; } }); return nodes.get(id); } };
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const state = { profile: { kind: 'local', base_url: 'http://localhost:8080' } };
  globalThis.PestoModelPanel.init({ state, invoke: async (name, args) => {
    if (name === 'local_model_progress') return { method: 'install (auto)', elapsed_seconds: 3, output: 'Trying source installation…', active: true };
    if (args.request.action === 'install') return pending;
    return '';
  }, open: async () => null, copy: () => {}, message: () => {}, errorText: String });
  document.getElementById('model-method').value = 'auto';
  const run = nodes.get('model-install').events.click();
  await new Promise(resolve => setTimeout(resolve, 450));
  assert.match(nodes.get('model-progress').textContent, /install \(auto\).*3s/);
  assert.match(nodes.get('model-output').textContent, /Trying source/);
  finish('Done');
  await run;
  assert.equal(nodes.get('model-output').textContent, 'Done');
});
