@echo off
setlocal
cd /d "%~dp0"

if not exist ".env" (
    echo Arquivo .env nao encontrado.
    exit /b 3
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$path = Join-Path (Get-Location) '.env';" ^
  "$content = [IO.File]::ReadAllText($path);" ^
  "$match = [regex]::Match($content, '(?m)^PROMAX_WORKER_TOKEN=(.*)$');" ^
  "if (-not $match.Success -or [string]::IsNullOrWhiteSpace($match.Groups[1].Value)) {" ^
  "  $bytes = New-Object byte[] 48;" ^
  "  $rng = [Security.Cryptography.RandomNumberGenerator]::Create();" ^
  "  try { $rng.GetBytes($bytes) } finally { $rng.Dispose() };" ^
  "  $token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+','-').Replace('/','_');" ^
  "  if ($match.Success) { $content = [regex]::Replace($content, '(?m)^PROMAX_WORKER_TOKEN=.*$', ('PROMAX_WORKER_TOKEN=' + $token), 1) }" ^
  "  else { $content = $content.TrimEnd() + [Environment]::NewLine + 'PROMAX_WORKER_TOKEN=' + $token + [Environment]::NewLine };" ^
  "  [IO.File]::WriteAllText($path, $content, [Text.UTF8Encoding]::new($false));" ^
  "}"
if errorlevel 1 (
    echo Falha ao preparar o token do worker Promax.
    exit /b 4
)

docker compose up -d
if errorlevel 1 (
    echo Falha ao iniciar os servicos Docker.
    exit /b 1
)

rem O robo fica so no promax-web-driver. Ele usa o .env desta pasta, entao a
rem maquina continua com o mesmo PROMAX_WORKER_ID e PROMAX_WORKER_TOKEN.
set "DRIVER_DIR="
for /f "tokens=1,* delims==" %%A in ('findstr /r /c:"^ *PROMAX_DRIVER_DIR=" ".env"') do set "DRIVER_DIR=%%B"
if not defined DRIVER_DIR set "DRIVER_DIR=%~dp0..\promax-web-driver"
if not exist "%DRIVER_DIR%\workers\promax_worker.py" (
    echo Robo nao encontrado em "%DRIVER_DIR%".
    exit /b 2
)
set "DRIVER_PYTHON=%DRIVER_DIR%\venv\Scripts\python.exe"
if not exist "%DRIVER_PYTHON%" (
    echo Python do promax-web-driver nao encontrado em "%DRIVER_PYTHON%".
    exit /b 2
)

set "PROMAX_ENV_FILE=%~dp0.env"
start "Promax Worker" /min /d "%DRIVER_DIR%" "%DRIVER_PYTHON%" -m workers.promax_worker
exit /b 0
