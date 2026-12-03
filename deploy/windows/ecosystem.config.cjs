// pm2 process file for a Windows server. Start with:  pm2 start deploy\windows\ecosystem.config.cjs
// (.cjs so it loads as CommonJS even if a package.json with "type": "module" is ever added.)
// Paths are relative to this file, so the repo can be cloned anywhere.
const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..", "..");
const BACKEND = path.join(ROOT, "backend");
const PY = path.join(BACKEND, ".venv", "Scripts", "python.exe");
const ENV_FILE = path.join(BACKEND, ".env");
const PORT = process.env.CI_PORT || "8444";

// Read CI_BASE_URL / ACME_EMAIL from backend/.env so Caddy knows the domain without a second config to edit.
function dotenv(file) {
  const out = {};
  if (!fs.existsSync(file)) return out;
  for (const line of fs.readFileSync(file, "utf8").split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/);
    if (m && !line.trim().startsWith("#")) out[m[1]] = m[2].replace(/^(['"])(.*)\1$/, "$2");
  }
  return out;
}
const cfg = dotenv(ENV_FILE);
if (!fs.existsSync(PY)) console.warn(`[ecosystem] ${PY} not found: run deploy\\windows\\install.ps1 first`);
let domain = "";
try { domain = new URL(cfg.CI_BASE_URL || "").hostname; } catch { /* checked below */ }
if (!domain) console.warn("[ecosystem] CI_BASE_URL is missing or invalid in backend\\.env; Caddy will not start correctly");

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
    {
      // HTTPS reverse proxy. Needs Caddy on PATH (winget install Caddy.Caddy) and ports 80/443 free.
      ...common, name: "ci-caddy", cwd: __dirname, script: "caddy", args: ["run", "--config", path.join(__dirname, "Caddyfile")],
      env: { CI_DOMAIN: domain, CI_UPSTREAM: `127.0.0.1:${PORT}`, ACME_EMAIL: cfg.ACME_EMAIL || "" },
    },
  ],
};
