(function (root) {
  'use strict';
  function init({ state, invoke, open, copy, message, errorText }) {
    const $ = id => document.getElementById(id);
    let timer = null;
    async function run(request, output = 'model-output') {
      const tracked = !['status', 'env'].includes(request.action);
      let active = true;
      $('model-progress').textContent = `Working: ${request.action}…`;
      async function poll() {
        try {
          const progress = await invoke('local_model_progress');
          if (!active || !progress.active || !progress.method) return;
          $('model-progress').textContent = `${progress.method} · ${progress.elapsed_seconds}s`;
          $(output).textContent = progress.output;
        } catch (_) {}
      }
      const progressTimer = tracked ? setInterval(poll, 400) : null;
      try {
        const result = await invoke('local_model_command', { request });
        $(output).textContent = result;
        return result;
      } catch (error) {
        $(output).textContent = errorText(error);
        message(errorText(error), true);
        return null;
      } finally {
        active = false;
        if (progressTimer) clearInterval(progressTimer);
        $('model-progress').textContent = '';
      }
    }
    async function status() {
      if (!root.mayManageLocalModel(state.profile)) return;
      try { $('model-status-output').textContent = await invoke('local_model_command', { request: { action: 'status' } }); }
      catch (_) { $('model-status-output').textContent = 'Model server is stopped.'; }
      if (root.mayManageLocalModel(state.profile)) timer = setTimeout(status, 10000);
    }
    function sync() {
      const allowed = root.mayManageLocalModel(state.profile);
      $('model-tab').hidden = !allowed;
      if (timer) clearTimeout(timer);
      if (allowed) status();
    }
    function reset() {
      if (timer) clearTimeout(timer); timer = null;
      $('model-tab').hidden = true;
      for (const id of ['model-output', 'model-env-output', 'model-progress', 'model-status-output']) $(id).textContent = '';
      $('model-url').value = ''; $('model-sha').value = '';
    }
    $('model-choose').addEventListener('click', async () => { try { const path = await open({ multiple: false, directory: false, title: 'Choose a GGUF model' }); if (typeof path === 'string') $('model-path').value = path; } catch (error) { message(errorText(error), true); } });
    $('model-install').addEventListener('click', () => run({ action: 'install', method: $('model-method').value }));
    $('model-fetch').addEventListener('click', () => run({ action: 'fetch-model', url: $('model-url').value.trim(), sha256: $('model-sha').value.trim() || null }));
    $('model-start').addEventListener('click', () => run({ action: 'serve', path: $('model-path').value, alias: $('model-alias').value.trim() || null, port: Number($('model-port').value), ctx: Number($('model-ctx').value), threads: Number($('model-threads').value) || null }));
    $('model-stop').addEventListener('click', () => run({ action: 'stop' }));
    $('model-status').addEventListener('click', () => run({ action: 'status' }));
    $('model-env').addEventListener('click', () => run({ action: 'env', docker: $('model-docker').checked }, 'model-env-output'));
    $('model-copy').addEventListener('click', () => copy($('model-env-output').textContent));
    return { sync, reset };
  }
  root.PestoModelPanel = { init };
})(typeof window === 'undefined' ? globalThis : window);
