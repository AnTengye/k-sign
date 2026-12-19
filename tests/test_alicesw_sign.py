import base64
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

import requests

import alicesw
from base import SignExecutionError


PNG_1X1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")
CAPTCHA_DATA_URI = f"data:image/png;base64,{PNG_1X1}"


def make_jwt(token_type="access", exp_offset=3600, user_id=51346):
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode("ascii").rstrip("=")
    payload_bytes = json.dumps(
        {
            "user_id": user_id,
            "token_type": token_type,
            "exp": int(time.time()) + exp_offset,
        }
    ).encode("utf-8")
    payload = base64.urlsafe_b64encode(payload_bytes).decode("ascii").rstrip("=")
    return f"{header}.{payload}.sig"


def make_response(payload=None, status=200, text=""):
    def parse():
        if payload is None:
            raise ValueError("not JSON")
        return payload

    return types.SimpleNamespace(status_code=status, text=text, json=parse)


def exp_payload(read_gained=0, read_cap=50, today_total=0, level=1, current_exp=25):
    return make_response(
        {
            "code": 200,
            "message": "success",
            "data": {
                "level": {
                    "current_level": level,
                    "current_exp": current_exp,
                    "next_level_exp": 100,
                },
                "today": {
                    "gained": today_total,
                    "read_gained": read_gained,
                    "read_cap": read_cap,
                    "read_remaining": max(0, read_cap - read_gained),
                },
                "rules": [
                    {"reason": "daily_login", "amount": 10},
                    {"reason": "read_chapter", "amount": 5, "daily_cap": read_cap},
                    {"reason": "share_book", "amount": 5, "daily_cap": 15},
                ],
            },
        }
    )


def logs_payload(items):
    return make_response(
        {
            "code": 200,
            "message": "success",
            "data": {
                "items": items,
                "total": len(items),
                "page": 1,
                "page_size": 50,
                "days": 30,
            },
        }
    )


class FakeSession:
    def __init__(self, expected):
        self.expected = list(expected)
        self.calls = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        if not self.expected:
            raise AssertionError(f"Unexpected {method} {url}")
        want_method, want_target, result = self.expected.pop(0)
        parsed = urlparse(url)
        actual = url if want_target.startswith("http") else parsed.path
        if (method, actual) != (want_method, want_target):
            raise AssertionError(f"Expected {want_method} {want_target}, got {method} {actual}")
        self.calls.append((method, url, kwargs))
        if isinstance(result, Exception):
            raise result
        if callable(result):
            return result(self, method, url, **kwargs)
        return result

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def put(self, url, **kwargs):
        return self.request("PUT", url, **kwargs)


class AliceSwSignTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.today = alicesw._shanghai_today()
        self.ts = f"{self.today}T08:24:00+08:00"
        env = patch.dict(
            os.environ,
            {
                "SIGN_UP_ALICESW": "reader@example.com|secret-pass-123",
                "SIGN_PROXY_ALICESW": "off",
                "SIGN_SUMMARY_DIR": str(self.folder),
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.signer = alicesw.AliceSwSign()
        self.signer.request_interval = 0

    def attach_session(self, expected):
        sess = FakeSession(expected)
        self.signer.session = sess
        return sess

    def test_full_daily_flow_login_read_50_share_15(self):
        access = make_jwt("access")
        refresh = make_jwt("refresh", exp_offset=7 * 86400)
        books = [
            {"id": 1001, "free_chapter_count": 12},
            {"id": 1002, "free_chapter_count": 5},
            {"id": 1003, "free_chapter_count": 3},
        ]
        chapters = [
            {"chapter_no": 5000 + i, "is_free": True, "status": "published"}
            for i in range(1, 13)
        ]

        expected = [
            # Password login with captcha
            ("POST", "/api/v1/auth/captcha", make_response({"code": 200, "data": {"captcha_id": "cid1", "image": CAPTCHA_DATA_URI}})),
            ("POST", "/api/v1/auth/login", make_response({
                "code": 200,
                "data": {
                    "tokens": {"access_token": access, "refresh_token": refresh},
                    "user": {"id": 51346, "nickname": "alice-reader"},
                },
            })),
            # daily_login_task readback -> +10 verified
            ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=0, today_total=10, current_exp=35)),
            ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
            ])),
            # read_chapters_task -> 10 chapters
            ("GET", "/api/v1/books", make_response({"code": 200, "data": {"books": books}})),
            ("GET", "/api/v1/books/1001/chapters", make_response({"code": 200, "data": chapters})),
            *[
                ("GET", f"/api/v1/chapters/{5000 + i}", make_response({"code": 200, "data": {"can_read": True, "content": "ok"}}))
                for i in range(1, 11)
            ],
            # batch readback after 10 chapters -> 50/50 complete!
            ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=50, today_total=60, current_exp=85)),
            ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
            ])),
            # share_books_task -> 3 distinct books
            ("POST", "/api/v1/books/1001/share", make_response({"data": {"exp_gained": 5, "leveled_up": False, "new_level": 1}})),
            ("POST", "/api/v1/books/1002/share", make_response({"data": {"exp_gained": 5, "leveled_up": False, "new_level": 1}})),
            ("POST", "/api/v1/books/1003/share", make_response({"data": {"exp_gained": 5, "leveled_up": True, "new_level": 2}})),
            # final readback after share -> 15/15 complete!
            ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=50, today_total=75, level=2, current_exp=100)),
            ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                {"id": 4, "reason": "share_book", "amount": 5, "created_at": self.ts},
                {"id": 3, "reason": "share_book", "amount": 5, "created_at": self.ts},
                {"id": 2, "reason": "share_book", "amount": 5, "created_at": self.ts},
                {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
            ])),
        ]
        sess = self.attach_session(expected)

        with patch.object(self.signer, "_recognize_captcha", return_value="77v3"):
            self.assertTrue(self.signer.run())

        self.assertFalse(sess.expected)
        login_call = sess.calls[1][2]["json"]
        self.assertEqual("reader@example.com", login_call["email"])
        self.assertEqual("77v3", login_call["captcha_answer"])

        # Secrets must never appear in logs
        log_text = self.signer.log()
        self.assertNotIn("secret-pass-123", log_text)
        self.assertNotIn(access, log_text)
        self.assertNotIn(refresh, log_text)

        # Persisted state permissions & contents
        session_file = self.folder / "alicesw" / "session.json"
        self.assertTrue(session_file.is_file())
        self.assertEqual(0o600, stat.S_IMODE(session_file.stat().st_mode))
        saved = json.loads(session_file.read_text(encoding="utf-8"))
        self.assertEqual(10, len(saved["read_chapter_nos"]))
        self.assertEqual([1001, 1002, 1003], saved["shared_book_ids"])

    def test_already_completed_today_reuses_saved_session_without_writes(self):
        access = make_jwt("access")
        refresh = make_jwt("refresh", exp_offset=7 * 86400)
        self.signer._access_token = access
        self.signer._refresh_token = refresh
        self.signer._save_state()

        fresh = alicesw.AliceSwSign()
        fresh.request_interval = 0
        sess = FakeSession(
            [
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=50, today_total=75, level=2, current_exp=100)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                    {"id": 4, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    {"id": 3, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    {"id": 2, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
                ])),
            ]
        )
        fresh.session = sess

        with patch.object(fresh, "_recognize_captcha", side_effect=AssertionError("should not solve captcha")):
            self.assertTrue(fresh.run())
        self.assertEqual(2, len(sess.calls))

    def test_saved_session_from_yesterday_triggers_password_login_for_daily_exp(self):
        old_access = make_jwt("access", exp_offset=-10)
        old_refresh = make_jwt("refresh", exp_offset=7 * 86400)
        new_access = make_jwt("access")
        new_refresh = make_jwt("refresh", exp_offset=7 * 86400)
        self.signer._access_token = old_access
        self.signer._refresh_token = old_refresh
        self.signer._save_state()

        fresh = alicesw.AliceSwSign()
        fresh.request_interval = 0
        sess = FakeSession(
            [
                # Proactive refresh because access token expired
                ("POST", "/api/v1/auth/refresh", make_response({"code": 200, "data": {"access_token": new_access, "refresh_token": new_refresh}})),
                # Check today's exp -> daily_login not yet earned!
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=0, today_total=0)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                    {"id": 1, "reason": "daily_login", "amount": 10, "created_at": "2020-01-01T08:00:00+08:00"},
                ])),
                # Triggers password login to earn daily_login +10
                ("POST", "/api/v1/auth/captcha", make_response({"code": 200, "data": {"captcha_id": "cid2", "image": CAPTCHA_DATA_URI}})),
                ("POST", "/api/v1/auth/login", make_response({
                    "code": 200,
                    "data": {
                        "tokens": {"access_token": new_access, "refresh_token": new_refresh},
                        "user": {"id": 51346, "nickname": "alice-reader"},
                    },
                })),
            ]
        )
        fresh.session = sess

        with patch.object(fresh, "_recognize_captcha", return_value="82dy"):
            self.assertTrue(fresh.login())
        self.assertFalse(sess.expected)

    def test_wrong_password_fails_fast_without_retrying_captcha(self):
        sess = self.attach_session(
            [
                ("POST", "/api/v1/auth/captcha", make_response({"code": 200, "data": {"captcha_id": "cid1", "image": CAPTCHA_DATA_URI}})),
                ("POST", "/api/v1/auth/login", make_response({"code": 401, "error": "用户名或密码错误"}, status=401)),
            ]
        )
        with patch.object(self.signer, "_recognize_captcha", return_value="77v3"):
            with self.assertRaises(SignExecutionError):
                self.signer.run()
        self.assertEqual(2, len(sess.calls))
        self.assertIn("用户名或密码错误", self.signer.log())

    def test_captcha_invalid_retries_and_rate_limit_stops(self):
        sess = self.attach_session(
            [
                ("POST", "/api/v1/auth/captcha", make_response({"code": 200, "data": {"captcha_id": "cid1", "image": CAPTCHA_DATA_URI}})),
                ("POST", "/api/v1/auth/login", make_response({"code": 400, "message": "CAPTCHA_INVALID", "error": "图片验证码错误"}, status=400)),
                ("POST", "/api/v1/auth/captcha", make_response(status=429)),
            ]
        )
        with patch.object(self.signer, "_recognize_captcha", return_value="abcd"):
            self.assertFalse(self.signer.login())
        self.assertEqual(3, len(sess.calls))
        self.assertIn("429", self.signer.log())

    def test_token_only_mode_completes_read_and_share_but_flags_missing_daily_login(self):
        refresh = make_jwt("refresh", exp_offset=7 * 86400)
        access = make_jwt("access")
        with patch.dict(
            os.environ,
            {
                "SIGN_TOKEN_ALICESW": refresh,
                "SIGN_PROXY_ALICESW": "off",
                "SIGN_SUMMARY_DIR": str(self.folder),
            },
            clear=True,
        ):
            signer = alicesw.AliceSwSign()
            signer.request_interval = 0
            sess = FakeSession(
                [
                    ("POST", "/api/v1/auth/refresh", make_response({"code": 200, "data": {"access_token": access, "refresh_token": refresh}})),
                    ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=50, today_total=65)),
                    ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                        {"id": 3, "reason": "share_book", "amount": 5, "created_at": self.ts},
                        {"id": 2, "reason": "share_book", "amount": 5, "created_at": self.ts},
                        {"id": 1, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    ])),
                    # daily_login_task re-reads since daily_login == 0
                    ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=50, today_total=65)),
                    ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                        {"id": 3, "reason": "share_book", "amount": 5, "created_at": self.ts},
                        {"id": 2, "reason": "share_book", "amount": 5, "created_at": self.ts},
                        {"id": 1, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    ])),
                ]
            )
            signer.session = sess
            with self.assertRaises(SignExecutionError):
                signer.run()
            self.assertIn("每日登录：未完成", signer.log())
            self.assertIn("每日阅读：已完成", signer.log())
            self.assertIn("每日分享：已完成", signer.log())

    def test_mirror_failover_on_waf_html(self):
        access = make_jwt("access")
        refresh = make_jwt("refresh", exp_offset=7 * 86400)
        sess = self.attach_session(
            [
                # Primary mirror returns HTML WAF challenge instead of JSON
                ("POST", "https://www.alicesw.com/api/v1/auth/captcha", make_response(payload=None, status=200, text="<html>challenge</html>")),
                # Fallback mirror probe succeeds
                ("GET", "https://www.alicesw8.homes/api/v1/categories", make_response({"code": 200, "data": [{"id": 1}]})),
                # Retried captcha and login on alicesw8.homes
                ("POST", "https://www.alicesw8.homes/api/v1/auth/captcha", make_response({"code": 200, "data": {"captcha_id": "cid1", "image": CAPTCHA_DATA_URI}})),
                ("POST", "https://www.alicesw8.homes/api/v1/auth/login", make_response({
                    "code": 200,
                    "data": {
                        "tokens": {"access_token": access, "refresh_token": refresh},
                        "user": {"id": 51346, "nickname": "alice-reader"},
                    },
                })),
            ]
        )
        with patch.object(self.signer, "_recognize_captcha", return_value="77v3"):
            self.assertTrue(self.signer.login())
        self.assertEqual("https://www.alicesw8.homes", self.signer.base_url)
        self.assertFalse(sess.expected)

    def test_utc_timestamp_converts_to_shanghai_date(self):
        # 2026-12-09T17:00:00Z is 2026-12-10 01:00:00+08:00
        self.assertEqual("2026-12-10", alicesw._parse_shanghai_date("2026-12-09T17:00:00Z"))
        self.assertEqual("2026-12-10", alicesw._parse_shanghai_date("2026-12-10T11:44:45.39994+08:00"))

    def test_read_task_fails_if_server_readback_still_below_cap(self):
        self.signer._access_token = make_jwt("access")
        self.signer._cached_snapshot = {
            "today_date": self.today,
            "current_level": 1,
            "current_exp": 25,
            "next_level_exp": 100,
            "today_total_gained": 10,
            "daily_login_gained": 10,
            "daily_login_target": 10,
            "read_gained": 45,
            "read_cap": 50,
            "read_remaining": 5,
            "read_per_chapter": 5,
            "share_gained": 0,
            "share_cap": 15,
            "share_per_book": 5,
        }
        sess = self.attach_session(
            [
                ("GET", "/api/v1/books", make_response({"code": 200, "data": {"books": [{"id": 1001, "free_chapter_count": 1}]}})),
                ("GET", "/api/v1/books/1001/chapters", make_response({"code": 200, "data": [{"chapter_no": 9001, "is_free": True, "status": "published"}]})),
                ("GET", "/api/v1/chapters/9001", make_response({"code": 200, "data": {"can_read": True, "content": "ok"}})),
                # Server still says remaining=5 (did not credit!)
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=45, today_total=55)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([])),
                # Page 2 empty -> loop ends -> final readback still 45/50
                ("GET", "/api/v1/books", make_response({"code": 200, "data": {"books": []}})),
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=45, today_total=55)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([])),
            ]
        )
        self.assertFalse(self.signer.read_chapters_task())
        self.assertFalse(sess.expected)

    def test_read_task_fails_fast_on_reader_ticket_required(self):
        self.signer._access_token = make_jwt("access")
        self.signer._cached_snapshot = {
            "today_date": self.today,
            "current_level": 4,
            "current_exp": 625,
            "next_level_exp": 1000,
            "today_total_gained": 10,
            "daily_login_gained": 10,
            "daily_login_target": 10,
            "read_gained": 0,
            "read_cap": 50,
            "read_remaining": 50,
            "read_per_chapter": 5,
            "share_gained": 0,
            "share_cap": 15,
            "share_per_book": 5,
        }
        sess = self.attach_session(
            [
                ("GET", "/api/v1/books", make_response({"code": 200, "data": {"books": [{"id": 1001, "free_chapter_count": 3}]}})),
                ("GET", "/api/v1/books/1001/chapters", make_response({"code": 200, "data": [
                    {"chapter_no": 9001, "is_free": True, "status": "published"},
                    {"chapter_no": 9002, "is_free": True, "status": "published"},
                    {"chapter_no": 9003, "is_free": True, "status": "published"},
                ]})),
                ("GET", "/api/v1/chapters/9001", make_response(
                    {"code": "READER_TICKET_REQUIRED", "error": "请通过浏览器正常访问阅读页面"},
                    status=403,
                )),
            ]
        )
        self.assertTrue(self.signer.read_chapters_task())
        self.assertFalse(sess.expected)
        chapter_calls = [url for _, url, _ in sess.calls if "/api/v1/chapters/" in url]
        self.assertEqual(1, len(chapter_calls))
        self.assertIn("READER_TICKET_REQUIRED", self.signer.log())
        self.assertIn("仅统计每日登录与每日分享", self.signer.log())

    def test_run_succeeds_on_login_and_share_when_reading_is_blocked(self):
        access = make_jwt("access")
        refresh = make_jwt("refresh", exp_offset=7 * 86400)
        books = [
            {"id": 1001, "free_chapter_count": 2},
            {"id": 1002, "free_chapter_count": 2},
            {"id": 1003, "free_chapter_count": 2},
        ]
        sess = self.attach_session(
            [
                ("POST", "/api/v1/auth/captcha", make_response({"code": 200, "data": {"captcha_id": "cid1", "image": CAPTCHA_DATA_URI}})),
                ("POST", "/api/v1/auth/login", make_response({
                    "code": 200,
                    "data": {
                        "tokens": {"access_token": access, "refresh_token": refresh},
                        "user": {"id": 51346, "nickname": "alice-reader"},
                    },
                })),
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=0, today_total=10, current_exp=35)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                    {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
                ])),
                ("GET", "/api/v1/books", make_response({"code": 200, "data": {"books": books}})),
                ("GET", "/api/v1/books/1001/chapters", make_response({"code": 200, "data": [
                    {"chapter_no": 9001, "is_free": True, "status": "published"},
                    {"chapter_no": 9002, "is_free": True, "status": "published"},
                ]})),
                ("GET", "/api/v1/chapters/9001", make_response(
                    {"code": "READER_TICKET_REQUIRED", "error": "请通过浏览器正常访问阅读页面"},
                    status=403,
                )),
                ("POST", "/api/v1/books/1001/share", make_response({"data": {"exp_gained": 5}})),
                ("POST", "/api/v1/books/1002/share", make_response({"data": {"exp_gained": 5}})),
                ("POST", "/api/v1/books/1003/share", make_response({"data": {"exp_gained": 5}})),
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=0, today_total=25, current_exp=50)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                    {"id": 4, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    {"id": 3, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    {"id": 2, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
                ])),
            ]
        )
        with patch.object(self.signer, "_recognize_captcha", return_value="77v3"):
            self.assertTrue(self.signer.run())
        self.assertFalse(sess.expected)

        # 若分享未达标，即使阅读跳过仍应失败
        failed_signer = alicesw.AliceSwSign()
        failed_signer.request_interval = 0
        failed_sess = FakeSession(
            [
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=0, today_total=10, current_exp=35)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                    {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
                ])),
                ("GET", "/api/v1/books", make_response({"code": 200, "data": {"books": [{"id": 2001, "free_chapter_count": 1}]}})),
                ("GET", "/api/v1/books/2001/chapters", make_response({"code": 200, "data": [
                    {"chapter_no": 9101, "is_free": True, "status": "published"},
                ]})),
                ("GET", "/api/v1/chapters/9101", make_response(
                    {"code": "READER_TICKET_REQUIRED", "error": "请通过浏览器正常访问阅读页面"},
                    status=403,
                )),
                ("POST", "/api/v1/books/2001/share", make_response({"data": {"exp_gained": 5}})),
                ("GET", "/api/v1/books", make_response({"code": 200, "data": {"books": []}})),
                ("GET", "/api/v1/users/me/experience", exp_payload(read_gained=0, today_total=15, current_exp=40)),
                ("GET", "/api/v1/users/me/experience-logs", logs_payload([
                    {"id": 2, "reason": "share_book", "amount": 5, "created_at": self.ts},
                    {"id": 1, "reason": "daily_login", "amount": 10, "created_at": self.ts},
                ])),
            ]
        )
        failed_signer.session = failed_sess
        with self.assertRaises(SignExecutionError):
            failed_signer.run()
        self.assertFalse(failed_sess.expected)


if __name__ == "__main__":
    unittest.main()
