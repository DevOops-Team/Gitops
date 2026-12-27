# GPU-446: 7일 주기 DB 비밀번호 교체

현재 매니페스트는 KV 복사 대신 `database-backend/static-creds/backend-operator-db`를
읽는 VaultDynamicSecret이다. 계정은 `backend_auth` 그대로이며 비밀번호만 7일마다
교체한다. 전환·원복은 IaC `scripts/vault/README.md`와 인접 backend-db의
[ROTATION.md](../backend-db/ROTATION.md)를 따른다. 아래 KV 설명은 초기 구축 기록이며,
현재 DB 비밀번호의 원본은 Database secrets engine이다. 기존 KV 버전은 원복용으로
유지하고 현재 값이라고 안내하지 않는다.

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
Keep `data` schema and `backend_ro` unchanged. Apply the schema migration below before granting the runtime permissions.

### 사용자 관리 기능 배포 전 DB 마이그레이션

GitOps의 Argo Sync는 PostgreSQL 스키마나 DB 권한을 변경하지 않습니다.
Backend의 `internal/operator/schema.sql`과 `cmd/operator-admin`이 마이그레이션의 원본입니다.
배포할 Backend 소스에서 관리 DB 접속 문자열을 안전하게 주입한 뒤 실행합니다.
`backend_auth`는 현재 구성의 런타임 역할입니다. 실제 `OPERATOR_DATABASE_URL`의
사용자명이 다르면 해당 비관리 역할명으로 바꿉니다.

```sh
go run ./cmd/operator-admin --migrate --runtime-role backend_auth
```

- `users.permission`(read/write/all), `users.is_root`, `account_audit`를 준비합니다.
- 기존 활성 `admin/operator`만 root/all로 승격하며 비밀번호는 변경하지 않습니다.
  일반 사용자 또는 비활성 admin은 자동 승격하지 않습니다.
- root 승격 시 계정 version이 증가하므로 기존 admin은 다시 로그인해야 합니다.
- 하위 운영자는 기본 read이며 필요한 write/all 권한은 root가 명시적으로 부여합니다.
  all 권한도 사용자·권한 관리 권한은 아닙니다.
- 관리자 DSN은 CLI에서만 사용하고 Vault의 런타임 DSN이나 Backend Pod에 넣지 않습니다.

### 런타임 DB 권한

CLI의 `GrantAccountRuntime`과 동일한 권한입니다. DB VM에서 직접 적용할 때는
`sudo -u postgres psql -d gpuf_data -X -v ON_ERROR_STOP=1`로 접속하고,
위 마이그레이션으로 테이블·열·시퀀스가 준비된 뒤 아래를 실행합니다.

```sql
BEGIN;
GRANT CONNECT ON DATABASE gpuf_data TO backend_auth;
GRANT USAGE ON SCHEMA service_auth TO backend_auth;
GRANT SELECT ON service_auth.users TO backend_auth;
GRANT INSERT (username,password_hash,role,permission)
  ON service_auth.users TO backend_auth;
GRANT UPDATE (role,permission,disabled,version,failed_attempts,locked_until)
  ON service_auth.users TO backend_auth;
GRANT SELECT,INSERT,DELETE ON service_auth.sessions TO backend_auth;
GRANT INSERT (actor,target,operation,prior,current_value)
  ON service_auth.account_audit TO backend_auth;
GRANT USAGE ON SEQUENCE service_auth.account_audit_id_seq TO backend_auth;
COMMIT;
```

`is_root` 쓰기 권한이나 스키마 변경 권한은 런타임에 부여하지 않습니다.
Kubernetes Role/RoleBinding은 이 PostgreSQL 권한을 대신하지 않습니다.


Allow TLS/SCRAM connections to `gpuf_data` for `backend_auth` only from the
management worker node addresses `172.30.0.21/32`, `.22/32`, `.23/32` in
PostgreSQL HBA. The stored DSN uses `sslmode=require`. Confirm TLS is enabled,
validate `pg_hba_file_rules`, and reload configuration without restarting DB.

### 적용 확인과 배포 순서

1. 관리 계정으로 스키마 마이그레이션과 런타임 GRANT를 적용합니다.
2. 아래 검사에서 필요한 열과 권한이 존재하는지 확인합니다.
3. Backend, Frontend 순서로 배포하고 로그인·세션 조회·root 사용자 관리를 확인합니다.
4. 이미 새 이미지가 배포됐다면 DB 수정 후 다시 로그인합니다. 접속 문자열이
   그대로면 DB 열·GRANT 변경만으로 Argo 재Sync나 Backend 재시작은 필요하지 않습니다.

DB VM에서 `gpuf_data`를 지정하여 검사합니다. 비밀번호·해시·세션 토큰은 조회하지 않습니다.

```sql
SELECT column_name, data_type
FROM information_schema.columns
WHERE table_schema='service_auth' AND table_name='users'
  AND column_name IN ('permission','is_root','version')
ORDER BY column_name;

SELECT
  has_table_privilege('backend_auth','service_auth.users','SELECT') AS users_read,
  has_column_privilege('backend_auth','service_auth.users','permission','UPDATE') AS permission_write,
  has_column_privilege('backend_auth','service_auth.users','role','INSERT') AS account_role_insert,
  has_column_privilege('backend_auth','service_auth.users','version','UPDATE') AS version_write,
  has_table_privilege('backend_auth','service_auth.sessions','INSERT') AS sessions_insert,
  has_column_privilege('backend_auth','service_auth.account_audit','actor','INSERT') AS audit_insert,
  has_sequence_privilege('backend_auth','service_auth.account_audit_id_seq','USAGE') AS audit_sequence;
```

`role_table_grants`에는 열 단위 INSERT/UPDATE 권한이 표시되지 않을 수 있습니다.
열 권한은 위 함수 또는 `information_schema.column_privileges`로 확인합니다.

스키마나 SELECT 권한이 빠지면 로그인/세션 API가 503으로 실패할 수 있습니다.
`/healthz`의 200이나 쿠키 없는 `/api/auth/session`의 401은 로그인 DB 정상 여부를
검증하지 않습니다. 실제 로그인 성공 후 같은 세션으로 200인지 확인해야 합니다.
DB 연결 정보가 같으면 기존 Vault KV·VSO·Deployment 설정은 유지합니다.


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
