@echo off
setlocal
rem Runs Campaign Intelligence locally in development mode: one process, one port, serving both the web app and the API.
rem Uses in-memory data with seeded users; no Google or OpenAI account is needed. Change PORT below if 8444 is taken.
rem   App:  http://localhost:8444/app/
rem Press Ctrl+C in this window to stop.

set "PORT=8444"
set "ROOT=%~dp0"
set "VENV=%ROOT%backend\.venv"

where python >nul 2>nul || (echo Python 3.12+ was not found on PATH. & exit /b 1)

if not exist "%VENV%\Scripts\python.exe" (
  echo Creating virtual environment and installing dependencies - first run only...
  python -m venv "%VENV%" || exit /b 1
  "%VENV%\Scripts\python.exe" -m pip install -q --upgrade pip || exit /b 1
  "%VENV%\Scripts\python.exe" -m pip install -q -e "%ROOT%backend[dev]" || exit /b 1
)

set "CI_ENVIRONMENT=dev"
set "CI_DEV_MODE=true"
set "CI_BASE_URL=http://localhost:%PORT%"

rem Open the dev sign-in page shortly after the server starts.
start "" /b cmd /c "timeout /t 4 /nobreak >nul & start "" http://localhost:%PORT%/api/v1/auth/dev"

cd /d "%ROOT%backend"
echo Starting on http://localhost:%PORT%/app/  (Ctrl+C to stop)
"%VENV%\Scripts\python.exe" -m uvicorn --factory app.main:app_factory --host 127.0.0.1 --port %PORT% --reload
endlocal
