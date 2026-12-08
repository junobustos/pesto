# Native notice/source evidence — bounded continuation

Scope: the existing arm64 reference image `sha256:070cbe0e40af796ba7df75694dacb2160c5ad9397d73b44b313c8251c60197d1`, not the final corrected image. `reference-image-elf.json` records hashes, DT_NEEDED, RPATH/RUNPATH and compiler comments without importing native packages. Those fields identify files and dynamic dependencies; compiler strings are not complete source/build attestations, and DT_NEEDED cannot expose static-link closure.

## Notices to retain and practical fulfillment

**Psycopg binary 3.3.3 uses LGPLv3.** Pesto uses this library; the library and its use are covered by the LGPL. Preserve its installed `psycopg_binary-3.3.3.dist-info/licenses/LICENSE.txt`, the GPLv3 text at `/usr/share/common-licenses/GPL-3`, the LGPL text, attribution and any upstream notices. Do not impose terms restricting library modification or reverse engineering for debugging those modifications. The installed extension dynamically needs hashed `libpq-a31dfdb3.so.5.18`, resolved through `$ORIGIN/../psycopg_binary.libs`; replacing a bare system `libpq.so` alone therefore is not a demonstrated replacement mechanism.

`sources/psycopg-3.3.3.tar.gz` and `sources/psycopg_c-3.3.3.tar.gz` are exact checksum-verified upstream source candidates with extracted LGPL texts. They are **not** represented as complete corresponding source for the binary wheel and all bundled libraries. `psycopg-3.3.3-upstream/` includes commit-pinned build/strip/copy scripts. The continuation below associates publisher build records and installed auditwheel SBOMs with the exact wheel: PostgreSQL 18.0, OpenSSL 3.5.4, and AlmaLinux libxcrypt 4.1.1-6.el8, including the additional distro libraries bundled alongside them. It acquires their matching source candidates rather than guessing from hashed filenames.

The recovered replacement procedure was independently rerun against the unchanged reference image with network disabled and read-only mounts. It modifies the Python package overlay and replaces the actual hashed libcrypt dependency with a different Debian libcrypt; import, escape-string and crypt smoke checks pass. This is an exercised compatible-library replacement, **not a native source rebuild**, database test or full application acceptance. Actual source payload files are acquired outside the repository and indexed below; this does not establish that the final release channel has delivered them.

**GCC runtime libraries:** the copied NumPy/SciPy notices identify libgfortran as GPLv3-or-later with GCC Runtime Library Exception 3.1; scikit-learn COPYING identifies bundled libgomp and reproduces the exception. The inspected image also has Torch `libgfortran.so.5` and `libgomp.so.1`. Preserve all original wheel LICENSE/NOTICE/COPYING trees, full applicable GPL/exception texts and their attributions. Do not report these libraries as bare GPL automatically relicensing Pesto; the exception grants additional permission for qualifying combinations. Conversely, do not use the exception as blanket clearance for redistribution of runtime-library binaries themselves. The installed scikit-learn auditwheel SBOM identifies libgomp 8.5.0-28.el8_10.alma.1, and its exact GCC SRPM is acquired below with source/patch lookaside verification. These wheel-vendored files are not fulfilled by the Debian source plan merely because Debian also ships similarly named libraries. NumPy/SciPy/Torch runtime source-build identities remain unproven where no installed SBOM identifies them; mixed or absent compiler comments are not substituted for that evidence.

**Permissive native notices:** keep the installed Torch, NumPy, SciPy, Pillow, cryptography and other native-wheel notices already collected. No additional source-delivery requirement is inferred solely from a Rust/C/C++ implementation. The tokenizers supplement adds its exact Apache text and checksum-verified locked native-crate notice files for Oniguruma/onig_sys, esaxx-rs and spm_precompiled. A Cargo lockfile is not proof of actual static inclusion or a complete linker attestation; no full transitive Rust audit was performed or claimed.

