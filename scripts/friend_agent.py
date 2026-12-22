"""Сборка компактного набора «агент для друга».

Набор кладёт рядом только агент и локальный HTTPS-шлюз Caddy (без локального
Геоконтекста), создаёт отдельный origin ``https://agent-<slug>.geo-alpha.localhost:9443``
и одной командой разворачивает агента на компьютере друга.

Запуск у владельца:

    python scripts/friend_agent.py --slug ivan --name "Агент Ивана" \
        --agent-image <образ> [--bundle-image] [--service-did did:cybercore:...]

Друг распаковывает архив и запускает ``start.cmd``. Скрипт не требует Python на
компьютере друга: нужны Docker Desktop с Linux-контейнерами и Windows PowerShell.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "0.3.0-alpha.1"
DEFAULT_SERVICE_DID = (
    "did:cybercore:MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEbz5kNc8P9y0N8XEGtp3rTMPR"
    "pDnFElnCMgI3dLx5FuEyfC7ceBpIDBjsgx507evYjmU6Z3Deq4QB52pT8aZXuQ"
)
DEFAULT_CADDY_IMAGE = "docker.io/library/caddy:2.10-alpine@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d"
DEFAULT_PORT = 9443
SERVICE_ORIGIN = "https://app.geocontext.ru"
EXCHANGE_PATH = "/api/geocontext/viewer/session"
SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", re.ASCII)
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
DID = re.compile(r"did:cybercore:[A-Za-z0-9_-]{20,200}", re.ASCII)
OWNER_AGENT_HOST = "agent.geo-alpha.localhost"

MANIFEST_URL = "https://geocontext.ru/"


def _agent_host(slug, host=None):
    candidate = (host or f"agent-{slug}.geo-alpha.localhost").strip().lower()
    if len(candidate) > 253 or not HOST.fullmatch(candidate):
        raise ValueError("agent host: нужен корректный DNS-адрес в нижнем регистре")
    if candidate == OWNER_AGENT_HOST:
        raise ValueError("agent host уже занят основным агентом владельца; укажите уникальный адрес")
    return candidate


def build_manifest(name, slug, agent_image, caddy_image=DEFAULT_CADDY_IMAGE,
                   service_did=DEFAULT_SERVICE_DID, agent_host=None, port=DEFAULT_PORT,
                   bundled_agent_image=False):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        raise ValueError("name: нужно непустое имя агента (до 200 символов)")
    if any(ord(ch) < 32 for ch in name):
        raise ValueError("name: недопустимые управляющие символы")
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise ValueError("slug: используйте строчные латинские буквы, цифры и дефис")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port: нужен порт 1..65535")
    if not isinstance(agent_image, str) or not agent_image.strip() or any(ch.isspace() for ch in agent_image):
        raise ValueError("agent-image: нужна ссылка на образ агента")
    if not isinstance(caddy_image, str) or not caddy_image.strip() or any(ch.isspace() for ch in caddy_image):
        raise ValueError("caddy-image: нужна ссылка на образ Caddy")
    if not isinstance(service_did, str) or not DID.fullmatch(service_did):
        raise ValueError("service-did: нужен did:cybercore")
    host = _agent_host(slug, agent_host)
    origin = f"https://{host}:{port}"
    return {
        "format": 1,
        "release": RELEASE,
        "agentName": name.strip(),
        "agentHost": host,
        "port": port,
        "origin": origin,
        "agentImage": agent_image.strip(),
        "caddyImage": caddy_image.strip(),
        "bundledAgentImage": bool(bundled_agent_image),
        "service": {
            "name": "Геоконтекст",
            "origin": SERVICE_ORIGIN,
            "callbackUrl": SERVICE_ORIGIN + "/auth/callback",
            "exchangePath": EXCHANGE_PATH,
            "did": service_did,
        },
    }


COMPOSE = """name: geocontext-friend-agent
x-logs: &logs
  driver: json-file
  options: {max-size: "10m", max-file: "3"}
