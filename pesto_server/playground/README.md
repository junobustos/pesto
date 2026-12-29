# Pesto Playground

Start the local stack using the [quickstart](https://litica.org/pesto/docs/quickstart), create a local
API key, and open `/playground/`. No hosted account is required. Keys are validated
against `/tenant` and saved only in this tab's sessionStorage. A tenant-admin
key uses the private `default` agent and can mint a key for a named agent. A
bound key acts only as its agent, including when it mints a replacement key.
Disconnect removes
the saved key. The page always uses the server that serves it.

The graph, document ingestion, search explanations, namespaces, and key management
use the real HTTP endpoints documented at `/docs` when PESTO_API_DOCS is enabled.
Queued writes appear after processing finishes; acceptance alone is not persistence.

The playground requires a running Pesto server and a valid key. There is no
mock-data mode or hosted sign-in integration.

`js/api.js` owns network requests, `js/auth.js` manages the local key session, and
the panels share those interfaces. Existing
third-party notices remain in `vendor/cytoscape.min.js`.

The animated add stages are presentational; final reference frames, links, and
salience come from server add events.
Run `node --test tests/playground/*.test.cjs` to verify key-session behavior.

## Shared namespaces

Any agent with read access to a namespace can read every agent’s memories in it.
Private memories remain agent-scoped.
