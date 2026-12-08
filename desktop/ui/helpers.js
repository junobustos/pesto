(function (root) {
  'use strict';
  function snippets(kind, baseUrl, key, tenantId) {
    const token = key || '<api-key>';
    const base = (baseUrl || '').replace(/\/+$/, '');
    if (kind === 'http') return JSON.stringify({ mcpServers: { pesto: { url: `${base}/mcp/`, headers: { 'X-API-Key': token } } } }, null, 2);
    if (kind === 'env') return `PESTO_API_KEY=${token}\nDATABASE_URL=<database-url>`;
    const env = kind === 'local'
      ? { PESTO_STDIO_AUTH: 'local', PESTO_TENANT_ID: tenantId || '<tenant-id>', DATABASE_URL: '<database-url>' }
      : { PESTO_API_KEY: token, DATABASE_URL: '<database-url>' };
    return JSON.stringify({ mcpServers: { pesto: { command: 'python', args: ['-m', 'pesto_server.stdio'], env } } }, null, 2);
  }
  function insecure(baseUrl) {
    try {
      const url = new URL(baseUrl);
      if (url.protocol !== 'http:') return false;
      const host = url.hostname.toLowerCase();
      if (host === 'localhost' || host === '127.0.0.1' || host.endsWith('.ts.net')) return false;
      const m = /^(\d+)\.(\d+)\.(\d+)\.(\d+)$/.exec(host);
      if (m && m.slice(1).every(part => Number(part) <= 255) && Number(m[1]) === 100 && Number(m[2]) >= 64 && Number(m[2]) <= 127) return false;
      return true;
    } catch (_) { return true; }
  }
  function isAdmin(tenant) { return !!tenant && tenant.key_scope === 'tenant'; }
  function showOnce() {
    let value = null;
    return { set(key) { value = key; }, get() { return value; }, clear() { value = null; } };
  }
  root.PestoHelpers = { snippets, insecure, isAdmin, showOnce };
})(typeof window === 'undefined' ? globalThis : window);
