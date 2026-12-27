# Native library notices

Pesto's MIT license does not relicense native libraries shipped in wheels or
in the container image. Keep the original notices with any redistribution.

## Psycopg binary

Psycopg binary 3.3.3 is licensed under LGPLv3. Preserve:

- the installed `psycopg_binary-3.3.3.dist-info/licenses/LICENSE.txt`
- the LGPLv3 and GPLv3 texts
- attribution and other upstream notices

Do not impose terms that restrict modification of the library or reverse
engineering for debugging those modifications.

`sources/psycopg-3.3.3.tar.gz` and `sources/psycopg_c-3.3.3.tar.gz` are the
exact upstream source archives for those releases, with extracted LGPL texts.
They are source candidates for the Python packages. They are not a complete
corresponding-source set for the binary wheel and every library bundled with
it. `psycopg-3.3.3-upstream/` keeps the matching build, strip, and copy
scripts.

The binary extension loads a hashed `libpq` from
`$ORIGIN/../psycopg_binary.libs`. Publisher build records and installed
auditwheel SBOMs under `publisher-build-evidence-20261109/` identify
PostgreSQL 18.0, OpenSSL 3.5.4, and AlmaLinux libxcrypt 4.1.1-6.el8, plus the
other distro libraries bundled with them.
`publisher-build-evidence-20261109/libxcrypt-4.1.1-6.el8.src.rpm` is the
matching libxcrypt source RPM.

## GCC runtime libraries

NumPy and SciPy notices identify libgfortran as GPLv3-or-later with the GCC
Runtime Library Exception 3.1. The scikit-learn COPYING file identifies
bundled libgomp and reproduces that exception. Torch also ships
`libgfortran` and `libgomp`. Preserve the original wheel LICENSE, NOTICE, and
COPYING trees, the applicable GPL and exception texts, and their
attributions.

The GCC Runtime Library Exception grants additional permission for qualifying
combinations. It is not a blanket clearance for redistributing the runtime
library binaries themselves. Debian packages with similar names do not by
themselves cover wheel-vendored copies.

## Other native notices

Keep the installed Torch, NumPy, SciPy, Pillow, cryptography, and other
native-wheel notices. The tokenizers supplement adds the Apache-2.0 text and
locked native-crate notices for Oniguruma/onig_sys, esaxx-rs, and
spm_precompiled.

## CPython

`cpython-3.13.18/` keeps the CPython license text that matches the installed
interpreter, with provenance for that notice.

## Models

Separately downloaded Ollama models and embedding weights are not relicensed
by Pesto. If a released artifact includes model files, keep their exact
revision, license, and NOTICE, and follow those distribution terms.

## Primary license texts

- LGPLv3: https://www.gnu.org/licenses/lgpl-3.0-standalone.html
- GCC Runtime Library Exception 3.1: https://www.gnu.org/licenses/gcc-exception-3.1.html

These links identify the license terms. They are not a substitute for the
copied texts in this tree.
