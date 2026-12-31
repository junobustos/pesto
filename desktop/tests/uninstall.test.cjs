const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');

function element() {
  const node = {
    value: '',
    textContent: '',
    hidden: false,
    disabled: false,
    checked: false,
    className: '',
    style: {},
    children: [],
    events: {},
    attributes: {},
    addEventListener(name, fn) { this.events[name] = fn; },
    setAttribute(name, value) { this.attributes[name] = value; },
    click() { return this.events.click && this.events.click({ preventDefault() {} }); },
  };
  return node;
}

function installDocument() {
  const nodes = new Map();
  globalThis.document = {
    getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, element());
      return nodes.get(id);
    },
    createElement() { return element(); },
  };
  globalThis.window = globalThis;
  return nodes;
}

test('settings page has an Uninstall Pesto button and a keep-or-delete confirm', () => {
  const html = readFileSync(path.join(__dirname, '../ui/index.html'), 'utf8');
  assert.equal(html.includes('Uninstall Pesto'), true);
  assert.equal(html.includes('Keep my memories'), true);
  assert.equal(html.includes('Delete my memories too'), true);
  assert.equal(html.includes('id="uninstall-pesto"'), true);
  assert.equal(/docker/i.test(html.replace(/model-docker[\s\S]*?Docker settings/, '')), false);
});

test('uninstall confirm defaults to keeping memories', async () => {
  installDocument();
  const calls = [];
  const ctx = {
    $: id => document.getElementById(id),
    invoke: async (command, args) => {
      calls.push({ command, args });
      if (command === 'host_install_progress') return { sentence: 'Removing Pesto', elapsed_seconds: 0 };
      if (command === 'setup_details') return 'removed host';
      return { done: true, sentence: 'Pesto is removed from this computer.' };
    },
    fail(error) { throw error; },
    message() {},
  };
  delete require.cache[require.resolve('../ui/uninstall.js')];
  require('../ui/uninstall.js');
  const ui = globalThis.PestoUninstall.attach(ctx);
  document.getElementById('uninstall-keep').checked = true;
  document.getElementById('uninstall-delete').checked = false;
  await ui.confirm();
  const started = calls.find(call => call.command === 'uninstall_pesto');
  assert.equal(started.args.deleteMemories, false);
  assert.equal(started.args.confirmed, true);
});
