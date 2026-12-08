# Third-party notices

Pesto is derived from Litica Core, copyright Litica, Inc. The Pesto application
source is released under the MIT License in `LICENSE`.
Preserve that notice.

| Component | License | Distribution |
|---|---|---|
| Cytoscape.js and its bundled notices | MIT | Vendored in `pesto_server/playground/vendor/cytoscape.min.js`; original notices are retained in that file |
| all-MiniLM-L6-v2 | Apache-2.0 | Downloaded from the [Sentence Transformers model repository](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2); weights are not committed here |
| Qwen2.5 7B Instruct | Apache-2.0 | Downloaded separately through [Ollama](https://ollama.com/library/qwen2.5:7b); not included in Pesto's image |
| Ollama | MIT | Separate upstream container or local installation |
| PostgreSQL | PostgreSQL License | Separate upstream pgvector container |
| pgvector | PostgreSQL License | Separate upstream pgvector container |

Python dependencies and their versions are listed in `pyproject.toml` and `pdm.lock`.
Their own licenses apply, and installed distributions retain upstream notices.
Before distributing release images, generate an SBOM and review transitive licenses,
including dependencies inside base images. This inventory is not a completed
transitive license audit. Replacement models may have different usage restrictions.

## Installed-image notice bundle

The license in `LICENSE` applies to Pesto's application source, not to the complete
container. Debian packages, CPython, installed Python distributions and vendored
libraries retain their respective copyrights, license texts and applicable
source/relinking obligations. Keep their original notices intact.

Before redistributing an image, run `scripts/collect_licenses.py` against that exact
image with a read-only root and an empty evidence mount. Ship its versioned,
SHA-256-indexed `manifest.json` and `files/` notice tree with the release; metadata
license labels alone do not replace upstream notices. Review missing files and
unknown/custom terms explicitly. The collector does not grant distribution rights.

See `docs/distribution-compliance.md` for bounded reproduction commands, inspected
image identity, unresolved notice evidence, and the exact Debian source acquisition
plan. Matching complete source, applicable build/patch/relinking materials, and
required notices must be prepared and distributed through a reviewed mechanism
before release. The metadata-only source planner does not download archives or
fulfill source obligations; this project is not making an unsupported written
source offer. A notice scan or successful test run is not legal clearance.
