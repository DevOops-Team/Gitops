# GPU-318 워커 종료 조회 Secret Vault 인계

관리 클러스터의 `platform/recovery-worker-stop-eks-a`, `-eks-b`, `-eks-c`를 사용한다.
Vault에는 각 Secret의 `server`, `ca.crt`, `token` 세 값을 원본과 같은 바이트로 등록한다.
`server`는 EKS HTTPS API 주소, `ca.crt`는 워커 API의 공개 CA PEM, `token`은 `training/recovery-worker-stop` 전용 토큰이다.
VSO의 로그인에는 별도의 `platform/*-sync` ServiceAccount를 사용한다.

## 인계 순서

1. 관리 클러스터의 `platform/vault-vm` 연결과 공개 CA, `auth/onprem` 인증 설정을 확인한다.
2. 승인된 Vault 운영자 세션에서 워커마다 아래의 전용 읽기 정책과 role을 준비한다. 같은 이름으로 다른 설정이 있으면 기존 내용을 검토한다.
3. 각 기존 Secret에서 세 키 전체를 Vault KV v2에 최초 등록하고 `-cas=0`으로 기존 Vault 값을 보호한다. Sync 전 전체 키와 값을 대조한다.
4. Argo CD의 `gpu-vault-recovery-worker-stop` Diff 확인 후 수동 Sync한다. 기존 Secret의 UID, 타입, 키와 값을 전후 대조한다.
5. 각 VaultStaticSecret의 `Ready=True`와 `SecretSynced=True`, 복구 컨트롤러의 워커 API 조회를 확인한다.

```bash
for worker in a b c; do
  secret="recovery-worker-stop-eks-${worker}"
  account="${secret}-sync"
  vault policy write "${secret}-read" - <<POLICY
path "devoops/data/onprem/platform/${secret}" {
  capabilities = ["read"]
}
POLICY
  vault write "auth/onprem/role/${account}" \
    bound_service_account_names="$account" bound_service_account_namespaces=platform \
    token_policies="${secret}-read" token_ttl=10m token_max_ttl=1h
done
```

인계 후에는 Vault를 갱신해 관리 Secret을 동기화한다. 기존 자격 증명 준비 도구가 같은 Secret을 다시 쓰지 않도록 인계 후 직접 등록을 차단한다.
`token`과 `ca.crt`는 컨트롤러가 워커에 요청할 때 파일에서 읽는다. `server`가 바뀌면 동기화 완료 후 컨트롤러를 롤아웃해 초기화 설정을 다시 생성한다.
Vault 동기화는 워커 토큰을 새로 발급하거나 자동 회전하지 않는다.

## A/B/C 재생성 시 (GPU-342)

1. 각 워커의 scheduling 앱에서 `training/recovery-worker-stop` SA와 전용 조회 RBAC를 Sync한다.
2. 발급 담당자가 새 워커 context로 아래 도구를 실행해 실제 조회 전용 자격 증명을 검증한다.
   출력 디렉터리는 보안이 확보된 호스트에서 새 경로를 지정한다. 파일은 Vault 등록 후 정리한다.

```bash
python3 tools/recovery/provision_worker_stop_credentials.py \
  --manager-context '<manager>' --eks-a-context '<a>' --eks-b-context '<b>' \
  --eks-c-context '<c>' --export-dir '<new-private-directory>'
```

3. Vault 운영자는 새 endpoint·CA·토큰을 등록한다. 최초 경로는 CAS 0, 기존 경로는 해당 KV의 current_version을 지정한다.
   이미 VSO가 관리하는 Secret에는 직접 쓰지 않는다. 신규 인계 대상은 `create: false`이므로 자격 증명 검증 뒤 목적지 Secret을 사전에 준비한다.
4. 수동 Sync 후 각 VSS의 Ready·SecretSynced 및 Vault 원본과 Kubernetes 목적지의 모든 키/값 일치를 확인한다.
   그 뒤에만 [복구 컨트롤러 overlay의 C 마운트](../../../controllers/recovery-controller/README.md)를 활성화한다.
