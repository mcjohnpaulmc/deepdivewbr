# Campaign Intelligence: v1.6.1

This is the internal app for analysing sales campaigns across Email and LinkedIn (Phases 1–4). Leadership uses its scorecards to decide whether to run or stop each campaign. It is built to spec v1.6.1.

```
backend/                FastAPI API, Celery worker/beat, tests, Dockerfile
frontend/               Web app (plain HTML/JS/CSS, no build step), served by the API from the same container
  app/api/v1/           HTTP routes (auth, core, admin). Every route declares a permission guard; the app refuses to start otherwise.
  app/services/         Business logic: campaigns, sheet sync, analysis, insights, content (P3), meetings (P4), notify, reports
  app/store/            Google Sheets/Drive/Gmail adapter and the Sheets-backed tables (locks + version counters in Redis)
  app/ai/               OpenAI calls: prompts with JSON schemas, budget, cost metering, cache
  app/cli.py            Operator commands: check-config, bootstrap
  Dockerfile            One image for api, worker and beat (non-root, read-only root filesystem)
  requirements.lock.txt Pinned dependencies (pip-audit clean on 2026-12-03)
deploy/
  compose/              docker-compose.yml + Caddyfile (automatic HTTPS) for a single EC2 host
  terraform/ec2/        VPC, EC2 host, Elastic IP, ECR, S3, SSM secret, least-privilege role (recommended start)
  terraform/ecs/        ECS Fargate + ALB/ACM + WAF + ElastiCache (TLS/AUTH) + Secrets Manager (for scaling later)
```

## 1. Google Workspace set-up (once)

A Workspace super-admin and a Google Cloud project owner do these steps.

1. **Cloud project**: create a project and enable the **Google Sheets**, **Google Drive**, **Google Docs**, **Google Slides** and **Gmail** APIs.
2. **OAuth client (sign-in)**:
   - Set the OAuth consent screen to **Internal**. This means only your Workspace accounts can sign in.
   - Create a **Web application** client.
   - Set the authorised redirect URI to `https://<your-domain>/api/v1/auth/google/callback`.
   - Note the client ID and the client secret.
3. **Service account (data access)**: create a service account and a JSON key. Keep the key safe: it goes into the AWS secret only.
4. **Domain-wide delegation, limited to two scopes**:
   - In Admin console → Security → API controls, authorise the service account's client ID for exactly:
     - `https://www.googleapis.com/auth/gmail.send`: sends the reminders and alerts from `CI_MAIL_SENDER`, which must be a real mailbox. If you would rather not delegate this, set the `CI_SMTP_*` settings instead.
     - `https://www.googleapis.com/auth/drive.metadata.readonly`: before the app reads a brief, deck, flyer, notes Doc or recording, it asks Drive whether *that person* can open the file. Without this check, anyone could use the app's service account to read files they can't see themselves. With it, Drive's own sharing rules apply.
5. **Spreadsheets and folders**:
   - Create four empty Google Sheets: *CI Master*, *CI Config*, *CI Logs* and *CI Telemetry*.
   - Create one Drive folder for the users' data sheets and one for campaign briefs.
   - Upload the data-sheet template (v1.6.1) as a Google Sheet.
   - Share all of these with the service-account email as **Editor**. Nobody else needs access to the four system sheets.
   - Note each file's and folder's ID: the long part of its URL.

## 2. Secrets

All secrets live in **one JSON document**. It goes in AWS SSM Parameter Store for EC2, or in Secrets Manager for ECS. Do not put secrets in `app.env`, in Terraform variables, or in the image.

```json
{
  "session_secret": "<run: python -c 'import secrets;print(secrets.token_urlsafe(64))'>",
  "google_client_secret": "<OAuth client secret>",
  "google_service_account_json": "<the whole service-account key JSON, as one string>",
  "openai_api_key": "<OpenAI API key>"
}
```

## 3. Deploy on EC2 (recommended first)

Keep Terraform state in an encrypted S3 backend that only administrators can read. Add a `backend "s3"` block with `encrypt = true` and a lock table before the first `apply`.

