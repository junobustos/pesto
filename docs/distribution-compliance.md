---
title: "Distribution compliance"
description: "Image notices and source delivery for redistributing Pesto."
---

# Distribution compliance

Pesto's MIT license covers the application source in this repository. It does
not relicense Debian packages, CPython, Python distributions, vendored
libraries, or models.

The container image keeps upstream license texts and notices. Before
redistributing an image, collect those notices from that exact image with
`scripts/collect_licenses.py`, then ship the versioned notice bundle with the
release. Metadata labels alone do not replace upstream license texts.

Matching source, build materials, and notices for covered components must be
prepared and distributed with the image. The metadata-only source planner in
`scripts/collect_licenses.py` does not download archives or fulfill source
obligations. This project is not making a written source offer in place of
that delivery.

License texts and source candidates used by the image live under
`third_party/`. See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) for the
component inventory and [third_party/native-notices/README.md](../third_party/native-notices/README.md)
for native library notices.

A notice scan or a passing test run is not legal clearance.
