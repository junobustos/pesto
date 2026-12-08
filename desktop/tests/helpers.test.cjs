const { test } = require('node:test');
const assert = require('node:assert/strict');
require('../ui/helpers.js');

test('snippets use a placeholder except when a newly minted key is supplied', () => {
  const placeholder = PestoHelpers.snippets('http', 'https://host.ts.net/', null, 'tenant');
  assert.equal(JSON.parse(placeholder).mcpServers.pesto.headers['X-API-Key'], '<api-key>');
  assert.equal(JSON.parse(placeholder).mcpServers.pesto.url, 'https://host.ts.net/mcp/');
  assert.equal(JSON.parse(PestoHelpers.snippets('stdio', '', 'lk_synthetic')).mcpServers.pesto.env.PESTO_API_KEY, 'lk_synthetic');
  assert.equal(JSON.parse(PestoHelpers.snippets('local', '', null, 'test')).mcpServers.pesto.env.PESTO_STDIO_AUTH, 'local');
});

test('show-once state clears and bound scopes hide administrator controls', () => {
  const state = PestoHelpers.showOnce();
  state.set('lk_synthetic');
  assert.equal(state.get(), 'lk_synthetic');
  state.clear();
  assert.equal(state.get(), null);
  assert.equal(PestoHelpers.isAdmin({ key_scope: 'agent' }), false);
  assert.equal(PestoHelpers.isAdmin({ key_scope: 'tenant' }), true);
});

test('transport warning matches local and tailnet address ranges', () => {
  for (const url of ['http://localhost:8080', 'http://127.0.0.1', 'http://host.ts.net', 'http://100.64.0.1', 'https://example.com']) assert.equal(PestoHelpers.insecure(url), false);
  for (const url of ['http://example.com', 'http://100.128.0.1']) assert.equal(PestoHelpers.insecure(url), true);
});
