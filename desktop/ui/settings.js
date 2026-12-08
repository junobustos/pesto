(function (root) {
  'use strict';
  const W = () => root.PestoWords;
  const H = () => root.PestoHelpers;

  function attach(ctx) {
    const $ = ctx.$;
    let other = false;

    $('check-health').addEventListener('click', () => refresh().catch(ctx.fail));
    $('disconnect-btn').addEventListener('click', () => ctx.disconnect().catch(ctx.fail));
    $('copy-address').addEventListener('click', () => ctx.copy($('mcp-address').textContent));
    $('settings-mode-local').addEventListener('click', () => setOther(false));
    $('settings-mode-other').addEventListener('click', () => setOther(true));
    $('settings-connect').addEventListener('click', () => connect().catch(ctx.fail));
    $('choose-ca').addEventListener('click', () => choose('profile-ca').catch(ctx.fail));
    $('snippet-kind').addEventListener('change', updateSnippet);
    $('copy-snippet').addEventListener('click', () => ctx.copy($('snippet').textContent));
    $('forget-key-btn').addEventListener('click', () => forget().catch(ctx.fail));
    $('delete-profile-btn').addEventListener('click', () => removeProfile().catch(ctx.fail));
    $('settings-url').addEventListener('input', () => {
      const url = $('settings-url').value.trim();
      $('allow-http').parentElement.hidden = !url || !H().insecure(url.startsWith('http') ? url : `https://${url}`);
    });

    function setOther(value) {
      other = value;
      $('settings-mode-local').classList.toggle('on', !value);
      $('settings-mode-other').classList.toggle('on', value);
      $('settings-address-wrap').hidden = !value;
    }

    function updateSnippet() {
      const profile = ctx.state.profile;
      $('snippet').textContent = H().snippets(
        $('snippet-kind').value,
        profile && profile.base_url,
        null,
        ctx.state.tenant && ctx.state.tenant.tenant_id,
      );
    }

    function paintHealth(health, status) {
      const list = $('health-list');
      list.replaceChildren();
      for (const line of W().healthLines(health, status)) {
        const row = ctx.element('div', undefined, 'health-row');
        row.append(ctx.element('span', line.label), ctx.element('strong', line.value));
        list.appendChild(row);
      }
    }

    async function refresh() {
      const healthResult = await Promise.allSettled([
        ctx.api('GET', '/health'),
        ctx.isAdmin() ? ctx.api('GET', '/status') : Promise.reject(new Error('limited')),
      ]);
      const health = healthResult[0].status === 'fulfilled' ? healthResult[0].value : { error: true };
      const status = healthResult[1].status === 'fulfilled' ? healthResult[1].value : { error: true };
      paintHealth(health, status);
      ctx.state.hostOk = !!(health && health.status === 'ok');
      $('host-dot').classList.toggle('down', !ctx.state.hostOk);
      $('host-state').textContent = ctx.state.hostOk ? 'Working' : 'Not responding';
    }

    async function show() {
      const profile = ctx.state.profile;
      $('settings-title').textContent = profile ? profile.name : 'Host';
      $('mcp-address').textContent = W().mcpAddress(profile && profile.base_url);
      updateSnippet();
      if (window.__pestoHost) await window.__pestoHost.refresh().catch(() => {});
      await refresh();
    }

    async function choose(id) {
      const path = await ctx.open({ multiple: false, directory: false, title: 'Choose a certificate' });
      if (typeof path === 'string') $(id).value = path;
    }

    async function connect() {
      const key = $('settings-key').value.trim();
      $('settings-key').value = '';
      await ctx.connectHost({
        local: !other,
        url: $('settings-url').value,
        key,
        allowUnencrypted: $('allow-http').checked,
        certificate: $('profile-ca').value,
      });
    }

    async function forget() {
      if (!ctx.state.profile) return;
      const ok = await ctx.ask('Forget the saved key for this host?', 'Forget key');
      if (!ok) return;
      await ctx.invoke('forget_key', { profileId: ctx.state.profile.id });
      await ctx.disconnect();
      ctx.message('Key forgotten.');
    }

    async function removeProfile() {
      if (!ctx.state.profile) return;
      const ok = await ctx.ask('Delete this host from the app? The memories stay on the computer that stores them.', 'Delete this host');
      if (!ok) return;
      await ctx.invoke('delete_profile', { profileId: ctx.state.profile.id });
      await ctx.disconnect();
      ctx.message('Host deleted from this app.');
    }

    return { show, sync: show, choose };
  }

  root.PestoSettings = { attach };
})(typeof window === 'undefined' ? globalThis : window);
