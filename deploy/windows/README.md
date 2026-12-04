# Windows server deployment (pm2)

Runs the API, the Celery worker and the Celery beat scheduler under pm2, all on
loopback. It does not run its own public-facing proxy — this app is meant to
sit behind whatever reverse proxy already fronts other apps on this server
(IIS, nginx, ...), the same way they do. For AWS use `deploy/terraform` instead.

## Before you start
| Need | How |
|---|---|
| Python 3.12 or 3.13 | `winget install Python.Python.3.13` (3.14+ can't install the pinned dependencies) |
| Node + pm2 | `winget install OpenJS.NodeJS.LTS` then `npm install -g pm2` |
| ffmpeg | `winget install Gyan.FFmpeg` (recording transcription) |
| Redis | Memurai, or Redis in WSL2/Docker. Set `maxmemory-policy noeviction` and `appendonly yes`; session sign-out depends on it. |
| clamd | Uploads are **refused in prod** while `CI_CLAMAV_HOST` is empty. Run clamd, or accept that uploads are off. |
| AWS | An S3 bucket and an IAM user limited to it (`CI_S3_BUCKET` is required in prod). |
| Reverse proxy | A site on your existing IIS/nginx/etc., bound to your public hostname with your TLS certificate, proxying to `127.0.0.1:8444`. See "Reverse proxy" below. |

## Install and start
```powershell
git clone -b v1.6.1-app https://github.com/mcjohnpaulmc/deepdivewbr.git C:\apps\ci
cd C:\apps\ci
powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1
notepad backend\.env                                                 # fill it in

cd backend
.venv\Scripts\python -m app.cli check-config
.venv\Scripts\python -m app.cli bootstrap --admin-email it-admin@yourdomain.com
cd ..

pm2 start deploy\windows\ecosystem.config.cjs
pm2 save
pm2 status
curl http://127.0.0.1:8444/api/v1/health
```
Then point your reverse proxy at `127.0.0.1:8444` (see below) and open
`https://<your domain>` to sign in with the administrator email.

## Reverse proxy (any)
This app expects whatever sits in front of it to:
- Terminate TLS and forward plain HTTP to `127.0.0.1:8444`.
- Set (not append) `X-Forwarded-Proto` to `https` and `X-Forwarded-For` to the
  real client address — the app trusts the **last** entry of `X-Forwarded-For`
  for rate limiting and the audit log (see `backend/app/api/deps.py`), so a
  proxy that merely passes through a client-supplied header unchanged lets a
  client spoof its own address.
- Keep port 8444 and Redis unreachable from outside this host — only the
  proxy's own 80/443 need to be public.

For IIS specifically, `iis-web.config.example` in this folder is a ready-to-copy
`web.config` with the right URL Rewrite rule and server variables — the same
approach every other reverse-proxied app on an IIS box here already uses.
Needs URL Rewrite + Application Request Routing (with ARR's proxy feature
turned on) installed once per server, same as any other IIS-proxied app.

## Start on reboot
pm2 has no `pm2 startup` on Windows. Install [pm2-installer](https://github.com/jessety/pm2-installer) (runs pm2 as a service), then run `pm2 save` once the apps are up.

## Operate
```powershell
pm2 logs ci-api          # also ci-worker, ci-beat
pm2 restart ci-api
powershell -ExecutionPolicy Bypass -File deploy\windows\update.ps1    # git pull + dependencies + restart
```

## Notes
- Run **one** `ci-beat`. Two would send every reminder and sync twice.
- The worker uses the threads pool because Windows has no prefork pool.
- Secrets live in `backend\.env`, protected only by file permissions (EC2 uses SSM). Keep the server patched and the file private.
- The port can be changed with the `CI_PORT` environment variable when running `pm2 start` — update the reverse proxy's target to match.
- Rotate the session secret by putting the old value in `CI_SESSION_SECRET_PREVIOUS`, setting a new `CI_SESSION_SECRET`, restarting, and removing the old one after 8 hours.
