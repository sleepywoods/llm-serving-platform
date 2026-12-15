# 7-4 보안 1차: Secrets Manager + NetworkPolicy (2026-12-14)

## 문제
1. 라우터 API 키가 로컬 파일 → `kubectl create secret`으로만 존재. 쿠버네티스 Secret은 base64(암호화 아님)로 etcd에 저장되고, 원본·교체 이력·접근 감사가 없음. 클러스터를 다시 만들 때마다 손으로 넣어야 함
2. 쿠버네티스 기본값은 "모든 파드 ↔ 모든 파드 허용" → 어느 파드든 vLLM `:8000`에 **API 키 없이** 직접 요청 가능 = 라우터의 인증·요청량 제한(429)을 우회. 인터넷에 노출된 라우터가 뚫리면 어디로든 나갈 수 있음

## 1. Secrets Manager + Secrets Store CSI 드라이버
| 구성 | 내용 |
|---|---|
| 비밀 | `llm-platform/router-api-keys` (infra/registry, 클러스터와 수명 분리). 값은 Terraform에 넣지 않음(state에 평문) → CLI `put-secret-value` |
| 권한 | 역할 `llm-platform-router`: 이 비밀 하나에 `GetSecretValue`·`DescribeSecret`. Pod Identity로 SA `serving/router`, `serving/loadtest`에 연결 |
| 전달 | ASCP 차트 3.2.0(Secrets Store CSI 드라이버 포함, Pod Identity 토큰 audience 설정됨) → `SecretProviderClass`(`usePodIdentity: "true"`, `objectAlias: api-keys`) → 파드에 `/etc/router/api-keys` 파일로 마운트 |
| 쿠버네티스 Secret | **없음** (`syncSecret` 미사용 → etcd에 값이 남지 않음). 기존 Secret 삭제 |
| 교체 | 드라이버 자동 갱신(알파, 조회마다 API 요금)은 끔. 라우터가 시작할 때만 읽으므로 `put-secret-value` → `rollout restart` |

확인: 기존 Secret 삭제 + 라우터 재시작 후 ALB 경유 올바른 키 200 / 틀린 키 401. loadtest SA 파드도 마운트한 키로 200, 키 없이 401.

선택 이유 (External Secrets Operator 대신 CSI 드라이버): 라우터가 이미 파일에서 키를 읽음 → 코드 변경 0, 값이 쿠버네티스 Secret으로 복사되지 않음. 대가: 파드 시작 시 Secrets Manager 호출에 의존(비밀·권한 문제면 파드가 `ContainerCreating`에서 멈춤), 환경 변수로 쓰려면 파일에서 읽어야 함

## 2. NetworkPolicy (VPC CNI 네트워크 정책 에이전트)
- VPC CNI 애드온 v1.23.3에 `{"enableNetworkPolicy":"true"}` → `aws-node`에 `aws-eks-nodeagent`(eBPF) 컨테이너가 추가됨. **이걸 켜지 않으면 NetworkPolicy 객체는 만들어지지만 아무것도 막지 않음**
- standard 모드: 정책이 선택하지 않은 파드는 그대로 허용 → serving만 기본 차단

| 정책 | 허용 |
|---|---|
| `default-deny-ingress` | serving 모든 파드 들어오는 트래픽 차단 |
| `router-ingress` | 퍼블릭 서브넷 3개(ALB, target-type ip) · `app=loadtest` · monitoring → 8080 |
| `vllm-ingress` | `app=router` · `app=loadtest` · monitoring(Prometheus) → 8000 |
| `router-egress` | 라우터가 나가는 곳: kube-dns 53, vLLM 8000만 |

### 적용 전/후 (`k8s/security/np-test.sh`, 원본 `results/security/`)
| 경로 | 전 | 후 |
|---|---|---|
| default 네임스페이스 파드 → vLLM :8000 | OK | **BLOCKED** |
| serving 아무 파드 → vLLM :8000 | OK | **BLOCKED** |
| loadtest 라벨 → vLLM :8000 | OK | OK |
| default 파드 → router | OK | **BLOCKED** |
| monitoring → vLLM /metrics | OK | OK |
| router → vLLM | OK | OK |
| router → 인터넷 (checkip) | OK | **BLOCKED** |
| 노트북 → ALB → router → vLLM 생성 | 200 | 200 |
- 정책 적용 뒤 router·sft30m을 새로 띄워도 Ready(kubelet 프로브는 막히지 않음), Prometheus `up` = 1 유지

