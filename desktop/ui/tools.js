(function (root) {
  'use strict';

  const ICONS = {
    'claude-code': 'C',
    'claude-desktop': 'D',
    cursor: 'U',
    codex: 'X',
  };

  function statusClass(status) {
    if (status === 'Connected') return 'tool-status connected';
    if (status === 'Not installed') return 'tool-status missing';
    return 'tool-status';
  }

  function detailsText(rows) {
    return (rows || []).map(row => `${row.name}: ${row.configPath || ''}`).join('\n');
  }

  function attach(ctx) {
    const $ = ctx.$;
    let rows = [];

    function paintList(listId, noteId, detailsId) {
      const list = $(listId);
      if (!list) return;
      list.replaceChildren();
      for (const row of rows) {
        const card = ctx.element('article', undefined, 'tool-card');
        card.appendChild(ctx.element('div', ICONS[row.id] || '•', 'tool-icon'));
        const copy = ctx.element('div');
        copy.append(ctx.element('h3', row.name), ctx.element('p', row.status, statusClass(row.status)));
        card.appendChild(copy);
        const button = ctx.element('button', row.connected ? 'Disconnect' : 'Connect', row.connected ? 'quiet' : 'primary');
        button.type = 'button';
        button.addEventListener('click', () => toggle(row).catch(ctx.fail));
        card.appendChild(button);
        list.appendChild(card);
      }
      if ($(detailsId)) $(detailsId).textContent = detailsText(rows);
      if ($(noteId) && !$(noteId).textContent) $(noteId).hidden = true;
    }

    function paint() {
      paintList('tools-list', 'tools-note', 'tools-details');
      paintList('first-tools-list', 'first-tools-note', 'first-tools-details');
    }

    function note(text) {
      for (const id of ['tools-note', 'first-tools-note']) {
        if (!$(id)) continue;
        $(id).textContent = text || '';
        $(id).hidden = !text;
      }
    }

    async function refresh() {
      rows = await ctx.invoke('list_ai_tools') || [];
      paint();
      return rows;
    }

    async function toggle(row) {
      note('');
      if (row.connected) {
        const result = await ctx.invoke('disconnect_ai_tool', { tool: row.id });
        await refresh();
        if (result && result.restart) note(result.restart);
        return result;
      }
      const result = await ctx.invoke('connect_ai_tool', { tool: row.id });
      await refresh();
      if (result && result.restart) note(result.restart);
      return result;
    }

    async function show() {
      note('');
      await refresh();
    }

    return { show, refresh, paint, toggle, detailsText };
  }

  root.PestoTools = { attach, detailsText, statusClass };
})(typeof window === 'undefined' ? globalThis : window);
