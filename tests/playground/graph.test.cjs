const { test } = require('node:test');
const assert = require('node:assert/strict');

function installBrowser(modulePath = '../../pesto_server/playground/js/graph.js') {
  const store = { elements: [] };
  function collection(items) {
    const api = {
      length: items.length,
      remove() {
        for (const item of items) {
          const index = store.elements.indexOf(item);
          if (index >= 0) store.elements.splice(index, 1);
        }
      },
      addClass(name) {
        for (const item of items) item.classes.add(name);
        return api;
      },
      removeClass(name) {
        for (const item of items) item.classes.delete(name);
        return api;
      },
      data(key, value) {
        if (!items[0]) return undefined;
        if (arguments.length === 1) return items[0].data[key];
        items[0].data[key] = value;
        return api;
      },
    };
    return api;
  }
  globalThis.localStorage = { getItem: () => null, setItem() {} };
  globalThis.window = globalThis;
  globalThis.window.addEventListener = () => {};
  globalThis.document = { documentElement: {} };
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => '#282830' });
  globalThis.Playground = {
    DOMAINS: ['goals', 'entities', 'emotional_valence', 'temporal_scope', 'constraints'],
  };
  globalThis.cytoscape = () => ({
    elements() { return collection(store.elements.slice()); },
    add(elements) {
      const list = Array.isArray(elements) ? elements : [elements];
      for (const element of list) {
        store.elements.push({
          group: element.group,
          data: { ...element.data },
          classes: new Set(String(element.classes || '').split(/\s+/).filter(Boolean)),
        });
      }
      return { position() {}, style() {}, animate() {}, addClass() {}, removeClass() {} };
    },
    nodes() { return collection(store.elements.filter(element => element.group === 'nodes')); },
    layout() { return { one() { return this; }, run() {} }; },
    $(selector) {
      const id = String(selector).replace(/^#/, '');
      return collection(store.elements.filter(element => element.data.id === id));
    },
    getElementById(id) { return collection(store.elements.filter(element => element.data.id === id)); },
    on() {},
    style() {},
    fit() {},
    width() { return 640; },
    height() { return 480; },
    resize() {},
  });
  const resolved = require.resolve(modulePath);
  delete require.cache[resolved];
  require(resolved);
  globalThis.Playground.graph.init({}, () => {});
  return store;
}

function memory(id, text, gist) {
  return {
    id,
    text,
    salience: 0.5,
    is_gist: !!gist,
    rf: { goals: [], entities: [], emotional_valence: [], temporal_scope: [], constraints: [] },
  };
}

test('a fixture graph produces one node per memory and marks a search match', () => {
  const store = installBrowser();
  const graph = globalThis.Playground.graph;
  graph.setGraph({
    nodes: [
      memory(7, 'Launch is the second Tuesday in March.'),
      memory(8, 'Launch week is March 10-14.', true),
      memory(9, 'Pricing page needs a last pass.'),
    ],
    links: [{ source: 7, target: 8 }],
  });
  const nodes = store.elements.filter(element => element.group === 'nodes' && element.classes.has('action'));
  assert.equal(nodes.length, 3);
  assert.deepEqual(nodes.map(node => node.data.memId).sort(), [7, 8, 9]);
  graph.showSearch({
    results: [{ id: 8, text: 'Launch week is March 10-14.', rank: 1 }],
    trace: {
      candidates: [
        { id: 8, final_score: 0.8, link_neighbors: [] },
        { id: 7, final_score: 0.2, link_neighbors: [] },
      ],
    },
  });
  const match = store.elements.find(element => element.data.id === 'm8');
  const aside = store.elements.find(element => element.data.id === 'm9');
  assert.ok(match.classes.has('winner'));
  assert.ok(match.classes.has('scored'));
  assert.equal(match.classes.has('dimmed'), false);
  assert.ok(aside.classes.has('dimmed'));
  assert.equal(aside.classes.has('winner'), false);
});

test('the desktop map labels a match with the memory text', () => {
  const store = installBrowser('../../desktop/ui/graph.js');
  globalThis.Playground.graph.setGraph({
    nodes: [memory(8, 'Launch week is March 10-14.', true)],
    links: [],
  });
  globalThis.Playground.graph.showSearch({
    results: [{ id: 8, text: 'Launch week is March 10-14.', rank: 1 }],
    trace: { candidates: [{ id: 8, final_score: 0.8, link_neighbors: [] }] },
  });
  const match = store.elements.find(element => element.data.id === 'm8');
  assert.equal(match.classes.has('winner'), true);
  assert.equal(match.data.rankedLabel, 'Launch week is March 10-14.');
  assert.equal(/#\d/.test(match.data.rankedLabel), false);
});

function edgeIds(store) {
  return store.elements.filter((element) => element.group === 'edges').map((element) => element.data.id);
}

function overlapGraph() {
  const food = memory(1, 'I love mushroom risotto');
  food.rf.entities = ['mushroom risotto'];
  const hate = memory(2, 'Omar hates risotto');
  hate.rf.entities = ['risotto'];
  const stop = memory(3, 'a note');
  stop.rf.entities = ['the'];
  const market = memory(4, 'another note');
  market.rf.entities = ['the market'];
  const offer = memory(5, 'a job offer arrived');
  offer.rf.entities = ['job offer'];
  const nodes = [food, hate, stop, market, offer];
  for (let id = 6; id <= 11; id++) {
    const work = memory(id, 'work note ' + id);
    work.rf.entities = ['job'];
    nodes.push(work);
  }
  return {
    nodes,
    links: [
      { source: 1, target: 2 },
      { source: 3, target: 4 },
      { source: 5, target: 6 },
      { source: 6, target: 7 },
    ],
  };
}

test('a shorter food tag stays visible and stopwords do not', () => {
  for (const modulePath of [
    '../../pesto_server/playground/js/graph.js',
    '../../desktop/ui/graph.js',
  ]) {
    const store = installBrowser(modulePath);
    globalThis.Playground.graph.setGraph(overlapGraph());
    const ids = edgeIds(store);
    assert.ok(ids.includes('e:1-2'), modulePath);
    assert.equal(ids.includes('e:3-4'), false, modulePath);
    assert.equal(ids.includes('e:5-6'), false, modulePath);
    assert.ok(ids.includes('e:6-7'), modulePath);
  }
});

test('an empty graph does not throw', () => {
  const store = installBrowser();
  assert.doesNotThrow(() => globalThis.Playground.graph.setGraph({ nodes: [], links: [] }));
  assert.equal(store.elements.filter(element => element.group === 'nodes').length, 0);
});
