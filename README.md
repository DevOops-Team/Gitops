# Gitops

Argo CD가 보는 매니페스트 저장소입니다. 클러스터(온프레미스 · EKS A/B/C)에 들어갈 상태를 이곳에서 관리합니다.
컨트롤러 코드(복구 컨트롤러 · 디스패처 · 재배치기 · 잡 투입기)와 이미지 빌드는 `K8s` 레포에 있습니다.

```text
bootstrap/    Argo CD root · project · Application 목록 (온프레 Argo CD가 EKS까지 허브 배포)
onprem/       매니저 클러스터: platform · controllers · multikueue
eks/          워커 클러스터: scheduling (base, 클러스터별 값은 ApplicationSet이 IaC Secret 라벨로)
monitoring/   onprem 저장 층 · eks 수집 층
tools/        매니페스트 생성 · 검증 스크립트 (배포 대상 아님)
```

## 규칙 (ADR-21)

- 클러스터 차이는 `overlays/<cluster>`에만 둡니다. `base`에는 클러스터 이름을 넣지 않습니다.
  예외: EKS 워커는 IaC가 만들고 지우는 클러스터라 이름 · GPU 쿼터를 ApplicationSet이 클러스터 Secret에서 받습니다 (GPU-199, `eks/README.md`).
- Argo CD Application 하나는 디렉토리 경로 하나를 가리킵니다.
- Argo CD가 배포하는 것만 둡니다. kind · kwok · examples 같은 개발용 매니페스트는 `K8s` 레포에 둡니다.
- 시크릿은 커밋하지 않습니다.

## 브랜치 (ADR-20)

`develop`에서 기능마다 feature 브랜치 → `develop` PR → `main` PR. `main` PR 리뷰어는 관련 있는 사람 또는 부담당.

## 온프레 운영 배포와 롤백 (GPU-326)

아래 값은 자체 서비스의 `overlays/onprem` 기준이다. PDB의 숫자는 노드 drain 등 자발적 축출 시 허용하는 최대 중단 수다. 배포 중 교체 수는 Deployment 전략이 결정한다.

| 서비스 | 전략 | replicas | maxSurge / maxUnavailable | startup · readiness · liveness | PDB |
|---|---|---:|---|---|---:|
| frontend | RollingUpdate | 3 | 0 / 1 | HTTP / · HTTP / · TCP 8080 | 1 |
| backend | RollingUpdate | 3 | 0 / 1 | HTTP /healthz · HTTP /healthz · TCP 8000 | 1 |
| dispatcher | RollingUpdate | 3 | 0 / 1 | 없음 · TCP 8081 · 없음 | 1 |
| relocator | RollingUpdate | 3 | 0 / 1 | 없음 · 본 프로세스 및 로컬 TCP 9911 · 없음 | 1 |
| collector | Recreate | 1 | — | 없음 | — |
| job-watcher | Recreate | 1 | — | 없음 | — |
| recovery-controller | Recreate | 3 | — | HTTP /healthz · HTTP /readyz · HTTP /healthz | — |

노드 3대에 필수 anti-affinity를 적용하므로 기존 Pod 하나를 먼저 내린다. 새 Pod가 10초 연속 Ready여야 다음 기존 Pod를 내릴 수 있다. Service는 Ready가 되면 즉시 트래픽을 보낼 수 있다. 180초 동안 진행이 없으면 Deployment에 `ProgressDeadlineExceeded`가 기록되고 Argo CD가 Degraded로 표시한다. 자동 롤백은 없으며 장애가 해소되면 교체가 재개될 수 있다.

dispatcher와 relocator는 대기 복제본도 Ready가 되어야 하므로 리더 여부를 검사하지 않는다. 현재 검사는 내부 루프 정지나 외부 API 장애를 감지하지 못한다. relocator 실행 경로를 바꿀 때는 readiness 검사도 함께 바꾼다.

collector는 컨슈머 그룹 리밸런스를 줄이고 job-watcher는 이벤트 중복 발행을 막기 위해 구·신 Pod가 겹치지 않게 한다. recovery-controller는 기존 Recreate를 유지하며 교체 중 리더 공백이 생길 수 있다.

### 이미지 롤백

1. Gitops main 이력에서 해당 앱의 실패한 `deploy(<앱>): <버전>` 커밋과 직전 정상 이미지 태그·digest를 확인한다.
2. 최신 main 기준 복구 브랜치에서 `git revert <커밋 SHA>`를 실행한다. 해당 앱의 태그와 digest만 정상 버전으로 돌아가는지 확인하고 리뷰를 거쳐 main에 반영한다.
3. Argo CD가 복구 커밋을 동기화한 뒤 Synced·Healthy, 가용 복제본 수와 서비스 응답을 확인한다. `kubectl rollout undo`로 바꾼 상태는 Argo CD selfHeal이 덮어쓰므로 사용하지 않는다.

배포 전후 상태 점검과 정상·실패 배포 시험 순서는 [롤링 배포 검증](tools/rollout/README.md)을 따른다.
