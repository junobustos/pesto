(function (root) {
  'use strict';
  const W = () => root.PestoWords;

  function attach(ctx) {
    const $ = ctx.$;
    let timer = null;
    let current = null;

    $('dream-start').addEventListener('click', () => start().catch(ctx.fail));
    $('rebuild-notes').addEventListener('click', () => rebuild().catch(ctx.fail));
    $('dream-space').addEventListener('change', () => {
      current = null;
      loadHistory().catch(ctx.fail);
    });

    function fillSelect() {
      const select = $('dream-space');
      const currentValue = select.value;
      select.replaceChildren();
      const only = ctx.element('option', 'Only you');
      only.value = '';
      select.appendChild(only);
      for (const space of ctx.visible()) {
        const option = ctx.element('option', space.name);
        option.value = space.namespace_id;
        select.appendChild(option);
      }
      if (currentValue) select.value = currentValue;
      else if (ctx.state.spaceId) select.value = ctx.state.spaceId;
    }

    function paint(view) {
      $('dream-headline').textContent = view.headline;
      $('dream-detail').textContent = view.detail;
      $('dream-replaced').textContent = view.replaced || '';
      $('dream-kept').textContent = view.kept;
      $('dream-note').textContent = view.note;
      $('dream-set-aside').textContent = view.setAside;
      const summaries = $('dream-summaries');
      summaries.replaceChildren();
      if (!view.summaries.length) summaries.appendChild(ctx.element('p', 'No summaries from this dream.', 'muted'));
      for (const item of view.summaries) {
        const block = ctx.element('article', undefined, 'memory');
        block.appendChild(ctx.element('h3', item.text || 'Summary'));
        if (item.folded) block.appendChild(ctx.element('p', `Folded ${W().countPhrase(item.folded, 'memory', 'memories')}.`, 'faint'));
        summaries.appendChild(block);
      }
      const connections = $('dream-connections');
      connections.replaceChildren();
      connections.appendChild(ctx.element('p', view.added || 'No new connections this time.', 'muted'));
    }

    async function hydrate(view) {
      for (const item of view.summaries) {
        if (!item.gistId) continue;
        try {
          const trace = await ctx.api('GET', `/memories/${encodeURIComponent(item.gistId)}/trace`);
          if (trace && trace.text) item.text = trace.text;
        } catch (_) { /* the count still stands when the note cannot be read */ }
      }
      return view;
    }

    async function paintHistory(runs) {
      const history = $('dream-history');
      history.replaceChildren();
      const older = runs.slice(1);
      if (!older.length) return;
      const heading = ctx.element('h2', 'Earlier dreams');
      history.appendChild(heading);
      for (const run of older) {
        const view = await hydrate(W().dreamView(run, { latest: false }));
        const card = ctx.element('section', undefined, 'panel');
        card.append(ctx.element('h3', view.headline), ctx.element('p', view.detail, 'muted'));
        if (view.replaced) card.appendChild(ctx.element('p', view.replaced, 'muted'));
        if (view.setAside) card.appendChild(ctx.element('p', view.setAside, 'muted'));
        if (view.kept) card.appendChild(ctx.element('p', view.kept, 'muted'));
        if (view.note) card.appendChild(ctx.element('p', view.note, 'muted'));
        for (const item of view.summaries) {
          const block = ctx.element('article', undefined, 'memory');
          block.appendChild(ctx.element('h3', item.text || 'Summary'));
          if (item.folded) block.appendChild(ctx.element('p', `Folded ${W().countPhrase(item.folded, 'memory', 'memories')}.`, 'faint'));
          card.appendChild(block);
        }
        if (view.added) card.appendChild(ctx.element('p', view.added, 'muted'));
        history.appendChild(card);
      }
    }

    async function loadHistory() {
      const spaceId = $('dream-space').value;
      const query = { limit: 20 };
      if (spaceId) query.namespace_id = spaceId;
      else query.agent_id = ctx.actingAgent();
      const data = await ctx.api('GET', '/dream/runs', query);
      let runs = Array.isArray(data && data.runs) ? data.runs : [];
      if (current && current.run_id && !runs.some(run => run.run_id === current.run_id)) {
        runs = [current, ...runs];
      }
      if (!runs.length) {
        paint(W().dreamView(null));
        $('dream-history').replaceChildren();
        return;
      }
      if (W().dreamSettled(runs[0] && runs[0].status)) ctx.message('');
      const latest = await hydrate(W().dreamView(runs[0], { latest: true }));
      paint(latest);
      await paintHistory(runs);
    }

    async function poll(runId) {
      const run = await ctx.api('GET', `/dream/runs/${encodeURIComponent(runId)}`);
      current = { ...run, run_id: (run && run.run_id) || runId };
      if (timer) clearTimeout(timer);
      timer = null;
      if (!W().dreamSettled(run && run.status)) {
        const view = await hydrate(W().dreamView(run));
        paint(view);
        timer = setTimeout(() => poll(runId).catch(ctx.fail), 2000);
        return;
      }
      await loadHistory();
    }

    async function rebuild() {
      if (!ctx.isAdmin()) return ctx.message('Dreaming needs a key that can manage everything.', true);
      const spaceId = $('dream-space').value;
      let after = 0;
      let total = 0;
      $('rebuild-status').textContent = 'Reading notes again. Nothing is deleted.';
      for (;;) {
        const body = { agent_id: ctx.actingAgent(), after_id: after, limit: 25 };
        if (spaceId) body.namespace_id = spaceId;
        const result = await ctx.api('POST', '/memories/rederive', {}, body);
        total += Number(result && result.processed) || 0;
        $('rebuild-status').textContent = total
          ? `Refreshed ${W().countPhrase(total, 'note', 'notes')}. They stay saved.`
          : 'No notes needed a refresh.';
        if (!result || result.done) break;
        after = Number(result.next_after_id) || after;
        if (after <= 0) break;
      }
    }

    async function start() {
      if (!ctx.isAdmin()) return ctx.message('Dreaming needs a key that can manage everything.', true);
      if (timer) clearTimeout(timer);
      const body = { agent_id: ctx.actingAgent() };
      const spaceId = $('dream-space').value;
      if (spaceId) body.namespace_id = spaceId;
      const selected = spaceId ? (ctx.visible().find(space => space.namespace_id === spaceId) || {}).name : 'Only you';
      $('dream-title').textContent = selected || 'Dreaming';
      const result = await ctx.api('POST', '/dream', {}, body);
      if (!result || !result.run_id) throw new Error('The host did not start a dream.');
      ctx.message('Dream started.');
      await poll(result.run_id);
    }

    async function show() {
      fillSelect();
      const allowed = ctx.isAdmin();
      $('dream-start').hidden = !allowed;
      $('rebuild-notes').hidden = !allowed;
      $('dream-admin').hidden = allowed;
      const spaceId = $('dream-space').value;
      const selected = spaceId ? (ctx.visible().find(space => space.namespace_id === spaceId) || {}).name : 'Only you';
      $('dream-title').textContent = selected || 'Dreaming';
      await loadHistory();
    }

    return { show, sync: show };
  }

  root.PestoDream = { attach };
})(typeof window === 'undefined' ? globalThis : window);
