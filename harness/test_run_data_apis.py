import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from requests.exceptions import ConnectionError as RequestsConnectionError, ConnectTimeout, ReadTimeout
from urllib3.exceptions import ReadTimeoutError

from harness import run_data_apis


class RetryTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(run_data_apis, "RAW_OVERRIDE", Path(directory)))
        self.case = {"candidate_id": "1", "company_name": "Example", "company_domain": "example.com"}
        self.path = run_data_apis.cell_path("apollo", "example.com")

    def run_attempt(self, outcome):
        call = Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=outcome)
        with patch.dict(run_data_apis.PROVIDERS, {"apollo": ((), call)}):
            counts = run_data_apis.run_provider("apollo", [self.case], set(), False, False)
        call.assert_called_once_with("example.com")
        self.assertEqual(counts["failed"], 1)
        return json.loads(self.path.read_text())

    def test_http_failures_keep_scoring_class(self):
        for code, status, error_class in (
            (400, "http_error", "vendor"),
            (401, "auth_error", "ours"),
            (402, "payment_required", "ours"),
            (403, "auth_error", "ours"),
            (408, "timeout", "vendor"),
            (429, "rate_limited", "ours"),
            (503, "server_error", "vendor"),
        ):
            with self.subTest(code=code):
                self.path.unlink(missing_ok=True)
                row = self.run_attempt({"http_status": code, "response": {}})
                self.assertEqual((row["status"], row["error_class"]), (status, error_class))
                self.assertEqual(row["failure_reason"], f"HTTP {code}")
                self.assertEqual(row["normalized"], {})
                self.assertEqual(run_data_apis.retryable(self.path, {"timeout"}, False), error_class == "ours" or code == 408)
                self.assertEqual(run_data_apis.retryable(self.path, set(), False), error_class == "ours")

    def test_transport_retries_do_not_select_code_errors(self):
        for error, status in (
            (ReadTimeout("read timed out"), "timeout"),
            (ConnectTimeout("connect timed out"), "timeout"),
            (RequestsConnectionError(ReadTimeoutError(None, "/", "read timed out")), "timeout"),
            (RequestsConnectionError("ConnectionResetError"), "transport_error"),
            (ConnectionResetError("connection reset"), "transport_error"),
            (ValueError("adapter bug"), "error"),
        ):
            with self.subTest(error=error):
                self.path.unlink(missing_ok=True)
                row = self.run_attempt(error)
                self.assertEqual(row["status"], status)
                self.assertEqual(row["error_class"], "vendor")
                self.assertFalse(run_data_apis.retryable(self.path, set(), False))
                self.assertFalse(run_data_apis.retryable(self.path, set(), True))
                for selected in ("timeout", "transport_error", "error"):
                    self.assertEqual(run_data_apis.retryable(self.path, {selected}, True), selected == status)

    def test_saved_dns_failures_can_still_be_retried(self):
        for status in ("error", "transport_error"):
            for reason in ("ConnectionError: NameResolutionError", "ConnectionError: Network is unreachable"):
                with self.subTest(status=status, reason=reason):
                    run_data_apis.atomic_json(self.path, {"status": status, "failure_reason": reason})
                    self.assertFalse(run_data_apis.retryable(self.path, set(), False))
                    self.assertTrue(run_data_apis.retryable(self.path, set(), True))
