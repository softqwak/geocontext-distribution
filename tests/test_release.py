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


def agent_image(char="a"):
    return f"ghcr.io/example/cybercore-agent:v0.9.0-preview.1@sha256:{char * 64}"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.state = json.loads(node.MANIFEST.read_text(encoding="utf-8"))
        self.state.update(ai=False, minimalAi=False, standard=False,
                          images={k: image(k) for k in node.BASIC + node.AI + node.MODELS})
        self.state["images"]["agent"] = agent_image()

    def test_isolated_profiles(self):
        for ai, minimal_ai, standard in ((False, False, False), (True, False, False),
                                         (True, True, False), (False, False, True),
                                         (True, True, True)):
            model = json.loads(node.compose(dict(self.state, ai=ai, minimalAi=minimal_ai,
                                                 standard=standard, _agentPassword="test-password"),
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
            if standard:
                expected.add("agent")
                agent = services["agent"]
                self.assertEqual({"agent"}, set(agent["networks"]))
                self.assertFalse(model["networks"]["agent"].get("internal", False))
                self.assertEqual({"edge", "app", "agent"}, set(services["gateway"]["networks"]))
                caddyfile = next(v for v in services["gateway"]["volumes"]
                                 if v["target"] == "/etc/caddy/Caddyfile")
                self.assertTrue(caddyfile["source"].replace("\\", "/").endswith("gateway/Caddyfile.standard"))
                self.assertEqual("https://agent.geo-alpha.localhost:9443",
                                 agent["environment"]["BaseUrl"])
                self.assertEqual("https://agent.geo-alpha.localhost:9443",
                                 services["geocontext"]["environment"]["LocalAgents__0__Url"])
                self.assertIn("agent-data", model["volumes"])
                self.assertFalse(agent.get("ports"))
            self.assertEqual(expected, set(services))
            self.assertEqual(str(ai).lower(), services["geocontext"]["environment"]["Rag__Enabled"])
            self.assertFalse(any(key.startswith("PublicAgents") for key in services["geocontext"]["environment"]))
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
        self.state["images"]["agent"] = agent_image()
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
        no_agent = dict(self.state, images=dict(self.state["images"], agent="example.org/agent:latest"))
        with self.assertRaises(ValueError):
            node.validate(no_agent, False, False, True)
        bad_host = dict(self.state, agentHost="Agent.Geo-Alpha.Localhost")
        with self.assertRaises(ValueError):
            node.validate(bad_host, False, False, True)
        bad_service = dict(self.state, publicService={"name": "Сервис", "origin": "http://app.example",
                                                      "callbackUrl": "http://app.example/auth/callback",
                                                      "exchangePath": node.EXCHANGE_PATH, "did": None})
        with self.assertRaises(ValueError):
            node.validate(bad_service, False, False, False)
        bad_did = dict(self.state, publicService=dict(self.state["publicService"], did="did:bad"))
        with self.assertRaises(ValueError):
            node.validate(bad_did, False, False, False)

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
                self.assertFalse(state["standard"])
                self.assertEqual(64, len((node.LOCAL / "rag_scope_secret").read_bytes()))
                self.assertTrue(all(call.args[0].get("minimalAi") for call in compose.call_args_list))

    def test_standard_install_creates_agent_credentials_and_registers_service(self):
        state = json.loads(json.dumps(self.state))
        state["publicService"]["did"] = ("did:cybercore:MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE"
                                         "0d6jpuB8xF9AF97HTeKp6EfEKnr4-8d9r47ErZEfv567nEWdit7fgKMb6-6cnOfbFMX1_"
                                         "Y4vAemz1qe3Q6_PGg")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(state), encoding="utf-8")
            with patch.object(node, "MANIFEST", manifest), patch.object(node, "LOCAL", root / ".local"), \
                    patch.object(subprocess, "check_output", return_value=""), \
                    patch.object(node, "compose") as compose, \
                    patch.object(node, "gateway_request") as request, \
                    patch.object(node.time, "sleep"):
                request.side_effect = [
                    (200, json.dumps({"did": "did:cybercore:test", "name": "Мой агент"}).encode()),
                    (200, json.dumps({"token": "jwt"}).encode()),
                    (200, b"{}"),
                ]
                node.install(False, False, True)
                saved = json.loads((node.LOCAL / "state.json").read_text(encoding="utf-8"))
                self.assertTrue(saved["standard"])
                self.assertNotIn("_agentPassword", saved)
                password = (node.LOCAL / "agent_password").read_text(encoding="ascii").strip()
                self.assertGreaterEqual(len(password), 20)
                credentials = (node.LOCAL / "credentials.txt").read_text(encoding="utf-8")
                self.assertIn("did:cybercore:test", credentials)
                self.assertIn(password, credentials)
                self.assertIn("https://app.geocontext.ru", credentials)
                self.assertIn("уже настроен", credentials)
                self.assertEqual(3, request.call_count)
                self.assertTrue(request.call_args_list[0].args[2].startswith("/api/agents/by-url?url="))
                payload = request.call_args_list[2].args[3]
                self.assertTrue(payload["confirmed"])
                self.assertEqual(state["publicService"]["did"], payload["serviceDid"])
                self.assertTrue(all(call.args[0].get("standard") for call in compose.call_args_list))
                self.assertEqual("config", compose.call_args_list[0].args[1])

    def test_auto_profile_prefers_available_agent_profiles(self):
        self.assertEqual((True, True, True), node.auto_profile(self.state))
        no_models = json.loads(json.dumps(self.state))
        no_models["images"]["embedding"] = None
        self.assertEqual((False, False, True), node.auto_profile(no_models))
        no_agent = json.loads(json.dumps(self.state))
        no_agent["images"]["agent"] = None
        self.assertEqual((True, True, False), node.auto_profile(no_agent))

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
                cases = [node.BASIC, node.BASIC + node.AI, node.BASIC + node.AI + node.MODELS,
                         node.BASIC + node.AGENT, node.BASIC + node.AI + node.MODELS + node.AGENT]
                for names in cases:
                    values = {k: image(k) for k in names}
                    if "agent" in names:
                        values["agent"] = agent_image()
                    archive = package.package(values, service_did="did:cybercore:" + "a" * 80)
                    with ZipFile(archive) as bundle:
                        self.assertFalse(any(".local" in n for n in bundle.namelist()))
                        self.assertTrue(set(package.FILES).issubset(bundle.namelist()))
                        manifest = json.loads(bundle.read("manifest.json"))
                        node.validate(manifest, "rag" in names, "embedding" in names, "agent" in names)
                        self.assertEqual("did:cybercore:" + "a" * 80, manifest["publicService"]["did"])
                        versions = bundle.read(f"releases/{node.RELEASE}/versions.env").decode("utf-8")
                        if "embedding" in names:
                            self.assertIn("EMBEDDING_IMAGE=", versions)
                            self.assertIn("RERANKER_IMAGE=", versions)
                        if "agent" in names:
                            self.assertIn("AGENT_IMAGE=", versions)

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
