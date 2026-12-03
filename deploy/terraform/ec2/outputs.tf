output "public_ip" { value = aws_eip.host.public_ip }
output "instance_id" { value = aws_instance.host.id }
output "ecr_repository" { value = aws_ecr_repository.app.repository_url }
output "artifacts_bucket" { value = aws_s3_bucket.artifacts.bucket }
output "secrets_parameter" { value = aws_ssm_parameter.secrets.name }
