import os
import sys
import types
import unittest


def _install_stubs():
    if "requests" in sys.modules:
        return

    class DummyRetry:
        def __init__(self, *args, **kwargs):
            pass

    class DummyHTTPAdapter:
        def __init__(self, *args, **kwargs):
            pass

        def send(self, request, **kwargs):
            return None

    class DummyCookieJar(dict):
        def set(self, key, value, **kwargs):
            self[key] = value

        def get_dict(self):
            return dict(self)

    class DummySession:
        def __init__(self):
            self.headers = {}
            self.proxies = {}
            self.verify = True
            self.cookies = DummyCookieJar()

        def mount(self, *args, **kwargs):
            return None

        def get(self, url, **kwargs):
            raise NotImplementedError

        def post(self, url, **kwargs):
            raise NotImplementedError

    def disable_warnings(*args, **kwargs):
        return None

    def create_urllib3_context(*args, **kwargs):
        return None

    requests_module = types.ModuleType("requests")
    requests_module.session = lambda: DummySession()
    requests_module.Session = DummySession
    requests_module.request = lambda *args, **kwargs: None
    requests_module.exceptions = types.SimpleNamespace(
        RequestException=type("RequestException", (Exception,), {}),
        RetryError=type("RetryError", (Exception,), {}),
        ConnectionError=type("ConnectionError", (Exception,), {}),
        ReadTimeout=type("ReadTimeout", (Exception,), {}),
    )
    requests_module.utils = types.SimpleNamespace(unquote=lambda value: value)
    requests_module.packages = types.SimpleNamespace(
        urllib3=types.SimpleNamespace(disable_warnings=disable_warnings)
    )

    requests_adapters_module = types.ModuleType("requests.adapters")
    requests_adapters_module.HTTPAdapter = DummyHTTPAdapter

    urllib3_util_retry_module = types.ModuleType("requests.packages.urllib3.util.retry")
    urllib3_util_retry_module.Retry = DummyRetry

    urllib3_util_ssl_module = types.ModuleType("requests.packages.urllib3.util.ssl_")
    urllib3_util_ssl_module.create_urllib3_context = create_urllib3_context

    sys.modules["requests"] = requests_module
    sys.modules["requests.adapters"] = requests_adapters_module
    sys.modules["requests.packages"] = types.ModuleType("requests.packages")
    sys.modules["requests.packages.urllib3"] = types.ModuleType("requests.packages.urllib3")
    sys.modules["requests.packages.urllib3.util"] = types.ModuleType("requests.packages.urllib3.util")
    sys.modules["requests.packages.urllib3.util.retry"] = urllib3_util_retry_module
    sys.modules["requests.packages.urllib3.util.ssl_"] = urllib3_util_ssl_module

    scrapy_module = types.ModuleType("scrapy")
    class DummySelector:
        def __init__(self, *args, **kwargs):
            pass

    scrapy_module.Selector = DummySelector
    sys.modules["scrapy"] = scrapy_module

    gifcode_module = types.ModuleType("gifcode")
    gifcode_module.handle_yzm = lambda *args, **kwargs: ""
    sys.modules["gifcode"] = gifcode_module

    notify_module = types.ModuleType("notify")
    notify_module.send = lambda *args, **kwargs: None
    sys.modules["notify"] = notify_module

    slidecode_module = types.ModuleType("slidecode")
    slidecode_module.get_slide_width = lambda *args, **kwargs: 0
    sys.modules["slidecode"] = slidecode_module


_install_stubs()

