const { test } = require('node:test');
const assert = require('node:assert/strict');

function dialog() {
  const listeners = [];
  return {
    returnValue: 'ok',
    showModal() {},
    addEventListener(name, fn) {
      if (name === 'close') listeners.push(fn);
    },
    close() {
      for (const fn of listeners.splice(0)) fn();
    },
  };
}

function element() {
  return { textContent: '' };
}

require('../ui/ask.js');

test('Esc after an earlier confirm does not start fresh', async () => {
  const box = dialog();
  box.returnValue = 'ok';
  const pending = globalThis.PestoAsk.ask(box, element(), element(), 'This deletes the memories on this computer\'s host. It cannot be undone.', 'Delete and start fresh');
  assert.equal(box.returnValue, '');
  box.close();
  assert.equal(await pending, false);
});

test('Cancel does not confirm', async () => {
  const box = dialog();
  const pending = globalThis.PestoAsk.ask(box, element(), element(), 'Remove this?', 'Remove');
  box.returnValue = 'cancel';
  box.close();
  assert.equal(await pending, false);
});

test('Accept confirms', async () => {
  const box = dialog();
  const pending = globalThis.PestoAsk.ask(box, element(), element(), 'Remove this?', 'Remove');
  box.returnValue = 'ok';
  box.close();
  assert.equal(await pending, true);
});
