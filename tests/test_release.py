"""Проверки поставки без запуска контейнеров."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import node
import package


def image(name, char="a"):
    return f"example.org/test/{name}:{node.RELEASE}-{char * 40}@sha256:{char * 64}"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.state = json.loads(node.MANIFEST.read_text(encoding="utf-8"))
        self.state.update(ai=False, minimalAi=False,
                          images={k: image(k) for k in node.BASIC + node.AI + node.MODELS})

    def test_isolated_profiles(self):
        for ai, minimal_ai in ((False, False), (True, False), (True, True)):
            model = json.loads(node.compose(dict(self.state, ai=ai, minimalAi=minimal_ai),
                                            "config", "--format", "json", capture=True))
            services = model["services"]
            expected = {"frontend", "gateway", "geocontext"}
            if ai:
                expected.update(["rag", "rag-relay", "qdrant"])
                self.assertTrue(model["networks"]["rag"]["internal"])
                self.assertEqual({"rag"}, set(services["rag"]["networks"]))
                self.assertEqual({"rag"}, set(services["qdrant"]["networks"]))
                self.assertEqual({"rag", "rag-egress"}, set(services["rag-relay"]["networks"]))
                self.assertTrue(next(v for v in services["rag"]["volumes"] if v["target"] == "/originals")["read_only"])
            if minimal_ai:
                expected.update(["embedding", "reranker"])
                self.assertEqual({"rag"}, set(services["embedding"]["networks"]))
                self.assertEqual({"rag"}, set(services["reranker"]["networks"]))
                self.assertIn("/etc/geocontext-rag/config.minimal-ai.json", services["rag"]["entrypoint"])
                self.assertIn("/etc/caddy/relay.minimal-ai.Caddyfile", services["rag-relay"]["command"])
                self.assertEqual({"rag", "rag-egress"}, set(services["rag-relay"]["networks"]))
            self.assertEqual(expected, set(services))
            self.assertEqual(str(ai).lower(), services["geocontext"]["environment"]["Rag__Enabled"])
            self.assertFalse(any(key.startswith("LocalAgents") for key in services["geocontext"]["environment"]))
            self.assertNotIn("identity", model["networks"])
            self.assertNotIn("identity", model["volumes"])
            for name, service in services.items():
                self.assertNotIn("build", service)
                self.assertRegex(service["image"], node.PIN)
                if name != "gateway":
                    self.assertFalse(service.get("ports"))
            port, = services["gateway"]["ports"]
            self.assertEqual(("127.0.0.1", "9443"), (port["host_ip"], str(port["published"])))
            for group in ("networks", "volumes"):
                self.assertFalse(any(item.get("external") for item in model[group].values()))

    def test_fail_closed(self):
        with self.assertRaises(ValueError):
            node.validate(json.loads(node.MANIFEST.read_text(encoding="utf-8")), False)
        self.state["images"]["rag"] = image("rag", "b")
        with self.assertRaises(ValueError):
            node.validate(self.state, True)
        self.state["images"]["api"] = "example.org/api:latest"
        with self.assertRaises(ValueError):
            node.validate(self.state, False)
        self.state["images"] = {k: image(k) for k in node.BASIC + node.AI + node.MODELS}
        with self.assertRaises(ValueError):
            node.validate(dict(self.state, images={k: v for k, v in self.state["images"].items()
                                                   if k != "embedding"}), True, True)
        with self.assertRaises(ValueError):
            node.validate(self.state, False, True)
        broken = dict(self.state, images=dict(self.state["images"], embedding=image("embedding", "b")))
        with self.assertRaises(ValueError):
            node.validate(broken, True, True)
        same = json.loads(json.dumps(self.state))
        same["models"] = {"embedding": {"id": "bge-m3", "sha256": "bad"}, "reranker": {"id": "x", "sha256": "a" * 64}}
        with self.assertRaises(ValueError):
            node.validate(same, True, True)

    def test_minimal_ai_install_uses_model_images_and_secret(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(self.state), encoding="utf-8")
            with patch.object(node, "MANIFEST", manifest), patch.object(node, "LOCAL", root / ".local"), \
                    patch.object(subprocess, "check_output", return_value=""), \
                    patch.object(node, "compose") as compose:
                node.install(True, True)
                state = json.loads((node.LOCAL / "state.json").read_text(encoding="utf-8"))
                self.assertTrue(state["ai"])
                self.assertTrue(state["minimalAi"])
                self.assertEqual(64, len((node.LOCAL / "rag_scope_secret").read_bytes()))
                self.assertTrue(all(call.args[0].get("minimalAi") for call in compose.call_args_list))

    def test_install_refuses_existing_volumes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(self.state), encoding="utf-8")
            with patch.object(node, "MANIFEST", manifest), patch.object(node, "LOCAL", root / ".local"), \
                    patch.object(subprocess, "check_output", return_value="geocontext-alpha_database\n"), \
                    patch.object(node, "compose") as compose:
                with self.assertRaises(ValueError):
                    node.install(False)
                compose.assert_not_called()
                self.assertFalse(node.LOCAL.exists())

    def test_restart_preserves_secrets_and_uses_local_images(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(self.state), encoding="utf-8")
            with patch.object(node, "MANIFEST", manifest), patch.object(node, "LOCAL", root / ".local"), \
                    patch.object(subprocess, "check_output", return_value=""), \
                    patch.object(node, "compose") as compose:
                node.install(True)
                scope = (node.LOCAL / "rag_scope_secret").read_bytes()
                self.assertEqual(64, len(scope))
                self.assertFalse((node.LOCAL / "password").exists())
                with self.assertRaises(ValueError):
                    node.install(True)
                compose.reset_mock()
                node.start(json.loads((node.LOCAL / "state.json").read_text(encoding="utf-8")))
                self.assertIn("never", compose.call_args_list[0].args)
                self.assertTrue((node.LOCAL / "rag_scope_secret").read_bytes() == scope)

    def test_basic_install_creates_no_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(self.state), encoding="utf-8")
            with patch.object(node, "MANIFEST", manifest), patch.object(node, "LOCAL", root / ".local"), \
                    patch.object(subprocess, "check_output", return_value=""), \
                    patch.object(node, "compose"):
                node.install(False)
                self.assertEqual(["state.json"], sorted(p.name for p in node.LOCAL.iterdir()))

    def test_no_implicit_publisher_change(self):
        with patch.object(node, "compose") as compose:
            with self.assertRaises(ValueError):
                node.change_frontend(self.state, image("frontend", "b").replace("example.org", "other.org"))
            compose.assert_not_called()

    def test_bundle_is_self_contained(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in package.FILES:
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((node.ROOT / name).read_bytes())
            with patch.object(package, "ROOT", root), patch.object(node, "ROOT", root), \
                    patch.object(package, "MANIFEST", root / "manifest.json"):
                package.MANIFEST.write_text(node.MANIFEST.read_text(encoding="utf-8"), encoding="utf-8")
                for names in [node.BASIC, node.BASIC + node.AI, node.BASIC + node.AI + node.MODELS]:
                    archive = package.package({k: image(k) for k in names})
                    with ZipFile(archive) as bundle:
                        self.assertFalse(any(".local" in n for n in bundle.namelist()))
                        self.assertTrue(set(package.FILES).issubset(bundle.namelist()))
                        node.validate(json.loads(bundle.read("manifest.json")), "rag" in names, "embedding" in names)
                        versions = bundle.read(f"releases/{node.RELEASE}/versions.env").decode("utf-8")
                        if "embedding" in names:
                            self.assertIn("EMBEDDING_IMAGE=", versions)
                            self.assertIn("RERANKER_IMAGE=", versions)

    @patch.object(node, "save")
    @patch.object(node, "compose", return_value="api-container")
    def test_only_frontend_changes(self, compose, save):
        node.change_frontend(self.state, image("frontend", "b"))
        updated = save.call_args.args[0]
        self.assertEqual(image("frontend"), updated["previousFrontend"])
        node.change_frontend(updated, updated["previousFrontend"], rollback=True)
        self.assertEqual(self.state["images"], save.call_args.args[0]["images"])
        for call in compose.call_args_list:
            if call.args[1] == "up":
                self.assertIn("--no-deps", call.args)
                self.assertEqual("frontend", call.args[-1])
        self.assertEqual(1, sum(c.args[1] == "pull" for c in compose.call_args_list))

    @patch.object(node, "save")
    @patch.object(node, "compose")
    def test_failure_returns_previous_image(self, compose, save):
        compose.side_effect = ["api", None, subprocess.CalledProcessError(1, "docker"), None]
        with self.assertRaises(subprocess.CalledProcessError):
            node.change_frontend(self.state, image("frontend", "b"))
        self.assertEqual(self.state, compose.call_args.args[0])
        save.assert_not_called()