## CPython/base provenance

`cpython-3.13.18/provenance.json` records the old image ID/layers, Python source URL/SHA-256/signing-key metadata from image configuration, build history and installed-license hash. The installed license and exact upstream `v3.13.18` LICENSE match byte-for-byte. Retain that notice. No CPython source archive or signature was downloaded/verified; do not call the history a signed upstream attestation. The currently local mutable `python:3.13-slim` has a different layer prefix from the reference image. Record the actual final base digest/build provenance rather than assigning that mutable tag's current digest retrospectively. No separate CPython source-delivery duty is asserted from these permissive notices alone.

## Models and release status

No model was downloaded, redistributed or inspected here. If the released artifact later includes embedding/tokenizer/model files or cached weights, preserve their exact revision/license/NOTICE and check their distribution conditions; separately downloaded Ollama/model artifacts are not relicensed by Pesto. This task does not authorize new model downloads or expand the inventory.

This native-asset freeze supplies the concrete evidence and bounded source payload described below. Unresolved technical coverage is listed explicitly, rather than treating retrievable source/build evidence as a deferred human task. Final-image/source-channel integration and recollection are outside this worker's ownership and have not been performed here.

## Primary terms used with the installed evidence

- LGPLv3 sections 0 and 4: https://www.gnu.org/licenses/lgpl-3.0-standalone.html
- GCC Runtime Library Exception 3.1: https://www.gnu.org/licenses/gcc-exception-3.1.html
- GCC exception rationale/FAQ: https://www.gnu.org/licenses/gcc-exception-3.1-faq.html

These identify primary terms, not third-party legal clearance. Exact upstream artifact URLs, pinned commits, hashes and limitations are in the adjacent provenance JSON files.

## Native fulfillment freeze — 2026-11-09

### Exact identities and acquired payload

`publisher-build-evidence-20261109/` retains installed auditwheel SBOMs,
PyPI wheel metadata/comparison, publisher run/workflow records, pinned build
scripts, AlmaLinux packaging inputs and the libxcrypt source RPM. The historical
manifest records failed GCC tag lookups; the source continuation recovered the
packaging inputs at GCC commit `6988efa6f931cad0cd7b4c809c3cd612d7538369`.
The acquisition script now uses that working immutable commit.

`native-fulfillment-20261109/source-provenance.json` indexes **15 verified
sidecar files, 171,464,416 bytes**, at
`<scratch>/pesto-native-sources-20261109/`.
This includes ten source archives/SRPMs and five checksum/packaging records.
A resumed run rehashed every record, transferred zero bytes and reported no
acquisition failures. The bulky archives remain outside git and the app image.

| Matching source artifact | SHA-256 |
| --- | --- |
| `postgresql-18.0.tar.bz2` | `0d5b903b1e5fe361bca7aa9507519933773eb34266b1357c4e7780fdee6d6078` |
| `openssl-3.5.4.tar.gz` | `967311f84955316969bdb1d8d4b983718ef42338639c621ec4c34fddef355e99` |
| `gcc-8.5.0-28.el8_10.alma.1.src.rpm` | `c94dbbd2cd6d5d01a5a6822ea18f8ce34942c25a80e17b4682d547d5e652dbd0` |
| `publisher-build-evidence-20261109/libxcrypt-4.1.1-6.el8.src.rpm` | `3c492b21903329f611e7945134ed851beb2f8a38a2909109fb94c5fa20ae08bb` |

The sidecar additionally contains the exact auditwheel-SBOM source package
versions for OpenSSL **1.1.1k-14.el8_6**, krb5 **1.18.2-32.el8_10**,
e2fsprogs **1.45.6-7.el8_10**, libselinux **2.9-10.el8_10**, keyutils
**1.5.10-9.el8**, cyrus-sasl **2.1.27-6.el8_5**, and pcre2
**10.32-3.el8_6**. These are not substituted for publisher-built OpenSSL 3.5.4:
both OpenSSL generations actually occur in the wheel's dependency closure.

