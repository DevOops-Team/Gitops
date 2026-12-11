# recovery-controller (복구 컨트롤러)

관리 클러스터 `platform/recovery-controller`. 로직은 K8s `recovery-controller`(한송이), 배포는 여기서 한다 (GPU-173 · GPU-222).

온프레 overlay는 Pod 3개 중 Lease 리더 하나가 Kafka 사건을 수신한다. **온프레 overlay는 execute 모드로 유효한 Kafka 사건의 실제 복구 판단·세대 전환·RelocationRequest 생성을 허용한다.** base의 replicas 0·event_source disabled는 유지한다. Argo CD는 Gitops main을 참조하므로 feature 브랜치 push만으로 배포되지는 않는다.

## 온프레 설정

`overlays/onprem/config.json`을 `/etc/recovery/config.json`으로 마운트한다.

| 항목 | 값 |
|---|---|
| 입력 / 모드 / 실행 | `event_source: kafka` / `mode: execute` / `execution_enabled: true` |
| 스케줄링 정책 확인 | `scheduler_policy_confirmed: true` / `redispatch_policy: controller-only` |
| 리전 / 복구 테이블 / 펜싱 | `us-east-2` / `devoops-prod-recovery` / `devoops-prod-fencing` |
| 브로커 | `172.30.0.40:9092,172.30.0.41:9092,172.30.0.42:9092` |
| 입력 / 출력 | `gpu.fault` + `job.lifecycle` / `recovery.action` |
| consumer group / 학습 namespace | `recovery-controller-v1` / `training` |
| relocator 결과 → 펜싱 (ADR-50, GPU-276) | `relocation_status_input.enabled: true` · `producer_contract_confirmed: true` (relocator 2.0.0은 펜싱을 쓰지 않음) |
| 배치 증거 생산자 | `evidence_policy.placement_producers: [scheduling, job-watcher]` — 복구 세대의 `job.lifecycle` `job.placement`를 완료 증거로 받음 |

`job.lifecycle`은 코드에서 고정 구독한다. Kafka PLAINTEXT 구성에서는 생산자 인증·토픽 쓰기 제한이 없어 `job-watcher` 배치 증거도 출처를 검증하지 못한다(브로커에 닿는 누구나 `job.lifecycle`에 쓸 수 있음). 인증 Secret이 없어도 되며, 인증 도입 시 기존 `recovery-controller-credentials`의 `KAFKA_CLIENT_CONFIG_JSON`을 사용한다. 기존 Roles Anywhere 인증 사이드카·Secret, RECOVERY_POD_UID, Lease·RelocationRequest RBAC와 이미지 tag/digest는 유지한다.

설정 변경 시 Pod가 재시작해 새 파일을 읽도록 overlay의 `devoops/config-sha256`을 설정한다. config.json 수정 시 아래 SHA-256으로 annotation도 갱신한다.

```shell
shasum -a 256 onprem/controllers/recovery-controller/overlays/onprem/config.json
kubectl kustomize onprem/controllers/recovery-controller/overlays/onprem
```

## 적용 전 확인

- IaC main의 `terraform/live/base/storage.tf`에는 복구 테이블(PK `pk` 문자열), `onprem-roles.tf`에는 recovery 역할의 해당 테이블 GetItem/PutItem/UpdateItem/Scan이 있다. fencing GetItem/UpdateItem은 유지한다. 실제 생성·정책 적용·Pod의 접근 성공은 별도로 확인한다. 이름은 `terraform/run.sh output base -- recovery_table`로 대조한다.
- Secret `platform/recovery-controller-aws`와 인증 사이드카가 정상인지, Pod에서 Kafka 브로커 advertised 주소와 DynamoDB에 접근 가능한지 확인한다. observe도 영속 inbox가 필요하다.
- 기존 consumer group과 offset은 보존한다. offset 없는 그룹은 earliest로 과거 사건을 읽을 수 있다. 기존 OBSERVED 사건은 execute 전환만으로 자동 재실행되지 않는다.
- Watchdog·스트래글러 자동 이전·fencing 진행 증거 입력은 이번 execute 전환에서 활성화하지 않는다. 진행 중인 relocator 작업이 있다면 observe 전환이 이를 취소한다고 가정하지 않고 실제 상태를 따로 확인한다.

## execute 적용 확인

```shell
kubectl -n platform rollout status deployment/recovery-controller
kubectl -n platform get lease recovery-controller -o yaml
kubectl -n platform logs deployment/recovery-controller -c controller --tail=100
```

Pod의 `/healthz`·`/readyz`에서 event_source=kafka·execution_enabled=true를 확인한다. Lease 대기 replica도 ready일 수 있으므로 리더의 Kafka 연결·worker 상태를 함께 확인한다.
전용 시험의 현재 generation·새 event_id로 유효한 복구 사건을 입력하고, inbox 기록 → 세대 전환·RelocationRequest → relocator의 옛 그룹 종료 확인 → 새 그룹 제출 → 신뢰된 복원·첫 완료 step 증거를 확인한다. hold/refuse·옛 세대·중복·job.failed-only 등의 입력은 별도 안전 정책을 따르므로 모든 사건이 복구를 시작하는 것은 아니다. Kafka 전송·Pod Running만으로 복구 완료를 판정하지 않는다.

