"""Сборка комплекта из выбранных оператором ссылок, без секретов и локальных томов."""
import argparse
import hashlib
import json
from zipfile import ZipFile, ZIP_DEFLATED

from node import ROOT, RELEASE, MANIFEST, BASIC, AI, validate, compose

FILES = ("README.md", "LICENSE", "compose.yaml", "compose.ai.yaml", "gateway/Caddyfile",
         "rag/config.json", "rag/qdrant.yaml", "rag/relay.Caddyfile", "scripts/node.py")


def package(images):
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data["images"].update(images)
    with_rag = any(images.get(name) for name in AI)
    validate(data, with_rag)
    for ai in ([False, True] if with_rag else [False]):
        compose(dict(data, ai=ai), "config", "--quiet")
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    archive = out / f"geocontext-{RELEASE}.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        for path in FILES:
            bundle.write(ROOT / path, path)
        bundle.writestr(MANIFEST.relative_to(ROOT).as_posix(), json.dumps(data, indent=2) + "\n")
        bundle.writestr(f"releases/{RELEASE}/versions.env",
                        "".join(f"{key.upper()}_IMAGE={images[key]}\n" for key in BASIC + AI if images.get(key)))
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in BASIC + AI:
        parser.add_argument("--" + name, required=name in BASIC)
    print(package(vars(parser.parse_args())))