```bash
cd deploy/terraform/ec2
cp terraform.tfvars.example terraform.tfvars      # fill in domain, email, Google IDs; restrict allowed_cidrs to office/VPN if you can
terraform init && terraform apply

# 1. Put the real secrets into SSM (never into Terraform state)
aws ssm put-parameter --overwrite --type SecureString --name "$(terraform output -raw secrets_parameter)" --value file://secrets.json
shred -u secrets.json

# 2. Build and push the image
REPO=$(terraform output -raw ecr_repository)
aws ecr get-login-password | docker login --username AWS --password-stdin "${REPO%%/*}"
docker build -f ../../../backend/Dockerfile -t "$REPO:1.6.1" ../../.. && docker push "$REPO:1.6.1"

# 3. Point DNS: an A record for your domain to $(terraform output -raw public_ip)

# 4. Start the stack and bootstrap (no SSH: use Session Manager)
aws ssm start-session --target "$(terraform output -raw instance_id)"
sudo /opt/ci/deploy.sh
cd /opt/ci && sudo docker compose exec api python -m app.cli check-config
sudo docker compose exec api python -m app.cli bootstrap --admin-email it-admin@yourdomain
```

Then open `https://<your-domain>` and sign in with the administrator email. From there:
- Invite users under **Administration → Users & access**. Each Sales or Marketing user gets a data sheet per practice.
- P2M can then adjust weights, widget presets and notification wording under **Business settings**.

**Upgrades:** image tags are immutable, so always push a new tag, then run `sudo /opt/ci/deploy.sh 1.6.2`.

**Backups:** the system sheets are copied to `s3://…/backups/` every night, and Google Sheets keeps its own version history.

## 4. Deploy on ECS Fargate (when you need more scale or availability)

```bash
cd deploy/terraform/ecs && terraform init && terraform apply
# Create the DNS validation records from the acm_validation_records output, then a CNAME from your domain to alb_dns_name.
aws secretsmanager put-secret-value --secret-id "$(terraform output -raw secret_id)" --secret-string file://secrets.json
# Push the image as above, then run bootstrap once with "aws ecs execute-command" or a one-off task overriding the command.
```

The `beat` service always runs exactly one task, so scheduled jobs never fire twice. The `api` service runs two tasks behind the load balancer, with a WAF in front that applies a rate limit and AWS's common rule set.

## 5. Settings (non-secret, `CI_*` environment variables)

| Variable | Purpose |
|---|---|
| `CI_ENVIRONMENT` | `prod` (or `staging`). Production refuses to start if a required setting is missing or unsafe. |
| `CI_BASE_URL` | Public HTTPS URL. Used for the OAuth redirect, the CSRF Origin check and links in emails. |
| `CI_ALLOWED_EMAIL_DOMAIN` | Your Workspace domain. Only invited users from this domain can sign in. |
| `CI_GOOGLE_CLIENT_ID` | OAuth client ID. |
| `CI_SHEETS_MASTER_ID`, `_CONFIG_ID`, `_LOGS_ID`, `_TELEMETRY_ID` | The four system spreadsheets. |
| `CI_SHEET_TEMPLATE_ID`, `CI_DATA_SHEETS_FOLDER_ID` | Data-sheet template and the folder new sheets are created in. |
| `CI_MAIL_SENDER` *or* `CI_SMTP_HOST`/`_PORT`/`_USER`/`_FROM` (+ `smtp_password` in the secret) | Outgoing email. |
| `CI_S3_BUCKET`, `CI_AWS_REGION` | Transcripts and backups. |
| `CI_SSM_PARAMETER` (EC2) / `CI_SECRETS_MANAGER_ID` (ECS) | Where the secret JSON is read from at start-up. |
| `CI_REDIS_URL`, `CI_CLAMAV_HOST` | Set by compose/Terraform. |
| `CI_TIMEZONE` | Default `Asia/Kolkata`. All schedules are in IST. |
| `CI_MAX_UPLOAD_MB` / `CI_MAX_VIDEO_MB` / `CI_MAX_FETCH_MB` | Limits: 25, 2048 and 10. |
| `CI_SESSION_TTL_MINUTES` / `CI_SESSION_IDLE_MINUTES` | Absolute session lifetime (480) and idle timeout (60). |

### Scheduled jobs (IST)

| When | Job |
|---|---|
| Friday 11:00 | Data-sheet reminder email (moves to Thursday if Friday is a configured holiday) |
| Friday 14:00 and daily 20:00 | Sync all data sheets, then recompute every campaign |
| 02:00 / 03:00 nightly | Recompute all campaigns / back up the system sheets to S3 |
| 09:00 daily | Administrator digest (sync failures, AI budget, access requests) |
| 1st of month 04:00 | Retention purge (telemetry, link snapshots, transcripts) |
| Every minute | Flush telemetry to the Telemetry sheet |

