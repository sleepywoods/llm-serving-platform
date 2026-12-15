# 7-4 CI: GitHub Actions + OIDC (2026-12-15)

## 문제
이미지를 노트북에서 빌드해 커밋하지 않은 코드가 `-fix1`, `-e12` 같은 임시 태그로 올라감 → 이미지가 어떤 코드인지 알 수 없음.

## 구성 (`.github/workflows/ci.yml`)
| 작업 | 언제 | 내용 |
|---|---|---|
| router-tests | PR, push | 라우터 테스트 13개 |
| charts | PR, push | 모든 배포 값으로 lint·렌더링, 라우터 목록과 모델 값이 맞는지 |
| terraform | PR, push | fmt, validate (state가 로컬이라 plan은 못 함) |
| build | main push만, 위가 모두 통과한 뒤 | 바뀐 이미지만 빌드 → ECR push(태그 = git SHA) → 스캔, CRITICAL이면 실패 |

## 권한 (`infra/registry/github-actions.tf`)
- 장기 키 없음: GitHub OIDC 토큰 → STS → 1시간 임시 자격 증명
- 역할을 얻는 조건: 이 저장소의 **main 브랜치만**, 와일드카드 없이 정확히 일치. PR·포크는 불가
- 할 수 있는 일: ECR 저장소 2개에 push와 스캔 조회. 삭제·EKS·S3·비밀 접근 없음
- **주체 형식 주의**: 2026-07 이후 만든 저장소는 `repo:<소유자>@<ID>/<저장소>@<ID>:ref:...`. 흔한 예제 형식은 거부됨
- 외부 액션은 커밋 SHA로 고정

## 상태
IAM 역할 생성 완료(2026-12-15). 첫 실행 결과는 아래에 추가.
