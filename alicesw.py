# -*- coding:utf-8 -*-
"""
cron: 0 24 8 * * *
new Env('爱丽丝书屋签到');
"""
import argparse
import base64
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import ddddocr
import requests
from requests.packages.urllib3.util.retry import Retry

from base import BaseSign


DEFAULT_URL = "https://www.alicesw.com"
DEFAULT_MIRRORS = (
    "https://www.alicesw.com",
    "https://www.alicesw8.homes",
    "https://www.alicesw7.homes",
    "https://www.alicesw6.homes",
    "https://www.alicesw5.homes",
)
MOBILE_UA = "Mozilla/5.0 (Android 11; Mobile; rv:147.0) Gecko/147.0 Firefox/147.0"
SHANGHAI_TZ = timezone(timedelta(hours=8))

MAX_CAPTCHA_ATTEMPTS = 5
MAX_BOOK_PAGES = 10
MAX_CHAPTER_FETCHES = 40
MAX_SHARE_ATTEMPTS = 15
MAX_LOG_PAGES = 10
MAX_STORED_CHAPTERS = 2000
MAX_STORED_BOOKS = 1000

DEFAULT_DAILY_LOGIN_EXP = 10
DEFAULT_READ_CHAPTER_EXP = 5
DEFAULT_READ_DAILY_CAP = 50
DEFAULT_SHARE_BOOK_EXP = 5
DEFAULT_SHARE_DAILY_CAP = 15


def state_directory() -> Path:
    custom = os.getenv("SIGN_STATE_DIR_ALICESW", "").strip()
    if custom:
        return Path(custom).expanduser().resolve()
    summary_dir = os.getenv("SIGN_SUMMARY_DIR", "").strip()
    if summary_dir:
        return Path(summary_dir).expanduser().resolve() / "alicesw"
    if Path("/app/Dumb-Panel").is_dir():
        return Path("/app/Dumb-Panel/alicesw")
    if Path("/ql/data").is_dir():
        return Path("/ql/data/alicesw")
    return Path(__file__).resolve().parent / "data/alicesw"


