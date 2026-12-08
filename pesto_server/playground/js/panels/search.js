/* Search panel + the "why" waterfall.
 *
 * Renders the /viz/search-explain trace: per-domain vote bars (additive),
 * then the multiplicative steps (breadth, strength) and the additive link
 * bonus, ending at the final score. Bars are direct-labeled; color follows
 * the domain (fixed categorical slots), never the rank. */
(function (P) {
  "use strict";

  const form = document.getElementById("search-form");
  const input = document.getElementById("search-input");
  const topkSel = document.getElementById("topk-select");
  const clearBtn = document.getElementById("clear-search-btn");
  const whyPanel = document.getElementById("why-panel");

  let app = null;
  let lastExplain = null;
  let rehearse = true;

  const fmt = (x, d = 3) => (x === null || x === undefined ? "—" : x.toFixed(d));
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };

  function bar(label, value, maxValue, color, numText) {
    const row = el("div", "wf-row");
    const lab = el("span", "wf-label");
    const dot = el("i", "dm");
    dot.style.background = color;
    lab.append(dot, document.createTextNode(label));
    const track = el("div", "wf-bar-track");
    const fill = el("div", "wf-bar");
    fill.style.width = Math.max(2, (value / maxValue) * 100) + "%";
    fill.style.background = color;
    track.appendChild(fill);
    row.append(lab, track, el("span", "wf-num", numText ?? fmt(value)));
    return row;
  }

  function step(label, valueText, subRows) {
    const wrap = el("div");
    const s = el("div", "wf-step");
    s.append(el("span", null, label));
    const b = el("b", null, valueText);
    s.appendChild(b);
    wrap.appendChild(s);
    for (const [k, v] of subRows || []) {
      const sub = el("div", "wf-substep");
      sub.append(el("span", null, k), el("span", null, v));
      wrap.appendChild(sub);
    }
    return wrap;
  }

  function ageHours(iso) {
    return (Date.now() - new Date(iso).getTime()) / 3600000;
  }

  function waterfall(cand, trace) {
    const wf = el("div", "waterfall");
    const weights = trace.domain_weights;
    const votes = Object.entries(cand.domain_scores).map(([d, sim]) => ({
      d, sim, contrib: (weights[d] || 0) * sim,
    }));
    const gistContrib = trace.constants.gist_vote_weight * (cand.gist_score || 0);
    const maxContrib = Math.max(...votes.map((v) => v.contrib), gistContrib, 0.001);

    // additive votes (bars)
    for (const v of votes.sort((a, b) => b.contrib - a.contrib)) {
      wf.appendChild(bar(
        `${P.DOMAIN_LABELS[v.d]} · w ${fmt(weights[v.d] ?? 0, 2)} × sim ${fmt(v.sim, 2)}`,
        v.contrib, maxContrib, P.DOMAIN_COLORS[v.d]));
    }
    if (cand.gist_score) {
      wf.appendChild(bar(
        `whole-text · ${fmt(trace.constants.gist_vote_weight, 1)} × sim ${fmt(cand.gist_score, 2)}`,
        gistContrib, maxContrib, P.DOMAIN_COLORS.gist));
    }
    wf.appendChild(step("domain votes (w_sum)", fmt(cand.w_sum)));

    // multiplicative steps
    wf.appendChild(step(
      `× breadth bonus (${cand.n_domains} domain${cand.n_domains === 1 ? "" : "s"})`,
      `× ${fmt(cand.breadth_bonus, 3)} ⇒ ${fmt(cand.voted_score)}`));

    const si = cand.strength_inputs;
    const decayBasis = si.last_retrieved_at || si.created_at;
    // pre_link = voted × strength × confidence multiplier (ADR-019 trace);
    // show the combined multiplier so the arithmetic reconciles on screen
    const confMult = cand.confidence_multiplier ?? 1;
    const strengthRows = [
      ["salience", fmt(si.salience, 2)],
      ["rehearsals", String(si.retrieval_count)],
      ["decay basis", `${Math.round(ageHours(decayBasis))}h ago · half-life ${trace.constants.half_life_hours}h`],
    ];
    if (confMult !== 1) {
      strengthRows.push(
        ["confidence", `${fmt(si.confidence ?? 0.5, 2)} (× ${fmt(confMult, 3)})`]);
    }
    wf.appendChild(step(
      "× memory strength",
      `× ${fmt(cand.strength * confMult, 3)} ⇒ ${fmt(cand.pre_link_score)}`,
      strengthRows));

    // additive link bonus
    const linkLabel = cand.link_neighbors.length
      ? `+ link bonus (${trace.constants.link_alpha} × mean of ${cand.link_neighbors.length} neighbor${cand.link_neighbors.length === 1 ? "" : "s"})`
      : "+ link bonus (no linked neighbors)";
    wf.appendChild(step(linkLabel, `+ ${fmt(cand.link_bonus)}`));
    if (cand.topic_gist_bonus) {
      wf.appendChild(step(
        "+ current topic gist",
        `+ ${fmt(cand.topic_gist_bonus)}`));
    }

    const fin = el("div", "wf-final");
    fin.append(el("span", null, "final score"));
    fin.appendChild(el("b", null, fmt(cand.final_score)));
    wf.appendChild(fin);

    if (cand.link_neighbors.length) {
      const note = el("div", "wf-note",
        "contributing neighbors: " + cand.link_neighbors.map((n) => "#" + n).join(", "));
      note.style.cursor = "pointer";
      note.addEventListener("click", () => P.graph.focusNode(cand.link_neighbors[0]));
      wf.appendChild(note);
    }
    return wf;
  }

  function render(explain, query) {
    lastExplain = explain;
    whyPanel.innerHTML = "";
    document.getElementById("inspector").hidden = true;
    document.getElementById("drawer-empty").hidden = true;
    whyPanel.hidden = false;
    if (P.ui) P.ui.openDrawer();

    whyPanel.appendChild(el("div", "drawer-kicker", "why these results"));
    whyPanel.appendChild(el("div", "drawer-section-title", `“${query}”`));

    const controls = el("div", "why-controls");
    const toggle = el("label", "toggle-row");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = rehearse;
    cb.addEventListener("change", () => { rehearse = cb.checked; });
    toggle.append(cb, el("span", null, "strengthen memories on search (rehearsal)"));
    controls.appendChild(toggle);
    whyPanel.appendChild(controls);

    const meta = el("div", "chip-row");
    const w = explain.trace.domain_weights;
    for (const d of Object.keys(w)) {
      const chip = el("span", "chip");
      const dot = el("i", "dm");
      dot.style.background = P.DOMAIN_COLORS[d];
      chip.append(dot, document.createTextNode(`${P.DOMAIN_LABELS[d]} ${fmt(w[d], 2)}`));
      meta.appendChild(chip);
    }
    whyPanel.appendChild(el("div", "drawer-kicker", "query domain weights"));
    whyPanel.appendChild(meta);
    if (!explain.trace.rehearsed) {
      whyPanel.appendChild(el("div", "wf-note",
        "what-if mode: this search did not strengthen any memory"));
    }

    const candById = new Map(explain.trace.candidates.map((c) => [c.id, c]));
    for (const r of explain.results) {
      const card = el("div", "result-card");
      const head = el("div", "result-head");
      head.append(
        el("span", "rank-pill", "#" + r.rank),
        el("span", "result-text", r.text),
        el("span", "result-score", fmt(r.final_score)));
      card.appendChild(head);
      const cand = candById.get(r.id);
      head.addEventListener("click", () => {
        const open = card.classList.toggle("expanded");
        const existing = card.querySelector(".waterfall");
        if (existing) existing.remove();
        if (open && cand) card.appendChild(waterfall(cand, explain.trace));
        P.graph.focusNode(r.id);
      });
      whyPanel.appendChild(card);
    }
    if (!explain.results.length) {
      whyPanel.appendChild(el("p", "muted", "Nothing lit up for that query in this space."));
    }
  }

  async function run(query) {
    const scope = app.scope();
    try {
      const explain = await app.client.searchExplain({
        query, topK: parseInt(topkSel.value, 10),
        agentId: scope.agentId, namespaceId: scope.namespaceId,
        rehearse,
      });
      P.graph.showSearch(explain);
      render(explain, query);
      clearBtn.hidden = false;
    } catch (e) {
      app.toast(`Search failed: ${e.message}`, true);
    }
  }

  function clear() {
    P.graph.clearSearch();
    whyPanel.hidden = true;
    document.getElementById("inspector").hidden = true;
    document.getElementById("drawer-empty").hidden = false;
    clearBtn.hidden = true;
    lastExplain = null;
    if (P.ui) P.ui.closeDrawer();
  }

  function init(appRef) {
    app = appRef;
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const q = input.value.trim();
      if (q) run(q);
    });
    clearBtn.addEventListener("click", clear);
  }

  // deep-link support: ?q=… runs a search on boot
  function runQuery(q) {
    input.value = q;
    return run(q);
  }

  P.panels.search = { init, clear, runQuery };
})(window.Playground);
