# -*- coding:utf-8 -*-
"""
cron: 0 8 8 * * *
new Env('moxing签到');
"""
import base64
from datetime import datetime, timezone
import hashlib
from http.cookiejar import Cookie
import io
import json
import os
from pathlib import Path
import re
import tempfile
from functools import lru_cache
from urllib.parse import urlparse

import ddddocr
import requests.utils
from PIL import Image, ImageOps
from requests.cookies import CookieConflictError
from scrapy import Selector
from requests.packages.urllib3.util.retry import Retry

from base import BaseSign
from gifcode import handle_yzm


COOKIE_FIELDS = (
    "version", "name", "value", "port", "port_specified", "domain",
    "domain_specified", "domain_initial_dot", "path", "path_specified",
    "secure", "expires", "discard", "comment", "comment_url", "rfc2109",
)


def state_directory() -> Path:
    custom = os.getenv("SIGN_STATE_DIR_MOXING", "").strip()
    if custom:
        return Path(custom).expanduser().resolve()
    summary_dir = os.getenv("SIGN_SUMMARY_DIR", "").strip()
    if summary_dir:
        return Path(summary_dir).expanduser().resolve() / "moxing"
    if Path("/app/Dumb-Panel").is_dir():
        return Path("/app/Dumb-Panel/moxing")
    if Path("/ql/data").is_dir():
        return Path("/ql/data/moxing")
    return Path(__file__).resolve().parent / "data/moxing"


def _write_private_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".moxing-", dir=path.parent)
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


@lru_cache(maxsize=3)
def _click_model(kind):
    return ddddocr.DdddOcr(
        show_ad=False, det=kind == "det", ocr=kind != "det", beta=kind == "beta"
    )


