# ---- AWS Load Balancer Controller 권한 (v3.7.1) ----
# 컨트롤러가 Ingress를 보고 ALB·타깃 그룹·보안 그룹을 만들고, 파드 IP를 타깃으로 등록한다 → 그만큼의 ELB·EC2 권한이 필요
# 정책은 공식 저장소 v3.7.1의 docs/install/iam_policy.json 그대로 (policies/에 버전과 함께 고정. 컨트롤러를 올릴 때 같이 갱신)
#   많은 쓰기 권한이 "elbv2.k8s.aws/cluster" 태그 조건으로 묶여 있어, 컨트롤러가 만든 리소스만 수정·삭제 가능
# 인증은 Karpenter와 같이 Pod Identity (kube-system/aws-load-balancer-controller). 공식 문서도 Pod Identity를 권장
resource "aws_iam_role" "lbc" {
  name = "${local.name}-aws-load-balancer-controller"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })
}

resource "aws_iam_role_policy" "lbc" {
  name   = "aws-load-balancer-controller-v3.7.1"
  role   = aws_iam_role.lbc.id
  policy = file("${path.module}/policies/aws-load-balancer-controller-v3.7.1.json")
}

resource "aws_eks_pod_identity_association" "lbc" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "kube-system"
  service_account = "aws-load-balancer-controller"
  role_arn        = aws_iam_role.lbc.arn
}
