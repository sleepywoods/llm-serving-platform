# 7-3 정리: 단일 서버 vLLM 서빙 (2026-12-12~13)

## 한 줄 요약
서버 한 대에서 "서비스로 안정적인가"를 쟀다. 콜드 스타트는 이미지가, 재시작 실패는 레디니스가, 배포 실패는 종료 순서가 결정한다.
덤으로 7-2의 비용 결론 하나("강한 GPU는 비용 1등 없음")가 측정 상한 때문이었음을 찾아 고쳤다.

## 실험 결과 (상세: `g4dn.md`, `extra.md`)
| ID | 질문 | 개선 전 | 개선 후 | 7-4로 가져갈 것 |
|---|---|---|---|---|
| E5 | 새 GPU 노드에서 요청을 받기까지 얼마나? | 432 s (pull 296 s = 68%) | 캐시 모두 있음 72~87 s | 이미지 사전 적재(노드 AMI/캐시), 모델 로컬 캐시(S3), 컴파일 캐시 볼륨, warm pool → E9 |
| E6 | 재시작 중 실패율 | 레디니스 없음: 101 s 동안 50% 실패 | `/health` 레디니스: 12 s 동안 6% | readinessProbe = `/health` (v0.35.0은 엔진 준비 후에야 포트를 엶) |
| E7 | 종료·배포 시 실패 | 기본값: 진행 중 요청 실패 + 30 s 멈춤 + SIGKILL | 등록 해제 → 35 s 대기 → stop: 실패 0 | `--shutdown-timeout`, `preStop` sleep, `terminationGracePeriodSeconds` > 둘의 합 |
| 추가 | N* 상한·요청 길이 | N≤64: 보통 SLO 1등 g5 | N≤256: 1등 g6e (100 req/s에서 g6e) | 측정은 포화·SLO 초과까지 N을 늘림. 7-5 입력에 예상 입출력 길이 |

## 7-4에 그대로 쓰는 값
- KEDA 지표: `vllm:num_requests_waiting` (보조 `vllm:num_requests_running`, `vllm:kv_cache_usage_perc`)
- SLO 감시: `vllm:time_to_first_token_seconds`, `vllm:request_time_per_output_token_seconds` (histogram)
- 파드 설정 초안: readiness `/health`(period 5 s), vLLM `--shutdown-timeout 25`, preStop `sleep 10` 이상(엔드포인트 제거 전파), grace period 45 s 이상
- 측정 클라이언트는 컨테이너 그대로 사용 가능 (EC2에서도 venv와 ±2%)

## 의사결정 기록
- ALB·보안 그룹은 Terraform, EC2는 CLI(콘솔 → CLI로 자동화, 매번 확인 + 태그 한정)
- E6 "레디니스 없음"은 항상-200 응답기로 재현: vLLM이 준비 전 포트를 열지 않아 "준비 안 된 서버가 요청을 받는" 상황이 자연히 생기지 않음
- N* 정의 수정: SLO 안 최대 N → SLO 안 R* 최대 N
- g4dn·g6는 N=128·256과 512/256을 측정하지 않음: 64에서 이미 처리량 증가가 둔화했고, 강한 GPU 쪽 결론을 확인하는 것이 목적이었음

## 비용
| 항목 | 비용 |
|---|---|
| g4dn + 클라이언트 + ALB (E5·E6·E7·교차 확인) | 약 $1.4 |
| g5·g6e + 클라이언트 (추가 측정) | 약 $3.0 |
| 합계 | 약 $4.5 |

## 겪은 문제 (회고 재료)
- `aws login` 세션 만료(최대 12시간)로 종료 직전 CLI가 막힘 → 인스턴스를 "종료 시 Terminate"로 띄워 둔 덕분에 OS 종료로 정리 → 이후 다시 로그인해 확인. 교훈: 정리 수단을 두 개 둔다
- Git Bash 경로 변환(`/dev/sda1`, `/`) → `MSYS_NO_PATHCONV=1`
- ssh 백그라운드 프로세스가 연결을 붙잡아 사건 시점이 밀려 첫 E6 무효 → 결과를 보기 전에 사건 시각(epoch)과 부하 구간을 대조하는 검산을 넣음
- g6e 용량 부족이 AZ마다 수시로 바뀜 → AZ 미지정 재시도. 7-4 Karpenter는 여러 AZ·인스턴스 종류를 후보로 두는 것이 필요
