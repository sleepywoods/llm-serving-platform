# 오래 사는 리소스: 컨테이너 이미지 저장소(ECR)
# infra/eks는 작업이 끝날 때마다 destroy하지만, 이미지는 다시 받으면 NAT 요금과 시간이 들므로 따로 둔다
#   - infra/eks      : 매번 만들고 지움 (시간당 비용)
#   - infra/registry : 남겨 둠 (저장 요금만, GB-월 단위)
#
# 사용: terraform init / plan / apply (apply·destroy는 확인 후)

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }
}

provider "aws" {
  region              = var.region
  profile             = var.aws_profile
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = {
      Project   = "llm-serving-platform"
      Stage     = "7-4"
      ManagedBy = "terraform"
    }
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "aws_profile" {
  type    = string
  default = "llm-platform"
}

variable "account_id" {
  type        = string
  description = "허용할 AWS 계정 ID (다른 계정으로 실행되면 거부)"
}

# mirror/* : 외부(Docker Hub 등) 이미지를 그대로 복사해 둔 것. 태그는 원본과 같게, 덮어쓰기 금지
#   → 노드가 Docker Hub 대신 ECR에서 받음: 층(layer)은 S3 게이트웨이 엔드포인트로 (NAT 요금 없음)
locals {
  # onboarding-filter: CloudGPUFit 복사본이 들어 있어 CI가 아니라 로컬에서 빌드해 올림 (onboarding/filter/build.sh)
  mirror_repos = ["mirror/vllm-openai", "onboarding-filter"]
}

resource "aws_ecr_repository" "mirror" {
  for_each             = toset(local.mirror_repos)
  name                 = each.value
  image_tag_mutability = "IMMUTABLE" # 같은 태그로 다른 이미지를 올릴 수 없음 → "v0.35.0"은 항상 같은 내용

  image_scanning_configuration {
    scan_on_push = true # 기본 스캔(무료): 알려진 취약점(CVE) 목록
  }
}

# 태그 없는(덮어써져 떨어진) 이미지는 1일 뒤 삭제 → 저장 요금 누수 방지
resource "aws_ecr_lifecycle_policy" "mirror" {
  for_each   = aws_ecr_repository.mirror
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "untagged 1일 후 삭제"
      selection    = { tagStatus = "untagged", countType = "sinceImagePushed", countUnit = "days", countNumber = 1 }
      action       = { type = "expire" }
    }]
  })
}

output "mirror_repository_urls" {
  value = { for k, r in aws_ecr_repository.mirror : k => r.repository_url }
}

# 우리가 빌드하는 이미지: 태그는 git SHA (latest 금지). 7-4 CI/CD에서 Actions가 여기에 push
locals {
  app_repos = ["loadtest-client", "router"]
}

resource "aws_ecr_repository" "app" {
  for_each             = toset(local.app_repos)
  name                 = each.value
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
}

# 태그 없는 이미지 1일 후 삭제 + 최근 20개만 유지 (SHA 태그가 계속 쌓이는 것 방지)
resource "aws_ecr_lifecycle_policy" "app" {
  for_each   = aws_ecr_repository.app
  repository = each.value.name
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "untagged 1일 후 삭제"
        selection    = { tagStatus = "untagged", countType = "sinceImagePushed", countUnit = "days", countNumber = 1 }
        action       = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "최근 20개만 유지"
        selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 20 }
        action       = { type = "expire" }
      },
    ]
  })
}

output "app_repository_urls" {
  value = { for k, r in aws_ecr_repository.app : k => r.repository_url }
}

# ---- 모델 저장소 (S3) ----
# 왜: 파드가 뜰 때마다 HF Hub에서 받으면 (1) NAT 요금(GB당 $0.045, gpt2-xl 6.4 GB → 시작마다 약 $0.29)
#     (2) HF 장애·속도 제한에 서비스 시작이 묶임 (3) 같은 이름이라도 내용이 바뀔 수 있음
#   → 검증한 리비전을 한 번 복사해 두고, 노드는 S3 게이트웨이 엔드포인트로 받음 (NAT 안 지남, 전송 요금 없음)
# 경로 규칙: models/<HF 모델 ID>/<HF 커밋 sha>/  (리비전 = 불변 경로. 덮어쓰지 않고 새 경로에 올림)
# ECR과 같이 오래 사는 스택에 둠: 클러스터를 지워도 모델은 남음 (저장 요금 GB-월 약 $0.023)
resource "aws_s3_bucket" "models" {
  bucket = "llm-platform-models-${var.account_id}" # 버킷 이름은 전 세계에서 유일해야 함 → 계정 ID 붙임
}

