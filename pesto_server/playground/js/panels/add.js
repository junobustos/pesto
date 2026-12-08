/* Add panel — submit a memory, animate the pipeline strip, land the node.
 *
 * Honest framing: the backend is fast-ack (202) + a background worker, and no
 * per-stage events exist. The strip's intermediate timing is therefore
 * presentational — but every value it reveals at the end (reference frame,
 * salience, link count) is real data from the add-event. */
(function (P) {
  "use strict";

  const form = document.getElementById("add-form");
  const input = document.getElementById("add-input");
  const strip = document.getElementById("pipeline-strip");
  const stages = document.getElementById("pipeline-stages");
  const note = document.getElementById("pipeline-note");
  const pendingBadge = document.getElementById("pending-badge");

  const STAGE_ORDER = ["queued", "frame", "encode", "salience", "linked"];

  let app = null;       // {client, scope(), toast, onMemoryPersisted}
  let cursor = 0;
  let pollTimer = null;
  let idleSince = null;

  const stageEl = (name) => stages.querySelector(`[data-stage="${name}"]`);

  function resetStrip() {
    STAGE_ORDER.forEach((s) => stageEl(s).classList.remove("active", "done"));
    note.textContent = "";
  }

  function setStage(name, state) {
    const el = stageEl(name);
    el.classList.remove("active", "done");
    if (state) el.classList.add(state);
  }

  async function bootstrapCursor() {
    try {
      const scope = app.scope();
      const resp = await app.client.getAddEvents({
        limit: 1, order: "desc", agentId: scope.agentId, namespaceId: scope.namespaceId,
      });
      cursor = resp.cursor || 0;
    } catch (e) {
      cursor = 0;
    }
  }

  function startPolling() {
    idleSince = null;
    if (pollTimer) return;
    let tick = 0;
    pollTimer = setInterval(async () => {
      tick++;
      try {
        const scope = app.scope();
        const pend = await app.client.getPending(scope.agentId);
        pendingBadge.hidden = pend.pending === 0;
        pendingBadge.textContent = `${pend.pending} in pipeline`;

        if (tick % 2 === 0 || pend.pending === 0) {
          const resp = await app.client.getAddEvents({
            sinceId: cursor, agentId: scope.agentId, namespaceId: scope.namespaceId,
          });
          if (resp.events.length) {
            cursor = resp.cursor;
            for (const ev of resp.events) revealEvent(ev);
          }
        }
        if (pend.pending === 0) {
          if (idleSince === null) idleSince = Date.now();
          else if (Date.now() - idleSince > 10000) stopPolling();
        } else {
          idleSince = null;
        }
      } catch (e) { /* transient poll errors: keep trying until idle timeout */ }
    }, 750);
  }

  function stopPolling() {
    clearInterval(pollTimer);
    pollTimer = null;
    pendingBadge.hidden = true;
  }

  // The moment of truth: the add-event arrived, so the memory is persisted.
  // Walk the remaining stages quickly, revealing the REAL values per stage.
  function revealEvent(ev) {
    const rfBits = P.DOMAINS
      .filter((d) => (ev.rf[d] || []).length)
      .map((d) => `${P.DOMAIN_LABELS[d]}: ${ev.rf[d].join(", ")}`);
    const steps = [
      ["frame", rfBits.length ? rfBits.join(" · ") : "empty reference frame"],
      ["encode", "embedded (1 text + value vectors)"],
      ["salience", `salience ${ev.salience.toFixed(2)}`],
      ["linked", `${ev.links_created} link${ev.links_created === 1 ? "" : "s"} created`],
    ];
    setStage("queued", "done");
    steps.forEach(([stage, text], i) => {
      setTimeout(() => {
        setStage(stage, "done");
        note.textContent = text;
        if (stage === "linked") {
          app.onMemoryPersisted(ev);
          setTimeout(() => { strip.hidden = true; resetStrip(); }, 3500);
        }
      }, 380 * (i + 1));
    });
  }

  function init(appRef) {
    app = appRef;
    bootstrapCursor();

    // document upload: one POST, then the decomposed memories stream in
    // through the same add-events polling as single adds
    const docBtn = document.getElementById("doc-btn");
    const docInput = document.getElementById("doc-input");
    docBtn.addEventListener("click", () => docInput.click());
    docInput.addEventListener("change", async () => {
      const file = docInput.files[0];
      docInput.value = "";
      if (!file) return;
      try {
        resetStrip();
        strip.hidden = false;
        setStage("queued", "active");
        const r = await app.client.addDocument(file, app.scope());
        setStage("queued", "done");
        note.textContent =
          `${r.filename || file.name}: queued — decomposing into memories…`;
        startPolling();
      } catch (e) {
        strip.hidden = true;
        app.toast(`Upload failed: ${e.message}`, true);
      }
    });

    form.addEventListener("submit", async (evt) => {
      evt.preventDefault();
      const content = input.value.trim();
      if (!content) return;
      try {
        resetStrip();
        strip.hidden = false;
        setStage("queued", "active");
        note.textContent = "";
        await app.client.addMemory(content, app.scope());
        setStage("queued", "done");
        setStage("frame", "active");
        input.value = "";
        startPolling();
      } catch (e) {
        strip.hidden = true;
        app.toast(`Add failed: ${e.message}`, true);
      }
    });
  }

  P.panels.add = { init, bootstrapCursor };
})(window.Playground);
