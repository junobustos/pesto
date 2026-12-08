/* App boot + wiring.
 *
 * One rule (LIT-074 simplification): the playground ALWAYS talks to the
 * Pesto server that serves it — no instance switching, no endpoint editing.
 *
 * Auth: locally generated API key, checked against this server before use.
 * The key stays in sessionStorage until disconnect or the tab is closed. */
(function (P) {
  "use strict";

  const params = new URLSearchParams(window.location.search);

  // theme: ?theme= override > saved choice > system preference
  const THEME_KEY = "pesto-playground-theme";
  const theme =
    params.get("theme") ||
    localStorage.getItem(THEME_KEY) ||
    (window.matchMedia("(prefers-color-scheme: light)").matches
      ? "light"
      : "dark");
  document.documentElement.dataset.theme = theme === "light" ? "light" : "dark";

  let currentScope = { agentId: "default", namespaceId: null };

  // ---- banner (auth / capability problems, stated plainly) ----
  const bannerEl = document.getElementById("instance-banner");
  function banner(msg) {
    bannerEl.textContent = msg;
    bannerEl.hidden = !msg;
  }

  // ---- drawer (slide-over on narrow screens; no-op classes on wide) ----
  const drawerEl = document.getElementById("drawer");
  P.ui = {
    openDrawer() { drawerEl.classList.add("open"); },
    closeDrawer() { drawerEl.classList.remove("open"); },
  };
  document.getElementById("drawer-close")
    .addEventListener("click", P.ui.closeDrawer);

  // ---- toast ----
  const toastEl = document.getElementById("toast");
  let toastTimer = null;
  function toast(msg, isError) {
    toastEl.textContent = msg;
    toastEl.className = isError ? "error" : "";
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toastEl.hidden = true), 4200);
  }

  // ---- local API-key authentication ----
  async function buildClient() {
    let storage;
    try { storage = window.sessionStorage; } catch (_) { storage = null; }
    const session = P.keySession({ storage, createClient: (key) => new P.ApiClient({ apiKey: key }) });
    const overlay = document.getElementById("signin-overlay");
    const errorEl = document.getElementById("signin-error");
    function connected(result) {
      overlay.hidden = true;
      banner("");
      document.getElementById("user-box").hidden = false;
      const who = result.tenant.agent_id
        ? `${result.tenant.tenant_id} · ${result.tenant.agent_id}`
        : result.tenant.tenant_id;
      document.getElementById("user-email").textContent = who;
      document.getElementById("account-tenant").textContent = who;
      document.getElementById("signout-btn").addEventListener("click", () => {
        session.disconnect();
        window.location.reload();
      });
      return result.client;
    }
    try {
      const restored = await session.restore();
      if (restored) return connected(restored);
    } catch (_) {
      errorEl.textContent = "Reconnect with a valid key. If Pesto is restarting, wait and retry.";
    }
    overlay.hidden = false;
    document.getElementById("signin-key").focus();
    return new Promise((resolve) => {
      document.getElementById("signin-form").addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = document.getElementById("signin-connect");
        const input = document.getElementById("signin-key");
        button.disabled = true;
        errorEl.textContent = "";
        try {
          const result = await session.connect(input.value);
          input.value = "";
          resolve(connected(result));
        } catch (error) {
          errorEl.textContent = error.status === 401 || error.status === 403
            ? "That key is invalid or revoked. Create a new key and try again."
            : "Could not connect. Check that Pesto is running and try again.";
        } finally {
          button.disabled = false;
        }
      });
    });
  }

  // ---- graph ----
  P.graph.init(document.getElementById("cy"), (memId) => P.panels.inspector.show(memId));

  function refreshStats() {
    document.getElementById("graph-stats").textContent = P.graph.stats();
  }

  document.getElementById("relayout-btn")
    .addEventListener("click", () => P.graph.relayout());

  document.getElementById("generic-links-toggle").addEventListener("change", (ev) => {
    P.graph.setGenericLinks(ev.target.checked);
    refreshStats();
  });

  const spacingSlider = document.getElementById("spacing-slider");
  spacingSlider.value = String(P.graph.getSpacing());
  spacingSlider.addEventListener("change", (ev) => {
    P.graph.setSpacing(parseFloat(ev.target.value) || 1);
  });

  document.getElementById("theme-btn").addEventListener("click", () => {
    const next =
      document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    localStorage.setItem(THEME_KEY, next);
    P.graph.refreshTheme();
  });

  document.getElementById("detail-toggle").addEventListener("change", (ev) => {
    const ok = P.graph.setDetail(ev.target.checked);
    if (!ok) toast("Too many memories for value nodes — filter to a smaller space");
  });

  // ---- main (runs once auth is resolved) ----
  (async () => {
    const session = await buildClient();
    if (!session || !session.client) return; // sign-in shown, or waiting for a pasted key
    const client = session.client;
    const boundAgentId = session.tenant && session.tenant.agent_id
      ? session.tenant.agent_id
      : null;
    const agentId = boundAgentId || "default";
    currentScope = { agentId, namespaceId: null };

    const app = {
      client,
      toast,
      scope: () => currentScope,
      async onMemoryPersisted(ev) {
        // add-event -> node payload (same shape as a /viz/graph node).
        // add_events carries no memory text, so fetch it from the existing
        // trace endpoint.
        if ((ev.namespace_id || null) !== (currentScope.namespaceId || null)) {
          toast("Memory landed in another space");
          return;
        }
        let text = "(new memory)";
        try {
          text = (await client.getMemoryTrace(ev.action_id)).text;
        } catch (_) { /* keep placeholder */ }
        const node = {
          id: ev.action_id, text,
          field: "work", salience: ev.salience, retrieval_count: 0,
          created_at: ev.created_at, last_retrieved_at: null,
          agent_id: ev.agent_id, namespace_id: ev.namespace_id,
          is_gist: false, rf: ev.rf,
        };
        P.graph.addMemoryNode(node, ev.linked_action_ids);
        refreshStats();
        toast(`Memory #${ev.action_id} stored · ${ev.links_created} links · ${ev.duration_ms}ms in pipeline`);
      },
    };

    async function loadScope(space) {
      currentScope = { agentId: space.agentId, namespaceId: space.namespaceId };
      P.panels.search.clear();
      try {
        const graph = await client.getGraph({ ...currentScope, limit: 300 });
        P.graph.setGraph(graph);
        refreshStats();
        if (graph.truncated) toast("Large space: showing the newest 300 memories");
        else if (!graph.nodes.length) {
          toast("This space is empty — type a memory above and watch it take shape");
        }
      } catch (e) {
        toast(`Could not load graph: ${e.message}`, true);
      }
    }

    P.panels.keys.init({ client, toast, boundAgentId });
    P.panels.spaces.init(client, agentId, loadScope, toast, boundAgentId);
    P.panels.topics.init(app);
    P.panels.add.init(app);
    P.panels.search.init(app);
    P.panels.inspector.init(app);

    try {
      const first = await P.panels.spaces.load(client, agentId);
      await loadScope(first);
      const deepLinkQuery = params.get("q");
      if (deepLinkQuery) P.panels.search.runQuery(deepLinkQuery);
    } catch (e) {
      toast(`Boot failed: ${e.message}`, true);
    }
    openSettingsDeepLink(); // after boot: panels are initialized by now
  })();

  // ---- settings modal ----
  const modal = document.getElementById("settings-modal");
  const tabs = Array.from(modal.querySelectorAll(".settings-tab"));
  const panes = Array.from(modal.querySelectorAll(".settings-pane"));

  function showTab(name) {
    tabs.forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
    panes.forEach((p) => (p.hidden = p.dataset.pane !== name));
  }
  tabs.forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));

  document.getElementById("settings-btn").addEventListener("click", () => {
    document.getElementById("cfg-instance-name").textContent =
      window.location.host;
    P.panels.keys.refresh();
    showTab("account");
    modal.showModal();
  });
  document.getElementById("settings-close")
    .addEventListener("click", () => modal.close());

  // deep-link support: ?settings=1 opens the settings modal; a tab name
  // (?settings=keys) lands on that tab. Called after boot so panels exist.
  function openSettingsDeepLink() {
    const settingsParam = params.get("settings");
    if (!settingsParam) return;
    document.getElementById("settings-btn").click();
    if (panes.some((p) => p.dataset.pane === settingsParam)) {
      showTab(settingsParam);
    }
  }
})(window.Playground);