`native-fulfillment-20261109/srpm-members-and-lookaside-verification.json`
lists all nine source RPMs' members, including their specs, source inputs and
patches. GCC and libxcrypt lookaside SHA-1 metadata were checked against the
actual SRPM payload members; extracted specs are retained beside that report.
SHA-1 correspondence is packaging evidence, not signature authentication.
PostgreSQL/OpenSSL release-archive digests were checked against publisher
checksum/digest metadata. Every saved source and publisher manifest record was
independently SHA-256 rehashed during this continuation.

### Recovered replacement and actual runtime

`native-fulfillment-20261109/replacement-result.json` preserves the original
successful report (SHA-256
`fe7bcda4e8725fb2d19fd243d80dde4b44c9d1d2c20e4619bad39e674df079e3`).
`recovered-verification.json` independently rechecks all **27 original reference
files** and reruns the existing overlay without overwriting that original
report. The modified-package marker, different libcrypt at the actual hashed
pathname, native loaded-file hash checks, escape-string smoke, and direct
replacement crypt call all pass. The original overlay remains at
`<scratch>/pesto-native-replacement-20261109c/`.

`reference-runtime-versions.json` records a separate read-only, network-disabled
probe: binary psycopg reports libpq **180000** (PostgreSQL 18.0), and the two
bundled libcrypto files report **OpenSSL 3.5.4** and **OpenSSL 1.1.1k FIPS**.
No database, personal data, model, native build/install or app-image mutation
was used. The replacement smoke is deliberately narrower than a native rebuild
or full Pesto acceptance.

Reproduce the recovered test without a new build:

```sh
python scripts/native_fulfillment_probe.py \
  --image sha256:070cbe0e40af796ba7df75694dacb2160c5ad9397d73b44b313c8251c60197d1 \
  --output <scratch>/pesto-native-replacement-20261109c \
  --verify-existing
python third_party/native-notices/native-fulfillment-20261109/test_acquisition.py -v
```

The seven offline downloader regression tests pass (unsafe/unindexed targets,
HEAD size and free-space rejection, checksum cleanup, transfer-cap accounting,
verified resume/redacted redirects, and request-identity mismatch). The three
owned scripts and the regression test pass Ruff check and format checks;
`scripts/check_release.py` passes. Acquisition enforces a 128 MiB per-response
cap, 192 MiB per-invocation transfer cap and 5 GiB disk floor, checking archive
HEAD size before download. Redirect query/fragment parameters are not retained.

### Precise remaining technical coverage

- **Other GCC runtimes are not source-build identified.** Installed NumPy,
  SciPy and Torch dist-info trees contain no SBOM JSON. The existing ELF hashes
  and compiler comments are preserved in `gcc-runtime-identities.json`.
  Stripped libgfortran files have no compiler comments; Torch libgomp has both
  GCC 13.3.0 and Red Hat 8.5.0-28 comments. Neither fact proves a unique runtime
  source package, patches or configuration. The scikit-learn SBOM's exact GCC
  SRPM must not be declared matching all those different binaries.
- **Publisher source identities are stronger than build reproducibility.**
  Release sources, distro specs/patches, wheel SBOMs and publisher workflow
  inputs are acquired, but no native source build was allowed or performed.
  The records do not establish a bit-reproducible wheel, complete static-link
  closure, or the complete historical compiler/container environment.
- **Authenticity scope is limited.** HTTPS/checksum/lookaside correspondence was
  verified; RPM/OpenSSL/PostgreSQL release signatures were not authenticated.
  This is not a signed provenance chain or legal clearance.
- **Delivery/integration is not represented as complete.** The indexed sidecar
  is a local source payload, not proof of recipient delivery. The parent
  integration owns the actual source release and final-image recollection;
  no final image was built or modified by this native worker.

