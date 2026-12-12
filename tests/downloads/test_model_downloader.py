import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path

import httpx

from replay_companion.downloads import (
    DownloadControl, DownloadError, DownloadIntegrityError, DownloadLockError,
    DownloadSpec, ModelDownloader,
)


HOST = "models.example.test"
URL = f"https://{HOST}/model.onnx"


def make_spec(path, payload, *, expected_size=None, replace_existing=False):
    return DownloadSpec("model.onnx", Path(path), (URL,), hashlib.sha256(payload).hexdigest(),
                        expected_size=expected_size if expected_size is not None else len(payload),
                        trusted_hosts=(HOST,), replace_existing=replace_existing)


def response(request, content, *, status=200, headers=None):
    values = {"content-length": str(len(content)), "etag": '"stable-v1"'}
    values.update(headers or {})
    return httpx.Response(status, headers=values, content=content, request=request)


class BrokenStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"abc"
        raise httpx.ReadError("simulated disconnect")


class DownloaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_download_verifies_sha256_and_emits_progress(self):
        payload = b"verified model bytes"
        reports = []
        transport = httpx.MockTransport(lambda request: response(request, payload))
        result = ModelDownloader(transport=transport, free_space_reserve=0).download(
            make_spec(self.root / "model.onnx", payload), progress=reports.append)
        self.assertEqual(result.sha256, hashlib.sha256(payload).hexdigest())
        self.assertEqual(result.path.read_bytes(), payload)
        self.assertTrue(any(item.percent == 100 for item in reports))
        self.assertTrue(all(item.source_host == HOST for item in reports))

    def test_falls_back_to_next_explicitly_trusted_source(self):
        payload = b"fallback model"
        backup_host = "backup.example.test"
        backup_url = f"https://{backup_host}/model.onnx"
        destination = self.root / "model.onnx"
        observed = []

        def handler(request):
            observed.append(request.url.host)
            self.assertEqual(request.headers.get("accept-encoding"), "identity")
            if request.url.host == HOST:
                return response(request, b"", status=503)
            return response(request, payload)

        spec = DownloadSpec("model.onnx", destination, (URL, backup_url),
                            hashlib.sha256(payload).hexdigest(), len(payload),
                            trusted_hosts=(HOST, backup_host))
        result = ModelDownloader(transport=httpx.MockTransport(handler), retries=0,
                                 free_space_reserve=0).download(spec)
        self.assertEqual(observed, [HOST, backup_host])
        self.assertEqual(result.source_host, backup_host)
        self.assertEqual(destination.read_bytes(), payload)

    def test_resumes_with_range_and_if_range_validator(self):
        payload = b"abcdef"
        destination = self.root / "model.onnx"
        part = destination.with_name(destination.name + ".part")
        metadata = destination.with_name(destination.name + ".part.json")
        part.write_bytes(b"abc")
        metadata.write_text(json.dumps({"source": URL, "validator": '"stable-v1"'}), encoding="utf-8")

        def handler(request):
            self.assertEqual(request.headers.get("range"), "bytes=3-")
            self.assertEqual(request.headers.get("if-range"), '"stable-v1"')
            return response(request, b"def", status=206,
                            headers={"content-range": "bytes 3-5/6", "content-length": "3"})

        result = ModelDownloader(transport=httpx.MockTransport(handler), retries=0,
                                 free_space_reserve=0).download(make_spec(destination, payload))
        self.assertEqual(result.path.read_bytes(), payload)
        self.assertFalse(part.exists())

    def test_server_ignoring_range_restarts_without_duplicate_bytes(self):
        payload = b"complete"
        destination = self.root / "model.onnx"
        part = destination.with_name(destination.name + ".part")
        meta = destination.with_name(destination.name + ".part.json")
        part.write_bytes(b"old-")
        meta.write_text(json.dumps({"source": URL, "validator": '"old"'}), encoding="utf-8")

        def handler(request):
            self.assertEqual(request.headers.get("range"), "bytes=4-")
            return response(request, payload, status=200)

        result = ModelDownloader(transport=httpx.MockTransport(handler), retries=0,
                                 free_space_reserve=0).download(make_spec(destination, payload))
        self.assertEqual(result.path.read_bytes(), payload)

    def test_interrupted_transfer_resumes_on_retry(self):
        payload = b"abcdef"
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(200, headers={"content-length": "6", "etag": '"stable-v1"'},
                                      stream=BrokenStream(), request=request)
            self.assertEqual(request.headers.get("range"), "bytes=2-")
            return response(request, b"cdef", status=206,
                            headers={"content-range": "bytes 2-5/6", "content-length": "4"})

        destination = self.root / "model.onnx"
        result = ModelDownloader(transport=httpx.MockTransport(handler), retries=1, chunk_size=2,
                                 free_space_reserve=0).download(make_spec(destination, payload))
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.path.read_bytes(), payload)

    def test_416_with_complete_matching_partial_file_finishes_atomically(self):
        payload = b"complete"
        destination = self.root / "model.onnx"
        part = destination.with_name(destination.name + ".part")
        meta = destination.with_name(destination.name + ".part.json")
        part.write_bytes(payload)
        meta.write_text(json.dumps({"source": URL, "validator": '"stable-v1"'}), encoding="utf-8")
        transport = httpx.MockTransport(lambda request: response(request, b"", status=416))
        result = ModelDownloader(transport=transport, retries=0, free_space_reserve=0).download(make_spec(destination, payload))
        self.assertEqual(result.path.read_bytes(), payload)

    def test_bad_hash_never_replaces_destination(self):
        payload = b"right"
        destination = self.root / "model.onnx"
        spec = make_spec(destination, payload)
        wrong = b"wrong"
        transport = httpx.MockTransport(lambda request: response(request, wrong))
        with self.assertRaises(DownloadError):
            ModelDownloader(transport=transport, retries=0, free_space_reserve=0).download(spec)
        self.assertFalse(destination.exists())

    def test_mismatched_existing_model_is_preserved_without_opt_in(self):
        destination = self.root / "model.onnx"
        destination.write_bytes(b"existing model")
        payload = b"new model"
        requested = []
        transport = httpx.MockTransport(lambda request: requested.append(request))
        with self.assertRaises(DownloadError):
            ModelDownloader(transport=transport, retries=0, free_space_reserve=0).download(
                make_spec(destination, payload))
        self.assertEqual(destination.read_bytes(), b"existing model")
        self.assertEqual(requested, [])

    def test_explicit_replace_allows_verified_model_update(self):
        destination = self.root / "model.onnx"
        destination.write_bytes(b"existing model")
        payload = b"new model"
        spec = make_spec(destination, payload, replace_existing=True)
        transport = httpx.MockTransport(lambda request: response(request, payload))
        ModelDownloader(transport=transport, retries=0, free_space_reserve=0).download(spec)
        self.assertEqual(destination.read_bytes(), payload)

    def test_untrusted_sources_and_query_urls_are_rejected(self):
        with self.assertRaises(ValueError):
            DownloadSpec("x", self.root / "x", ("https://evil.test/file",), "0" * 64,
                         trusted_hosts=(HOST,))
        with self.assertRaises(ValueError):
            DownloadSpec("x", self.root / "x", (URL + "?token=secret",), "0" * 64,
                         trusted_hosts=(HOST,))

    def test_offline_import_is_verified_and_preserves_source(self):
        payload = b"offline-model"
        source = self.root / "selected-model.bin"
        source.write_bytes(payload)
        destination = self.root / "cache" / "model.onnx"
        result = ModelDownloader(free_space_reserve=0).import_file(source, make_spec(destination, payload))
        self.assertEqual(result.path.read_bytes(), payload)
        self.assertEqual(source.read_bytes(), payload)

    def test_offline_import_does_not_replace_existing_model_without_opt_in(self):
        source = self.root / "selected-model.bin"
        destination = self.root / "cache" / "model.onnx"
        source.write_bytes(b"new model")
        destination.parent.mkdir()
        destination.write_bytes(b"existing model")
        with self.assertRaises(DownloadError):
            ModelDownloader(free_space_reserve=0).import_file(source, make_spec(destination, b"new model"))
        self.assertEqual(source.read_bytes(), b"new model")
        self.assertEqual(destination.read_bytes(), b"existing model")

    def test_duplicate_download_lock_rejects_second_worker(self):
        entered = threading.Event()
        release = threading.Event()
        payload = b"locked"

        def handler(request):
            entered.set()
            release.wait(3)
            return response(request, payload)

        destination = self.root / "model.onnx"
        downloader = ModelDownloader(transport=httpx.MockTransport(handler), retries=0,
                                     lock_timeout=0, free_space_reserve=0)
        spec = make_spec(destination, payload)
        errors = []

        def worker():
            try:
                downloader.download(spec)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertTrue(entered.wait(2))
        with self.assertRaises(DownloadLockError):
            downloader.download(spec)
        release.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(destination.read_bytes(), payload)

    def test_cancelled_control_stops_before_network(self):
        control = DownloadControl()
        control.cancel()
        called = []
        downloader = ModelDownloader(transport=httpx.MockTransport(lambda request: called.append(request)), retries=0)
        with self.assertRaises(DownloadError):
            downloader.download(make_spec(self.root / "model.onnx", b"x"), control=control)
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
