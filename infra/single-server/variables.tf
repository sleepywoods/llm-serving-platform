variable "region" {
  type    = string
  default = "us-east-1"
}

variable "aws_profile" {
  description = "aws login으로 만든 임시 자격 증명 프로필 (장기 액세스 키를 쓰지 않음)"
  type        = string
  default     = "llm-platform"
}

variable "account_id" {
  description = "작업 계정 ID. 다른 계정으로 실행되는 것을 막는다. terraform.tfvars에 둔다 (git 제외)"
  type        = string
}

variable "allowed_cidrs" {
  description = "ALB 80 포트를 허용할 IP 목록 (내 PC 공인 IP/32, 클라이언트 EC2 공인 IP/32)"
  type        = list(string)
}

variable "alb_azs" {
  description = "ALB 서브넷 AZ. GPU·클라이언트를 띄울 AZ를 포함 (g6e 용량 문제로 b 포함)"
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}

variable "targets" {
  description = "타깃으로 등록할 (GPU 인스턴스 ID, 포트) 목록. 빈 목록이면 등록하지 않음"
  type = list(object({
    id   = string
    port = number
  }))
  default = []
}

variable "health_check_path" {
  description = "E6 조건: /health(레디니스) 또는 /(항상-200 응답기)"
  type        = string
  default     = "/health"
}

variable "health_check_port" {
  description = "E6 조건: traffic-port(타깃 자신) 또는 8001(항상-200 응답기)"
  type        = string
  default     = "traffic-port"
}

variable "deregistration_delay_s" {
  description = "E7 실험 변수: 등록 해제 후 진행 중 요청을 기다리는 시간(초)"
  type        = number
  default     = 30
}

variable "health_interval_s" {
  description = "E6 실험 변수: 헬스체크 간격(초, 5~300)"
  type        = number
  default     = 5
}
