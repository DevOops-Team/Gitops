# eks-switch — 내부망 EKS 켜기 · 끄기 (GPU-414)

웹에서 버튼을 누르면 `infra-runner`에 실행 Job이 하나 생기고, Job이 IaC `terraform/run.sh`로
base 네트워크 + EKS를 켜고 끈다. 코드 · 이미지 · 실행 순서는 IaC `tools/eks-switch/` (README · runner.sh).

| 앱 | 경로 | 내용 |
|---|---|---|
| `gpu-vault-eks-runner` | `onprem/platform/vault/eks-runner` | VaultConnection · VaultAuth · VaultStaticSecret → Secret `eks-runner-aws-identity` · `eks-runner-pfsense` |
| `gpu-eks-switch` | `onprem/platform/eks-switch/overlays/onprem` | 웹 Deployment · Service(NodePort 30880), RBAC, Job 틀 ConfigMap. **수동 sync** |

- 웹 SA `eks-switch`: infra-runner Job 생성 · 조회 · 로그, MultiKueueCluster 조회만. AWS · Vault 자격 증명 없음
- Job SA `eks-runner`: cluster-admin (허브 등록 · 펜싱 · Vault 동기화 검사). Vault Kubernetes 인증 role `eks-runner` → `eks-credentials-sync`
- Job의 AWS: aws-auth sidecar(Roles Anywhere 역할 `devoops-prod-onprem-infra-runner`). 개인 키는 sidecar에만
- 공개 레포라 계정 ID · ARN · 공인 IP · CA는 모두 Vault KV에서 Secret으로 받는다

## 처음 올리는 순서

1. Vault (완료 12/10 · 12/11): `auth/onprem/role/{eks-runner, eks-runner-aws-identity-sync, eks-runner-pfsense-sync}`,
   KV `devoops/onprem/infra-runner/eks-runner-aws-identity` (client.pem · client.key · ARN 3개 · ca.pem · v2.pem · customer_gateway_ip)
2. KV `devoops/onprem/infra-runner/eks-runner-pfsense`: `vpn.json` · `ssh_config` · SSH 키.
   vpn.json의 `ssh_config` · `identity_file`은 `/etc/eks-switch/pfsense/` 안 경로여야 한다. 없으면 켜기가 첫 단계에서 멈춘다 (끄기는 된다)
3. `gpu-foundation` sync → 네임스페이스 `infra-runner` (PSA restricted)
4. 공개 CA Secret `infra-runner/vault-vm-ca`(key `ca.crt`): IaC ansible `configure-kubernetes-auth.yml`이 넣는다 (다른 네임스페이스와 같은 HA CA)
5. `gpu-vault-eks-runner` sync → Secret 2개가 생겼는지 확인 (`kubectl -n infra-runner get secret`)
6. 이미지 pull Secret `infra-runner/ghcr-pull`: platform 것을 복사해 만들고 Vault `onprem/infra-runner/ghcr-pull`(role `infra-runner-ghcr-pull-sync`)로 VSS가 인수한다
7. IaC main 머지 후 CI가 올린 `ghcr.io/devoops-team/eks-switch:sha-<7자리>` digest를 `overlays/onprem` images에 넣는다
8. `gpu-eks-switch` sync

## 쓰기

- Tailscale(devoops가 172.30.0.0/24 서브넷 경로 광고) · 내부망에서 `http://172.30.0.21:30880` (워커 1~3 아무 IP, NodePort)
- 인증 없음: tailnet · 내부망 · 클러스터 Pod 누구나 버튼을 누를 수 있다. 요청자는 노드 IP로 남는다

```bash
kubectl -n infra-runner get jobs -l devoops.site/eks-switch=run
kubectl -n infra-runner logs job/<이름> -c runner -f
```

- 실행 중이면 두 번째 실행은 웹이 막는다. Job은 실패해도 재시도하지 않는다 (backoffLimit 0) — 로그를 보고 다시 누른다
- Job은 2시간이면 끊기고(activeDeadlineSeconds) 14일 뒤 지워진다
- 이미지를 올릴 때는 웹 · Job이 같은 digest를 쓴다 (RUNNER_IMAGE = web 이미지, overlay replacements)
