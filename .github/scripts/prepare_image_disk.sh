#!/usr/bin/env bash
# Only the disposable GitHub-hosted image job may reclaim these preinstalled SDKs.
# Do not run this on a developer machine or a self-hosted runner.
set -euo pipefail

if [[ "${GITHUB_ACTIONS:-}" != "true" ||
      "${RUNNER_ENVIRONMENT:-}" != "github-hosted" ||
      "${RUNNER_OS:-}" != "Linux" ]]; then
  echo "Refusing disk cleanup outside a GitHub-hosted Linux Actions runner." >&2
  exit 2
fi

echo "Disk usage before removing unused Android and .NET SDKs:"
df -h / /var/lib/docker
# Both targets are fixed preinstalled SDK directories on ubuntu-24.04 runners.
# No workspace, Docker volume, model cache, or runner diagnostics are deleted.
for sdk in /usr/local/lib/android /usr/share/dotnet; do
  if [[ -d "$sdk" ]]; then
    du -sh "$sdk"
  fi
done
sudo rm -rf -- /usr/local/lib/android /usr/share/dotnet

echo "Disk usage after SDK cleanup:"
df -h / /var/lib/docker
available_kib=$(df -Pk /var/lib/docker | awk 'NR == 2 {print $4}')
if [[ ! "$available_kib" =~ ^[0-9]+$ ]]; then
  echo "Could not determine free space on the Docker filesystem." >&2
  exit 1
fi
# A CI build budget, not a hardware requirement for running Pesto.
minimum_kib=$((24 * 1024 * 1024))
if (( available_kib < minimum_kib )); then
  echo "::error::Image build needs a 24 GiB free-space budget; only ${available_kib} KiB is available."
  exit 1
fi
