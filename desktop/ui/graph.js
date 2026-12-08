/* Graph rendering — one Cytoscape instance, styled by role.
 * Encodes: salience -> node size, node type -> color, gist -> dashed border,
 * search score -> sequential blue ramp (light = high, on the dark surface).
 */
(function (P) {
  "use strict";

  // Canvas can't resolve CSS variables — read the theme's values at style
  // time (see the :root / [data-theme=light] blocks in playground.css).
  function cssVar(name) {
    return getComputedStyle(document.documentElement)
      .getPropertyValue(name).trim();
  }
  function themeColors() {
    return {
      action: cssVar("--graph-action"),
      value: cssVar("--graph-value"),
      gist: cssVar("--graph-gist"),
      gistFill: cssVar("--graph-gist-fill"),
      edge: cssVar("--graph-edge"),
      edgePulse: cssVar("--graph-edge-pulse"),
      label: cssVar("--graph-label"),
      labelDim: cssVar("--graph-label-dim"),
      scoreHi: cssVar("--graph-score-hi"),
      scoreLo: cssVar("--graph-score-lo"),
      ring: cssVar("--graph-ring"),
    };
  }

  const VALUE_NODE_CAP = 100; // auto-hide value nodes above this many actions
  // A value on >= max(6, 18% of nodes) is a structural stop-word: the links
  // it creates connect huge fractions of the graph to itself (e.g. an entity
  // present on 2/3 of all memories forms a near-complete clique — LIT-072:
  // 203 nodes / 12,180 links, mean degree 120). Those links are hidden from
  // the DISPLAY by default (honest count shown; toggle restores them) so the
  // informative structure can lay out. Retrieval is untouched — this is
  // presentation only.
  const COMMON_VALUE_MIN = 6;
  const COMMON_VALUE_FRACTION = 0.18;
  // Same domains the server uses for action_links. Feeling and time are
  // shown on the note and used in search; they do not make two notes look
  // connected on their own.
  const LINK_DOMAINS = ["goals", "entities", "constraints"];

  let cy = null;
  let onTapNode = null;
  let detailOn = false;
  let lastGraph = null;
  let genericOn = false;
  // user-tunable layout spacing multiplier (persisted)
  let spacing = parseFloat(
    localStorage.getItem("pesto-playground-spacing") || "1"
  ) || 1;
  let genericEls = [];       // hidden common-value link elements
  let commonValues = new Set();

  const truncate = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

  function style() {
    const COLORS = themeColors();
    return [
      { selector: "node", style: {
          "font-family": "system-ui, -apple-system, sans-serif",
          "text-wrap": "wrap", "text-max-width": "110px",
          "color": COLORS.label, "text-valign": "bottom", "text-margin-y": 4,
      }},
      { selector: "node.action", style: {
          "background-color": COLORS.action,
          "width": "mapData(salience, 0, 1, 14, 44)",
          "height": "mapData(salience, 0, 1, 14, 44)",
          "label": "data(label)", "font-size": 9,
          // declutter: labels vanish when zoomed out enough that they'd
          // render below 8px — big graphs stay readable as structure
          "min-zoomed-font-size": 8,
      }},
      { selector: "node.gist", style: {
          "background-color": COLORS.gistFill,
          "border-width": 2, "border-style": "dashed", "border-color": COLORS.gist,
      }},
      { selector: "node.value", style: {
          "background-color": COLORS.value,
          "width": 8, "height": 8,
          "label": "data(label)", "font-size": 7, "color": COLORS.labelDim,
          "min-zoomed-font-size": 9,
      }},
      { selector: "edge", style: {
          "line-color": COLORS.edge, "width": 1.5, "curve-style": "haystack",
      }},
      { selector: "edge.value-edge", style: {
          "line-color": COLORS.edge, "width": 0.7, "line-style": "dotted",
      }},
      // search overlay
      { selector: ".dimmed", style: { "opacity": 0.13 } },
      { selector: "node.scored", style: {
          "background-color": `mapData(score, 0, 1, ${COLORS.scoreLo}, ${COLORS.scoreHi})`,
          "opacity": 1,
          "label": "data(label)",
      }},
      { selector: "node.winner", style: {
          "border-width": 2, "border-style": "solid", "border-color": COLORS.ring,
          "label": "data(rankedLabel)", "font-size": 10, "color": COLORS.ring,
          "z-index": 10,
      }},
      { selector: "edge.pulse", style: {
          "line-color": COLORS.edgePulse, "width": 3, "opacity": 0.9, "z-index": 9,
      }},
      { selector: "node.flash", style: { "border-width": 3, "border-color": COLORS.scoreHi } },
      { selector: "node.hover-linked", style: {
          "border-width": 2, "border-color": COLORS.scoreHi, "opacity": 1 } },
    ];
  }

  function nodeElement(n) {
    return {
      group: "nodes",
      data: {
        id: "m" + n.id, memId: n.id,
        label: truncate(n.text, 42),
        rankedLabel: truncate(n.text, 42),
        salience: n.salience,
        rf: n.rf, isGist: n.is_gist,
      },
      classes: n.is_gist ? "action gist" : "action",
    };
  }

  function valueElements(nodes) {
    // Value nodes are derived client-side from each node's reference frame.
    // A shared value string becomes ONE node — visibly explaining why two
    // memories are linked (the encode-time rule links on exact shared values).
    const els = [];
    const seen = new Set();
    for (const n of nodes) {
      for (const d of P.DOMAINS) {
        for (const v of n.rf[d] || []) {
          const vid = `v:${d}:${v}`;
          if (!seen.has(vid)) {
            seen.add(vid);
            els.push({ group: "nodes", data: { id: vid, label: truncate(v, 24) }, classes: "value" });
          }
          els.push({ group: "edges",
            data: { id: `ve:${n.id}:${d}:${v}`, source: "m" + n.id, target: vid },
            classes: "value-edge" });
        }
      }
    }
    return els;
  }

  function runLayout(randomize) {
    // Scale-aware: the old hand-tuned nodeRepulsion (9000, vs cose's default
    // 400000) collapsed large graphs into a single clump (LIT-072). Iterations
    // scale with node count; an explicit post-layout fit guards against
    // container resizes mid-animation. fit/zoom respect maxZoom.
    const n = cy.nodes().length;
    const layout = cy.layout({
      name: "cose", animate: "end", animationDuration: 500,
      randomize, padding: 40,
      // spacing scales springs linearly and repulsion quadratically so the
      // slider feels proportional at every graph size
      nodeRepulsion: 600000 * spacing * spacing,
      idealEdgeLength: 140 * spacing,
      nodeOverlap: 20,
      componentSpacing: 100 * spacing,
      gravity: 0.8,
      numIter: n > 150 ? 2500 : 1000,
      fit: true,
    });
    layout.one("layoutstop", () => cy.fit(undefined, 40));
    layout.run();
  }

  function relayout() {
    if (cy.nodes().length) runLayout(true);
  }

  function setSpacing(f) {
    spacing = f;
    localStorage.setItem("pesto-playground-spacing", String(f));
    relayout();
  }

  function getSpacing() {
    return spacing;
  }

  function refreshTheme() {
    if (cy) cy.style(style());
  }

  function init(container, tapHandler) {
    onTapNode = tapHandler;
    cy = cytoscape({
      container, style: style(), elements: [],
      wheelSensitivity: 0.2, pixelRatio: "auto",
      // clamp fit-zoom: a couple of nodes must not blow up to screen size
      minZoom: 0.05, maxZoom: 2.5,
    });
    cy.on("tap", "node.action", (ev) => onTapNode && onTapNode(ev.target.data("memId")));
    // keep the canvas sized to its container (window resizes, drawer overlay,
    // responsive column changes) — cytoscape doesn't observe the container
    if (window.ResizeObserver) {
      new ResizeObserver(() => cy.resize()).observe(container);
    } else {
      window.addEventListener("resize", () => cy.resize());
    }
    return cy;
  }

  // Whole-word overlap, same rules as pesto_core/long_term/links.py.
  // A shorter tag inside a longer one ("risotto" in "mushroom risotto")
  // keeps the edge on the map. "a", "the", and "my" do not. "job" and
  // "identity" match only as a whole tag, and they stay visible when the
  // value is common: they are the work and identity clusters on purpose.
  const PARTIAL_MIN = 3;
  const RESERVED = new Set(["job", "identity"]);
  const CLOSED = new Set([
    "positive", "negative", "neutral", "past", "present", "future",
    "work", "personal", "social",
  ]);
  const STOPWORDS = new Set([
    "a", "an", "the", "my", "our", "your", "his", "her", "their", "its",
    "of", "and", "or", "to", "in", "on", "at", "for", "with", "from",
    "by", "as", "if", "so", "but", "not", "no", "is", "am", "are", "was",
    "were", "be", "been", "being", "i", "me", "we", "you", "it", "he",
    "she", "they", "them", "this", "that", "these", "those", "do", "did",
    "does",
  ]);
  const NON_PLURAL = new Set([
    "status", "alias", "news", "series", "species", "chaos", "lens",
    "plus", "tennis", "analysis", "basis", "thesis", "campus", "focus",
    "bonus", "virus", "corpus", "this", "his", "its", "was", "has",
    "does", "is", "as", "bus",
  ]);

  function stemToken(token) {
    if (token.length <= 3 || NON_PLURAL.has(token)) return token;
    let stemmed = token;
    if (token.endsWith("ies")) stemmed = token.slice(0, -3) + "y";
    else if (/sses$|shes$|ches$|xes$|zes$/.test(token)) stemmed = token.slice(0, -2);
    else if (token.endsWith("s") && !token.endsWith("ss")) stemmed = token.slice(0, -1);
    if (RESERVED.has(stemmed) && !RESERVED.has(token)) return token;
    return stemmed;
  }

  function foldTag(value) {
    const parts = String(value || "").toLowerCase().match(/[0-9a-z]+/g) || [];
    const tokens = [];
    for (const part of parts) {
      if (part === "s" && tokens.length) continue;
      tokens.push(stemToken(part));
    }
    return tokens;
  }

  function keepTag(tokens) {
    if (!tokens.length) return false;
    if (tokens.length === 1 && CLOSED.has(tokens[0])) return false;
    return tokens.some((token) => !STOPWORDS.has(token));
  }

  function isSpan(shorter, longer) {
    if (!shorter.length || shorter.length > longer.length) return false;
    for (let i = 0; i <= longer.length - shorter.length; i++) {
      let same = true;
      for (let j = 0; j < shorter.length; j++) {
        if (longer[i + j] !== shorter[j]) { same = false; break; }
      }
      if (same) return true;
    }
    return false;
  }

  function tagsShare(left, right) {
    const a = foldTag(left);
    const b = foldTag(right);
    if (!keepTag(a) || !keepTag(b)) return false;
    if (a.join("\0") === b.join("\0")) return true;
    if (a.length === b.length) return false;
    const shorter = a.length < b.length ? a : b;
    const longer = a.length < b.length ? b : a;
    if (shorter.length === 1 && RESERVED.has(shorter[0])) return false;
    if (!isSpan(shorter, longer)) return false;
    return shorter.some((token) => token.length >= PARTIAL_MIN && !STOPWORDS.has(token));
  }

  function computeCommonValues(nodes) {
    const freq = new Map();
    for (const n of nodes) {
      for (const d of LINK_DOMAINS) {
        for (const v of n.rf[d] || []) {
          const k = d + ":" + v;
          freq.set(k, (freq.get(k) || 0) + 1);
        }
      }
    }
    const cutoff = Math.max(COMMON_VALUE_MIN, COMMON_VALUE_FRACTION * nodes.length);
    return new Set([...freq].filter(([, c]) => c >= cutoff).map(([k]) => k));
  }

  // A link is specific when the two memories share a linking value under
  // the same overlap rule the server used to store the edge. A very common
  // exact string stays hidden, except the job and identity markers, which
  // are the clusters they name.
  function isSpecificLink(a, b) {
    for (const d of LINK_DOMAINS) {
      const left = a.rf[d] || [];
      const right = b.rf[d] || [];
      for (const va of left) {
        for (const vb of right) {
          if (!tagsShare(va, vb)) continue;
          const fa = foldTag(va);
          const fb = foldTag(vb);
          const same = fa.join("\0") === fb.join("\0");
          if (same && fa.length === 1 && RESERVED.has(fa[0])) return true;
          if (same && commonValues.has(d + ":" + va)) continue;
          const shorter = fa.length <= fb.length ? va : vb;
          if (!same && commonValues.has(d + ":" + shorter)) continue;
          return true;
        }
      }
    }
    return false;
  }

  function linkElement(l) {
    return { group: "edges",
      data: { id: `e:${l.source}-${l.target}`, source: "m" + l.source, target: "m" + l.target } };
  }

  function setGraph(graph) {
    lastGraph = graph;
    cy.elements().remove();
    commonValues = computeCommonValues(graph.nodes);
    const byId = new Map(graph.nodes.map((n) => [n.id, n]));
    const els = graph.nodes.map(nodeElement);
    genericEls = [];
    for (const l of graph.links) {
      const a = byId.get(l.source), b = byId.get(l.target);
      if (a && b && !isSpecificLink(a, b)) genericEls.push(linkElement(l));
      else els.push(linkElement(l));
    }
    if (genericOn) els.push(...genericEls);
    if (detailOn && graph.nodes.length <= VALUE_NODE_CAP) {
      els.push(...valueElements(graph.nodes));
    }
    cy.add(els);
    runLayout(true);
  }

  function setGenericLinks(on) {
    genericOn = on;
    if (!lastGraph) return;
    if (on) {
      cy.add(genericEls);
    } else {
      for (const el of genericEls) cy.getElementById(el.data.id).remove();
    }
    runLayout(true);
  }

  function setDetail(on) {
    detailOn = on;
    if (lastGraph) setGraph(lastGraph);
    return lastGraph ? lastGraph.nodes.length <= VALUE_NODE_CAP : true;
  }

  function addMemoryNode(node, linkedIds) {
    lastGraph.nodes.push(node);
    linkedIds.forEach((t) => lastGraph.links.push({ source: node.id, target: t }));
    const el = cy.add(nodeElement(node));
    // start tiny at viewport center, then let layout pull it home
    el.position({ x: cy.width() / 2, y: cy.height() / 2 });
    el.style({ width: 2, height: 2 });
    const size = 14 + 30 * node.salience;
    el.animate({ style: { width: size, height: size } }, { duration: 350 });
    el.addClass("flash");
    setTimeout(() => el.removeClass("flash"), 1600);
    setTimeout(() => {
      for (const t of linkedIds) {
        const edge = cy.add({ group: "edges",
          data: { id: `e:${node.id}-${t}`, source: "m" + node.id, target: "m" + t },
          classes: "pulse" });
        setTimeout(() => edge.removeClass("pulse"), 1800);
      }
      runLayout(false);
    }, 420);
  }

  function showSearch(explain) {
    clearSearch();
    const byId = new Map(explain.trace.candidates.map((c) => [c.id, c]));
    const maxScore = Math.max(...explain.trace.candidates.map((c) => c.final_score), 0.001);
    const winners = new Set(explain.results.map((r) => r.id));
    cy.elements().addClass("dimmed");
    for (const c of explain.trace.candidates) {
      const el = cy.$(`#m${c.id}`);
      if (!el.length) continue;
      el.removeClass("dimmed").addClass("scored");
      el.data("score", c.final_score / maxScore);
      if (winners.has(c.id)) {
        const r = explain.results.find((x) => x.id === c.id);
        el.addClass("winner");
        el.data("rankedLabel", truncate(r.text, 40));
        // pulse the link edges that contributed a bonus
        for (const nid of c.link_neighbors) {
          const edge = cy.getElementById(
            `e:${Math.min(c.id, nid)}-${Math.max(c.id, nid)}`);
          if (edge.length && byId.has(nid)) {
            edge.removeClass("dimmed").addClass("pulse");
          }
        }
      }
    }
  }

  function clearSearch() {
    cy.elements().removeClass("dimmed scored winner pulse");
  }

  function focusNode(memId) {
    const el = cy.$(`#m${memId}`);
    if (el.length) {
      cy.animate({ center: { eles: el }, zoom: Math.max(cy.zoom(), 1.1) }, { duration: 350 });
      el.addClass("flash");
      setTimeout(() => el.removeClass("flash"), 1500);
    }
  }

  function hoverLinked(memId, on) {
    const el = cy.$(`#m${memId}`);
    if (el.length) el[on ? "addClass" : "removeClass"]("hover-linked");
  }

  function stats() {
    if (!lastGraph) return "";
    const hidden = genericOn ? 0 : genericEls.length;
    const shown = lastGraph.links.length - hidden;
    let out = `${lastGraph.nodes.length} memories · ${shown} links`;
    if (hidden) out += ` (${hidden} common-value links hidden)`;
    if (lastGraph.truncated) out += " · truncated";
    return out;
  }

  P.graph = { init, setGraph, setDetail, setGenericLinks, addMemoryNode, showSearch, clearSearch, focusNode, hoverLinked, stats, relayout, setSpacing, getSpacing, refreshTheme };
})(window.Playground);
