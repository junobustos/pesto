(function (root) {
  'use strict';

  function scrub(text) {
    return String(text || '')
      .split('\n')
      .filter(line => !/lk_|api key|docker compose|\bsudo\b|\bapt(-get)?\b/i.test(line))
      .join('\n')
      .trim();
  }

  function viewModel(probe, options) {
    const state = (probe && probe.state) || 'absent';
    const keyFailed = !!(options && options.keyFailed);
    if (state === 'checking') {
      return {
        sentence: scrub((probe && probe.sentence) || 'Looking for a host on this computer.'),
        showConnect: false,
        showInstall: false,
        showFresh: false,
        showKey: false,
        primary: 'install',
      };
    }
    const showConnect = state === 'running' || state === 'stopped';
    const showInstall = !showConnect;
    return {
      sentence: scrub((probe && probe.sentence) || 'Pesto is not set up on this computer.')
        || 'Pesto is not set up on this computer.',
      showConnect,
      showInstall,
      showFresh: !!(probe && probe.canReset),
      showKey: keyFailed,
      primary: showConnect ? 'connect' : 'install',
    };
  }

  function statusLine(snapshot) {
    let sentence = scrub(snapshot && snapshot.sentence) || 'Setting up Pesto on this computer.';
    const elapsed = Number(snapshot && snapshot.elapsed_seconds) || 0;
    if (elapsed >= 60) {
      const minutes = Math.floor(elapsed / 60);
      sentence = `${sentence} ${minutes} ${minutes === 1 ? 'minute' : 'minutes'} so far.`;
    }
    return sentence;
  }

  function absentProbe() {
    return {
      state: 'absent',
      sentence: 'Pesto is not set up on this computer.',
      canConnect: false,
      canInstall: true,
      canReset: false,
      baseUrl: null,
    };
  }

  function keyProblem(error) {
    const text = String((error && error.message) || error || '').toLowerCase();
    return text.includes('401') || text.includes('rejected') || text.includes('api key') || text.includes('saved key') || text.includes('does not have a key');
  }

  function attach(ctx) {
    const $ = ctx.$;
    let current = {
      state: 'checking',
      sentence: 'Looking for a host on this computer.',
      canConnect: false,
      canInstall: false,
      canReset: false,
      baseUrl: null,
    };
    let keyFailed = false;
    let other = false;
    let busy = false;

    function paint() {
      const view = viewModel(current, { keyFailed });
      if ($('local-status')) {
        $('local-status').textContent = view.sentence;
        $('local-status').hidden = other;
      }
      if ($('local-actions')) $('local-actions').hidden = other;
      if ($('local-connect')) $('local-connect').hidden = other || !view.showConnect;
      if ($('install-host')) $('install-host').hidden = other || !view.showInstall;
      if ($('start-fresh')) $('start-fresh').hidden = other || !view.showFresh;
      if ($('connect-key-wrap')) $('connect-key-wrap').hidden = other ? false : !view.showKey;
      if ($('connect-go')) $('connect-go').hidden = !other;
      if ($('connect-other-actions')) $('connect-other-actions').hidden = !other;
      paintSettings();
    }

    function paintSettings() {
      if ($('settings-local-status')) {
        $('settings-local-status').textContent = current.sentence || '';
        $('settings-local-status').hidden = !current.sentence;
      }
      if ($('settings-install-host')) $('settings-install-host').hidden = !viewModel(current).showInstall;
      if ($('settings-start-fresh')) $('settings-start-fresh').hidden = !current.canReset;
    }

    function setBusy(value) {
      busy = value;
      for (const id of ['install-host', 'local-connect', 'start-fresh', 'settings-install-host', 'settings-start-fresh']) {
        if ($(id)) $(id).disabled = value;
      }
    }

    function setStatus(text) {
      const clean = scrub(text);
      if ($('install-status')) $('install-status').textContent = clean;
      ctx.message(clean);
    }

    async function probe() {
      try {
        const found = await ctx.invoke('probe_local_host');
        current = found && found.state ? found : absentProbe();
      } catch (_) {
        current = absentProbe();
      }
      return current;
    }

    async function refresh() {
      await probe();
      keyFailed = false;
      paint();
      return current;
    }

    function setOther(value) {
      other = !!value;
      paint();
      if (!other) refresh().catch(ctx.fail);
    }

    async function poll() {
      const timer = setInterval(() => {
        ctx.invoke('host_install_progress').then(snapshot => {
          if (snapshot && snapshot.sentence) setStatus(statusLine(snapshot));
        }).catch(() => {});
      }, 1000);
      return () => clearInterval(timer);
    }

    async function connectProfile(profileId) {
      try {
        await ctx.invoke('use_installed_host_key', { profileId, replace: false });
        const result = await ctx.invoke('connect', { profileId, apiKey: null });
        await ctx.connected(result);
        return;
      } catch (error) {
        if (!keyProblem(error)) throw error;
      }
      try {
        await ctx.invoke('use_installed_host_key', { profileId, replace: true });
        const result = await ctx.invoke('connect', { profileId, apiKey: null });
        await ctx.connected(result);
      } catch (error) {
        keyFailed = true;
        paint();
        const text = String((error && error.message) || error || '');
        if (/does not have a key/i.test(text)) {
          throw new Error('This app does not have a key for this host.');
        }
        throw new Error('The saved key does not work for this host.');
      }
    }

    async function connectLocal() {
      if (busy) return;
      if (!current || current.state === 'absent' || current.state === 'docker_missing' || current.state === 'docker_stopped') {
        await refresh();
      }
      if (!current.canConnect) {
        paint();
        throw new Error(current.sentence || 'Pesto is not set up on this computer.');
      }
      if ($('connect-key')) {
        const typed = $('connect-key').value.trim();
        $('connect-key').value = '';
        if (typed) {
          await ctx.saveAndConnect(current.baseUrl, 'This computer', 'local', typed, false, $('connect-ca') ? $('connect-ca').value : '');
          return;
        }
      }
      if (current.state === 'stopped') {
        setBusy(true);
        const stop = await poll();
        try {
          setStatus('Starting the host.');
          const started = await ctx.invoke('start_local_host');
          if (started === 'http://127.0.0.1:18080' || started === 'http://127.0.0.1:8080') {
            current.baseUrl = started;
          }
        } finally {
          stop();
          setBusy(false);
        }
      }
      ctx.state.profiles = await ctx.invoke('list_profiles') || ctx.state.profiles;
      let profile = (ctx.state.profiles || []).find(item => item.base_url === current.baseUrl);
      if (!profile) {
        const saved = await ctx.invoke('save_profile', {
          input: {
            id: null,
            name: 'This computer',
            base_url: current.baseUrl,
            kind: 'local',
            ca_cert_path: ($('connect-ca') && $('connect-ca').value) || null,
            allow_unencrypted: false,
          },
          apiKey: null,
        });
        profile = saved.profile;
        ctx.state.profiles = await ctx.invoke('list_profiles');
      }
      await connectProfile(profile.id);
    }

    async function install(docker) {
      if (busy) return;
      await refresh();
      if (docker && (current.state === 'docker_missing' || current.state === 'docker_stopped')) {
        paint();
        throw new Error(current.sentence || 'Docker is not running. Start Docker, then try again.');
      }
      if (!docker && !current.canInstall) {
        if (current.canConnect) return connectLocal();
        throw new Error(current.sentence || 'Pesto is not set up on this computer.');
      }
      setBusy(true);
      const stop = await poll();
      try {
        setStatus(docker
          ? 'Installing the host. The first build can take several minutes.'
          : 'Setting up Pesto on this computer.');
        const done = await ctx.invoke(docker ? 'install_docker_host' : 'install_host');
        if (done && JSON.stringify(done).includes('lk_')) {
          throw new Error('The host did not install. Try again.');
        }
        if ($('connect-key')) $('connect-key').value = '';
        const result = await ctx.invoke('connect', { profileId: done.profileId, apiKey: null });
        await ctx.connected(result);
      } finally {
        stop();
        setBusy(false);
      }
    }

    async function startFresh() {
      const ok = await ctx.ask(
        "This deletes the memories on this computer's host. It cannot be undone.",
        'Delete and start fresh',
      );
      if (!ok) return { confirmed: false };
      if (busy) return { confirmed: true };
      setBusy(true);
      const stop = await poll();
      try {
        setStatus('Removing the host on this computer.');
        const done = await ctx.invoke('reset_local_host', { confirmed: true });
        if (done && JSON.stringify(done).includes('lk_')) {
          throw new Error('The host did not install. Try again.');
        }
        if ($('connect-key')) $('connect-key').value = '';
        const result = await ctx.invoke('connect', { profileId: done.profileId, apiKey: null });
        await ctx.connected(result);
        return { confirmed: true };
      } finally {
        stop();
        setBusy(false);
      }
    }

    async function boot() {
      try {
        ctx.state.profiles = await ctx.invoke('list_profiles') || [];
      } catch (error) {
        ctx.fail(error);
        paint();
        return;
      }
      await refresh();
      const saved = (ctx.state.profiles || []).find(profile =>
        profile.kind === 'local' && current.baseUrl && profile.base_url === current.baseUrl);
      if (saved && current.state === 'running') {
        try {
          await connectProfile(saved.id);
        } catch (error) {
          keyFailed = true;
          paint();
          ctx.fail(error);
        }
      }
    }

    function applyProbe(probe) {
      current = probe && probe.state ? probe : absentProbe();
      keyFailed = false;
      paint();
      return viewModel(current);
    }

    if ($('local-connect')) $('local-connect').addEventListener('click', () => connectLocal().catch(ctx.fail));
    if ($('install-host')) $('install-host').addEventListener('click', () => install(false).catch(ctx.fail));
    if ($('start-fresh')) $('start-fresh').addEventListener('click', () => startFresh().catch(ctx.fail));
    if ($('settings-install-host')) $('settings-install-host').addEventListener('click', () => install(false).catch(ctx.fail));
    if ($('settings-install-docker')) $('settings-install-docker').addEventListener('click', () => install(true).catch(ctx.fail));
    if ($('settings-start-fresh')) $('settings-start-fresh').addEventListener('click', () => startFresh().catch(ctx.fail));
    paint();

    return { boot, refresh, setOther, connectLocal, install, startFresh, applyProbe, paintSettings, viewModel, statusLine };
  }

  root.PestoHost = { attach, viewModel, statusLine, scrub };
})(typeof window === 'undefined' ? globalThis : window);
