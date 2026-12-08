const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');

require('../ui/send.js');

test('a memory sent by the client is only the host request body', () => {
  assert.deepEqual(PestoSend.memoryBody('  Synthetic note.  ', '', ''), { content: 'Synthetic note.' });
  assert.deepEqual(
    PestoSend.memoryBody('Synthetic note.', 'fixture', 'ns-1'),
    { content: 'Synthetic note.', agent_id: 'fixture', namespace_id: 'ns-1' },
  );
  assert.throws(() => PestoSend.memoryBody('   ', 'fixture', ''), /Enter a memory/);
});

test('the client shell does not start Docker or a local server', () => {
  const app = readFileSync(require.resolve('../ui/app.js'), 'utf8');
  const page = readFileSync(require.resolve('../ui/index.html'), 'utf8');
  for (const source of [app, page]) {
    assert.equal(source.includes('start_local'), false);
    assert.equal(source.includes('Docker.app'), false);
    assert.equal(source.includes('open -a'), false);
  }
  assert.equal(app.includes("api('POST', '/memories'"), true);
});
