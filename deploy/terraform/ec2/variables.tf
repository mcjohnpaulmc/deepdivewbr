variable "region" {
  type    = string
  default = "ap-south-1"
}
variable "env" {
  type    = string
  default = "prod"
}
variable "domain" {
  type        = string
  description = "Public host name, e.g. campaigns.example.com. Point its DNS A record at the elastic IP output."
}
variable "acme_email" {
  type        = string
  description = "Contact email for Let's Encrypt certificates"
}
variable "instance_type" {
  type    = string
  default = "t3.large" # 2 vCPU / 8 GiB: api + worker + ClamAV (~3 GiB) + Redis
}
variable "image_tag" {
  type    = string
  default = "1.6.1"
}
variable "allowed_cidrs" {
  type        = list(string)
  description = "Who may reach HTTPS. Use your office/VPN ranges to keep the app off the open internet."
  default     = ["0.0.0.0/0"]
}
variable "retention_days" {
  type    = number
  default = 365
}
variable "app_settings" {
  type        = map(string)
  description = "Non-secret CI_* settings: CI_ALLOWED_EMAIL_DOMAIN, CI_GOOGLE_CLIENT_ID, CI_SHEETS_*_ID, CI_SHEET_TEMPLATE_ID, CI_DATA_SHEETS_FOLDER_ID, CI_MAIL_SENDER"
  validation {
    condition     = alltrue([for k in keys(var.app_settings) : can(regex("^CI_[A-Z0-9_]+$", k))])
    error_message = "Keys must be CI_* setting names."
  }
  validation {
    condition     = alltrue([for k in keys(var.app_settings) : !contains(["CI_SESSION_SECRET", "CI_GOOGLE_CLIENT_SECRET", "CI_GOOGLE_SERVICE_ACCOUNT_JSON", "CI_OPENAI_API_KEY"], k)])
    error_message = "Secrets go in the SSM parameter, not in app_settings."
  }
}
variable "compose_version" {
  type    = string
  default = "v2.29.7"
}
variable "compose_sha256" {
  type        = string
  description = "SHA-256 of docker-compose-linux-x86_64 for compose_version, copied from the release's checksums on github.com/docker/compose (verify it out of band)"
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.compose_sha256))
    error_message = "Give the 64-character hex SHA-256 of the docker-compose binary."
  }
}
