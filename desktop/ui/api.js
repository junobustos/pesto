/* Pesto desktop API: all network access is performed by the Rust command layer. */
(function (root) {
  'use strict';
  class ApiClient {
    constructor(invoke) { this.invoke = invoke; }
    request(method, path, query = {}, jsonBody = null) {
      return this.invoke('api_request', { method, path, query, jsonBody });
    }
    namespaces() { return this.request('GET', '/namespaces'); }
    topics(namespaceId, agentId) { return this.request('GET', '/topics', { namespace_id: namespaceId, agent_id: agentId }); }
    topic(namespaceId, slug, agentId) { return this.request('GET', '/topics/lookup', { namespace_id: namespaceId, slug, agent_id: agentId }); }
    memories(options = {}) { return this.request('GET', '/memories', options); }
    search(options) { return this.request('GET', '/memories/search', options); }
    trace(id) { return this.request('GET', `/memories/${encodeURIComponent(id)}/trace`); }
    deleteMemory(id) { return this.request('DELETE', `/memories/${encodeURIComponent(id)}`); }
    graph(options) { return this.request('GET', '/viz/graph', options); }
    updateGist(body) { return this.request('PUT', '/topics/lookup/gist', {}, body); }
    updateTopic(body) { return this.request('PATCH', '/topics/lookup', {}, body); }
    rebuildTopic(body) { return this.request('POST', '/topics/lookup/rebuild', {}, body); }
    dream(body) { return this.request('POST', '/dream', {}, body); }
    status() { return this.request('GET', '/status'); }
    dreamRun(id) { return this.request('GET', `/dream/runs/${encodeURIComponent(id)}`); }
    pinTopic(namespaceId, slug, pinned, agentId) { return this.request(pinned ? 'POST' : 'DELETE', '/topics/pin', { namespace_id: namespaceId, slug, agent_id: agentId }); }
    pinMemory(id, pinned, agentId) { return this.request(pinned ? 'POST' : 'DELETE', `/memories/${encodeURIComponent(id)}/pin`, { agent_id: agentId }); }
    relation(body) { return this.request('POST', '/relations', {}, body); }
    upload(folder, operation, namespaceId, agentId, lenient, dryRun) { return this.invoke('upload_wiki', { folder, operation, namespaceId, agentId, lenient, dryRun }); }
  }
  root.PestoApiClient = ApiClient;
})(typeof window === 'undefined' ? globalThis : window);
