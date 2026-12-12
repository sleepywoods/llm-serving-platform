# CloudGPUFit 예측 vs 실측 검증 (E1, E2)

## 측정 조건
| 항목 | 값 |
|---|---|
| 작업 | decoder_llm, generate 모드 (Prefill + Decode 127스텝), 입력 128 + 생성 128 토큰 |
| 정밀도 / 엔진 | fp16 / eager (HF transformers) |
| 배치 | 1, 8, 32 |
| 인스턴스 | g4dn.xlarge (T4), g5.xlarge (A10G), g6.xlarge (L4), g6e.xlarge (L40S), us-east-1 |
| 예측 도구 | CloudGPUFit `orchestrator/dev/predict_from_file.py` (commit b897acf0), torch 2.14.0+cpu, transformers 4.45.1, 2026-12-07 |
| 원본 결과 | `docs/experiments/e1/pred_*.json` (구간별 분해, 보정 배율, 경고 포함) |
| HF 실측 | `loadtest/hf_generate.py` 컨테이너(torch 2.14.1+cu130, transformers 4.45.1), warmup 5 / repeat 30 median, DLAMI PyTorch 2.14 (Ubuntu 26.04) `ami-0bbbc42928d33e71c`, 원본 `results/ec2/<인스턴스>/`. 상세: `docs/experiments/e1/hf_g4dn.md` |

## 대상 모델과 예측 상태
| 모델 | 파라미터 | 구조 | `architecture_validation_status` | `validation_status` | 역할 |
|---|---|---|---|---|---|
| skmbkang/tinystories-gpt2-30m-sft | 30M | gpt2 (6층, 384) | experimental_unvalidated | within_validated_range | 직접 학습한 모델, 오버헤드 지배 영역 |
| openai-community/gpt2-medium | 355M | gpt2 (24층, 1024) | experimental_unvalidated | within_validated_range | 중간 영역 |
| openai-community/gpt2-xl | 1.5B | gpt2 (48층, 1600) | experimental_unvalidated | within_validated_range | 큰 모델 |
| Qwen/Qwen2.5-1.5B | 1.5B | qwen2 (GQA, SiLU) | **validated** | within_validated_range | 대조군 (검증된 구조, gpt2-xl과 같은 크기) |

- 모든 예측: `prediction_scope = generate_request_e2e`, `prediction_complete = true`, `graph_breaks = 0`
- 공식 예측값은 median. P90은 `diagnostic_uncalibrated`(보정 안 된 진단값)라 참고만 한다.
- 보정 배율 = 최종 decode 예측 / 보정 전(루프라인 + host 모델) decode. 보정 학습 모델: gpt2, qwen2.5-1.5b, tinyllama-1.1b (60행)

## 결과표
- 예측 토큰/s = 배치 × 128 / median(초)
- 순위는 같은 모델·배치 안에서 median이 작은 순서 (E2 순위 비교용)

