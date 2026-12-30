(function (root) {
  'use strict';

  const MARKS = {
    'claude-code': 'marks/claude-code.svg',
    'claude-desktop': 'marks/claude-desktop.svg',
    cursor: 'marks/cursor.svg',
    codex: 'marks/codex.svg',
  };

  const DOWNLOADS = {
    'claude-code': 'https://code.claude.com/docs/en/setup',
    'claude-desktop': 'https://claude.ai/download',
    cursor: 'https://cursor.com/download',
    codex: 'https://developers.openai.com/codex/cli',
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

    function markFor(row) {
      const wrap = ctx.element('div', undefined, 'tool-icon');
      const img = document.createElement('img');
      img.src = MARKS[row.id] || '';
      img.alt = '';
      wrap.appendChild(img);
      return wrap;
    }

    function actionFor(row) {
      if (row.status === 'Not installed') {
        const link = ctx.element('a', `Get ${row.name}`, 'link tool-get');
        link.href = DOWNLOADS[row.id] || '#';
        link.addEventListener('click', event => {
          if (event && event.preventDefault) event.preventDefault();
          ctx.invoke('open_tool_page', { tool: row.id }).catch(ctx.fail);
        });
        return link;
      }
      const button = ctx.element('button', row.connected ? 'Disconnect' : 'Connect', row.connected ? 'quiet' : 'primary');
      button.type = 'button';
      button.addEventListener('click', () => toggle(row).catch(ctx.fail));
      return button;
    }

    function paintList(listId, noteId, detailsId) {
      const list = $(listId);
      if (!list) return;
      list.replaceChildren();
      for (const row of rows) {
        const card = ctx.element('article', undefined, row.status === 'Not installed' ? 'tool-card missing' : 'tool-card');
        card.appendChild(markFor(row));
        const copy = ctx.element('div');
        copy.append(ctx.element('h3', row.name), ctx.element('p', row.status, statusClass(row.status)));
        card.appendChild(copy);
        card.appendChild(actionFor(row));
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
