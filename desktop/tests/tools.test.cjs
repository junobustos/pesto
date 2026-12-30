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
    appendChild(child) { this.children.push(child); return child; },
    append(...nodes) { for (const child of nodes) this.appendChild(child); },
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
    click() { return this.events.click && this.events.click({ preventDefault() {} }); },
    setAttribute(name, value) { this[name] = value; },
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

test('the tools screen lists mixed statuses and uses plain language', async () => {
  const html = readFileSync(require.resolve('../ui/index.html'), 'utf8');
  const app = readFileSync(require.resolve('../ui/app.js'), 'utf8');
  assert.equal(html.includes('Connect your AI tools'), true);
  assert.equal(html.includes('id="nav-tools"'), true);
  assert.equal(html.includes('id="page-tools"'), true);
  assert.equal(html.includes('id="step-tools"'), true);
  assert.equal(html.includes('5 · AI tools'), true);
  const main = html.slice(html.indexOf('id="page-tools"'), html.indexOf('id="page-settings"'));
  assert.equal(/\bMCP\b/.test(main.replace(/<details[\s\S]*?<\/details>/, '')), false);
  assert.equal(html.includes('\u2014'), false);
  assert.equal(app.includes("go('tools')"), true);
  assert.equal(app.includes("showStep('tools')"), true);

  const nodes = installDocument();
  const calls = [];
  let connected = false;
  require('../ui/tools.js');
  const ctx = {
    $: id => document.getElementById(id),
    invoke: async (command, args) => {
      calls.push({ command, args });
      if (command === 'list_ai_tools') {
        return [
          { id: 'claude-code', name: 'Claude Code', status: connected ? 'Connected' : 'Not connected', connected, configPath: '/tmp/.claude.json' },
          { id: 'claude-desktop', name: 'Claude Desktop', status: 'Not installed', connected: false, configPath: '/tmp/claude_desktop_config.json' },
          { id: 'cursor', name: 'Cursor', status: 'Connected', connected: true, configPath: '/tmp/mcp.json' },
          { id: 'codex', name: 'Codex', status: 'Not connected', connected: false, configPath: '/tmp/config.toml' },
        ];
      }
      if (command === 'connect_ai_tool') {
        connected = true;
        return { restart: 'Restart Claude Code to start using Pesto.' };
      }
      if (command === 'disconnect_ai_tool') {
        return { restart: 'Restart Cursor to finish disconnecting Pesto.' };
      }
      return {};
    },
    fail(error) { throw error; },
    element: (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
  };
  const tools = globalThis.PestoTools.attach(ctx);
  await tools.show();
  const cards = nodes.get('tools-list').children;
  assert.equal(cards.length, 4);
  assert.equal(cards[0].children[1].children[0].textContent, 'Claude Code');
  assert.equal(cards[0].children[1].children[1].textContent, 'Not connected');
  assert.equal(cards[1].children[1].children[1].textContent, 'Not installed');
  assert.equal(cards[2].children[1].children[1].textContent, 'Connected');
  assert.equal(cards[0].children[0].children[0].src, 'marks/claude-code.svg');
  assert.equal(cards[1].children[0].children[0].src, 'marks/claude-desktop.svg');
  assert.equal(cards[2].children[0].children[0].src, 'marks/cursor.svg');
  assert.equal(cards[3].children[0].children[0].src, 'marks/codex.svg');
  assert.equal(cards[0].children[2].textContent, 'Connect');
  assert.equal(cards[1].children[2].textContent, 'Get Claude Desktop');
  assert.equal(cards[1].children[2].href, 'https://claude.ai/download');
  assert.equal(cards[2].children[2].textContent, 'Disconnect');
  assert.equal(cards[1].children.some(child => child.textContent === 'Connect'), false);
  await cards[1].children[2].click();
  assert.equal(calls.some(call => call.command === 'open_tool_page' && call.args.tool === 'claude-desktop'), true);
  await cards[0].children[2].click();
  assert.equal(calls.some(call => call.command === 'connect_ai_tool' && call.args.tool === 'claude-code'), true);
  assert.equal(nodes.get('tools-note').textContent, 'Restart Claude Code to start using Pesto.');
  assert.equal(nodes.get('tools-note').hidden, false);
});
