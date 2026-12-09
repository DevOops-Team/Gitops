# eks

EKS 워커 클러스터(eks-a · eks-b · eks-c)에 배포되는 것. 매니페스트는 노찬경, 로직 담당 김성모 (+ 박기현).

EKS에는 Argo CD가 없다. 온프레미스 Argo CD가 AppProject `gpu-eks` · ApplicationSet으로 원격 배포한다 (`bootstrap/README.md`).

- `scheduling/base/`: 워커 Kueue · JobSet · NVIDIA device plugin Helm values(`kueue-values.yaml` · `jobset-values.yaml` · `nvidia-device-plugin-values.yaml`), Namespace, 큐(관리 클러스터와 같은 LocalQueue · WorkloadPriorityClass 이름), `training/trainer` SA · `devoops-cluster-info`, dispatcher 읽기 RBAC. 클러스터 이름을 넣지 않는다
- 클러스터별 값(`CLUSTER_NAME`, 워커 GPU 쿼터)은 overlay 없이 ApplicationSet이 넣는다 (GPU-199). 이름은 클러스터 Secret 이름, 쿼터는 IaC가 Secret에 붙인 라벨 `devoops.site/train-gpus` · `devoops.site/spare-gpus`(IaC `config/prod.yaml` 토폴로지의 training · spare). 숫자의 원본은 IaC 한 곳
- 배포: `bootstrap/onprem/applications/gpu-eks-scheduling.yaml`(ApplicationSet) → `gpu-eks-scheduling-<클러스터>`. Argo CD 클러스터 Secret에 라벨 `devoops.site/gpu-worker: "true"`가 있어야 대상이 된다
- 모니터링 수집 층도 같은 조건의 ApplicationSet으로 올라간다: `bootstrap/onprem/applications/gpu-eks-monitoring.yaml` → `gpu-eks-monitoring-<클러스터>`. 매니페스트는 Monitoring 레포 `deploy/eks`(담당 이태림, `monitoring/README.md`). `monitoring` 네임스페이스는 그 overlay가 만든다. 프로젝트는 `gpu-eks`가 아니라 범위를 좁힌 `gpu-eks-monitoring`(`bootstrap/onprem/project-eks-monitoring.yaml`) (GPU-186)
- Git에 없는 것 (IaC가 넣음): Argo CD 클러스터 Secret(쿼터 라벨 포함), 관리 클러스터 `kueue-system/eks-*-kubeconfig`, EKS `kueue-system/multikueue-sa`(+ 토큰)
- 학습 이미지(trainer · checkpoint)는 ECR pull-through 캐시 주소로 노드 역할이 받는다. `training/ghcr-pull`은 쓰지 않는다 (GPU-401, 캐시 규칙 · 노드 권한은 IaC GPU-397)

IaC Ansible(`multikueue-access.yml`)이 `kueue-system` 네임스페이스와 `kueue-system/multikueue-sa`(MultiKueue용 SA · 토큰)를 먼저 만든다.
이 SA에는 잡 생성 권한만 있으므로, dispatcher가 쓰는 nodes · pods 읽기 권한은 여기서 별도 ClusterRole로 같은 SA에 묶는다.
