# Karpenter: "대기 중(Pending) 파드가 있으면 그 파드에 맞는 EC2를 직접 띄우고, 비면 지운다"
# 여기서는 AWS 쪽 준비물만 만든다. 컨트롤러 설치(helm)와 NodePool/EC2NodeClass는 k8s/karpenter/
#
#   Pending 파드 → Karpenter 컨트롤러(시스템 노드 위 파드) → EC2 CreateFleet → 새 노드가 클러스터에 등록
#                  └ 권한: Pod Identity로 받은 컨트롤러 역할         └ 권한: Karpenter 노드 역할 + access entry
#
# 출처: Karpenter v1.15.4 공식 cloudformation.yaml (website/content/en/docs/getting-started/...)를 Terraform으로 옮김
# 호환: Karpenter 1.15.x ↔ Kubernetes 1.37 (공식 호환표)

locals {
  karpenter_namespace = "kube-system"
  karpenter_sa        = "karpenter"
}

# ---- 1. Karpenter가 만드는 노드의 역할 ----
# 관리형 노드 그룹의 노드 역할과 같은 일을 함. 이름은 EC2NodeClass의 spec.role에 그대로 적는다
resource "aws_iam_role" "karpenter_node" {
  name = "KarpenterNodeRole-${local.name}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "karpenter_node" {
  for_each = toset([
    "arn:aws:iam::aws:policy/AmazonEKS_CNI_Policy",
    "arn:aws:iam::aws:policy/AmazonEKSWorkerNodePolicy",
    "arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryPullOnly", # ReadOnly보다 좁음 (pull만)
    "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore",       # SSH 없이 Session Manager로 노드 접속 (디버깅)
  ])
  role       = aws_iam_role.karpenter_node.name
  policy_arn = each.value
}

# 새 노드가 "나는 이 클러스터의 노드다"라고 API 서버에 인증할 수 있게 등록.
# EC2_LINUX 타입 = system:nodes 그룹 자동 부여 (관리형 노드 그룹은 EKS가 이걸 알아서 만들어 줌)
resource "aws_eks_access_entry" "karpenter_node" {
  cluster_name  = aws_eks_cluster.this.name
  principal_arn = aws_iam_role.karpenter_node.arn
  type          = "EC2_LINUX"
}

# ---- 2. 컨트롤러 역할 (Pod Identity) ----
# 신뢰 주체가 ec2가 아니라 pods.eks.amazonaws.com = "EKS Pod Identity Agent를 통해 특정 파드가 맡는 역할"
# 어떤 파드인지는 아래 association(namespace + ServiceAccount)이 정한다
resource "aws_iam_role" "karpenter_controller" {
  name = "${local.name}-karpenter"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })
}

resource "aws_eks_pod_identity_association" "karpenter" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = local.karpenter_namespace
  service_account = local.karpenter_sa
  role_arn        = aws_iam_role.karpenter_controller.arn
}

