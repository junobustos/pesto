const { test } = require('node:test');
const assert = require('node:assert/strict');

function element() {
  const node = {
    value: '',
    textContent: '',
    hidden: false,
    checked: false,
    type: '',
    className: '',
    children: [],
    events: {},
    attrs: {},
    classSet: new Set(),
    addEventListener(name, fn) { this.events[name] = fn; },
    appendChild(child) { this.children.push(child); this.firstChild = this.firstChild || child; return child; },
    insertBefore(child, before) {
      const index = before ? this.children.indexOf(before) : this.children.length;
      this.children.splice(index < 0 ? this.children.length : index, 0, child);
      this.firstChild = this.children[0] || null;
      return child;
    },
    append(...nodes) { for (const child of nodes) this.appendChild(child); },
    replaceChildren(...nodes) { this.children = []; this.firstChild = null; this.append(...nodes); },
    setAttribute(name, value) { this.attrs[name] = value; },
    getAttribute(name) { return this.attrs[name]; },
    click() { return this.events.click && this.events.click({ preventDefault() {} }); },
    submit() { return this.events.submit && this.events.submit({ preventDefault() {} }); },
    keydown(key) { return this.events.keydown && this.events.keydown({ key, preventDefault() {} }); },
    focus() { this.focused = true; },
    querySelectorAll(selector) {
      const found = [];
      const walk = current => {
        if (!current || !current.children) return;
        for (const child of current.children) {
          if (selector === 'input:checked' && child.type === 'checkbox' && child.checked) found.push(child);
          if (selector === 'input[type="checkbox"]' && child.type === 'checkbox') found.push(child);
          walk(child);
        }
      };
      walk(this);
      return found;
    },
  };
  node.classList = {
    add: name => node.classSet.add(name),
    remove: name => node.classSet.delete(name),
    toggle: (name, force) => {
      const on = force === undefined ? !node.classSet.has(name) : force;
      if (on) node.classSet.add(name); else node.classSet.delete(name);
      return on;
    },
    contains: name => node.classSet.has(name),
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
    createTextNode(text) { const node = element(); node.textContent = text; return node; },
    querySelectorAll() { return []; },
  };
  return nodes;
}

require('../ui/words.js');
require('../ui/send.js');

