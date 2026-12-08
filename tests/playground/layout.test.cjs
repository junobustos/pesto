// Real Chromium layout regression; no backend or API mocks. Auth remains disconnected.
// Run: node --test tests/playground/layout.test.cjs
// CHROME_BIN may select an existing Chromium executable; nothing is downloaded.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { createServer } = require('node:http');
const { readFile, mkdtemp, rm, writeFile, mkdir } = require('node:fs/promises');
const { existsSync } = require('node:fs');
const { resolve, join, extname } = require('node:path');
const { tmpdir } = require('node:os');
const { once } = require('node:events');

const root = resolve(__dirname, '../../pesto_server/playground');
const chrome = process.env.CHROME_BIN || [
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome',
].find(existsSync);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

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
        const timer = setTimeout(() => { pending.delete(key); reject(new Error(`${method} timed out`)); }, 10000);
        pending.set(key, { resolve, reject, timer });
        ws.send(JSON.stringify({ id: key, method, params }));
      });
    },
    close() { ws.close(); },
  };
}

function measure() {
  const rect = e => { const r = e.getBoundingClientRect(); return { x:r.x, y:r.y, width:r.width, height:r.height, right:r.right, bottom:r.bottom }; };
  const ids = ['spaces-panel', 'main-panel', 'topbar', 'cy', 'add-form', 'search-form', 'drawer'];
  return {
    width: innerWidth, height: innerHeight,
    documentWidth: document.documentElement.scrollWidth,
    bodyWidth: document.body.scrollWidth,
    panels: Object.fromEntries(ids.map(id => [id, { ...rect(document.getElementById(id)), clientWidth:document.getElementById(id).clientWidth, scrollWidth:document.getElementById(id).scrollWidth }])),
    canvases: [...document.querySelectorAll('#cy canvas')].map(rect),
  };
}

function assertLayout(metrics) {
  const context = JSON.stringify(metrics);
  assert.ok(metrics.documentWidth <= metrics.width, `document overflows: ${context}`);
  assert.ok(metrics.bodyWidth <= metrics.width, `body overflows: ${context}`);
  for (const id of ['spaces-panel', 'main-panel', 'topbar', 'cy', 'add-form', 'search-form']) {
    const r = metrics.panels[id];
    assert.ok(r.x >= 0 && r.right <= metrics.width + 1 && r.width > 0, `${id} horizontal bounds: ${context}`);
    assert.ok(r.y >= 0 && r.bottom <= metrics.height + 1 && r.height > 0, `${id} vertical bounds: ${context}`);
    assert.ok(r.scrollWidth <= r.clientWidth + 1, `${id} content overflows: ${context}`);
  }
  assert.ok(metrics.panels.cy.height >= 100, `graph must remain usable: ${context}`);
  assert.equal(metrics.canvases.length, 3, 'production Cytoscape canvases must exist');
  for (const r of metrics.canvases) {
    assert.ok(r.right <= metrics.panels.cy.right + 1 && r.bottom <= metrics.panels.cy.bottom + 1, `canvas escapes graph: ${context}`);
    assert.ok(r.width <= metrics.panels.cy.width + 1 && r.height <= metrics.panels.cy.height + 1, `canvas exceeds graph: ${context}`);
  }
}

