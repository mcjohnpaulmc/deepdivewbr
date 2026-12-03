# Windows server deployment (pm2)

Runs the API, the Celery worker, the Celery beat scheduler and Caddy (HTTPS) under pm2. For AWS use `deploy/terraform` instead.

## Before you start
| Need | How |
|---|---|
| Python 3.12 or 3.13 | `winget install Python.Python.3.13` (3.14+ can't install the pinned dependencies) |
| Node + pm2 | `winget install OpenJS.NodeJS.LTS` then `npm install -g pm2` |
| Caddy | `winget install Caddy.Caddy` |
| ffmpeg | `winget install Gyan.FFmpeg` (recording transcription) |
| Redis | Memurai, or Redis in WSL2/Docker. Set `maxmemory-policy noeviction` and `appendonly yes`; session sign-out depends on it. |
| clamd | Uploads are **refused in prod** while `CI_CLAMAV_HOST` is empty. Run clamd, or accept that uploads are off. |
| AWS | An S3 bucket and an IAM user limited to it (`CI_S3_BUCKET` is required in prod). |
| DNS and ports | A public name pointing at this server, ports 80/443 reachable (Let's Encrypt). For internal-only use, replace the Caddy `tls` with your own certificate. |

## Install and start
```powershell
git clone -b v1.6.1-app https://github.com/mcjohnpaulmc/deepdivewbr.git C:\apps\ci
cd C:\apps\ci
powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1 -OpenFirewall   # -OpenFirewall needs an admin shell
notepad backend\.env                                                                # fill it in

cd backend
.venv\Scripts\python -m app.cli check-config
.venv\Scripts\python -m app.cli bootstrap --admin-email it-admin@yourdomain.com
cd ..

pm2 start deploy\windows\ecosystem.config.cjs
pm2 save
pm2 status
curl http://127.0.0.1:8444/api/v1/health
```
Open `https://<your domain>` and sign in with the administrator email.

## Start on reboot
pm2 has no `pm2 startup` on Windows. Install [pm2-installer](https://github.com/jessety/pm2-installer) (runs pm2 as a service), then run `pm2 save` once the apps are up.

## Operate
```powershell
pm2 logs ci-api          # also ci-worker, ci-beat, ci-caddy
pm2 restart ci-api
powershell -ExecutionPolicy Bypass -File deploy\windows\update.ps1    # git pull + dependencies + restart
```

## Notes
- Run **one** `ci-beat`. Two would send every reminder and sync twice.
- The worker uses the threads pool because Windows has no prefork pool.
- Secrets live in `backend\.env`, protected only by file permissions (EC2 uses SSM). Keep the server patched and the file private.
- Caddy replaces `X-Forwarded-For`; the app trusts the last entry for rate limits and the audit log. Don't expose port 8444 to the network.
- The port can be changed with the `CI_PORT` environment variable when running `pm2 start`.
- Rotate the session secret by putting the old value in `CI_SESSION_SECRET_PREVIOUS`, setting a new `CI_SESSION_SECRET`, restarting, and removing the old one after 8 hours.
