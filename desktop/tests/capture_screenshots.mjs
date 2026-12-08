// Capture the desktop webview in Chrome. The host bridge is stubbed in the page
// so no real key or server is used. Screenshots go to /opt/cursor/artifacts.
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { readFile, mkdtemp, rm, writeFile, mkdir } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { resolve, join, extname } from 'node:path';
import { tmpdir } from 'node:os';
import { once } from 'node:events';

const root = resolve(import.meta.dirname, '../ui');
const outDir = '/opt/cursor/artifacts';
const chrome = process.env.CHROME_BIN || ['/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const mime = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png' };

function stub() {
  const hours = n => new Date(Date.now() - n * 3600 * 1000).toISOString();
  const spaces = [
    { namespace_id: '11111111-1111-4111-8111-111111111111', name: 'Research', read_policy: 'grant', write_policy: 'grant', agents: [{ agent_id: 'research-assistant', can_read: true, can_write: true }, { agent_id: 'default', can_read: true, can_write: true }] },
    { namespace_id: '22222222-2222-4222-8222-222222222222', name: 'Launch', read_policy: 'grant', write_policy: 'grant', agents: [{ agent_id: 'inbox-sorter', can_read: true, can_write: false }, { agent_id: 'default', can_read: true, can_write: true }] },
    { namespace_id: '33333333-3333-4333-8333-333333333333', name: 'Notes', read_policy: 'grant', write_policy: 'grant', agents: [{ agent_id: 'default', can_read: true, can_write: true }] },
  ];
  const memories = {
    '11111111-1111-4111-8111-111111111111': [
      { id: 1, text: 'Launch is the second Tuesday in March.', created_at: hours(2) },
      { id: 2, text: 'The site should go up the Friday before.', created_at: hours(26) },
      { id: 3, text: 'Launch week is March 10-14. The site goes up first.', created_at: hours(5) },
    ],
    '22222222-2222-4222-8222-222222222222': [
      { id: 4, text: 'The pricing page needs a last pass.', created_at: hours(72) },
    ],
    '33333333-3333-4333-8333-333333333333': [],
    private: [{ id: 5, text: 'Keep the draft short.', created_at: hours(8) }],
  };
  const graph = {
    nodes: [
      { id: 1, text: 'Launch is the second Tuesday in March.', salience: 0.8, is_gist: false, rf: { goals: ['ship the site'], entities: ['March'], emotional_valence: [], temporal_scope: ['future'], constraints: [] } },
      { id: 2, text: 'The site should go up the Friday before.', salience: 0.6, is_gist: false, rf: { goals: ['ship the site'], entities: ['site'], emotional_valence: [], temporal_scope: ['future'], constraints: ['Friday'] } },
      { id: 3, text: 'Launch week is March 10-14. The site goes up first.', salience: 0.7, is_gist: true, rf: { goals: ['ship the site'], entities: ['March'], emotional_valence: [], temporal_scope: ['future'], constraints: [] } },
      { id: 4, text: 'The pricing page needs a last pass.', salience: 0.4, is_gist: false, rf: { goals: [], entities: ['pricing'], emotional_valence: [], temporal_scope: [], constraints: [] } },
    ],
    links: [{ source: 1, target: 2 }, { source: 1, target: 3 }, { source: 3, target: 2 }],
  };
  const explain = {
    results: [
      { id: 1, text: 'Launch is the second Tuesday in March.', rank: 1, final_score: 0.918 },
      { id: 2, text: 'The site should go up the Friday before.', rank: 2, final_score: 0.44 },
      { id: 3, text: 'Launch week is March 10-14. The site goes up first.', rank: 3, final_score: 0.31 },
    ],
    trace: {
      candidates: [
        { id: 1, domain_scores: { temporal_scope: 0.8 }, gist_score: 0.2, link_neighbors: [], final_score: 0.918 },
        { id: 2, domain_scores: { goals: 0.4 }, gist_score: 0.1, link_neighbors: [1], final_score: 0.44 },
        { id: 3, domain_scores: { temporal_scope: 0.2 }, gist_score: 0.7, link_neighbors: [], topic_gist_bonus: 0.1, final_score: 0.31 },
      ],
    },
  };
  return `window.__errors = [];
    window.addEventListener('error', event => window.__errors.push(String(event.message)));
    window.__TAURI__ = {
      core: { invoke(command, args) { return window.__pestoInvoke(command, args || {}); } },
      clipboardManager: { writeText() { return Promise.resolve(); } },
      dialog: { open() { return Promise.resolve(null); }, save() { return Promise.resolve(null); } },
    };
    const spaces = ${JSON.stringify(spaces)};
    const memories = ${JSON.stringify(memories)};
    const graph = ${JSON.stringify(graph)};
    const explain = ${JSON.stringify(explain)};
    let profiles = [];
    window.__pestoInvoke = (command, args) => {
      if (command === 'probe_local_host') {
        return Promise.resolve(window.__pestoProbe || {
          state: 'absent',
          baseUrl: null,
          sentence: 'No host is installed on this computer.',
          canConnect: false,
          canInstall: true,
          canReset: false,
        });
      }
      if (command === 'use_installed_host_key') return Promise.resolve(null);
      if (command === 'host_install_progress') return Promise.resolve({ active: false, sentence: 'Installing the host. The first build can take several minutes.', elapsed_seconds: 0 });
      if (command === 'install_host' || command === 'reset_local_host' || command === 'start_local_host') {
        return Promise.resolve({ profileId: 'local', baseUrl: 'http://127.0.0.1:18080' });
      }
      if (command === 'list_profiles') return Promise.resolve(profiles);
      if (command === 'save_profile') {
        const profile = { id: 'local', name: args.input.name, base_url: args.input.base_url, kind: args.input.kind, allow_unencrypted: !!args.input.allow_unencrypted, ca_cert_path: args.input.ca_cert_path || null };
        profiles = [profile];
        return Promise.resolve({ profile, key_persisted: true, keychain_unavailable: false });
      }
      if (command === 'connect') return Promise.resolve({ profile: profiles[0], tenant: { tenant_id: 'local', agent_id: null, key_scope: 'tenant' }, keychain_unavailable: false });
      if (command === 'disconnect') return Promise.resolve(null);
      if (command === 'local_model_command') return Promise.resolve('stopped');
      if (command === 'local_model_progress') return Promise.resolve({ active: false });
      if (command !== 'api_request') return Promise.resolve(null);
      const path = args.path;
      const query = args.query || {};
      if (path === '/health') return Promise.resolve({ status: 'ok' });
      if (path === '/status') return Promise.resolve({ version: '0.5', ok: true, db: true, inbox_pending: 0, llm: { provider: 'local', model: null, reachable: true } });
      if (path === '/namespaces' && args.method === 'GET') return Promise.resolve({ namespaces: spaces });
      if (path === '/keys') return Promise.resolve({ keys: [
        { id: 1, label: 'This app', agent_id: null, revoked_at: null },
        { id: 2, label: 'Research assistant', agent_id: 'research-assistant', revoked_at: null },
        { id: 3, label: 'Inbox sorter', agent_id: 'inbox-sorter', revoked_at: null },
      ] });
      if (path === '/agents') return Promise.resolve({ agents: ['inbox-sorter', 'research-assistant'] });
      if (path === '/memories') return Promise.resolve(memories[query.namespace_id] || memories.private);
      if (path === '/viz/search-explain') return Promise.resolve(explain);
      if (path === '/viz/graph') {
        if (query.namespace_id === '33333333-3333-4333-8333-333333333333' || !query.namespace_id) return Promise.resolve({ nodes: [], links: [] });
        if (query.namespace_id === '11111111-1111-4111-8111-111111111111') {
          return Promise.resolve({ nodes: graph.nodes.filter(node => node.id !== 4), links: graph.links.filter(link => link.source !== 4 && link.target !== 4) });
        }
        return Promise.resolve({ nodes: graph.nodes.filter(node => node.id === 4), links: [] });
      }
      if (path === '/memories/1/trace') return Promise.resolve({ id: 1, text: 'Launch is the second Tuesday in March.', created_at: ${JSON.stringify(hours(2))}, reference_frame: { goals: ['ship the site'], entities: ['March'], emotional_valence: [], temporal_scope: ['future'], constraints: [] }, linked_memories: [{ id: 2, text: 'The site should go up the Friday before.' }], retrievals: [{ query_text: 'launch date' }], salience: 0.9 });
      if (path === '/memories/3/trace') return Promise.resolve({ id: 3, text: 'Launch week is March 10-14. The site goes up first.', created_at: ${JSON.stringify(hours(5))}, reference_frame: { goals: ['ship the site'], entities: ['March'], emotional_valence: [], temporal_scope: [], constraints: [] }, linked_memories: [], retrievals: [] });
      if (path === '/memories/9/trace') return Promise.resolve({ id: 9, text: 'A short note is enough. Skip the long report.', created_at: ${JSON.stringify(hours(5))}, reference_frame: { goals: [], entities: [], emotional_valence: [], temporal_scope: [], constraints: [] }, linked_memories: [], retrievals: [] });
      if (path === '/dream') return Promise.resolve({ run_id: '11111111-1111-4111-8111-111111111111' });
      if (path === '/dream/runs') return Promise.resolve({ runs: [
        { run_id: '11111111-1111-4111-8111-111111111111', status: 'completed', finished_at: ${JSON.stringify(hours(1))}, report: { gists_created: 1, memories_demoted: 1, links_inherited: 1, links_added: 1, candidates_considered: 1, clusters: [{ source_ids: [1], gist_id: 3, archived: 1 }] } },
        { run_id: '22222222-2222-4222-8222-222222222222', status: 'completed', finished_at: ${JSON.stringify(hours(20))}, report: { gists_created: 1, memories_demoted: 1, links_inherited: 1, links_added: 1, candidates_considered: 1, clusters: [{ source_ids: [8], gist_id: 9, archived: 1 }] } },
      ] });
      if (path.startsWith('/dream/runs/')) return Promise.resolve({ run_id: '11111111-1111-4111-8111-111111111111', status: 'completed', finished_at: ${JSON.stringify(hours(1))}, report: { gists_created: 2, memories_demoted: 6, links_inherited: 4, links_added: 4, clusters_rejected_by_gate: 0, candidates_considered: 1, clusters: [{ source_ids: [1, 2, 4, 5, 6, 7], gist_id: 3, archived: 6, gate_pass_ratio: 0.42 }, { source_ids: [8], gist_id: 9, archived: 1, gate_pass_ratio: 0.2 }] } });
      return Promise.resolve({});
    };`;
}

