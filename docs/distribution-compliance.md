# App-image distribution compliance

## Status and scope

**Not cleared for public distribution.** This document records installed-file evidence and a proposed direct-source delivery mechanism, not legal approval, a completed source distribution, or a written source offer. Pesto's license does not relicense Debian, CPython, Python wheels, vendored code, or models. The 2026-11-09 security decision's 230 SBOM records and 23 missing-license records are scanner evidence, not 230 independently installed Python distributions or proof of infringement.

The reference image is `pesto:arm-closure-20261108`, image ID `sha256:070cbe0e40af796ba7df75694dacb2160c5ad9397d73b44b313c8251c60197d1`. All results below concern that existing image only. They must be regenerated for the corrected final image; removing pip/setuptools and their vendors changes the closure. Ollama, separately supplied models, PostgreSQL and any separately distributed artifacts need their own inventories and terms. Do not import, download, or assume model licenses through this collector.

## Collector and manifest contract

`scripts/collect_licenses.py` uses only Python's standard library. Default collection is offline and does not import installed packages, call package managers, run binaries, or extract archives. It inventories installed dpkg status records with binary version, architecture and exact Debian source name/version (including epoch and binNMU distinction); Python dist-info metadata in the app venv, base site-packages and Debian dist-packages; nested vendored dist-info; and pinned `vendor.txt` entries. Vendor path associations are evidence candidates, not identity or legal clearance. A stale vendor pin can remain even if the code is absent.

It preserves full discovered license/notice trees, Debian package copyright files and common licenses, wheel-declared `License-File` paths, RECORD-owned notices, vendored notices, metadata/RECORD/WHEEL/INSTALLER evidence, OS/apt configuration, and available CPython runtime notices. Each copied file records its image-root source path, bundle path, byte length and SHA-256; each component retains version, metadata declarations and review status. The manifest's `source_packages` list is the canonical source-planner input. Metadata labels are not substituted for missing license texts. Unowned notices are preserved without inventing package ownership.

Symlinks are resolved within the supplied image root, including absolute links; escapes, cycles/excessive depth, missing and nonregular files are rejected or explicitly recorded as issues. The output must be an empty real directory. The default 48 MiB cap includes both copied files and manifest, checks file size before reading, and fails rather than silently truncating. A failed run can leave a partial output: discard it, use a fresh directory and do not publish it. `issues == []` means no collection error, not full legal evidence or clearance; inspect empty `license_files` and every component's review status separately.

## Reproduce bounded evidence

Create an empty host scratch directory, retain at least 5 GiB free, and substitute the exact release image ID obtained with `docker image inspect`. Use a fresh output name each run:

```sh
docker run --rm --read-only --network none --entrypoint python \
  --mount type=bind,src="$PWD/scripts/collect_licenses.py",dst=/collector.py,readonly \
  --mount type=bind,src="$EVIDENCE",dst=/evidence \
  "$IMAGE" /collector.py --output /evidence/licenses --image-id "$IMAGE_ID"
```

The observed bundle is below 50 MB; the default cap is 48 MiB including the manifest. The image remains read-only; only the host evidence mount is writable. No model, install, image build or source-archive download is needed.

The 2026-11-09 reference evidence is under `<scratch>/pesto-license-evidence-20261109/final-verified-bundle`. It contains **229 component records: 87 Debian, 124 Python metadata records, 18 pinned vendor records; 894 copied files; 8,281,965 total bytes including manifest; zero collection issues**. All copied sizes and SHA-256 values were independently checked against the manifest. Manifest SHA-256: `b391dad750cfc08d3891e9fd57e8ae0e512d59893ebd8815c22b22ee4a9a90fc`. These component counts are not expected to equal the scanner's OS/layer-aware 230-record SBOM.

Six components have no associated standalone license file in the installed image: `dnspython 2.9.0`, `fastmcp-slim 3.4.10`, `loguru 0.7.3`, `py-key-value-aio 0.4.4`, `tokenizers 0.23.3`, and pip's pinned vendor `setuptools 70.3.0`. Metadata/classifiers remain copied but are not complete notices. Obtain the exact upstream wheel/sdist notices with provenance and hashes, or prove the component absent from the final closure. Do not manufacture a generic MIT/Apache text as a replacement for upstream attribution. A Debian OS identity record is not a separately licensed code package; preserve `/etc/os-release` and review the actual installed packages.

