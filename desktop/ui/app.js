(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const H = window.PestoHelpers;
  const W = window.PestoWords;
  const secret = H.showOnce();
  const state = {
    profiles: [],
    profile: null,
    tenant: null,
    namespaces: [],
    keys: [],
    agents: [],
    page: '',
    spaceId: null,
    firstSpaceId: null,
    firstText: '',
    connected: false,
    hostOk: true,
    keychainUnavailable: false,
  };

  function message(text, error) {
    const box = $('app').hidden ? $('connect-message') : $('message');
    const other = box === $('message') ? $('connect-message') : $('message');
    other.hidden = true;
    box.textContent = text || '';
    box.hidden = !text;
    box.className = error ? 'message error' : 'message';
  }
  function errorText(error) { return typeof error === 'string' ? error : (error && error.message) || 'Request failed'; }
  function fail(error) { message(errorText(error), true); }
  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function invoke(command, args) {
    if (!window.__TAURI__ || !window.__TAURI__.core) return Promise.reject(new Error('Open Pesto from the desktop app to connect.'));
    return window.__TAURI__.core.invoke(command, args || {});
  }
  function api(method, path, query, jsonBody) {
    return invoke('api_request', { method, path, query: query || {}, jsonBody: jsonBody || null });
  }
  function postMemory(body) {
    return api('POST', '/memories', {}, body);
  }
  function actingAgent() { return (state.tenant && state.tenant.agent_id) || 'default'; }
  function isAdmin() { return H.isAdmin(state.tenant); }
  function visible() { return W.visibleSpaces(state.namespaces, state.tenant); }
  function scope(spaceId) {
    const query = { agent_id: actingAgent() };
    if (spaceId) query.namespace_id = spaceId;
    return query;
  }
  function onboarded() {
    try { return localStorage.getItem('pesto-onboarded') === '1'; }
    catch (_) { return false; }
  }
  function markOnboarded() {
    try { localStorage.setItem('pesto-onboarded', '1'); }
    catch (_) { /* a private window can still finish this visit */ }
  }
  async function copy(text) {
    try {
      await window.__TAURI__.clipboardManager.writeText(text);
      message('Copied.');
    } catch (error) { fail(error); }
  }
  function openDialog(options) { return window.__TAURI__.dialog.open(options); }
  function ask(copyText, acceptLabel) {
    return window.PestoAsk.ask($('confirm-dialog'), $('confirm-copy'), $('confirm-accept'), copyText, acceptLabel);
  }
  function showKey(value) {
    secret.set(value);
    $('new-key').value = value;
    $('key-dialog').showModal();
  }
  function kindFor(url) {
    const host = new URL(url).hostname.toLowerCase();
    if (host === 'localhost' || host === '127.0.0.1') return 'local';
    if (host.endsWith('.ts.net')) return 'tailnet';
    return 'other';
  }
  function hostLabel(url) {
    try { return new URL(url).hostname; }
    catch (_) { return 'Another computer'; }
  }
  function normalizeUrl(value) {
    let text = String(value || '').trim();
    if (!text) throw new Error('Paste the address of the host.');
    if (!/^https?:\/\//i.test(text)) text = `https://${text}`;
    const url = new URL(text);
    if (url.username || url.password) throw new Error('Leave the key out of the address.');
    return url.origin;
  }
  function showStep(name) {
    for (const step of ['connect', 'space', 'memory', 'search', 'tools']) $(`step-${step}`).hidden = step !== name;
    const order = ['connect', 'space', 'memory', 'search', 'tools'];
    const index = order.indexOf(name);
    $('steps').querySelectorAll('span').forEach((span, position) => span.classList.toggle('on', position <= index));
    document.querySelector('.connect-card').classList.toggle('wide', name === 'tools');
    $('first-run').hidden = false;
    $('app').hidden = true;
    if (name === 'tools') tools.refresh().catch(fail);
  }
  function showPage(name) {
    for (const page of ['home', 'space', 'dreaming', 'agents', 'tools', 'settings']) $(`page-${page}`).hidden = page !== name;
  }
  function paintNav() {
    $('host-name').textContent = state.profile ? state.profile.name : 'Host';
    $('host-state').textContent = !state.connected ? 'Not connected' : state.hostOk === false ? 'Not responding' : 'Working';
    $('host-dot').classList.toggle('down', state.connected && state.hostOk === false);
    $('nav-home').classList.toggle('active', state.page === 'home');
    $('nav-dreaming').classList.toggle('active', state.page === 'dreaming');
    $('nav-agents').classList.toggle('active', state.page === 'agents');
    $('nav-tools').classList.toggle('active', state.page === 'tools');
    $('nav-settings').classList.toggle('active', state.page === 'settings');
    const list = $('space-list');
    list.replaceChildren();
    for (const space of visible()) list.appendChild(spaceButton(space.name, space.namespace_id));
    list.appendChild(spaceButton('Only you', null));
    home.syncCreate();
  }
  function spaceButton(name, id) {
    const button = element('button', name, 'nav-btn space-btn');
    button.type = 'button';
    const current = state.page === 'space' && state.spaceId === id;
    if (current) button.classList.add('active');
    button.addEventListener('click', () => go('space', id));
    return button;
  }
  function go(page, spaceId) {
    message('');
    if (page === 'space') {
      const next = spaceId === undefined ? state.spaceId : spaceId;
      const reset = state.page !== 'space' || next !== state.spaceId;
      state.page = 'space';
      state.spaceId = next;
      showPage('space');
      paintNav();
      spacePage.open(next, reset).catch(fail);
      return;
    }
    state.page = page;
    showPage(page);
    paintNav();
    if (page === 'home') home.render().catch(fail);
    if (page === 'dreaming') dream.show().catch(fail);
    if (page === 'agents') agents.render();
    if (page === 'tools') tools.show().catch(fail);
    if (page === 'settings') settings.show().catch(fail);
  }
  function enter(page) {
    $('first-run').hidden = true;
    $('app').hidden = false;
    state.connected = true;
    modelPanel.sync();
    go(page, page === 'space' ? state.firstSpaceId : undefined);
    if (H.insecure(state.profile.base_url)) message('This connection uses unencrypted HTTP.');
    if (state.keychainUnavailable) message('This key is held in memory for this session only.', true);
    api('GET', '/health').then(health => {
      state.hostOk = !!(health && health.status === 'ok');
      paintNav();
    }).catch(() => { state.hostOk = false; paintNav(); });
  }
  async function refresh() {
    const [keys, namespaces, agents] = await Promise.all([
      api('GET', '/keys'),
      api('GET', '/namespaces'),
      isAdmin() ? api('GET', '/agents') : Promise.resolve({ agents: [state.tenant.agent_id] }),
    ]);
    state.keys = keys.keys || [];
    state.namespaces = namespaces.namespaces || [];
    state.agents = agents.agents || [];
    for (const key of state.keys) {
      if (key.agent_id && !state.agents.includes(key.agent_id)) state.agents.push(key.agent_id);
    }
    state.agents.sort();
    paintNav();
    if (state.page === 'home') await home.render();
    if (state.page === 'agents') agents.render();
    if (state.page === 'dreaming') await dream.show();
    if (state.page === 'space') await spacePage.sync();
    if (state.page === 'settings') await settings.show();
  }
  async function disconnect() {
    try { await invoke('disconnect'); } catch (_) { /* already disconnected */ }
    state.profile = null;
    state.tenant = null;
    state.connected = false;
    state.page = '';
    modelPanel.reset();
    secret.clear();
    $('new-key').value = '';
    if ($('key-dialog').open) $('key-dialog').close();
    showStep('connect');
  }

  async function saveAndConnect(base, name, kind, key, allowUnencrypted, certificate) {
    const existing = state.profiles.find(profile => profile.base_url === base);
    const saved = await invoke('save_profile', {
      input: {
        id: existing ? existing.id : null,
        name,
        base_url: base,
        kind,
        ca_cert_path: certificate || null,
        allow_unencrypted: !!allowUnencrypted,
      },
      apiKey: key || null,
    });
    state.profiles = await invoke('list_profiles');
    try {
      const result = await invoke('connect', { profileId: saved.profile.id, apiKey: null });
      await connected(result);
    } catch (error) {
      if (!existing) await invoke('delete_profile', { profileId: saved.profile.id }).catch(() => {});
      throw error;
    }
  }
  async function connected(result) {
    state.profile = result.profile;
    state.tenant = result.tenant;
    state.keychainUnavailable = !!result.keychain_unavailable;
    state.connected = true;
    await refresh();
    if (!onboarded() && isAdmin() && visible().length === 0) {
      showStep('space');
      return;
    }
    if (!onboarded()) {
      showStep('tools');
      return;
    }
    markOnboarded();
    enter('home');
  }
  async function connectHost({ local, url, key, allowUnencrypted, certificate }) {
    state.profiles = await invoke('list_profiles');
    if (local) {
      if (key) {
        const found = await invoke('probe_local_host');
        const base = (found && found.baseUrl) || 'http://127.0.0.1:18080';
        await saveAndConnect(base, 'This computer', 'local', key, false, certificate);
        message('');
        return;
      }
      await host.connectLocal();
      message('');
      return;
    }
    const base = normalizeUrl(url);
    const insecure = H.insecure(base);
    if (insecure && !allowUnencrypted) throw new Error('Confirm that this HTTP connection is unencrypted.');
    await saveAndConnect(base, hostLabel(base), kindFor(base), key, insecure && allowUnencrypted, certificate);
    message('');
  }

  const queuedWrites = window.PestoSettle.create();
  async function settleQueuedWrite() {
    return queuedWrites.afterWrite(
      async () => {
        const body = await api('GET', '/viz/pending', { agent_id: actingAgent() });
        return Number(body && body.pending) || 0;
      },
      () => window.PestoSettle.refreshOpenViews(state, {
        home: () => home.render(),
        space: () => spacePage.sync(),
      }),
    );
  }
  const ctx = {
    state, $, api, invoke, message, fail, element, copy, ask, showKey, postMemory,
    isAdmin, actingAgent, visible, scope, refresh, go, disconnect, connectHost,
    saveAndConnect, connected, errorText, settleQueuedWrite,
    open: openDialog,
  };
  const home = window.PestoHome.attach(ctx);
  const spacePage = window.PestoSpace.attach(ctx);
  const dream = window.PestoDream.attach(ctx);
  const agents = window.PestoAgents.attach(ctx);
  const tools = window.PestoTools.attach(ctx);
  const settings = window.PestoSettings.attach(ctx);
  window.PestoUninstall.attach(ctx);
  let host;
  const modelPanel = window.PestoModelPanel.init({
    state, invoke, open: openDialog, copy, message, errorText,
  });

  function setMode(other) {
    $('mode-local').classList.toggle('on', !other);
    $('mode-other').classList.toggle('on', other);
    $('mode-local').setAttribute('aria-pressed', other ? 'false' : 'true');
    $('mode-other').setAttribute('aria-pressed', other ? 'true' : 'false');
    $('connect-address-wrap').hidden = !other;
    host.setOther(other);
  }
  $('mode-local').addEventListener('click', () => setMode(false));
  $('mode-other').addEventListener('click', () => setMode(true));
  $('connect-url').addEventListener('input', () => {
    const value = $('connect-url').value.trim();
    let insecure = false;
    try { insecure = !!value && H.insecure(normalizeUrl(value)); } catch (_) { insecure = false; }
    $('connect-http-wrap').hidden = !insecure;
  });
  $('connect-go').addEventListener('click', () => {
    const other = $('mode-other').classList.contains('on');
    connectHost({
      local: !other,
      url: $('connect-url').value,
      key: $('connect-key').value.trim(),
      allowUnencrypted: $('connect-http').checked,
      certificate: $('connect-ca').value,
    }).then(() => { $('connect-key').value = ''; }).catch(fail);
  });
  $('connect-key').addEventListener('keydown', event => { if (event.key === 'Enter') $('connect-go').click(); });
  $('choose-connect-ca').addEventListener('click', () => openDialog({ multiple: false, directory: false, title: 'Choose a certificate' }).then(path => {
    if (typeof path === 'string') $('connect-ca').value = path;
  }).catch(fail));
  $('first-space-back').addEventListener('click', () => showStep('connect'));
  $('first-memory-back').addEventListener('click', () => showStep('space'));
  $('first-space-go').addEventListener('click', () => firstSpace().catch(fail));
  $('first-memory-go').addEventListener('click', () => firstMemory().catch(fail));
  $('first-search-go').addEventListener('click', () => firstSearch().catch(fail));
  $('first-done').addEventListener('click', () => showStep('tools'));
  $('first-tools-skip').addEventListener('click', () => { markOnboarded(); enter(state.firstSpaceId ? 'space' : 'home'); });
  $('first-tools-done').addEventListener('click', () => { markOnboarded(); enter(state.firstSpaceId ? 'space' : 'home'); });
  $('nav-home').addEventListener('click', () => go('home'));
  $('nav-dreaming').addEventListener('click', () => go('dreaming'));
  $('nav-agents').addEventListener('click', () => go('agents'));
  $('nav-tools').addEventListener('click', () => go('tools'));
  $('nav-settings').addEventListener('click', () => go('settings'));
  $('copy-new-key').addEventListener('click', () => { if (secret.get()) copy(secret.get()); });
  $('save-new-key').addEventListener('click', async () => {
    if (!secret.get()) return;
    try {
      const path = await window.__TAURI__.dialog.save({ title: 'Save key', defaultPath: 'pesto-key.txt' });
      if (typeof path === 'string') {
        await invoke('save_secret_file', { path, secret: secret.get() });
        message('Key saved.');
      }
    } catch (error) { fail(error); }
  });
  $('key-dialog').addEventListener('close', () => { secret.clear(); $('new-key').value = ''; });

  async function firstSpace() {
    const name = $('first-space-name').value.trim();
    if (!name) return message('Name the space.', true);
    const created = await api('POST', '/namespaces', {}, {
      name,
      read_policy: 'grant',
      write_policy: 'grant',
      agents: [actingAgent()],
    });
    state.firstSpaceId = created.namespace_id;
    await refresh();
    showStep('memory');
  }
  async function firstMemory() {
    const body = window.PestoSend.memoryBody($('first-memory-text').value, actingAgent(), state.firstSpaceId || '');
    await postMemory(body);
    state.firstText = body.content;
    $('first-search-query').value = body.content;
    showStep('search');
    message('Saved on the host. It is queued there and may take a moment to appear.');
    settleQueuedWrite().catch(fail);
  }
  async function firstSearch() {
    const query = $('first-search-query').value.trim();
    if (!query) return message('Write something to search for.', true);
    const body = { query, top_k: 5, rehearse: true, agent_id: actingAgent(), namespace_id: state.firstSpaceId };
    let explain = null;
    for (let attempt = 0; attempt < 8; attempt += 1) {
      explain = await api('POST', '/viz/search-explain', {}, body);
      if (explain && explain.results && explain.results.length) break;
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
    const box = $('first-search-result');
    box.replaceChildren();
    const results = (explain && explain.results) || [];
    const byId = new Map((((explain || {}).trace || {}).candidates || []).map(candidate => [candidate.id, candidate]));
    if (!results.length) {
      box.appendChild(element('p', 'The host has the memory. Search will find it once saving finishes.', 'muted'));
      return;
    }
    for (const result of results) {
      const block = element('article', undefined, 'memory');
      block.append(element('h3', result.text || ''), element('p', W.matchSentence(byId.get(result.id)), 'why'));
      box.appendChild(block);
    }
  }

  host = window.PestoHost.attach(ctx);
  window.__pestoHost = host;
  showStep('connect');
  host.boot().catch(fail);
})();
