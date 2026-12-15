# ---- 라우터 → Secrets Manager 읽기 권한 (비밀은 infra/registry, 오래 사는 스택) ----
# 흐름: 라우터 파드(SA router) → Pod Identity → 이 역할 → GetSecretValue
#   실제 호출은 노드의 Secrets Store CSI 드라이버 + AWS 프로바이더(ASCP)가 파드의 토큰으로 대신 함 → 파일로 마운트
data "aws_secretsmanager_secret" "router_api_keys" {
  name = "llm-platform/router-api-keys"
}

resource "aws_iam_role" "router" {
  name               = "${local.name}-router"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy" "router" {
  name = "ReadRouterApiKeys"
  role = aws_iam_role.router.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource = data.aws_secretsmanager_secret.router_api_keys.arn # 이 비밀 하나만
    }]
  })
}

resource "aws_eks_pod_identity_association" "router" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "serving"
  service_account = "router"
  role_arn        = aws_iam_role.router.arn
}

# ---- 부하 테스트 Job → 자기 키 원문 읽기 ----
# 라우터 비밀에는 해시만 있어 호출에 쓸 수 없음. 부하 테스트는 "사용자"이므로 자기 키 원문만 따로 읽음
#   → 라우터는 원문을, 부하 테스트는 다른 사용자의 키 목록을 볼 수 없음
data "aws_secretsmanager_secret" "loadtest_api_key" {
  name = "llm-platform/loadtest-api-key"
}

resource "aws_iam_role" "loadtest" {
  name               = "${local.name}-loadtest"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy" "loadtest" {
  name = "ReadLoadtestApiKey"
  role = aws_iam_role.loadtest.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource = data.aws_secretsmanager_secret.loadtest_api_key.arn
    }]
  })
}

resource "aws_eks_pod_identity_association" "loadtest" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "serving"
  service_account = "loadtest"
  role_arn        = aws_iam_role.loadtest.arn
}

# ---- Alertmanager → Slack 웹훅 URL 읽기 (비밀은 infra/registry) ----
# 라우터와 같은 패턴: SA kps-kube-prometheus-stack-alertmanager → Pod Identity → 이 역할 → 비밀 1개만 읽기
data "aws_secretsmanager_secret" "alertmanager_slack_webhook" {
  name = "llm-platform/alertmanager-slack-webhook"
}

resource "aws_iam_role" "alertmanager" {
  name               = "${local.name}-alertmanager"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy" "alertmanager" {
  name = "ReadSlackWebhook"
  role = aws_iam_role.alertmanager.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource = data.aws_secretsmanager_secret.alertmanager_slack_webhook.arn
    }]
  })
}

resource "aws_eks_pod_identity_association" "alertmanager" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "monitoring"
  service_account = "kps-kube-prometheus-stack-alertmanager" # kube-prometheus-stack이 만드는 SA 이름
  role_arn        = aws_iam_role.alertmanager.arn
}
