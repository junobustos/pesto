const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');

test('namespace creation is hidden for bound keys', () => {
  function initialize(bound) {
    const elements = new Map();
    const getElementById = id => {
      if (!elements.has(id)) elements.set(id, { hidden: false, addEventListener() {} });
      return elements.get(id);
    };
    const playground = { panels: {} };
    vm.runInNewContext(readFileSync('pesto_server/playground/js/panels/spaces.js', 'utf8'), {
      window: { Playground: playground }, document: { getElementById },
    });
    playground.panels.spaces.init({}, 'alice', () => {}, () => {}, bound);
    return getElementById('new-space-form').hidden;
  }
  assert.equal(initialize('alice'), true);
  assert.equal(initialize(null), false);
});
