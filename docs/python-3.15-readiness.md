# Python 3.15 readiness (draft audit)

The image and lockfile remain on Python 3.13. On 2026-11-24 an index audit of
locked package versions found no Python 3.15-compatible Linux or macOS wheel
for the versions below. This is a preliminary wheel inventory, not proof that
all other packages work on every target or that a full 3.15 resolution passes.

| Package | Locked version |
| --- | --- |
| asyncpg | 0.31.0 |
| cffi | 2.0.0 |
| greenlet | 3.3.2 |
| lxml | 6.1.1 |
| markupsafe | 3.0.3 |
| numpy | 2.4.4 |
| psycopg-binary | 3.3.3 |
| pydantic-core | 2.41.5 |
| pyyaml | 6.0.3 |
| regex | 2026.4.4 |
| rpds-py | 0.30.0 |
| scikit-learn | 1.8.0 |
| scipy | 1.17.1 |
| torch | 2.10.0 |
| watchfiles | 1.1.1 |

The PyTorch CPU index also had no `torch==2.10.0+cpu` CPython 3.15 wheel.
The Docker build bootstraps `pdm[locked]==2.26.6`, which pins `msgpack==1.1.2`;
that version has no CPython 3.15 wheel on PyPI. `msgpack` is a build-tool
bootstrap dependency, not a package in the application lockfile. Newer
msgpack releases do have CPython 3.15 wheels, but upgrading the bootstrap stack
requires separate validation. The Windows-only `pywin32` lock entry was not
classified as a Linux/macOS blocker.

The inventory checked wheel interpreter and ABI tags, not the complete
platform marker graph or PDM's transitive bootstrap dependencies. Recheck wheel
and metadata availability against the actual target images, resolve conditional
dependencies, then parameterize the Dockerfile paths, update image tests and CI,
relock, and run the full 3.15 image and test checks before changing the default.
