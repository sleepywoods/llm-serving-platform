# 7-4 Helm 차트 전환 (2026-12-15)

## 문제
모델마다 거의 같은 YAML을 복사해 씀. 모델을 추가하려면 다섯 곳(모델 YAML, KEDA, 라우터 목록, NetworkPolicy, PodMonitor)을 고쳐야 하고, 뒤의 둘은 빠뜨려도 배포가 성공해 시간 초과나 지표 누락으로만 드러남.

## 구조
| 차트 | 릴리스 | 내용 |
|---|---|---|
| `charts/model` | 모델마다 1개 (`sft30m`, `gpt2-xl`) | Deployment, Service 2개, ScaledObject, PDB |
| `charts/router` | `router` | 라우터, Ingress, NetworkPolicy, vLLM PodMonitor, 공용 ServiceAccount |

모델마다 다른 값만 `deploy/<이름>.yaml`에 씀. 측정으로 정한 공통 값(종료 15·25·60 s, 프로브)은 차트 기본값.

## 결정
1. **모델 1개 = 릴리스 1개**: 한 모델만 배포·롤백할 수 있음. 7-5는 `deploy/`에 파일을 추가하는 방식이 됨
2. **이름 목록 대신 라벨 `role: vllm`**: 모델 추가 시 고칠 곳 5 → 2 (모델 값, 라우터 목록). 라우터 목록은 공개할 모델을 사람이 정하는 지점이라 남김. 두 파일이 맞는지는 CI가 검사
3. **KEDA 모델은 `replicas`를 렌더링하지 않음**: 쓰면 배포할 때마다 KEDA가 늘린 대수를 되돌림 → 새 파드가 다시 뜨는 4분(E8) 동안 SLO 위반
4. **공용 ServiceAccount는 router 차트에**: 모델 릴리스마다 만들면 두 릴리스가 같은 객체를 소유하려 해 실패
5. **잘못된 값은 배포 전에 거부**: 스키마(오타, `latest`, `0.0.0.0/0`)와 템플릿 검사(KEDA 기준 < 동시 처리 상한, 종료 유예 ≥ preStop + shutdown)

## 검증
`charts/compare_with_raw.py`로 차트 결과와 이전 YAML을 값 단위로 비교 (변환 단계에서, PDB·보안 변경 전):
| 대상 | 같은 항목 | 다른 항목 |
|---|---|---|
| sft30m | 82 | 4: `replicas` 제거, `role` 라벨, 위치 이동 2 |
| gpt2-xl | 73 | 2: `role` 라벨, 위치 이동 1 |
| router | 138 | 17: 이름 목록 → 라벨 15, 위치 이동 2 |

그 뒤 PDB를 따로 추가 (E11에서 중단 12분 45초를 없앤 설정인데 운영 YAML에는 빠져 있었음).

## 클러스터에서 확인할 것 (C 단계)
- 새 클러스터에서 `bootstrap.sh` 전체 동작
- KEDA가 2대로 늘린 상태에서 `helm upgrade` → 2대 유지
- `paused` 해제 뒤 0 → 1대로 늘어나는지 (Helm 4는 server-side apply라 필드를 뺄 때의 동작 확인 필요)
