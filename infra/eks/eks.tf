# EKS: 컨트롤 플레인(AWS 관리) + CPU 관리형 노드 그룹 (시스템, Karpenter, LB Controller, 모니터링, 라우터)
# GPU 노드는 여기서 만들지 않는다 → 3단위에서 Karpenter가 필요할 때 만들고 지운다
#
#   [AWS 계정 밖, AWS가 운영]  컨트롤 플레인: API 서버, etcd, 스케줄러   ← $0.10/h (표준 지원 버전)
#              │ (노드는 kubelet으로 API 서버에 붙음, 프라이빗 서브넷의 ENI를 통해)
#   [우리 VPC 프라이빗 서브넷]  CPU 노드 2대 (관리형 노드 그룹)            ← EC2 요금

# ---- IAM Role 1: 클러스터 ----
# 컨트롤 플레인이 우리 계정 안에서 ENI·보안 그룹 등을 만들 때 쓰는 역할. "누가 이 역할을 맡을 수 있나" = eks.amazonaws.com
resource "aws_iam_role" "cluster" {
  name = "${local.name}-cluster"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })
}

resource "aws_iam_role_policy_attachment" "cluster" {
  role       = aws_iam_role.cluster.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEKSClusterPolicy"
}

# ---- 클러스터 ----
resource "aws_eks_cluster" "this" {
  name     = local.name
  version  = var.kubernetes_version
  role_arn = aws_iam_role.cluster.arn

  vpc_config {
    # 컨트롤 플레인이 노드와 통신할 ENI를 둘 서브넷 = 프라이빗
    subnet_ids = aws_subnet.private[*].id
    # API 서버 주소: 노드는 VPC 안(사설)으로, 나는 인터넷(공개)으로 접속. 공개 쪽은 내 IP만
    endpoint_private_access = true
    endpoint_public_access  = true
    public_access_cidrs     = var.push_deploy_enabled ? ["0.0.0.0/0"] : var.api_allowed_cidrs # 공개는 E20 Push 실험 동안만 (github-deploy.tf)
  }

  access_config {
    # 인증: aws-auth ConfigMap 대신 access entry(AWS API로 "이 IAM 주체는 이 권한") 방식만 사용
    authentication_mode = "API"
    # 클러스터를 만든 주체(지금 aws login한 역할)를 관리자로 자동 등록.
    # 우리 역할 ARN에는 경로(/managed/)가 있어 access entry를 직접 쓰면 형식 확인이 필요 → 우선 EKS의 자동 등록 사용
    bootstrap_cluster_creator_admin_permissions = true
  }

  depends_on = [aws_iam_role_policy_attachment.cluster]
}

# ---- IAM Role 2: 노드 ----
# 노드(EC2)의 kubelet이 클러스터에 붙고, ECR에서 이미지를 받고, 파드 IP(ENI)를 붙일 때 쓰는 역할
resource "aws_iam_role" "node" {
  name = "${local.name}-node"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "node" {
  for_each = toset([
    "arn:aws:iam::aws:policy/AmazonEKSWorkerNodePolicy",          # 클러스터에 노드로 등록
    "arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly", # ECR 이미지 받기 (읽기만)
    # VPC CNI가 파드용 ENI·IP를 붙이는 권한. 노드의 모든 파드가 이 권한을 빌려 쓸 수 있는 구조라
    # 최소 권한으로는 vpc-cni만 Pod Identity로 주는 것이 낫다 → 보안 단계에서 개선 후보로 기록
    "arn:aws:iam::aws:policy/AmazonEKS_CNI_Policy",
  ])
  role       = aws_iam_role.node.name
  policy_arn = each.value
}

# ---- CPU 관리형 노드 그룹 ----
# "관리형" = 노드 생성·AMI 업데이트·드레이닝을 EKS가 대신 해 줌 (Auto Scaling 그룹을 EKS가 소유)
resource "aws_eks_node_group" "system" {
  cluster_name    = aws_eks_cluster.this.name
  node_group_name = "system"
  node_role_arn   = aws_iam_role.node.arn
  subnet_ids      = aws_subnet.private[*].id # 프라이빗만: 노드에 공인 IP 없음

  ami_type       = "AL2023_x86_64_STANDARD" # EKS 최적화 Amazon Linux 2023 (AL2는 지원 종료)
  instance_types = [var.system_instance_type]
  capacity_type  = "ON_DEMAND" # 시스템 노드가 Spot 회수로 사라지면 Karpenter 자신도 사라짐
  disk_size      = 30          # GiB. 시스템 이미지만 (GPU 노드 디스크는 Karpenter에서 따로)

  scaling_config {
    desired_size = 2 # 2대: 한 대가 교체·장애여도 CoreDNS·Karpenter가 살아 있게
    min_size     = 2
    max_size     = 3
  }

  update_config {
    max_unavailable = 1 # AMI 업데이트 때 한 대씩 교체
  }

  depends_on = [aws_iam_role_policy_attachment.node]
}

# ---- 관리형 애드온 ----
# EKS가 버전을 관리하는 클러스터 필수 구성 요소. 버전을 비우면 이 쿠버네티스 버전의 기본 버전
resource "aws_eks_addon" "this" {
  for_each = toset([
    "vpc-cni",                # 파드에 VPC IP 부여
    "kube-proxy",             # Service → 파드 라우팅 규칙
    "coredns",                # 클러스터 안 DNS (노드가 있어야 뜸)
    "eks-pod-identity-agent", # 파드 → AWS 권한 (Karpenter, LB Controller가 3단위에서 사용)
  ])
  cluster_name                = aws_eks_cluster.this.name
  addon_name                  = each.value
  resolve_conflicts_on_create = "OVERWRITE" # 클러스터 생성 때 깔린 기본 버전을 관리형으로 넘겨받음
  resolve_conflicts_on_update = "OVERWRITE"
  # 보안: VPC CNI의 네트워크 정책 에이전트(eBPF)를 켜야 NetworkPolicy가 실제로 적용됨
  #   (끄면 NetworkPolicy 객체는 만들어지지만 아무것도 막지 않음 = 조용한 실패)
  #   standard 모드: 정책이 없는 파드는 전부 허용, 정책이 선택한 파드만 제한
  configuration_values = each.value == "vpc-cni" ? jsonencode({ enableNetworkPolicy = "true" }) : null

  depends_on = [aws_eks_node_group.system]
}
