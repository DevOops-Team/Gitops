# HOLD operator credentials (GPU-365)

- Vault KV v2: `devoops/onprem/platform/hold-operator`
- Keys: `backend-token` (shared random server HMAC/Bearer token), `htpasswd` (operator username + password hash).
- Vault role `auth/onprem/role/hold-operator-sync` binds only `platform/hold-operator-sync`; policy `hold-operator-read` reads only the exact KV data path.
- Reuses existing `platform/vault-vm` VaultConnection and `auth/onprem` config. Does not reset auth mounts, change existing roles, or grant Kubernetes Secret read access to the sync SA.
- VSO creates the previously absent `platform/hold-operator` Secret; `overwrite:false` prevents silently adopting an unrelated existing Secret. Two explicit templates omit unrelated KV keys.
- Manual Argo Sync; no prune, finalizer, or automatic rollout. 60s refresh updates the Secret, but env consumers need coordinated rollout after rotation. Do not rotate while recovery commands are pending.

## First install

Run from the Gitops checkout on master1 with trusted Vault CA, Vault management login and Kubernetes admin access. Never commit values or include them in chat/logs. The bootstrap uses CAS=0 and refuses existing Kubernetes/Vault credentials rather than replacing them.

```bash
export VAULT_ADDR=https://vault.devoops.internal:8200
export VAULT_CACERT="$HOME/vault-ca.crt"
vault login
bash tools/hold-control/configure_vault_access.sh
python3 tools/hold-control/bootstrap_operator.py
```

Merge Gitops PR #156 to main after preparing Vault. Argo root discovers `gpu-vault-hold-operator`; refresh root if needed. First manually Sync this new app, wait for VSS Ready and Secret presence, then manually Sync controller, Backend and Frontend:

```bash
kubectl -n argocd annotate application gpu-root argocd.argoproj.io/refresh=hard --overwrite
kubectl -n argocd get application gpu-vault-hold-operator
kubectl -n argocd patch application gpu-vault-hold-operator --type merge -p '{"operation":{"sync":{"prune":false}}}'
kubectl -n platform wait --for=condition=Ready vaultstaticsecret/hold-operator-sync --timeout=180s
kubectl -n platform get secret hold-operator
for app in gpu-recovery-controller gpu-backend gpu-frontend; do
  kubectl -n argocd patch application "$app" --type merge -p '{"operation":{"sync":{"prune":false}}}'
done
kubectl -n platform rollout status deployment/recovery-controller --timeout=300s
kubectl -n platform rollout status deployment/backend --timeout=300s
kubectl -n platform rollout status deployment/frontend --timeout=300s
```

Root refresh/application creation and Sync are asynchronous: confirm each app exists before patching, and operation Succeeded / Synced / Healthy after Sync. If VSS is not created yet, wait for its creation before the wait command. Do not repeatedly request Sync while another operation is Running.

Check without showing values:
```bash
kubectl -n platform get vaultauth/hold-operator-sync vaultstaticsecret/hold-operator-sync
kubectl -n platform exec deployment/frontend -- sh -c 'test -n "$HOLD_OPERATOR_TOKEN" && test -s /etc/hold-operator/htpasswd && echo "frontend credentials ready"'
curl -sS -o /dev/null -w 'HTTP %{http_code}\\n' https://devoops.site/api/admin/holds/login
```

Unauthenticated login URL should return 401 with Basic challenge (not 503). Open it in the browser and authenticate with the chosen username/password, return to HOLD detail and click latest status. Auth success does not prove PostgreSQL projections are ready: Data must supply the two views/subscriptions in tools/hold-control/README.md. No Backend DynamoDB HOLD permissions are added.
