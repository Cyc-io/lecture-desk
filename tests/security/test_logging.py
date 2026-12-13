import json
import tempfile
import unittest
from pathlib import Path

from replay_companion.security.logging import get_structured_logger, sanitize_data, sanitize_text


class SecureLoggingTests(unittest.TestCase):
    def test_text_redacts_authorization_signed_urls_paths_and_api_tokens(self):
        text = "Authorization: Bearer abc123 https://example.test/file?X-Amz-Signature=secret C:\\Users\\alice\\profile sk-1234567890123456"
        result = sanitize_text(text)
        for secret in ("abc123", "secret", "C:\\Users\\alice", "sk-1234567890123456"):
            self.assertNotIn(secret, result)

    def test_data_redacts_private_fields_and_student_identifiers(self):
        result = sanitize_data({"apiKey": "sample", "student_account": "student-123", "transcript": "lecture words", "safe": 2})
        encoded = json.dumps(result)
        for secret in ("sample", "student-123", "lecture words"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(result["safe"], 2)

    def test_structured_logger_keeps_task_id_and_filters_sensitive_details(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = get_structured_logger("security-test", directory, task_id="task-7")
            logger.info("operation complete", extra={"details": {"cookie": "session-secret", "transcript": "private text", "count": 3}})
            handler = logger.logger.handlers[0] if hasattr(logger, "logger") else logger.handlers[0]
            handler.flush()
            path = Path(directory) / "security-test.jsonl"
            record = json.loads(path.read_text("utf-8"))
            self.assertEqual(record["task_id"], "task-7")
            self.assertNotIn("session-secret", path.read_text("utf-8"))
            self.assertNotIn("private text", path.read_text("utf-8"))
            self.assertEqual(record["details"]["count"], 3)
            for item in list(logger.logger.handlers if hasattr(logger, "logger") else logger.handlers):
                item.close()

    def test_raw_model_request_body_is_redacted(self):
        self.assertEqual(sanitize_text('{"messages":[{"content":"student transcript"}]}'), "<redacted:private-content>")

    def test_browser_debug_connection_and_extended_sensitive_fields_are_redacted(self):
        connection_id = "browser-secret-identifier"
        text = f"DevTools listening on ws://127.0.0.1:9222/devtools/browser/{connection_id}"
        result = sanitize_text(text)
        self.assertNotIn(connection_id, result)
        structured = sanitize_data({"providerApiKey": "sample-key", "Set-Cookie": "session-cookie"})
        self.assertEqual(structured["providerApiKey"], "<redacted>")
        self.assertEqual(structured["Set-Cookie"], "<redacted>")
        self.assertNotIn("sample-key", sanitize_text("providerApiKey=sample-key"))
        self.assertNotIn("protected-blob", json.dumps(sanitize_data({"apiKeyEncrypted": "protected-blob"})))
        self.assertNotIn("slide content", json.dumps(sanitize_data({"slides": "slide content"})))


if __name__ == "__main__":
    unittest.main()
