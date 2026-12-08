const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');

function element() {
  const node = {
    value: '',
    textContent: '',
    hidden: false,
    disabled: false,
    className: '',
    children: [],
    events: {},
    addEventListener(name, fn) { this.events[name] = fn; },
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

function harness(invoke) {
  const nodes = installDocument();
  const calls = [];
  let allowFresh = false;
  const ctx = {
    state: { profiles: [] },
    $: id => document.getElementById(id),
    invoke: async (command, args) => {
      calls.push({ command, args });
      return invoke(command, args, calls);
    },
    ask: async text => {
      calls.push({ command: 'ask', args: { text } });
      return allowFresh;
    },
    message(text) {
      const box = document.getElementById('install-status');
      box.textContent = text || '';
    },
    fail(error) { throw error; },
    connected: async () => { calls.push({ command: 'connected' }); },
    saveAndConnect: async () => { calls.push({ command: 'saveAndConnect' }); },
  };
  delete require.cache[require.resolve('../ui/host.js')];
  require('../ui/host.js');
  const host = globalThis.PestoHost.attach(ctx);
  return {
    nodes,
    calls,
    host,
    ctx,
    allow(value) { allowFresh = value; },
  };
}

const running = {
  state: 'running',
  baseUrl: 'http://127.0.0.1:18080',
  sentence: 'A host is running on this computer.',
  canConnect: true,
  canInstall: false,
  canReset: true,
};

test('a running host shows Connect and one click uses the saved key', async () => {
  const ui = harness(async command => {
    if (command === 'list_profiles') return [{ id: 'local', base_url: running.baseUrl, kind: 'local' }];
    if (command === 'use_installed_host_key') return null;
    if (command === 'connect') return { profile: { id: 'local' }, tenant: { key_scope: 'tenant' } };
    if (command === 'host_install_progress') return { sentence: '', elapsed_seconds: 0 };
    return {};
  });
  const view = ui.host.applyProbe(running);
  assert.equal(view.primary, 'connect');
  assert.equal(view.showInstall, false);
  assert.equal(view.showFresh, true);
  assert.equal(ui.nodes.get('local-connect').hidden, false);
  assert.equal(ui.nodes.get('install-host').hidden, true);
  assert.equal(ui.nodes.get('start-fresh').hidden, false);
  assert.equal(ui.nodes.get('connect-key-wrap').hidden, true);
  await ui.nodes.get('local-connect').click();
  assert.equal(ui.calls.some(call => call.command === 'install_host'), false);
  assert.equal(ui.calls.some(call => call.command === 'reset_local_host'), false);
  assert.equal(ui.calls.some(call => call.command === 'use_installed_host_key'), true);
  assert.equal(ui.calls.some(call => call.command === 'connect' && call.args.apiKey == null), true);
  assert.equal(ui.nodes.get('connect-key').value, '');
  assert.equal(JSON.stringify(ui.calls).includes('lk_'), false);
});

test('no host shows Install host and not Connect', () => {
  const ui = harness(async () => ({}));
  ui.host.applyProbe({
    state: 'absent',
    sentence: 'No host is installed on this computer.',
    canConnect: false,
    canInstall: true,
    canReset: false,
  });
  assert.equal(ui.nodes.get('install-host').hidden, false);
  assert.equal(ui.nodes.get('local-connect').hidden, true);
  assert.equal(ui.nodes.get('start-fresh').hidden, true);
  assert.equal(ui.nodes.get('local-status').textContent, 'No host is installed on this computer.');
  const html = readFileSync(require('node:path').join(__dirname, '../ui/index.html'), 'utf8');
  assert.equal(html.includes('docker compose'), false);
  assert.equal(html.includes('>Install host<'), true);
  assert.match(html, /id="start-fresh"[^>]*class="link"/);
});

test('Start fresh does nothing until the delete is confirmed', async () => {
  const ui = harness(async command => {
    if (command === 'reset_local_host') return { profileId: 'local', baseUrl: 'http://127.0.0.1:18080' };
    if (command === 'connect') return { profile: { id: 'local' } };
    if (command === 'host_install_progress') return { sentence: 'Removing the host on this computer.', elapsed_seconds: 0 };
    return {};
  });
  ui.host.applyProbe(running);
  ui.allow(false);
  await ui.nodes.get('start-fresh').click();
  assert.equal(ui.calls.some(call => call.command === 'reset_local_host'), false);
  assert.equal(ui.calls.some(call => call.command === 'install_host'), false);
  assert.match(ui.calls.find(call => call.command === 'ask').args.text, /cannot be undone/);
  ui.calls.length = 0;
  ui.allow(true);
  await ui.nodes.get('start-fresh').click();
  const reset = ui.calls.find(call => call.command === 'reset_local_host');
  assert.equal(reset.args.confirmed, true);
  assert.equal(ui.calls.some(call => call.command === 'install_host'), false);
  assert.equal(ui.calls.some(call => call.command === 'connect'), true);
  assert.equal(ui.nodes.get('start-fresh').className.includes('primary'), false);
});

test('Install host waits until Docker is ready', async () => {
  let probes = 0;
  const missing = {
    state: 'docker_missing',
    sentence: 'Docker is not installed. Install Docker, start it, then try again.',
    canConnect: false,
    canInstall: true,
    canReset: false,
  };
  const ui = harness(async command => {
    if (command === 'probe_local_host') {
      probes += 1;
      return probes === 1 ? missing : {
        state: 'absent',
        sentence: 'No host is installed on this computer.',
        canConnect: false,
        canInstall: true,
        canReset: false,
      };
    }
    if (command === 'install_host') return { profileId: 'local', baseUrl: 'http://127.0.0.1:18080' };
    if (command === 'connect') return { profile: { id: 'local' } };
    if (command === 'host_install_progress') return { sentence: 'Installing the host.', elapsed_seconds: 0 };
    if (command === 'list_profiles') return [];
    return {};
  });
  ui.host.applyProbe(missing);
  await assert.rejects(() => ui.nodes.get('install-host').click());
  assert.equal(ui.calls.some(call => call.command === 'install_host'), false);
  assert.equal(ui.nodes.get('local-status').textContent.includes('docker compose'), false);
  await ui.nodes.get('install-host').click();
  assert.equal(ui.calls.filter(call => call.command === 'install_host').length, 1);
});

test('a missing Docker install stays a plain sentence', () => {
  const ui = harness(async () => ({}));
  const sentence = 'Docker is not installed. Install Docker, start it, then try again.';
  ui.host.applyProbe({
    state: 'docker_missing',
    sentence,
    canConnect: false,
    canInstall: true,
    canReset: false,
  });
  assert.equal(ui.nodes.get('install-host').hidden, false);
  assert.equal(ui.nodes.get('local-status').textContent, sentence);
  assert.equal(/docker compose|sudo |apt-get|python /.test(ui.nodes.get('local-status').textContent), false);
});

test('progress and the page never show a host key', () => {
  const { statusLine, scrub } = require('../ui/host.js').PestoHost || globalThis.PestoHost;
  const line = statusLine({
    sentence: 'API key: lk_synthetic_host_test docker compose up --build -d',
    elapsed_seconds: 120,
  });
  assert.equal(line.includes('lk_'), false);
  assert.equal(line.includes('docker compose'), false);
  assert.match(line, /2 minutes so far/);
  assert.equal(scrub('sudo apt-get install docker.io').includes('apt'), false);
});