## 배운 점
- 정책은 "켜는 것"보다 **놓친 경로 찾기**가 어려움: 부하 테스트 Job이 지운 쿠버네티스 Secret을 `optional: true`로 읽고 있었음 → 키 없이 조용히 401이 났을 것. 의존 관계를 grep으로 찾아 SA·CSI로 옮김
- 네트워크 정책 위반은 오류가 아니라 **연결 시간 초과**로 나타남 → 적용 전/후 같은 검사를 돌리는 스크립트가 필요
- ALB(target-type ip)는 퍼블릭 서브넷 IP에서 파드로 직접 옴 → ipBlock을 VPC 전체(10.0.0.0/16)로 열면 모든 파드가 허용되는 셈이라 퍼블릭 서브넷만 지정

## 남은 것
- 나가는 트래픽 제한을 vLLM에도 (S3 게이트웨이, Pod Identity 에이전트 169.254.170.23, DNS 허용 필요)
- strict 모드(새 파드 기본 차단), 다른 네임스페이스(monitoring, keda, tools)
- VPC CNI 권한을 노드 역할에서 Pod Identity로 분리 (infra/eks/eks.tf 주석)
- 키 교체 자동화(드라이버 rotation + 라우터 파일 재로딩)
- 키 저장 방식: 지금은 평문 키 목록. 실무형은 키의 해시(SHA-256)만 저장하고 발급 시 한 번만 보여 줌 → Secrets Manager·파드 파일이 새도 키 원문은 안 나감
- 키 재로딩: 지금은 키를 바꾸면 rollout restart 필요 → 파일 변경 감지(드라이버 rotation 주기) 후 라우터가 다시 읽게
- 게이트웨이 대안(ADR 후보): API Gateway API 키 + 사용 계획(요청량 제한·할당량), Cognito(사용자 단위 인증). 직접 만든 라우터는 모델 라우팅·least outstanding·스트리밍 지표를 위해 유지, 키 관리만 맡기는 방식 검토

# 보안 2차 (2026-12-15, 코드와 로컬 검증까지. 클러스터 확인은 C 단계)
## 1. API 키를 해시로
- 문제: 비밀에 키 원문 목록이 있어, 비밀이나 파드 파일이 한 번 새면 모든 사용자의 키가 노출됨
- 변경: `<이름> sha256:<해시> [max_inflight=N]` 형식. 라우터는 받은 키를 해시해 찾음. 원문은 파일에도 메모리에도 없음
- 솔트 없는 SHA-256으로 충분한 이유: 키가 256비트 무작위라 사전 공격이 불가능. 사람이 정한 비밀번호라면 bcrypt·argon2가 필요
- 형식이 틀린 줄은 줄 번호만 로그에 남김(옛 형식이면 그 줄이 키 원문이라 내용을 찍으면 안 됨)
- 놓칠 뻔한 의존: 부하 테스트 Job이 라우터 비밀에서 원문을 읽고 있었음 → 전용 비밀(`loadtest-api-key`)과 전용 역할로 분리. 부하 테스트는 더 이상 다른 사용자의 키 목록을 읽을 수 없음

## 2. 키별 동시 요청 상한
- 문제: E13에서 파드 상한만 켜면 급증한 사용자 때문에 얌전한 사용자도 17.7% 거절됨
- 변경: 키 1개가 모델 1개에 동시에 보내는 수를 제한(키 파일 값이 우선, 없으면 차트의 `maxInflightPerKey`). 모델 전체 상한보다 먼저 검사
- 로컬 테스트: 상한 3인 키가 5개를 열면 200 3개·429 2개, 그동안 다른 키는 200. E13 조건의 재측정은 클러스터에서
- 한계: 라우터 파드마다 따로 셈. 남는 용량이 있어도 상한을 넘지 못함

## 3. vLLM 나가는 트래픽
- 허용: DNS, 인터넷 443, Pod Identity 에이전트(169.254.170.23:80). 사설 대역·인스턴스 메타데이터 차단. vLLM 사용 통계 전송도 끔(`VLLM_NO_USAGE_STATS`)
- 효과: 뚫려도 클러스터 안 다른 서비스로 옮겨 가지 못함. 한계: 443으로 바깥에 보내는 것은 못 막음 → 모든 모델을 S3로 옮긴 뒤 S3 IP 대역으로 좁히기

## 4. ECR 스캔 결과가 태그로 조회되지 않던 문제
- 증상: `scan_on_push = true`인데 기존 이미지 태그를 조회하면 `ScanNotFoundException`
- 처음 해석("스캔된 적이 없음")은 **틀림**. `docker buildx`가 출처 정보(provenance)를 함께 넣으면 태그가 이미지가 아니라 목록(OCI index)을 가리키고, 스캔은 안쪽의 실제 이미지에만 실행됨 → 안쪽 digest로 조회하면 COMPLETE
- 변경: CI에서 `--provenance=false`로 단일 이미지를 올려 태그로 바로 조회되게 함
- 현재 결과: 두 이미지 모두 CRITICAL 0, **HIGH 16** (모두 베이스 이미지 Debian 패키지: openssl, glibc, util-linux, perl). 기준은 CRITICAL만 실패 → HIGH는 남은 과제
