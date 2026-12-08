# Backend operator authentication database (GPU-384)

`/login` uses Backend PostgreSQL sessions, not the old HOLD Basic-auth file.
The web `admin` password is stored only as bcrypt in `service_auth.users`.
`backend_auth` is a separate runtime database role with a random password.
Its DSN is stored in Vault KV v2 `devoops/onprem/platform/backend-operator-db`
under `OPERATOR_DATABASE_URL`. No credentials belong in Git or ConfigMaps.

VSO creates `platform/backend-operator-db` from this exact key. Dedicated
Vault policy/role bind only `platform/backend-operator-db-sync`; the sync SA
can create TokenReviews but has no Kubernetes Secret read permission.
Existing `platform/vault-vm` and `auth/onprem` configuration are reused.
No automatic Secret adoption, pruning, or credential rotation is configured.

## Database preparation

Use Backend `docs/operator-login.md` and `cmd/operator-admin` from the
deployed Backend source. The administrative DSN is only for provisioning,
never for the Backend runtime. Prepare `service_auth.users` and `sessions`,
the initial `admin` bcrypt hash, and a dedicated `backend_auth` login role.
Keep `data` schema and `backend_ro` unchanged. Runtime grants are:

```sql
GRANT CONNECT ON DATABASE gpuf_data TO backend_auth;
GRANT USAGE ON SCHEMA service_auth TO backend_auth;
GRANT SELECT ON service_auth.users TO backend_auth;
GRANT UPDATE (failed_attempts, locked_until) ON service_auth.users TO backend_auth;
GRANT SELECT, INSERT, DELETE ON service_auth.sessions TO backend_auth;
```

Allow TLS/SCRAM connections to `gpuf_data` for `backend_auth` only from the
management worker node addresses `172.30.0.21/32`, `.22/32`, `.23/32` in
PostgreSQL HBA. The stored DSN uses `sslmode=require`. Confirm TLS is enabled,
validate `pg_hba_file_rules`, and reload configuration without restarting DB.

## Vault preparation

Authenticate on vault1 using a management token and the trusted current HA
CA; keep TLS verification enabled. Store the runtime DSN via a protected
0600 JSON file containing only `OPERATOR_DATABASE_URL`. Use `vault kv put
-cas=0` for the first version; a later rotation must use the existing version
as CAS and coordinate the database password with Backend rollout. Delete
temporary provisioning files after verifying the Vault import.

Configure only the dedicated policy/role, without changing shared auth:

```sh
vault policy write backend-operator-db-read onprem/platform/vault/backend-operator-db/backend-operator-db-read.hcl
vault write auth/onprem/role/backend-operator-db-sync @onprem/platform/vault/backend-operator-db/backend-operator-db-role.json
```

## Gitops deployment and verification

1. Review/merge the Gitops main PR. Root discovers manual Application
   `gpu-vault-backend-operator-db`; refresh root if needed.
2. Sync that app without Prune/Force/Replace. Confirm VaultAuth and
   VaultStaticSecret `backend-operator-db-sync` are Ready and Secret
   `platform/backend-operator-db` exists with exactly `OPERATOR_DATABASE_URL`.
3. Backend automatically reads the DSN through an environment Secret reference.
   The reference is optional during first installation so normal training stays
   available before the manual Vault Sync. Without the DSN, Backend returns 503
   on admin authentication; it never grants unauthenticated admin access.
   If Backend rolled before the Secret appeared, explicitly restart Backend
   after Secret readiness and wait for all replicas to roll out. Later password
   rotations also require an explicit coordinated restart.
4. Test `/api/auth/login` with JSON username/password and
   `Origin: https://devoops.site`. Expect 200 and a Secure/HttpOnly/SameSite
   cookie, then `/api/auth/session` returns 200. No credentials or session
   cookies should be printed. Wrong password and no session return 401;
   logout invalidates the session. Validate `/login` -> `/admin` in browser.

An old `/api/admin/holds/login` Basic-auth probe redirects to `/login` in
the new Frontend and does not verify the new login system. The old HOLD
`backend-token` remains the server-side HMAC key and is not a web password.

## Preparation recorded on 2026-12-08

The DB schema, initial admin account, dedicated role and worker-only HBA
rules were prepared and verified. The runtime DSN was imported to Vault
with CAS=0; dedicated read policy/role were configured. Kubernetes VSO
resources and Backend DSN injection still require this Gitops rollout.
This record is not a claim of a successful live login.
