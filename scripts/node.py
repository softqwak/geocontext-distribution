"""Управление изолированной установкой. Не подключает тома разработчика."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import time
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
RELEASE = "0.3.0-alpha.1"
MANIFEST = ROOT / "releases" / RELEASE / "manifest.json"
BASIC = ("api", "frontend", "caddy")
AI = ("rag", "qdrant")
MODELS = ("embedding", "reranker")
AGENT = ("agent",)
PIN = re.compile(r"[a-z0-9][a-z0-9._:/-]*/[a-z0-9._-]+:[\w.-]+@sha256:[a-f0-9]{64}", re.ASCII)
DID = re.compile(r"did:cybercore:[A-Za-z0-9_-]{20,200}", re.ASCII)
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
EXCHANGE_PATH = "/api/geocontext/viewer/session"
DEFAULT_AGENT_HOST = "agent.geo-alpha.localhost"
GEO_ORIGIN = "https://geo-alpha.localhost:9443"
PORT = 9443


def commit_of(ref):
    tag = ref.split("@")[0].rsplit(":", 1)[1]
    return tag.rpartition("-")[2]


def validate(manifest, ai, minimal_ai=False, standard=False):
    if (manifest["release"] != RELEASE or manifest["platform"] != "linux/amd64"
            or manifest["database"] != {"from": "empty", "to": 5, "downgrade": False}):
        raise ValueError("Несовместимый выпуск или схема")
    if minimal_ai and not ai:
        raise ValueError("Набор minimal-ai требует RAG")
    images = manifest["images"]
    names = BASIC + (AI if ai else ()) + (MODELS if minimal_ai else ()) + (AGENT if standard else ())
    for name in names:
        ref = images.get(name)
        if not isinstance(ref, str) or not PIN.fullmatch(ref):
            raise ValueError(f"{name}: нужен образ с тегом и digest")
        if name in ("api", "frontend", "rag", "embedding", "reranker"):
            tag = ref.split("@")[0].rsplit(":", 1)[1]
            version, _, commit = tag.rpartition("-")
            if not re.fullmatch("[0-9a-f]{40}", commit) or not version:
                raise ValueError(f"{name}: нужен тег версия-GitSHA")
            if name != "frontend" and version != RELEASE:
                raise ValueError("Версия сервера не соответствует поставке")
    if ai and commit_of(images["api"]) != commit_of(images["rag"]):
        raise ValueError("API и RAG собраны из разных коммитов")
    if minimal_ai:
        for name in MODELS:
            if commit_of(images[name]) != commit_of(images["api"]):
                raise ValueError("Модели и API собраны из разных коммитов")
        models = manifest.get("models")
        for role in MODELS:
            info = models.get(role) if isinstance(models, dict) else None
            if (not isinstance(info, dict) or not isinstance(info.get("id"), str)
                    or not info["id"] or not isinstance(info.get("sha256"), str)
                    or not re.fullmatch("[0-9a-f]{64}", info["sha256"])):
                raise ValueError(f"models.{role}: нужны id и sha256 модели")
    host = manifest.get("agentHost", DEFAULT_AGENT_HOST)
    if standard:
        if not isinstance(host, str) or len(host) > 253 or host != host.lower() or not HOST.fullmatch(host):
            raise ValueError("agentHost: нужен корректный DNS-адрес агента")
    service = manifest.get("publicService")
    if service is not None:
        validate_public_service(service)


def validate_public_service(service):
    if not isinstance(service, dict):
        raise ValueError("publicService: нужен объект параметров сервиса")
    origin = service.get("origin")
    callback = service.get("callbackUrl")
    if (not isinstance(origin, str) or not origin.startswith("https://") or any(ch.isspace() for ch in origin)
            or urllib.parse.urlsplit(origin).path not in ("", "/")
            or urllib.parse.urlsplit(origin).query or urllib.parse.urlsplit(origin).fragment
            or urllib.parse.urlsplit(origin).username or urllib.parse.urlsplit(origin).password
            or not urllib.parse.urlsplit(origin).hostname):
        raise ValueError("publicService.origin: нужен HTTPS-origin сервиса")
    expected_callback = origin.rstrip("/") + "/auth/callback"
    if not isinstance(callback, str) or callback != expected_callback:
        raise ValueError("publicService.callbackUrl не совпадает с origin")
    if service.get("exchangePath") != EXCHANGE_PATH:
        raise ValueError("publicService.exchangePath не поддерживается")
    name = service.get("name", "")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise ValueError("publicService.name обязателен")
    did = service.get("did")
    if did not in (None, "") and (not isinstance(did, str) or not DID.fullmatch(did)):
        raise ValueError("publicService.did: нужен did:cybercore")


def _agent_password(state):
    if state.get("_agentPassword"):
        return state["_agentPassword"]
    path = LOCAL / "agent_password"
    if not path.is_file():
        raise ValueError("Не найден пароль локального агента .local/agent_password")
    value = path.read_text(encoding="ascii").strip()
    if not value:
        raise ValueError("Пустой пароль локального агента")
    return value


def compose(state, *args, capture=False):
    ai = bool(state.get("ai"))
    minimal_ai = bool(state.get("minimalAi", False))
    standard = bool(state.get("standard", False))
    validate(state, ai, minimal_ai, standard)
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    names = BASIC + (AI if ai else ()) + (MODELS if minimal_ai else ()) + (AGENT if standard else ())
    for name in names:
        env[name.upper() + "_IMAGE"] = state["images"][name]
    if standard:
        env["AGENT_PASSWORD"] = _agent_password(state)
        env["AGENT_HOST"] = state.get("agentHost") or DEFAULT_AGENT_HOST
    cmd = ["docker", "compose", "-p", "geocontext-alpha", "-f", "compose.yaml"]
    if ai:
        cmd.extend(["-f", "compose.ai.yaml"])
    if minimal_ai:
        cmd.extend(["-f", "compose.minimal-ai.yaml"])
    if standard:
        cmd.extend(["-f", "compose.standard.yaml"])
    return subprocess.run([*cmd, *args], env=env, cwd=ROOT, check=True, text=True, encoding="utf-8",
                          stdout=subprocess.PIPE if capture else None).stdout


def save(state):
    clean = {key: value for key, value in state.items() if not key.startswith("_")}
    tmp = LOCAL / "state.tmp"
    tmp.write_text(json.dumps(clean, indent=2) + "\n", encoding="utf-8")
    tmp.replace(LOCAL / "state.json")


def _write_secret(path, value):
    with path.open("x", encoding="ascii") as output:
        output.write(value)
    if os.name == "posix":
        path.chmod(0o600)


def _agent_origin(state):
    return f"https://{state.get('agentHost') or DEFAULT_AGENT_HOST}:{PORT}"


def install(ai, minimal_ai=False, standard=False):
    state = json.loads(MANIFEST.read_text(encoding="utf-8"))
    state.update(ai=ai, minimalAi=bool(minimal_ai), standard=bool(standard),
                 previousFrontend=None)
    validate(state, ai, minimal_ai, standard)
    if LOCAL.exists():
        raise ValueError("Каталог .local уже существует. Проверьте состояние установки")
    volumes = subprocess.check_output(["docker", "volume", "ls", "-q"], text=True)
    if any(v.startswith("geocontext-alpha_") for v in volumes.splitlines()):
        raise ValueError("Обнаружены существующие тома. Нужна чистая установка")
    if standard:
        state["_agentPassword"] = secrets.token_urlsafe(18)
    compose(state, "config", "--quiet")
    compose(state, "pull")
    LOCAL.mkdir(mode=0o700)
    if ai:
        path = LOCAL / "rag_scope_secret"
        _write_secret(path, secrets.token_hex(32))
        # Bind mount должен читаться контейнером app. Доступ извне ограничивает каталог.
        if os.name == "posix":
            path.chmod(0o444)
    if standard:
        _write_secret(LOCAL / "agent_password", state["_agentPassword"] + "\n")
    save(state)
    start(state)
    if standard:
        finish_agent(state)


def start(state):
    compose(state, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "300")
    compose(state, "cp", "gateway:/data/caddy/pki/authorities/local/root.crt", ".local/root.crt")


def gateway_request(host, method, path, payload=None, token=None, timeout=30):
    context = ssl.create_default_context(cafile=str(LOCAL / "root.crt"))
    conn = http.client.HTTPSConnection(host, PORT, context=context, timeout=timeout)
    conn.sock = context.wrap_socket(socket.create_connection(("127.0.0.1", PORT), timeout=timeout),
                                    server_hostname=host)
    headers = {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def setup_agent(state, register=True):
    """Читает DID локального агента, входит по паролю и регистрирует доверенный сервис."""
    if not state.get("standard"):
        raise ValueError("В этой установке нет локального агента")
    host = state.get("agentHost") or DEFAULT_AGENT_HOST
    origin = _agent_origin(state)
    password = _agent_password(state)
    profile = None
    last_status = None
    for _ in range(30):
        try:
            status, body = gateway_request(host, "GET", "/api/agents/by-url?url="
                                           + urllib.parse.quote(origin, safe=""))
        except OSError:
            status, body = 0, b""
        last_status = status
        if status == 200:
            profile = json.loads(body)
            break
        if status in (0, 404):
            time.sleep(1)
            continue
        raise ValueError(f"Локальный агент ответил HTTP {status}")
    if profile is None or not profile.get("did"):
        raise ValueError(f"Локальный агент не готов (HTTP {last_status})")
    did = profile["did"]
    status, body = gateway_request(host, "POST", "/api/auth/login",
                                   {"did": did, "password": password})
    if status != 200:
        raise ValueError("Не удалось войти в локального агента по сохранённому паролю")
    token = json.loads(body)["token"]
    service = state.get("publicService") or {}
    registered = False
    registration_error = None
    if register and service.get("did"):
        request = {
            "serviceDid": service["did"],
            "displayName": service.get("name") or "Геоконтекст",
            "callbackUrl": service["callbackUrl"],
            "exchangePath": service["exchangePath"],
            "confirmed": True,
        }
        try:
            status, body = gateway_request(host, "POST", "/api/viewer/v2/clients", request, token=token)
        except OSError as error:
            status, body = 0, str(error).encode("utf-8")
        if status == 200:
            registered = True
        else:
            text = body.decode("utf-8", "replace")[:200]
            registration_error = f"HTTP {status}: {text}"
    return {
        "origin": origin,
        "did": did,
        "password": password,
        "name": service.get("name") or "Геоконтекст",
        "service_origin": service.get("origin"),
        "service_configured": bool(service.get("did")),
        "registered": registered,
        "registration_error": registration_error,
    }


def credentials_text(state, info):
    lines = [
        "Геоконтекст на этом компьютере: " + GEO_ORIGIN,
        "Ваш агент Cybercore: " + info["origin"],
        "DID агента: " + info["did"],
        "Пароль агента: " + info["password"],
        "",
        "Сохраните этот файл в надёжном месте: пароль и ключи дают доступ к агенту.",
        "",
        "Подключение к общему узлу:",
        "1. Передайте владельцу узла две строки ниже (адрес агента и DID):",
        "   " + info["origin"],
        "   " + info["did"],
    ]
    if info.get("service_origin"):
        if not info.get("service_configured"):
            lines.append("2. Владелец архива не указал DID сервиса в manifest.json (publicService.did).")
        elif info.get("registered"):
            lines.append("2. Доступ к " + info["service_origin"] + " уже настроен.")
            lines.append("   Откройте " + info["service_origin"] + ", выберите своего агента и нажмите «Разрешить».")
        else:
            lines.append("2. Сервис " + info["service_origin"] + " пока не зарегистрирован"
                         + (" (" + info["registration_error"] + ")" if info.get("registration_error") else "") + ".")
            lines.append("   Проверьте интернет и выполните: python scripts/node.py register")
    lines.extend([
        "",
        "Локальный вход: откройте " + GEO_ORIGIN + ", выберите «Мой агент» и введите DID и пароль выше.",
        "Повторный запуск после перезагрузки: python scripts/node.py start",
        "Остановка: python scripts/node.py stop",
    ])
    return "\n".join(lines) + "\n"


def save_credentials(state, info):
    path = LOCAL / "credentials.txt"
    text = credentials_text(state, info)
    path.write_text(text, encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)
    print(text)
    return path


def finish_agent(state):
    info = setup_agent(state)
    save_credentials(state, info)
    return info


def register_service(state):
    if not state.get("standard"):
        raise ValueError("В этой установке нет локального агента")
    info = setup_agent(state, register=True)
    save_credentials(state, info)
    if info.get("service_configured") and not info.get("registered"):
        raise ValueError("Не удалось зарегистрировать доверенный сервис: "
                         + (info.get("registration_error") or "неизвестная ошибка"))
    return info


def info_agent(state):
    if not state.get("standard"):
        print("Локальный агент не установлен.")
        return None
    info = setup_agent(state, register=False)
    return save_credentials(state, info)


def trust_ca():
    cert = LOCAL / "root.crt"
    if not cert.is_file():
        raise ValueError("Нет .local/root.crt. Сначала установите или запустите узел")
    if os.name == "nt":
        result = subprocess.run(["certutil", "-user", "-addstore", "-f", "Root", str(cert)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode != 0:
            output = result.stdout.decode("utf-8", "replace")[-300:]
            raise ValueError("Не удалось добавить корневой сертификат в доверенные: " + output)
        print("Корневой сертификат локального шлюза добавлен в доверенные текущего пользователя.")
        return
    print("Добавьте .local/root.crt в доверенные корневые сертификаты браузера/системы:")
    print("  Linux (Debian/Ubuntu): sudo cp .local/root.crt /usr/local/share/ca-certificates/geocontext-local.crt && sudo update-ca-certificates")
    print("  macOS: security add-trusted-cert -d -r trustRoot -k ~/Library/Keychains/login.keychain-db .local/root.crt")
    print("  Firefox: Настройки → Приватность и защита → Сертификаты → Просмотр → Центры сертификации → Импорт")


def auto_profile(manifest):
    images = manifest.get("images") or {}
    has_agent = isinstance(images.get("agent"), str)
    has_ai = isinstance(images.get("rag"), str) and isinstance(images.get("qdrant"), str)
    has_models = has_ai and isinstance(images.get("embedding"), str) and isinstance(images.get("reranker"), str)
    if has_agent and has_models:
        return True, True, True
    if has_agent:
        return False, False, True
    if has_models:
        return True, True, False
    if has_ai:
        return True, False, False
    return False, False, False


def change_frontend(state, ref, rollback=False):
    old = state["images"]["frontend"]
    if not isinstance(ref, str) or ref.split("@")[-1] == old.split("@")[-1]:
        raise ValueError("Нет другой версии кабинета")
    if ref.rsplit(":", 2)[0] != old.rsplit(":", 2)[0]:
        raise ValueError("Для смены источника требуется отдельный манифест")
    target = dict(state, images=dict(state["images"], frontend=ref), previousFrontend=old)
    validate(target, state["ai"], bool(state.get("minimalAi", False)), bool(state.get("standard", False)))
    api = compose(state, "ps", "-q", "geocontext", capture=True).strip()
    if not api:
        raise ValueError("Сначала запустите API")
    if not rollback:
        compose(target, "pull", "frontend")
    args = ("up", "-d", "--no-deps", "--no-build", "--pull", "never", "--wait",
            "--wait-timeout", "90", "frontend")
    try:
        compose(target, *args)
        if api != compose(target, "ps", "-q", "geocontext", capture=True).strip():
            raise ValueError("Изменился контейнер API")
        save(target)
    except (subprocess.CalledProcessError, ValueError, OSError):
        compose(state, *args)
        raise


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    install_parser = commands.add_parser("install")
    modes = install_parser.add_mutually_exclusive_group()
    modes.add_argument("--rag", action="store_true")
    modes.add_argument("--minimal-ai", action="store_true", dest="minimal_ai")
    modes.add_argument("--standard", action="store_true")
    modes.add_argument("--standard-ai", action="store_true", dest="standard_ai")
    modes.add_argument("--auto", action="store_true")
    commands.add_parser("frontend").add_argument("image")
    commands.add_parser("register")
    commands.add_parser("info")
    commands.add_parser("trust")
    for action in ("start", "stop", "status", "rollback"):
        commands.add_parser(action)
    args = parser.parse_args()
    if args.action == "install":
        if args.auto:
            ai, minimal_ai, standard = auto_profile(json.loads(MANIFEST.read_text(encoding="utf-8")))
            return install(ai, minimal_ai, standard)
        if args.standard_ai:
            return install(True, True, True)
        if args.standard:
            return install(False, False, True)
        return install(args.rag or args.minimal_ai, args.minimal_ai)
    if args.action == "trust":
        return trust_ca()
    state = json.loads((LOCAL / "state.json").read_text(encoding="utf-8"))
    if args.action == "start":
        start(state)
        if state.get("standard"):
            print("Геоконтекст: " + GEO_ORIGIN)
            print("Агент: " + _agent_origin(state))
            print("Учётные данные и подсказки: " + str(LOCAL / "credentials.txt"))
    elif args.action == "register":
        register_service(state)
    elif args.action == "info":
        info_agent(state)
    elif args.action == "frontend":
        change_frontend(state, args.image)
    elif args.action == "rollback":
        change_frontend(state, state["previousFrontend"], rollback=True)
    else:
        compose(state, "ps" if args.action == "status" else "stop")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, ssl.SSLError, http.client.HTTPException,
            subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
