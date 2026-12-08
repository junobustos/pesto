/* A local model command acts on the desktop machine, never on a remote profile. */
(function (root) {
  'use strict';
  function mayManageLocalModel(profile) {
    if (!profile || profile.kind !== 'local') return false;
    try {
      const url = new URL(profile.base_url);
      return (url.protocol === 'http:' || url.protocol === 'https:') &&
        (url.hostname === 'localhost' || url.hostname === '127.0.0.1') &&
        !url.username && !url.password;
    } catch (_) { return false; }
  }
  root.mayManageLocalModel = mayManageLocalModel;
})(typeof window === 'undefined' ? globalThis : window);
