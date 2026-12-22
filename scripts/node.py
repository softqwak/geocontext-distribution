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
BASIC = ("api", "frontend", "caddy")
AI = ("rag", "qdrant")
MODELS = ("embedding", "reranker")
PIN = re.compile(r"[a-z0-9][a-z0-9._:/-]*/[a-z0-9._-]+:[\w.-]+@sha256:[a-f0-9]{64}", re.ASCII)


def commit_of(ref):
    tag = ref.split("@")[0].rsplit(":", 1)[1]
    return tag.rpartition("-")[2]


def validate(manifest, ai, minimal_ai=False):
    if (manifest["release"] != RELEASE or manifest["platform"] != "linux/amd64"
            or manifest["database"] != {"from": "empty", "to": 5, "downgrade": False}):
        raise ValueError("Несовместимый выпуск или схема")
    if minimal_ai and not ai:
        raise ValueError("Набор minimal-ai требует RAG")
    images = manifest["images"]
    names = BASIC + (AI if ai else ()) + (MODELS if minimal_ai else ())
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


def compose(state, *args, capture=False):
    ai = bool(state.get("ai"))
    minimal_ai = bool(state.get("minimalAi", False))
    validate(state, ai, minimal_ai)
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    names = BASIC + (AI if ai else ()) + (MODELS if minimal_ai else ())
    for name in names:
        env[name.upper() + "_IMAGE"] = state["images"][name]
    cmd = ["docker", "compose", "-p", "geocontext-alpha", "-f", "compose.yaml"]
    if ai:
        cmd.extend(["-f", "compose.ai.yaml"])
    if minimal_ai:
        cmd.extend(["-f", "compose.minimal-ai.yaml"])
    return subprocess.run([*cmd, *args], env=env, cwd=ROOT, check=True, text=True, encoding="utf-8",
                          stdout=subprocess.PIPE if capture else None).stdout


def save(state):
    tmp = LOCAL / "state.tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(LOCAL / "state.json")


def install(ai, minimal_ai=False):
    state = json.loads(MANIFEST.read_text(encoding="utf-8"))
    state.update(ai=ai, minimalAi=bool(minimal_ai), previousFrontend=None)
    validate(state, ai, minimal_ai)
    if LOCAL.exists():
        raise ValueError("Каталог .local уже существует. Проверьте состояние установки")
    volumes = subprocess.check_output(["docker", "volume", "ls", "-q"], text=True)
    if any(v.startswith("geocontext-alpha_") for v in volumes.splitlines()):
        raise ValueError("Обнаружены существующие тома. Нужна чистая установка")
    compose(state, "config", "--quiet")
    compose(state, "pull")
    LOCAL.mkdir(mode=0o700)
    if ai:
        path = LOCAL / "rag_scope_secret"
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
    install_parser = commands.add_parser("install")
    modes = install_parser.add_mutually_exclusive_group()
    modes.add_argument("--rag", action="store_true")
    modes.add_argument("--minimal-ai", action="store_true", dest="minimal_ai")
    commands.add_parser("frontend").add_argument("image")
    for action in ("start", "stop", "status", "rollback"):
        commands.add_parser(action)
    args = parser.parse_args()
    if args.action == "install":
        return install(args.rag or args.minimal_ai, args.minimal_ai)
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