resource "aws_s3_bucket_public_access_block" "models" {
  bucket                  = aws_s3_bucket.models.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# 소유권은 버킷 소유자로 고정(ACL 비활성). 접근은 IAM 정책으로만
resource "aws_s3_bucket_ownership_controls" "models" {
  bucket = aws_s3_bucket.models.id
  rule { object_ownership = "BucketOwnerEnforced" }
}

# 중간에 실패한 멀티파트 업로드 조각은 보이지 않는데 요금은 나감 → 1일 뒤 정리
resource "aws_s3_bucket_lifecycle_configuration" "models" {
  bucket = aws_s3_bucket.models.id
  rule {
    id     = "abort-incomplete-multipart"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
}

output "models_bucket" {
  value = aws_s3_bucket.models.bucket
}

# ---- 비밀 값 (Secrets Manager) ----
# 왜: 라우터 API 키를 지금까지 로컬 파일 → kubectl create secret으로 넣음 → 키가 etcd(쿠버네티스 Secret, base64)에만 있고
#     원본 관리·교체 이력·접근 감사(CloudTrail)가 없음. Secrets Manager를 원본으로 두고 파드가 IAM(Pod Identity)으로 읽게 함
# 값은 Terraform에 넣지 않음 (state 파일에 평문으로 남음) → 빈 비밀만 만들고 값은 CLI로 넣음:
#   aws secretsmanager put-secret-value --secret-id llm-platform/router-api-keys --secret-string file://<해시 파일>   (router/make_key.py 출력)
# 오래 사는 스택에 둠: 클러스터를 지워도 키는 유지. 요금 비밀 1개 월 $0.40 + API 1만 건당 $0.05
resource "aws_secretsmanager_secret" "router_api_keys" {
  name                    = "llm-platform/router-api-keys"
  description             = "Router API key hashes (SHA-256), one per line (read by router pods via Secrets Store CSI + Pod Identity)"
  recovery_window_in_days = 7 # 지워도 7일간 복구 가능 (그동안 같은 이름 재생성 불가)
}

output "router_api_keys_secret_arn" {
  value = aws_secretsmanager_secret.router_api_keys.arn
}

# ---- Alertmanager → Slack 수신 웹훅 URL ----
# 웹훅 URL은 "이 주소로 POST하면 채널에 글이 올라감" = 비밀번호와 같음 → Git·Helm values·k8s Secret에 두지 않음
# 값은 Terraform 밖에서 사람이 넣음 (state에 평문으로 남지 않게):
#   aws secretsmanager put-secret-value --secret-id llm-platform/alertmanager-slack-webhook --secret-string "<URL>"
# Alertmanager 파드가 Secrets Store CSI로 파일 마운트 → 설정의 api_url_file로 읽음. 요금 월 $0.40
resource "aws_secretsmanager_secret" "alertmanager_slack_webhook" {
  name                    = "llm-platform/alertmanager-slack-webhook"
  description             = "Slack incoming webhook URL for Alertmanager (read via Secrets Store CSI + Pod Identity)"
  recovery_window_in_days = 7
}

output "alertmanager_slack_webhook_secret_arn" {
  value = aws_secretsmanager_secret.alertmanager_slack_webhook.arn
}

# ---- 부하 테스트용 API 키 원문 ----
# 라우터 비밀(router-api-keys)에는 해시만 넣으므로, 라우터를 "사용자"로 호출하는 부하 테스트 Job은 자기 키 원문을 따로 읽음
# 요금 월 $0.40. 값은 CLI로 넣음 (k8s/README.md "API 키")
resource "aws_secretsmanager_secret" "loadtest_api_key" {
  name                    = "llm-platform/loadtest-api-key"
  description             = "Plaintext router API key used only by load test jobs"
  recovery_window_in_days = 7
}
