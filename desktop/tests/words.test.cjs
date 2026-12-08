const { test } = require('node:test');
const assert = require('node:assert/strict');
require('../ui/words.js');

const W = globalThis.PestoWords;

test('a count is singular for one and plural otherwise', () => {
  assert.equal(W.countPhrase(0, 'memory', 'memories'), '0 memories');
  assert.equal(W.countPhrase(1, 'memory', 'memories'), '1 memory');
  assert.equal(W.countPhrase(2, 'memory', 'memories'), '2 memories');
  assert.equal(W.countPhrase(0, 'summary', 'summaries'), '0 summaries');
  assert.equal(W.countPhrase(1, 'summary', 'summaries'), '1 summary');
  assert.equal(W.countPhrase(2, 'summary', 'summaries'), '2 summaries');
  assert.equal(W.countPhrase(20, 'memory', 'memories', 20), '20 or more memories');
  assert.equal(W.countPhrase(50, 'memory', 'memories', 50), '50 or more memories');
  assert.equal(W.countPhrase(1, 'memory', 'memories', 50), '1 memory');
});

test('a search match is one sentence and the score stays off the page', () => {
  const sentence = W.matchSentence({
    domain_scores: { temporal_scope: 0.82, entities: 0.2 },
    gist_score: 0.1,
    link_neighbors: [],
    topic_gist_bonus: 0,
    final_score: 0.918,
  });
  assert.equal(sentence, 'Matches because it is about the same time.');
  assert.equal(sentence.includes('0.918'), false);
  assert.equal(sentence.toLowerCase().includes('score'), false);
  assert.equal(
    W.matchSentence({ domain_scores: {}, gist_score: 0.4, link_neighbors: [1], final_score: 0.4 }),
    'Matches because the wording is close to what you searched for.',
  );
  assert.equal(
    W.matchSentence({ domain_scores: { entities: 0.7 }, gist_score: 0.1, final_score: 1 }),
    'Matches because it names the same things.',
  );
  assert.equal(W.matchSentence(null), 'It matched this search.');
});

test('reference-frame values become plain phrases', () => {
  const phrases = W.aboutPhrases({
    goals: ['ship the site'],
    entities: ['March'],
    emotional_valence: [],
    temporal_scope: ['future'],
    constraints: ['Friday'],
    salience: 0.9,
  });
  assert.deepEqual(phrases.map(item => item.label), ['Aim', 'Names', 'Time', 'Limits']);
  const labeled = W.aboutPhrases({ entities: ['Theo'], field: 'social', goals: [], emotional_valence: [], temporal_scope: [], constraints: [] });
  assert.deepEqual(labeled.map(item => item.label), ['Names', 'Field']);
  assert.equal(labeled[0].value, 'Theo');
  assert.equal(JSON.stringify(phrases).includes('salience'), false);
  assert.equal(JSON.stringify(phrases).includes('0.9'), false);
});

test('a bound key only sees spaces it can use', () => {
  const spaces = [
    { name: 'Open', read_policy: 'open', write_policy: 'open', agents: [] },
    { name: 'Granted', read_policy: 'grant', write_policy: 'grant', agents: [{ agent_id: 'helper', can_read: true, can_write: false }] },
    { name: 'Hidden', read_policy: 'grant', write_policy: 'grant', agents: [{ agent_id: 'other', can_read: true, can_write: true }] },
  ];
  assert.deepEqual(W.visibleSpaces(spaces, { key_scope: 'tenant' }).map(space => space.name), ['Open', 'Granted', 'Hidden']);
  assert.deepEqual(W.visibleSpaces(spaces, { key_scope: 'agent', agent_id: 'helper' }).map(space => space.name), ['Open', 'Granted']);
});

test('access and removal copy tell the truth without server jargon', () => {
  assert.equal(W.accessSentence({ can_read: true, can_write: true }), 'Can add and search.');
  assert.equal(W.accessSentence({ can_read: true, can_write: false }), 'Can search.');
  const copy = W.removeSpaceCopy('Research');
  assert.match(copy, /Only you/);
  assert.match(copy, /not destroyed/);
  assert.equal(/\bnamespace\b/i.test(copy), false);
  assert.equal(W.mcpAddress('https://host.example.ts.net/'), 'https://host.example.ts.net/mcp/');
  assert.equal(W.mcpAddress('https://host.example.ts.net').includes('lk_'), false);
});

