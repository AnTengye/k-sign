# -*- coding:utf-8 -*-
"""
cron: 0 0 8 * * *
new Env('司机社签到');
"""

import hashlib
from http.cookiejar import Cookie
import json
import os
from pathlib import Path
import tempfile
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from scrapy import Selector

from base import BaseSign


COOKIE_FIELDS = (
    "version", "name", "value", "port", "port_specified", "domain",
    "domain_specified", "domain_initial_dot", "path", "path_specified",
    "secure", "expires", "discard", "comment", "comment_url", "rfc2109",
)


def state_directory() -> Path:
    custom = os.getenv("SIGN_STATE_DIR_SJS", "").strip()
    if custom:
        return Path(custom).expanduser().resolve()
    summary_dir = os.getenv("SIGN_SUMMARY_DIR", "").strip()
    if summary_dir:
        return Path(summary_dir).expanduser().resolve() / "sijis"
    if Path("/app/Dumb-Panel").is_dir():
        return Path("/app/Dumb-Panel/sijis")
    if Path("/ql/data").is_dir():
        return Path("/ql/data/sijis")
    return Path(__file__).resolve().parent / "data/sijis"


def _write_private_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".sijis-", dir=path.parent)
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


class SiJiSSign(BaseSign):
    def __init__(self):
        super(SiJiSSign, self).__init__("https://xsijishe.net", app_name="司机社", app_key="SJS", proxy=True)
        self.retry_times = 3
        self.login_type = "login_cookie" if os.getenv("SIGN_COOKIE_SJS") else "login"
        self.login_resp_success = r"succeedhandle_login\('(.*?)'"
        self.login_resp_error = r'errorhandle_login\((.*?),'
        self.login_page_path = "member.php?mod=logging&action=login&infloat=yes&handlekey=login&inajax=1&ajaxtarget=fwin_content_login"
        # 支持的方法
        self.exec_method = ["sign"]
        # 签到配置
        self.index_path = 'k_misign-sign.html'
        self.form_hash_xpath = '//*[@id="scbar_form"]/input[2]/@value'
        self.sign_path = "plugin.php?id=k_misign:sign&operation=qiandao&format=empty&formhash=%s"
        self.sign_text_xpath = '//*[@id="wp"]//div[contains(text(),"签到")]/text()'
        self.sign_text = '您今天还没有签到'
        self._state_dir = state_directory()
        self._cached_sign_page = None

    def _allowed_domains(self) -> set:
        host = getattr(getattr(self, "url_info", None), "hostname", None) or urlparse(self.base_url).hostname
        return {host.strip().lower()} if isinstance(host, str) and host.strip() else set()

    def _source_digest(self) -> str:
        payload = f"up|{self.base_url}|{getattr(self, 'username', '')}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _session_file(self):
        state_dir = getattr(self, "_state_dir", None)
        if state_dir is None:
            return None
        return Path(state_dir) / "session.json"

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
            self.pwl("保存司机社会话失败，继续执行本次流程")

    def _has_valid_session(self) -> bool:
        index_path = getattr(self, "index_path", "k_misign-sign.html")
        page = self.session.get(f"{self.base_url}/{index_path}")
        if page.status_code != 200:
            return False
        text = page.text or ""
        selector = Selector(response=page)
        if selector.xpath('//form[.//input[@name="password"]]'):
            return False
        logged_in = bool(
            selector.xpath('//a[contains(@href,"action=logout")]')
            or selector.xpath('//span[contains(concat(" ",normalize-space(@class)," ")," btnvisted ")]')
            or (getattr(self, "username", "") and self.username in text)
        )
        if logged_in:
            self._cached_sign_page = page
            return True
        return False

    def _login(self) -> bool:
        self._cached_sign_page = None
        if self._load_saved_cookies():
            if self._has_valid_session():
                self.pwl("司机社会话有效，跳过重新登录")
                return True
            if hasattr(self.session.cookies, "clear"):
                self.session.cookies.clear()
        page = self.session.get(f"{self.base_url}/member.php?mod=logging&action=login")
        if page.status_code != 200:
            headers = getattr(page, "headers", None)
            cf_mitigated = headers.get("cf-mitigated") if hasattr(headers, "get") else None
            suffix = f"（cf-mitigated={cf_mitigated}）" if isinstance(cf_mitigated, str) and cf_mitigated else ""
            self.pwl(f"登录页面请求失败：HTTP {page.status_code}{suffix}")
            return False
        selector = Selector(response=page)
        if selector.re(r"updateseccode\('\w+"):
            ok = self._code_login()
            if ok:
                self._save_session()
            return ok
        form = selector.xpath('//form[.//input[@name="password"]]')
        form_hash = form.xpath('.//input[@name="formhash"]/@value').get()
        action = form.xpath('@action').get()
        if not form_hash or not action:
            self.pwl("未找到有效的登录表单")
            return False
        response = self.session.post(
            urljoin(page.url, action),
            params={"inajax": "1", "handlekey": "login"},
            headers={"Referer": page.url, "Origin": self.base_url},
            data={"formhash": form_hash, "username": self.username, "password": self.password,
                  "questionid": "0", "answer": "", "cookietime": "2592000",
                  "referer": f"{self.base_url}/forum.php"},
        )
        resp_selector = Selector(response=response)
        result = resp_selector.re(self.login_resp_success)
        if response.status_code == 200 and result:
            self.session.get(urljoin(self.base_url, result[0]))
            self._save_session()
            self.pwl("登录成功")
            return True
        error_pattern = getattr(self, "login_resp_error", r'errorhandle_login\((.*?),')
        err_result = resp_selector.re(error_pattern) if response.status_code == 200 else []
        if err_result:
            self.pwl(f"登录失败：{err_result[0]}")
        else:
            headers = getattr(response, "headers", None)
            cf_mitigated = headers.get("cf-mitigated") if hasattr(headers, "get") else None
            suffix = f"（cf-mitigated={cf_mitigated}）" if isinstance(cf_mitigated, str) and cf_mitigated else ""
            self.pwl(f"登录失败：HTTP {response.status_code}{suffix}")
        return False

    def sign(self) -> bool:
        page = getattr(self, "_cached_sign_page", None)
        self._cached_sign_page = None
        if page is None:
            page = self.session.get(f"{self.base_url}/{self.index_path}")
        if page.status_code != 200:
            self.pwl(f"签到页面请求失败：HTTP {page.status_code}")
            return False
        selector = Selector(response=page)
        signed_xpath = '//span[contains(concat(" ",normalize-space(@class)," ")," btnvisted ")]'
        if selector.xpath(signed_xpath):
            self._save_session()
            self.pwl("今日已签到，已确认页面状态")
            return True
        form_hash = selector.xpath('//input[@name="formhash"]/@value').get()
        if not form_hash or not self._get_sign(form_hash):
            self.pwl("未确认签到成功")
            return False
        confirmed = self.session.get(f"{self.base_url}/{self.index_path}")
        if confirmed.status_code == 200 and Selector(response=confirmed).xpath(signed_xpath):
            self._save_session()
            self.pwl("签到成功，已回读今日签到状态")
            return True
        self.pwl("签到状态回读未确认成功")
        return False

if __name__ == "__main__":
    s = SiJiSSign()
    s.run()
