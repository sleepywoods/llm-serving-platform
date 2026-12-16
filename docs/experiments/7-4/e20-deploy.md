# E20 배포 방식: Push(Actions → helm upgrade) vs GitOps(Argo CD) (2026-12-16)

## 문제
배포를 자동화하려면 CI가 클러스터에 무언가를 바꿔야 한다. 누가 클러스터 권한을 갖고, 롤백과 수동 변경(drift)은 어떻게 되는가?

## 구성
| | Push | GitOps |
|---|---|---|
| 흐름 | Actions가 OIDC로 역할을 받아 **밖에서** `helm upgrade` | Actions는 이미지 태그를 Git에 적기만 하고, **클러스터 안의** Argo CD가 60초마다 Git을 읽어 맞춤 |
| EKS API 공개 | 모든 IP 필요 (GitHub 서버 IP가 매번 바뀜) | 내 IP/32 유지 |
| GitHub이 가진 권한 | `serving` 편집 (Deployment·Secret 포함) | 클러스터 권한 없음. 저장소 쓰기 권한 |
| 코드 | `infra/eks/github-deploy.tf`(기본 꺼짐), `k8s/test/e20-github-deploy-rbac.yaml` | `k8s/argocd/`, CI `bump` 작업 |

Push 실험은 API 공개·역할·출입 명단을 변수 하나로 켜고, 측정 직후 껐다 (12:28 ~ 약 12:55 KST 공개, 역할 삭제 확인).

## 보안 시험
| 시도 | 결과 |
|---|---|
| API 공개 중 토큰 없이 파드·비밀·버전 조회 | 401 (`/healthz`만 200) |
| 가짜 토큰 | 401 |
| 배포 역할로 `kube-system` Deployment 수정, `monitoring` 비밀 읽기, NodePool 수정 | 모두 거부 (배포 전에 매번 검사) |
| Argo CD: `serving` 수정 | 허용 |
| Argo CD: `kube-system` 수정, 모든 네임스페이스의 비밀 읽기, ClusterRoleBinding·NodePool 변경 | 거부 |
| Argo CD Application이 `kube-system`을 목적지로 지정 | AppProject가 거부, 자원 안 생김 |

Argo CD 차트는 기본으로 컨트롤러에 클러스터 전체 모든 권한(`*`)을 준다 → 추적하는 종류의 읽기 + `serving` 쓰기로 좁힘.

## 측정
| 항목 | Push | GitOps |
|---|---|---|
| 설정 변경, 푸시 → 새 라우터 Ready | 120 s | 71 / 118 / 111 s |
| `git revert`, 푸시 → Ready | 96 s | 80 / 119 / 117 s |
| 손으로 바꾼 값 | 2분 뒤에도 그대로. 다음 배포 때만 복구 | 4~5 s에 복구 (3회) |
| 지운 Service | 측정 안 함 (스스로 복구할 주체 없음) | 11 s에 복구 |
| 코드 변경 → 이미지 → 배포 전체 | 측정 안 함 | 241 s (ECR 87 s, 태그 커밋 112 s, 반영 224 s) |
| 기존 파드 인수 | - | 재시작 없이 5 s 안에 Synced |

- **속도는 GitOps의 장점이 아님**: 표본이 적고(Push 2회) 비슷한 범위. Push 시간에는 CI 검사가 포함되고 GitOps 설정 변경에는 포함되지 않음(아래)
- GitOps는 외부에서 webhook을 받으면 빨라지지만 Argo CD를 공개해야 하므로 쓰지 않음

## Push에서 발견한 두 가지 (롤백이 안 됨)
1. **손으로 바꾼 필드 하나가 배포와 롤백을 모두 막음.** Helm 4는 server-side apply라 필드마다 관리 주체가 기록됨. `kubectl set env`로 주인이 바뀐 필드에서 충돌 → `helm upgrade` 실패 → 자동 롤백도 같은 이유로 실패. `--force-conflicts`로 해결
2. **`git revert`가 성공으로 표시되고도 되돌리지 않음.** 공개 저장소에 둘 수 없는 허용 IP를 이어받으려고 `--reset-then-reuse-values`를 썼더니, Git에서 지운 값이 이전 릴리스 기록에서 되살아남. `--reset-values`로 바꾸고 허용 IP만 따로 읽게 해서 해결
   - 처음 잰 "4초 롤백"은 시작값이 이미 목표값이어서 생긴 잘못된 측정 → 버리고, 시작값을 확인한 뒤 다시 측정

둘 다 "실제 상태의 일부가 Git 밖(릴리스 기록, 수동 변경)에 있다"는 같은 원인.

## 트레이드오프
- GitOps는 기본적으로 **CI 검사를 기다리지 않음**: E15에서 CI가 실패한 오타가 그대로 배포돼 요청 1,198건 실패 → Argo CD가 CI를 통과한 커밋만 올라가는 `release` 브랜치를 보게 바꿈 (이후 설정 변경 130 s, 위 표의 GitOps 값은 바꾸기 전)
- `kubectl scale`·`set env` 같은 긴급 조치가 몇 초 만에 되돌려짐 → 조치도 Git으로. 런북 수정
- 클러스터에 Argo CD 파드 4개 추가 (CPU 예약 175m)
- 신뢰의 중심이 GitHub 자격 증명에서 **main 브랜치 쓰기 권한**으로 옮겨감. main에 악성 변경이 들어가면 Argo CD가 그대로 배포

## 결정
GitOps(Argo CD). 근거는 속도가 아니라 (1) API를 외부에 열지 않음 (2) CI에 클러스터 권한이 없음 (3) drift 자동 복구 (4) Git = 실제 상태.