execute 설정과 checksum을 함께 반영한다. 실제 적용 전에 원본 JobSet 등록, relocator·CRD·워커 연결, 신뢰된 새 배치·복원·첫 step 증거와 이미지 기능을 확인한다. observe에서 OBSERVED로 처리된 사건은 자동 재실행되지 않으므로 새 시험 사건으로 검증한다. 되돌릴 때는 mode=observe·execution_enabled=false·scheduler_policy_confirmed=false와 checksum을 함께 바꾼다.

## REJECTED 관리 JobSet 표시 권한 (GPU-380)

`training/recovery-controller-relocation` Role은 기존 RR 권한과 함께 관리 클러스터의
`jobset.x-k8s.io/jobsets`에 `get`, `patch`만 허용한다. 기존 RoleBinding이
`platform/recovery-controller` ServiceAccount에 연결한다. 워커 EKS 조회 Role과는 별개다.
복컨은 JobSet 신원·세대를 검사한 뒤 REJECTED annotation을 기록하고, 디스패처는 이를
읽어 실패한 잡의 자리 지키기를 해제한다. JobSet 생성·삭제·update 권한은 추가하지 않는다.
Kubernetes RBAC는 patch를 annotation 필드에만 제한할 수 없으므로 신원·UID·resourceVersion
검사와 기록 범위는 복컨 코드에서 유지한다.

main 병합 및 `gpu-recovery-controller` Argo Sync 후 관리 클러스터에서 확인한다.

```bash
kubectl auth can-i get jobsets.jobset.x-k8s.io -n training --as=system:serviceaccount:platform:recovery-controller
kubectl auth can-i patch jobsets.jobset.x-k8s.io -n training --as=system:serviceaccount:platform:recovery-controller
```

두 결과가 `yes`여야 한다. 이 검사는 impersonation 권한이 있는 관리자가 실행한다.
이후 기존 REJECTED 대상 JobSet에서 `devoops/recovery-state=REJECTED`와 사건·세대·사유
표시 및 복컨의 403 재시도 해소를 확인한다. 권한 변경만으로 Pod 재시작은 필요하지 않다.
JobSet이 삭제됐거나 현재 세대·신원이 다르면 annotation을 강제로 붙이지 않는다.

## Secret: platform/recovery-controller-aws

키는 relocator와 같다 (`client.pem` · `client.key` · `trust_anchor_arn` · `profile_arn` · `role_arn`). `../relocator/README.md`를 본다. 역할·profile은 IaC `output base -- workloads`의 recovery, 인증서 CN은 `devoops-prod-recovery`다. 개인 키와 인증서는 Git에 넣지 않는다.


## GPU-318 워커 종료 조회 활성화

온프레 템플릿에 `worker_stop_input.enabled: true`를 설정했다. `workers`의 실제 API 주소는
초기화 컨테이너 `worker-stop-config`가 아래 Secret에서 읽어 `/etc/recovery/config.json`에 채운다.
따라서 ConfigMap의 config.json은 **템플릿**이며 단독으로 컨트롤러에 전달하지 않는다.
토큰 값은 최종 JSON에도 들어가지 않고 파일 경로만 남는다. base의 안전한 기본값은 유지한다.

| 관리 클러스터 Secret (platform) | 필수 key | 컨트롤러 파일 경로 |
|---|---|---|
| recovery-worker-stop-eks-a | server, ca.crt, token | /var/run/worker-stop/eks-a/{server,ca.crt,token} |
| recovery-worker-stop-eks-b | server, ca.crt, token | /var/run/worker-stop/eks-b/{server,ca.crt,token} |
| recovery-worker-stop-eks-c | server, ca.crt, token | /var/run/worker-stop/eks-c/{server,ca.crt,token} |

`server`는 해당 EKS의 HTTPS API 주소, `ca.crt`는 그 API의 CA, `token`은 워커
`training/recovery-worker-stop` SA 전용 토큰이다. relocator/MultiKueue kubeconfig나 AWS 키를
공유하지 않는다. 워커 Role은 training 안의 `jobsets/get`, `workloads/list`, `pods/list`만 허용한다.
관리 API의 RR 어노테이션은 기존 recovery-controller Role과 admission policy로 제한한다.

### 적용 순서

1. K8s GPU-318 릴리스(복구 컨트롤러·relocator 수신부)가 적용된 이미지인지 확인한다.
2. **main 머지 전에** 이 브랜치의 전용 RBAC를 A/B에 적용한다.
   `gpu-recovery-controller`는 main 자동 Sync이므로 자격 증명 없이 먼저 머지하지 않는다.
   다음 명령은 전용 SA·조회 Role·RoleBinding만 적용한다. main 반영 후에는 EKS Argo 앱이 관리한다.

