"""Сборка комплекта из выбранных оператором ссылок, без секретов и локальных томов."""
import argparse
import hashlib
import json
from zipfile import ZipFile, ZIP_DEFLATED

from node import ROOT, RELEASE, MANIFEST, BASIC, AI, MODELS, AGENT, validate, compose

FILES = ("README.md", "LICENSE", "THIRD-PARTY-NOTICES.md", "docs/editions.md", "compose.yaml",
         "compose.ai.yaml", "compose.minimal-ai.yaml", "compose.standard.yaml", "start.cmd", "start.sh",
         "gateway/Caddyfile", "gateway/Caddyfile.standard", "rag/config.json", "rag/config.minimal-ai.json",
         "rag/qdrant.yaml", "rag/relay.Caddyfile", "rag/relay.minimal-ai.Caddyfile", "scripts/node.py")


def package(images, agent_host=None, service_did=None):
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data["images"].update({key: value for key, value in images.items() if value})
    if agent_host:
        data["agentHost"] = agent_host
    if service_did:
        service = dict(data.get("publicService") or {})
        service["did"] = service_did
        data["publicService"] = service
    with_rag = any(data["images"].get(name) for name in AI)
    with_minimal = any(data["images"].get(name) for name in MODELS)
    with_agent = bool(data["images"].get("agent"))
    validate(data, False, False, False)
    if with_rag:
        validate(data, True, False, False)
    if with_minimal:
        validate(data, True, True, False)
    if with_agent:
        validate(data, False, False, True)
    if with_agent and with_minimal:
        validate(data, True, True, True)
    modes = [(False, False, False)]
    if with_rag:
        modes.append((True, False, False))
    if with_minimal:
        modes.append((True, True, False))
    if with_agent:
        modes.append((False, False, True))
    if with_agent and with_minimal:
        modes.append((True, True, True))
    for ai, minimal_ai, standard in modes:
        compose(dict(data, ai=ai, minimalAi=minimal_ai, standard=standard,
                     _agentPassword="package-config-check"), "config", "--quiet")
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    archive = out / f"geocontext-{RELEASE}.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        for path in FILES:
            bundle.write(ROOT / path, path)
        bundle.writestr(MANIFEST.relative_to(ROOT).as_posix(), json.dumps(data, indent=2) + "\n")
        bundle.writestr(f"releases/{RELEASE}/versions.env",
                        "".join(f"{key.upper()}_IMAGE={data['images'][key]}\n"
                                for key in BASIC + AI + MODELS + AGENT if data["images"].get(key)))
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in BASIC + AI + MODELS + AGENT:
        parser.add_argument("--" + name, required=name in BASIC)
    parser.add_argument("--agent-host")
    parser.add_argument("--service-did")
    arguments = vars(parser.parse_args())
    images = {name: arguments.pop(name) for name in BASIC + AI + MODELS + AGENT}
    print(package(images, arguments.get("agent_host"), arguments.get("service_did")))
