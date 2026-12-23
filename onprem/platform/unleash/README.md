# unleash — 복구 판단 기준 피처 플래그 (ADR-55, GPU-437)

복구 컨트롤러의 장애 판단 기준(기존 · 신규)을 작업마다 배정하는 Unleash 서버. 플래그 규칙 · 폐기 기준 · 화면 조작은
Confluence [ADR-55](https://devoops-team.atlassian.net/wiki/spaces/GPUF/pages/61898754)가 원본이다.

| 앱 | 경로 | 내용 |
|---|---|---|
| `gpu-unleash` | `onprem/platform/unleash/overlays/onprem` | Deployment · Service(NodePort 30881). **수동 sync** |

## 쓰기

- 화면: Tailscale(devoops가 172.30.0.0/24 경로 광고) · 내부망에서 `http://172.30.0.21:30881` (워커 1~3 아무 IP) → `admin` 로그인
- SDK(복구 컨트롤러 · Backend): `http://unleash.platform.svc:4242/api`, 토큰은 Secret `platform/unleash`의 `backend-api-token`
- 플래그 설정은 db VM의 `unleash` DB에 있다. Pod를 다시 띄워도 유지된다

## 구성

| 항목 | 값 |
|---|---|
| 이미지 | `ghcr.io/devoops-team/unleash-server:8.4.0` (digest 고정, `overlays/onprem`). 공식 `unleashorg/unleash-server`의 GHCR 복사본, `ghcr-pull`로 받는다 |
| DB | DB VIP `172.30.0.49:5432`(Patroni 리더, GPU-436), DB · 계정 `unleash` (gpuf_data와 분리). pg_hba는 워커 172.30.0.21~23만 |
| Secret | `platform/unleash`: `database-password` · `admin-password` · `backend-api-token`. **Git에 없음** — 12/18 kubectl로 생성, Vault KV → VSO 이전은 후속 |
| 관리자 | `UNLEASH_DEFAULT_ADMIN_USERNAME=admin`. 사용자가 하나도 없을 때(최초 기동)만 만들어진다. 이후 비밀번호 변경은 화면에서 |
| API 토큰 | `INIT_BACKEND_API_TOKENS`로 기동 때 등록 (`default:production.<비밀>`) |
| Admin 페이지 토큰 | Editor 사용자 `admin-page`의 개인 토큰 → Secret 키 `admin-api-token` → Backend `UNLEASH_ADMIN_TOKEN` (GPU-438). 플래그만 바꿀 수 있고 사용자 · 토큰 관리는 못 한다. 이벤트 로그에 `admin-page`로 남는다. 12/18 생성 |
| 외부 통신 | `CHECK_VERSION=false` · `SEND_TELEMETRY=false` |

## 처음 올리는 순서 (12/18 완료분 표시)

1. db VM (완료 12/18): `unleash` 역할 · DB(소유자 unleash, PUBLIC 접속 회수), pg_hba 3줄 추가 + reload.
   백업 `/etc/postgresql/16/main/pg_hba.conf.bak-20261218-unleash`. 12/24 GPU-436: db1~3 Patroni 설정(`/etc/patroni/config.yml`)에 옮김
2. Secret `platform/unleash` (완료 12/18, kubectl)
3. main 머지 → `gpu-unleash` 수동 sync
4. 화면 접속 → Configure → Context fields에 `ffTest`, `jobId`(Stickiness 켬) 추가 (ADR-55 7절)

## Admin 페이지 토큰 다시 만들기 (DB를 새로 만든 경우)

개인 토큰은 `INIT_*_API_TOKENS`로 만들 수 없다. `INIT_BACKEND_API_TOKENS`는 DB에 토큰이 하나도 없을 때만 적용된다.

1. admin으로 로그인 → Users → New user: `admin-page`, 역할 Editor, 비밀번호는 임의
2. `admin-page`로 로그인 → 프로필 → Personal API tokens → 새 토큰 (만료 2099-12-31)
3. `kubectl -n platform patch secret unleash`로 `admin-api-token`에 넣고 Backend를 재시작한다 (값은 stdin으로만)

## 올리기 · 되돌리기

- 업그레이드: 새 버전을 GHCR로 복사한 뒤 `overlays/onprem`의 태그와 digest를 함께 바꾸는 PR → 수동 sync. 기동 때 DB 마이그레이션을 스스로 한다 (Recreate)
  ```bash
  # 원본 digest는 Docker Hub에서 확인해 고정한다. write:packages 권한으로 ghcr.io에 로그인한 뒤
  docker buildx imagetools create \
    --annotation "index:org.opencontainers.image.source=https://github.com/DevOops-Team/Gitops" \
    --annotation "index:org.opencontainers.image.description=Mirror of unleashorg/unleash-server:<버전> (<원본 digest>)" \
    -t ghcr.io/devoops-team/unleash-server:<버전> docker.io/unleashorg/unleash-server@<원본 digest>
  docker buildx imagetools inspect ghcr.io/devoops-team/unleash-server:<버전>   # 이 Digest를 overlay에 쓴다
  ```
  source annotation이 패키지를 Gitops 레포에 연결해 `ghcr-pull`이 받을 수 있다
- 되돌리기 전에 DB 백업: 마이그레이션은 앞으로만 간다

```bash
kubectl -n platform get deploy,svc,pod -l app.kubernetes.io/name=unleash
kubectl -n platform logs deploy/unleash
```
