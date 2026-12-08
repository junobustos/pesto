# Bounded notice supplement: final-image integration

These inputs are ready for integration; this is not distribution clearance. No image was built for this supplement. Do not edit the dependency lock to install notices. The inspected image is `pesto:arm-closure-20261108`, ID `sha256:070cbe0e40af796ba7df75694dacb2160c5ad9397d73b44b313c8251c60197d1`.

## Dockerfile additions (integration owner)

Add the following **after** copying `/app/.venv` from the builder and **before** `USER pesto`. The first five copies associate the exact upstream texts with existing distributions without changing their METADATA or RECORD. The last two preserve the complete small evidence/notice/source-candidate trees for the existing collector. They do not install Python packages.

```dockerfile
COPY third_party/python-notices/dnspython-2.9.0/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/dnspython-2.9.0.dist-info/licenses/LICENSE
COPY third_party/python-notices/fastmcp-slim-3.4.10/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/fastmcp_slim-3.4.10.dist-info/licenses/LICENSE
COPY third_party/python-notices/loguru-0.7.3/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/loguru-0.7.3.dist-info/licenses/LICENSE
COPY third_party/python-notices/py-key-value-aio-0.4.4/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/py_key_value_aio-0.4.4.dist-info/licenses/LICENSE
COPY third_party/python-notices/tokenizers-0.23.3/sdist/tokenizers-0.23.3/tokenizers/LICENSE /app/.venv/lib/python3.13/site-packages/tokenizers-0.23.3.dist-info/licenses/LICENSE
COPY third_party/python-notices/ /app/THIRD_PARTY_NOTICES.supplement/python/
COPY third_party/native-notices/ /app/THIRD_PARTY_NOTICES.supplement/native/
```

The current `.dockerignore` is an allowlist and **excludes `third_party/`**. The integration owner must add these exceptions immediately after the existing `!scripts/**` line, before the later sensitive-file deny rules:

```dockerignore
!third_party/
!third_party/python-notices/
!third_party/python-notices/**
!third_party/native-notices/
!third_party/native-notices/**
```

Track these assets in the release source/build context. Do not replace installed native-wheel notice trees with these supplements. Source candidates here are small enough to retain in the image; also include them in the independently delivered source sidecar, without representing them as its complete native source payload.

## Collector integration: no collector change required

The existing collector recursively preserves `licenses/` inside each dist-info and associates those files with that installed distribution. It also recursively preserves `/app/THIRD_PARTY_NOTICES*`; therefore all supplement provenance, native findings and source candidates survive collection. Supplements outside dist-info remain unassigned evidence, deliberately not falsely attributed to arbitrary Python packages.

After the integration owner builds the corrected image, collect to a **new empty** directory (replace the uppercase image placeholder):

```sh
IMAGE=YOUR_FINAL_IMAGE
EVIDENCE=<scratch>/pesto-license-evidence-20261109/final-with-supplements
mkdir -p "$EVIDENCE"
IMAGE_ID=$(docker image inspect "$IMAGE" --format '{{.Id}}')
docker run --rm --read-only --network none --entrypoint python \
  --mount type=bind,src="$PWD/scripts/collect_licenses.py",dst=/collect_licenses.py,readonly \
  --mount type=bind,src="$EVIDENCE",dst=/out \
  "$IMAGE" /collect_licenses.py --output /out --image-id "$IMAGE_ID"
```

Verify manifest `issues == []`, every collected file's byte length/SHA-256, and all five exact package records have their copied `licenses/LICENSE`. Re-run the source planner against **this final manifest**, not the old one. Check final image `/app/.venv` and `/usr/local` for pip/setuptools metadata, actual vendor code and `ensurepip` wheel payloads: the reference image still contains `setuptools 82.0.1`. Do not treat its removal, or absence of old pinned vendor `setuptools 70.3.0`, as already verified. CFFI's `setuptools_ext.py` filename alone is not a setuptools distribution.

The parent-reported final dependency lock SHA-256 is `52cfc69c7d10ad0c2a5d298c7a33b62c436b6599b62981b6e34fd3a7fb987d09`; parent-reported dependency manifest SHA-256 is `c406578919c5f2b1ff693663a4e61a030f6ca4dadde0b96b788cf2797e64e269` (idna 3.15, python-multipart 0.0.31). These are supplied integration identifiers, **not** hashes of this supplement or the not-yet-built final image's collector output.

## Evidence and remaining release decisions

- `python-notices/provenance.json`: exact PyPI wheel/sdist URL, digest and extracted-member records; original artifacts retained in the scratch evidence directory.
- `python-notices/upstream-provenance.json`: commit-pinned upstream notice provenance for the four projects whose exact wheels lack standalone notices.
- `python-notices/reference-image-file-verification.json`: all 608 hashed installed files across the five target wheels matched their exact downloaded wheel RECORD hashes; old image only.
- `python-notices/tokenizers-0.23.3/native-crate-notices/`: license texts from checksum-verified locked `onig_sys`, `esaxx-rs` and `spm_precompiled` crates, including Oniguruma's COPYING. Cargo.lock is evidence of locked dependencies, not an attestation of everything statically linked into the wheel.
- `native-notices/README.md`: concrete native source/replacement obligations and unresolved release-owner evidence requirements; no blanket GPL incompatibility finding.
- `native-notices/cpython-3.13.18/`: installed license matches upstream byte-for-byte; base build history and source checksum recorded. The source archive/signature were not downloaded or verified. The currently local mutable `python:3.13-slim` has different layers, so it cannot authenticate the old image's base.
- `SHA256SUMS`: supplementary asset checksums relative to `third_party/` (verify with `cd third_party && shasum -a 256 -c SHA256SUMS`).

The five direct missing notice texts are supplied. Remaining public-release decisions are native corresponding-source/build identity and LGPL replacement fulfillment described in the native README, plus owner approval of the delivered source mechanism and final-image verification. No model artifact was downloaded or inspected; separate runtime downloads do not become covered by Pesto's license or this notice supplement.
