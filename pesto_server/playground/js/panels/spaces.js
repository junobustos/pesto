/* Spaces panel — private (agent-scoped) memory + shared namespaces.
 * One graph per scope, mirroring the backend invariant that agent-scoped and
 * namespace-scoped memory never mix in results. */
(function (P) {
  "use strict";

  const list = document.getElementById("spaces-list");
  const form = document.getElementById("new-space-form");
  const nameInput = document.getElementById("new-space-name");

  let onSelect = null;
  let spaces = [];
  let activeKey = "private";

  function keyOf(s) { return s.namespaceId ? "ns:" + s.namespaceId : "private"; }

  function render() {
    list.innerHTML = "";
    for (const s of spaces) {
      const li = document.createElement("li");
      li.className = keyOf(s) === activeKey ? "active" : "";
      const name = document.createElement("span");
      name.textContent = s.name;
      const kind = document.createElement("span");
      kind.className = "space-kind";
      kind.textContent = s.namespaceId ? `${s.agentCount ?? "?"} agents` : "agent-scoped";
      li.append(name, kind);
      li.addEventListener("click", () => select(keyOf(s)));
      list.appendChild(li);
    }
  }

  function select(key) {
    activeKey = key;
    render();
    const s = spaces.find((x) => keyOf(x) === key);
    if (s && onSelect) onSelect(s);
  }

  async function load(client, agentId) {
    const resp = await client.listNamespaces();
    spaces = [
      { name: agentId === "default" ? "Private" : agentId, namespaceId: null, agentId },
      ...(resp.namespaces || []).map((n) => ({
        name: n.name, namespaceId: n.namespace_id, agentId,
        agentCount: (n.agents || []).length,
      })),
    ];
    render();
    return spaces.find((x) => keyOf(x) === activeKey) || spaces[0];
  }

  function init(client, agentId, selectHandler, toast, boundAgentId) {
    form.hidden = !!boundAgentId;
    onSelect = selectHandler;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const name = nameInput.value.trim();
      if (!name) return;
      try {
        const ns = await client.createNamespace(name);
        nameInput.value = "";
        await load(client, agentId);
        select("ns:" + ns.namespace_id);
        toast(`Space “${name}” created`);
      } catch (e) {
        toast(`Could not create space: ${e.message}`, true);
      }
    });
  }

  P.panels.spaces = { init, load, select };
})(window.Playground);