## Matching Debian source: authenticated sidecar and reconstruction verified

On the host, explicitly opt into small metadata requests (not inside offline collection):

```sh
python3 scripts/collect_licenses.py \
  --plan-sources "$EVIDENCE/licenses/manifest.json" \
  --output "$EVIDENCE/source-metadata"
```

The planner tries exact Debian pool `.dsc` metadata, then Debian snapshot metadata when necessary. It rejects a `.dsc` whose source identity/version differs from dpkg evidence, retains invalid source tokens unresolved rather than repairing them, and records each source artifact's URL, exact filename, byte size and SHA-256 from `Checksums-Sha256`. It saves every accepted `.dsc`, its SHA-256, and the input manifest SHA-256. It does not fetch source archives, validate OpenPGP signatures, or establish corresponding-source completeness. Network failures/unavailable versions remain explicit unresolved records. The `.dsc` sources themselves and their hashes must be retained; HTTPS and self-consistent hashes alone are not authenticated Debian provenance.

For this image the plan resolves **61 exact Debian source packages**, with **zero unresolved metadata records** and **132 unique source artifacts totaling 313,157,684 bytes (298.65 MiB)**. This intentionally includes all installed Debian source families, a conservative superset of GPL/LGPL families rather than an unverified license classifier. Accepted `.dsc` files occupy 198,089 bytes. Canonical plan: `<scratch>/pesto-license-evidence-20261109/release-source-metadata/source-plan.json`, SHA-256 `c4333548ae8a62d261ba90de0dd0caadede3ac226155870d12d7a47a7a94ca3d`. Its input manifest hash matches the bundle above. It records every artifact hash and URL; retain this file with the release, not merely this summary. This describes the original reference plan; source downloading, authentication, deterministic assembly and full reconstruction subsequently completed as recorded below.

