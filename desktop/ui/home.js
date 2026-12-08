(function (root) {
  'use strict';
  const W = () => root.PestoWords;

  function attach(ctx) {
    const $ = ctx.$;
    $('home-search').addEventListener('click', () => search().catch(ctx.fail));
    $('home-save').addEventListener('click', () => save().catch(ctx.fail));
    $('home-query').addEventListener('keydown', event => {
      if (event.key === 'Enter') search().catch(ctx.fail);
    });
    bindCreate('new-space-btn', 'new-space-form', 'new-space-name');
    bindCreate('sidebar-new-space', 'sidebar-new-space-form', 'sidebar-new-space-name');
    bindCreate('spaces-plus', 'spaces-plus-form', 'spaces-plus-name');

    async function memories(spaceId) {
      const rows = await ctx.api('GET', '/memories', { ...ctx.scope(spaceId), top_k: 20 });
      return Array.isArray(rows) ? rows : [];
    }

    async function render() {
      const host = ctx.state.profile ? ctx.state.profile.name : 'the host';
      $('home-host').textContent = `Connected to ${host}. Search everything, or open one space.`;
      syncCreate();
      const spaces = ctx.visible();
      const privateRows = await memories(null);
      const loaded = await Promise.all(spaces.map(async space => ({ space, rows: await memories(space.namespace_id) })));
      const spaceList = $('home-spaces');
      spaceList.replaceChildren();
      for (const item of loaded) {
        const count = W().countPhrase(item.rows.length, 'memory', 'memories', 20);
        spaceList.appendChild(row(item.space.name, count, () => ctx.go('space', item.space.namespace_id)));
      }
      spaceList.appendChild(row('Only you', W().countPhrase(privateRows.length, 'memory', 'memories', 20), () => ctx.go('space', null)));
      const recent = [];
      for (const row of privateRows) recent.push({ ...row, where: 'Only you', spaceId: null });
      for (const item of loaded) {
        for (const row of item.rows.slice(0, 3)) recent.push({ ...row, where: item.space.name, spaceId: item.space.namespace_id });
      }
      recent.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
      const recentList = $('home-recent');
      recentList.replaceChildren();
      if (!recent.length) recentList.appendChild(ctx.element('p', 'No memories yet.', 'muted'));
      for (const item of recent.slice(0, 6)) {
        const button = ctx.element('button', undefined, 'row-btn');
        button.type = 'button';
        const text = ctx.element('div');
        text.append(ctx.element('strong', item.text), ctx.element('div', `${item.where} · ${W().ago(item.created_at)}`, 'faint'));
        button.appendChild(text);
        button.addEventListener('click', () => ctx.go('space', item.spaceId));
        recentList.appendChild(button);
      }
    }

    function row(title, detail, open) {
      const button = ctx.element('button', undefined, 'row-btn');
      button.type = 'button';
      const text = ctx.element('div');
      text.append(ctx.element('strong', title), ctx.element('div', detail, 'faint'));
      button.append(text, ctx.element('span', 'Open', 'tag'));
      button.addEventListener('click', open);
      return button;
    }

    async function search() {
      const query = $('home-query').value.trim();
      if (!query) return ctx.message('Write something to search for.', true);
      const targets = [{ id: null, name: 'Only you' }, ...ctx.visible().map(space => ({ id: space.namespace_id, name: space.name }))];
      const found = [];
      const settled = await Promise.allSettled(targets.map(async target => {
        const body = { query, top_k: 5, rehearse: false, agent_id: ctx.actingAgent() };
        if (target.id) body.namespace_id = target.id;
        const explain = await ctx.api('POST', '/viz/search-explain', {}, body);
        const byId = new Map((explain.trace && explain.trace.candidates || []).map(candidate => [candidate.id, candidate]));
        for (const result of explain.results || []) found.push({ ...result, where: target.name, spaceId: target.id, sentence: W().matchSentence(byId.get(result.id)) });
      }));
      found.sort((a, b) => (b.final_score || 0) - (a.final_score || 0));
      const box = $('home-results');
      box.replaceChildren();
      if (!found.length) {
        box.appendChild(ctx.element('p', settled.some(item => item.status === 'rejected') ? 'Search could not reach every space.' : 'Nothing matched.', 'muted'));
        return;
      }
      const panel = ctx.element('section', undefined, 'panel');
      panel.appendChild(ctx.element('h2', `${found.length} matches`));
      for (const item of found.slice(0, 8)) {
        const block = ctx.element('div', undefined, 'memory');
        block.append(ctx.element('h3', item.text), ctx.element('p', item.sentence, 'why'), ctx.element('div', item.where, 'faint'));
        panel.appendChild(block);
      }
      box.appendChild(panel);
      ctx.message('');
    }

    async function save() {
      const body = root.PestoSend.memoryBody($('home-query').value, ctx.actingAgent(), '');
      await ctx.postMemory(body);
      $('home-query').value = '';
      ctx.message('Saved on the host. It is queued there and may take a moment to appear.');
      const idle = await ctx.settleQueuedWrite();
      if (idle !== false && ctx.state.page === 'home') ctx.message('');
    }

    function closeForms() {
      for (const id of ['new-space-name', 'sidebar-new-space-name', 'spaces-plus-name']) $(id).value = '';
      for (const id of ['new-space-form', 'sidebar-new-space-form', 'spaces-plus-form']) $(id).hidden = true;
    }

    function openCreate(formId, inputId) {
      if (!ctx.isAdmin()) {
        ctx.message('A key that can manage everything is needed to add a space.', true);
        return;
      }
      closeForms();
      $(formId).hidden = false;
      $(inputId).focus();
    }

    function bindCreate(buttonId, formId, inputId) {
      $(buttonId).addEventListener('click', () => openCreate(formId, inputId));
      $(formId).addEventListener('submit', event => {
        event.preventDefault();
        return create($(inputId).value).catch(ctx.fail);
      });
      $(inputId).addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        $(formId).hidden = true;
        $(inputId).value = '';
      });
    }

    function syncCreate() {
      const admin = !!ctx.isAdmin();
      $('new-space-btn').hidden = !admin;
      $('sidebar-new-space').hidden = !admin;
      $('spaces-plus').hidden = !admin;
      if (!admin) closeForms();
    }

    async function create(name) {
      const trimmed = String(name || '').trim();
      if (!trimmed) return;
      if (!ctx.isAdmin()) return ctx.message('A key that can manage everything is needed to add a space.', true);
      const created = await ctx.api('POST', '/namespaces', {}, {
        name: trimmed,
        read_policy: 'grant',
        write_policy: 'grant',
        agents: [ctx.actingAgent()],
      });
      closeForms();
      await ctx.refresh();
      ctx.go('space', created.namespace_id);
    }

    return { render, syncCreate };
  }

  root.PestoHome = { attach };
})(typeof window === 'undefined' ? globalThis : window);
