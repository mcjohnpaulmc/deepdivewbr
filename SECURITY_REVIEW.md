# Security review: Campaign Intelligence v1.6.1

An independent reviewer, who had not seen the code before, did a cold review on 2026-12-03. They confirmed most findings with working reproductions. The reviewer then re-checked every fix, and the two regressions those fixes introduced, before release.

## Automated checks (final run)

| Check | Result |
|---|---|
| Tests (`pytest`) | 71 passed, 75% line coverage. Includes role/practice scope, CSRF, session revocation, SSRF (with DNS rebinding), body-size limits, upload limits, Drive ACL, settings validation and a no-inline-code check on the UI. |
| Lint (`ruff`, incl. flake8-bandit rules) | Clean |
| `bandit -r app` | 0 issues |
| `pip-audit` on `requirements.lock.txt` | No known vulnerabilities. The audit had flagged 25 issues in pypdf 6.17.0 and 2 in httplib2 0.20.4; both were upgraded. |
| Browser run, all 7 seeded users / 5 roles, every screen and tab | 0 console errors, 0 CSP violations |

## Findings and fixes

| # | Severity | Finding | Fix |
|---|---|---|---|
| 1 | High | Anyone could make the service account read any Drive file it had access to, by pasting its ID as a brief, deck, flyer, notes Doc or video. | Before every read, Drive is asked whether *that person* (the requester, or the owner of the sheet row) can open the file. The check runs as them through domain-wide delegation (`drive.metadata.readonly`). Briefs must be Google Docs. |
| 2 | Medium | New-hypothesis emails went to every user, crossing practice boundaries. | Emails go only to users who work in the campaign's practice. |
| 3 | Medium | A misspelt `CI_ENVIRONMENT` skipped the production checks, and dev mode could run against real data. | The environment must be dev, test, staging or prod. Weak secrets and dev mode are refused whenever a real Google service account is configured. |
| 4 | Medium | SSRF through DNS rebinding (a blind GET to internal hosts); a slow-drip server could hold a worker. | DNS is resolved once inside the connection, and the socket opens to the checked address before anything is sent. An overall deadline applies. |
| 5 | Medium | Sign-out only cleared the cookie. | The token is revoked server-side (Redis denylist). Redis uses `noeviction` so revocations are never dropped. |
| 6 | Low–Med | AI evidence quoted restricted message text to users without sensitive access. | Evidence, objections and quotes are redacted like the underlying fields. |
| 7 | Low–Med | A 20 KB XLSX could expand to gigabytes in memory; large CSVs were read fully into memory. | Declared dimensions are ignored. Columns, rows and non-empty cells are bounded, and CSV is streamed. |
| 8 | Low | File uploads bypassed campaign-status rules; the S3 archive prefix wasn't permitted. | Uploads follow the same status rules as sheet sync. The archive copy is best-effort, and IAM and lifecycle rules cover `uploads/`. |
| 9 | Low | A campaign owner could be anyone. | The owner must be an active Sales, Marketing or P2M user in the campaign's practice, including when a campaign moves practice. |
| 10 | Low | A line break in a campaign name broke email headers. | Profile fields are single-line, subjects are normalised, and bad recipients are dropped. |
| 11 | Low | Drive sharing drifted from app roles: leads, leavers and re-sharing by editors. | Sheets are copied with "editors can't share". Practice leads are validated and reconciled. Leavers lose access to their own sheets and lose any lead role. Reactivated users get their sheets back. |
| 12 | Low | The ECS Redis AUTH token was a plain environment variable. | It is injected from Secrets Manager. |
| 13 | Low | ffmpeg auto-detected formats on untrusted files. | Local-file protocol only, a format allow-list, and an explicit demuxer. |
| 14 | Low | Some settings weren't validated: division by zero, and a retention value that would delete all logs. | Every settings key is checked for type, allowed keys and range. |
| 15 | Low | Deployment gaps: IMDS reachable from every container, unpinned docker-compose download, worker blocked by a ClamAV start-up check. | Host firewall allows only the api, worker and beat containers to reach IMDS. The compose binary is pinned by SHA-256. Uploads fail closed when the scanner is unavailable. |

**Regressions found on re-check and fixed:**
- Large narrow XLSX files were being rejected.
- Reactivated users were locked out of their sheets.

Both now have tests.

## Residual risks (accepted, with mitigations)

- **Terraform state** contains the generated Redis token on ECS. Keep state in an encrypted, access-controlled S3 backend.
- **Shared drives** ignore `writersCanShare`. Keep the data-sheet folder in My Drive, or restrict sharing at the shared-drive level.
- **The service account is powerful by design** (Sheets and Drive editor on the app's files). Only share the four system sheets, the template and the two folders with it.
- **Not run here:** `terraform validate` (no Terraform binary in the build sandbox) and `docker build` (no Docker daemon). Run both in your pipeline before the first apply.
- **No code can be declared vulnerability-free.** Re-run `pip-audit` and the ECR image scan on every release, and review the access log under Administration → Security & audit.