## 6. Local development

```bash
cd backend
pip install -r requirements.lock.txt && pip install -e ".[dev]"
CI_ENVIRONMENT=dev CI_DEV_MODE=true uvicorn --factory app.main:app_factory --reload
# open http://localhost:8000/api/v1/auth/dev and pick a seeded user (one per role). No Google or OpenAI account is needed in dev.
python -m pytest -q
ruff check app tests && bandit -q -r app && pip-audit -r requirements.lock.txt
```

## 7. Security model (summary)

- **Sign-in:**
  - Google OIDC with PKCE, state and nonce.
  - The ID token is verified for issuer, audience, expiry and the `hd` domain.
  - Only invited users get in. The Google account is pinned to the user on first sign-in.
- **Sessions:**
  - HMAC-signed, HttpOnly cookies that are `Secure` and `SameSite=Lax`, with an 8-hour absolute lifetime and a 60-minute idle timeout (`CI_SESSION_IDLE_MINUTES`).
  - Changing a user's role, practices or status ends their existing sessions.
  - Unsafe requests need a CSRF token (bound to the signed session) and an `Origin` or `Referer` that matches `CI_BASE_URL`. A request with neither is refused.
  - To rotate `session_secret` without signing everyone out: put the old value in the secret document as `session_secret_previous`, set the new `session_secret`, restart, and remove `session_secret_previous` after 8 hours.
- **Authorisation:**
  - Every route declares a permission, and the app will not start if one does not.
  - Data is filtered by role and practice. Records outside a user's scope return 404.
  - Sensitive fields (contact emails, deal values) are redacted unless the user is allowed to see them.
- **Data writes:**
  - Sheets are written as RAW values, so text is never run as a formula.
  - Text in XLSX and CSV exports is neutralised against formula injection.
  - Writes take Redis locks, so concurrent edits cannot overwrite each other.
- **Google files:** the app reads a Drive file only when the person whose brief or sheet row links to it can open it in Drive. This is checked as that person, so the shared service account can never be used to read someone else's files. Sheet copies are created with "editors can't share" switched on. Deactivating a user removes their access to their sheets.
- **Email alerts** follow the same practice scoping as the screens: a new hypothesis is emailed only to users who work in that practice.
- **Sign-out** revokes the session token on the server, not just in the browser.
- **Fetching linked content:**
  - Only public `http(s)` addresses are allowed.
  - DNS is resolved once, inside the connection, and the socket opens to the address that was just checked. A DNS-rebinding trick can't reach internal hosts.
  - Every redirect is re-checked, and an overall deadline stops slow-drip servers.
  - Size, time and content-type limits apply, and no proxy is used.
  - Google files are read only through the Drive API.
- **Uploads:**
  - The file type is detected from its content, not its name.
  - The zip-bomb check and ClamAV scan run before any parsing.
  - The upload goes through the same row validation as sheet sync.
- **AI:**
  - Untrusted content is clearly delimited, and outputs are validated against a JSON schema.
  - The monthly budget hard-stops bulk jobs, and every call's cost is logged.
- **Browser:**
  - Strict CSP: `script-src 'self'`, no inline script or style.
  - HSTS, `X-Frame-Options: DENY`, `nosniff` and a same-origin Referrer-Policy.
- **Infrastructure:**
  - Containers run as a non-root user with a read-only filesystem, all capabilities dropped and `no-new-privileges`.
  - There is no SSH: hosts are managed through Session Manager.
  - IMDSv2 is required. On EC2, a host firewall lets only the api, worker and beat containers reach the instance metadata service.
  - Recordings are probed and decoded by ffmpeg from local files only, in an allow-listed format.
  - S3 storage is encrypted, private and TLS-only.
  - Each AWS role can read only its own secret.
  - Redis is not exposed outside the host or VPC.
  - Telemetry truncates IP addresses and stores no message content.

### Known limits (by design or for a later release)

- **Landing pages** are analysed from their text and structure. There is no headless-browser screenshot, so pages that need JavaScript are marked *unreadable* rather than guessed at.
- **Google Sheets as a database** suits the expected volume, roughly tens of users and thousands of rows a week. Beyond that, move the tables to Postgres; the store layer is the only part that changes.
- **The frontend** is a small framework-free single-page app rather than the Next.js named in the spec. This keeps the strict CSP simple and the deployment to a single image.
