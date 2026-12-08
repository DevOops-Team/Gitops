#!/usr/bin/env bash
set -euo pipefail
: "${VAULT_ADDR:?Set VAULT_ADDR and trusted VAULT_CACERT; authenticate with vault login first}"
if [[ "${VAULT_SKIP_VERIFY:-}" =~ ^(true|1)$ ]]; then
  echo "TLS verification must be enabled." >&2
  exit 1
fi
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
target="$repo_root/onprem/platform/vault/hold-operator"
# Auth/onprem is shared: verify it exists, never recreate/reconfigure it here.
vault read -format=json auth/onprem/config >/dev/null
vault policy write hold-operator-read "$target/hold-operator-read.hcl"
vault write auth/onprem/role/hold-operator-sync @"$target/hold-operator-role.json"
echo "Configured hold-operator-read and auth/onprem/role/hold-operator-sync."