test('health and dream reports are sentences', () => {
  const lines = W.healthLines(
    { status: 'ok' },
    { db: true, inbox_pending: 0, version: '0.5', llm: { provider: 'local', model: 'sk-secret-value', reachable: true } },
  );
  assert.deepEqual(lines.map(line => [line.label, line.value]), [
    ['Database', 'Working'],
    ['Model', 'Working · on the host'],
    ['Waiting to save', 'None'],
    ['Version', '0.5'],
  ]);
  assert.equal(JSON.stringify(lines).includes('sk-secret-value'), false);
  const down = W.healthLines({ status: 'ok' }, { db: false, inbox_pending: 2, version: '0.5', llm: { provider: 'local', reachable: false } });
  assert.equal(down[0].value, 'Not responding');
  assert.equal(down[1].value, 'Not responding');
  assert.equal(down[2].value, '2 memories waiting');

  const view = W.dreamView({
    status: 'completed',
    report: {
      gists_created: 1,
      memories_demoted: 6,
      links_inherited: 4,
      links_added: 2,
      clusters_rejected_by_gate: 1,
      candidates_considered: 40,
      clusters: [{ source_ids: [1, 2, 3, 4, 5, 6], gist_id: 9, archived: 6, gate_pass_ratio: 0.42 }],
    },
  });
  const rendered = JSON.stringify(view);
  assert.equal(view.headline, 'Last dream finished');
  assert.equal(view.detail, 'Looked at 40 memories · made 1 summary · found 2 new connections');
  assert.equal(view.summaries[0].gistId, 9);
  assert.match(view.setAside, /set aside/);
  assert.match(view.added, /2 new connections/);
  assert.equal(view.note, 'Some groups were left as they are.');
  assert.equal(view.replaced, '');
  const updated = W.dreamView({
    status: 'completed',
    report: { memories_superseded: 1, supersessions_pinned: 1, gists_created: 0, memories_demoted: 0, links_added: 0, candidates_considered: 0 },
  });
  assert.equal(updated.replaced, 'Replaced an older note. A pinned note was left in place.');
  assert.equal(rendered.includes('gists_created'), false);
  assert.equal(rendered.includes('gate_pass_ratio'), false);
  assert.equal(rendered.includes('0.42'), false);
  const skipped = W.dreamView({ status: 'failed', report: { skipped: 'running' } });
  assert.equal(skipped.state, 'skipped');
  assert.match(skipped.headline, /already running/);
  assert.equal(skipped.detail.includes('not listed'), false);
  const failed = W.dreamView({ status: 'failed', report: {} });
  assert.equal(failed.state, 'failed');
  assert.match(failed.headline, /did not finish/);
  assert.match(failed.detail, /Nothing new was saved/);
  const idle = W.dreamView(null);
  assert.equal(idle.state, 'idle');
  assert.equal(idle.detail.includes('not listed'), false);
  assert.equal(W.dreamView({ status: 'running' }).state, 'running');
  assert.equal(W.dreamView({ status: 'skipped' }).state, 'skipped');
  assert.equal(W.dreamSettled('completed') && W.dreamSettled('succeeded') && W.dreamSettled('failed') && W.dreamSettled('skipped'), true);
  assert.equal(W.dreamSettled('running'), false);
  assert.match(W.removeAgentCopy('Helper'), /Memories stay/);
  assert.match(W.deletePrivateMemoriesCopy('Helper'), /Only you/);
  assert.match(W.deletePrivateMemoriesCopy('Helper'), /space stay/);
  assert.equal(W.privateMemoriesDeletedCopy(0), 'No private memories were deleted.');
  assert.equal(W.privateMemoriesDeletedCopy(1), '1 private memory was deleted.');
  assert.equal(W.privateMemoriesDeletedCopy(2), '2 private memories were deleted.');
});

