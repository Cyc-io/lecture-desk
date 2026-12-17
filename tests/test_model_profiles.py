import base64
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from replay_companion.__main__ import make_server
from replay_companion.provider import (
    Problem, change_profiles, load_profiles, persistable_settings, public_settings, select_profile,
)
from replay_companion.security.api_keys import ApiKeyStore, EndpointMismatchError


A = "https://one.example/v1"
B = "https://two.example/v1"


class ProfileTests(unittest.TestCase):
    def test_legacy_and_empty_round_trip(self):
        cfg = load_profiles(dict(baseURL=A, textModel="old", vision=True, noteTemplate="math"))
        self.assertEqual(cfg["modelProfiles"][0]["model"], "old")
        self.assertTrue(cfg["vision"])
        self.assertFalse(cfg["astraDirectVideo"])
        cfg = change_profiles(cfg, "profile-delete", {"profileId": "default"})
        restored = load_profiles(persistable_settings(cfg))
        self.assertTrue(restored["offlineOnly"])
        self.assertIsNone(restored["activeProfileId"])
        self.assertEqual(restored["modelProfiles"], [])
        self.assertEqual(restored["noteTemplate"], "math")

    def test_offline_ignores_loopback_and_drops_legacy_video_permission(self):
        from replay_companion.engine import Engine
        cfg = load_profiles(dict(baseURL="http://localhost:8080/v1", model="gpt-6.3-astra",
                                 astraDirectVideo=True))
        cfg = change_profiles(cfg, "profile-switch", {"offlineOnly": True})
        cfg = change_profiles(cfg, "settings", {"weeklySchedule": []})
        cfg = change_profiles(cfg, "settings", {"notePrices": {}})
        self.assertFalse(cfg["astraDirectVideo"])
        self.assertTrue(cfg["offlineOnly"])
        with tempfile.TemporaryDirectory() as tmp:
            engine = Engine(Path(tmp), cfg, key_resolver=lambda _: self.fail("unexpected key access"))
            self.assertFalse(engine.has_ai_credentials())
        self.assertFalse(select_profile(cfg, "default")["astraDirectVideo"])

    def test_profile_validation_and_public_allowlist(self):
        cfg = load_profiles({})
        cfg["modelProfiles"][0].update(apiKey="hidden", apiKeyEncrypted="hidden")
        cfg["apiKeyEntries"] = {A: "hidden"}
        self.assertNotIn("hidden", json.dumps(public_settings(cfg, {"apiKey": "hidden"})))
        self.assertNotIn("hidden", json.dumps(persistable_settings(cfg)))
        with self.assertRaises(Problem):
            select_profile(cfg, "unknown")
        with self.assertRaises(Problem):
            change_profiles(cfg, "settings", dict(profileName="  "))
        with self.assertRaises(Problem):
            load_profiles({"modelProfiles": cfg["modelProfiles"] * 2})

    @unittest.skipUnless(os.name == "nt", "native DPAPI")
    def test_endpoint_binding_legacy_upgrade_swap_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            store = ApiKeyStore(path)
            old = base64.b64encode(store._backend().protect(b"secret-one")).decode()
            path.write_text(json.dumps(dict(baseURL=A, apiKeyEncrypted=old, apiKeyEndpoint=A)))
            store.save("secret-two", endpoint=B)
            self.assertEqual(store.read(endpoint="https://ONE.example:443/v1/"), "secret-one")
            self.assertEqual(store.read(endpoint=B), "secret-two")
            with self.assertRaises(EndpointMismatchError):
                store.read(endpoint=A + "/other")
            original = path.read_text(encoding="utf-8")
            disk = json.loads(original)
            disk["apiKeyEntries"][B] = disk["apiKeyEntries"][A]
            path.write_text(json.dumps(disk))
            with self.assertRaises(EndpointMismatchError):
                store.read(endpoint=B)
            path.write_text(original)
            store.delete(endpoint=B)
            self.assertFalse(store.status(B).has_key)
            self.assertEqual(store.read(endpoint=A), "secret-one")

    @unittest.skipUnless(os.name == "nt", "native DPAPI")
    def test_http_crud_switch_offline_and_temporary_generation(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "config.json"
        path.write_text(json.dumps(dict(baseURL=A, model="alpha", apiKey="secret-one")))
        server, engine, _ = make_server(path.parent, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        client = httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False)
        self.addCleanup(client.close)

        def api(action, expected=200, **fields):
            response = client.post("/api/" + action, json=fields)
            self.assertEqual(response.status_code, expected, response.text)
            self.assertNotIn("secret-", response.text)
            self.assertNotIn("apiKeyEntries", response.text)
            return response.json()

        self.assertTrue(api("init")["keyStatus"]["needsMigration"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["activeProfileId"], "default")
        api("key-migrate")
        duplicate = api("settings", profileId=None, profileName="副本", baseURL=A, model="alpha2")["settings"]
        self.assertTrue(duplicate["hasKey"])
        copy_id = duplicate["activeProfileId"]
        cfg = api("settings", profileId=None, profileName="视觉", baseURL=B, model="beta",
                  vision=True, apiKey="secret-two", notePrices={"beta": {"input": 5}})["settings"]
        bid = cfg["activeProfileId"]
        self.assertNotIn("secret-", path.read_text(encoding="utf-8"))
        renamed = api("settings", profileId=bid, profileName="视觉二")["settings"]
        self.assertEqual(renamed["modelProfiles"][-1]["name"], "视觉二")
        self.assertEqual(renamed["notePrices"]["beta"]["input_per_million"], 5)
        api("profile-switch", profileId="default")
        self.assertEqual(engine._resolve_key(engine.settings), "secret-one")
        api("profile-switch", 400, profileId="missing")
        dest = dict(profileId=bid, baseURL=B, model="beta", vision=True, sessionId="sid", course="course")
        with patch.object(server.coordinator, "start_generation_task", return_value={}) as start:
            api("generate-start", 400, **{**dest, "baseURL": A})
            api("generate-start", 400, **dest, directVideo=True)
            api("generate-start", **dest)
            start.assert_called_once()
            snapshot = start.call_args.kwargs["config"]
            self.assertEqual(engine._resolve_key(snapshot), "secret-two")
            self.assertEqual(engine.settings["activeProfileId"], "default")
        api("profile-delete", profileId=copy_id)
        api("profile-switch", offlineOnly=True)
        self.assertFalse(engine.has_ai_credentials())
        api("key-test", 400, baseURL=A)
        api("models", 400, baseURL=A)
        api("generate-start", 400, baseURL=A, model="alpha", vision=False)
        self.assertTrue(load_profiles(json.loads(path.read_text(encoding="utf-8")))["offlineOnly"])
        api("profile-switch", profileId=bid)
        api("settings", profileId=bid, clearKey=True)
        self.assertFalse(server.key_store.status(B).has_key)
        self.assertEqual(server.key_store.read(endpoint=A), "secret-one")
        self.assertTrue(api("profile-delete", profileId=bid)["settings"]["offlineOnly"])