# 컨트롤러 권한. 핵심은 "태그 조건": 이 클러스터 태그가 붙은 인스턴스만 만들고 지울 수 있다
# → 같은 계정의 다른 EC2(예: 7-3 측정용)는 Karpenter가 절대 건드릴 수 없음
locals {
  region      = var.region
  account     = var.account_id
  cluster_tag = "aws:ResourceTag/kubernetes.io/cluster/${local.name}"
  request_tag = "aws:RequestTag/kubernetes.io/cluster/${local.name}"

  karpenter_policies = {
    NodeLifecycle = [
      {
        Sid    = "AllowScopedEC2InstanceAccessActions"
        Effect = "Allow"
        Resource = [
          "arn:aws:ec2:${local.region}::image/*",
          "arn:aws:ec2:${local.region}::snapshot/*",
          "arn:aws:ec2:${local.region}:*:security-group/*",
          "arn:aws:ec2:${local.region}:*:subnet/*",
          "arn:aws:ec2:${local.region}:*:capacity-reservation/*",
          "arn:aws:ec2:${local.region}:*:placement-group/*",
        ]
        Action = ["ec2:RunInstances", "ec2:CreateFleet"]
      },
      {
        Sid      = "AllowScopedEC2LaunchTemplateAccessActions"
        Effect   = "Allow"
        Resource = "arn:aws:ec2:${local.region}:*:launch-template/*"
        Action   = ["ec2:RunInstances", "ec2:CreateFleet"]
        Condition = {
          StringEquals = { (local.cluster_tag) = "owned" }
          StringLike   = { "aws:ResourceTag/karpenter.sh/nodepool" = "*" }
        }
      },
      {
        Sid    = "AllowScopedEC2InstanceActionsWithTags"
        Effect = "Allow"
        Resource = [
          "arn:aws:ec2:${local.region}:*:fleet/*",
          "arn:aws:ec2:${local.region}:*:instance/*",
          "arn:aws:ec2:${local.region}:*:volume/*",
          "arn:aws:ec2:${local.region}:*:network-interface/*",
          "arn:aws:ec2:${local.region}:*:launch-template/*",
          "arn:aws:ec2:${local.region}:*:spot-instances-request/*",
        ]
        Action = ["ec2:RunInstances", "ec2:CreateFleet", "ec2:CreateLaunchTemplate"]
        Condition = {
          StringEquals = {
            (local.request_tag)                   = "owned"
            "aws:RequestTag/eks:eks-cluster-name" = local.name
          }
          StringLike = { "aws:RequestTag/karpenter.sh/nodepool" = "*" }
        }
      },
      {
        Sid    = "AllowScopedResourceCreationTagging"
        Effect = "Allow"
        Resource = [
          "arn:aws:ec2:${local.region}:*:fleet/*",
          "arn:aws:ec2:${local.region}:*:instance/*",
          "arn:aws:ec2:${local.region}:*:volume/*",
          "arn:aws:ec2:${local.region}:*:network-interface/*",
          "arn:aws:ec2:${local.region}:*:launch-template/*",
          "arn:aws:ec2:${local.region}:*:spot-instances-request/*",
        ]
        Action = "ec2:CreateTags"
        Condition = {
          StringEquals = {
            (local.request_tag)                   = "owned"
            "aws:RequestTag/eks:eks-cluster-name" = local.name
            "ec2:CreateAction"                    = ["RunInstances", "CreateFleet", "CreateLaunchTemplate"]
          }
          StringLike = { "aws:RequestTag/karpenter.sh/nodepool" = "*" }
        }
      },
      {
        Sid      = "AllowScopedResourceTagging"
        Effect   = "Allow"
        Resource = "arn:aws:ec2:${local.region}:*:instance/*"
        Action   = "ec2:CreateTags"
        Condition = {
          StringEquals                = { (local.cluster_tag) = "owned" }
          StringLike                  = { "aws:ResourceTag/karpenter.sh/nodepool" = "*" }
          StringEqualsIfExists        = { "aws:RequestTag/eks:eks-cluster-name" = local.name }
          "ForAllValues:StringEquals" = { "aws:TagKeys" = ["eks:eks-cluster-name", "karpenter.sh/nodeclaim", "Name"] }
        }
      },
      {
        Sid    = "AllowScopedDeletion"
        Effect = "Allow"
        Resource = [
          "arn:aws:ec2:${local.region}:*:instance/*",
          "arn:aws:ec2:${local.region}:*:launch-template/*",
        ]
        Action = ["ec2:TerminateInstances", "ec2:DeleteLaunchTemplate"]
        Condition = {
          StringEquals = { (local.cluster_tag) = "owned" }
          StringLike   = { "aws:ResourceTag/karpenter.sh/nodepool" = "*" }
        }
      },
    ]

    IAMIntegration = [
      {
        # 노드 역할을 EC2에 "넘겨줄" 권한. 대상은 Karpenter 노드 역할 하나뿐
        Sid       = "AllowPassingInstanceRole"
        Effect    = "Allow"
        Resource  = aws_iam_role.karpenter_node.arn
        Action    = "iam:PassRole"
        Condition = { StringEquals = { "iam:PassedToService" = ["ec2.amazonaws.com"] } }
      },
      {
        Sid      = "AllowScopedInstanceProfileCreationActions"
        Effect   = "Allow"
        Resource = "arn:aws:iam::${local.account}:instance-profile/*"
        Action   = ["iam:CreateInstanceProfile"]
        Condition = {
          StringEquals = {
            (local.request_tag)                            = "owned"
            "aws:RequestTag/eks:eks-cluster-name"          = local.name
            "aws:RequestTag/topology.kubernetes.io/region" = local.region
          }
          StringLike = { "aws:RequestTag/karpenter.k8s.aws/ec2nodeclass" = "*" }
        }
      },
      {
        Sid      = "AllowScopedInstanceProfileTagActions"
        Effect   = "Allow"
        Resource = "arn:aws:iam::${local.account}:instance-profile/*"
        Action   = ["iam:TagInstanceProfile"]
        Condition = {
          StringEquals = {
            (local.cluster_tag)                             = "owned"
            "aws:ResourceTag/topology.kubernetes.io/region" = local.region
            (local.request_tag)                             = "owned"
            "aws:RequestTag/eks:eks-cluster-name"           = local.name
            "aws:RequestTag/topology.kubernetes.io/region"  = local.region
          }
          StringLike = {
            "aws:ResourceTag/karpenter.k8s.aws/ec2nodeclass" = "*"
            "aws:RequestTag/karpenter.k8s.aws/ec2nodeclass"  = "*"
          }
        }
      },
      {
        Sid      = "AllowScopedInstanceProfileActions"
        Effect   = "Allow"
        Resource = "arn:aws:iam::${local.account}:instance-profile/*"
        Action   = ["iam:AddRoleToInstanceProfile", "iam:RemoveRoleFromInstanceProfile", "iam:DeleteInstanceProfile"]
        Condition = {
          StringEquals = {
            (local.cluster_tag)                             = "owned"
            "aws:ResourceTag/topology.kubernetes.io/region" = local.region
          }
          StringLike = { "aws:ResourceTag/karpenter.k8s.aws/ec2nodeclass" = "*" }
        }
      },
    ]

    EKSIntegration = [{
      Sid      = "AllowAPIServerEndpointDiscovery"
      Effect   = "Allow"
      Resource = aws_eks_cluster.this.arn
      Action   = "eks:DescribeCluster"
    }]

    Interruption = [{
      Sid      = "AllowInterruptionQueueActions"
      Effect   = "Allow"
      Resource = aws_sqs_queue.karpenter.arn
      Action   = ["sqs:DeleteMessage", "sqs:GetQueueUrl", "sqs:ReceiveMessage"]
    }]

    ResourceDiscovery = [
      {
        Sid      = "AllowRegionalReadActions"
        Effect   = "Allow"
        Resource = "*"
        Action = [
          "ec2:DescribeCapacityReservations", "ec2:DescribeImages", "ec2:DescribeInstances",
          "ec2:DescribeInstanceStatus", "ec2:DescribeInstanceTypeOfferings", "ec2:DescribeInstanceTypes",
          "ec2:DescribeLaunchTemplates", "ec2:DescribePlacementGroups", "ec2:DescribeSecurityGroups",
          "ec2:DescribeSpotPriceHistory", "ec2:DescribeSubnets",
        ]
        Condition = { StringEquals = { "aws:RequestedRegion" = local.region } }
      },
      {
        # GPU 인스턴스용 AMI(NVIDIA 드라이버 포함판)를 SSM 공개 파라미터에서 찾음
        Sid      = "AllowSSMReadActions"
        Effect   = "Allow"
        Resource = "arn:aws:ssm:${local.region}::parameter/aws/service/*"
        Action   = "ssm:GetParameter"
      },
      {
        # 가격 조회: 조건을 만족하는 인스턴스 중 가장 싼 것을 고르는 데 사용
        Sid      = "AllowPricingReadActions"
        Effect   = "Allow"
        Resource = "*"
        Action   = "pricing:GetProducts"
      },
      {
        Sid      = "AllowUnscopedInstanceProfileListAction"
        Effect   = "Allow"
        Resource = "*"
        Action   = "iam:ListInstanceProfiles"
      },
      {
        Sid      = "AllowInstanceProfileReadActions"
        Effect   = "Allow"
        Resource = "arn:aws:iam::${local.account}:instance-profile/*"
        Action   = "iam:GetInstanceProfile"
      },
    ]
  }
}
# ZonalShift 정책은 뺌: enableZonalShift=false로 설치 (단일 NAT 구조라 AZ 이동의 이점이 작음)

