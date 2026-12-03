variable "region" {
  type    = string
  default = "ap-south-1"
}
variable "env" {
  type    = string
  default = "prod"
}
variable "domain" { type = string }
variable "image_tag" {
  type    = string
  default = "1.6.1"
}
variable "redis_node_type" {
  type    = string
  default = "cache.t4g.small"
}
variable "allowed_cidrs" {
  type    = list(string)
  default = ["0.0.0.0/0"]
}
variable "retention_days" {
  type    = number
  default = 365
}
variable "app_settings" {
  type        = map(string)
  description = "Non-secret CI_* settings (same keys as the EC2 stack)"
  validation {
    condition     = alltrue([for k in keys(var.app_settings) : can(regex("^CI_[A-Z0-9_]+$", k)) && !contains(["CI_SESSION_SECRET", "CI_GOOGLE_CLIENT_SECRET", "CI_GOOGLE_SERVICE_ACCOUNT_JSON", "CI_OPENAI_API_KEY", "CI_REDIS_URL"], k)])
    error_message = "Keys must be non-secret CI_* settings; secrets go in Secrets Manager."
  }
}
