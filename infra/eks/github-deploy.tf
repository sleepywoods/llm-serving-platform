# ---- E20 Push 방식: GitHub Actions가 밖에서 helm upgrade (실험 동안만) ----
# push_deploy_enabled 하나로 (1) API 주소 공개 (2) 배포용 역할 (3) 클러스터 출입 명단을 함께 켜고 끔
#   → 실험 뒤 false로 되돌리면 셋 다 사라짐. 하나만 남는 실수를 막기 위함
# 이미지 push 역할(infra/registry)과 분리: 빌드 작업은 클러스터 권한이 없고, 배포 작업은 ECR 쓰기 권한이 없음
variable "push_deploy_enabled" {
  type        = bool
  default     = false
  description = "true면 EKS API 주소를 모든 IP에 공개하고 GitHub Actions 배포용 역할을 만듦 (E20 실험용)"
}

variable "github_subject" {
  type        = string
  description = "배포 역할을 쓸 수 있는 GitHub 저장소와 브랜치 (infra/registry/github-actions.tf와 같은 값)"
  default     = "repo:sleepywoods@65394313/llm-serving-platform@1486803003:ref:refs/heads/main"
}

data "aws_iam_openid_connect_provider" "github" {
  count = var.push_deploy_enabled ? 1 : 0
  url   = "https://token.actions.githubusercontent.com"
}

resource "aws_iam_role" "github_deploy" {
  count                = var.push_deploy_enabled ? 1 : 0
  name                 = "${local.name}-github-deploy"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = data.aws_iam_openid_connect_provider.github[0].arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = var.github_subject
        }
      }
    }]
  })
}

# AWS 쪽 권한은 클러스터 주소와 인증서를 읽는 것뿐. 클러스터 안 권한은 아래 access entry가 정함
resource "aws_iam_role_policy" "github_deploy" {
  count = var.push_deploy_enabled ? 1 : 0
  name  = "DescribeCluster"
  role  = aws_iam_role.github_deploy[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "eks:DescribeCluster"
      Resource = aws_eks_cluster.this.arn
    }]
  })
}

resource "aws_eks_access_entry" "github_deploy" {
  count         = var.push_deploy_enabled ? 1 : 0
  cluster_name  = aws_eks_cluster.this.name
  principal_arn = aws_iam_role.github_deploy[0].arn
  # EditPolicy는 쿠버네티스 기본 자원만 다룸. ScaledObject 같은 CRD는 이 그룹에 묶은 Role로 (k8s/security/github-deploy-rbac.yaml)
  kubernetes_groups = ["github-deploy"]
}

resource "aws_eks_access_policy_association" "github_deploy" {
  count         = var.push_deploy_enabled ? 1 : 0
  cluster_name  = aws_eks_cluster.this.name
  principal_arn = aws_eks_access_entry.github_deploy[0].principal_arn
  policy_arn    = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSEditPolicy"
  access_scope {
    type       = "namespace"
    namespaces = ["serving"]
  }
}
