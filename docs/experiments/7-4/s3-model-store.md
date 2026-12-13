# 7-4 S3 모델 저장소 + gpt2-xl 서빙 (2026-12-13)

## 문제
- 파드가 뜰 때마다 HF Hub에서 모델을 받음: (1) NAT 요금 GB당 $0.045 → gpt2-xl 6.4 GB면 시작마다 약 $0.29
  (2) HF 장애·속도 제한에 서비스 시작이 묶임 (3) 모델 이름만으로는 내용이 바뀔 수 있음
- 가설: S3(같은 리전, 게이트웨이 엔드포인트)에서 받으면 **빠르고** 싸다

## 구성
| 항목 | 내용 |
|---|---|
| 버킷 | `llm-platform-models-<계정>` (infra/registry, ECR처럼 클러스터 destroy와 분리). 퍼블릭 차단, ACL 비활성, 미완료 멀티파트 1일 뒤 정리 |
| 경로 | `models/<HF 모델 ID>/<커밋 sha>/` = 불변 리비전. 새 버전은 새 경로 |
| 복사 | `k8s/tools/model_mirror.py` Job: HF 응답을 디스크 없이 S3 멀티파트로 흘려보내며 sha256·크기를 HF 공개값과 비교, 끝나면 `manifest.json` |
| 권한 | Pod Identity 2개 (infra/eks/models.tf): model-mirror = models/* 쓰기만, model-reader = models/* 읽기 + 그 접두사 목록만 |
| 서빙 | `k8s/serving/gpt2-xl.yaml`: g5.xlarge 고정, `--max-num-seqs=128`(7-3 N*), `--max-model-len=1024`, HF_HUB_OFFLINE=1 |

- 복사 Job: 6.43 GB 51 s (127 MB/s), sha256 일치

## 측정 1: 같은 g5 노드에서 다운로드만 (6.43 GB → 인스턴스 스토어 emptyDir)
| 방법 | 시간 | 속도 |
|---|---|---|
| HF Hub (huggingface_hub 2.6.0 + hf_xet, vLLM 이미지 안) | 31.2 / 31.9 s | 약 205 MB/s |
| S3 `aws s3 cp` 기본(classic) | 37.7 / 38.1 s | 약 170 MB/s |
| S3 `aws s3 cp` CRT | 34.3 / 34.9 s | 약 185 MB/s (메모리 2 GiB 제한에서 OOMKilled → 6 GiB로) |
| S3 CRT → /dev/null (디스크 안 씀) | 10.9 s | **590 MB/s** |

- **가설 기각(속도)**: 디스크에 쓰는 한 HF도 S3도 약 170~205 MB/s에서 막힘 = 병목은 네트워크가 아니라 로컬 디스크 쓰기 (g5.xlarge 인스턴스 스토어 1개, E9의 g4dn 162 MB/s와 같은 현상)
- 네트워크만 보면 S3가 590 MB/s → 디스크를 건너뛰면 이득

## 개선: vLLM이 S3에서 바로 로드 (Run:ai Model Streamer)
- vLLM 이미지에 runai-model-streamer 0.18.1 포함. `vllm serve s3://... --load-format=runai_streamer`: S3 → CPU 버퍼 → GPU, 디스크 안 씀. Pod Identity 자격 증명 그대로 동작

## 측정 2: 파드 시작 (같은 노드 재시작 = 이미지 캐시 있음)
| 방식 | 모델 받기 | 가중치 로드 | 엔진 준비 | 파드 생성 → Ready |
|---|---|---|---|---|
| A. init 컨테이너 S3 → 디스크 → 로드 | 40 s | 16.2 s | 35.6 s | **125 s** |
| B. runai_streamer (S3 → GPU) | (로드에 포함) | 12.8 s | 36.2 s | **81 s (−35%)** |

## 측정 3: 새 노드 콜드 스타트 (gpt2-xl, g5.xlarge, RAID0)
| | A (init) | B (streamer, 채택) |
|---|---|---|
| 노드 Ready | 40 s | 37 s |
| 이미지 pull (36 GB) | 223 s | 약 230 s |
| 모델 + 엔진 | 44 s(init) + 95 s | 88 s |
| 파드 생성 → Ready | **7분 1초** | **6분 5초** |

- 남은 병목은 여전히 이미지 pull (약 60%) → E9 다음 단계(이미지 사전 적재·경량화)
- A에서는 init 컨테이너가 끝나야 본 컨테이너 이미지 pull이 시작됨(순차) → 44 s가 그대로 더해짐. B는 이 직렬 구간이 없어짐

## 검증
- 노트북 → ALB → 라우터 → gpt2-xl: 모델 목록 2개, "The capital of France is" → " the city of Paris. ..." (greedy)
- 클러스터 안 closed N=64 (128/128, Service 직접): **2,732 tok/s**, TTFT p99 391 ms, TPOT p50 21.6 ms, 오류 0
  - 7-2 EC2 g5 N=64 2,744 tok/s 대비 −0.4% → S3 스트리밍 로드·EKS가 서빙 성능에 영향 없음

## 결정과 트레이드오프
- 채택: B(runai_streamer). 이유: 시작 −35%, 디스크 크기 무관, NAT 요금 0(게이트웨이 엔드포인트), 서빙 중 HF 의존 0
- 대가: (1) vLLM 기능(로드 형식)에 묶임 → 엔진을 바꾸면 A로 돌아가야 함(A 방식은 이 문서와 git 기록에 남김)
  (2) 재시작마다 다시 스트리밍(로컬 캐시 없음) — S3 전송은 무료라 비용 문제 없음, 시간은 12.8 s
  (3) `manifest.json` 확인 단계가 없어짐 → 복사 Job이 manifest를 마지막에 올리므로, 배포 절차에서 manifest 존재를 확인하고 경로를 고정(7-5 파이프라인에서 자동화)
- HF가 다운로드만 보면 더 빨랐다는 점은 그대로 기록: S3의 근거는 속도가 아니라 비용(NAT)·의존성·불변 리비전, 그리고 디스크를 건너뛸 수 있다는 것

## 겪은 문제
- **라우터 `/health`가 모델 2개에서 503**: "모든 모델에 백엔드가 있어야 200" → sft30m이 0대(KEDA 정지)면 gpt2-xl이 살아 있어도 503 → 측정 클라이언트가 시작을 못 함. 0대 축소(scale to zero)와 여러 모델을 함께 쓰면 전역 헬스는 의미가 없음 → `/health?model=` 모델별 확인으로 바꿀 것 (다음 라우터 수정)
- CRT 전송 클라이언트 OOMKilled (2 GiB): CRT는 처리량 목표에 맞춰 큰 버퍼를 잡음 → init 컨테이너에 쓰려면 메모리 제한을 넉넉히
- 매니페스트 적용 시 템플릿 변경(볼륨 제거)으로 롤링 업데이트 → maxSurge 1이라 g5 한 대가 더 뜸(약 6분). 측정 3에 활용. GPU 디플로이먼트 수정은 "0으로 줄임 → 적용 → 1" 또는 의도한 롤링인지 먼저 확인

## 비용
- g5.xlarge $1.006/h (Price List API 확인) × 약 0.6 h(2대 겹친 6분 포함) ≈ $0.6, HF 다운로드 NAT 약 $0.6(2회 + 복사 1회), S3 저장 6.4 GB ≈ $0.15/월