services:
  agent:
    image: ${AGENT_IMAGE:?missing AGENT_IMAGE}
    logging: *logs
    restart: unless-stopped
    environment:
      ASPNETCORE_ENVIRONMENT: Production
      ASPNETCORE_URLS: http://+:8080
      ASPNETCORE_FORWARDEDHEADERS_ENABLED: "true"
      BaseUrl: ${AGENT_ORIGIN:?missing AGENT_ORIGIN}
      CYBERCORE_DB_PATH: /app/data/cybercore_agent.db
      CYBERCORE_FILES_ROOT: /app/data
      CYBERCORE_AGENT_NAME: "${AGENT_NAME:?missing AGENT_NAME}"
      CYBERCORE_AGENT_TYPE: person
      CYBERCORE_AGENT_PASSWORD: "${AGENT_PASSWORD:?missing AGENT_PASSWORD}"
      ViewerV2__Enabled: "true"
      ViewerV2__AllowLegacyV1: "true"
      ViewerV2__AllowedOrigins: ${AGENT_ORIGIN:?missing AGENT_ORIGIN}
    volumes:
      - ./data/agent:/app/data
    networks: [backend]
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8080/health"]
      interval: 10s
      timeout: 4s
      start_period: 30s
      retries: 12
  gateway:
    image: ${CADDY_IMAGE:?missing CADDY_IMAGE}
    logging: *logs
    restart: unless-stopped
    environment:
      AGENT_HOST: ${AGENT_HOST:?missing AGENT_HOST}
      AGENT_PORT: ${AGENT_PORT:?missing AGENT_PORT}
    ports:
      - "127.0.0.1:${AGENT_PORT:?missing AGENT_PORT}:${AGENT_PORT:?missing AGENT_PORT}"
    depends_on:
      agent: {condition: service_healthy}
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./data/caddy-data:/data
    networks: [backend]
networks:
  backend: {}
"""

CADDYFILE = """{
    auto_https disable_redirects
    log {
        level ERROR
    }
}

https://{$AGENT_HOST}:{$AGENT_PORT} {
    tls internal
    reverse_proxy agent:8080 {
        header_up -Forwarded
        header_up -X-Forwarded-For
        header_up -X-Forwarded-Host
        header_up -X-Forwarded-Proto
        header_up X-Forwarded-Proto https
    }
}
"""

START_CMD = """@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo Agent startup failed. See the message above.
pause
exit /b %RC%
"""

START_PS1 = r"""$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

$kitDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $kitDir
$Project = 'geocontext-friend-agent'

function Show-Step([string]$Text) {
    Write-Host ""
    Write-Host "== $Text" -ForegroundColor Cyan
}

function Invoke-Curl {
    param([string[]]$Arguments)
    $output = & curl.exe @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw ("curl завершился с кодом $LASTEXITCODE`: " + ($output -join " "))
    }
    return ($output -join "`n")
}

function Test-PortFree([int]$Candidate) {
    $listener = $null
    try {
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Candidate)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener) { $listener.Stop() }
    }
}

function Find-FreePort([int]$StartPort) {
    $limit = [Math]::Min($StartPort + 200, 65535)
    for ($candidate = $StartPort; $candidate -le $limit; $candidate++) {
        if (Test-PortFree $candidate) { return $candidate }
    }
    throw "Не найден свободный локальный порт рядом с $StartPort."
}

function Stop-ProjectContainers {
    $ids = & docker ps -aq --filter "label=com.docker.compose.project=$Project" 2>$null
    foreach ($id in @($ids)) {
        if ($id) { & docker rm -f $id *> $null }
    }
    & docker network rm "${Project}_backend" *> $null
}

