# ---- GitHub Actions → ECR push (OIDC, 장기 액세스 키 없음) ----
# 흐름: Actions 작업이 GitHub에서 서명된 신분증(OIDC 토큰, 수 분 유효)을 받음 → AWS STS가 서명과 sub를 확인
#       → 1시간짜리 임시 자격 증명을 내줌. GitHub에 저장해 둔 AWS 키가 없으므로 샐 키도 없음
# 오래 사는 스택에 둠: 클러스터가 없어도 이미지는 빌드·push 해야 함
variable "github_subject" {
  type        = string
  description = "이 역할을 쓸 수 있는 GitHub 저장소와 브랜치 (OIDC sub 클레임)"
  # 2026-07 이후 만든 저장소는 sub에 변하지 않는 숫자 ID가 붙음: repo:<소유자>@<ID>/<저장소>@<ID>:...
  #   이름을 지우고 다른 사람이 같은 이름을 차지해도 ID가 달라 통과하지 못함. 옛 예제(repo:소유자/저장소:...)대로 쓰면 거부됨
  default = "repo:sleepywoods@65394313/llm-serving-platform@1486803003:ref:refs/heads/main"
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "github_ecr_push" {
  name                 = "llm-platform-github-ecr-push"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        # 와일드카드 없이 정확히 일치: main 브랜치 작업만. PR·다른 브랜치·포크는 역할을 얻지 못함
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = var.github_subject
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "github_ecr_push" {
  name = "PushAppImages"
  role = aws_iam_role.github_ecr_push.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ecr:GetAuthorizationToken" # 로그인 토큰. 저장소 단위로 제한할 수 없는 API
        Resource = "*"
      },
      {
        # 우리가 빌드하는 저장소 2개만. 삭제 권한 없음, 태그 덮어쓰기는 저장소 설정(IMMUTABLE)이 막음
        Effect = "Allow"
        Action = [
          "ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart",
          "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage",
          "ecr:DescribeImages", "ecr:DescribeImageScanFindings",
        ]
        Resource = [for r in aws_ecr_repository.app : r.arn]
      },
    ]
  })
}

output "github_ecr_push_role_arn" {
  value = aws_iam_role.github_ecr_push.arn
}