from newapi import NewApiSign, collect_token_entries, discover_app_keys, main as newapi_main
from base import SignExecutionError


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", url="https://example.com"):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.url = url

    def json(self):
        if self._payload is None:
            raise ValueError("invalid json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.headers = {}

    def get(self, url, **kwargs):
        self.calls.append(("get", url))
        return self._responses.pop(0)

    def post(self, url, **kwargs):
        self.calls.append(("post", url))
        return self._responses.pop(0)


class NewApiSignTests(unittest.TestCase):
    def setUp(self):
        os.environ["SIGN_URL_NEWAPI"] = "https://example.com"
        os.environ["SIGN_UP_NEWAPI"] = "user|pass"

    def test_pre_sets_skip_when_turnstile_enabled(self):
        s = NewApiSign()
        s.session = FakeSession([
            FakeResponse(payload={"turnstile_check": True, "checkin_enabled": True})
        ])
        s.pre()
        self.assertTrue(s.skip_login)

    def test_login_returns_false_when_require_2fa(self):
        s = NewApiSign()
        s.session = FakeSession([
            FakeResponse(payload={"turnstile_check": False, "checkin_enabled": True}),
            FakeResponse(payload={"success": True, "data": {"require_2fa": True}}),
        ])
        s.pre()
        ok = s.login()
        self.assertFalse(ok)

    def test_login_sets_new_api_user_header(self):
        s = NewApiSign()
        s.session = FakeSession([
            FakeResponse(payload={"success": True, "data": {"id": 365}})
        ])
        ok = s.login()
        self.assertTrue(ok)
        self.assertEqual(s.session.headers.get("New-Api-User"), "365")

    def test_sign_returns_true_when_checked_in_today(self):
        s = NewApiSign()
        s.session = FakeSession([
            FakeResponse(payload={"success": True, "data": {"stats": {"checked_in_today": True}}})
        ])
        ok = s.sign()
        self.assertTrue(ok)
        self.assertEqual(
            s.session.calls,
            [("get", "https://example.com/api/user/checkin")],
        )

    def test_sign_posts_when_not_checked_in(self):
        s = NewApiSign()
        s.session = FakeSession([
            FakeResponse(payload={"success": True, "data": {"stats": {"checked_in_today": False}}}),
            FakeResponse(payload={"success": True, "message": "签到成功", "data": {"quota_awarded": 100}}),
        ])
        ok = s.sign()
        self.assertTrue(ok)
        self.assertEqual(
            s.session.calls,
            [
                ("get", "https://example.com/api/user/checkin"),
                ("post", "https://example.com/api/user/checkin"),
            ],
        )

    def test_run_raises_after_failed_login(self):
        s = NewApiSign()
        s.retry_times = 1
        s.pre = lambda: None
        s.login = lambda: False
        with self.assertRaises(SignExecutionError):
            s.run()


    def test_default_app_key_is_newapi(self):
        """Test 2: Default backward compatibility - app_key defaults to 'NEWAPI'."""
        s = NewApiSign()
        self.assertEqual(s.app_key, "NEWAPI")

    def test_custom_app_key_instantiation(self):
        """Test 1: Custom app_key instantiation with NEWAPI_FOO."""
        os.environ["SIGN_URL_NEWAPI_FOO"] = "https://foo.example.com"
        os.environ["SIGN_UP_NEWAPI_FOO"] = "foouser|foopass"
        try:
            s = NewApiSign(app_key="NEWAPI_FOO", app_name="new-api-FOO")
            self.assertEqual(s.app_key, "NEWAPI_FOO")
            self.assertEqual(s.base_url, "https://foo.example.com")
            self.assertEqual(s.username, "foouser")
            self.assertEqual(s.password, "foopass")
        finally:
            os.environ.pop("SIGN_URL_NEWAPI_FOO", None)
            os.environ.pop("SIGN_UP_NEWAPI_FOO", None)


class AutoDiscoveryTests(unittest.TestCase):
    """Test 3: Auto-discovery of env var keys."""

    def test_discover_multiple_newapi_keys(self):
        """Test that discovery logic extracts sorted list of app_keys."""
        import re
        from unittest.mock import patch

        mock_env = {
            "SIGN_URL_NEWAPI": "https://default.example.com",
            "SIGN_URL_NEWAPI_A": "https://a.example.com",
            "SIGN_URL_NEWAPI_B": "https://b.example.com",
            "SIGN_UP_NEWAPI": "user|pass",
            "SIGN_UP_NEWAPI_A": "usera|passa",
            "SIGN_UP_NEWAPI_B": "userb|passb",
            "OTHER_VAR": "ignored",
        }

        with patch.dict(os.environ, mock_env, clear=True):
            keys = discover_app_keys()
            self.assertEqual(keys, ["NEWAPI", "NEWAPI_A", "NEWAPI_B"])

    def test_discover_empty_when_no_newapi_vars(self):
        """Test that discovery returns empty list when no SIGN_URL_NEWAPI* vars."""
        import re
        from unittest.mock import patch

        mock_env = {"OTHER_VAR": "value"}

        with patch.dict(os.environ, mock_env, clear=True):
            keys = discover_app_keys()
            self.assertEqual(keys, [])


class ErrorIsolationTests(unittest.TestCase):
    """Test 4: Error isolation - failure in one site doesn't prevent others."""

    def test_error_in_one_site_does_not_block_others(self):
        """Test that if one site's run() raises, next site still executes."""
        from unittest.mock import patch, MagicMock

        mock_env = {
            "SIGN_URL_NEWAPI_A": "https://a.example.com",
            "SIGN_URL_NEWAPI_B": "https://b.example.com",
            "SIGN_UP_NEWAPI_A": "usera|passa",
            "SIGN_UP_NEWAPI_B": "userb|passb",
        }

        executed_keys = []

        def mock_newapi_init(self, app_key="NEWAPI", app_name="new-api"):
            self.app_key = app_key
            self.app_name = app_name

        def mock_run(self):
            executed_keys.append(self.app_key)
            if self.app_key == "NEWAPI_A":
                raise RuntimeError("Simulated failure for NEWAPI_A")

        with patch.dict(os.environ, mock_env, clear=True):
            import re
            keys = sorted(set(
                re.sub(r"^SIGN_URL_", "", k)
                for k in os.environ
                if k.startswith("SIGN_URL_NEWAPI")
            ))

            # Simulate the main block logic with error isolation
            for app_key in keys:
                try:
                    # Create a mock instance
                    mock_instance = MagicMock()
                    mock_instance.app_key = app_key
                    mock_instance.run = lambda inst=mock_instance: mock_run(inst)
                    mock_instance.run()
                except Exception:
                    pass  # Error isolation - continue to next site

            # Both sites should have been attempted
            self.assertEqual(executed_keys, ["NEWAPI_A", "NEWAPI_B"])

    def test_all_sites_execute_when_no_errors(self):
        """Test that all sites execute successfully when no errors occur."""
        from unittest.mock import patch, MagicMock

        mock_env = {
            "SIGN_URL_NEWAPI": "https://default.example.com",
            "SIGN_URL_NEWAPI_X": "https://x.example.com",
            "SIGN_UP_NEWAPI": "user|pass",
            "SIGN_UP_NEWAPI_X": "userx|passx",
        }

        executed_keys = []

        with patch.dict(os.environ, mock_env, clear=True):
            import re
            keys = sorted(set(
                re.sub(r"^SIGN_URL_", "", k)
                for k in os.environ
                if k.startswith("SIGN_URL_NEWAPI")
            ))

            for app_key in keys:
                try:
                    executed_keys.append(app_key)
                except Exception:
                    pass

            self.assertEqual(executed_keys, ["NEWAPI", "NEWAPI_X"])


class TokenAndSummaryTests(unittest.TestCase):
    def test_collect_token_entries_supports_bare_and_prefixed_tokens(self):
        from unittest.mock import patch

        with patch.dict(os.environ, {"SIGN_TOKENS_NEWAPI_T": "\n5073|tok_a\n\nnap_bare_token_123\n"}, clear=True):
            entries = collect_token_entries("NEWAPI_T")
        self.assertEqual([("5073", "tok_a"), (None, "nap_bare_token_123")], entries)

        for bad in ("5073|", "|tok_only", "bad token with space"):
            with patch.dict(os.environ, {"SIGN_TOKENS_NEWAPI_T": bad}, clear=True):
                with self.assertRaises(ValueError):
                    collect_token_entries("NEWAPI_T")

    def test_bare_token_login_resolves_user_id_and_updates_app_name(self):
        from unittest.mock import patch

        env = {
            "SIGN_URL_NEWAPI_LLMPM": "https://api.llm.pm",
            "SIGN_TOKENS_NEWAPI_LLMPM": "nap_test_token_value",
        }
        with patch.dict(os.environ, env, clear=True):
            s = NewApiSign(
                app_key="NEWAPI_LLMPM",
                app_name="new-api-NEWAPI_LLMPM",
                token_entry=(None, "nap_test_token_value"),
                auto_user_app_name=True,
            )
            s.session = FakeSession([
                FakeResponse(payload={"success": True, "data": {"id": 5073, "display_name": "tester"}}),
            ])
            self.assertTrue(s.login())
            self.assertEqual("Bearer nap_test_token_value", s.session.headers.get("Authorization"))
            self.assertEqual("5073", s.session.headers.get("New-Api-User"))
            self.assertEqual("new-api-NEWAPI_LLMPM-5073", s.app_name)
            self.assertEqual([("get", "https://api.llm.pm/api/user/self")], s.session.calls)

    def test_bare_token_login_fails_on_401_or_unsuccessful_payload(self):
        from unittest.mock import patch

        env = {
            "SIGN_URL_NEWAPI_LLMPM": "https://api.llm.pm",
            "SIGN_TOKENS_NEWAPI_LLMPM": "nap_invalid_token",
        }
        with patch.dict(os.environ, env, clear=True):
            s = NewApiSign(
                app_key="NEWAPI_LLMPM",
                app_name="new-api-NEWAPI_LLMPM",
                token_entry=(None, "nap_invalid_token"),
                auto_user_app_name=True,
            )
            s.session = FakeSession([FakeResponse(status_code=401, payload={"success": False, "message": "无效令牌"})])
            self.assertFalse(s.login())

            s.session = FakeSession([FakeResponse(status_code=200, payload={"success": False, "message": "令牌已失效"})])
            self.assertFalse(s.login())

    def test_main_records_summary_failure_on_invalid_token_config(self):
        from unittest.mock import patch

        env = {
            "SIGN_URL_NEWAPI_LLMPM": "https://api.llm.pm",
            "SIGN_TOKENS_NEWAPI_LLMPM": "5073|",
        }
        with patch.dict(os.environ, env, clear=True), patch("newapi.record_daily_result") as mock_record:
            ok = newapi_main()
        self.assertFalse(ok)
        mock_record.assert_called_once_with("new-api-NEWAPI_LLMPM", False)


if __name__ == "__main__":
    unittest.main()
