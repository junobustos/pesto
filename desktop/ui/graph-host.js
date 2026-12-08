/* The playground graph module expects this object before it loads. */
(function (root) {
  'use strict';
  root.Playground = root.Playground || {};
  root.Playground.DOMAINS = [
    'goals',
    'entities',
    'emotional_valence',
    'temporal_scope',
    'constraints',
  ];
})(typeof window === 'undefined' ? globalThis : window);
