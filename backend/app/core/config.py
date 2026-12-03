"""Application settings.

Secrets are never hard-coded. In AWS they are loaded at start-up from SSM
Parameter Store (EC2, ``CI_SSM_PARAMETER``) or Secrets Manager (ECS,
``CI_SECRETS_MANAGER_ID``) as one JSON document. Locally they come from
environment variables or a git-ignored ``.env`` file.
"""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_SECRET = "dev-only-change-me-dev-only-change-me-dev-only-change-me-000"  # noqa: S105  # nosec B105 - refused outside dev


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CI_", env_file=".env", extra="ignore")

    environment: str = "dev"  # dev | test | staging | prod
    base_url: str = "http://localhost:8000"  # public URL; used for OAuth redirect, Origin checks and email links
    timezone: str = "Asia/Kolkata"

    # Google sign-in (OAuth 2.0 / OIDC, consent screen "Internal")
    allowed_email_domain: str = "mobius.example"
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")

    # Google Workspace service account (JSON key) used for Sheets, Drive, Docs and Gmail
    google_service_account_json: SecretStr = SecretStr("")
    mail_sender: str = ""  # Gmail API sender (domain-wide delegation, gmail.send only)

    # Data store spreadsheets and Drive folders
    sheets_master_id: str = ""
    sheets_config_id: str = ""
    sheets_logs_id: str = ""
    sheets_telemetry_id: str = ""
    sheet_template_id: str = ""
    data_sheets_folder_id: str = ""

    # Sessions
    session_secret: SecretStr = SecretStr(_DEV_SECRET)
    session_ttl_minutes: int = 480  # absolute lifetime
    session_idle_minutes: int = 60  # signed out after this long without a request
    session_secret_previous: SecretStr = SecretStr("")  # set during rotation; remove once old sessions have expired
    session_cookie_name: str = "ci_session"

    # Infrastructure
    redis_url: str = ""
    s3_bucket: str = ""
    clamav_host: str = ""  # e.g. "clamav"; when set, uploaded files are scanned
    clamav_port: int = 3310

    # AI
    openai_api_key: SecretStr = SecretStr("")

    # SMTP fallback for email (used only when mail_sender is empty)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""

    # Limits
    max_upload_mb: int = 25
    max_video_mb: int = 2048
    max_fetch_mb: int = 10

    # Secrets sources (AWS)
    ssm_parameter: str = ""
    secrets_manager_id: str = ""
    aws_region: str = "ap-south-1"

    # Local development only: in-memory store, seed data and a role picker on the sign-in page
    dev_mode: bool = False

    @property
    def is_production(self) -> bool:
        return self.environment in {"staging", "prod"}

    @property
    def cookie_secure(self) -> bool:
        return self.base_url.startswith("https://")

    def assert_safe_for_environment(self) -> None:
        """Refuse to start a production-like environment with development settings."""
        if self.environment not in {"dev", "test", "staging", "prod"}:
            raise RuntimeError("CI_ENVIRONMENT must be one of dev, test, staging, prod")
        real_google = bool(self.google_service_account_json.get_secret_value())
        weak = self.session_secret.get_secret_value() == _DEV_SECRET or len(self.session_secret.get_secret_value()) < 48
        if real_google and self.dev_mode:
            raise RuntimeError("CI_DEV_MODE can't be used with a real Google service account (it enables the development sign-in)")
        if real_google and weak:
            raise RuntimeError("CI_SESSION_SECRET must be a random value of at least 48 characters whenever real Google data is configured")
        prev = self.session_secret_previous.get_secret_value()
        if prev and len(prev) < 48:
            raise RuntimeError("CI_SESSION_SECRET_PREVIOUS must be a random value of at least 48 characters")
        if self.session_idle_minutes < 1:
            raise RuntimeError("CI_SESSION_IDLE_MINUTES must be at least 1")
        if self.dev_mode and self.environment != "dev":
            raise RuntimeError("CI_DEV_MODE is only allowed when CI_ENVIRONMENT=dev")
        if not self.is_production:
            return
        problems = []
        if self.session_secret.get_secret_value() == _DEV_SECRET or len(self.session_secret.get_secret_value()) < 48:
            problems.append("CI_SESSION_SECRET must be a random value of at least 48 characters")
        for name in ("google_client_id", "sheets_master_id", "sheets_config_id", "sheets_logs_id", "sheets_telemetry_id", "redis_url",
                     "s3_bucket"):
            if not getattr(self, name):
                problems.append(f"CI_{name.upper()} must be set")
        if not self.google_client_secret.get_secret_value():
            problems.append("CI_GOOGLE_CLIENT_SECRET must be set")
        if not self.google_service_account_json.get_secret_value():
            problems.append("CI_GOOGLE_SERVICE_ACCOUNT_JSON must be set")
        if self.allowed_email_domain in ("", "mobius.example"):
            problems.append("CI_ALLOWED_EMAIL_DOMAIN must be your Google Workspace domain")
        if not (self.mail_sender or self.smtp_host):
            problems.append("CI_MAIL_SENDER (Gmail API) or CI_SMTP_HOST must be set")
        if not self.base_url.startswith("https://"):
            problems.append("CI_BASE_URL must be https:// in production")
        if problems:
            raise RuntimeError("Unsafe production configuration: " + "; ".join(problems))


def _load_ssm(name: str, region: str) -> dict[str, str]:  # pragma: no cover - AWS only
    import boto3

    value = boto3.client("ssm", region_name=region).get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]
    data: dict[str, str] = json.loads(value)
    return data


def _load_secrets_manager(secret_id: str, region: str) -> dict[str, str]:  # pragma: no cover - AWS only
    import boto3

    payload = boto3.client("secretsmanager", region_name=region).get_secret_value(SecretId=secret_id)["SecretString"]
    data: dict[str, str] = json.loads(payload)
    return data


def load_settings() -> Settings:
    settings = Settings()
    overrides: dict[str, str] = {}
    if settings.ssm_parameter:
        overrides.update(_load_ssm(settings.ssm_parameter, settings.aws_region))
    if settings.secrets_manager_id:
        overrides.update(_load_secrets_manager(settings.secrets_manager_id, settings.aws_region))
    if overrides:
        # keys in the secret document are the setting names without the CI_ prefix, lower-case
        settings = Settings(**{**settings.model_dump(), **{k.lower().removeprefix("ci_"): v for k, v in overrides.items()}})
    settings.assert_safe_for_environment()
    return settings


@lru_cache
def get_settings() -> Settings:
    return load_settings()
