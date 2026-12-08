# Security

Pesto is currently a pre-release local application. No released version has a
completed security review yet. Security fixes will target the latest release.

Do not put vulnerabilities, credentials, database dumps, or private memory text in
public issues. Once this repository is published, use GitHub's **Security → Report
a vulnerability** private reporting feature. Maintainers must enable it before
publication. If it is unavailable, request a private reporting channel without
disclosing the vulnerability. No response-time SLA is currently offered.

The default Compose file publishes only the application on `127.0.0.1`; PostgreSQL
and Ollama are internal. API keys control tenant access and are stored hashed in
the database. A key is either bound to one agent or is a tenant-admin key that
may act as any agent in that tenant; keys created before binding remain
tenant-admin keys. The playground keeps a key in sessionStorage until disconnect or
tab closure. Anyone controlling the browser profile or Docker daemon can access
local credentials/data; this is not encryption at rest.

Do not expose the default stack to the internet. Remote deployments require TLS,
network restrictions, managed credentials, and a separate operational review.
HTTP clients authenticate with X-API-Key. Hosted sign-in and remote admin
provisioning are not supported; create the initial key with the local script.
A bound key that deletes or traces a memory by id is limited to that agent's
rows. Another agent's id gets the same not-found response as an unknown id.
The stdio MCP server does not read `X-API-Key`. It starts only with
`PESTO_API_KEY` (the same tenant, rate limit, and agent binding as HTTP) or
with `PESTO_STDIO_AUTH=local`, which restores unauthenticated access for a
trusted local process.

If a credential is exposed, revoke or rotate it first, then remove it from source,
history, build caches, logs, and published artifacts as appropriate. Deleting a
file from the latest commit or image layer does not erase earlier copies.
