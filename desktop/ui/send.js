(function (root) {
  'use strict';

  function memoryBody(content, agentId, namespaceId) {
    const text = String(content || '').trim();
    if (!text) throw new Error('Enter a memory first.');
    const body = { content: text };
    const agent = String(agentId || '').trim();
    const namespace = String(namespaceId || '').trim();
    if (agent) body.agent_id = agent;
    if (namespace) body.namespace_id = namespace;
    return body;
  }

  root.PestoSend = { memoryBody };
})(typeof window === 'undefined' ? globalThis : window);
