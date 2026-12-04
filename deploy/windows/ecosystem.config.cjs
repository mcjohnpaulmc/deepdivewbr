// pm2 process file for a Windows server. Start with:  pm2 start deploy\windows\ecosystem.config.cjs
// (.cjs so it loads as CommonJS even if a package.json with "type": "module" is ever added.)
// Paths are relative to this file, so the repo can be cloned anywhere.
//
// This runs only the app itself (api, worker, beat), all on loopback. It does
// NOT run a public-facing reverse proxy or terminate TLS — point this server's
// normal reverse proxy (IIS, nginx, whatever already fronts every other app on
// this box) at 127.0.0.1:CI_PORT, the same way it fronts everything else. See
// deploy/windows/README.md's "Reverse proxy" section and iis-web.config.example.
const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..", "..");
const BACKEND = path.join(ROOT, "backend");
const PY = path.join(BACKEND, ".venv", "Scripts", "python.exe");
const PORT = process.env.CI_PORT || "8444";

if (!fs.existsSync(PY)) console.warn(`[ecosystem] ${PY} not found: run deploy\\windows\\install.ps1 first`);

const common = { cwd: BACKEND, interpreter: "none", autorestart: true, max_restarts: 10, min_uptime: "20s", restart_delay: 5000, time: true,
                 env: { PYTHONUNBUFFERED: "1" } };

module.exports = {
  apps: [
    {
      ...common, name: "ci-api", script: PY,
      args: ["-m", "uvicorn", "--factory", "app.main:app_factory", "--host", "127.0.0.1", "--port", PORT, "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1",
             "--no-server-header", "--timeout-keep-alive", "15"],
    },
    {
      // Windows has no prefork pool, so the worker uses threads.
      ...common, name: "ci-worker", script: PY,
      args: ["-m", "celery", "-A", "app.workers.celery_app:celery", "worker", "--loglevel=INFO", "--pool=threads", "--concurrency=2"],
    },
    {
      // Exactly ONE beat, or scheduled jobs fire twice. Never set instances above 1.
      ...common, name: "ci-beat", script: PY, instances: 1,
      args: ["-m", "celery", "-A", "app.workers.celery_app:celery", "beat", "--loglevel=INFO", `--schedule=${path.join(ROOT, "celerybeat-schedule")}`],
    },
  ],
};
