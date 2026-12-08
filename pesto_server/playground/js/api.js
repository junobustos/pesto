/* Pesto Playground — shared display metadata and the API-key HTTP client. */
window.Playground = (function () {
  "use strict";

  const DOMAINS = [
    "goals",
    "entities",
    "emotional_valence",
    "temporal_scope",
    "constraints",
  ];

  const DOMAIN_LABELS = {
    goals: "goals",
    entities: "entities",
    emotional_valence: "valence",
    temporal_scope: "temporal",
    constraints: "constraints",
    gist: "whole-text",
  };

  // CSS custom-property references — the theme blocks in playground.css hold
  // the validated hex per mode, so panels re-color live on theme switch.
  const DOMAIN_COLORS = {
    goals: "var(--d-goals)",
    entities: "var(--d-entities)",
    emotional_valence: "var(--d-valence)",
    temporal_scope: "var(--d-temporal)",
    constraints: "var(--d-constraints)",
    gist: "var(--d-gist)",
  };

  class ApiError extends Error {
    constructor(status, message) {
      super(message);
      this.status = status;
    }
  }

  class ApiClient {
    constructor({ baseUrl, apiKey }) {
      this.baseUrl = (baseUrl || window.location.origin).replace(/\/+$/, "");
      this.apiKey = apiKey;
    }

    _authHeaders() {
      return { "X-API-Key": this.apiKey };
    }

    async _req(method, path, { params, body } = {}) {
      const url = new URL(this.baseUrl + path);
      for (const [k, v] of Object.entries(params || {})) {
        if (v !== null && v !== undefined && v !== "") url.searchParams.set(k, v);
      }
      const resp = await fetch(url, {
        method,
        headers: {
          ...(await this._authHeaders()),
          ...(body ? { "Content-Type": "application/json" } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!resp.ok) {
        let detail = resp.statusText;
        try {
          detail = (await resp.json()).detail || detail;
        } catch (_) { /* non-JSON error body */ }
        throw new ApiError(resp.status, detail);
      }
      return resp.json();
    }

    // ---- scope-independent ----
    getTenant() { return this._req("GET", "/tenant"); }
    listNamespaces() { return this._req("GET", "/namespaces"); }
    createNamespace(name) {
      return this._req("POST", "/namespaces", {
        body: { name, read_policy: "open", write_policy: "open" },
      });
    }
    listAgents() { return this._req("GET", "/agents"); }
    listTopics({ namespaceId, agentId }) {
      return this._req("GET", "/topics", {
        params: { namespace_id: namespaceId, agent_id: agentId },
      });
    }
    getTopic({ namespaceId, slug, agentId }) {
      return this._req("GET", "/topics/lookup", {
        params: { namespace_id: namespaceId, slug, agent_id: agentId },
      });
    }

    // ---- graph (Phase 1: GET /viz/graph) ----
    // -> {scope, truncated, nodes:[{id,text,field,salience,retrieval_count,
    //     created_at,last_retrieved_at,agent_id,namespace_id,is_gist,rf}], links:[{source,target}]}
    getGraph({ agentId, namespaceId, limit = 300 }) {
      return this._req("GET", "/viz/graph", {
        params: { agent_id: agentId, namespace_id: namespaceId, limit },
      });
    }

    // ---- add pipeline ----
    addMemory(content, { agentId, namespaceId }) {
      return this._req("POST", "/memories", {
        body: {
          content,
          agent_id: agentId,
          namespace_id: namespaceId || null,
          session_id: "playground",
        },
      });
    }
    // POST /documents (existing endpoint, ADR-009): multipart upload; the
    // worker decomposes it into memories that stream in via add-events.
    async addDocument(file, { agentId, namespaceId }) {
      const form = new FormData();
      form.append("file", file);
      form.append("agent_id", agentId);
      if (namespaceId) form.append("namespace_id", namespaceId);
      form.append("session_id", "playground");
      const resp = await fetch(this.baseUrl + "/documents", {
        method: "POST",
        headers: await this._authHeaders(),
        body: form, // browser sets the multipart boundary
      });
      if (!resp.ok) {
        let detail = resp.statusText;
        try {
          detail = (await resp.json()).detail || detail;
        } catch (_) { /* non-JSON error body */ }
        throw new ApiError(resp.status, detail);
      }
      return resp.json();
    }
    // Phase 1: GET /viz/pending -> {pending}
    getPending(agentId) {
      return this._req("GET", "/viz/pending", { params: { agent_id: agentId } });
    }
    // Phase 1: GET /viz/add-events -> {events:[{id,action_id,agent_id,namespace_id,
    //   source,session_id,rf,salience,links_created,linked_action_ids,fragment,
    //   duration_ms,created_at}], cursor}
    getAddEvents({ sinceId, agentId, namespaceId, limit = 100, order } = {}) {
      return this._req("GET", "/viz/add-events", {
        params: {
          since_id: sinceId,
          agent_id: agentId,
          namespace_id: namespaceId,
          limit,
          order,
        },
      });
    }

    // ---- search (Phase 2: POST /viz/search-explain) ----
    // -> {results:[{id,text,source_agent_id,rank,final_score}],
    //     trace:{query_rf,domain_weights,constants,pool_sizes,rehearsed,
    //            candidates:[{id,rank,domain_scores,gist_score,w_sum,n_domains,
    //              breadth_bonus,voted_score,strength,strength_inputs,
    //              pre_link_score,link_neighbors,link_bonus,final_score}]}}
    searchExplain({ query, topK, agentId, namespaceId, rehearse }) {
      return this._req("POST", "/viz/search-explain", {
        body: {
          query,
          top_k: topK,
          agent_id: agentId,
          namespace_id: namespaceId || null,
          rehearse,
          max_candidates: 25,
          session_id: "playground",
        },
      });
    }

    // ---- existing endpoint (no changes needed) ----
    getMemoryTrace(id) { return this._req("GET", `/memories/${id}/trace`); }

    // ---- self-service API keys (LIT-074) ----
    // POST /keys -> {api_key (plaintext, shown once), key{id,label,...}}
    mintKey(labelOrOpts, maybeAgent) {
      let label = "";
      let agentId = null;
      let tenantAdmin = false;
      if (labelOrOpts && typeof labelOrOpts === "object") {
        label = labelOrOpts.label || "";
        agentId = labelOrOpts.agentId || null;
        tenantAdmin = !!labelOrOpts.tenantAdmin;
      } else {
        label = labelOrOpts || "";
        agentId = maybeAgent || null;
      }
      const body = { label };
      if (tenantAdmin) body.tenant_admin = true;
      if (agentId) body.agent_id = agentId;
      return this._req("POST", "/keys", { body });
    }
    listKeys() { return this._req("GET", "/keys"); }
    revokeKey(keyId) { return this._req("DELETE", `/keys/${keyId}`); }
  }

  return {
    DOMAINS,
    DOMAIN_LABELS,
    DOMAIN_COLORS,
    ApiClient,
    ApiError,
    panels: {},
  };
})();
