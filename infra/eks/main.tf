# 7-4 EKS 서빙 플랫폼: 공통 설정 (provider, 공통 태그)
#
# 파일 구성 (단위별로 추가):
#   main.tf      provider, 공통 값
#   vpc.tf       VPC, 서브넷, IGW, NAT, 라우팅, S3 게이트웨이 엔드포인트   ← 1단위
#   eks.tf       EKS 클러스터, IAM Role, CPU 노드 그룹                    ← 2단위 (예정)
#
# 사용:
#   aws login --profile llm-platform
#   terraform init / plan / apply / destroy   (apply·destroy는 확인 후)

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
  allowed_account_ids = [var.account_id] # 다른 계정(default 프로필)으로 실행되면 거부

  default_tags {
    tags = {
      Project   = "llm-serving-platform"
      Stage     = "7-4"
      ManagedBy = "terraform"
    }
  }
}

locals {
  name = var.cluster_name
}
