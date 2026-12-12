# 네트워크: 퍼블릭(ALB, NAT) / 프라이빗(노드, 파드) 분리
#
#   인터넷 ── IGW ── 퍼블릭 서브넷 ×3 (ALB, NAT 1개는 1a에만)
#                          │
#                         NAT ── 프라이빗 서브넷 ×3 (노드, 파드): 밖으로 나가기만 가능
#                                    └─ S3 게이트웨이 엔드포인트 (무료): S3·ECR 이미지 층은 NAT를 거치지 않음
#
# 비용이 드는 것: NAT Gateway(시간 + GB당 처리), NAT의 공인 IPv4(EIP). 나머지(VPC, 서브넷, 라우팅, IGW, S3 게이트웨이 엔드포인트)는 무료

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true # EKS 노드 등록과 VPC 엔드포인트 사설 DNS에 필요

  tags = { Name = local.name }
}

# 인터넷 게이트웨이: 퍼블릭 서브넷이 인터넷과 직접 주고받는 출입구
resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = local.name }
}

# ---- 서브넷 ----
# 태그의 의미:
#   kubernetes.io/role/elb = 1          AWS Load Balancer Controller가 internet-facing ALB를 둘 서브넷을 찾는 표시
#   kubernetes.io/role/internal-elb = 1 internal ALB/NLB용 서브넷 표시
#   karpenter.sh/discovery = <클러스터>  Karpenter가 GPU 노드를 띄울 서브넷을 찾는 표시 (3단위에서 사용)
resource "aws_subnet" "public" {
  count             = length(var.azs)
  vpc_id            = aws_vpc.this.id
  availability_zone = var.azs[count.index]
  cidr_block        = var.public_subnet_cidrs[count.index]
  # 퍼블릭 서브넷이어도 자동 공인 IP는 끔: 여기엔 ALB·NAT만 두고 인스턴스는 두지 않는다
  map_public_ip_on_launch = false

  tags = {
    Name                     = "${local.name}-public-${var.azs[count.index]}"
    "kubernetes.io/role/elb" = "1"
  }
}

resource "aws_subnet" "private" {
  count             = length(var.azs)
  vpc_id            = aws_vpc.this.id
  availability_zone = var.azs[count.index]
  cidr_block        = var.private_subnet_cidrs[count.index]

  tags = {
    Name                              = "${local.name}-private-${var.azs[count.index]}"
    "kubernetes.io/role/internal-elb" = "1"
    "karpenter.sh/discovery"          = local.name
  }
}

# ---- NAT (1개, 1a) ----
# 트레이드오프: AZ마다 두면 시간당 $0.09 추가(2개). 1개면 1a 장애 시 모든 노드가 밖으로 못 나감(SPoF),
# 1b·1c 노드의 외부 트래픽은 AZ를 건너 1a NAT까지 감(AZ 간 전송 요금). 포트폴리오 실험 기간만 켜므로 1개로 둔다
resource "aws_eip" "nat" {
  domain = "vpc"
  tags   = { Name = "${local.name}-nat" }
}

resource "aws_nat_gateway" "this" {
  allocation_id = aws_eip.nat.id
  subnet_id     = aws_subnet.public[0].id
  tags          = { Name = local.name }

  depends_on = [aws_internet_gateway.this] # NAT는 IGW가 있어야 밖으로 나갈 수 있음
}

# ---- 라우팅 ----
# 퍼블릭: 0.0.0.0/0 → IGW (직접 인터넷)
resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${local.name}-public" }
}

resource "aws_route" "public_internet" {
  route_table_id         = aws_route_table.public.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.this.id
}

resource "aws_route_table_association" "public" {
  count          = length(var.azs)
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# 프라이빗: 0.0.0.0/0 → NAT (나가기만 가능). NAT가 1개라 세 AZ가 테이블 하나를 공유
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${local.name}-private" }
}

resource "aws_route" "private_nat" {
  route_table_id         = aws_route_table.private.id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.this.id
}

resource "aws_route_table_association" "private" {
  count          = length(var.azs)
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# ---- S3 게이트웨이 엔드포인트 (무료) ----
# 프라이빗 라우팅 테이블에 "S3 주소 대역 → 엔드포인트" 경로가 추가됨 (0.0.0.0/0 → NAT보다 구체적이라 우선)
# ECR은 이미지 층을 S3에 저장 → ECR에서 받는 36 GB 이미지 층이 NAT($0.045/GB)를 거치지 않을 것 (apply 후 NAT 처리 바이트로 확인할 가설)
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
  tags              = { Name = "${local.name}-s3" }
}
