/* Inspector — per-memory lineage from GET /memories/{id}/trace:
 * text, reference frame, salience, rehearsal history, linked memories. */
(function (P) {
  "use strict";

  const panel = document.getElementById("inspector");

  let app = null;

  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };

  const when = (iso) => {
    if (!iso) return "never";
    const h = (Date.now() - new Date(iso).getTime()) / 3600000;
    if (h < 1) return "just now";
    if (h < 48) return Math.round(h) + "h ago";
    return Math.round(h / 24) + "d ago";
  };

  async function show(memId) {
    let t;
    try {
      t = await app.client.getMemoryTrace(memId);
    } catch (e) {
      app.toast(`Could not load memory #${memId}: ${e.message}`, true);
      return;
    }
    document.getElementById("why-panel").hidden = true;
    document.getElementById("drawer-empty").hidden = true;
    panel.hidden = false;
    panel.innerHTML = "";
    if (P.ui) P.ui.openDrawer();

    panel.appendChild(el("div", "drawer-kicker",
      t.agent_id === "__dream__" ? `memory #${t.id} · gist (created by dreaming)` : `memory #${t.id}`));
    panel.appendChild(el("p", "memory-text", t.text));

    const chips = el("div", "chip-row");
    chips.appendChild(el("span", "chip", "field: " + (t.field || "—")));
    chips.appendChild(el("span", "chip", t.namespace_id ? "shared space" : "private"));
    chips.appendChild(el("span", "chip", "by " + t.agent_id));
    panel.appendChild(chips);

    const kv = el("dl", "kv");
    const add = (k, v) => { kv.appendChild(el("dt", null, k)); kv.appendChild(el("dd", null, v)); };
    add("created", when(t.created_at));
    add("last retrieved", when(t.last_retrieved_at));
    add("rehearsals", String(t.retrieval_count));
    panel.appendChild(kv);

    panel.appendChild(el("div", "drawer-kicker", "salience"));
    const gauge = el("div", "gauge");
    const fill = el("span");
    fill.style.width = Math.round(t.salience * 100) + "%";
    gauge.appendChild(fill);
    panel.appendChild(gauge);
    panel.appendChild(el("div", "muted", t.salience.toFixed(2)));

    panel.appendChild(el("div", "drawer-kicker", "reference frame"));
    const rfWrap = el("div", "chip-row");
    for (const d of P.DOMAINS) {
      for (const v of t.reference_frame[d] || []) {
        const chip = el("span", "chip");
        const dot = el("i", "dm");
        dot.style.background = P.DOMAIN_COLORS[d];
        chip.append(dot, document.createTextNode(v));
        chip.title = P.DOMAIN_LABELS[d];
        rfWrap.appendChild(chip);
      }
    }
    if (!rfWrap.children.length) rfWrap.appendChild(el("span", "muted", "empty frame"));
    panel.appendChild(rfWrap);

    panel.appendChild(el("div", "drawer-kicker", "retrieval history"));
    if (t.retrievals.length) {
      const table = el("table", "mini");
      const head = el("tr");
      ["query", "rank", "score", "when"].forEach((h) => head.appendChild(el("th", null, h)));
      table.appendChild(head);
      for (const r of t.retrievals.slice(0, 8)) {
        const tr = el("tr");
        tr.appendChild(el("td", null, r.query_text));
        // logged ranks are 0-based; display 1-based
        const rank = el("td", "num", "#" + (r.rank + 1));
        const score = el("td", "num", r.final_score.toFixed(3));
        tr.append(rank, score, el("td", null, when(r.created_at)));
        table.appendChild(tr);
      }
      panel.appendChild(table);
    } else {
      panel.appendChild(el("p", "muted", "Never retrieved yet — searches that hit this memory will appear here."));
    }

    panel.appendChild(el("div", "drawer-kicker",
      `linked memories (${t.linked_memories.length})`));
    for (const lm of t.linked_memories) {
      const item = el("div", "linked-item", lm.text);
      item.addEventListener("mouseenter", () => P.graph.hoverLinked(lm.id, true));
      item.addEventListener("mouseleave", () => P.graph.hoverLinked(lm.id, false));
      item.addEventListener("click", () => { P.graph.focusNode(lm.id); show(lm.id); });
      panel.appendChild(item);
    }
    if (!t.linked_memories.length) {
      panel.appendChild(el("p", "muted", "No links — nothing shares an exact value with this memory yet."));
    }
  }

  function init(appRef) { app = appRef; }

  P.panels.inspector = { init, show };
})(window.Playground);
