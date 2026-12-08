const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');

require('../ui/settle.js');

test('an idle pipeline reloads once more and does not wait', async () => {
  const gaps = [];
  let reads = 0;
  let refreshes = 0;
  const settle = PestoSettle.create({
    pause(ms) { gaps.push(ms); return Promise.resolve(); },
  });
  const idle = await settle.afterWrite(async () => {
    reads += 1;
    return 0;
  }, async () => { refreshes += 1; });
  assert.equal(idle, true);
  assert.equal(reads, 1);
  assert.equal(refreshes, 2);
  assert.deepEqual(gaps, []);
});

test('a queued write reloads after the pipeline goes idle, a second apart', async () => {
  const gaps = [];
  let reads = 0;
  const refreshes = [];
  const settle = PestoSettle.create({
    pause(ms) { gaps.push(ms); return Promise.resolve(); },
  });
  const idle = await settle.afterWrite(async () => {
    reads += 1;
    return reads < 3 ? 1 : 0;
  }, async () => { refreshes.push(reads); });
  assert.equal(idle, true);
  assert.equal(reads, 3);
  assert.deepEqual(gaps, [1000, 1000]);
  assert.deepEqual(refreshes, [0, 3]);
});

test('a stuck pipeline stops at the wait budget', async () => {
  const gaps = [];
  let reads = 0;
  const settle = PestoSettle.create({
    pause(ms) { gaps.push(ms); return Promise.resolve(); },
    maxWaits: 3,
  });
  const idle = await settle.afterWrite(async () => {
    reads += 1;
    return 4;
  }, async () => {});
  assert.equal(idle, false);
  assert.equal(reads, 3);
  assert.deepEqual(gaps, [1000, 1000, 1000]);
});

test('a pipeline status error does not keep polling', async () => {
  let reads = 0;
  let refreshes = 0;
  const settle = PestoSettle.create({
    pause() { throw new Error('should not wait'); },
  });
  const idle = await settle.afterWrite(async () => {
    reads += 1;
    throw new Error('offline');
  }, async () => { refreshes += 1; });
  assert.equal(idle, false);
  assert.equal(reads, 1);
  assert.equal(refreshes, 2);
});

test('a second save keeps waiting until that write is idle too', async () => {
  const gaps = [];
  const settle = PestoSettle.create({
    pause(ms) { gaps.push(ms); return Promise.resolve(); },
    maxWaits: 8,
  });
  let reads = 0;
  const refreshes = [];
  const refresh = async () => { refreshes.push(reads); };
  const pending = async () => {
    reads += 1;
    if (reads === 1) settle.afterWrite(pending, refresh);
    return reads < 4 ? 1 : 0;
  };
  const idle = await settle.afterWrite(pending, refresh);
  assert.equal(idle, true);
  assert.equal(reads, 4);
  assert.ok(reads < 10);
  assert.ok(gaps.every(ms => ms >= 1000));
  assert.equal(refreshes.at(-1), 4);
});

test('only the open home or space reloads', async () => {
  const state = { page: 'space' };
  const calls = [];
  const views = {
    home: async () => { calls.push('home'); },
    space: async () => { calls.push('space'); },
  };
  await PestoSettle.refreshOpenViews(state, views);
  state.page = 'home';
  await PestoSettle.refreshOpenViews(state, views);
  state.page = 'dreaming';
  await PestoSettle.refreshOpenViews(state, views);
  assert.deepEqual(calls, ['space', 'home']);
});

test('the shell reloads home and the open space after a queued write', () => {
  const app = readFileSync(require.resolve('../ui/app.js'), 'utf8');
  const home = readFileSync(require.resolve('../ui/home.js'), 'utf8');
  const space = readFileSync(require.resolve('../ui/space.js'), 'utf8');
  const html = readFileSync(require.resolve('../ui/index.html'), 'utf8');
  assert.match(html, /settle\.js/);
  assert.match(app, /PestoSettle\.create/);
  assert.match(app, /refreshOpenViews/);
  const firstMemory = app.slice(app.indexOf('async function firstMemory'), app.indexOf('async function firstSearch'));
  assert.match(firstMemory, /settleQueuedWrite/);
  assert.match(home, /settleQueuedWrite/);
  assert.match(space, /settleQueuedWrite/);
  assert.equal(space.includes('setInterval'), false);
  assert.equal(home.includes('setInterval'), false);
});
