/* API-key sessions stay in this browser tab and are never put in a URL. */
(function (P) {
  "use strict";
  const STORAGE_KEY = "pesto-session-key";

  P.keySession = function ({ storage, createClient }) {
    function disconnect() {
      try { storage.removeItem(STORAGE_KEY); } catch (_) { /* storage disabled */ }
    }

    async function connect(value) {
      const key = value.trim();
      if (!key) throw new Error("Enter your API key.");
      const client = createClient(key);
      const tenant = await client.getTenant();
      try { storage.setItem(STORAGE_KEY, key); } catch (_) { /* memory-only */ }
      return { client, tenant };
    }

    async function restore() {
      let key;
      try { key = storage.getItem(STORAGE_KEY); } catch (_) { return null; }
      if (!key) return null;
      try {
        return await connect(key);
      } catch (error) {
        if (error.status === 401 || error.status === 403) disconnect();
        throw error;
      }
    }

    return { connect, restore, disconnect };
  };
})(window.Playground);
