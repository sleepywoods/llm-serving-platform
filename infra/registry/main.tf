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
  mirror_repos = ["mirror/vllm-openai"]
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
