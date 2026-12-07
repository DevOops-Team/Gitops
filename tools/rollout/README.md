# 롤링 배포 검증 (GPU-326)

## 배포 전후 점검

클러스터에 접근할 수 있는 계정에서 실행한다. 도구는 kubectl get만 실행한다. JSON을 증거로 보관하고 종료 코드 0을 확인한다. 수집 실패·불완전 교체·기한 초과·Argo 상태 이상은 종료 코드 1이다. 네 리소스 조회는 순차 실행되므로 배포 중 과도 상태라면 다시 수집한다.

```sh
python3 tools/rollout/status.py --context <운영-context> \
  --deployment backend --application gpu-backend --service backend > before.json
```

frontend는 세 이름을 frontend로 바꾼다. dispatcher·relocator는 Service가 없으므로 --service를 생략한다. 이 경우 EndpointSlice 검사는 생략된다. kubectl context를 명시하거나 실행 서버의 현재 context를 먼저 확인한다. JSON에는 상태·메타데이터·이미지를 담으며 Secret을 조회하지 않는다. 증거 파일도 내부 운영 자료로 보관한다.

## 정상 배포 시험

1. 배포 전에 네 앱의 점검이 모두 통과하는지 확인한다. 다른 장애나 노드 drain이 있으면 시험을 미룬다.
2. 별도 클러스터 내부 터미널에서 backend Service의 /healthz를 1초 간격으로 요청하며 시각·HTTP 상태·연결 오류를 기록한다. backend Service 포트는 8000이다. 배포를 시작하기 전에 최초 성공 응답을 확인한다.
3. 검토된 정상 이미지 배포 커밋을 기존 릴리스 흐름으로 main에 반영한다. kubectl get pods -w와 kubectl rollout status deployment/backend -n platform --timeout=240s로 교체를 관찰한다.
4. 배포 후 after.json을 수집하고 전체 updated/ready/available=3, Argo Synced/Healthy, Ready 엔드포인트 3개 이상을 확인한다. HTTP 기록에 실패가 없어야 무중단 시험 통과다. 상태 점검 성공만으로 무중단을 판정하지 않는다.

## 실패 배포와 복구 시험

운영 이미지 변경은 리뷰·승인을 거친다. 사전에 정상 이미지 태그·digest와 복구 커밋을 준비하고 시험 담당자·중단 시간을 합의한다. 가능한 경우 격리된 시험 환경에서 먼저 수행한다.

1. 시작 상태는 replicas 3, Ready 3, 노드 3대 정상이어야 한다.
2. 실행 불가능한 이미지로 backend 하나가 NotReady가 되는 실패를 주입한다. 새 Pod 하나에서 멈추고 기존 Pod 두 개가 가용한지 관찰한다. Ready 엔드포인트가 2 미만이거나 HTTP 응답 실패가 발생하면 즉시 복구한다.
3. 약 180초간 진행이 없으면 ProgressDeadlineExceeded와 Argo Degraded를 확인한다. Argo 조정 지연 때문에 표시는 늦어질 수 있다. 이 상태는 자동 롤백이나 영구 일시정지가 아니며, 장애가 사라지면 교체가 재개될 수 있다.
4. 실패한 deploy(backend) 커밋만 되돌리는 feature → develop → main PR을 반영한다. 태그와 digest가 모두 직전 정상 이미지인지 확인한다. kubectl rollout undo는 selfHeal과 충돌한다.
5. after-recovery.json과 HTTP 기록을 수집해 3/3 복구를 확인한다. 시험 시각·Git SHA·이미지 digest·Pod 교체 이력·HTTP 실패 건수·복구 시간을 티켓에 남긴다.

## 스테이징 (frontend · backend)

`staging` namespace에 frontend · backend가 운영과 같은 롤링 조건(replicas 3 · required anti-affinity · PDB)으로 상시 떠 있다. Argo `gpu-staging-frontend` · `gpu-staging-backend`가 Gitops **develop**의 `overlays/staging`을 본다.

- 이미지: Backend · Frontend develop push → 이미지 `sha-<7자리>` push → 배포 봇이 Gitops develop `overlays/staging` digest 갱신. main 머지 때 같은 digest에 X.Y.Z 태그만 붙여 `overlays/onprem`으로 승격한다(재빌드 없음).
- 읽기 전용: AWS 자격 없음 · `KAFKA_BOOTSTRAP` 비움 · training namespace get/list/watch만. 제출은 실패해야 정상이다. DB는 아직 연결하지 않았다(`PGHOST` 비움).
- 접속: Ingress가 없다. `kubectl -n staging port-forward svc/frontend 8080:3000` 후 http://localhost:8080.
- 위 시험(정상 롤링 · 실패 이미지 · revert)은 staging에서 먼저 한다. 점검은 `--namespace staging --application gpu-staging-backend`로 같은 도구를 쓴다. 실패 이미지 시험의 deploy 커밋과 revert는 Gitops develop에 올린다.
- `ghcr-pull` Secret은 아직 Vault 동기화 대상이 아니다. namespace를 만든 뒤 platform의 Secret을 복사해 넣는다(값을 출력하지 않음). Vault 인계는 후속.
- `tools/check_rollout.py`의 StagingTest가 운영과 같은 롤링 조건과 쓰기 차단(Secret 참조 · 쓰기 verb 없음)을 검사한다.

## 한계

이 도구는 현재 시점의 배포 완료 상태를 확인한다. 내부 처리 루프·Kueue 작업·외부 DB/S3 기능을 검증하지 않는다. dispatcher TCP 및 relocator 프로세스·사이드카 readiness는 내부 루프 정지를 감지하지 못한다. Ready 엔드포인트 수는 고유 IP 주소 수이며 dual-stack에서 Pod 수와 다를 수 있다.

## 현재 상태 확인 기록

2026-12-02 16:20 KST에 운영 backend·frontend·dispatcher·relocator 네 앱 점검 모두 통과했다. 이 기록은 읽기 전용 현재 상태 확인이며 정상/실패 배포 시험은 아직 수행하지 않았다.