class MoxingSign(BaseSign):
    def __init__(self):
        raw_up = os.getenv("SIGN_UP_MOXING", "").strip()
        raw_cookie = os.getenv("SIGN_COOKIE_MOXING", "").strip()
        env_key = "SIGN_UP_MOXING"
        original_up = os.environ.get(env_key)
        using_cookie_only = bool(not raw_up and raw_cookie)
        if using_cookie_only:
            os.environ[env_key] = "cookie-user|cookie-auth"
        try:
            super(MoxingSign, self).__init__(
                "https://moxing.app", app_name="moxing", app_key="MOXING", proxy=True
            )
        finally:
            if using_cookie_only:
                if original_up is None:
                    os.environ.pop(env_key, None)
                else:
                    os.environ[env_key] = original_up
        self._has_password_auth = not using_cookie_only
        self._cookie_env = raw_cookie
        self._state_dir = state_directory()
        self._cached_sign_state = None
        self.login_type = "login"
        # The official portal now links to forum 2.0; its Discuz login is gone.
        self.exec_method = ["sign_v2"]
        self.retry_times = 1
        self._captcha_config = {}
        # Respect captcha rate limits instead of sleeping on Retry-After or replaying requests.
        for adapter in self.session.adapters.values():
            adapter.max_retries = Retry(total=0)

    def _forum_url(self):
        if self.url_info.hostname == "mox.live" or self.url_info.hostname.startswith("mox."):
            return self.base_url
        return f"https://mox.{self.url_info.netloc}"

    def _allowed_domains(self) -> set:
        domains = set()
        for candidate in (getattr(self.url_info, "hostname", None), urlparse(self._forum_url()).hostname):
            if isinstance(candidate, str) and candidate:
                host = candidate.strip().lower()
                domains.add(host)
                if host.startswith("mox.") and host.count(".") >= 2:
                    domains.add(host[4:])
        return domains

    def _source_digest(self) -> str:
        cookie_env = getattr(self, "_cookie_env", "")
        if cookie_env:
            payload = f"cookie|{self._forum_url()}|{cookie_env}"
        else:
            payload = f"up|{self._forum_url()}|{getattr(self, 'username', '')}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _session_file(self):
        state_dir = getattr(self, "_state_dir", None)
        if state_dir is None:
            return None
        return Path(state_dir) / "session.json"

    @staticmethod
    def _parse_cookie_string(raw: str):
        if not isinstance(raw, str) or re.search(r"[\r\n\x00]", raw) or len(raw) > 65536:
            return None
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1].strip()
        if not value:
            return None
        cookies = {}
        for part in value.split(";"):
            part = part.strip()
            if not part:
                continue
            key, separator, content = part.partition("=")
            key = key.strip()
            if not separator or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key):
                return None
            cookies[key] = content.strip()
        return cookies or None

    def _seed_env_cookies(self) -> bool:
        parsed = self._parse_cookie_string(getattr(self, "_cookie_env", ""))
        if not parsed:
            return False
        forum_parsed = urlparse(self._forum_url())
        forum_host = forum_parsed.hostname or ""
        if not forum_host:
            return False
        if hasattr(self.session.cookies, "clear"):
            self.session.cookies.clear()
        secure = forum_parsed.scheme == "https"
        if isinstance(self.session.cookies, dict):
            self.session.cookies.update(parsed)
            return True
        for key, value in parsed.items():
            self.session.cookies.set_cookie(
                Cookie(
                    0, key, value, None, False, forum_host, False, False,
                    "/", True, secure, None, True, None, None, {}, False,
                )
            )
        return True

    def _load_saved_cookies(self) -> bool:
        session_file = self._session_file()
        if session_file is None or not session_file.is_file():
            return False
        try:
            saved = json.loads(session_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(saved, dict) or saved.get("source_digest") != self._source_digest():
            return False
        records = saved.get("cookies")
        if not isinstance(records, list) or not records:
            return False
        allowed = self._allowed_domains()
        loaded = []
        for record in records:
            if not isinstance(record, dict):
                return False
            try:
                kwargs = {field: record[field] for field in COOKIE_FIELDS}
                rest = record.get("rest")
                kwargs["rest"] = dict(rest) if isinstance(rest, dict) else {}
                if "rfc2109" in record:
                    kwargs["rfc2109"] = bool(record["rfc2109"])
                cookie = Cookie(**kwargs)
            except (KeyError, TypeError, ValueError):
                return False
            if not cookie.domain or cookie.domain.lstrip(".").lower() not in allowed:
                return False
            loaded.append(cookie)
        if not loaded:
            return False
        if hasattr(self.session.cookies, "clear"):
            self.session.cookies.clear()
        if isinstance(self.session.cookies, dict):
            for cookie in loaded:
                self.session.cookies[cookie.name] = cookie.value
            return True
        for cookie in loaded:
            self.session.cookies.set_cookie(cookie)
        if hasattr(self.session.cookies, "clear_expired_cookies"):
            self.session.cookies.clear_expired_cookies()
        return bool(list(self.session.cookies))

    def _save_session(self) -> None:
        session_file = self._session_file()
        if session_file is None or isinstance(self.session.cookies, dict):
            return
        if hasattr(self.session.cookies, "clear_expired_cookies"):
            self.session.cookies.clear_expired_cookies()
        allowed = self._allowed_domains()
        records = []
        try:
            cookies_iter = list(self.session.cookies)
        except TypeError:
            return
        for cookie in cookies_iter:
            if not isinstance(cookie, Cookie):
                continue
            if not cookie.domain or cookie.domain.lstrip(".").lower() not in allowed:
                continue
            records.append({
                **{key: getattr(cookie, key) for key in COOKIE_FIELDS},
                "rest": dict(getattr(cookie, "_rest", {}) or {}),
            })
        if not records:
            return
        try:
            _write_private_json(
                session_file,
                {
                    "source_digest": self._source_digest(),
                    "cookies": records,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        except OSError:
            self.pwl("保存登录会话缓存失败，继续执行本次流程")

    def _xsrf_token(self):
        cookies = self.session.cookies
        if hasattr(cookies, "clear_expired_cookies"):
            cookies.clear_expired_cookies()
        if isinstance(cookies, dict):
            return cookies.get("XSRF-TOKEN")
        forum_host = urlparse(self._forum_url()).hostname or ""
        try:
            token = cookies.get("XSRF-TOKEN", domain=forum_host) if forum_host else None
            if token:
                return token
            return cookies.get("XSRF-TOKEN")
        except CookieConflictError:
            matches = [
                cookie.value
                for cookie in cookies
                if isinstance(cookie, Cookie) and cookie.name == "XSRF-TOKEN" and cookie.value
            ]
            return matches[-1] if matches else None

    def _api_headers(self):
        token = self._xsrf_token()
        if not token:
            self.pwl("未获取到论坛 2.0 的 CSRF Cookie")
            return None
        return {
            "X-XSRF-TOKEN": requests.utils.unquote(token),
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json",
            "Origin": self._forum_url(),
            "Referer": f"{self._forum_url()}/",
        }

    def _page_props(self, page, quiet=False):
        try:
            raw = Selector(text=page.text, type="html").xpath('//*[@data-page]/@data-page').get()
            data = json.loads(raw or "{}")
        except ValueError:
            data = None
        props = data.get("props") if isinstance(data, dict) else None
        if not isinstance(props, dict):
            if not quiet:
                self.pwl("论坛页面状态数据无效")
            return None
        config = props.get("captcha")
        if isinstance(config, dict):
            self._captcha_config = config
        return props

    def _captcha(self, scene="sign"):
        config = getattr(self, "_captcha_config", {})
        scenes = config.get("scenes") or {}
        driver = scenes.get(scene) or scenes.get("default") or config.get("driver") or "image"
        if driver == "none":
            return {}
        if driver == "click":
            return self._click_captcha()
        if driver != "image":
            self.pwl(f"当前验证方式 {driver} 需要在浏览器中人工完成")
            return None
        return self._image_captcha()

    @staticmethod
    def _image_data(value):
        if not isinstance(value, str) or not value.startswith("data:image/") or "," not in value:
            raise ValueError("invalid captcha image")
        return base64.b64decode(value.split(",", 1)[1], validate=True)

    def _click_points(self, data):
        image_bytes = self._image_data(data.get("image"))
        thumb = Image.open(io.BytesIO(self._image_data(data.get("thumb")))).convert("RGBA")
        # GoCaptcha's transparent hint must be composited, not converted to a black background.
        hint = Image.new("RGBA", thumb.size, "white")
        hint.alpha_composite(thumb)
        hint = hint.convert("RGB")
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")

        def encode(crop):
            buffer = io.BytesIO()
            crop.save(buffer, format="PNG")
            return buffer.getvalue()

        def labels(crop):
            raw = encode(crop)
            texts = {
                _click_model("ocr").classification(raw),
                _click_model("beta").classification(raw),
                _click_model("ocr").classification(encode(ImageOps.expand(crop, 5, "white"))),
            }
            return {text for text in texts if isinstance(text, str) and len(text) == 1}

        detector = _click_model("det")
        targets = sorted(detector.detection(encode(hint)), key=lambda box: box[0])
        boxes = detector.detection(image_bytes)
        if not targets or len(targets) > len(boxes):
            return None
        candidates = [(box, labels(image.crop(box))) for box in boxes]
        dots, used = [], set()
        width, height = data.get("width", image.width), data.get("height", image.height)
        if not isinstance(width, (int, float)) or not isinstance(height, (int, float)) or min(width, height) <= 0:
            return None
        for target in targets:
            wanted = labels(hint.crop(target))
            matches = [i for i, (_, texts) in enumerate(candidates) if wanted & texts]
            if len(matches) != 1 or matches[0] in used:
                return None
            index = matches[0]
            used.add(index)
            x1, y1, x2, y2 = candidates[index][0]
            dots.append({"x": round((x1 + x2) / 2 * width / image.width),
                         "y": round((y1 + y2) / 2 * height / image.height)})
        return dots

    def _click_captcha(self):
        for attempt in range(1, 4):
            headers = self._api_headers()
            if not headers:
                return None
            response = self.session.post(
                f"{self._forum_url()}/api/forum/captcha/go/click/challenge",
                json={}, headers=headers, allow_redirects=False,
            )
            if response.status_code != 200:
                self.pwl(f"获取点选验证码失败：HTTP {response.status_code}")
                return None
            try:
                info = response.json()
                data = info.get("data") if isinstance(info, dict) else None
                if not isinstance(data, dict) or not data.get("key"):
                    raise ValueError("invalid challenge")
                dots = self._click_points(data)
            except (ValueError, OSError):
                self.pwl("点选验证码数据无效")
                return None
            if not dots:
                self.pwl(f"点选文字未能唯一匹配，刷新验证码（{attempt}/3）")
                continue
            response = self.session.post(
                f"{self._forum_url()}/api/forum/captcha/go/click/verify",
                json={"key": data["key"], "dots": dots},
                headers=self._api_headers(), allow_redirects=False,
            )
            try:
                info = response.json()
            except ValueError:
                self.pwl(f"点选验证未返回 JSON：HTTP {response.status_code}")
                return None
            result = info.get("data") if isinstance(info, dict) else None
            passed = result.get("pass") if isinstance(result, dict) else None
            if (response.status_code == 200 and isinstance(info, dict) and info.get("success") is not False
                    and isinstance(passed, str) and passed):
                self.pwl("点选人机验证通过")
                return {"captcha_pass": passed}
            if response.status_code != 422:
                self.pwl(f"点选验证失败：HTTP {response.status_code}")
                return None
            self.pwl(f"点选验证未通过，刷新验证码（{attempt}/3）")
        self.pwl("点选验证连续失败，停止本次登录")
        return None

    def _image_captcha(self):
        response = self.session.get(f"{self._forum_url()}/api/forum/captcha/generate")
        if response.status_code != 200:
            self.pwl(f"获取验证码失败：HTTP {response.status_code}")
            return None
        info = response.json()
        image = info.get("img")
        if image and image.startswith("data:image/") and "," in image:
            try:
                image_bytes = base64.b64decode(image.split(",", 1)[1], validate=True)
            except ValueError:
                self.pwl("验证码图片数据无效")
                return None
            code = handle_yzm(image_bytes, t="img")
        else:
            # The official client also supports the older canvas-rendered response.
            code = info.get("image")
        if not code or not info.get("key"):
            self.pwl("未获取到有效的验证码")
            return None
        return {"captcha": code, "captcha_key": info["key"]}

    def login(self) -> bool:
        self._cached_sign_state = None
        tried_saved = False
        if self._load_saved_cookies():
            tried_saved = True
            state, logged_out = self._probe_sign_state()
            if state is not None:
                self._cached_sign_state = state
                self._save_session()
                self.pwl("论坛 2.0 会话有效，跳过重新登录")
                return True
            if hasattr(self.session.cookies, "clear"):
                self.session.cookies.clear()
            if logged_out:
                session_file = self._session_file()
                if session_file is not None and session_file.exists():
                    try:
                        session_file.unlink()
                    except OSError:
                        pass

        cookie_env = getattr(self, "_cookie_env", "")
        has_password = getattr(self, "_has_password_auth", True)
        if cookie_env:
            if not self._seed_env_cookies():
                self.pwl("SIGN_COOKIE_MOXING 格式无效")
                if not has_password:
                    return False
            else:
                state, _ = self._probe_sign_state()
                if state is not None:
                    self._cached_sign_state = state
                    self._save_session()
                    self.pwl("论坛 2.0 Cookie 登录成功")
                    return True
                if hasattr(self.session.cookies, "clear"):
                    self.session.cookies.clear()
                if not has_password:
                    self.pwl("SIGN_COOKIE_MOXING 已失效或未登录，请更新 Cookie")
                    return False
                self.pwl("Cookie 会话已失效，回退账号密码登录")
        elif tried_saved:
            self.pwl("缓存会话不可用，重新执行登录")

        if not has_password:
            return False
        ok = self._login()
        if ok:
            self._save_session()
        return ok

    def _login(self):
        page = self.session.get(f"{self._forum_url()}/login")
        if page.status_code != 200:
            self.pwl(f"论坛 2.0 初始化失败：HTTP {page.status_code}")
            return False
        if self._page_props(page) is None:
            return False
        for _ in range(3):
            captcha = self._captcha()
            if captcha is None:
                return False
            headers = self._api_headers()
            if not headers:
                return False
            response = self.session.post(
                f"{self._forum_url()}/api/forum/login",
                headers=headers,
                json={**captcha, "username": self.username, "password": self.password,
                      "sec": None, "secanswer": "", "remember": True},
            )
            try:
                info = response.json()
            except ValueError:
                self.pwl(f"论坛 2.0 登录未返回 JSON：HTTP {response.status_code}")
                return False
            if not isinstance(info, dict):
                self.pwl("论坛 2.0 登录响应格式无效")
                return False
            if info.get("code") == "TWO_FACTOR_REQUIRED":
                self.pwl("论坛账号已启用两步验证，需要完成当前登录验证")
                return False
            if response.status_code == 200 and info.get("success") is not False:
                if self._sign_state() is None:
                    return False
                self.pwl("论坛 2.0 登录成功")
                return True
            message = info.get("message", "登录失败")
            errors = info.get("errors") or {}
            if any(key in errors for key in ("captcha", "captcha_key", "captcha_pass")) or "验证码" in message:
                self.pwl("验证码错误，刷新重试")
                continue
            self.pwl(f"论坛 2.0 登录失败：{message}")
            return False
        return False

    def _probe_sign_state(self):
        page = self.session.get(f"{self._forum_url()}/forum/sign")
        if page.status_code in (401, 403):
            return None, True
        if page.status_code != 200:
            return None, False
        props = self._page_props(page, quiet=True)
        if props is None:
            return None, False
        auth = props.get("auth")
        if not isinstance(auth, dict) or not auth.get("user"):
            return None, True
        state = props.get("is_checked_in")
        if not isinstance(state, bool):
            return None, False
        return state, False

    def _sign_state(self, quiet=False):
        page = self.session.get(f"{self._forum_url()}/forum/sign")
        if page.status_code != 200:
            if not quiet:
                self.pwl(f"签到页面请求失败：HTTP {page.status_code}")
            return None
        props = self._page_props(page, quiet=quiet)
        if props is None:
            return None
        auth = props.get("auth")
        if not isinstance(auth, dict) or not auth.get("user"):
            if not quiet:
                self.pwl("论坛 2.0 未登录")
            return None
        state = props.get("is_checked_in")
        if not isinstance(state, bool):
            if not quiet:
                self.pwl("签到页面缺少有效的签到状态")
            return None
        return state

    def sign_v2(self) -> bool:
        cached = getattr(self, "_cached_sign_state", None)
        if cached is not None:
            self._cached_sign_state = None
            state = cached
        else:
            state = self._sign_state()
        if state is None:
            return False
        if state:
            self._save_session()
            self.pwl("今日已签到")
            return True
        captcha = self._captcha("signin")
        if captcha is None:
            return False
        headers = self._api_headers()
        if not headers:
            return False
        response = self.session.post(f"{self._forum_url()}/api/forum/check-in/sign", json=captcha, headers=headers)
        try:
            info = response.json()
        except ValueError:
            self.pwl(f"签到未返回 JSON：HTTP {response.status_code}")
            return False
        if not isinstance(info, dict):
            self.pwl("签到响应格式无效")
            return False
        message = info.get("message") or (info.get("data") or {}).get("message", "")
        already_signed = any(text in message for text in ("已签到", "已经签到", "已经签过", "今日已签"))
        if (response.status_code == 200 and info.get("success")) or already_signed:
            if self._sign_state() is not True:
                self.pwl("签到状态回读未确认成功")
                return False
            self._save_session()
            self.pwl(f"已确认今日签到：{message}")
            return True
        self.pwl(f"签到失败：HTTP {response.status_code} {message}")
        return False


if __name__ == "__main__":
    s = MoxingSign()
    s.run()
