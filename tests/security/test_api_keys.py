import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from replay_companion.security.api_keys import (
    ApiKeyStore, ApiKeyStoreError, DecryptionError, EndpointMismatchError,
    UnsupportedPlatformError, WindowsDPAPI,
)


class FakeDPAPI:
    def protect(self, plaintext: bytes) -> bytes:
        return b"protected:" + plaintext[::-1]

    def unprotect(self, ciphertext: bytes) -> bytes:
        if not ciphertext.startswith(b"protected:"):
            raise ValueError("bad test blob")
        return ciphertext.removeprefix(b"protected:")[::-1]


class BrokenDPAPI(FakeDPAPI):
    def unprotect(self, ciphertext: bytes) -> bytes:
        raise ValueError("simulated decrypt failure")


class ApiKeyStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"baseURL": "https://api.example.test/v1", "model": "demo", "apiKey": "temporary-test-secret"}), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_fake_backend_round_trip_and_clear_old_config_field(self):
        store = ApiKeyStore(self.config, backend=FakeDPAPI())
        store.migrate_legacy_config()
        self.assertEqual(store.read(), "temporary-test-secret")
        saved = json.loads(self.config.read_text("utf-8"))
        self.assertNotIn("apiKey", saved)
        self.assertTrue(saved["apiKeyEncrypted"])

    @unittest.skipUnless(os.name == "nt", "native DPAPI requires Windows")
    def test_windows_dpapi_real_round_trip(self):
        backend = WindowsDPAPI()
        clear = b"temporary-dpapi-test-value"
        blob = backend.protect(clear)
        self.assertNotEqual(blob, clear)
        self.assertEqual(backend.unprotect(blob), clear)

    @unittest.skipIf(os.name == "nt", "DPAPI is available on Windows")
    def test_non_windows_does_not_offer_plaintext_fallback(self):
        with self.assertRaises(UnsupportedPlatformError):
            ApiKeyStore(self.config).migrate_legacy_config()
        self.assertIn("temporary-test-secret", self.config.read_text("utf-8"))

    def test_decryption_failure_keeps_ciphertext_and_does_not_write_plaintext(self):
        config = json.loads(self.config.read_text("utf-8"))
        config.pop("apiKey")
        config["apiKeyEncrypted"] = "bm90LWEtcmVhbC1ibG9i"
        config["apiKeyEndpoint"] = config["baseURL"]
        self.config.write_text(json.dumps(config), encoding="utf-8")
        store = ApiKeyStore(self.config, backend=BrokenDPAPI())
        with self.assertRaises(DecryptionError):
            store.read()
        self.assertIn("apiKeyEncrypted", json.loads(self.config.read_text("utf-8")))
        self.assertNotIn("temporary-test-secret", self.config.read_text("utf-8"))

    def test_failed_migration_verification_preserves_legacy_config(self):
        original = self.config.read_bytes()
        store = ApiKeyStore(self.config, backend=BrokenDPAPI())
        with self.assertRaises(DecryptionError):
            store.migrate_legacy_config()
        self.assertEqual(self.config.read_bytes(), original)
        self.assertFalse((self.root / "api_key.dpapi").exists())

    def test_failed_atomic_config_replace_keeps_legacy_config_recoverable(self):
        from replay_companion.security import api_keys
        original = self.config.read_bytes()
        store = ApiKeyStore(self.config, backend=FakeDPAPI())
        with patch.object(api_keys, "_atomic_json", side_effect=OSError("simulated disk error")):
            with self.assertRaises(OSError):
                store.migrate_legacy_config()
        self.assertEqual(self.config.read_bytes(), original)

    def test_endpoint_change_never_returns_saved_key(self):
        store = ApiKeyStore(self.config, backend=FakeDPAPI())
        store.migrate_legacy_config()
        with self.assertRaises(EndpointMismatchError):
            store.read(endpoint="https://new.example.test/v1")
        status = store.public_status("https://new.example.test/v1")
        self.assertFalse(status["endpointMatches"])
        self.assertNotIn("apiKey", status)

    def test_update_and_delete(self):
        store = ApiKeyStore(self.config, backend=FakeDPAPI())
        store.migrate_legacy_config()
        store.save("updated-test-secret")
        self.assertEqual(store.read(), "updated-test-secret")
        store.delete()
        self.assertFalse(store.has_key())

    def test_missing_endpoint_fails_without_changing_legacy_config(self):
        config = {"apiKey": "temporary-test-secret"}
        self.config.write_text(json.dumps(config), encoding="utf-8")
        before = self.config.read_bytes()
        with self.assertRaises(ApiKeyStoreError):
            ApiKeyStore(self.config, backend=FakeDPAPI()).migrate_legacy_config()
        self.assertEqual(self.config.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
