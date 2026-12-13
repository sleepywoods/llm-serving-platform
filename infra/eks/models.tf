# ---- 모델 저장소 접근 권한 (버킷은 infra/registry, 오래 사는 스택) ----
# 두 역할로 나눔 (최소 권한):
#   model-mirror (tools/model-mirror) : HF → S3 복사 Job. models/* 쓰기만
#   model-reader (serving/model-reader): vLLM 파드의 init 컨테이너. models/* 읽기만
locals {
  models_bucket = "llm-platform-models-${var.account_id}"
}

data "aws_iam_policy_document" "pod_identity_trust" {
  statement {
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    actions = ["sts:AssumeRole", "sts:TagSession"]
  }
}

resource "aws_iam_role" "model_mirror" {
  name               = "${local.name}-model-mirror"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy" "model_mirror" {
  name = "S3WriteModels"
  role = aws_iam_role.model_mirror.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:AbortMultipartUpload"]
      Resource = "arn:aws:s3:::${local.models_bucket}/models/*"
    }]
  })
}

resource "aws_eks_pod_identity_association" "model_mirror" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "tools"
  service_account = "model-mirror"
  role_arn        = aws_iam_role.model_mirror.arn
}

resource "aws_iam_role" "model_reader" {
  name               = "${local.name}-model-reader"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy" "model_reader" {
  name = "S3ReadModels"
  role = aws_iam_role.model_reader.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "arn:aws:s3:::${local.models_bucket}/models/*"
      },
      {
        # 폴더째 받기(s3 cp --recursive)는 목록 조회가 필요. 목록도 models/ 아래로만
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = "arn:aws:s3:::${local.models_bucket}"
        Condition = { StringLike = { "s3:prefix" = ["models/*"] } }
      },
    ]
  })
}

resource "aws_eks_pod_identity_association" "model_reader" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "serving"
  service_account = "model-reader"
  role_arn        = aws_iam_role.model_reader.arn
}