Example exact `bash` source identity is `bash 5.2.37-2` (not the installed binary's binNMU version). Planned artifacts:

| Filename | Bytes | SHA-256 |
|---|---:|---|
| `bash_5.2.37.orig.tar.xz` | 5,600,932 | `370704c9c859f4060b7df19055e43bb9b5fa09d887699cf6ba87885c5485d36a` |
| `bash_5.2.37-2.debian.tar.xz` | 88,360 | `42e03ef523258b61fa765b8c9719d7bf461f2a274260d07fbe45ca7e4627923a` |

### Completed sidecar and recovered reconstruction evidence (2026-11-09)

Evidence root: `<scratch>/pesto-license-evidence-20261109/source-sidecar` (paths below are relative to it). Recovery verified the already completed run; it did not rerun reconstruction, install tools, download sources, execute package build/maintainer code, or build an app image.

- `pesto-debian-sources-reference-plus-zlib-security.tar` and `pesto-debian-sources-reproducibility.tar` are each **337,274,880 bytes**, SHA-256 **`9a338474d571798cbe1386e1f3775ac927b58033004d2741dd12fd96c1093434`**. Complete byte comparison and streamed member verification passed: **1,947 members / 1,240 regular files**, including the checksum index; **1,239 indexed tree files** matched. Neither archive was changed.
- The augmented bundle retains all **61 reference identities**, removes none, and adds only **zlib `1:1.3.dfsg+really1.3.1-1+deb13u1`**. Original zlib `1:1.3.dfsg+really1.3.1-1` is still included. There are **62 identities / 196 source files**. Unique compressed source artifacts increase from **132 / 313,157,684 bytes** to **133 / 313,175,520 bytes**: **17,836 additional unique archive bytes**, excluding metadata. This exceeds the original source-archive ceiling and remains an explicit release-owner budget decision, not an asserted approval. This is a reference-plus-security-delta bundle, not a final-image inventory.
- Offline replay authenticated retained trixie, trixie-security and trixie-updates InRelease/Sources indexes using `gpgv`, checked exact signed-source identity/artifact bindings, and verified all **196 source files and 894 reference notice files**. The independently image-extracted keyring's recorded SHA-256 is `506b815cbb32d9b6066b4a2aa524071e071761e7e7f68c3ac74f3061ba852017`. Recipient trust in this keyring must still be independently established. No independent maintainer `.dsc` or upstream `.asc` signature-validation claim is made.
- `reconstruction-execution-v2.json` and `reconstruction-results-v2.jsonl` cover **62 unique exact identities, all successful**. All **62 retained log hashes** were recomputed, checked against both reports, and matched identity-verification and owned-tmpfs cleanup markers. Exact `.dsc` identities/hashes and artifact closure were independently rebound and rehashed. Actual Debian `dpkg-source -x` reconstruction/patch application succeeded, including **452 recorded quilt patch applications**; this is no longer merely structural archive inspection. It does not prove a reproducible binary build or correspondence to a future final image.
- The recovered worker trace records the successful run at **08:59:18–08:59:52 on 2026-11-09** (trace clock). It used existing source tooling with `dpkg-source` **1.21.23**, the retained runtime image ID `sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8`, network disabled, read-only input, **805,306,368-byte tmpfs** and **1,073,741,824-byte memory limit**. This runtime is not the reference/final Pesto image. The worker's later failure was a provider rate limit, not a failed 62-source reconstruction. The earlier non-v2 attempt failed before the tooling path was corrected; its evidence was preserved.
- `disk-monitor-reconstruction-v2.jsonl` has **159 samples**, minimum **7,286,603,776 free bytes**, above the **5,368,709,120-byte floor**. Separately, the original monitor's **4,563,218,432-byte historical breach** and marker remain preserved; the historical keep-above-floor criterion is **not met**. Later successful runs do not erase it. The archive-stage monitor separately recorded 266 samples and minimum 7,587,778,560 bytes.
- `reconstruction-recovery-verification.json` records the independent recovery, all per-result/log evidence, archive inventory and report/script hashes. Execution report SHA-256: `a584898f5bb245d585d097cfd05e2bb892cc439fafd9d27add118ef3e43572f6`; results JSONL: `9379bb0bfef2eab4b007743c0dad061dc1bf863e4d785ebf1d4be1dc2049c543`; successful-run monitor: `1b5104339736e7231fde9bde0f3302fd6a79baad41545f63cb43077fd2815ea2`. The retained archive's README/readiness/offline status predates reconstruction and Ruff availability; these external reports supersede those stale statuses without repacking or rewriting historical evidence.
- Repository `scripts/assemble_debian_sources.py` and `tests/unit/test_assemble_debian_sources.py` pass the targeted **8 unit tests**, Ruff check and Ruff format check using existing `<home>/Projects/litica-core/.venv/bin/python` and `ruff`. Release scanner found **zero findings in 294 files** at recovery time. Later unrelated concurrent edits may change that scan count.

**Remaining gates:** corrected final-image collection and binary/source/notice reconciliation (including fixed zlib); native/wheel source/build and recipient replacement/relinking closure; release-owner treatment of the historical disk incident and 17,836-byte budget delta; applicable legal/security review; actual versioned source-and-notice delivery alongside the binary and tested recipient access. No public-distribution clearance is granted.

### Reproduction and delivery procedure (retain completed evidence)

The following describes the mechanism and future release steps; steps 1–5 have supporting reference-plus-delta evidence above, not approval to repeat downloads/reconstruction or proof of final-image correspondence.

1. Parent/release-owner approval is required before downloading the 313,157,684 bytes. Recheck free disk first and keep the 5 GiB floor; reserve extra room before extraction or rebuilding. No extraction/rebuild is required merely to assemble the compressed source sidecar. Do not assume installed or compressed sizes bound build-space usage.
2. Authenticate `.dsc` signatures using a trusted, independently obtained Debian archive-maintainer keyring and verify the expected signer/metadata provenance; where that is unavailable, authenticate exact files against signed Debian archive metadata and record the verification. Fail closed on mismatch. The current planner marks signatures unverified.
3. For each `source_packages[]` entry in `source-plan.json`, create a separate source-package/version directory. Fetch exactly its `artifacts[]` URLs over HTTPS with bounded timeout/retries, stream to a temporary file, enforce the recorded size during transfer, verify SHA-256 and exact final byte length, then atomically rename to the recorded filename. Reject path separators/traversal and collisions; preserve original names. Deduplicate storage only by hash plus size, never by basename. Save the corresponding `.dsc` alongside its referenced artifacts. Never run downloaded code as part of collection.
4. Build a deterministic source sidecar from these directories, the verified plan, the license manifest and notice bundle, a checksum index, and a README mapping every installed Debian binary/version to its exact source name/version. Preserve Debian orig tarballs, Debian patch tarballs and all other `.dsc` artifacts; do not replace them with upstream latest or a GitHub tag. Verify all checksums again after assembly and record the sidecar checksum and image digest.
5. Validate with Debian source tooling in a separate resource-approved environment that each `.dsc` can reconstruct its source tree, includes packaging patches/build scripts, and corresponds to the shipped binary provenance. Retain any additional local patches/build scripts/configuration and required installation information. Debian sources alone do not establish provenance for non-Debian-built CPython, wheel-vendored native libraries, static libraries or modified components. Establish these separately before declaring the sidecar complete.
6. Distribute the actual checked complete source and applicable notices **alongside the binary image**, with equally accessible versioned links at its download location. Keep release artifacts and mapping available together; test recipient access. This proposal does not rely on a bare third-party URL or an unsupported written offer. A reviewer must select and document the applicable GPL/LGPL provision for each covered component before release.

For GPL/LGPL review use the actual copied `files/usr/share/common-licenses/{GPL-2,GPL-3,LGPL-2.1,LGPL-3}` and package-specific copyright/exception texts as the primary evidence. Check source completeness, required attribution, modifications and applicable exceptions rather than treating scanner `restricted`/`unknown` categories as automatic incompatibility. Review LGPL replacement/relinking and reverse-engineering permissions for the actual dynamic/static linkage; do not assume every wheel or native library uses replaceable shared linking. Assess installation-information requirements when applicable. Copied common license texts do not prove a particular package uses all of them.

## Python/native/model notice continuation (2026-11-09)

The five direct missing upstream texts are now supplied under `third_party/python-notices/`: dnspython 2.9.0 (BSD), fastmcp-slim 3.4.10 (Apache-2.0), loguru 0.7.3 (MIT), py-key-value-aio 0.4.4 (Apache-2.0), and tokenizers 0.23.3 (Apache-2.0). These are preserved upstream texts, not synthesized licenses. Exact PyPI artifacts, extracted members and commit-pinned upstream files have SHA-256/URL provenance. `reference-image-file-verification.json` independently hashes all 608 hashed wheel-owned installed files across the five distributions; all matched the downloaded exact wheels. This concerns the old reference image only. The old image still contains setuptools 82.0.1; removal of that distribution and old tool vendors remains a final-image check.

`third_party/NOTICE-INTEGRATION.md` gives the seven exact Dockerfile COPY additions and the existing collector invocation. No collector change is required: put the five texts under their actual dist-info `licenses/` directories for component association, and preserve both supplement trees under `/app/THIRD_PARTY_NOTICES.supplement/`, which its existing recursive glob collects. Supplements are about 1 MiB, not model payloads. Verify their tracked build-context presence and recollect the corrected image into a new empty evidence directory. Do not reuse the old manifest or treat the parent-reported final dependency manifest as final image-license evidence.

`third_party/native-notices/README.md` records the bounded native findings and fulfillment route. Exact psycopg/psycopg-c 3.3.3 source candidates and commit-pinned build scripts are supplied, **not** a completed corresponding-source attestation for psycopg-binary or its bundled libraries. The observed LGPL extension uses hashed libpq through a wheel-relative loader path; source/build identity and a demonstrated recipient replacement/relink route remain release-owner requirements. Exact GCC-runtime source/build identification and the applicable exception/distribution route remain unresolved for wheel-vendored runtimes; Debian sources do not automatically cover them. Existing wheel notices must remain intact. Tokenizers additionally has checksum-verified locked native-crate license supplements; no complete static-link attestation is claimed.

`third_party/native-notices/cpython-3.13.18/` supplies the installed/upstream byte-identical license and image source-checksum/build-history provenance. No CPython source archive/signature was fetched or authenticated; the mutable local base tag does not match the reference layer prefix. Record actual final-base provenance rather than retroactively assigning that tag's current digest. No separate CPython source-delivery duty is asserted from its permissive notices alone.

No model artifact was downloaded or inspected; separately supplied models/Ollama remain outside this supplement. Human release decisions still needed are acceptance of matching native source/build provenance, recipient replacement/source-delivery fulfillment and the actual source payload. This continuation resolves the five missing direct notice assets; it does not supersede final-image verification or grant legal clearance. The Debian source plan below is unchanged.

## Final-image integration gates

- Resolve all six missing-file cases above and reconcile all 23 scanner missing records plus custom/unknown/exception terms using actual bundled texts; record reviewer decisions, not invented rights. Vendor name-based notice associations require identity/content review. Verify removed tools and their vendors are truly absent in the corrected image rather than silently closing old records.
- Establish CPython/base-image build provenance and source obligations separately from dpkg. Audit Torch/tokenizers and other native wheels' bundled libraries and static-linking/source requirements; a recursive notice scan cannot infer those build relationships.
- After security remediation, collect again from the exact final image ID. Stage the resulting notice bundle and authenticated, complete source sidecar as release artifacts. If notices must also live inside the image, integrate in the build and repeat final-image inventory; mounting evidence onto an old image does not alter it. Dockerfile/lock/manifest integration is intentionally not performed by this change.
- Publish neither image nor legal-clearance assertion until missing texts, applicable source/relinking obligations, provenance, authenticated checksums, reviewer sign-off, and existing security gates are satisfied. The source plan is evidence preparation, not fulfillment.

## Exact Debian source inventory

The following table is generated directly from the inspected image's source plan. All corresponding artifact URLs, byte lengths and SHA-256 values are in the canonical plan identified above. Installed values, including epochs, are preserved; masked values from the older scanner report were not guessed or repaired.

| Source package | Exact source version |
|---|---|
| acl | `2.3.2-2` |
| adduser | `3.152` |
| apt | `3.0.4` |
| attr | `1:2.5.2-3` |
| audit | `1:4.0.2-2+deb13u1` |
| base-files | `13.8+deb13u7` |
| base-passwd | `3.6.7` |
| bash | `5.2.37-2` |
| bzip2 | `1.0.8-6` |
| ca-certificates | `20250419+deb13u1` |
| cdebconf | `0.280` |
| coreutils | `9.7-3` |
| dash | `0.5.12-12` |
| db5.3 | `5.3.28+dfsg2-9` |
| debconf | `1.5.91` |
| debian-archive-keyring | `2025.1` |
| debianutils | `5.23.2` |
| diffutils | `1:3.10-4` |
| dpkg | `1.22.22` |
| findutils | `4.10.0-3` |
| gcc-14 | `14.2.0-19` |
| gdbm | `1.24-2` |
| glibc | `2.41-12+deb13u4` |
| gmp | `2:6.3.0+dfsg-3` |
| grep | `3.11-4` |
| gzip | `1.13-1+deb13u1` |
| hostname | `3.25` |
| init-system-helpers | `1.69~deb13u1` |
| libbsd | `0.12.2-2` |
| libcap-ng | `0.8.5-4` |
| libcap2 | `1:2.75-10+deb13u1` |
| libffi | `3.4.8-2` |
| libmd | `1.1.0-2` |
| libseccomp | `2.6.0-2` |
| libselinux | `3.8.1-1` |
| libsemanage | `3.8.1-1` |
| libsepol | `3.8.1-1` |
| libxcrypt | `1:4.4.38-1` |
| libzstd | `1.5.7+dfsg-1` |
| lz4 | `1.10.0-4` |
| mawk | `1.3.4.20250131-1` |
| ncurses | `6.5+20250216-2` |
| netbase | `6.5` |
| nettle | `3.10.1-1` |
| openssl | `3.5.7-1~deb13u3` |
| pam | `1.7.0-5` |
| pcre2 | `10.46-1~deb13u3` |
| perl | `5.40.1-6+deb13u1` |
| readline | `8.2-6` |
| rust-sequoia-sqv | `1.3.0-3` |
| sed | `4.9-2+deb13u1` |
| shadow | `1:4.17.4-2` |
| sqlite3 | `3.46.1-7+deb13u2` |
| systemd | `257.13-1~deb13u1` |
| sysvinit | `3.14-4` |
| tar | `1.35+dfsg-3.1` |
| tzdata | `2026f-0+deb13u1` |
| util-linux | `2.41.5-0+deb13u1` |
| xxhash | `0.8.3-2` |
| xz-utils | `5.8.1-1+deb13u2` |
| zlib | `1:1.3.dfsg+really1.3.1-1` |
