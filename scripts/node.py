"""Управление изолированной установкой. Не подключает тома разработчика."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
RELEASE = "0.3.0-alpha.1"
MANIFEST = ROOT / "releases" / RELEASE / "manifest.json"
BASIC = ("api", "frontend", "agent", "caddy")
AI = ("rag", "qdrant")
PIN = re.compile(r"[a-z0-9][a-z0-9._:/-]*/[a-z0-9._-]+:[\w.-]+@sha256:[a-f0-9]{64}", re.ASCII)


def validate(manifest, ai):
    if (manifest["release"] != RELEASE or manifest["platform"] != "linux/amd64"
            or manifest["database"] != {"from": "empty", "to": 5, "downgrade": False}):
        raise ValueError("Несовместимый выпуск или схема")
    images = manifest["images"]
    for name in BASIC + (AI if ai else ()):
        ref = images[name]
        if not isinstance(ref, str) or not PIN.fullmatch(ref):
            raise ValueError(f"{name}: нужен образ с тегом и digest")
        if name in ("api", "frontend", "rag"):
            tag = ref.split("@")[0].rsplit(":", 1)[1]
            version, _, commit = tag.rpartition("-")
            if not re.fullmatch("[0-9a-f]{40}", commit) or not version:
                raise ValueError(f"{name}: нужен тег версия-GitSHA")
            if name != "frontend" and version != RELEASE:
                raise ValueError("Версия сервера не соответствует поставке")
    if ai and images["api"].split("@")[0][-40:] != images["rag"].split("@")[0][-40:]:
        raise ValueError("API и RAG собраны из разных коммитов")


def compose(state, *args, capture=False):
    ai = state["ai"]
    validate(state, ai)
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    for name in BASIC + (AI if ai else ()):
        env[name.upper() + "_IMAGE"] = state["images"][name]
    cmd = ["docker", "compose", "-p", "geocontext-alpha", "-f", "compose.yaml"]
    if ai:
        cmd.extend(["-f", "compose.ai.yaml"])
    return subprocess.run([*cmd, *args], env=env, cwd=ROOT, check=True, text=True, encoding="utf-8",
                          stdout=subprocess.PIPE if capture else None).stdout


def save(state):
    tmp = LOCAL / "state.tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(LOCAL / "state.json")


def install(ai):
    state = json.loads(MANIFEST.read_text(encoding="utf-8"))
    state.update(ai=ai, previousFrontend=None)
    validate(state, ai)
    if LOCAL.exists():
        raise ValueError("Каталог .local уже существует. Проверьте состояние установки")
    volumes = subprocess.check_output(["docker", "volume", "ls", "-q"], text=True)
    if any(v.startswith("geocontext-alpha_") for v in volumes.splitlines()):
        raise ValueError("Обнаружены существующие тома. Нужна чистая установка")
    compose(state, "config", "--quiet")
    compose(state, "pull")
    LOCAL.mkdir(mode=0o700)
    for name in (["password", "rag_scope_secret"] if ai else ["password"]):
        path = LOCAL / name
        with path.open("x", encoding="ascii") as output:
            output.write(secrets.token_hex(32))
        # Bind mount должен читаться контейнером app. Доступ извне ограничивает каталог.
        if os.name == "posix":
            path.chmod(0o444)
    save(state)
    start(state)


def start(state):
    compose(state, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "300")
    compose(state, "cp", "gateway:/data/caddy/pki/authorities/local/root.crt", ".local/root.crt")


def change_frontend(state, ref, rollback=False):
    old = state["images"]["frontend"]
    if not isinstance(ref, str) or ref.split("@")[-1] == old.split("@")[-1]:
        raise ValueError("Нет другой версии кабинета")
    if ref.rsplit(":", 2)[0] != old.rsplit(":", 2)[0]:
        raise ValueError("Для смены источника требуется отдельный манифест")
    target = dict(state, images=dict(state["images"], frontend=ref), previousFrontend=old)
    validate(target, state["ai"])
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
    commands.add_parser("install").add_argument("--rag", action="store_true")
    commands.add_parser("frontend").add_argument("image")
    for action in ("start", "stop", "status", "rollback"):
        commands.add_parser(action)
    args = parser.parse_args()
    if args.action == "install":
        return install(args.rag)
    state = json.loads((LOCAL / "state.json").read_text(encoding="utf-8"))
    if args.action == "start":
        start(state)
    elif args.action == "frontend":
        change_frontend(state, args.image)
    elif args.action == "rollback":
        change_frontend(state, state["previousFrontend"], rollback=True)
    else:
        compose(state, "ps" if args.action == "status" else "stop")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