test('import, search sentences, and removing a space stay on the command layer', async () => {
  const nodes = installDocument();
  const calls = [];
  const asked = [];
  let allowRemove = false;
  const state = {
    page: 'space',
    spaceId: '11111111-1111-4111-8111-111111111111',
    namespaces: [{ name: 'Research', namespace_id: '11111111-1111-4111-8111-111111111111', agents: [] }],
    tenant: { key_scope: 'tenant', agent_id: null },
  };
  const ctx = {
    state,
    $: id => document.getElementById(id),
    api: async (method, path, query, body) => {
      calls.push({ method, path, query, body });
      if (method === 'GET' && path === '/memories') return [{ id: 7, text: 'Synthetic cedar note.', created_at: '2026-03-10T13:00:00Z' }];
      if (path === '/viz/search-explain') {
        return {
          results: [{ id: 7, text: 'Synthetic cedar note.', rank: 1, final_score: 0.918 }],
          trace: { candidates: [{ id: 7, domain_scores: { entities: 0.8 }, gist_score: 0.1, final_score: 0.918, link_neighbors: [] }] },
        };
      }
      return {};
    },
    invoke: async (command, args) => {
      calls.push({ command, args });
      if (command === 'upload_wiki' && args.operation === 'validate') return { blocking: false, violations: [] };
      if (command === 'upload_wiki') {
        return {
          gists: [{ action: 'create' }],
          memories: [{ action: 'create' }],
          skipped_markdown: [],
          violations: [],
        };
      }
      return {};
    },
    settleQueuedWrite: async () => {},
    ask: async text => { asked.push(text); return text.includes('not destroyed') ? allowRemove : true; },
    message() {},
    fail(error) { throw error; },
    element: (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
    isAdmin: () => true,
    actingAgent: () => 'default',
    visible: () => state.namespaces,
    scope: id => ({ agent_id: 'default', ...(id ? { namespace_id: id } : {}) }),
    refresh: async () => {},
    go() {},
    open: async () => '/synthetic/notes',
  };
  require('../ui/space.js');
  const space = globalThis.PestoSpace.attach(ctx);
  await space.open(state.spaceId, true);
  assert.equal(nodes.get('space-title').textContent, 'Research');
  document.getElementById('wiki-lenient').checked = false;
  await nodes.get('wiki-folder-btn').click();
  assert.deepEqual(
    calls.filter(call => call.command === 'upload_wiki').map(call => [call.args.operation, call.args.dryRun, call.args.namespaceId, call.args.lenient]),
    [['validate', false, state.spaceId, false], ['import', false, state.spaceId, false]],
  );
  assert.equal(nodes.get('wiki-summary').textContent, 'Added 1 file and 1 memory.');
  assert.equal(/dry.?run|validat/i.test(nodes.get('wiki-summary').textContent), false);
  assert.equal(nodes.get('wiki-summary').textContent.includes('{'), false);
  assert.equal(asked.some(text => /import/i.test(text)), false);
  nodes.get('memory-query').value = 'Synthetic cedar';
  await nodes.get('memory-search').click();
  const rendered = nodes.get('memory-results').children.map(child => child.children.map(part => part.textContent).join(' ')).join('\n');
  assert.match(rendered, /Matches because it names the same things/);
  assert.equal(rendered.includes('0.918'), false);
  await nodes.get('remove-space').click();
  assert.match(asked.join('\n'), /not destroyed/);
  assert.match(asked.join('\n'), /Only you/);
  assert.equal(calls.some(call => call.method === 'DELETE'), false);
  const removed = state.spaceId;
  allowRemove = true;
  await nodes.get('remove-space').click();
  assert.ok(calls.some(call => call.method === 'DELETE' && call.path === `/namespaces/${removed}`));
});

test('a dream report is sentences and polling stops when the run settles', async () => {
  installDocument();
  const calls = [];
  const ctx = {
    state: { page: 'dreaming', spaceId: null, namespaces: [], tenant: { key_scope: 'tenant' } },
    $: id => document.getElementById(id),
    api: async (method, path, query, body) => {
      calls.push({ method, path, query, body });
      if (path === '/dream') return { run_id: 'synthetic-run' };
      if (path === '/dream/runs') {
        return {
          runs: [{
            run_id: 'older-run',
            status: 'completed',
            finished_at: new Date(Date.now() - 20 * 3600 * 1000).toISOString(),
            report: {
              gists_created: 1,
              memories_demoted: 1,
              links_inherited: 1,
              links_added: 0,
              candidates_considered: 1,
              clusters: [{ gist_id: 9, source_ids: [8] }],
            },
          }],
        };
      }
      if (path === '/dream/runs/synthetic-run') {
        return {
          status: 'completed',
          report: {
            gists_created: 1,
            memories_demoted: 2,
            links_added: 1,
            links_inherited: 1,
            clusters_rejected_by_gate: 1,
            candidates_considered: 4,
            clusters: [{ gist_id: 3, source_ids: [1, 2], gate_pass_ratio: 0.42 }],
          },
        };
      }
      if (path === '/memories/3/trace') return { text: 'A shorter note.' };
      if (path === '/memories/9/trace') return { text: 'An older note.' };
      return {};
    },
    invoke: async () => ({}),
    ask: async () => true,
    message(text) {
      const box = document.getElementById('message');
      box.textContent = text || '';
      box.hidden = !text;
    },
    fail(error) { throw error; },
    element: (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
    isAdmin: () => true,
    actingAgent: () => 'default',
    visible: () => [],
    scope: () => ({ agent_id: 'default' }),
  };
  require('../ui/dream.js');
  const dream = globalThis.PestoDream.attach(ctx);
  await dream.show();
  await document.getElementById('dream-start').click();
  assert.equal(document.getElementById('dream-headline').textContent, 'Last dream finished');
  assert.equal(document.getElementById('message').textContent, '');
  assert.equal(document.getElementById('message').hidden, true);
  assert.equal(document.getElementById('dream-kept').textContent, '1 connection kept.');
  const history = document.getElementById('dream-history');
  const historyText = JSON.stringify(history);
  assert.match(historyText, /An older note/);
  assert.match(historyText, /Dream finished/);
  assert.equal(historyText.includes('Last dream finished'), false);
  assert.equal(historyText.includes('"Summary"'), false);
  const summaries = document.getElementById('dream-summaries').children.map(child => child.textContent || child.children.map(part => part.textContent).join(' ')).join('\n');
  assert.match(summaries, /A shorter note/);
  assert.match(document.getElementById('dream-set-aside').textContent, /set aside/);
  const connections = document.getElementById('dream-connections').children.map(child => child.textContent).join(' ');
  assert.match(connections, /new connection/);
  const visible = [
    document.getElementById('dream-headline').textContent,
    document.getElementById('dream-detail').textContent,
    document.getElementById('dream-note').textContent,
    summaries,
  ].join('\n');
  assert.equal(visible.includes('gists_created'), false);
  assert.equal(visible.includes('0.42'), false);
  assert.equal(visible.includes('gate_pass'), false);
  assert.ok(calls.some(call => call.path === '/dream/runs/synthetic-run'));
});

test('remove agent keeps memories, and private deletion is a separate control', async () => {
  installDocument();
  const calls = [];
  const asked = [];
  const messages = [];
  const answers = [true, false];
  const ctx = {
    state: { agents: ['helper'], keys: [], namespaces: [], tenant: { key_scope: 'tenant', agent_id: null } },
    $: id => document.getElementById(id),
    api: async (method, path, query, body) => {
      calls.push({ method, path, query, body });
      if (query && query.memories === 'delete') return { private_memories_deleted: 1 };
      return {};
    },
    ask: async (copy, label) => {
      asked.push({ copy, label });
      return answers.shift();
    },
    message(text) { messages.push(text); },
    fail(error) { throw error; },
    refresh: async () => {},
    showKey() {},
    element: (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
    isAdmin: () => true,
    visible: () => [],
  };
  require('../ui/agents.js');
  globalThis.PestoAgents.attach(ctx).render();
  const list = document.getElementById('agent-list');
  function buttons(root, label) {
    const found = [];
    const walk = node => {
      if (!node) return;
      if (node.textContent === label && node.events && node.events.click) found.push(node);
      for (const child of node.children || []) walk(child);
    };
    walk(root);
    return found;
  }
  assert.equal(buttons(list.children[0], 'Remove agent').length, 0);
  assert.equal(buttons(list.children[0], 'Delete private memories').length, 0);
  await buttons(list, 'Remove agent')[0].click();
  assert.equal(asked.length, 1);
  assert.equal(asked[0].label, 'Remove agent');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'DELETE');
  assert.equal(calls[0].path, '/agents/helper');
  assert.deepEqual(calls[0].query, {});
  assert.equal(messages.at(-1), 'Agent removed. Memories stayed.');
  await buttons(list, 'Delete private memories')[0].click();
  assert.equal(asked.at(-1).label, 'Delete private memories');
  assert.equal(calls.length, 1);
  answers.push(true);
  await buttons(list, 'Delete private memories')[0].click();
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1].query, { memories: 'delete' });
  assert.equal(calls[1].path, '/agents/helper');
  assert.equal(messages.at(-1), '1 private memory was deleted.');
});

