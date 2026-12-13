# 이미지 미러링 Job용 권한 (Pod Identity 두 번째 예시)
# 클러스터 안의 Job(crane)이 Docker Hub에서 받아 ECR mirror/*에 올린다
#   - 왜 내 PC가 아니라 클러스터에서? 36 GB 이미지를 집 회선으로 올리면 느림. AWS 안에서 복사
#   - 권한: mirror/* 저장소에 push만. 다른 저장소·다른 서비스는 불가
resource "aws_iam_role" "image_mirror" {
  name = "${local.name}-image-mirror"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })
}

resource "aws_iam_role_policy" "image_mirror" {
  name = "ECRPushMirror"
  role = aws_iam_role.image_mirror.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # 로그인 토큰은 저장소 단위가 아니라 계정 단위라 Resource "*"만 가능
        Effect   = "Allow"
        Action   = "ecr:GetAuthorizationToken"
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer",
          "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
        ]
        Resource = "arn:aws:ecr:${var.region}:${var.account_id}:repository/mirror/*"
      },
    ]
  })
}

resource "aws_eks_pod_identity_association" "image_mirror" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "tools"
  service_account = "image-mirror"
  role_arn        = aws_iam_role.image_mirror.arn
}