test('production playground keeps panels and real canvases in bounds across phone/desktop resize', { timeout: 90000 }, async () => {
  assert.ok(chrome, 'Install-free test requires existing Chromium; set CHROME_BIN');
  const profile = await mkdtemp(join(tmpdir(), 'pesto-layout-'));
  const server = createServer(async (req, res) => {
    try {
      const pathname = new URL(req.url, 'http://localhost').pathname;
      const file = resolve(root, '.' + (pathname === '/' ? '/index.html' : pathname));
      if (!file.startsWith(root + '/')) { res.writeHead(403).end(); return; }
      const content = await readFile(file);
      res.setHeader('Content-Type', ({ '.html':'text/html', '.js':'text/javascript', '.css':'text/css' })[extname(file)] || 'application/octet-stream');
      res.end(content);
    } catch { res.writeHead(404).end(); }
  });
  let browser, client;
  try {
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    // GitHub-hosted runners export a DBUS_SESSION_BUS_ADDRESS Chromium cannot
    // parse ("Unknown address type"). It then retries dbus and never writes
    // DevToolsActivePort. Drop the address and skip the sandbox/shm paths that
    // also stall headless Chrome on those hosts.
    const env = { ...process.env };
    delete env.DBUS_SESSION_BUS_ADDRESS;
    let endpoint, log = '', launchError;
    for (let launch = 0; launch < 2; launch++) {
      // Remove any stale DevToolsActivePort data before retrying.
      await rm(join(profile, 'DevToolsActivePort'), { force:true });
      browser = spawn(chrome, [
        '--headless=new', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
        '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
        '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
      ], { stdio:['ignore', 'ignore', 'pipe'], env });
      browser.stderr.on('data', chunk => { log += chunk; });
      launchError = null;
      browser.on('error', error => { launchError = error; });
      for (let attempt = 0; attempt < 600; attempt++) {
        if (launchError || browser.exitCode !== null || browser.signalCode !== null) break;
        try { endpoint = (await readFile(join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]; if (endpoint) break; } catch {}
        await sleep(50);
      }
      if (endpoint || launchError?.code === 'ENOENT') break;
      // Retry only when the process exited before the deadline.
      if (!launchError && browser.exitCode === null && browser.signalCode === null) break;
    }
    assert.ok(endpoint, `Chromium failed to start (${chrome}; exit code: ${browser.exitCode}; signal: ${browser.signalCode}; error: ${launchError?.message || 'none'}): ${log}`);
    const targets = await (await fetch(`http://127.0.0.1:${endpoint}/json/list`)).json();
    client = await connect(targets.find(target => target.type === 'page').webSocketDebuggerUrl);
    const evaluate = async expression => {
      const result = await client.call('Runtime.evaluate', { expression, returnByValue:true, awaitPromise:true });
      assert.ok(!result.exceptionDetails, JSON.stringify(result.exceptionDetails));
      return result.result.value;
    };
    await client.call('Page.enable');
    await client.call('Emulation.setDeviceMetricsOverride', { width:1200, height:844, deviceScaleFactor:1, mobile:false });
    const base = process.env.PESTO_LAYOUT_BASE || `http://127.0.0.1:${server.address().port}`;
    await client.call('Page.navigate', { url:base });
    for (let attempt = 0; attempt < 100; attempt++) {
      if (await evaluate("document.readyState === 'complete' && document.querySelectorAll('#cy canvas').length === 3")) break;
      await sleep(50);
    }
    if (process.env.PESTO_LAYOUT_KEY_FILE) {
      const key = (await readFile(process.env.PESTO_LAYOUT_KEY_FILE, 'utf8')).trim();
      await evaluate(`sessionStorage.setItem('pesto-session-key', ${JSON.stringify(key)}); location.reload()`);
      for (let attempt = 0; attempt < 200; attempt++) {
        if (await evaluate("document.querySelectorAll('#cy canvas').length === 3 && document.getElementById('signin-overlay').hidden")) break;
        await sleep(50);
      }
      assert.equal(await evaluate("document.getElementById('signin-overlay').hidden"), true, 'real API authentication must complete');
    } else {
      // Only expose the already-rendered underlying layout. No authenticated functional claims.
      await evaluate("document.getElementById('signin-overlay').hidden = true");
    }
    // ResizeObserver updates Cytoscape after the browser's resize event. Assert
    // that intermediate frames are bounded too, not only the settled renderer.
    await evaluate(`window.layoutResizeFrames = []; window.addEventListener('resize', () => window.layoutResizeFrames.push((${measure.toString()})()))`);
    const results = [];
    for (const width of [1200, 390, 1200, 390]) {
      await client.call('Emulation.setDeviceMetricsOverride', { width, height:844, deviceScaleFactor:1, mobile:false });
      // Cytoscape observes the resize asynchronously; require stable measurements.
      let previous = '', stable = 0, metrics;
      for (let attempt = 0; attempt < 40; attempt++) {
        await sleep(50);
        metrics = await evaluate(`(${measure.toString()})()`);
        const current = JSON.stringify(metrics);
        stable = current === previous ? stable + 1 : 0;
        previous = current;
        if (stable >= 5) break;
      }
      const resizeFrames = await evaluate('window.layoutResizeFrames.splice(0)');
      results.push({ ...metrics, resizeFrames });
      if (process.env.PESTO_LAYOUT_EVIDENCE) {
        await mkdir(process.env.PESTO_LAYOUT_EVIDENCE, { recursive:true });
        await writeFile(join(process.env.PESTO_LAYOUT_EVIDENCE, 'metrics.json'), JSON.stringify(results, null, 2));
        const shot = await client.call('Page.captureScreenshot', { format:'png' });
        await writeFile(join(process.env.PESTO_LAYOUT_EVIDENCE, `${results.length}-${width}.png`), Buffer.from(shot.data, 'base64'));
      }
      for (const frame of resizeFrames) assertLayout(frame);
      if (results.length > 1) assert.ok(resizeFrames.length > 0, 'real viewport resize must be observed');
      assertLayout(metrics);
      // Use the production drawer open/close handlers and verify actual hit targets.
      await evaluate('Playground.ui.openDrawer()');
      await sleep(300);
      const drawer = await evaluate("(() => { const e=document.getElementById('drawer'),r=e.getBoundingClientRect(); return {x:r.x,right:r.right,width:r.width,height:r.height,client:e.clientWidth,scroll:e.scrollWidth}; })()");
      assert.ok(drawer.x >= 0 && drawer.right <= width + 1 && drawer.width > 0 && drawer.height > 0 && drawer.scroll <= drawer.client + 1, `drawer inaccessible: ${JSON.stringify(drawer)}`);
      if (width < 940) {
        assert.equal(await evaluate("(() => {const e=document.getElementById('drawer-close'),r=e.getBoundingClientRect();return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===e;})()"), true);
        await evaluate("document.getElementById('drawer-close').click()");
      } else await evaluate('Playground.ui.closeDrawer()');
      await sleep(300);
      // Sidebar footer is reachable by its own scrolling container on phones.
      assert.equal(await evaluate("(() => {const e=document.getElementById('settings-btn');e.scrollIntoView({block:'nearest'});const r=e.getBoundingClientRect();return e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));})()"), true);
      await evaluate("document.getElementById('spaces-panel').scrollTop=0");
    }
    console.log(JSON.stringify(results));
  } finally {
    client?.close();
    if (browser && browser.pid && browser.exitCode === null && browser.signalCode === null) { const closed = once(browser, 'exit'); browser.kill('SIGTERM'); await closed; }
    await new Promise(resolve => server.close(resolve));
    // Chrome can still be releasing profile files when the process has exited.
    await rm(profile, { recursive:true, force:true, maxRetries:5, retryDelay:100 });
  }
});
