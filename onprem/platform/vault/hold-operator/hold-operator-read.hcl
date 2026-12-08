# Read only this KV v2 secret; no list/write/metadata access.
path "devoops/data/onprem/platform/hold-operator" {
  capabilities = ["read"]
}
