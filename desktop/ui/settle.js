/* After a queued memory write, reload the open view once the host is idle.
 * POST /memories returns when the row is accepted, before list or map reads
 * can see it. Check the pipeline depth, wait a second, and look again.
 * Stop as soon as it is idle, or after the wait budget, so this never spins. */
(function (root) {
  'use strict';

  function create(options) {
    const settings = options || {};
    const intervalMs = settings.intervalMs || 1000;
    const maxWaits = settings.maxWaits || 30;
    const pause = settings.pause || (ms => new Promise(resolve => setTimeout(resolve, ms)));
    let generation = 0;
    let task = null;

    function afterWrite(readPending, refresh) {
      generation += 1;
      if (!task) {
        const run = follow(readPending, refresh).finally(() => {
          if (task === run) task = null;
        });
        task = run;
      }
      return task;
    }

    async function follow(readPending, refresh) {
      let seen = -1;
      while (seen !== generation) {
        seen = generation;
        let waits = 0;
        let idle = false;
        let failed = false;
        await refresh();
        if (generation !== seen) continue;
        while (waits < maxWaits) {
          let pending = 0;
          try {
            pending = Number(await readPending()) || 0;
          } catch (_) {
            failed = true;
            break;
          }
          if (generation !== seen) break;
          if (pending <= 0) {
            idle = true;
            break;
          }
          waits += 1;
          await pause(intervalMs);
          if (generation !== seen) break;
        }
        if (generation !== seen) continue;
        await refresh();
        if (generation !== seen) continue;
        return failed ? false : idle;
      }
      return false;
    }

    return { afterWrite };
  }

  async function refreshOpenViews(state, views) {
    if (!state || !views) return;
    if (state.page === 'home' && views.home) await views.home();
    if (state.page === 'space' && views.space) await views.space();
  }

  root.PestoSettle = { create, refreshOpenViews };
})(typeof window === 'undefined' ? globalThis : window);
