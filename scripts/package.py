"""Сборка комплекта из выбранных оператором ссылок, без секретов и локальных томов."""
import argparse
import hashlib
import json
from zipfile import ZipFile, ZIP_DEFLATED

from node import ROOT, RELEASE, MANIFEST, BASIC, AI, MODELS, validate, compose

FILES = ("README.md", "LICENSE", "THIRD-PARTY-NOTICES.md", "compose.yaml", "compose.ai.yaml", "compose.minimal-ai.yaml",
         "gateway/Caddyfile", "rag/config.json", "rag/config.minimal-ai.json", "rag/qdrant.yaml",
         "rag/relay.Caddyfile", "rag/relay.minimal-ai.Caddyfile", "scripts/node.py")


def package(images):
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data["images"].update({key: value for key, value in images.items() if value})
    with_rag = any(data["images"].get(name) for name in AI)
    with_minimal = any(data["images"].get(name) for name in MODELS)
    validate(data, with_rag, with_minimal)
    modes = [(False, False)]
    if with_rag:
        modes.append((True, False))
    if with_minimal:
        modes.append((True, True))
    for ai, minimal_ai in modes:
        compose(dict(data, ai=ai, minimalAi=minimal_ai), "config", "--quiet")
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    archive = out / f"geocontext-{RELEASE}.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        for path in FILES:
            bundle.write(ROOT / path, path)
        bundle.writestr(MANIFEST.relative_to(ROOT).as_posix(), json.dumps(data, indent=2) + "\n")
        bundle.writestr(f"releases/{RELEASE}/versions.env",
                        "".join(f"{key.upper()}_IMAGE={data['images'][key]}\n"
                                for key in BASIC + AI + MODELS if data["images"].get(key)))
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in BASIC + AI + MODELS:
        parser.add_argument("--" + name, required=name in BASIC)
    print(package(vars(parser.parse_args())))