| 모델 | B | 인스턴스 | 예측 median (ms) | 예측 순위 | 예측 토큰/s | 예측 P90 (ms, 진단) | 보정 배율 | HF 실측 median (ms) | HF 실측 순위 | vLLM 실측 순위 (burst makespan) |
|---|---|---|---|---|---|---|---|---|---|---|
| sft30m (30M) | 1 | g4dn.xlarge | 1,361 | 4 | 94 | 1,386 | 1.79 | 743 | 4 || 4 (255 ms) |
| sft30m (30M) | 1 | g5.xlarge | 866 | 3 | 148 | 882 | 1.46 | 659 | 3 || 3 (196 ms) |
| sft30m (30M) | 1 | g6.xlarge | 724 | 1 | 177 | 766 | 1.21 | 604 | 2 || 2 (179 ms) |
| sft30m (30M) | 1 | g6e.xlarge | 769 | 2 | 166 | 774 | 1.30 | 593 | 1 || 1 (178 ms) |
| sft30m (30M) | 8 | g4dn.xlarge | 1,290 | 4 | 794 | 1,302 | 1.64 | 765 | 4 || 4 (308 ms) |
| sft30m (30M) | 8 | g5.xlarge | 957 | 3 | 1,070 | 965 | 1.50 | 664 | 3 || 3 (247 ms) |
| sft30m (30M) | 8 | g6.xlarge | 888 | 2 | 1,153 | 912 | 1.45 | 601 | 1 || 2 (231 ms) |
| sft30m (30M) | 8 | g6e.xlarge | 832 | 1 | 1,231 | 834 | 1.37 | 620 | 2 || 1 (227 ms) |
| sft30m (30M) | 32 | g4dn.xlarge | 868 | 3 | 4,719 | 885 | 1.07 | 810 | 4 || 4 (439 ms) |
| sft30m (30M) | 32 | g5.xlarge | 884 | 4 | 4,633 | 884 | 1.38 | 706 | 3 || 3 (388 ms) |
| sft30m (30M) | 32 | g6.xlarge | 761 | 1 | 5,381 | 782 | 1.23 | 623 | 2 || 2 (338 ms) |
| sft30m (30M) | 32 | g6e.xlarge | 820 | 2 | 4,994 | 820 | 1.35 | 618 | 1 || 1 (335 ms) |
| gpt2-medium (355M) | 1 | g4dn.xlarge | 2,767 | 4 | 46 | 2,906 | 1.86 | 2,483 | 4 || 4 (566 ms) |
| gpt2-medium (355M) | 1 | g5.xlarge | 2,007 | 3 | 64 | 2,022 | 1.64 | 2,263 | 3 || 2 (299 ms) |
| gpt2-medium (355M) | 1 | g6.xlarge | 1,698 | 2 | 75 | 1,814 | 1.58 | 1,927 | 1 || 3 (453 ms) |
| gpt2-medium (355M) | 1 | g6e.xlarge | 1,567 | 1 | 82 | 1,594 | 1.41 | 1,929 | 2 || 1 (217 ms) |
| gpt2-medium (355M) | 8 | g4dn.xlarge | 2,749 | 4 | 373 | 2,813 | 1.37 | 2,739 | 4 || 4 (1,063 ms) |
| gpt2-medium (355M) | 8 | g5.xlarge | 1,975 | 3 | 519 | 2,153 | 1.49 | 2,291 | 3 || 2 (404 ms) |
| gpt2-medium (355M) | 8 | g6.xlarge | 1,645 | 2 | 622 | 2,045 | 1.46 | 2,060 | 2 || 3 (561 ms) |
| gpt2-medium (355M) | 8 | g6e.xlarge | 1,626 | 1 | 630 | 1,634 | 1.43 | 2,037 | 1 || 1 (270 ms) |
| gpt2-medium (355M) | 32 | g4dn.xlarge | 2,885 | 4 | 1,420 | 2,885 | 0.94 | 2,959 | 4 || 4 (2,709 ms) |
| gpt2-medium (355M) | 32 | g5.xlarge | 1,752 | 2 | 2,338 | 1,987 | 1.18 | 2,476 | 3 || 2 (626 ms) |
| gpt2-medium (355M) | 32 | g6.xlarge | 1,780 | 3 | 2,301 | 2,618 | 1.25 | 2,163 | 2 || 3 (934 ms) |
| gpt2-medium (355M) | 32 | g6e.xlarge | 1,612 | 1 | 2,541 | 1,752 | 1.41 | 2,066 | 1 || 1 (417 ms) |
| gpt2-xl (1.5B) | 1 | g4dn.xlarge | 6,354 | 4 | 20 | 6,428 | 1.79 | 4,815 | 4 || 4 (2,135 ms) |
| gpt2-xl (1.5B) | 1 | g5.xlarge | 4,977 | 3 | 26 | 4,994 | 1.66 | 4,316 | 3 || 2 (1,065 ms) |
| gpt2-xl (1.5B) | 1 | g6.xlarge | 3,958 | 2 | 32 | 4,100 | 1.84 | 3,793 | 1 || 3 (1,870 ms) |
| gpt2-xl (1.5B) | 1 | g6e.xlarge | 2,997 | 1 | 43 | 3,011 | 1.50 | 3,814 | 2 || 1 (752 ms) |
| gpt2-xl (1.5B) | 8 | g4dn.xlarge | 5,004 | 4 | 205 | 5,008 | 1.25 | 5,190 | 4 || 4 (3,709 ms) |
| gpt2-xl (1.5B) | 8 | g5.xlarge | 4,893 | 3 | 209 | 4,899 | 1.52 | 4,514 | 3 || 2 (1,474 ms) |
| gpt2-xl (1.5B) | 8 | g6.xlarge | 3,298 | 2 | 311 | 4,431 | 1.53 | 4,057 | 2 || 3 (2,200 ms) |
| gpt2-xl (1.5B) | 8 | g6e.xlarge | 3,046 | 1 | 336 | 3,048 | 1.50 | 4,025 | 1 || 1 (894 ms) |
| gpt2-xl (1.5B) | 32 | g4dn.xlarge | 7,204 | 4 | 569 | 7,298 | 0.95 | 8,499 | 4 || 4 (9,065 ms) |
| gpt2-xl (1.5B) | 32 | g5.xlarge | 4,297 | 2 | 953 | 4,772 | 1.13 | 5,024 | 2 || 2 (2,041 ms) |
| gpt2-xl (1.5B) | 32 | g6.xlarge | 4,620 | 3 | 887 | 7,360 | 1.17 | 6,417 | 3 || 3 (3,304 ms) |
| gpt2-xl (1.5B) | 32 | g6e.xlarge | 2,981 | 1 | 1,374 | 3,792 | 1.43 | 4,182 | 1 || 1 (1,257 ms) |
| Qwen2.5-1.5B | 1 | g4dn.xlarge | 4,806 | 4 | 27 | 9,049 | 1.02 | 4,460 | 4 || 4 (1,864 ms) |
| Qwen2.5-1.5B | 1 | g5.xlarge | 4,488 | 3 | 29 | 4,539 | 1.19 | 3,937 | 3 || 2 (1,004 ms) |
| Qwen2.5-1.5B | 1 | g6.xlarge | 3,463 | 1 | 37 | 4,194 | 0.97 | 3,541 | 2 || 3 (1,690 ms) |
| Qwen2.5-1.5B | 1 | g6e.xlarge | 3,872 | 2 | 33 | 3,890 | 1.18 | 3,309 | 1 || 1 (682 ms) |
| Qwen2.5-1.5B | 8 | g4dn.xlarge | 5,163 | 4 | 198 | 8,278 | 1.00 | 4,744 | 4 || 4 (2,197 ms) |
| Qwen2.5-1.5B | 8 | g5.xlarge | 4,600 | 3 | 223 | 4,763 | 1.18 | 4,047 | 3 || 2 (1,116 ms) |
| Qwen2.5-1.5B | 8 | g6.xlarge | 4,198 | 2 | 244 | 5,400 | 0.99 | 3,734 | 2 || 3 (1,817 ms) |
| Qwen2.5-1.5B | 8 | g6e.xlarge | 3,987 | 1 | 257 | 4,104 | 1.19 | 3,496 | 1 || 1 (735 ms) |
| Qwen2.5-1.5B | 32 | g4dn.xlarge | 6,745 | 4 | 607 | 9,083 | 0.95 | 5,421 | 4 || 4 (3,595 ms) |
| Qwen2.5-1.5B | 32 | g5.xlarge | 4,592 | 2 | 892 | 5,235 | 1.12 | 4,313 | 3 || 2 (1,358 ms) |
| Qwen2.5-1.5B | 32 | g6.xlarge | 4,915 | 3 | 833 | 6,895 | 1.04 | 3,922 | 2 || 3 (2,202 ms) |
| Qwen2.5-1.5B | 32 | g6e.xlarge | 4,007 | 1 | 1,022 | 4,353 | 1.18 | 3,533 | 1 || 1 (877 ms) |

