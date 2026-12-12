variable "region" {
  type    = string
  default = "us-east-1"
}

variable "aws_profile" {
  description = "aws login으로 받은 임시 자격 증명 프로필 (default 프로필은 다른 계정이라 쓰지 않음)"
  type        = string
  default     = "llm-platform"
}

variable "account_id" {
  description = "이 계정에서만 실행 (terraform.tfvars에 넣고 git 제외)"
  type        = string
}

variable "cluster_name" {
  type    = string
  default = "llm-platform"
}

variable "vpc_cidr" {
  type    = string
  default = "10.0.0.0/16" # IP 65,536개
}

variable "azs" {
  description = "AZ 3개: GPU 용량이 AZ마다 수시로 바뀌므로(7-3 g6e) Karpenter가 고를 후보를 늘림"
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}

variable "public_subnet_cidrs" {
  description = "ALB·NAT만 들어가므로 작게 (/24 = 256개)"
  type        = list(string)
  default     = ["10.0.0.0/24", "10.0.1.0/24", "10.0.2.0/24"]
}

variable "private_subnet_cidrs" {
  description = "노드와 파드. VPC CNI는 파드마다 VPC IP를 주고 노드가 여분 IP를 미리 잡으므로 크게 (/19 = 8,192개)"
  type        = list(string)
  default     = ["10.0.32.0/19", "10.0.64.0/19", "10.0.96.0/19"]
}
