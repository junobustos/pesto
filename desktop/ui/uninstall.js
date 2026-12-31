(function (root) {
  'use strict';

  function scrub(text) {
    return String(text || '')
      .split('\n')
      .filter(line => !/lk_|api key|docker|\bwsl\b|docker compose|\bsudo\b|\bapt(-get)?\b/i.test(line))
      .join('\n')
      .trim();
  }

  function plainSentence(text, fallback) {
    const clean = scrub(text);
    return clean || fallback;
  }

  function progressFor(sentence) {
    const lower = String(sentence || '').toLowerCase();
    if (lower.includes('removed')) return 100;
    if (lower.includes('removing')) return 70;
    if (lower.includes('getting things ready')) return 25;
    return 10;
  }

  function attach(ctx) {
    const $ = ctx.$;
    let busy = false;

    function setStatus(text) {
      const clean = plainSentence(text, 'Getting things ready');
      if ($('uninstall-status')) $('uninstall-status').textContent = clean;
      if ($('uninstall-progress-wrap')) $('uninstall-progress-wrap').hidden = false;
      if ($('uninstall-progress-bar')) {
        const value = progressFor(clean);
        $('uninstall-progress-bar').style.width = `${value}%`;
        $('uninstall-progress-bar').setAttribute('aria-valuenow', String(value));
      }
      if ($('uninstall-details-toggle')) $('uninstall-details-toggle').hidden = false;
    }

    async function showDetails() {
      const box = $('uninstall-details');
      if (!box) return;
      if (!box.hidden) {
        box.hidden = true;
        if ($('uninstall-details-toggle')) $('uninstall-details-toggle').textContent = 'Show details';
        return;
      }
      try {
        const details = await ctx.invoke('setup_details');
        box.textContent = String(details || 'No details yet.');
      } catch (_) {
        box.textContent = 'No details yet.';
      }
      box.hidden = false;
      if ($('uninstall-details-toggle')) $('uninstall-details-toggle').textContent = 'Hide details';
    }

    function paintWarn() {
      const warn = $('uninstall-warn');
      if (warn) warn.hidden = !($('uninstall-delete') && $('uninstall-delete').checked);
    }

    function openDialog() {
      const dialog = $('uninstall-dialog');
      if ($('uninstall-keep')) $('uninstall-keep').checked = true;
      if ($('uninstall-delete')) $('uninstall-delete').checked = false;
      paintWarn();
      if (dialog && dialog.showModal) {
        dialog.returnValue = '';
        dialog.showModal();
        return new Promise(resolve => {
          dialog.addEventListener('close', () => resolve(dialog.returnValue === 'ok'), { once: true });
        });
      }
      return Promise.resolve(true);
    }

    async function confirm() {
      if (busy) return { confirmed: false };
      const deleteMemories = !!($('uninstall-delete') && $('uninstall-delete').checked);
      busy = true;
      if ($('uninstall-pesto')) $('uninstall-pesto').disabled = true;
      const timer = setInterval(() => {
        ctx.invoke('host_install_progress').then(snapshot => {
          if (snapshot && snapshot.sentence) setStatus(snapshot.sentence);
        }).catch(() => {});
      }, 1000);
      try {
        setStatus('Getting things ready');
        const done = await ctx.invoke('uninstall_pesto', {
          confirmed: true,
          deleteMemories,
        });
        setStatus((done && done.sentence) || 'Pesto is removed from this computer.');
        if ($('uninstall-done')) {
          const last = done && done.lastStep ? ` ${done.lastStep}` : '';
          $('uninstall-done').textContent = `${(done && done.sentence) || 'Pesto is removed from this computer.'}${last}`;
          $('uninstall-done').hidden = false;
        }
        return { confirmed: true, deleteMemories };
      } finally {
        clearInterval(timer);
        busy = false;
        if ($('uninstall-pesto')) $('uninstall-pesto').disabled = false;
      }
    }

    async function start() {
      const ok = await openDialog();
      if (!ok) return { confirmed: false };
      return confirm();
    }

    if ($('uninstall-pesto')) $('uninstall-pesto').addEventListener('click', () => start().catch(ctx.fail));
    if ($('uninstall-details-toggle')) $('uninstall-details-toggle').addEventListener('click', () => showDetails().catch(ctx.fail));
    if ($('uninstall-delete')) $('uninstall-delete').addEventListener('change', paintWarn);
    if ($('uninstall-keep')) $('uninstall-keep').addEventListener('change', paintWarn);

    return { start, confirm, progressFor, plainSentence };
  }

  root.PestoUninstall = { attach, progressFor };
})(typeof window === 'undefined' ? globalThis : window);