## 예측에서 관찰한 점 (7-2 실측으로 확인할 가설)
- **H1. 소형 모델은 오버헤드 지배**: sft30m decode 한 스텝에 GPU 커널 0.8~1.6ms, host(커널 실행 준비) 2.9~3.9ms. 배치 1→32에서 보정 전 decode가 약 5%만 증가 → 실측도 배치에 거의 무관해야 함.
- **H2. 미검증 gpt2 구조에서 배치가 커지면 오히려 빨라지는 예측**: T4에서 sft30m b1 1,361 → b32 868ms, gpt2-xl b1 6,354 → b8 5,004ms, L4에서 gpt2-xl b1 3,958 → b8 3,298ms. 보정 전 값은 배치에 따라 단조 증가하는데, 보정 배율이 b1에서 크고(1.5~1.86) b32에서 작아서(0.94~1.43) 순서가 뒤집힌다. **검증된 Qwen2.5는 b1 < b8 < b32로 단조 증가**하고 보정 배율도 0.95~1.19로 작다 → 보정 모델이 gpt2 구조에서 배치 방향으로 잘못 외삽하는지가 E1의 핵심 확인 사항.
- **H3. 순위가 배치에 따라 바뀜**: gpt2-xl b1은 g6e < g6 < g5 < g4dn이지만, b32는 g6e < g5 < g6 < g4dn. 예측 근거는 b1에서 g5의 host 시간(11.1ms/스텝)이 g6(7.6ms)보다 길고, b32에서 L4의 커널 시간(최대 45.8ms)이 A10G(32.8ms)보다 길다는 것. 즉 eager에서는 GPU뿐 아니라 인스턴스 CPU(host)도 순위를 좌우한다는 예측.
- **H4. P90 신뢰도**: Qwen2.5 g4dn b1의 P90(9,049ms)이 median(4,806ms)의 약 1.9배로 비정상적으로 넓다. P90은 진단값이므로 실측 P90과 비교만 하고 결론에는 쓰지 않는다.

## 분석 (7-2 실측 후 작성, 상세: `docs/experiments/e1/analysis.md`)
- E1: MAPE 전체 20.8% (Decode Ridge 보정 전과 같음). sft30m 제외 15.4% (보정 전 26.7%). 검증 구조 Qwen 13.3% vs 미검증 gpt2 23.3%. 48조건 중 43개가 CPU(host) 병목
- E2 (HF 기준): 시간·비용 순위 모두 예측 top-2에 실측 1등이 12/12 포함. 비용 기준으로는 12조건 모두 g4dn이 최저 → 7-5 필터는 top-2, 모드 B(vLLM)에서 재확인
- E2 (vLLM 기준, 상세: `docs/experiments/vllm/summary.md`): 시간 순위는 예측 top-2 = 12/12 유지(1등은 9/12가 g6e). **비용 순위는 top-2 = 5/12로 하락**(평균 손해 +9.8%, 최대 +30%) — 큰 모델에서 예측 3위인 g5가 1등. 예측 비용 3위는 12조건 모두 g5라 top-3이면 12/12 → 7-5 비용 필터는 top-3으로 변경
- 7-1 가설: H1 확인, H2 예측이 틀림(실측은 단조 증가), H3 확인, H4 확인