def _write_private_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".alicesw-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _decode_jwt_payload(token: str) -> Optional[Dict[str, Any]]:
    if not isinstance(token, str) or token.count(".") != 2:
        return None
    part = token.split(".")[1]
    if not part:
        return None
    try:
        padded = part + "=" * (-len(part) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def _is_token_expired(token: str, leeway_seconds: int = 60, now: Optional[float] = None) -> bool:
    payload = _decode_jwt_payload(token)
    if not payload:
        return True
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return False
    current = time.time() if now is None else now
    return current + leeway_seconds >= float(exp)


def _parse_token_env(raw: str) -> Tuple[str, str]:
    value = (raw or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    if not value or re.search(r"[\r\n\x00]", value):
        return "", ""
    if value.startswith("{"):
        try:
            loaded = json.loads(value)
        except ValueError:
            return "", ""
        if isinstance(loaded, dict):
            return (
                str(loaded.get("access_token") or "").strip(),
                str(loaded.get("refresh_token") or "").strip(),
            )
        return "", ""
    if "|" in value:
        left, right = value.split("|", 1)
        return left.strip(), right.strip()
    payload = _decode_jwt_payload(value)
    if payload and payload.get("token_type") == "refresh":
        return "", value
    return value, ""


def _shanghai_today(now: Optional[datetime] = None) -> str:
    current = now.astimezone(SHANGHAI_TZ) if now is not None else datetime.now(SHANGHAI_TZ)
    return current.strftime("%Y-%m-%d")


def _parse_shanghai_date(raw: Any) -> Optional[str]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
        return parsed.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
    except ValueError:
        match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
        return match.group(1) if match else None


@lru_cache(maxsize=2)
def _ocr_model(beta: bool = False):
    return ddddocr.DdddOcr(show_ad=False, beta=beta)


def _safe_json(response: Any) -> Optional[Dict[str, Any]]:
    try:
        data = response.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _extract_error_message(payload: Optional[Dict[str, Any]], fallback: str = "") -> str:
    if isinstance(payload, dict):
        for key in ("error", "message"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return fallback


class AliceSwSign(BaseSign):
    def __init__(self):
        raw_up = os.getenv("SIGN_UP_ALICESW", "").strip()
        raw_token = os.getenv("SIGN_TOKEN_ALICESW", "").strip()
        env_key = "SIGN_UP_ALICESW"
        original_up = os.environ.get(env_key)
        using_token_only = bool(not raw_up and raw_token)
        if using_token_only:
            os.environ[env_key] = "token-user|token-auth"
        try:
            super(AliceSwSign, self).__init__(
                DEFAULT_URL,
                app_name="爱丽丝书屋",
                app_key="ALICESW",
                proxy=True,
                timeout=15,
            )
        finally:
            if using_token_only:
                if original_up is None:
                    os.environ.pop(env_key, None)
                else:
                    os.environ[env_key] = original_up

        self._has_password_auth = not using_token_only
        self._token_env = raw_token
        self._explicit_url = bool(os.getenv("SIGN_URL_ALICESW", "").strip())
        self._state_dir = state_directory()
        self._access_token = ""
        self._refresh_token = ""
        self._read_chapter_nos: List[int] = []
        self._shared_book_ids: List[int] = []
        self._book_pages: Dict[int, List[Dict[str, Any]]] = {}
        self._cached_snapshot: Optional[Dict[str, Any]] = None
        self._mirror_resolved = False
        self.request_interval = 0.3

        self.ua = MOBILE_UA
        self.session.headers.update(
            {
                "User-Agent": MOBILE_UA,
                "Accept": "application/json, text/plain, */*",
            }
        )
        self.retry_times = 1
        self.exec_method = [
            "daily_login_task",
            "read_chapters_task",
            "share_books_task",
        ]
        # Retry transient TLS/connection resets on GET only; never replay POST or 429 responses.
        for adapter in self.session.adapters.values():
            adapter.max_retries = Retry(
                total=None,
                connect=2,
                read=1,
                status=0,
                allowed_methods=frozenset({"GET"}),
                backoff_factor=0.5,
            )

    def _source_digest(self) -> str:
        if self._token_env:
            payload = f"token|{self.username if self._has_password_auth else ''}|{self._token_env}"
        else:
            payload = f"up|{self.username}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _session_file(self) -> Optional[Path]:
        if self._state_dir is None:
            return None
        return Path(self._state_dir) / "session.json"

    def _load_state(self) -> bool:
        session_file = self._session_file()
        if session_file is None or not session_file.is_file():
            return False
        try:
            saved = json.loads(session_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(saved, dict) or saved.get("source_digest") != self._source_digest():
            return False

        read_ids = saved.get("read_chapter_nos")
        if isinstance(read_ids, list):
            self._read_chapter_nos = [int(x) for x in read_ids if isinstance(x, int)][-MAX_STORED_CHAPTERS:]

        shared_ids = saved.get("shared_book_ids")
        if isinstance(shared_ids, list):
            self._shared_book_ids = [int(x) for x in shared_ids if isinstance(x, int)][-MAX_STORED_BOOKS:]

        access_token = str(saved.get("access_token") or "").strip()
        refresh_token = str(saved.get("refresh_token") or "").strip()
        if not access_token and not refresh_token:
            return False

        self._access_token = access_token
        self._refresh_token = refresh_token
        saved_url = str(saved.get("base_url") or "").strip().rstrip("/")
        if not self._explicit_url and saved_url in DEFAULT_MIRRORS:
            self.base_url = saved_url
            self.url_info = urlparse(saved_url)
        return True

    def _save_state(self) -> None:
        session_file = self._session_file()
        if session_file is None:
            return
        if not self._access_token and not self._refresh_token:
            return
        data = {
            "source_digest": self._source_digest(),
            "base_url": self.base_url,
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "read_chapter_nos": self._read_chapter_nos[-MAX_STORED_CHAPTERS:],
            "shared_book_ids": self._shared_book_ids[-MAX_STORED_BOOKS:],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            _write_private_json(session_file, data)
        except OSError:
            self.pwl("保存爱丽丝书屋会话状态失败，继续执行本次流程")

    def _record_read_chapter(self, chapter_no: int) -> None:
        if chapter_no not in self._read_chapter_nos:
            self._read_chapter_nos.append(chapter_no)
            if len(self._read_chapter_nos) > MAX_STORED_CHAPTERS:
                self._read_chapter_nos = self._read_chapter_nos[-MAX_STORED_CHAPTERS:]

    def _record_shared_book(self, book_id: int) -> None:
        if book_id not in self._shared_book_ids:
            self._shared_book_ids.append(book_id)
            if len(self._shared_book_ids) > MAX_STORED_BOOKS:
                self._shared_book_ids = self._shared_book_ids[-MAX_STORED_BOOKS:]

    def _mirror_candidates(self) -> List[str]:
        candidates = [self.base_url]
        if not self._explicit_url or self.base_url in DEFAULT_MIRRORS:
            for mirror in DEFAULT_MIRRORS:
                if mirror not in candidates:
                    candidates.append(mirror)
        return candidates

    def _probe_mirror(self, candidate: str) -> bool:
        try:
            resp = self.session.get(f"{candidate}/api/v1/categories", timeout=5)
        except requests.exceptions.RequestException:
            return False
        if resp.status_code != 200:
            return False
        payload = _safe_json(resp)
        return bool(payload and payload.get("code") == 200 and isinstance(payload.get("data"), list))

    def _switch_working_mirror(self) -> bool:
        if self._mirror_resolved:
            return False
        self._mirror_resolved = True
        for candidate in self._mirror_candidates():
            if candidate == self.base_url:
                continue
            if self._probe_mirror(candidate):
                self.base_url = candidate
                self.url_info = urlparse(candidate)
                self.pwl(f"主站源不可用，已自动切换至可用镜像：{candidate}")
                return True
        return False

    def _raw_api_call(
        self,
        method: str,
        path: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        url = f"{self.base_url}/api/v1{path}"
        req_kwargs: Dict[str, Any] = {}
        if headers:
            req_kwargs["headers"] = headers
        if params is not None:
            req_kwargs["params"] = params
        if json_body is not None:
            req_kwargs["json"] = json_body

        try:
            if method == "GET":
                resp = self.session.get(url, **req_kwargs)
            elif method == "POST":
                resp = self.session.post(url, **req_kwargs)
            elif method == "PUT":
                resp = self.session.put(url, **req_kwargs)
            else:
                resp = self.session.request(method, url, **req_kwargs)
        except requests.exceptions.RequestException:
            if self._switch_working_mirror():
                return self._raw_api_call(
                    method,
                    path,
                    headers=headers,
                    params=params,
                    json_body=json_body,
                )
            raise

        payload = _safe_json(resp)
        if payload is None and resp.status_code in (200, 403, 502, 503):
            # Some mirror domains return HTML WAF challenge pages instead of JSON.
            if self._switch_working_mirror():
                return self._raw_api_call(
                    method,
                    path,
                    headers=headers,
                    params=params,
                    json_body=json_body,
                )
        return resp, payload

    def _refresh_tokens(self) -> bool:
        if not self._refresh_token:
            return False
        resp, payload = self._raw_api_call(
            "POST",
            "/auth/refresh",
            json_body={"refresh_token": self._refresh_token},
        )
        if resp is None or resp.status_code != 200 or not isinstance(payload, dict):
            if resp is not None and resp.status_code in (400, 401, 403):
                self._refresh_token = ""
            return False
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("access_token"):
            return False
        self._access_token = str(data["access_token"]).strip()
        if data.get("refresh_token"):
            self._refresh_token = str(data["refresh_token"]).strip()
        self._save_state()
        return True

    def _api_request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        retry_on_401: bool = True,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        headers: Dict[str, str] = {}
        if auth:
            if (not self._access_token or _is_token_expired(self._access_token)) and self._refresh_token:
                self._refresh_tokens()
            if not self._access_token:
                return None, None
            headers["Authorization"] = f"Bearer {self._access_token}"

        resp, payload = self._raw_api_call(
            method,
            path,
            headers=headers or None,
            params=params,
            json_body=json_body,
        )
        if auth and retry_on_401 and resp is not None and resp.status_code == 401 and self._refresh_token:
            if self._refresh_tokens():
                headers["Authorization"] = f"Bearer {self._access_token}"
                return self._raw_api_call(
                    method,
                    path,
                    headers=headers,
                    params=params,
                    json_body=json_body,
                )
        return resp, payload

    @staticmethod
    def _decode_captcha_image(image_value: Any) -> Optional[bytes]:
        if not isinstance(image_value, str) or not image_value.startswith("data:image/") or "," not in image_value:
            return None
        try:
            return base64.b64decode(image_value.split(",", 1)[1], validate=True)
        except ValueError:
            return None

    def _recognize_captcha(self, image_bytes: bytes) -> str:
        for beta in (False, True):
            raw = _ocr_model(beta).classification(image_bytes)
            cleaned = re.sub(r"[^0-9A-Za-z]", "", str(raw or ""))
            if len(cleaned) == 4:
                return cleaned
        return ""

    def _password_login(self) -> bool:
        for attempt in range(1, MAX_CAPTCHA_ATTEMPTS + 1):
            cap_resp, cap_payload = self._api_request("POST", "/auth/captcha", auth=False, json_body={})
            if cap_resp is None:
                self.pwl("获取图片验证码失败：无响应")
                return False
            if cap_resp.status_code == 429:
                self.pwl("获取图片验证码触发限流（HTTP 429），停止本次登录")
                return False
            if cap_resp.status_code != 200 or not isinstance(cap_payload, dict):
                self.pwl(f"获取图片验证码失败：HTTP {cap_resp.status_code}")
                return False

            cap_data = cap_payload.get("data")
            captcha_id = cap_data.get("captcha_id") if isinstance(cap_data, dict) else None
            image_bytes = self._decode_captcha_image(cap_data.get("image") if isinstance(cap_data, dict) else None)
            if not captcha_id or not image_bytes:
                self.pwl("图片验证码响应数据无效")
                return False

            code = self._recognize_captcha(image_bytes)
            if not code:
                self.pwl(f"图片验证码识别长度异常，重试（{attempt}/{MAX_CAPTCHA_ATTEMPTS}）")
                continue

            login_resp, login_payload = self._api_request(
                "POST",
                "/auth/login",
                auth=False,
                json_body={
                    "email": self.username,
                    "password": self.password,
                    "captcha_id": captcha_id,
                    "captcha_answer": code,
                },
            )
            if login_resp is None:
                self.pwl("登录请求失败：无响应")
                return False
            if login_resp.status_code == 429:
                self.pwl("登录请求触发限流（HTTP 429），停止本次登录")
                return False

            if login_resp.status_code == 200 and isinstance(login_payload, dict):
                data = login_payload.get("data")
                tokens = data.get("tokens") if isinstance(data, dict) else None
                access_token = str(tokens.get("access_token") or "").strip() if isinstance(tokens, dict) else ""
                refresh_token = str(tokens.get("refresh_token") or "").strip() if isinstance(tokens, dict) else ""
                if not access_token:
                    self.pwl("登录响应缺少 access_token")
                    return False
                self._access_token = access_token
                if refresh_token:
                    self._refresh_token = refresh_token
                self._cached_snapshot = None
                self._save_state()
                user = data.get("user") if isinstance(data, dict) else None
                nickname = user.get("nickname") if isinstance(user, dict) else ""
                label = nickname or self.username
                self.pwl(f"账号密码登录成功（用户：{label}）")
                return True

            err_msg = _extract_error_message(login_payload, f"HTTP {login_resp.status_code}")
            msg_code = str(login_payload.get("message") or "") if isinstance(login_payload, dict) else ""
            if login_resp.status_code == 400 and (msg_code == "CAPTCHA_INVALID" or "验证码" in err_msg):
                self.pwl(f"图片验证码校验未通过，换题重试（{attempt}/{MAX_CAPTCHA_ATTEMPTS}）")
                continue

            self.pwl(f"账号密码登录失败：{err_msg}")
            return False

        self.pwl("图片验证码连续校验失败，停止本次登录")
        return False

    def _fetch_today_logs(self, today_str: str) -> Optional[List[Dict[str, Any]]]:
        today_items: List[Dict[str, Any]] = []
        for page in range(1, MAX_LOG_PAGES + 1):
            resp, payload = self._api_request(
                "GET",
                "/users/me/experience-logs",
                params={"page": page, "page_size": 50},
            )
            if resp is None or resp.status_code != 200 or not isinstance(payload, dict):
                return None
            data = payload.get("data")
            if not isinstance(data, dict):
                return None
            items = data.get("items")
            if not isinstance(items, list) or not items:
                break

            reached_older = False
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_date = _parse_shanghai_date(item.get("created_at"))
                if item_date == today_str:
                    today_items.append(item)
                elif item_date and item_date < today_str:
                    reached_older = True

            total = int(data.get("total") or 0)
            if reached_older or len(items) < 50 or (total and page * 50 >= total):
                break
        return today_items

    def _fetch_experience_snapshot(self) -> Optional[Dict[str, Any]]:
        resp, payload = self._api_request("GET", "/users/me/experience")
        if resp is None or resp.status_code != 200 or not isinstance(payload, dict):
            return None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None

        today_str = _shanghai_today()
        today_logs = self._fetch_today_logs(today_str)
        if today_logs is None:
            return None

        rules: Dict[str, Dict[str, Any]] = {}
        for rule in data.get("rules") or []:
            if isinstance(rule, dict) and rule.get("reason"):
                rules[str(rule["reason"])] = rule

        daily_login_target = int((rules.get("daily_login") or {}).get("amount") or DEFAULT_DAILY_LOGIN_EXP)
        read_per_chapter = int((rules.get("read_chapter") or {}).get("amount") or DEFAULT_READ_CHAPTER_EXP)
        read_rule_cap = int((rules.get("read_chapter") or {}).get("daily_cap") or DEFAULT_READ_DAILY_CAP)
        share_per_book = int((rules.get("share_book") or {}).get("amount") or DEFAULT_SHARE_BOOK_EXP)
        share_cap = int((rules.get("share_book") or {}).get("daily_cap") or DEFAULT_SHARE_DAILY_CAP)

        daily_login_gained = sum(
            int(item.get("amount") or 0)
            for item in today_logs
            if item.get("reason") == "daily_login"
        )
        share_gained = sum(
            int(item.get("amount") or 0)
            for item in today_logs
            if item.get("reason") == "share_book"
        )
        read_gained_from_logs = sum(
            int(item.get("amount") or 0)
            for item in today_logs
            if item.get("reason") == "read_chapter"
        )

        today_summary = data.get("today") if isinstance(data.get("today"), dict) else {}
        read_cap = int(today_summary.get("read_cap") or read_rule_cap)
        if "read_gained" in today_summary:
            read_gained = int(today_summary.get("read_gained") or 0)
        else:
            read_gained = read_gained_from_logs
        if "read_remaining" in today_summary:
            read_remaining = max(0, int(today_summary.get("read_remaining") or 0))
        else:
            read_remaining = max(0, read_cap - read_gained)

        level_info = data.get("level") if isinstance(data.get("level"), dict) else {}
        snapshot = {
            "today_date": today_str,
            "current_level": int(level_info.get("current_level") or 0),
            "current_exp": int(level_info.get("current_exp") or 0),
            "next_level_exp": int(level_info.get("next_level_exp") or 0),
            "today_total_gained": int(today_summary.get("gained") or 0),
            "daily_login_gained": daily_login_gained,
            "daily_login_target": daily_login_target,
            "read_gained": read_gained,
            "read_cap": read_cap,
            "read_remaining": read_remaining,
            "read_per_chapter": max(1, read_per_chapter),
            "share_gained": share_gained,
            "share_cap": share_cap,
            "share_per_book": max(1, share_per_book),
        }
        self._cached_snapshot = snapshot
        return snapshot

    def _seed_existing_session(self) -> bool:
        loaded = self._load_state()
        if not loaded and self._token_env:
            access_token, refresh_token = _parse_token_env(self._token_env)
            if access_token or refresh_token:
                self._access_token = access_token
                self._refresh_token = refresh_token
                return True
        return loaded

    def login(self) -> bool:
        self._cached_snapshot = None
        if self._seed_existing_session():
            snapshot = self._fetch_experience_snapshot()
            if snapshot is not None:
                if snapshot["daily_login_gained"] >= snapshot["daily_login_target"]:
                    self.pwl(
                        f"今日每日登录经验已获取（+{snapshot['daily_login_gained']} EXP），复用有效会话跳过重复登录"
                    )
                    return True
                if self._has_password_auth:
                    self.pwl("已有会话尚未触发今日每日登录奖励，执行账号密码登录以获取每日登录经验")
                    return self._password_login()
                self.pwl("令牌会话有效（未配置账号密码，刷新令牌不会触发每日登录奖励）")
                return True
            self.pwl("本地或环境变量令牌会话已失效")

        if self._has_password_auth:
            return self._password_login()

        self.pwl("令牌不可用且未配置 SIGN_UP_ALICESW，无法登录")
        return False

    def daily_login_task(self) -> bool:
        snapshot = self._cached_snapshot
        if snapshot is None or snapshot["daily_login_gained"] < snapshot["daily_login_target"]:
            snapshot = self._fetch_experience_snapshot()
        if snapshot is None:
            self.pwl("每日登录：获取经验状态失败")
            return False

        gained = snapshot["daily_login_gained"]
        target = snapshot["daily_login_target"]
        if gained >= target:
            self.pwl(f"每日登录：已完成（+{gained}/{target} EXP）")
            return True

        self.pwl(
            f"每日登录：未完成（{gained}/{target} EXP）；每日登录奖励仅在账号密码登录时发放，请确认 SIGN_UP_ALICESW 配置有效"
        )
        return False

    def _get_book_page(self, page: int) -> Optional[List[Dict[str, Any]]]:
        if page in self._book_pages:
            return self._book_pages[page]
        resp, payload = self._api_request(
            "GET",
            "/books",
            auth=False,
            params={"page": page, "limit": 20, "sort": "last_chapter_at"},
        )
        if resp is None or resp.status_code != 200 or not isinstance(payload, dict):
            return None
        data = payload.get("data")
        books = data.get("books") if isinstance(data, dict) else None
        if not isinstance(books, list):
            return None
        filtered = [book for book in books if isinstance(book, dict) and isinstance(book.get("id"), int)]
        self._book_pages[page] = filtered
        return filtered

    def _get_book_free_chapters(self, book_id: int) -> Optional[List[int]]:
        resp, payload = self._api_request("GET", f"/books/{book_id}/chapters", auth=False)
        if resp is None or resp.status_code != 200 or not isinstance(payload, dict):
            return None
        chapters = payload.get("data")
        if not isinstance(chapters, list):
            return None
        result: List[int] = []
        for chapter in chapters:
            if not isinstance(chapter, dict):
                continue
            if chapter.get("is_free") is False and not chapter.get("is_unlocked"):
                continue
            status = chapter.get("status")
            if status and status != "published":
                continue
            ch_no = chapter.get("chapter_no") or chapter.get("id")
            if isinstance(ch_no, int) and ch_no > 0:
                result.append(ch_no)
        return result

    def _sleep_polite(self) -> None:
        if self.request_interval > 0:
            time.sleep(self.request_interval)

    def read_chapters_task(self) -> bool:
        snapshot = self._cached_snapshot or self._fetch_experience_snapshot()
        if snapshot is None:
            self.pwl("每日阅读：获取经验状态失败")
            return False

        if snapshot["read_remaining"] <= 0 or snapshot["read_gained"] >= snapshot["read_cap"]:
            self.pwl(f"每日阅读：已完成（{snapshot['read_gained']}/{snapshot['read_cap']} EXP），跳过")
            return True

        self.pwl(
            f"每日阅读：当前 {snapshot['read_gained']}/{snapshot['read_cap']} EXP，"
            f"还需 {snapshot['read_remaining']} EXP，开始阅读免费章节..."
        )
        attempted_this_run = set()
        fetched_count = 0
        batch_success = 0
        batch_target = max(1, math.ceil(snapshot["read_remaining"] / snapshot["read_per_chapter"]))
        rate_limited = False
        reader_blocked = False

        for page in range(1, MAX_BOOK_PAGES + 1):
            if snapshot["read_remaining"] <= 0 or fetched_count >= MAX_CHAPTER_FETCHES or rate_limited or reader_blocked:
                break
            books = self._get_book_page(page)
            if not books:
                break

            for book in books:
                if snapshot["read_remaining"] <= 0 or fetched_count >= MAX_CHAPTER_FETCHES or rate_limited or reader_blocked:
                    break
                free_count = book.get("free_chapter_count")
                if isinstance(free_count, int) and free_count <= 0:
                    continue
                chapter_nos = self._get_book_free_chapters(book["id"])
                if not chapter_nos:
                    continue

                for chapter_no in chapter_nos:
                    if snapshot["read_remaining"] <= 0 or fetched_count >= MAX_CHAPTER_FETCHES or rate_limited or reader_blocked:
                        break
                    if chapter_no in attempted_this_run or chapter_no in self._read_chapter_nos:
                        continue
                    attempted_this_run.add(chapter_no)
                    fetched_count += 1

                    resp, payload = self._api_request("GET", f"/chapters/{chapter_no}")
                    if resp is None:
                        continue
                    if resp.status_code == 429:
                        self.pwl("每日阅读：请求触发限流（HTTP 429），停止继续拉取章节")
                        rate_limited = True
                        break
                    if (
                        resp.status_code == 403
                        and isinstance(payload, dict)
                        and payload.get("code") in ("READER_TICKET_REQUIRED", "BOOK_SOURCE_BLOCKED")
                    ):
                        err_code = payload.get("code")
                        err_msg = _extract_error_message(payload, "站点要求浏览器阅读校验")
                        self.pwl(
                            f"每日阅读：被站点阅读防护拦截（{err_code}：{err_msg}），"
                            f"已跳过每日阅读，仅统计每日登录与每日分享"
                        )
                        reader_blocked = True
                        break
                    if resp.status_code != 200 or not isinstance(payload, dict):
                        continue
                    data = payload.get("data")
                    if isinstance(data, dict) and data.get("can_read") is True:
                        self._record_read_chapter(chapter_no)
                        batch_success += 1
                    self._sleep_polite()

                    if batch_success >= batch_target:
                        refreshed = self._fetch_experience_snapshot()
                        if refreshed is not None:
                            snapshot = refreshed
                        batch_success = 0
                        if snapshot["read_remaining"] > 0:
                            batch_target = max(
                                1,
                                math.ceil(snapshot["read_remaining"] / snapshot["read_per_chapter"]),
                            )

        self._save_state()
        if reader_blocked:
            return True
        if snapshot["read_remaining"] <= 0 and batch_success == 0:
            final_snapshot = snapshot
        else:
            final_snapshot = self._fetch_experience_snapshot()
        if final_snapshot is None:
            self.pwl("每日阅读：回读经验状态失败")
            return False

        if final_snapshot["read_remaining"] <= 0 or final_snapshot["read_gained"] >= final_snapshot["read_cap"]:
            self.pwl(
                f"每日阅读：已完成（{final_snapshot['read_gained']}/{final_snapshot['read_cap']} EXP，"
                f"本次拉取 {fetched_count} 章）"
            )
            return True

        self.pwl(
            f"每日阅读：未达上限（{final_snapshot['read_gained']}/{final_snapshot['read_cap']} EXP，"
            f"本次拉取 {fetched_count} 章）"
        )
        return False

    def share_books_task(self) -> bool:
        snapshot = self._cached_snapshot or self._fetch_experience_snapshot()
        if snapshot is None:
            self.pwl("每日分享：获取经验状态失败")
            return False

        if snapshot["share_gained"] >= snapshot["share_cap"]:
            self.pwl(
                f"每日分享：已完成（{snapshot['share_gained']}/{snapshot['share_cap']} EXP），跳过"
            )
            self._log_summary(snapshot)
            return True

        remaining = max(0, snapshot["share_cap"] - snapshot["share_gained"])
        self.pwl(
            f"每日分享：当前 {snapshot['share_gained']}/{snapshot['share_cap']} EXP，"
            f"还需 {remaining} EXP，开始分享作品..."
        )
        attempted_books = set()
        attempts = 0
        gained_now = 0
        zero_streak = 0
        rate_limited = False

        for page in range(1, MAX_BOOK_PAGES + 1):
            if snapshot["share_gained"] + gained_now >= snapshot["share_cap"]:
                break
            if attempts >= MAX_SHARE_ATTEMPTS or rate_limited:
                break
            books = self._get_book_page(page)
            if not books:
                break

            for book in books:
                if snapshot["share_gained"] + gained_now >= snapshot["share_cap"]:
                    break
                if attempts >= MAX_SHARE_ATTEMPTS or rate_limited:
                    break
                book_id = book["id"]
                if book_id in attempted_books or book_id in self._shared_book_ids:
                    continue
                attempted_books.add(book_id)
                attempts += 1

                resp, payload = self._api_request(
                    "POST",
                    f"/books/{book_id}/share",
                    json_body={"channel": "link"},
                )
                if resp is None:
                    continue
                if resp.status_code == 429:
                    self.pwl("每日分享：请求触发限流（HTTP 429），停止继续分享")
                    rate_limited = True
                    break
                if resp.status_code != 200 or not isinstance(payload, dict):
                    continue

                data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                exp_gained = int(data.get("exp_gained") or 0)
                self._record_shared_book(book_id)
                if exp_gained > 0:
                    gained_now += exp_gained
                    zero_streak = 0
                    self.pwl(f"分享作品 {book_id} 成功，获得 +{exp_gained} EXP")
                else:
                    zero_streak += 1
                    if zero_streak >= 3:
                        refreshed = self._fetch_experience_snapshot()
                        if refreshed is not None:
                            snapshot = refreshed
                            gained_now = 0
                            if snapshot["share_gained"] >= snapshot["share_cap"]:
                                break
                        zero_streak = 0
                self._sleep_polite()

        self._save_state()
        final_snapshot = self._fetch_experience_snapshot()
        if final_snapshot is None:
            self.pwl("每日分享：回读经验状态失败")
            return False

        self._log_summary(final_snapshot)
        if final_snapshot["share_gained"] >= final_snapshot["share_cap"]:
            self.pwl(
                f"每日分享：已完成（{final_snapshot['share_gained']}/{final_snapshot['share_cap']} EXP）"
            )
            return True

        self.pwl(
            f"每日分享：未达上限（{final_snapshot['share_gained']}/{final_snapshot['share_cap']} EXP）"
        )
        return False

    def _log_summary(self, snapshot: Dict[str, Any]) -> None:
        self.pwl(
            f"当前等级 Lv.{snapshot['current_level']}（总经验 {snapshot['current_exp']}），"
            f"今日累计 +{snapshot['today_total_gained']} EXP"
            f"（登录 {snapshot['daily_login_gained']}/{snapshot['daily_login_target']}，"
            f"阅读 {snapshot['read_gained']}/{snapshot['read_cap']}，"
            f"分享 {snapshot['share_gained']}/{snapshot['share_cap']}）"
        )

    def check_status(self) -> bool:
        if not self._seed_existing_session():
            self.pwl("本地无有效会话缓存且未提供 SIGN_TOKEN_ALICESW（--status 模式不触发密码登录）")
            return False
        snapshot = self._fetch_experience_snapshot()
        if snapshot is None:
            self.pwl("获取爱丽丝书屋经验状态失败（令牌可能已过期）")
            return False
        self._log_summary(snapshot)
        return True


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="爱丽丝书屋每日登录/阅读/分享任务脚本")
    parser.add_argument(
        "--status",
        action="store_true",
        help="仅查询当前等级与今日任务进度，不执行阅读和分享，也不写入汇总通知",
    )
    args = parser.parse_args(argv)
    signer = AliceSwSign()
    if args.status:
        return 0 if signer.check_status() else 1
    signer.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