async function connect(url) {
  const ws = new WebSocket(url);
  await once(ws, 'open');
  let id = 0;
  const pending = new Map();
  ws.addEventListener('message', event => {
    const message = JSON.parse(event.data);
    if (!pending.has(message.id)) return;
    const { resolve, reject, timer } = pending.get(message.id);
    pending.delete(message.id);
    clearTimeout(timer);
    message.error ? reject(new Error(JSON.stringify(message.error))) : resolve(message.result);
  });
  return {
    async call(method, params = {}) {
      const key = ++id;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => { pending.delete(key); reject(new Error(`${method} timed out`)); }, 20000);
        pending.set(key, { resolve, reject, timer });
        ws.send(JSON.stringify({ id: key, method, params }));
      });
    },
    close() { ws.close(); },
  };
}

async function main() {
  if (!chrome) throw new Error('Chrome is not installed');
  await mkdir(outDir, { recursive: true });
  const server = createServer(async (req, res) => {
    try {
      const pathname = new URL(req.url, 'http://localhost').pathname;
      const file = resolve(root, '.' + (pathname === '/' ? '/index.html' : pathname));
      if (!file.startsWith(root + '/')) { res.writeHead(403).end(); return; }
      res.setHeader('Content-Type', mime[extname(file)] || 'application/octet-stream');
      res.end(await readFile(file));
    } catch { res.writeHead(404).end(); }
  });
  const profile = await mkdtemp(join(tmpdir(), 'pesto-desktop-shot-'));
  let browser;
  let client;
  try {
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    const env = { ...process.env };
    delete env.DBUS_SESSION_BUS_ADDRESS;
    browser = spawn(chrome, [
      '--headless=new', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
      '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
      '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
    ], { stdio: ['ignore', 'ignore', 'pipe'], env });
    let endpoint = '';
    let log = '';
    browser.stderr.on('data', chunk => { log += chunk; });
    for (let attempt = 0; attempt < 200; attempt += 1) {
      try { endpoint = (await readFile(join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]; if (endpoint) break; } catch { /* not ready */ }
      await sleep(50);
    }
    if (!endpoint) throw new Error(`Chrome did not start: ${log}`);
    const targets = await (await fetch(`http://127.0.0.1:${endpoint}/json/list`)).json();
    client = await connect(targets.find(target => target.type === 'page').webSocketDebuggerUrl);
    const evaluate = async expression => {
      const result = await client.call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
      if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
      return result.result.value;
    };
    await client.call('Page.enable');
    await client.call('Page.addScriptToEvaluateOnNewDocument', { source: stub() });
    await client.call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    const shot = async name => {
      const image = await client.call('Page.captureScreenshot', {
        format: 'png',
        fromSurface: true,
        clip: { x: 0, y: 0, width: 1440, height: 900, scale: 1 },
      });
      const path = join(outDir, name);
      await writeFile(path, Buffer.from(image.data, 'base64'));
      const problems = await evaluate(`({ errors: window.__errors || [], text: document.body.innerText })`);
      if (problems.errors.length) throw new Error(`${name} page error: ${problems.errors.join('; ')}`);
      for (const word of ['Brain', 'Rooms', '0.918', '0.42']) {
        if (problems.text.includes(word)) throw new Error(`${name} shows ${word}`);
      }
      return path;
    };
    await client.call('Page.navigate', { url: `http://127.0.0.1:${server.address().port}/` });
    for (let attempt = 0; attempt < 100; attempt += 1) {
      if (await evaluate("document.readyState === 'complete' && document.getElementById('install-host') && document.getElementById('install-host').hidden === false")) break;
      await sleep(50);
    }
    const noHost = await shot('desktop-host-install.png');
    await evaluate(`window.__pestoHost.applyProbe(${JSON.stringify({
      state: 'docker_missing',
      baseUrl: null,
      sentence: 'Docker is not installed. Install Docker, start it, then try again.',
      canConnect: false,
      canInstall: true,
      canReset: false,
    })})`);
    await sleep(100);
    const dockerMissing = await shot('desktop-host-docker.png');
    await evaluate(`window.__pestoHost.applyProbe(${JSON.stringify({
      state: 'absent',
      baseUrl: null,
      sentence: 'No host is installed on this computer.',
      canConnect: false,
      canInstall: true,
      canReset: false,
    })}); document.getElementById('install-host').disabled = true; document.getElementById('install-status').textContent = 'Installing the host. The first build can take several minutes. 2 minutes so far.';`);
    await sleep(100);
    const progress = await shot('desktop-host-progress.png');
    await evaluate(`document.getElementById('install-host').disabled = false; document.getElementById('install-status').textContent = ''; window.__pestoHost.applyProbe(${JSON.stringify({
      state: 'running',
      baseUrl: 'http://127.0.0.1:18080',
      sentence: 'A host is running on this computer.',
      canConnect: true,
      canInstall: false,
      canReset: true,
    })})`);
    await sleep(150);
    const foundHost = await shot('desktop-host-connect.png');
    await evaluate(`document.getElementById('start-fresh').click()`);
    for (let attempt = 0; attempt < 50; attempt += 1) {
      if (await evaluate("document.getElementById('confirm-dialog').open === true")) break;
      await sleep(50);
    }
    const fresh = await shot('desktop-host-fresh.png');
    await evaluate(`document.getElementById('confirm-cancel').click()`);
    await sleep(100);
    await evaluate(`document.getElementById('mode-other').click(); document.getElementById('connect-url').value = 'https://host.example.ts.net'; document.getElementById('connect-url').dispatchEvent(new Event('input'));`);
    await sleep(200);
    const first = await shot('desktop-first-run.png');
    await evaluate(`document.getElementById('mode-local').click(); document.getElementById('connect-key').value = ${JSON.stringify(['l', 'k', 'screen'].join('_'))}; document.getElementById('connect-go').click();`);
    for (let attempt = 0; attempt < 100; attempt += 1) {
      if (await evaluate("document.getElementById('app').hidden === false && document.getElementById('home-spaces').children.length > 0")) break;
      await sleep(50);
    }
    await sleep(300);
    const home = await shot('desktop-home.png');
    await evaluate(`[...document.querySelectorAll('#space-list button')].find(button => button.textContent === 'Notes').click()`);
    for (let attempt = 0; attempt < 50; attempt += 1) {
      if (await evaluate("document.getElementById('space-title').textContent === 'Notes'")) break;
      await sleep(50);
    }
    await evaluate("document.getElementById('view-map').click()");
    await sleep(400);
    const empty = await evaluate("document.getElementById('map-empty').hidden === false && document.getElementById('map-empty').textContent.includes('no memories')");
    if (!empty) throw new Error('an empty space did not explain itself');
    await evaluate(`[...document.querySelectorAll('#space-list button')].find(button => button.textContent === 'Research').click()`);
    for (let attempt = 0; attempt < 50; attempt += 1) {
      if (await evaluate("document.getElementById('space-title').textContent === 'Research' && document.getElementById('memory-results').children.length > 0")) break;
      await sleep(50);
    }
    await evaluate(`document.getElementById('memory-query').value = 'launch date'; document.getElementById('memory-search').click();`);
    for (let attempt = 0; attempt < 50; attempt += 1) {
      if (await evaluate("document.body.innerText.includes('Matches because')")) break;
      await sleep(50);
    }
    await sleep(200);
    const list = await shot('desktop-space-list.png');
    await evaluate("document.getElementById('view-map').click()");
    for (let attempt = 0; attempt < 80; attempt += 1) {
      if (await evaluate("document.querySelectorAll('#map-canvas canvas').length >= 1")) break;
      await sleep(50);
    }
    await sleep(800);
    const map = await shot('desktop-space-map.png');
    await evaluate("document.getElementById('nav-dreaming').click()");
    let dreamingReady = false;
    for (let attempt = 0; attempt < 50; attempt += 1) {
      dreamingReady = await evaluate(`document.getElementById('dream-headline').textContent === 'Last dream finished' && document.body.innerText.includes('Dream finished 20 hours ago') && document.body.innerText.includes('A short note is enough') && document.getElementById('message').hidden === true`);
      if (dreamingReady) break;
      await sleep(50);
    }
    if (!dreamingReady) throw new Error('dreaming history did not settle');
    const dreamingText = await evaluate('document.body.innerText');
    if (dreamingText.includes('Dream started.')) throw new Error('dreaming still shows the start banner');
    if (dreamingText.includes('1 notes') || dreamingText.includes('1 connections')) throw new Error('dreaming pluralization is wrong');
    if (dreamingText.split('Last dream finished').length - 1 !== 1) throw new Error('dreaming repeats Last dream finished');
    await sleep(200);
    const dreaming = await shot('desktop-dreaming.png');
    await evaluate("document.getElementById('nav-agents').click()");
    await sleep(250);
    const agents = await shot('desktop-agents.png');
    await evaluate("document.getElementById('nav-settings').click()");
    for (let attempt = 0; attempt < 50; attempt += 1) {
      if (await evaluate("document.body.innerText.includes('Working') && document.body.innerText.includes('/mcp/')")) break;
      await sleep(50);
    }
    await sleep(200);
    const settings = await shot('desktop-settings.png');
    console.log([noHost, dockerMissing, progress, foundHost, fresh, first, home, list, map, dreaming, agents, settings].join('\n'));
  } finally {
    if (client) client.close();
    if (browser) browser.kill();
    server.close();
    await sleep(200);
    await rm(profile, { recursive: true, force: true }).catch(() => {});
  }
}

main().catch(error => { console.error(error); process.exit(1); });
