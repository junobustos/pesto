/* API-keys panel (LIT-074) — lives in the settings modal. Lets a signed-in
 * user (or key holder) mint a key for Claude Desktop / MCP setup, see their
 * keys, and revoke them. Plaintext is displayed exactly once after minting. */
(function (P) {
  "use strict";

  let ctx = null; // {client, toast}

  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };

  const when = (iso) => (iso ? iso.slice(0, 10) : "—");

  async function refresh() {
    if (!ctx) return;
    const listEl = document.getElementById("keys-list");
    try {
      const { keys } = await ctx.client.listKeys();
      listEl.innerHTML = "";
      if (!keys.length) {
        const empty = el("div", "keys-empty");
        empty.appendChild(el("div", "keys-empty-title", "No API keys"));
        empty.appendChild(el("p", "muted", "Create a key to connect a client."));
        listEl.appendChild(empty);
        return;
      }
      for (const k of keys) {
        const row = el("div", "key-row" + (k.revoked_at ? " revoked" : ""));
        row.appendChild(el("span", "key-label", k.label || "(no label)"));
        if ("agent_id" in k) {
          row.appendChild(el("span", "muted", k.agent_id || "tenant admin"));
        }
        row.appendChild(
          el("span", "muted", k.revoked_at ? `revoked ${when(k.revoked_at)}` : `created ${when(k.created_at)}`)
        );
        if (!k.revoked_at) {
          const btn = el("button", "ghost-btn key-revoke", "Revoke");
          btn.type = "button";
          btn.addEventListener("click", async () => {
            try {
              await ctx.client.revokeKey(k.id);
              ctx.toast(`Key “${k.label || k.id}” revoked`);
              refresh();
            } catch (e) {
              ctx.toast(`Revoke failed: ${e.message}`, true);
            }
          });
          row.appendChild(btn);
        }
        listEl.appendChild(row);
      }
    } catch (e) {
      listEl.innerHTML = "";
      listEl.appendChild(el("p", "muted", `Could not load keys: ${e.message}`));
    }
  }

  function init(context) {
    ctx = context;
    document.getElementById("keys-panel").hidden = false;
    const agentInput = document.getElementById("key-agent");
    const adminInput = document.getElementById("key-admin");
    const adminLabel = document.getElementById("key-admin-label");
    if (ctx.boundAgentId) {
      agentInput.value = ctx.boundAgentId;
      agentInput.disabled = true;
      adminLabel.hidden = true;
      adminInput.disabled = true;
    } else {
      adminInput.addEventListener("change", () => {
        agentInput.disabled = adminInput.checked;
        if (adminInput.checked) agentInput.value = "";
      });
    }

    document.getElementById("key-create-btn").addEventListener("click", async () => {
      const labelInput = document.getElementById("key-label");
      const tenantAdmin = !!(adminInput && adminInput.checked && !adminInput.disabled);
      const agentId = ctx.boundAgentId || (agentInput.disabled ? "" : agentInput.value.trim());
      if (!tenantAdmin && !agentId) {
        ctx.toast("Enter an agent id, or choose a tenant admin key", true);
        return;
      }
      try {
        const minted = await ctx.client.mintKey({
          label: labelInput.value.trim(),
          agentId: tenantAdmin ? null : agentId,
          tenantAdmin,
        });
        labelInput.value = "";
        if (!ctx.boundAgentId && !tenantAdmin) agentInput.value = "";
        const box = document.getElementById("key-minted");
        box.hidden = false;
        document.getElementById("key-plaintext").value = minted.api_key;
        refresh();
      } catch (e) {
        ctx.toast(`Could not create key: ${e.message}`, true);
      }
    });

    document.getElementById("key-copy-btn").addEventListener("click", async () => {
      const field = document.getElementById("key-plaintext");
      field.select();
      try {
        await navigator.clipboard.writeText(field.value);
        ctx.toast("Key copied");
      } catch (_) {
        document.execCommand("copy");
      }
    });
  }

  P.panels.keys = { init, refresh };
})(window.Playground);
