# Notice supplements in the image

These files supply upstream license texts that some installed distributions
do not ship as standalone notice files. They do not change package metadata
or install Python packages.

## Image copies

The Dockerfile copies the exact upstream texts into each distribution's
`licenses/` directory, then copies the supplement trees so the license
collector can preserve them:

```dockerfile
COPY third_party/python-notices/dnspython-2.9.0/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/dnspython-2.9.0.dist-info/licenses/LICENSE
COPY third_party/python-notices/fastmcp-slim-3.4.10/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/fastmcp_slim-3.4.10.dist-info/licenses/LICENSE
COPY third_party/python-notices/loguru-0.7.3/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/loguru-0.7.3.dist-info/licenses/LICENSE
COPY third_party/python-notices/py-key-value-aio-0.4.4/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/py_key_value_aio-0.4.4.dist-info/licenses/LICENSE
COPY third_party/python-notices/tokenizers-0.23.3/sdist/tokenizers-0.23.3/tokenizers/LICENSE /app/.venv/lib/python3.13/site-packages/tokenizers-0.23.3.dist-info/licenses/LICENSE
COPY third_party/python-notices/ /app/THIRD_PARTY_NOTICES.supplement/python/
COPY third_party/native-notices/ /app/THIRD_PARTY_NOTICES.supplement/native/
```

`.dockerignore` is an allowlist. These exceptions keep the notice trees in
the build context:

```dockerignore
!third_party/
!third_party/python-notices/
!third_party/python-notices/**
!third_party/native-notices/
!third_party/native-notices/**
```

## What the supplements contain

- `python-notices/`: upstream LICENSE texts for dnspython 2.9.0, fastmcp-slim
  3.4.10, loguru 0.7.3, py-key-value-aio 0.4.4, and tokenizers 0.23.3, plus
  tokenizers native-crate notices.
- `native-notices/`: CPython, psycopg, and related native license texts,
  source candidates, and build materials. See
  [native-notices/README.md](native-notices/README.md).
- `SHA256SUMS`: checksums for the indexed notice files. Verify with
  `cd third_party && shasum -a 256 -c SHA256SUMS`.

Collect notices from the built image with `scripts/collect_licenses.py`.
Preserve installed wheel notice trees. Do not replace them with these
supplements.
