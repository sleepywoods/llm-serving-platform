output "alb_dns_name" {
  description = "클라이언트가 요청을 보낼 주소: http://<이 값>"
  value       = aws_lb.this.dns_name
}

output "target_group_arn" {
  value = aws_lb_target_group.vllm.arn
}

output "target_security_group_id" {
  description = "GPU 인스턴스를 띄울 때 bench-gpu와 함께 붙일 보안 그룹"
  value       = aws_security_group.target.id
}

output "alb_subnet_azs" {
  value = var.alb_azs
}
