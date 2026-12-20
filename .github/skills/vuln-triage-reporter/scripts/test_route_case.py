# Copyright (c) Microsoft Corporation. All rights reserved.
"""Tests for route_case.py: routing from submission identifiers and recording code_state."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("route_case.py")
sys.path.insert(0, str(SCRIPT.parent))
import route_case  # noqa: E402

REMOTES = {
    "authenticator": "https://msazure.visualstudio.com/DefaultCollection/One/_git/AD-MFA-phonefactor-phoneApp-android",
    "broker": "https://msft.ghe.com/security/ad-accounts-for-android.git",
    "common": "https://github.com/AzureAD/microsoft-authentication-library-common-for-android.git",
}


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=tester", "-C", str(cwd), *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def make_repo(path, files, remote):
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "dev")
    for rel, text in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text, encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    git(path, "remote", "add", "origin", remote)
    return git(path, "rev-parse", "HEAD")


class RouteCaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, self.ws = base / "root", base / "ws"
        self.ws.mkdir()
        make_repo(self.root / "authenticator", {
            "PhoneFactor/gradle.properties": "broker_adAccountsVersion=1.2.3\nbroker_commonVersion=4.5.6\n",
            "PhoneFactor/app/src/main/java/com/example/app/MainScreen.kt": "class MainScreen"},
            REMOTES["authenticator"])
        common_sha = make_repo(self.root / "common", {
            "common/src/main/java/com/example/lib/Widget.java": "class Widget {}",
            "common/src/main/aidl/com/example/lib/IRemote.aidl": "interface IRemote {}",
            "common/src/test/java/com/example/lib/WidgetTest.java": "class WidgetTest {}"},
            REMOTES["common"])
        make_repo(self.root / "broker", {"core/src/main/java/com/example/broker/Gate.java": "class Gate {}"},
                  REMOTES["broker"])
        # Nested common checkout the broker builds against, pinned by a gitlink.
        self.nested_sha = make_repo(self.root / "broker" / "common", {"x.txt": "nested"}, REMOTES["common"])
        git(self.root / "broker", "update-index", "--add", "--cacheinfo", f"160000,{self.nested_sha},common")
        git(self.root / "broker", "commit", "-q", "-m", "pin")
        self.preflight = self.ws / "preflight.json"
        self.preflight.write_text(json.dumps([{"status": "PASS", "name": "ok"}]), encoding="utf-8")
        self.text = self.ws / "submission.txt"
        self.assertTrue(common_sha)

    def tearDown(self):
        self.tmp.cleanup()

    def run_route(self, packet, text, *extra):
        path = self.ws / "packet.json"
        path.write_text(json.dumps(packet), encoding="utf-8")
        self.text.write_text(text, encoding="utf-8")
        p = subprocess.run([sys.executable, "-B", str(SCRIPT), str(path), "--text", str(self.text),
                            "--root", str(self.root), "--preflight-json", str(self.preflight), *extra],
                           capture_output=True, text=True)
        return p.returncode, json.loads(path.read_text(encoding="utf-8")), p.stdout + p.stderr

    def test_routes_classes_and_records_code_state(self):
        rc, packet, out = self.run_route(
            {"schema_version": 1}, "The bug is in com.example.lib.Widget$Inner, reached via com.example.broker.Gate.",
            "--track", "authenticator")
        self.assertEqual(rc, 0, out)
        self.assertEqual(packet["product"]["components"], ["broker", "common"])
        repos = {r["name"]: r for r in packet["product"]["repos"]}
        self.assertEqual(repos["common"]["shipped_version"], "4.5.6")
        self.assertIsNone(repos["common"]["shipped_tag"])
        self.assertEqual(packet["product"]["shipped"]["release_ref"], "working tree")
        self.assertEqual(repos["broker"]["branch"], "dev")
        self.assertEqual(packet["code_state"]["preflight"], "PASS")
        state = {r["name"]: r for r in packet["code_state"]["repos"]}
        self.assertTrue(state["common"]["remote_ok"])  # owner/repo slug regression
        self.assertTrue(state["broker"]["pins_consistent"])
        self.assertEqual(len(state["broker"]["head_sha"]), 40)

    def test_aidl_and_package_match(self):
        rc, packet, out = self.run_route({}, "com.example.lib.IRemote and com.example.app.ui", "--track", "broker")
        self.assertEqual(rc, 0, out)
        matches = {r["id"]: r["match"] for r in packet["product"]["routing"]["identifiers"]}
        self.assertEqual(matches, {"com.example.lib.IRemote": "class", "com.example.app.ui": "package"})
        self.assertEqual(packet["product"]["components"], ["authenticator", "common"])
        self.assertIsNone({r["name"]: r for r in packet["product"]["repos"]}["common"].get("shipped_version"))

    def test_release_ref_pins_shipped_library_tags(self):
        auth = self.root / "authenticator"
        git(auth, "tag", "6.1.0")
        (auth / "PhoneFactor" / "gradle.properties").write_text("broker_commonVersion=9.9.9\n", encoding="utf-8")
        git(auth, "commit", "-qam", "bump on dev")
        git(self.root / "common", "tag", "v4.5.6")
        rc, packet, out = self.run_route({}, "com.example.lib.Widget", "--track", "authenticator",
                                         "--release-ref", "6.1.0")
        self.assertEqual(rc, 2, out)  # broker 1.2.3 has no tag in the fixture
        libs = packet["product"]["shipped"]["libraries"]
        self.assertEqual(libs["common"]["version"], "4.5.6")
        self.assertEqual(libs["common"]["sha"], git(self.root / "common", "rev-parse", "HEAD"))
        self.assertEqual({r["name"]: r for r in packet["product"]["repos"]}["common"]["shipped_tag"], "v4.5.6")
        self.assertIn("broker 1.2.3", out)

    def test_release_ref_applies_on_broker_track_and_accepts_dev_azure_remote(self):
        auth = self.root / "authenticator"
        git(auth, "tag", "6.1.0")
        git(auth, "remote", "set-url", "origin",
            "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android")
        git(self.root / "common", "tag", "v4.5.6")
        rc, packet, out = self.run_route({}, "com.example.lib.Widget com.example.app.MainScreen",
                                         "--track", "broker", "--release-ref", "6.1.0")
        self.assertEqual(packet["product"]["track"], "broker")
        self.assertEqual(packet["product"]["shipped"]["libraries"]["common"]["tag"], "v4.5.6")
        state = {r["name"]: r for r in packet["code_state"]["repos"]}
        self.assertTrue(state["authenticator"]["remote_ok"], out)

    def test_pin_mismatch_and_drifted_remote_are_recorded(self):
        (self.root / "broker" / "common" / "x.txt").write_text("moved", encoding="utf-8")
        git(self.root / "broker" / "common", "commit", "-q", "-am", "move")
        git(self.root / "common", "remote", "set-url", "origin", "https://github.com/someone/fork.git")
        rc, packet, out = self.run_route({}, "com.example.broker.Gate com.example.lib.Widget", "--track", "broker")
        self.assertEqual(rc, 0, out)
        state = {r["name"]: r for r in packet["code_state"]["repos"]}
        self.assertFalse(state["broker"]["pins_consistent"])
        self.assertEqual(state["broker"]["pin_mismatches"], ["common"])
        self.assertFalse(state["common"]["remote_ok"])

    def test_unresolved_blocks_without_routing(self):
        rc, packet, out = self.run_route({}, "Only com.example.unknown.Thing and com.example.Thing.apk")
        self.assertEqual(rc, 2, out)
        self.assertNotIn("repos", packet["product"])
        self.assertNotIn("code_state", packet)
        self.assertEqual(packet["product"]["routing"]["unresolved"], ["com.example.unknown.Thing"])
        result = json.loads(out)
        self.assertTrue(any(a.startswith("product.track") for a in result["asks"]))
        self.assertTrue(any(a.startswith("product.repos") for a in result["asks"]))

    def test_keeps_existing_routing_unless_refresh(self):
        existing = {"product": {"track": "broker", "components": ["msal"], "repos": [{"name": "msal"}]}}
        rc, packet, _ = self.run_route(existing, "com.example.lib.Widget")
        self.assertEqual(packet["product"]["components"], ["msal"])
        rc, packet, _ = self.run_route(existing, "com.example.lib.Widget", "--refresh")
        self.assertEqual(packet["product"]["components"], ["common"])

    def test_failed_preflight_is_recorded(self):
        self.preflight.write_text(json.dumps([{"status": "FAIL", "name": "common is BEHIND"}]), encoding="utf-8")
        _, packet, _ = self.run_route({}, "com.example.lib.Widget", "--track", "broker")
        self.assertEqual(packet["code_state"]["preflight"], "FAIL")
        self.assertEqual(packet["code_state"]["preflight_failures"], ["common is BEHIND"])

    def test_refuses_packet_inside_git_checkout(self):
        inside = self.root / "common" / "packet.json"
        inside.write_text("{}", encoding="utf-8")
        p = subprocess.run([sys.executable, "-B", str(SCRIPT), str(inside), "--root", str(self.root),
                            "--preflight-json", str(self.preflight)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("refusing", p.stderr)

    def test_extract_identifiers(self):
        found = route_case.extract_identifiers(
            "see com.example.lib.Widget.java, com.example.tool.apk and com.example.lib.Widget$Inner.")
        self.assertEqual(found, ["com.example.lib.Widget", "com.example.lib.Widget$Inner"])


if __name__ == "__main__":
    unittest.main()
