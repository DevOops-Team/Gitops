# Backend password rotation (GPU-446)

Both `backend-db-sync` and `backend-operator-db-sync` now use VaultDynamicSecret
with `allowStaticCreds: true`: the accounts remain static PostgreSQL roles, and
Vault rotates their passwords every 604800 seconds. This is not leased dynamic
account creation. Only password-bearing Secret data is rendered.

The database engine, restricted DB manager/function, original-state backup and
coordinated migration/rollback are in IaC `scripts/vault/README.md`. Prepare that
configuration before manually syncing these Argo applications. Delete the old
VaultStaticSecret resources with `--cascade=orphan` so existing Secrets survive;
never let VSS and VDS both write the same destination. The VDS destinations have
`create:false` and keep the existing Secret names consumed by Backend.

For static DB roles, VSO uses Vault's rotation TTL to schedule its next read and
restarts `Deployment/backend` when credential data changes. `refreshAfter:30s`
does not guarantee 30-second polling of static roles. Early manual rotations on
Vault CE require an explicit VDS resync; instant events require Enterprise.
The Backend Argo application ignores only VSO's restart
annotation. Initial migration additionally waits for BOTH Secrets before an
explicit rollout restart. App environment variables require that restart;
neither polling nor DB-side password rotation alone updates an existing process.

Initial rollout is explicitly limited to db1 by user request; db2/db3 HBA extension
and a separate planned-switchover validation remain outstanding. A successful
db1 test is not evidence of rotation after DB failover or seven days of elapsed
operation. Do not put real passwords/DSNs into Git or rollback by updating only
the Kubernetes Secret: the actual database password must also be restored.
