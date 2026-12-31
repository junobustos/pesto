const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');

function read(path) {
  return readFileSync(require.resolve(path), 'utf8');
}

test('the shell uses the paper palette, Spaces, and no separate playground page', () => {
  const html = read('../ui/index.html');
  const css = read('../ui/style.css');
  const app = read('../ui/app.js');
  for (const source of [html, css]) {
    assert.equal(/\bBrain\b|\bRooms\b/.test(source), false);
    assert.equal(source.includes('namespace'), false);
    assert.equal(source.includes('#245c42'), false);
    assert.equal(source.includes('<iframe'), false);
    assert.equal(source.includes('/playground/'), false);
  }
  assert.equal(html.includes('pesto-icon.png'), true);
  assert.equal(html.includes('by Litica'), true);
  assert.equal(html.includes('Only you'), true);
  assert.equal(html.includes('Import notes'), true);
  assert.equal(html.includes('id="sidebar-new-space"'), true);
  assert.equal(html.includes('id="spaces-plus"'), true);
  assert.equal(html.includes('aria-label="New space"'), true);
  assert.equal(html.includes('wiki-validate'), false);
  assert.equal(html.includes('wiki-dry-run'), false);
  assert.equal(html.includes('Dry run'), false);
  assert.equal(html.includes('>Validate<'), false);
  assert.match(css, /\.plus \{/);
  assert.match(css, /\.nav-head \{/);
  const paint = app.slice(app.indexOf('function paintNav'), app.indexOf('function spaceButton'));
  assert.match(paint, /syncCreate/);
  assert.equal(html.includes('More detail'), true);
  assert.equal(html.includes('Connect an app'), true);
  assert.equal(html.includes('Connect your AI tools'), true);
  assert.equal(html.includes('id="nav-tools"'), true);
  assert.equal(html.includes('Set up Pesto'), true);
  assert.equal(html.includes('Start fresh'), true);
  assert.equal(html.includes('docker compose'), false);
  assert.equal(html.includes('create_api_key'), false);
  assert.equal(html.includes('does not run'), false);
  assert.equal(app.includes("api('POST', '/memories'"), true);
  const rust = readFileSync(require('node:path').join(__dirname, '../src-tauri/src/host.rs'), 'utf8');
  assert.equal(rust.includes('127.0.0.1:18080'), true);
  assert.equal(rust.includes('127.0.0.1:8080'), true);
  assert.equal(rust.includes("PROJECT: &str = \"pesto-host\""), true);
  for (const source of [app, html]) {
    assert.equal(source.includes('start_local'), false);
    assert.equal(source.includes('Docker.app'), false);
    assert.equal(source.includes('open -a'), false);
  }
  assert.equal(rust.includes('Docker.app'), false);
  assert.equal(rust.includes('open -a'), false);
});
