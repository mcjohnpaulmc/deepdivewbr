# Campaign Intelligence on a single EC2 host (Docker Compose). No SSH: administer with AWS Systems Manager Session Manager.
terraform {
  required_version = ">= 1.6"
  required_providers { aws = { source = "hashicorp/aws", version = "~> 5.60" } }
}

provider "aws" {
  region = var.region
  default_tags { tags = { app = "campaign-intelligence", env = var.env } }
}

data "aws_caller_identity" "me" {}
data "aws_availability_zones" "az" { state = "available" }
data "aws_ssm_parameter" "al2023" { name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64" }

locals {
  name       = "ci-${var.env}"
  param_name = "/campaign-intelligence/${var.env}/secrets"
}

# ------------------------------------------------------------------ network
resource "aws_vpc" "this" {
  cidr_block           = "10.40.0.0/16"
  enable_dns_hostnames = true
  tags                 = { Name = local.name }
}

resource "aws_internet_gateway" "this" { vpc_id = aws_vpc.this.id }

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = "10.40.1.0/24"
  availability_zone       = data.aws_availability_zones.az.names[0]
  map_public_ip_on_launch = false
  tags                    = { Name = "${local.name}-public" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_default_security_group" "lockdown" { vpc_id = aws_vpc.this.id } # no rules: default SG denies everything

resource "aws_security_group" "web" {
  name        = "${local.name}-web"
  description = "HTTPS (and HTTP for the ACME challenge / redirect) only"
  vpc_id      = aws_vpc.this.id

  ingress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }
  ingress {
    description = "HTTP: Let's Encrypt challenge and redirect to HTTPS"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "Google APIs, OpenAI, ECR, SSM, S3, package mirrors, linked landing pages"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "HTTP for linked landing pages, ClamAV signature updates and OS packages"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "DNS"
    from_port   = 53
    to_port     = 53
    protocol    = "udp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "NTP"
    from_port   = 123
    to_port     = 123
    protocol    = "udp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ------------------------------------------------------------------ storage, image registry, secrets
resource "aws_s3_bucket" "artifacts" {
  bucket        = "ci-${var.env}-artifacts-${data.aws_caller_identity.me.account_id}"
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule { object_ownership = "BucketOwnerEnforced" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_versioning" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    id     = "transcripts"
    status = "Enabled"
    filter { prefix = "transcripts/" }
    expiration { days = var.retention_days }
    noncurrent_version_expiration { noncurrent_days = 30 }
  }
  rule {
    id     = "uploads"
    status = "Enabled"
    filter { prefix = "uploads/" }
    expiration { days = var.retention_days }
    noncurrent_version_expiration { noncurrent_days = 30 }
  }
  rule {
    id     = "backups"
    status = "Enabled"
    filter { prefix = "backups/" }
    expiration { days = 90 }
    noncurrent_version_expiration { noncurrent_days = 30 }
  }
}

resource "aws_s3_bucket_policy" "tls_only" {
  bucket = aws_s3_bucket.artifacts.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.artifacts]
}

resource "aws_ecr_repository" "app" {
  name                 = "campaign-intelligence"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
  encryption_configuration { encryption_type = "AES256" }
}

# The secret document is created with a placeholder; put the real JSON in with the AWS CLI (see README) so it never
# lands in Terraform state.
resource "aws_ssm_parameter" "secrets" {
  name  = local.param_name
  type  = "SecureString"
  value = jsonencode({ placeholder = "replace with: aws ssm put-parameter --overwrite ..." })
  lifecycle { ignore_changes = [value] }
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/campaign-intelligence"
  retention_in_days = 90
}

# ------------------------------------------------------------------ instance role (least privilege)
resource "aws_iam_role" "host" {
  name = "${local.name}-host"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.host.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "app" {
  name = "app"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "ReadOwnSecret", Effect = "Allow", Action = ["ssm:GetParameter"], Resource = aws_ssm_parameter.secrets.arn },
      { Sid = "Artifacts", Effect = "Allow", Action = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
      Resource = ["${aws_s3_bucket.artifacts.arn}/transcripts/*", "${aws_s3_bucket.artifacts.arn}/backups/*", "${aws_s3_bucket.artifacts.arn}/uploads/*"] },
      { Sid = "EcrAuth", Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
      { Sid = "EcrPull", Effect = "Allow", Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"],
      Resource = aws_ecr_repository.app.arn },
      { Sid = "Logs", Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"],
      Resource = "${aws_cloudwatch_log_group.app.arn}:*" },
    ]
  })
}

resource "aws_iam_instance_profile" "host" {
  name = "${local.name}-host"
  role = aws_iam_role.host.name
}

# ------------------------------------------------------------------ host
resource "aws_instance" "host" {
  ami                         = data.aws_ssm_parameter.al2023.value
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.web.id]
  iam_instance_profile        = aws_iam_instance_profile.host.name
  associate_public_ip_address = false
  monitoring                  = true

  metadata_options {
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 2          # containers on the Docker bridge need one extra hop to read role credentials
    http_endpoint               = "enabled"
  }

  root_block_device {
    volume_size           = 40
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/user-data.sh.tftpl", {
    region     = var.region
    image      = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
    registry   = split("/", aws_ecr_repository.app.repository_url)[0]
    domain     = var.domain
    acme_email = var.acme_email
    compose_version = var.compose_version
    compose_sha256  = var.compose_sha256
    compose    = base64encode(file("${path.module}/../../compose/docker-compose.yml"))
    caddyfile  = base64encode(file("${path.module}/../../compose/Caddyfile"))
    app_env = base64encode(join("\n", concat([
      "CI_ENVIRONMENT=prod",
      "CI_BASE_URL=https://${var.domain}",
      "CI_AWS_REGION=${var.region}",
      "CI_SSM_PARAMETER=${local.param_name}",
      "CI_S3_BUCKET=${aws_s3_bucket.artifacts.bucket}",
    ], [for k, v in var.app_settings : "${k}=${v}"])))
  })
  user_data_replace_on_change = true

  lifecycle { ignore_changes = [ami] }
  tags = { Name = local.name }
}

resource "aws_eip" "host" {
  domain   = "vpc"
  instance = aws_instance.host.id
}
