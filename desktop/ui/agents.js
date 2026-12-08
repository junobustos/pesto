(function (root) {
  'use strict';
  const W = () => root.PestoWords;

  function attach(ctx) {
    const $ = ctx.$;
    let editing = null;

    $('agent-form').addEventListener('submit', event => {
      event.preventDefault();
      create().catch(ctx.fail);
    });

    function grantsFor(agentId) {
      return ctx.visible().map(space => {
        const grant = (space.agents || []).find(item => item.agent_id === agentId);
        return { space, grant };
      }).filter(item => item.grant);
    }

    function render() {
      const admin = ctx.isAdmin();
      $('agent-form').hidden = !admin;
      const list = $('agent-list');
      list.replaceChildren();
      const you = ctx.element('article', undefined, 'agent');
      const youHead = ctx.element('header');
      youHead.append(ctx.element('h3', 'You'), ctx.element('span', ctx.state.keychainUnavailable ? 'Key active for this session' : 'Key saved here', 'tag live'));
      you.appendChild(youHead);
      you.appendChild(ctx.element('p', admin
        ? 'Private memory, plus every space. Can manage agents and keys.'
        : 'This key can use the spaces granted to it.', 'muted'));
      list.appendChild(you);
      const ids = (ctx.state.agents || []).filter(Boolean);
      if (!ids.length) list.appendChild(ctx.element('p', 'No agents yet. Create one to give an app its own key.', 'muted'));
      for (const id of ids) list.appendChild(agentCard(id, admin));
      const checks = $('agent-spaces');
      checks.replaceChildren();
      for (const space of ctx.visible()) {
        const label = ctx.element('label', undefined, 'check');
        const input = ctx.element('input');
        input.type = 'checkbox';
        input.value = space.namespace_id;
        label.append(input, document.createTextNode(` ${space.name}`));
        checks.appendChild(label);
      }
      if (!ctx.visible().length) checks.appendChild(ctx.element('p', 'No spaces yet.', 'muted'));
    }

    function agentCard(id, admin) {
      const card = ctx.element('article', undefined, 'agent');
      const active = (ctx.state.keys || []).filter(key => key.agent_id === id && !key.revoked_at);
      const head = ctx.element('header');
      head.append(ctx.element('h3', id), ctx.element('span', active.length ? 'Key active' : 'No active key', active.length ? 'tag live' : 'tag'));
      card.appendChild(head);
      const grants = grantsFor(id);
      card.appendChild(ctx.element('p', grants.length
        ? grants.map(item => `${item.space.name}. ${W().accessSentence(item.grant)}`).join(' ')
        : 'No spaces yet.', 'muted'));
      if (admin) {
        const actions = ctx.element('div', undefined, 'actions');
        const mint = ctx.element('button', 'New key', 'quiet');
        mint.type = 'button';
        mint.addEventListener('click', () => mintKey(id, id).catch(ctx.fail));
        const change = ctx.element('button', 'Change access', 'quiet');
        change.type = 'button';
        change.addEventListener('click', () => { editing = editing === id ? null : id; render(); });
        const remove = ctx.element('button', 'Remove agent', 'danger-link');
        remove.type = 'button';
        remove.addEventListener('click', () => removeAgent(id).catch(ctx.fail));
        const wipe = ctx.element('button', 'Delete private memories', 'danger-link');
        wipe.type = 'button';
        wipe.addEventListener('click', () => deletePrivate(id).catch(ctx.fail));
        actions.append(mint, change, remove, wipe);
        card.appendChild(actions);
        if (editing === id) card.appendChild(accessEditor(id, grants));
      }
      for (const key of (ctx.state.keys || []).filter(item => item.agent_id === id && !item.revoked_at)) {
        const row = ctx.element('div', undefined, 'actions');
        row.appendChild(ctx.element('span', key.label || 'Key', 'faint'));
        const revoke = ctx.element('button', 'Revoke', 'danger-link');
        revoke.type = 'button';
        revoke.addEventListener('click', () => revokeKey(key).catch(ctx.fail));
        row.appendChild(revoke);
        card.appendChild(row);
      }
      return card;
    }

    function accessEditor(agentId, grants) {
      const form = ctx.element('div');
      const known = new Map(grants.map(item => [item.space.namespace_id, item.grant]));
      for (const space of ctx.visible()) {
        const grant = known.get(space.namespace_id) || { can_read: false, can_write: false };
        const row = ctx.element('div');
        row.appendChild(ctx.element('strong', space.name));
        row.appendChild(flag(space.namespace_id, 'read', 'Can search', grant.can_read));
        row.appendChild(flag(space.namespace_id, 'write', 'Can add', grant.can_write));
        form.appendChild(row);
      }
      const save = ctx.element('button', 'Save access', 'primary');
      save.type = 'button';
      save.addEventListener('click', () => saveAccess(agentId, form).catch(ctx.fail));
      form.appendChild(save);
      return form;
    }

    function flag(spaceId, kind, label, checked) {
      const wrap = ctx.element('label', undefined, 'check');
      const input = ctx.element('input');
      input.type = 'checkbox';
      input.dataset.space = spaceId;
      input.dataset.kind = kind;
      input.checked = !!checked;
      wrap.append(input, document.createTextNode(` ${label}`));
      return wrap;
    }

    async function saveAccess(agentId, form) {
      const wanted = new Map();
      for (const input of form.querySelectorAll('input[type="checkbox"]')) {
        const current = wanted.get(input.dataset.space) || { can_read: false, can_write: false };
        if (input.dataset.kind === 'read') current.can_read = input.checked;
        if (input.dataset.kind === 'write') current.can_write = input.checked;
        wanted.set(input.dataset.space, current);
      }
      const jobs = [];
      for (const [spaceId, access] of wanted) {
        const space = ctx.visible().find(item => item.namespace_id === spaceId);
        const existing = space && (space.agents || []).find(item => item.agent_id === agentId);
        if (!access.can_read && !access.can_write) {
          if (existing) jobs.push(ctx.api('DELETE', `/namespaces/${spaceId}/agents/${encodeURIComponent(agentId)}`));
          continue;
        }
        if (!existing || existing.can_read !== access.can_read || existing.can_write !== access.can_write) {
          jobs.push(ctx.api('POST', `/namespaces/${spaceId}/agents`, {}, { agent_id: agentId, can_read: access.can_read, can_write: access.can_write }));
        }
      }
      await Promise.all(jobs);
      editing = null;
      ctx.message('Access saved.');
      await ctx.refresh();
    }

    async function mintKey(agentId, label) {
      const result = await ctx.api('POST', '/keys', {}, { label: label || '', agent_id: agentId, tenant_admin: false });
      if (!result || typeof result.api_key !== 'string') throw new Error('The host did not return a new key.');
      ctx.showKey(result.api_key);
      await ctx.refresh();
    }

    async function removeAgent(id) {
      const ok = await ctx.ask(W().removeAgentCopy(id), 'Remove agent');
      if (!ok) return;
      await ctx.api('DELETE', `/agents/${encodeURIComponent(id)}`, {});
      ctx.message('Agent removed. Memories stayed.');
      await ctx.refresh();
    }

    async function deletePrivate(id) {
      const ok = await ctx.ask(W().deletePrivateMemoriesCopy(id), 'Delete private memories');
      if (!ok) return;
      const result = await ctx.api('DELETE', `/agents/${encodeURIComponent(id)}`, { memories: 'delete' });
      ctx.message(W().privateMemoriesDeletedCopy(result && result.private_memories_deleted));
      await ctx.refresh();
    }

    async function revokeKey(key) {
      const ok = await ctx.ask(`Revoke the key “${key.label || 'this key'}”? It will stop working.`, 'Revoke');
      if (!ok) return;
      await ctx.api('DELETE', `/keys/${encodeURIComponent(key.id)}`);
      ctx.message('Key revoked.');
      await ctx.refresh();
    }

    async function create() {
      if (!ctx.isAdmin()) return;
      const name = $('agent-name').value.trim();
      if (!name) return;
      const canRead = $('agent-can-search').checked;
      const canWrite = $('agent-can-add').checked;
      const selected = [...$('agent-spaces').querySelectorAll('input:checked')].map(input => input.value);
      await mintKey(name, name);
      const results = await Promise.allSettled(selected.map(id => ctx.api('POST', `/namespaces/${id}/agents`, {}, {
        agent_id: name,
        can_read: canRead,
        can_write: canWrite,
      })));
      $('agent-name').value = '';
      if (results.some(result => result.status === 'rejected')) ctx.message('The key was created, but one space could not be granted.', true);
      await ctx.refresh();
    }

    return { render };
  }

  root.PestoAgents = { attach };
})(typeof window === 'undefined' ? globalThis : window);