try {
    $manifestPath = Join-Path $kitDir 'manifest.json'
    if (-not (Test-Path $manifestPath)) { throw 'Не найден manifest.json рядом со скриптом.' }
    $manifest = Get-Content -Raw -Encoding UTF8 $manifestPath | ConvertFrom-Json

    $hostName = [string]$manifest.agentHost
    $manifestPort = [int]$manifest.port
    $agentName = [string]$manifest.agentName
    $agentImage = [string]$manifest.agentImage
    $caddyImage = [string]$manifest.caddyImage
    $service = $manifest.service

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Docker не найден. Установите Docker Desktop для Windows и запустите его один раз.'
    }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        throw 'Docker не запущен. Запустите Docker Desktop (Linux containers) и повторите запуск.'
    }
    & docker compose version *> $null
    if ($LASTEXITCODE -ne 0) {
        throw 'Не найден docker compose v2. Обновите Docker Desktop.'
    }

    $localDir = Join-Path $kitDir '.local'
    if (-not (Test-Path $localDir)) { New-Item -ItemType Directory -Path $localDir | Out-Null }
    $passwordPath = Join-Path $localDir 'agent_password'
    if (Test-Path $passwordPath) {
        $password = (Get-Content -Raw -Encoding ASCII $passwordPath).Trim()
    } else {
        $bytes = New-Object byte[] 18
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        $rng.GetBytes($bytes)
        $rng.Dispose()
        $password = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=')
        [System.IO.File]::WriteAllText($passwordPath, $password + "`n", (New-Object System.Text.ASCIIEncoding))
    }

    $portFile = Join-Path $localDir 'port'
    $credentialsPath = Join-Path $localDir 'credentials.txt'
    $hadCredentials = Test-Path $credentialsPath
    $port = $manifestPort
    if (Test-Path $portFile) {
        $stored = 0
        $storedText = (Get-Content -Raw -Encoding ASCII $portFile).Trim()
        if ([int]::TryParse($storedText, [ref]$stored) -and $stored -ge 1 -and $stored -le 65535) {
            $port = $stored
        }
    }
    $origin = "https://${hostName}:${port}"

    $env:AGENT_IMAGE = $agentImage
    $env:CADDY_IMAGE = $caddyImage
    $env:AGENT_ORIGIN = $origin
    $env:AGENT_NAME = $agentName
    $env:AGENT_PASSWORD = $password
    $env:AGENT_HOST = $hostName
    $env:AGENT_PORT = [string]$port

    if (-not $hadCredentials) {
        # Неудачный/прерванный первый запуск: убираем старые контейнеры этого набора
        # и выбираем свободный порт до создания агента, чтобы адрес и DID не менялись.
        Stop-ProjectContainers
        if (-not (Test-PortFree $port)) {
            $busyPort = $port
            $port = Find-FreePort ($port + 1)
            Write-Host ("Порт $busyPort занят другой программой, выбран свободный порт $port.") -ForegroundColor Yellow
            $origin = "https://${hostName}:${port}"
            $env:AGENT_ORIGIN = $origin
            $env:AGENT_PORT = [string]$port
            $agentData = Join-Path $kitDir 'data\agent'
            if (Test-Path $agentData) {
                Get-ChildItem -Path $agentData -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
    [System.IO.File]::WriteAllText($portFile, [string]$port + "`n", (New-Object System.Text.ASCIIEncoding))

    $bundled = Join-Path $kitDir 'images\agent.tar.gz'
    if (Test-Path $bundled) {
        Show-Step 'Загрузка образа агента из комплекта'
        & docker load -i $bundled
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось загрузить образ агента из комплекта.' }
    }
    & docker image inspect $agentImage *> $null
    if ($LASTEXITCODE -ne 0) {
        Show-Step "Загрузка образа агента: $agentImage"
        & docker pull $agentImage
        if ($LASTEXITCODE -ne 0) { throw "Не удалось скачать образ агента: $agentImage" }
    }
    & docker image inspect $caddyImage *> $null
    if ($LASTEXITCODE -ne 0) {
        Show-Step "Загрузка образа шлюза: $caddyImage"
        & docker pull $caddyImage
        if ($LASTEXITCODE -ne 0) { throw "Не удалось скачать образ шлюза: $caddyImage" }
    }

    Show-Step 'Запуск локального агента и HTTPS-шлюза'
    $started = $false
    for ($attempt = 0; $attempt -lt 10; $attempt++) {
        $upOut = & docker compose -p $Project -f compose.yaml up -d --pull never 2>&1
        if ($LASTEXITCODE -eq 0) { $started = $true; break }
        $upText = ($upOut | Out-String)
        Write-Host $upText
        $portBusy = $upText -match 'port is already allocated|address already in use|failed to bind|Bind for'
        if ($portBusy -and -not $hadCredentials -and $attempt -lt 9) {
            Stop-ProjectContainers
            $busyPort = $port
            $port = Find-FreePort ($port + 1)
            Write-Host ("Порт $busyPort занят, пробуем свободный порт $port.") -ForegroundColor Yellow
            $origin = "https://${hostName}:${port}"
            $env:AGENT_ORIGIN = $origin
            $env:AGENT_PORT = [string]$port
            [System.IO.File]::WriteAllText($portFile, [string]$port + "`n", (New-Object System.Text.ASCIIEncoding))
            $agentData = Join-Path $kitDir 'data\agent'
            if (Test-Path $agentData) {
                Get-ChildItem -Path $agentData -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
            }
            continue
        }
        if ($portBusy) {
            throw "Порт $port уже занят другой программой. Закройте её и запустите start.cmd ещё раз. После выдачи учётных данных порт менять нельзя без повторного добавления агента владельцем."
        }
        throw 'docker compose up завершился с ошибкой. Смотрите сообщение выше.'
    }
    if (-not $started) { throw 'Не удалось подобрать свободный порт для шлюза.' }

    $rootCert = Join-Path $kitDir 'root.crt'
    if (Test-Path $rootCert) { Remove-Item $rootCert -Force }
    $gotRoot = $false
    for ($i = 0; $i -lt 90; $i++) {
        & docker compose -p $Project -f compose.yaml cp 'gateway:/data/caddy/pki/authorities/local/root.crt' $rootCert *> $null
        if ($LASTEXITCODE -eq 0 -and (Test-Path $rootCert)) { $gotRoot = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $gotRoot) { throw 'Шлюз не создал корневой сертификат. Проверьте: docker compose -p geocontext-friend-agent logs gateway' }

    if ($env:OS -eq 'Windows_NT') {
        $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($rootCert)
        $thumb = $cert.Thumbprint
        $known = @(Get-ChildItem Cert:\CurrentUser\Root | Where-Object { $_.Thumbprint -eq $thumb })
        if ($known.Count -eq 0) {
            $proc = Start-Process -FilePath certutil.exe -ArgumentList @('-user', '-addstore', '-f', 'Root', $rootCert) -Wait -PassThru -NoNewWindow
            if ($proc.ExitCode -ne 0) {
                Write-Host 'Предупреждение: не удалось добавить корневой сертификат в доверенные. Браузер может показать предупреждение.' -ForegroundColor Yellow
            }
        }
    } else {
        Write-Host "Добавьте $rootCert в доверенные корневые сертификаты браузера/системы." -ForegroundColor Yellow
    }

    $resolveArg = "${hostName}:${port}:127.0.0.1"
    $baseCurl = @('-sS', '--max-time', '30', '--ssl-no-revoke', '--cacert', $rootCert, '--resolve', $resolveArg)
    $health = $null
    for ($i = 0; $i -lt 120; $i++) {
        $out = & curl.exe @baseCurl "https://${hostName}:${port}/health" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            try { $health = ($out -join "`n") | ConvertFrom-Json } catch { $health = $null }
            if ($health) { break }
        }
        Start-Sleep -Seconds 1
    }
    if (-not $health) {
        throw 'Агент не ответил на /health. Посмотрите логи: docker compose -p geocontext-friend-agent logs agent gateway'
    }
    if (-not ($health.viewerAssertionVersions -contains '2')) {
        throw 'Образ агента не поддерживает VIEWER-ASSERTION/2. Нужен образ с поддержкой протокола /2.'
    }

    function Invoke-AgentApi {
        param([string]$Method, [string]$Path, [string]$Token = '', [string]$BodyFile = '')
        $argsList = @('-sS', '--fail', '--show-error', '--max-time', '30', '--ssl-no-revoke', '--cacert', $rootCert, '--resolve', $resolveArg, '-X', $Method)
        if ($Token) { $argsList += @('-H', "Authorization: Bearer $Token") }
        if ($BodyFile) {
            $argsList += @('-H', 'Content-Type: application/json', '--data-binary', ('@' + $BodyFile))
        }
        $argsList += "https://${hostName}:${port}${Path}"
        return Invoke-Curl -Arguments $argsList
    }

    $encodedOrigin = [uri]::EscapeDataString($origin)
    $profileJson = Invoke-AgentApi -Method GET -Path "/api/agents/by-url?url=$encodedOrigin"
    $profile = $profileJson | ConvertFrom-Json
    $did = [string]$profile.did
    if (-not $did) { throw 'Агент не вернул DID.' }

    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $loginPath = Join-Path $localDir 'login.json'
    $loginJson = @{ did = $did; password = $password } | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($loginPath, $loginJson, $utf8)
    $login = (Invoke-AgentApi -Method POST -Path '/api/auth/login' -BodyFile $loginPath) | ConvertFrom-Json
    $token = [string]$login.token
    if (-not $token) { throw 'Не удалось войти в локального агента по сохранённому паролю.' }

    $registered = $false
    $registrationError = ''
    if ($service -and $service.did) {
        Show-Step 'Регистрация доверенного сервиса app.geocontext.ru'
        $regPath = Join-Path $localDir 'register.json'
        $regPayload = @{
            serviceDid = [string]$service.did
            displayName = [string]$service.name
            callbackUrl = [string]$service.callbackUrl
            exchangePath = [string]$service.exchangePath
            expiresAt = $null
            confirmed = $true
        } | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($regPath, $regPayload, $utf8)
        try {
            $null = Invoke-AgentApi -Method POST -Path '/api/viewer/v2/clients' -Token $token -BodyFile $regPath
            $registered = $true
        } catch {
            $registrationError = $_.Exception.Message
        }
    }

    $lines = @()
    $lines += 'Агент Cybercore на этом компьютере'
    $lines += ''
    $lines += 'Адрес агента:  ' + $origin
    $lines += 'DID агента:    ' + $did
    $lines += 'Пароль агента: ' + $password
    $lines += ''
    $lines += 'Сохраните этот файл и каталог .local: пароль и данные агента нужны для входа.'
    $lines += ''
    $lines += 'Подключение к app.geocontext.ru:'
    $lines += '1. Передайте владельцу узла две строки:'
    $lines += '   ' + $origin
    $lines += '   ' + $did
    if ($registered) {
        $lines += '2. Сервис app.geocontext.ru уже добавлен в доверенные сервисы входа агента.'
    } elseif (-not ($service -and $service.did)) {
        $lines += '2. Владелец не указал DID сервиса; добавьте app.geocontext.ru вручную в UI агента.'
    } else {
        $lines += '2. Сервис app.geocontext.ru пока не зарегистрирован (' + $registrationError + ').'
        $lines += '   Проверьте интернет и запустите start.cmd ещё раз.'
    }
    $lines += '3. После добавления агента владельцем откройте https://app.geocontext.ru/login,'
    $lines += '   выберите своего агента, введите DID и пароль и нажмите «Разрешить».'
    $lines += ''
    $lines += 'Повторный запуск: start.cmd'
    $lines += 'Остановка: docker compose -p geocontext-friend-agent stop'
    $credText = ($lines -join "`r`n") + "`r`n"
    [System.IO.File]::WriteAllText((Join-Path $localDir 'credentials.txt'), $credText, $utf8)

    Write-Host ""
    Write-Host 'Готово: локальный агент запущен.' -ForegroundColor Green
    Write-Host ''
    Write-Host ("Адрес агента:  " + $origin)
    Write-Host ("DID агента:    " + $did)
    Write-Host ("Пароль агента: " + $password)
    Write-Host ''
    Write-Host 'Передайте владельцу app.geocontext.ru адрес и DID (не пароль!):'
    Write-Host ("  " + $origin)
    Write-Host ("  " + $did)
    if ($registered) {
        Write-Host 'Сервис app.geocontext.ru уже добавлен в доверенные сервисы агента.' -ForegroundColor Green
    } else {
        Write-Host ("Внимание: сервис app.geocontext.ru не зарегистрирован. " + $registrationError) -ForegroundColor Yellow
    }
    Write-Host ''
    Write-Host 'После подтверждения владельцем откройте https://app.geocontext.ru/login,'
    Write-Host 'выберите своего агента, введите DID и пароль и нажмите «Разрешить».'
    Write-Host ''
    Write-Host ("Учётные данные сохранены: " + (Join-Path $localDir 'credentials.txt'))
    exit 0
}
catch {
    Write-Host ""
    Write-Host ("ОШИБКА: " + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
"""

README = """Геоконтекст: локальный агент Cybercore для входа в app.geocontext.ru

Что нужно на компьютере:
- Windows 10/11 x64
- Docker Desktop с Linux-контейнерами (запустить один раз до старта)

Как запустить:
1. Распакуйте архив в личную папку.
2. Запустите start.cmd (он вызывает PowerShell start.ps1 в обход политики
   выполнения) либо сам start.ps1 из PowerShell.
3. Скрипт сам загрузит/поднимет агента и HTTPS-шлюз, добавит корневой
   сертификат в доверенные текущего пользователя и зарегистрирует
   доверенный сервис app.geocontext.ru. Если порт 9443 занят, скрипт
   автоматически выберет свободный порт рядом и запомнит его в .local\\port.
4. Скопируйте владельцу app.geocontext.ru адрес агента и DID из вывода
   скрипта (или из .local\\credentials.txt). Пароль никому не передавайте.
5. После подтверждения владельцем откройте https://app.geocontext.ru/login,
   выберите своего агента, введите DID и пароль и нажмите «Разрешить».

Повторный запуск: start.cmd (данные и пароль сохраняются в .local и data).
Остановка: docker compose -p geocontext-friend-agent stop
Удаление: сначала сохраните .local и data, затем удалите папку.
"""


def _load_default_image():
    manifest = ROOT / "releases" / RELEASE / "manifest.json"
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        image = (data.get("images") or {}).get("agent")
        if image:
            return image
    return None


def _docker_image_exists(image):
    result = subprocess.run(["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    return result.returncode == 0


def _save_compressed(image, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE)
    try:
        with gzip.open(destination, "wb", compresslevel=6) as output:
            assert process.stdout is not None
            shutil.copyfileobj(process.stdout, output, length=1024 * 1024)
    finally:
        if process.stdout is not None:
            process.stdout.close()
        code = process.wait()
    if code != 0:
        raise RuntimeError("docker save завершился с ошибкой")


def _write_text(path, text, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding, newline="\n")


def _add_bytes(bundle, arcname, data, compress=ZIP_DEFLATED):
    info = ZipInfo(arcname)
    info.compress_type = compress
    info.external_attr = 0o644 << 16
    bundle.writestr(info, data)


def build_kit(*, slug, name, agent_image, caddy_image=DEFAULT_CADDY_IMAGE,
              service_did=DEFAULT_SERVICE_DID, agent_host=None, port=DEFAULT_PORT,
              bundle_image=False, output=None):
    if bundle_image and not _docker_image_exists(agent_image):
        raise ValueError(f"образ агента не найден локально для упаковки: {agent_image}")
    manifest = build_manifest(name, slug, agent_image, caddy_image, service_did,
                              agent_host, port, bundled_agent_image=bundle_image)
    folder = f"geocontext-agent-{slug}"
    if output is None:
        output_path = ROOT / "dist" / f"{folder}.zip"
    else:
        output_path = Path(output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix="geocontext-agent-"))
    try:
        image_tar = None
        if bundle_image:
            image_tar = temp_dir / "agent.tar.gz"
            _save_compressed(agent_image, image_tar)
        with ZipFile(output_path, "w", ZIP_DEFLATED, allowZip64=True) as bundle:
            _add_bytes(bundle, f"{folder}/start.cmd", START_CMD.encode("utf-8"))
            _add_bytes(bundle, f"{folder}/start.ps1", START_PS1.encode("utf-8-sig"))
            _add_bytes(bundle, f"{folder}/compose.yaml", COMPOSE.encode("utf-8"))
            _add_bytes(bundle, f"{folder}/Caddyfile", CADDYFILE.encode("utf-8"))
            _add_bytes(bundle, f"{folder}/README.txt", README.encode("utf-8"))
            _add_bytes(bundle, f"{folder}/manifest.json",
                       (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            if image_tar is not None:
                bundle.write(image_tar, f"{folder}/images/agent.tar.gz", compress_type=ZIP_STORED)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    checksum = hashlib.sha256(output_path.read_bytes()).hexdigest()
    output_path.with_suffix(".zip.sha256").write_text(f"{checksum}  {output_path.name}\n", encoding="ascii")
    return output_path


def main():
    parser = argparse.ArgumentParser(description="Собрать набор локального агента для друга")
    parser.add_argument("--slug", required=True, help="короткое имя для адреса: agent-<slug>.geo-alpha.localhost")
    parser.add_argument("--name", default="Агент друга", help="отображаемое имя агента")
    parser.add_argument("--agent-image", default=None, help="образ агента (по умолчанию из manifest.json)")
    parser.add_argument("--caddy-image", default=DEFAULT_CADDY_IMAGE)
    parser.add_argument("--service-did", default=DEFAULT_SERVICE_DID)
    parser.add_argument("--agent-host", default=None, help="уникальный host агента (по умолчанию agent-<slug>.geo-alpha.localhost)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--bundle-image", action="store_true", help="включить образ агента в архив (docker save)")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()
    image = args.agent_image or _load_default_image()
    if not image:
        parser.error("--agent-image обязателен: в manifest.json нет ссылки на образ агента")
    path = build_kit(slug=args.slug, name=args.name, agent_image=image,
                     caddy_image=args.caddy_image, service_did=args.service_did,
                     agent_host=args.agent_host, port=args.port,
                     bundle_image=args.bundle_image, output=args.output)
    size_mb = path.stat().st_size / (1024 * 1024)
    print(f"{path} ({size_mb:.1f} МБ)")
    print(path.with_suffix(".zip.sha256"))


if __name__ == "__main__":
    main()