test('dream counts agree for 0, 1, and 2, and older dreams are not the last one', () => {
  const view = (demoted, kept) => W.dreamView({
    status: 'completed',
    report: { memories_demoted: demoted, links_inherited: kept, gists_created: 0, links_added: 0, candidates_considered: 0 },
  });
  assert.equal(view(0, 0).setAside, '');
  assert.equal(view(0, 0).kept, '');
  assert.equal(view(1, 1).setAside, '1 note was set aside. It is still saved, and it leaves search.');
  assert.equal(view(1, 1).kept, '1 connection kept.');
  assert.equal(view(2, 2).setAside, '2 notes were set aside. They are still saved, and they leave search.');
  assert.equal(view(2, 2).kept, '2 connections kept.');
  const now = Date.parse('2026-03-10T15:00:00Z');
  const older = W.dreamView({
    status: 'completed',
    finished_at: '2026-03-09T19:00:00Z',
    report: { memories_demoted: 1, links_inherited: 1 },
  }, { latest: false, now });
  assert.equal(older.headline, 'Dream finished 20 hours ago');
  assert.equal(older.headline.includes('Last dream finished'), false);
  const fromStart = W.dreamView({
    status: 'completed',
    started_at: '2026-03-10T13:00:00Z',
    report: {},
  }, { latest: false, now });
  assert.equal(fromStart.headline, 'Dream finished 2 hours ago');
  assert.equal(W.dreamView({
    status: 'completed',
    finished_at: '2026-03-09T19:00:00Z',
    report: {},
  }, { now }).headline, 'Last dream finished');
});

test('an import result counts files and memories and says why a file was skipped', () => {
  const summary = W.importSummary({
    gists: [{ action: 'create' }, { action: 'create' }, { action: 'update' }, { action: 'skip' }],
    memories: [{ action: 'create' }, { action: 'create' }, { action: 'create' }, { action: 'skip' }],
    skipped_markdown: ['SCHEMA.md'],
    ignored: ['.DS_Store'],
    violations: [{ path: 'SCHEMA.md', severity: 'warning', message: 'Markdown file has no type and is not a concept.' }],
  });
  assert.equal(summary.headline, 'Added 2 files and 3 memories. Updated 1 file already in this space.');
  assert.deepEqual(summary.skipped, [
    'Skipped SCHEMA.md: Markdown file has no type and is not a concept.',
    'Skipped .DS_Store: it is not a note.',
  ]);
  const unchanged = W.importSummary({ gists: [{ action: 'skip' }], memories: [{ action: 'skip' }] });
  assert.equal(unchanged.headline, 'Nothing new was added.');
  assert.deepEqual(unchanged.skipped, []);
  const updated = W.importSummary({ gists: [{ action: 'update' }], memories: [] });
  assert.equal(updated.headline, 'Updated 1 file already in this space.');
  const bare = W.importSummary({ skipped_markdown: ['notes/orphan.md'], violations: [] });
  assert.deepEqual(bare.skipped, ['Skipped notes/orphan.md.']);
  const problems = W.importProblems({
    blocking: true,
    violations: [
      { path: 'log.md', severity: 'error', message: 'a log date heading must be ## YYYY-MM-DD' },
      { path: 'ok.md', severity: 'warning', message: 'left as written' },
    ],
  });
  assert.deepEqual(problems, ['log.md: a log date heading must be ## YYYY-MM-DD.']);
  assert.deepEqual(W.importProblems({ violations: [] }), ['These notes were not imported.']);
  const rendered = JSON.stringify(summary) + problems.join(' ');
  assert.equal(/dry.?run|validat|gist|violation/i.test(rendered), false);
});

test('relative time uses the clock it is given', () => {
  const now = Date.parse('2026-03-10T15:00:00Z');
  assert.equal(W.ago('2026-03-10T13:00:00Z', now), '2 hours ago');
  assert.equal(W.ago('2026-03-09T15:00:00Z', now), 'yesterday');
});