resource "aws_iam_role_policy" "karpenter_controller" {
  for_each = local.karpenter_policies
  name     = "Karpenter${each.key}"
  role     = aws_iam_role.karpenter_controller.id
  policy   = jsonencode({ Version = "2012-10-17", Statement = each.value })
}

# ---- 3. 중단(interruption) 알림 큐 ----
# Spot 회수 2분 경고, 리밸런스 권고, 예정된 유지보수, 인스턴스 상태 변경 → EventBridge → SQS → Karpenter
# Karpenter가 미리 알면: 노드를 cordon/drain하고 대체 노드를 먼저 띄움 (E10 Spot 실험에서 사용)
resource "aws_sqs_queue" "karpenter" {
  name                      = local.name
  message_retention_seconds = 300
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue_policy" "karpenter" {
  queue_url = aws_sqs_queue.karpenter.url
  policy = jsonencode({
    Version = "2012-10-17"
    Id      = "EC2InterruptionPolicy"
    Statement = [
      {
        Effect    = "Allow"
        Principal = { Service = ["events.amazonaws.com", "sqs.amazonaws.com"] }
        Action    = "sqs:SendMessage"
        Resource  = aws_sqs_queue.karpenter.arn
      },
      {
        Sid       = "DenyHTTP"
        Effect    = "Deny"
        Principal = "*"
        Action    = "sqs:*"
        Resource  = aws_sqs_queue.karpenter.arn
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
    ]
  })
}

locals {
  karpenter_events = {
    ScheduledChange              = { source = ["aws.health"], "detail-type" = ["AWS Health Event"] }
    SpotInterruption             = { source = ["aws.ec2"], "detail-type" = ["EC2 Spot Instance Interruption Warning"] }
    Rebalance                    = { source = ["aws.ec2"], "detail-type" = ["EC2 Instance Rebalance Recommendation"] }
    InstanceStateChange          = { source = ["aws.ec2"], "detail-type" = ["EC2 Instance State-change Notification"] }
    CapacityReservationInterrupt = { source = ["aws.ec2"], "detail-type" = ["EC2 Capacity Reservation Instance Interruption Warning"] }
  }
}

resource "aws_cloudwatch_event_rule" "karpenter" {
  for_each      = local.karpenter_events
  name          = "${local.name}-karpenter-${each.key}"
  event_pattern = jsonencode(each.value)
}

resource "aws_cloudwatch_event_target" "karpenter" {
  for_each = local.karpenter_events
  rule     = aws_cloudwatch_event_rule.karpenter[each.key].name
  arn      = aws_sqs_queue.karpenter.arn
}

# ---- 4. 보안 그룹 찾기용 태그 ----
# Karpenter 노드에 EKS가 만든 클러스터 보안 그룹을 붙임 (컨트롤 플레인·관리형 노드와 서로 통신 허용된 SG)
# EC2NodeClass가 태그로 찾게 함 (서브넷과 같은 방식)
resource "aws_ec2_tag" "cluster_sg_discovery" {
  resource_id = aws_eks_cluster.this.vpc_config[0].cluster_security_group_id
  key         = "karpenter.sh/discovery"
  value       = local.name
}
