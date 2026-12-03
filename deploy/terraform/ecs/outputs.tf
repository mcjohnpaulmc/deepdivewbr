output "alb_dns_name" { value = aws_lb.this.dns_name }
output "acm_validation_records" { value = aws_acm_certificate.this.domain_validation_options }
output "ecr_repository" { value = aws_ecr_repository.app.repository_url }
output "secret_id" { value = aws_secretsmanager_secret.app.name }
output "artifacts_bucket" { value = aws_s3_bucket.artifacts.bucket }