```bash
kubectl --context '<eks-a-context>' apply -f eks/scheduling/base/recovery-worker-stop-rbac.yaml
kubectl --context '<eks-b-context>' apply -f eks/scheduling/base/recovery-worker-stop-rbac.yaml
```
3. **kubectl의 명시적 세 context**로 다음 스크립트를 실행한다.
   현재 로컬 context 이름은 운영 환경 값으로 넣는다. **main 머지 전에 수행한다.**

```bash
python3 tools/recovery/provision_worker_stop_credentials.py \
  --manager-context '<관리-context>' \
  --eks-a-context '<eks-a-context>' \
  --eks-b-context '<eks-b-context>'
```

스크립트는 워커별 `recovery-worker-stop-token`을 생성하고 전용 SA 토큰·CA와 API 주소를
관리 클러스터의 위 Secret으로 복사한다. 비밀값을 화면/임시 파일/Git에 쓰지 않는다.
두 워커의 조회 권한을 먼저 검증하고 관리 Secret을 적용한다. 클러스터 관리자용 kubeconfig는
전용 토큰 발급·이전 시에만 쓰이며 컨트롤러에 복사하지 않는다.

이 방식은 자동 만료 없는 Kubernetes ServiceAccount 토큰을 사용한다. 권한은 위 조회만이며
자동 회전은 추가하지 않았다. 접근 폐기 시 워커의 `recovery-worker-stop-token`을 삭제해 폐기하고,
교체/워커 재생성 시 스크립트를 재실행한다. 토큰 갱신은 Secret volume에 반영되어 요청마다 다시 읽는다.
API 주소·CA 변경은 스크립트 재실행 후 컨트롤러 재시작으로 반영한다.

4. Secret 두 개의 준비와 RBAC를 확인한 뒤 PR을 머지한다. main 자동 Sync로 컨트롤러가 교체된다.
   배포 전략 Recreate이므로 교체 중 잠깐 리더가 없을 수 있다.
   Secret이 없거나 API URL/CA/토큰이 잘못되면 초기화 단계에서 중단한다. 임의 주소로 대체하지 않는다.
5. 새 복구 RR이 `WaitingForStop`일 때 모든 sourceCluster+seenClusters의 옛 실행이 없어졌는지 확인한다.
   `devoops/worker-stop-verified` → relocator status의 동일 증거 → 펜싱 OLD_RUN_STOPPED → ACK → 재제출을 확인한다.
   권한/통신 실패·마감 초과는 종료 증거가 아니며 Held를 자동 해제하지 않는다.

### EKS C 활성화 (GPU-342)

A/B/C 필수 볼륨·마운트는 `overlays/onprem/worker-stop.patch.yaml` 하나에서 관리한다.
현재 overlay는 A/B/C를 필수 마운트한다. 이번 활성화는 사용자 보고의 9종 원본·목적지 일치와 VSS 정상 상태를 근거로 한다. 실제 C API 종료 조회 E2E는 별도 확인한다.
A/B/C 재생성 후 [Vault 인계 절차](../../platform/vault/recovery-worker-stop/README.md)에 따라
세 워커의 새 값과 목적지 Secret을 대조하고 각 VSS의 Ready 및 SecretSynced를 확인한다.
`overlays/onprem/kustomization.yaml`은 통합 `worker-stop.patch.yaml`만 사용하며,
main 반영·Argo Sync 시 Pod 템플릿 변경으로 롤아웃한다. C Secret은 optional이 아니므로 미준비 상태에서는 Pod가 시작되지 않는다. 초기화 스크립트는 A/B/C 모두 등록하며 하나라도 누락되면 시작하지 않는다.
새 JobSet을 C에 허용하기 전에 C가 포함된 옛 실행 종료 증거, RR, 재제출과 새 세대의 첫 완료 step을 검증한다.

미등록 워커가 seenClusters에 있으면 증거를 만들지 못하도록 실패하며 해당 워커를 무시하지 않는다.
실제 토큰 발급·클러스터 Sync·EKS 왕복 시험은 이 코드 작성에서 수행하지 않았다.


### VPN 단절 중 중단·정상화 후 재개 (GPU-220)

운영 config.json은 vpn_hold.enabled=true, contracts_confirmed=true,
stable_seconds=30을 명시한다. worker_stop_input.enabled=true와 Vault/VSO의
A/B/C server·CA·token 필수 마운트를 함께 사용한다. 초기화 스크립트는 VPN 설정 누락·
비활성화를 오류로 처리하여 코드의 off 기본값으로 조용히 돌아가지 않게 한다.

명시적 management_path 단절은 세대 증가·HOLD로 실행 권한을 회수하며 워커의 자기
펜싱으로 중단한다. 단절 중 RR/새 JobSet을 만들지 않는다. 유효한 정상화와 안정화 후
워커 준비·기존 실행 종료 확인·ACK·체크포인트 복원·첫 step을 확인해 재개한다.
관리 경로가 복구됐다는 신호만으로 종료 증거를 대신하거나 중복 실행하지 않는다.

main 병합·Argo Sync 및 새 Pod의 생성된 런타임 설정을 확인한 뒤 운영 활성화 완료로
판단한다. 이 설정 변경 자체는 실제 VPN 장애 주입·워커 종료 시험을 수행하지 않는다.