function textOf(node) {
  if (!node) return '';
  const own = node.textContent || '';
  const nested = (node.children || []).map(textOf).join(' ');
  return `${own} ${nested}`.replace(/\s+/g, ' ').trim();
}

function buttonsUnder(root, label) {
  const found = [];
  const walk = node => {
    if (!node) return;
    if (node.textContent === label && node.events && node.events.click) found.push(node);
    for (const child of node.children || []) walk(child);
  };
  walk(root);
  return found;
}

function spaceFixture() {
  const nodes = installDocument();
  const doc = globalThis.document;
  const calls = [];
  const messages = [];
  const state = {
    page: 'space',
    spaceId: '11111111-1111-4111-8111-111111111111',
    namespaces: [{ name: 'Research', namespace_id: '11111111-1111-4111-8111-111111111111', agents: [] }],
    tenant: { key_scope: 'tenant', agent_id: null },
  };
  let rows = [{ id: 7, text: 'Older note.', created_at: '2026-03-10T13:00:00Z' }];
  let deletedReceipt = false;
  let landed = false;
  let memoryGets = 0;
  let graphGets = 0;
  const ctx = {
    state,
    $: id => doc.getElementById(id),
    api: async (method, path) => {
      calls.push({ method, path });
      if (method === 'GET' && path === '/memories') {
        memoryGets += 1;
        return landed ? rows.concat([{ id: 8, text: 'Fresh cedar note.', created_at: '2026-03-11T13:00:00Z' }]) : rows.slice();
      }
      if (method === 'GET' && path === '/viz/graph') {
        graphGets += 1;
        const source = landed ? rows.concat([{ id: 8, text: 'Fresh cedar note.' }]) : rows;
        return { nodes: source.map(row => ({ ...row })), links: [] };
      }
      if (method === 'GET' && path === '/viz/search-explain') {
        return { results: [], trace: { candidates: [] } };
      }
      if (path === '/viz/search-explain') return { results: [], trace: { candidates: [] } };
      if (method === 'GET' && path === '/memories/7/trace') return { text: 'Older note.', created_at: '2026-03-10T13:00:00Z' };
      if (method === 'GET' && path === '/memories/7/receipt') {
        return deletedReceipt
          ? {
            id: 7,
            text: 'Older note.',
            agent_id: 'clerk',
            api_key_label: 'desk',
            session_id: 'chat-cedar',
            source: 'rest',
            deleted_at: '2026-05-02T00:00:00Z',
            events: [{ type: 'delete', actor_agent: 'admin', reason: 'Deleted from the memory panel.' }],
          }
          : {
            id: 7,
            text: 'Older note.',
            agent_id: 'clerk',
            api_key_label: 'desk',
            session_id: 'chat-cedar',
            source: 'rest',
            events: [],
          };
      }
      if (method === 'DELETE' && path === '/memories/7') {
        deletedReceipt = true;
        rows = rows.filter(row => row.id !== 7);
        return { deleted: 7 };
      }
      return {};
    },
    invoke: async () => ({ violations: [] }),
    postMemory: async body => { calls.push({ method: 'POST', path: '/memories', body }); },
    ask: async () => true,
    message(text) { messages.push(text || ''); },
    fail(error) { throw error; },
    element: (tag, text, className) => {
      const node = doc.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
    isAdmin: () => true,
    actingAgent: () => 'default',
    visible: () => state.namespaces,
    scope: id => ({ agent_id: 'default', ...(id ? { namespace_id: id } : {}) }),
    refresh: async () => {},
    go() { throw new Error('left the space'); },
    open: async () => '/synthetic/notes',
  };
  return {
    nodes,
    el: id => doc.getElementById(id),
    calls,
    messages,
    state,
    ctx,
    get rows() { return rows; },
    set rows(value) { rows = value; },
    get landed() { return landed; },
    set landed(value) { landed = value; },
    get memoryGets() { return memoryGets; },
    get graphGets() { return graphGets; },
  };
}

function watchPipeline(reload) {
  require('../ui/settle.js');
  const gaps = [];
  let reads = 0;
  let landed = false;
  const settle = globalThis.PestoSettle.create({
    pause(ms) { gaps.push(ms); return Promise.resolve(); },
  });
  return {
    gaps,
    get reads() { return reads; },
    get landed() { return landed; },
    settleQueuedWrite: () => settle.afterWrite(async () => {
      reads += 1;
      if (reads < 2) return 1;
      landed = true;
      return 0;
    }, reload),
  };
}

test('saving a memory shows it in the open space once the host finishes, without leaving', async () => {
  const fixture = spaceFixture();
  require('../ui/space.js');
  const holder = {};
  const pipeline = watchPipeline(async () => {
    pipelineLanded(fixture, pipeline);
    if (fixture.state.page === 'space') await holder.space.sync();
  });
  fixture.ctx.settleQueuedWrite = () => pipeline.settleQueuedWrite();
  holder.space = globalThis.PestoSpace.attach(fixture.ctx);
  await holder.space.open(fixture.state.spaceId, true);
  fixture.el('memory-query').value = 'missing';
  await fixture.el('memory-search').click();
  assert.match(textOf(fixture.el('memory-results')), /Nothing matched/);
  fixture.el('memory-text').value = 'Fresh cedar note.';
  await fixture.el('memory-save').click();
  const listed = textOf(fixture.el('memory-results'));
  assert.match(listed, /Fresh cedar note/);
  assert.match(listed, /Older note/);
  assert.equal(listed.includes('Nothing matched'), false);
  assert.equal(fixture.el('space-count').textContent, '2 memories.');
  assert.equal(fixture.el('memory-text').value, '');
  assert.equal(fixture.el('save-note').hidden, true);
  assert.equal(fixture.messages.at(-1), '');
  assert.deepEqual(pipeline.gaps, [1000]);
  assert.equal(pipeline.reads, 2);
  assert.equal(fixture.memoryGets, 3);
});

function pipelineLanded(fixture, pipeline) {
  if (pipeline.landed) fixture.landed = true;
}

test('a failed save leaves the list alone and shows the error', async () => {
  const fixture = spaceFixture();
  const errors = [];
  fixture.ctx.postMemory = async () => { throw new Error('The host refused this memory.'); };
  fixture.ctx.fail = error => { errors.push(error.message || String(error)); throw error; };
  fixture.ctx.settleQueuedWrite = async () => { throw new Error('should not reload after a failed save'); };
  require('../ui/space.js');
  const space = globalThis.PestoSpace.attach(fixture.ctx);
  await space.open(fixture.state.spaceId, true);
  fixture.el('memory-text').value = 'Fresh cedar note.';
  await assert.rejects(fixture.el('memory-save').click(), /refused/);
  assert.match(textOf(fixture.el('memory-results')), /Older note/);
  assert.equal(textOf(fixture.el('memory-results')).includes('Fresh cedar note'), false);
  assert.equal(fixture.el('memory-text').value, 'Fresh cedar note.');
  assert.equal(fixture.el('space-count').textContent, '1 memory.');
  assert.deepEqual(errors, ['The host refused this memory.']);
  assert.equal(fixture.memoryGets, 1);
});

test('saving while the map is open draws the new memory on the map', async () => {
  const fixture = spaceFixture();
  const graphs = [];
  globalThis.cytoscape = function () { return {}; };
  globalThis.requestAnimationFrame = callback => { callback(); return 0; };
  globalThis.Playground = {
    DOMAINS: [],
    graph: {
      init() {},
      setGraph(graph) { graphs.push(graph.nodes.map(node => node.text)); },
      clearSearch() {},
      showSearch() {},
    },
  };
  require('../ui/space.js');
  const holder = {};
  const pipeline = watchPipeline(async () => {
    pipelineLanded(fixture, pipeline);
    if (fixture.state.page === 'space') await holder.space.sync();
  });
  fixture.ctx.settleQueuedWrite = () => pipeline.settleQueuedWrite();
  holder.space = globalThis.PestoSpace.attach(fixture.ctx);
  await holder.space.open(fixture.state.spaceId, true);
  await fixture.el('view-map').click();
  fixture.el('memory-text').value = 'Fresh cedar note.';
  await fixture.el('memory-save').click();
  assert.deepEqual(graphs.at(-1), ['Older note.', 'Fresh cedar note.']);
  assert.equal(fixture.el('space-count').textContent, '2 memories.');
  assert.equal(fixture.el('map-empty').hidden, true);
  assert.ok(fixture.graphGets <= 4);
  await fixture.el('view-list').click();
  assert.match(textOf(fixture.el('memory-results')), /Fresh cedar note/);
});

test('choosing a folder imports it and the open list updates when the host is idle', async () => {
  const fixture = spaceFixture();
  const seen = [];
  fixture.ctx.invoke = async (command, args) => {
    fixture.calls.push({ command, args });
    seen.push(fixture.el('wiki-progress').textContent);
    assert.equal(fixture.el('wiki-folder-btn').disabled, true);
    if (command === 'upload_wiki' && args.operation === 'validate') return { blocking: false, violations: [] };
    if (command === 'upload_wiki' && args.operation === 'import' && args.dryRun === false) {
      return {
        gists: [{ action: 'create' }, { action: 'update' }],
        memories: [{ action: 'create' }, { action: 'skip' }],
        skipped_markdown: ['SCHEMA.md'],
        ignored: ['.DS_Store'],
        violations: [{ path: 'SCHEMA.md', severity: 'warning', message: 'Markdown file has no type and is not a concept' }],
      };
    }
    throw new Error(`unexpected ${command}`);
  };
  require('../ui/space.js');
  const holder = {};
  const pipeline = watchPipeline(async () => {
    pipelineLanded(fixture, pipeline);
    if (fixture.state.page === 'space') await holder.space.sync();
  });
  fixture.ctx.settleQueuedWrite = () => pipeline.settleQueuedWrite();
  holder.space = globalThis.PestoSpace.attach(fixture.ctx);
  await holder.space.open(fixture.state.spaceId, true);
  fixture.el('wiki-lenient').checked = true;
  await fixture.el('wiki-folder-btn').click();
  assert.deepEqual(seen, ['Reading the folder…', 'Importing notes…']);
  assert.equal(fixture.el('wiki-folder-btn').disabled, false);
  assert.equal(fixture.el('wiki-progress').hidden, true);
  assert.equal(fixture.el('wiki-summary').textContent, 'Added 1 file and 1 memory. Updated 1 file already in this space.');
  assert.match(textOf(fixture.el('wiki-skipped')), /Skipped SCHEMA.md: Markdown file has no type and is not a concept/);
  assert.match(textOf(fixture.el('wiki-skipped')), /Skipped \.DS_Store: it is not a note/);
  assert.equal(/dry.?run|validat/i.test(`${fixture.el('wiki-summary').textContent} ${textOf(fixture.el('wiki-skipped'))} ${seen.join(' ')}`), false);
  assert.match(textOf(fixture.el('memory-results')), /Fresh cedar note/);
  assert.match(textOf(fixture.el('memory-results')), /Older note/);
  assert.equal(fixture.el('space-count').textContent, '2 memories.');
  assert.equal(fixture.el('memory-results').hidden, false);
  assert.equal(fixture.memoryGets, 3);
  assert.equal(pipeline.reads, 2);
  assert.deepEqual(pipeline.gaps, [1000]);
  assert.equal(fixture.calls.filter(call => call.command === 'upload_wiki').every(call => call.args.lenient === true && call.args.dryRun === false), true);
});

test('choosing a folder refreshes the map without leaving it', async () => {
  const fixture = spaceFixture();
  const graphs = [];
  globalThis.cytoscape = function () { return {}; };
  globalThis.requestAnimationFrame = callback => { callback(); return 0; };
  globalThis.Playground = {
    graph: {
      init() {},
      setGraph(graph) { graphs.push(graph.nodes.map(node => node.text)); },
      clearSearch() {},
      showSearch() {},
    },
  };
  fixture.ctx.invoke = async (command, args) => {
    if (command === 'upload_wiki' && args.operation === 'validate') return { blocking: false, violations: [] };
    if (command === 'upload_wiki') return { gists: [{ action: 'create' }], memories: [{ action: 'create' }], skipped_markdown: [], violations: [] };
    return {};
  };
  require('../ui/space.js');
  const holder = {};
  const pipeline = watchPipeline(async () => {
    pipelineLanded(fixture, pipeline);
    if (fixture.state.page === 'space') await holder.space.sync();
  });
  fixture.ctx.settleQueuedWrite = () => pipeline.settleQueuedWrite();
  holder.space = globalThis.PestoSpace.attach(fixture.ctx);
  await holder.space.open(fixture.state.spaceId, true);
  await fixture.el('view-map').click();
  await fixture.el('wiki-folder-btn').click();
  assert.deepEqual(graphs.at(-1), ['Older note.', 'Fresh cedar note.']);
  assert.equal(fixture.el('view-map').classList.contains('active'), true);
  assert.equal(fixture.el('memory-results').hidden, true);
  assert.equal(fixture.el('map-wrap').hidden, false);
  assert.equal(fixture.el('space-count').textContent, '2 memories.');
});

test('a folder with blocking notes is not imported', async () => {
  const fixture = spaceFixture();
  let imported = false;
  fixture.ctx.invoke = async (command, args) => {
    if (command === 'upload_wiki' && args.operation === 'validate') {
      return {
        blocking: true,
        violations: [{ path: 'log.md', line: 2, rule: 'log-date-heading', severity: 'error', message: 'a log date heading must be ## YYYY-MM-DD' }],
      };
    }
    if (command === 'upload_wiki' && args.operation === 'import') imported = true;
    return {};
  };
  fixture.ctx.settleQueuedWrite = async () => { throw new Error('do not reload when nothing was imported'); };
  require('../ui/space.js');
  const space = globalThis.PestoSpace.attach(fixture.ctx);
  await space.open(fixture.state.spaceId, true);
  const before = fixture.memoryGets;
  await fixture.el('wiki-folder-btn').click();
  assert.equal(imported, false);
  assert.equal(fixture.el('wiki-summary').textContent, 'These notes were not imported.');
  assert.match(textOf(fixture.el('wiki-skipped')), /log.md: a log date heading must be ## YYYY-MM-DD/);
  assert.equal(textOf(fixture.el('memory-results')).includes('Fresh cedar note'), false);
  assert.equal(fixture.memoryGets, before);
  assert.equal(fixture.el('wiki-folder-btn').disabled, false);

  fixture.ctx.invoke = async () => { throw new Error('The host could not read that folder.'); };
  fixture.ctx.fail = error => { throw error; };
  await assert.rejects(fixture.el('wiki-folder-btn').click(), /could not read/);
  assert.equal((textOf(fixture.el('memory-results')).match(/Older note/g) || []).length, 1);
});

test('deleting a memory removes it from the list and the map inspector', async () => {
  const fixture = spaceFixture();
  let tapped = null;
  globalThis.cytoscape = function () { return {}; };
  globalThis.requestAnimationFrame = callback => { callback(); return 0; };
  globalThis.Playground = {
    DOMAINS: [],
    graph: {
      init(_canvas, onTap) { tapped = onTap; },
      setGraph() {},
      clearSearch() {},
      showSearch() {},
    },
  };
  require('../ui/space.js');
  const space = globalThis.PestoSpace.attach(fixture.ctx);
  await space.open(fixture.state.spaceId, true);
  await fixture.el('view-map').click();
  await tapped(7);
  assert.match(textOf(fixture.el('map-inspector')), /Older note/);
  assert.match(textOf(fixture.el('map-inspector')), /Wrote by clerk, key desk/);
  await buttonsUnder(fixture.el('map-inspector'), 'Delete')[0].click();
  assert.match(textOf(fixture.el('map-inspector')), /Undo delete/);
  assert.match(textOf(fixture.el('map-inspector')), /Deleted from the memory panel/);
  await fixture.el('view-list').click();
  const listed = textOf(fixture.el('memory-results'));
  assert.match(listed, /Undo delete/);
  assert.match(listed, /Older note/);
  assert.equal(fixture.messages.at(-1), 'Memory deleted. You can undo it here.');
});

test('deleting from the list offers undo delete on that list', async () => {
  const fixture = spaceFixture();
  require('../ui/space.js');
  const space = globalThis.PestoSpace.attach(fixture.ctx);
  await space.open(fixture.state.spaceId, true);
  assert.equal(fixture.el('memory-results').hidden, false);
  await buttonsUnder(fixture.el('memory-results'), 'Delete')[0].click();
  const listed = textOf(fixture.el('memory-results'));
  assert.match(listed, /Undo delete/);
  assert.match(listed, /Older note/);
  assert.equal(fixture.messages.at(-1), 'Memory deleted. You can undo it here.');
  await buttonsUnder(fixture.el('memory-results'), 'Undo delete')[0].click();
  assert.equal(fixture.calls.some(call => call.method === 'POST' && call.path === '/memories/7/undelete'), true);
});

test('undo delete renders when the trace of a deleted memory is missing', async () => {
  const fixture = spaceFixture();
  let tapped = null;
  let deleted = false;
  const original = fixture.ctx.api;
  fixture.ctx.api = async (method, path, query, body) => {
    if (method === 'DELETE' && path === '/memories/7') deleted = true;
    if (deleted && method === 'GET' && path === '/memories/7/trace') {
      throw new Error('Server returned 404: Memory 7 not found');
    }
    return original(method, path, query, body);
  };
  globalThis.cytoscape = function () { return {}; };
  globalThis.requestAnimationFrame = callback => { callback(); return 0; };
  globalThis.Playground = {
    DOMAINS: [],
    graph: {
      init(_canvas, onTap) { tapped = onTap; },
      setGraph() {},
      clearSearch() {},
      showSearch() {},
    },
  };
  require('../ui/space.js');
  const space = globalThis.PestoSpace.attach(fixture.ctx);
  await space.open(fixture.state.spaceId, true);
  await fixture.el('view-map').click();
  await tapped(7);
  await buttonsUnder(fixture.el('map-inspector'), 'Delete')[0].click();
  const inspector = textOf(fixture.el('map-inspector'));
  assert.match(inspector, /Undo delete/);
  assert.match(inspector, /Deleted from the memory panel/);
  assert.match(inspector, /Older note/);
});

test('saving on home updates the space list and recent memories once the write lands', async () => {
  const nodes = installDocument();
  const messages = [];
  const state = {
    page: 'home',
    profile: { name: 'This computer' },
    namespaces: [{ name: 'Research', namespace_id: '11111111-1111-4111-8111-111111111111' }],
    tenant: { key_scope: 'tenant', agent_id: null },
  };
  let landed = false;
  let memoryGets = 0;
  require('../ui/settle.js');
  require('../ui/home.js');
  const holder = {};
  const gaps = [];
  let reads = 0;
  const settle = globalThis.PestoSettle.create({
    pause(ms) { gaps.push(ms); return Promise.resolve(); },
  });
  const ctx = {
    state,
    $: id => document.getElementById(id),
    api: async (method, path, query) => {
      if (method === 'GET' && path === '/memories') {
        memoryGets += 1;
        if (query && query.namespace_id) return [];
        return landed ? [{ id: 3, text: 'Kitchen note.', created_at: '2026-03-11T13:00:00Z' }] : [];
      }
      return {};
    },
    postMemory: async () => {},
    message(text) { messages.push(text || ''); },
    fail(error) { throw error; },
    element: (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
    isAdmin: () => true,
    actingAgent: () => 'default',
    visible: () => state.namespaces,
    scope: id => ({ agent_id: 'default', ...(id ? { namespace_id: id } : {}) }),
    go() {},
    settleQueuedWrite: () => settle.afterWrite(async () => {
      reads += 1;
      if (reads < 2) return 1;
      landed = true;
      return 0;
    }, async () => {
      if (state.page === 'home') await holder.home.render();
    }),
  };
  holder.home = globalThis.PestoHome.attach(ctx);
  await holder.home.render();
  nodes.get('home-query').value = 'Kitchen note.';
  await nodes.get('home-save').click();
  const spaces = textOf(nodes.get('home-spaces'));
  const recent = textOf(nodes.get('home-recent'));
  assert.match(spaces, /Research/);
  assert.match(spaces, /0 memories/);
  assert.match(spaces, /Only you/);
  assert.match(spaces, /1 memory/);
  assert.match(recent, /Kitchen note/);
  assert.equal(messages.at(-1), '');
  assert.deepEqual(gaps, [1000]);
  assert.equal(reads, 2);
  assert.equal(memoryGets, 6);
});

test('a failed save on home does not invent a memory', async () => {
  installDocument();
  const errors = [];
  const state = {
    page: 'home',
    profile: { name: 'This computer' },
    namespaces: [],
    tenant: { key_scope: 'tenant', agent_id: null },
  };
  require('../ui/home.js');
  const ctx = {
    state,
    $: id => document.getElementById(id),
    api: async () => [],
    postMemory: async () => { throw new Error('The host refused this memory.'); },
    message() {},
    fail(error) { errors.push(error.message || String(error)); throw error; },
    element: (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
    isAdmin: () => false,
    actingAgent: () => 'default',
    visible: () => [],
    scope: () => ({ agent_id: 'default' }),
    go() {},
    settleQueuedWrite: async () => { throw new Error('should not reload'); },
  };
  const home = globalThis.PestoHome.attach(ctx);
  await home.render();
  document.getElementById('home-query').value = 'Kitchen note.';
  await assert.rejects(document.getElementById('home-save').click(), /refused/);
  assert.match(textOf(document.getElementById('home-recent')), /No memories yet/);
  assert.equal(textOf(document.getElementById('home-recent')).includes('Kitchen note'), false);
  assert.equal(document.getElementById('home-query').value, 'Kitchen note.');
  assert.deepEqual(errors, ['The host refused this memory.']);
  assert.equal(document.getElementById('sidebar-new-space').hidden, true);
  assert.equal(document.getElementById('spaces-plus').hidden, true);
});

test('a plus beside Spaces names a space inline and opens it', async () => {
  const nodes = installDocument();
  const posts = [];
  const opened = [];
  const messages = [];
  const state = {
    page: 'home',
    profile: { name: 'This computer' },
    namespaces: [],
    tenant: { key_scope: 'tenant', agent_id: null },
  };
  require('../ui/home.js');
  const ctx = {
    state,
    $: id => document.getElementById(id),
    api: async (method, path, query, body) => {
      if (method === 'POST' && path === '/namespaces') {
        posts.push(body);
        return { namespace_id: `space-${posts.length}`, name: body.name };
      }
      if (method === 'GET' && path === '/memories') return [];
      return {};
    },
    message(text) { messages.push(text || ''); },
    fail(error) { throw error; },
    element: (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    },
    isAdmin: () => true,
    actingAgent: () => 'default',
    visible: () => state.namespaces,
    scope: () => ({ agent_id: 'default' }),
    refresh: async () => {},
    go(page, id) { opened.push({ page, id }); },
  };
  document.getElementById('sidebar-new-space-form').hidden = true;
  document.getElementById('spaces-plus-form').hidden = true;
  document.getElementById('new-space-form').hidden = true;
  const home = globalThis.PestoHome.attach(ctx);
  await home.render();
  assert.equal(nodes.get('sidebar-new-space').hidden, false);
  assert.equal(nodes.get('spaces-plus').hidden, false);
  assert.equal(nodes.get('new-space-btn').hidden, false);
  await nodes.get('sidebar-new-space').click();
  assert.equal(nodes.get('sidebar-new-space-form').hidden, false);
  assert.equal(nodes.get('sidebar-new-space-name').focused, true);
  nodes.get('sidebar-new-space-name').value = '  Launch  ';
  nodes.get('sidebar-new-space-name').keydown('Escape');
  assert.equal(nodes.get('sidebar-new-space-form').hidden, true);
  assert.equal(nodes.get('sidebar-new-space-name').value, '');
  assert.equal(posts.length, 0);
  await nodes.get('sidebar-new-space').click();
  nodes.get('sidebar-new-space-name').value = '   ';
  await nodes.get('sidebar-new-space-form').submit();
  assert.equal(posts.length, 0);
  nodes.get('sidebar-new-space-name').value = '  Launch  ';
  await nodes.get('sidebar-new-space-form').submit();
  assert.equal(posts[0].name, 'Launch');
  assert.equal(posts[0].read_policy, 'grant');
  assert.deepEqual(opened, [{ page: 'space', id: 'space-1' }]);
  assert.equal(nodes.get('sidebar-new-space-form').hidden, true);

  await nodes.get('spaces-plus').click();
  assert.equal(nodes.get('spaces-plus-form').hidden, false);
  assert.equal(nodes.get('spaces-plus-name').focused, true);
  nodes.get('spaces-plus-name').value = 'Garden';
  await nodes.get('spaces-plus-form').submit();
  assert.equal(posts[1].name, 'Garden');
  assert.deepEqual(opened[1], { page: 'space', id: 'space-2' });
  assert.equal(messages.length, 0);
});
