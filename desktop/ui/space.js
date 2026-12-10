(function (root) {
  'use strict';
  const W = () => root.PestoWords;

  function attach(ctx) {
    const $ = ctx.$;
    let folder = null;
    let importing = false;
    let mapReady = false;
    let explain = null;
    let graph = null;
    let viewing = 'list';
    let pendingUndoId = null;

    $('view-list').addEventListener('click', () => setView('list').catch(ctx.fail));
    $('view-map').addEventListener('click', () => setView('map').catch(ctx.fail));
    $('memory-save').addEventListener('click', () => save($('memory-text').value).catch(ctx.fail));
    $('memory-search').addEventListener('click', () => search().catch(ctx.fail));
    $('memory-clear').addEventListener('click', () => clearSearch().catch(ctx.fail));
    $('memory-query').addEventListener('keydown', event => { if (event.key === 'Enter') search().catch(ctx.fail); });
    $('remove-space').addEventListener('click', () => remove().catch(ctx.fail));
    $('wiki-folder-btn').addEventListener('click', () => chooseFolder().catch(ctx.fail));
    $('map-more').addEventListener('click', () => moreDetail().catch(ctx.fail));
    $('map-arrange').addEventListener('click', () => { if (mapReady) root.Playground.graph.relayout(); });
    $('map-spacing').addEventListener('input', () => {
      if (mapReady) root.Playground.graph.setSpacing(Number($('map-spacing').value) || 1);
    });

    function spaceName() {
      if (!ctx.state.spaceId) return 'Only you';
      const found = (ctx.state.namespaces || []).find(space => space.namespace_id === ctx.state.spaceId);
      return found ? found.name : 'Space';
    }

    async function open(id, resetView) {
      ctx.state.spaceId = id;
      if (resetView) {
        viewing = 'list';
        explain = null;
        $('memory-query').value = '';
        $('search-count').textContent = '';
      }
      $('space-kicker').textContent = id ? 'SPACE' : 'ONLY YOU';
      $('space-title').textContent = spaceName();
      $('memory-query').placeholder = id ? 'Search this space' : 'Search Only you';
      $('remove-space').hidden = !id || !ctx.isAdmin();
      $('import-notes').hidden = !id;
      $('save-note').hidden = true;
      await show();
    }

    async function show() {
      $('view-list').classList.toggle('active', viewing === 'list');
      $('view-map').classList.toggle('active', viewing === 'map');
      $('memory-results').hidden = viewing !== 'list';
      $('map-wrap').hidden = viewing !== 'map';
      if (viewing === 'map') await showMap();
      else await showList();
    }

    async function showList() {
      if (explain) return paintMatches(explain);
      const rows = await ctx.api('GET', '/memories', { ...ctx.scope(ctx.state.spaceId), top_k: 50 });
      const list = Array.isArray(rows) ? rows : [];
      $('space-count').textContent = `${W().countPhrase(list.length, 'memory', 'memories', 50)}.`;
      $('search-count').textContent = '';
      const box = $('memory-results');
      box.replaceChildren();
      if (!list.length) box.appendChild(ctx.element('p', 'This space has no memories yet.', 'muted'));
      for (const memory of list) box.appendChild(memoryRow(memory, ''));
      if (pendingUndoId != null) await paintListUndo(pendingUndoId);
    }

    async function paintListUndo(id) {
      let receipt = null;
      try {
        receipt = await ctx.api('GET', `/memories/${encodeURIComponent(id)}/receipt`);
      } catch (error) {
        if (!missingMemory(error)) throw error;
      }
      if (receipt && !receipt.deleted_at) {
        pendingUndoId = null;
        return;
      }
      const box = $('memory-results');
      const row = ctx.element('article', undefined, 'memory');
      const head = ctx.element('header');
      head.appendChild(ctx.element('h3', (receipt && receipt.text) || 'Deleted memory'));
      const undo = ctx.element('button', 'Undo delete', 'link');
      undo.type = 'button';
      undo.addEventListener('click', () => undeleteMemory(id).catch(ctx.fail));
      head.appendChild(undo);
      row.appendChild(head);
      if (box.firstChild) box.insertBefore(row, box.firstChild);
      else box.appendChild(row);
    }

    function memoryRow(memory, sentence) {
      const block = ctx.element('article', undefined, 'memory');
      const head = ctx.element('header');
      head.appendChild(ctx.element('h3', memory.text || ''));
      const remove = ctx.element('button', 'Delete', 'danger-link');
      remove.type = 'button';
      remove.addEventListener('click', () => deleteMemory(memory.id).catch(ctx.fail));
      head.appendChild(remove);
      block.appendChild(head);
      if (sentence) block.appendChild(ctx.element('p', sentence, 'why'));
      const when = W().ago(memory.created_at);
      if (when) block.appendChild(ctx.element('div', when, 'meta'));
      return block;
    }

    function paintMatches(payload) {
      const results = payload.results || [];
      const byId = new Map(((payload.trace && payload.trace.candidates) || []).map(candidate => [candidate.id, candidate]));
      $('search-count').textContent = results.length === 1 ? '1 match' : `${results.length} matches`;
      const box = $('memory-results');
      box.replaceChildren();
      if (!results.length) box.appendChild(ctx.element('p', 'Nothing matched.', 'muted'));
      for (const result of results) {
        box.appendChild(memoryRow(
          { id: result.id, text: result.text, created_at: result.created_at },
          W().matchSentence(byId.get(result.id)),
        ));
      }
    }

    async function search() {
      const query = $('memory-query').value.trim();
      if (!query) return ctx.message('Write something to search for.', true);
      const body = { query, top_k: 8, rehearse: true, agent_id: ctx.actingAgent() };
      if (ctx.state.spaceId) body.namespace_id = ctx.state.spaceId;
      explain = await ctx.api('POST', '/viz/search-explain', {}, body);
      if (viewing === 'list') paintMatches(explain);
      else if (mapReady) root.Playground.graph.showSearch(explain);
      ctx.message('');
    }

    async function clearSearch() {
      explain = null;
      $('memory-query').value = '';
      $('search-count').textContent = '';
      if (mapReady) root.Playground.graph.clearSearch();
      await show();
    }

    async function save(text) {
      const body = root.PestoSend.memoryBody(text, ctx.actingAgent(), ctx.state.spaceId || '');
      const spaceId = ctx.state.spaceId;
      await ctx.postMemory(body);
      $('memory-text').value = '';
      explain = null;
      $('memory-query').value = '';
      $('search-count').textContent = '';
      if (mapReady) root.Playground.graph.clearSearch();
      $('save-note').hidden = false;
      $('save-note').textContent = 'Saved on the host. It is queued there and may take a moment to appear.';
      ctx.message('Saved on the host. It is queued there and may take a moment to appear.');
      const idle = await ctx.settleQueuedWrite();
      if (idle !== false && ctx.state.page === 'space' && ctx.state.spaceId === spaceId) {
        $('save-note').hidden = true;
        ctx.message('');
      }
    }

    async function deleteMemory(id) {
      const ok = await ctx.ask('Delete this memory? You can undo it from this panel.', 'Delete');
      if (!ok) return;
      await ctx.api('DELETE', `/memories/${encodeURIComponent(id)}`, {
        reason: 'Deleted from the memory panel.',
      });
      ctx.message('Memory deleted. You can undo it here.');
      explain = null;
      pendingUndoId = id;
      await show();
      if (viewing === 'map') await inspect(id);
    }

    async function restoreMemory(id) {
      await ctx.api('POST', `/memories/${encodeURIComponent(id)}/restore`, {}, {
        reason: 'Restored from the memory panel.',
      });
      ctx.message('Memory restored.');
      await show();
      await inspect(id);
    }

    async function undeleteMemory(id) {
      pendingUndoId = null;
      await ctx.api('POST', `/memories/${encodeURIComponent(id)}/undelete`, {}, {
        reason: 'Undo delete from the memory panel.',
      });
      ctx.message('Delete undone.');
      await show();
      await inspect(id);
    }

    async function undoReplacement(newerId, olderId) {
      await ctx.api('POST', '/memories/supersede/undo', {}, {
        newer_id: newerId,
        older_id: olderId,
        reason: 'Reversed the replacement from the memory panel. The older note is active again. The newer note stays.',
      });
      ctx.message('Replacement undone. The older note is active again.');
      await show();
      await inspect(olderId);
    }

    async function remove() {
      const id = ctx.state.spaceId;
      if (!id) return;
      const ok = await ctx.ask(W().removeSpaceCopy(spaceName()), 'Remove space');
      if (!ok) return;
      await ctx.api('DELETE', `/namespaces/${id}`);
      ctx.state.page = 'home';
      ctx.state.spaceId = null;
      await ctx.refresh();
      ctx.go('home');
      ctx.message('Space removed. Its memories are back in Only you.');
    }

    function uploadArgs(operation, spaceId) {
      return {
        folder,
        operation,
        namespaceId: spaceId,
        agentId: ctx.actingAgent(),
        lenient: !!$('wiki-lenient').checked,
        dryRun: false,
      };
    }

    function paintLines(lines) {
      const box = $('wiki-skipped');
      box.replaceChildren();
      for (const line of lines) box.appendChild(ctx.element('p', line));
    }

    function blocksImport(report) {
      if (!report || typeof report !== 'object') return false;
      if (report.blocking === true) return true;
      if (report.blocking === false) return false;
      const problems = Array.isArray(report.violations) ? report.violations : [];
      return problems.some(item => item && item.severity === 'error');
    }

    async function chooseFolder() {
      if (importing) return;
      const path = await ctx.open({ directory: true, multiple: false, title: 'Choose a folder of notes' });
      if (typeof path !== 'string' || !path) return;
      folder = path;
      $('wiki-folder-label').textContent = path;
      await runImport();
    }

    async function runImport() {
      if (!folder) throw new Error('Choose a folder of notes first.');
      if (!ctx.state.spaceId) throw new Error('Open a space before importing notes.');
      if (importing) return;
      importing = true;
      const spaceId = ctx.state.spaceId;
      const button = $('wiki-folder-btn');
      const progress = $('wiki-progress');
      const stillHere = () => ctx.state.page === 'space' && ctx.state.spaceId === spaceId;
      button.disabled = true;
      progress.hidden = false;
      progress.textContent = 'Reading the folder…';
      $('wiki-summary').textContent = '';
      paintLines([]);
      try {
        const checked = await ctx.invoke('upload_wiki', uploadArgs('validate', spaceId));
        if (blocksImport(checked)) {
          if (!stillHere()) return;
          const lines = W().importProblems(checked);
          if (lines.length === 1 && lines[0] === 'These notes were not imported.') {
            $('wiki-summary').textContent = lines[0];
            paintLines([]);
          } else {
            $('wiki-summary').textContent = 'These notes were not imported.';
            paintLines(lines);
          }
          return;
        }
        progress.textContent = 'Importing notes…';
        const report = await ctx.invoke('upload_wiki', uploadArgs('import', spaceId));
        if (!stillHere()) return;
        const summary = W().importSummary(report || {});
        $('wiki-summary').textContent = summary.headline;
        paintLines(summary.skipped);
        explain = null;
        $('memory-query').value = '';
        $('search-count').textContent = '';
        if (mapReady && root.Playground && root.Playground.graph) root.Playground.graph.clearSearch();
        if (typeof ctx.settleQueuedWrite === 'function') await ctx.settleQueuedWrite();
        else await show();
      } finally {
        importing = false;
        button.disabled = false;
        progress.hidden = true;
      }
    }

    function ensureGraph() {
      if (mapReady) return true;
      const ready = typeof root.cytoscape === 'function' || typeof cytoscape === 'function';
      if (!root.Playground || !root.Playground.graph || !ready) return false;
      root.Playground.graph.init($('map-canvas'), id => inspect(id).catch(ctx.fail));
      mapReady = true;
      return true;
    }

    async function showMap() {
      if (!ensureGraph()) {
        $('map-empty').hidden = false;
        $('map-empty').textContent = 'The map could not start in this window.';
        return;
      }
      if (typeof requestAnimationFrame === 'function') {
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      }
      const query = ctx.scope(ctx.state.spaceId);
      delete query.top_k;
      graph = await ctx.api('GET', '/viz/graph', query);
      const nodes = graph.nodes || [];
      $('space-count').textContent = `${W().countPhrase(nodes.length, 'memory', 'memories')}.`;
      $('map-empty').hidden = nodes.length > 0;
      $('map-empty').textContent = 'This space has no memories yet.';
      try {
        root.Playground.graph.setGraph({ nodes, links: graph.links || [] });
        if (explain && nodes.length) root.Playground.graph.showSearch(explain);
        else root.Playground.graph.clearSearch();
      } catch (error) {
        if (nodes.length) throw error;
      }
    }

    async function setView(next) {
      viewing = next;
      await show();
    }

    function moreDetail() {
      if (!mapReady) return;
      const on = $('map-more').getAttribute('aria-pressed') !== 'true';
      $('map-more').setAttribute('aria-pressed', on ? 'true' : 'false');
      root.Playground.graph.setDetail(on);
      if (explain) root.Playground.graph.showSearch(explain);
    }

    function receiptLine(event) {
      const actor = event.actor_agent ? ` by ${event.actor_agent}` : '';
      const reason = event.reason ? `: ${event.reason}` : '';
      return `${event.type || 'change'}${actor}${reason}`;
    }

    function renderReceipt(box, receipt, id) {
      if (!receipt || receipt.id == null) return;
      box.appendChild(ctx.element('div', 'Receipt', 'kicker'));
      const who = [];
      if (receipt.agent_id) who.push(receipt.agent_id);
      if (receipt.api_key_label) who.push(`key ${receipt.api_key_label}`);
      const bits = [];
      if (who.length) bits.push(`Wrote by ${who.join(', ')}`);
      if (receipt.session_id) bits.push(`session ${receipt.session_id}`);
      if (receipt.source) bits.push(`source ${receipt.source}`);
      if (bits.length) box.appendChild(ctx.element('p', `${bits.join('. ')}.`, 'meta'));
      const events = Array.isArray(receipt.events) ? receipt.events : [];
      for (const event of events) {
        if (event.type === 'add' && !event.reason) continue;
        box.appendChild(ctx.element('p', receiptLine(event), 'why'));
      }
      if (receipt.archived_at && !receipt.deleted_at) {
        const restore = ctx.element('button', 'Restore', 'link');
        restore.type = 'button';
        restore.addEventListener('click', () => restoreMemory(id).catch(ctx.fail));
        box.appendChild(restore);
      }
      if (receipt.deleted_at && !receipt.purged) {
        const back = ctx.element('button', 'Undo delete', 'link');
        back.type = 'button';
        back.addEventListener('click', () => undeleteMemory(id).catch(ctx.fail));
        box.appendChild(back);
      }
      const replacedBy = Array.isArray(receipt.replaced_by) ? receipt.replaced_by : [];
      for (const newer of replacedBy) {
        const button = ctx.element('button', 'Undo replacement', 'link');
        button.type = 'button';
        button.addEventListener('click', () => undoReplacement(newer.id, id).catch(ctx.fail));
        box.appendChild(button);
      }
    }

    function missingMemory(error) {
      const message = String((error && error.message) || error || '');
      return /404|not found/i.test(message);
    }

    async function inspect(id) {
      const node = (graph && graph.nodes || []).find(item => item.id === id);
      let trace = null;
      try {
        trace = await ctx.api('GET', `/memories/${encodeURIComponent(id)}/trace`);
      } catch (error) {
        if (!missingMemory(error)) throw error;
      }
      let receipt = null;
      try {
        receipt = await ctx.api('GET', `/memories/${encodeURIComponent(id)}/receipt`);
      } catch (error) {
        if (!trace || !missingMemory(error)) throw error;
      }
      if (!trace && !(receipt && receipt.id != null)) {
        throw new Error('Memory not found.');
      }
      const shown = trace || {
        text: (receipt && receipt.text) || '',
        created_at: receipt && receipt.created_at,
        reference_frame: null,
        replaces: [],
        linked_memories: [],
        retrievals: [],
      };
      const box = $('map-inspector');
      box.replaceChildren();
      if (node && node.is_gist) box.appendChild(ctx.element('div', 'Summary. Related memories folded into a shorter note.', 'summary-pill'));
      box.appendChild(ctx.element('h2', shown.text || ''));
      const when = W().ago(shown.created_at);
      if (when) box.appendChild(ctx.element('p', when, 'meta'));
      const candidate = explain && (explain.trace.candidates || []).find(item => item.id === id);
      if (candidate) box.appendChild(ctx.element('p', W().matchSentence(candidate), 'why'));
      const phrases = W().aboutPhrases(shown.reference_frame);
      if (phrases.length) {
        const slots = ctx.element('div', undefined, 'slots');
        for (const phrase of phrases) {
          const row = ctx.element('div', undefined, 'slot');
          row.appendChild(ctx.element('span', phrase.label, 'slot-label'));
          row.appendChild(ctx.element('span', phrase.value, 'slot-value'));
          slots.appendChild(row);
        }
        box.appendChild(slots);
      }
      const replaces = Array.isArray(shown.replaces) ? shown.replaces : [];
      if (replaces.length) {
        box.appendChild(ctx.element('div', 'Replaces', 'kicker'));
        for (const older of replaces) {
          const button = ctx.element('button', older.text || '', 'row-btn');
          button.type = 'button';
          button.addEventListener('click', () => {
            inspect(older.id).catch(ctx.fail);
          });
          box.appendChild(button);
        }
      }
      const linked = Array.isArray(shown.linked_memories) ? shown.linked_memories : [];
      if (linked.length) {
        box.appendChild(ctx.element('div', 'Connected to', 'kicker'));
        for (const link of linked) {
          const button = ctx.element('button', link.text || '', 'row-btn');
          button.type = 'button';
          button.addEventListener('click', () => {
            if (mapReady) root.Playground.graph.focusNode(link.id);
            inspect(link.id).catch(ctx.fail);
          });
          box.appendChild(button);
        }
      }
      const retrievals = Array.isArray(shown.retrievals) ? shown.retrievals : [];
      if (retrievals[0] && retrievals[0].query_text) {
        box.appendChild(ctx.element('p', `Last found for “${retrievals[0].query_text}”.`, 'faint'));
      }
      renderReceipt(box, receipt, id);
      if (!(receipt && receipt.deleted_at)) {
        const remove = ctx.element('button', 'Delete', 'danger-link');
        remove.type = 'button';
        remove.addEventListener('click', () => deleteMemory(id).catch(ctx.fail));
        box.appendChild(remove);
      }
    }

    return {
      open,
      async sync() { if (ctx.state.page === 'space') await show(); },
    };
  }

  root.PestoSpace = { attach };
})(typeof window === 'undefined' ? globalThis : window);
