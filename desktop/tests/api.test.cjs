const { test } = require('node:test');
const assert = require('node:assert/strict');
require('../ui/api.js');

test('routes topic edits and dream requests through the command layer', async () => {
  const calls = [];
  const api = new globalThis.PestoApiClient(async (name, args) => { calls.push({ name, args }); return {}; });
  await api.updateGist({ expected_revision: 2 });
  await api.dream({ agent_id: 'synthetic' });
  assert.equal(calls[0].name, 'api_request');
  assert.equal(calls[0].args.method, 'PUT');
  assert.equal(calls[0].args.jsonBody.expected_revision, 2);
  assert.equal(calls[1].args.path, '/dream');
});
