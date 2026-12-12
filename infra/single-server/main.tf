# 7-3 단일 서버 vLLM 서빙: ALB + 타깃 그룹 + 보안 그룹
#
# 만드는 것 (과금되는 것은 ALB뿐: 시간당 $0.0225 + LCU, 공인 IPv4 AZ당 약 $0.005)
#   - 보안 그룹 2개: ALB용(80 허용 대상 = allowed_cidrs), vLLM 타깃용(8000~8002 허용 대상 = ALB 보안 그룹)
#   - ALB(internet-facing) + 리스너 80 + 타깃 그룹(헬스체크 경로·포트는 변수 = E6 실험 조건)
# 타깃은 "인스턴스 + 포트" 목록. 한 GPU 인스턴스에 vLLM 2개(8000, 8002)를 띄워 타깃 2개로 등록할 수 있다
#   → 타깃이 1개면 ALB는 모두 unhealthy일 때 전부에게 보내는 fail-open이라 레디니스 효과가 안 보인다
# 만들지 않는 것: GPU·클라이언트 EC2 (중간 방식대로 콘솔에서 직접 띄움 → instance id를 변수로 받아 등록)
#
# 사용 (이 폴더에서):
#   terraform init
#   terraform plan                                  # 무엇이 생기는지 확인
#   terraform apply                                 # 비용 발생 시작
#   terraform apply -var 'targets=[{id="i-...",port=8000},{id="i-...",port=8002}]'   # 타깃 등록
#   terraform destroy                               # 끝나면 반드시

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
  region  = var.region
  profile = var.aws_profile
  # 다른 계정 자격 증명(예: default 프로필의 예전 프로젝트 키)으로 실행되면 아무것도 하지 않고 실패한다
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = {
      Project   = "llm-serving-platform"
      Stage     = "7-3"
      ManagedBy = "terraform"
    }
  }
}

# ---------- 기존 네트워크 (기본 VPC) 조회 ----------
data "aws_vpc" "default" {
  default = true
}

# ALB는 최소 2개 AZ의 서브넷이 필요하다. GPU 인스턴스를 띄울 AZ가 이 목록에 있어야 트래픽이 AZ를 넘지 않는다
data "aws_subnets" "alb" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
  filter {
    name   = "availability-zone"
    values = var.alb_azs
  }
}

# ---------- 보안 그룹 ----------
# ALB: 80 포트를 허용한 IP에서만. vLLM에는 인증이 없으므로 0.0.0.0/0으로 열지 않는다
# 주의: 같은 VPC의 클라이언트 EC2도 internet-facing ALB에는 공인 IP로 접속하므로
#       보안 그룹 참조가 아니라 클라이언트의 공인 IP/32를 allowed_cidrs에 넣어야 한다
resource "aws_security_group" "alb" {
  name        = "tf-7-3-alb"
  description = "7-3 ALB: HTTP 80 from allowed IPs only"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "alb_http" {
  for_each          = toset(var.allowed_cidrs)
  security_group_id = aws_security_group.alb.id
  cidr_ipv4         = each.value
  from_port         = 80
  to_port           = 80
  ip_protocol       = "tcp"
  description       = "HTTP from allowed IP"
}

resource "aws_vpc_security_group_egress_rule" "alb_to_target" {
  security_group_id            = aws_security_group.alb.id
  referenced_security_group_id = aws_security_group.target.id
  from_port                    = 8000
  to_port                      = 8002
  ip_protocol                  = "tcp"
  description                  = "ALB to vLLM targets (traffic + health checks)"
}

# vLLM 타깃: 8000~8002는 ALB에서만 (8001 = E6 "레디니스 없음" 조건의 항상-200 응답기). GPU 인스턴스를 띄울 때 이 보안 그룹을 bench-gpu(SSH용)와 함께 붙인다
resource "aws_security_group" "target" {
  name        = "tf-7-3-vllm-target"
  description = "7-3 vLLM target: 8000-8002 from ALB only"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "target_from_alb" {
  security_group_id            = aws_security_group.target.id
  referenced_security_group_id = aws_security_group.alb.id
  from_port                    = 8000
  to_port                      = 8002
  ip_protocol                  = "tcp"
  description                  = "vLLM from ALB"
}

# ---------- ALB ----------
resource "aws_lb" "this" {
  name               = "tf-7-3-vllm"
  load_balancer_type = "application"
  internal           = false
  security_groups    = [aws_security_group.alb.id]
  subnets            = data.aws_subnets.alb.ids
  # 스트리밍 응답은 토큰 사이 간격이 짧아 기본 60초면 충분. 긴 생성(수천 토큰)을 다룰 때 늘릴 값
  idle_timeout = 60
}

resource "aws_lb_target_group" "vllm" {
  name        = "tf-7-3-vllm"
  port        = 8000
  protocol    = "HTTP"
  target_type = "instance"
  vpc_id      = data.aws_vpc.default.id

  # E7: 타깃을 등록 해제한 뒤 진행 중인 요청을 기다려 주는 시간 (AWS 기본 300초)
  deregistration_delay = var.deregistration_delay_s

  # E6: 레디니스. vLLM의 /health는 엔진이 준비된 뒤에만 200을 돌려준다 (v0.35.0은 엔진 준비 후에야 포트를 연다)
  # "레디니스 없음" 조건: health_check_port=8001, path="/" → 모델 준비와 무관하게 항상 200 (프로세스 생존만 확인)
  # healthy가 되기까지 최소 interval × healthy_threshold = 10초, 장애 감지도 최소 10초
  health_check {
    path                = var.health_check_path
    port                = var.health_check_port
    protocol            = "HTTP"
    matcher             = "200"
    interval            = var.health_interval_s
    timeout             = 3
    healthy_threshold   = 2
    unhealthy_threshold = 2
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.vllm.arn
  }
}

# 타깃 등록 (빈 목록이면 등록하지 않음). 키 = "인스턴스:포트"
resource "aws_lb_target_group_attachment" "gpu" {
  for_each         = { for t in var.targets : "${t.id}:${t.port}" => t }
  target_group_arn = aws_lb_target_group.vllm.arn
  target_id        = each.value.id
  port             = each.value.port
}
