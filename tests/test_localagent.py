"""Тесты набора локального агента."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import localagent


IMAGE = "ghcr.io/example/cybercore-agent:v0.9.0-preview.1@sha256:" + "a" * 64
DID = "did:cybercore:" + "b" * 80


class LocalAgentTests(unittest.TestCase):
    def test_manifest_and_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "kit.zip"
            path = localagent.build_kit(
                slug="localagent", name="Локальный агент", agent_image=IMAGE,
                service_did=DID, output=output)
            self.assertEqual(path, output)
            checksum = Path(str(output) + ".sha256").read_text(encoding="ascii")
            self.assertEqual(checksum, f"{hashlib.sha256(path.read_bytes()).hexdigest()}  kit.zip\n")
            with ZipFile(path) as bundle:
                names = set(bundle.namelist())
                prefix = "geocontext-localagent/"
                self.assertEqual({
                    prefix + "start.cmd", prefix + "start.ps1", prefix + "compose.yaml",
                    prefix + "Caddyfile", prefix + "README.txt", prefix + "manifest.json",
                }, names)
                manifest = json.loads(bundle.read(prefix + "manifest.json").decode("utf-8"))
                self.assertEqual("https://agent-localagent.geo-alpha.localhost:9443", manifest["origin"])
                self.assertEqual("agent-localagent.geo-alpha.localhost", manifest["agentHost"])
                self.assertEqual(9443, manifest["port"])
                self.assertEqual(DID, manifest["service"]["did"])
                self.assertEqual("https://app.geocontext.ru/auth/callback",
                                 manifest["service"]["callbackUrl"])
                self.assertFalse(manifest["bundledAgentImage"])
                ps1 = bundle.read(prefix + "start.ps1")
                self.assertTrue(ps1.startswith(b"\xef\xbb\xbf"))
                self.assertIn(b"Find-FreePort", ps1)
                self.assertIn(b"Stop-ProjectContainers", ps1)
                self.assertIn(b"geocontext-localagent", ps1)
                self.assertFalse((prefix + "images/agent.tar.gz") in names)

    def test_rejects_owner_host_and_bad_values(self):
        with self.assertRaises(ValueError):
            localagent.build_manifest("Агент", "localagent", IMAGE, agent_host="agent.geo-alpha.localhost")
        with self.assertRaises(ValueError):
            localagent.build_manifest("Агент", "LocalAgent", IMAGE)
        with self.assertRaises(ValueError):
            localagent.build_manifest("Агент", "localagent", IMAGE, port=70000)
        with self.assertRaises(ValueError):
            localagent.build_manifest("Агент", "localagent", IMAGE, service_did="did:bad")
        with self.assertRaises(ValueError):
            localagent.build_manifest("", "localagent", IMAGE)

    def test_custom_host_and_port(self):
        manifest = localagent.build_manifest(
            "Агент", "local-test", IMAGE, agent_host="agent-test.geo-alpha.localhost", port=9543)
        self.assertEqual("https://agent-test.geo-alpha.localhost:9543", manifest["origin"])
        self.assertEqual(9543, manifest["port"])


if __name__ == "__main__":
    unittest.main()
