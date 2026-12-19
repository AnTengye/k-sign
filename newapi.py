# -*- coding:utf-8 -*-
"""
cron: 0 12 8 * * *
new Env('new-api每日签到');

Multi-site support via environment variable naming convention:
  SIGN_URL_NEWAPI_<SUFFIX>  - Site URL (e.g. SIGN_URL_NEWAPI_A, SIGN_URL_NEWAPI_B)
  SIGN_UP_NEWAPI_<SUFFIX>   - Username/password (e.g. SIGN_UP_NEWAPI_A)
  SIGN_TOKENS_NEWAPI_<SUFFIX> - One user_id|token per line for token check-in

Backward compatible: plain SIGN_URL_NEWAPI / SIGN_UP_NEWAPI still works.
"""

import os
import re
import sys

from base import BaseSign, SignExecutionError, record_daily_result


class NewApiSign(BaseSign):
    def __init__(self, app_key="NEWAPI", app_name="new-api", token_entry=None, auto_user_app_name=False):
        if token_entry is None:
            token_entries = collect_token_entries(app_key)
            if len(token_entries) == 1:
                token_entry = token_entries[0]
        restore_up = None
        if token_entry is not None:
            env_key = f"SIGN_UP_{app_key}"
            restore_up = os.environ.get(env_key)
            if restore_up is None:
                os.environ[env_key] = "token-user|token-auth"
        try:
            super(NewApiSign, self).__init__("", app_name=app_name, app_key=app_key)
        finally:
            if token_entry is not None:
                env_key = f"SIGN_UP_{app_key}"
                if restore_up is None:
                    os.environ.pop(env_key, None)
                else:
                    os.environ[env_key] = restore_up
        self.login_type = "login"
        self.exec_method = ["sign"]
        self.skip_login = False
        self.skip_reason = ""
        self.token_entry = token_entry
        self._auto_user_app_name = bool(auto_user_app_name)

    def pre(self):
        if self.token_entry is not None:
            return
        status = self._get_status()
        if status is None:
            return
        if status.get("turnstile_check"):
            self.pwl("Turnstile 已启用，跳过登录")
            self.skip_login = True
            self.skip_reason = "Turnstile 已启用"
            return
        if not status.get("checkin_enabled", True):
            self.pwl("签到未启用，跳过登录")
            self.skip_login = True
            self.skip_reason = "签到未启用"

    def _get_status(self):
        try:
            resp = self.session.get(f"{self.base_url}/api/status")
        except Exception as e:
            self.pwl(f"状态请求失败: {e}")
            return None
        if resp.status_code != 200:
            self.pwl(f"状态请求失败: HTTP {resp.status_code}")
            return None
        try:
            return resp.json()
        except Exception:
            self.pwl(f"状态解析失败: {resp.text}")
            return None

    def _login(self):
        if self.token_entry is not None:
            user_id, token = self.token_entry
            self.session.headers.update({
                "Authorization": f"Bearer {token}",
            })
            if user_id:
                self.session.headers.update({"New-Api-User": str(user_id)})
                return True
            try:
                resp = self.session.get(f"{self.base_url}/api/user/self")
            except Exception as e:
                self.pwl(f"获取用户信息失败: {e}")
                return False
            if resp.status_code != 200:
                self.pwl(f"令牌校验失败: HTTP {resp.status_code}")
                return False
            try:
                data = resp.json()
            except Exception:
                self.pwl(f"用户信息解析失败: {resp.text}")
                return False
            if not isinstance(data, dict) or data.get("success") is False:
                msg = data.get("message", "令牌校验失败") if isinstance(data, dict) else "令牌校验失败"
                self.pwl(msg)
                return False
            user_data = data.get("data")
            resolved_id = user_data.get("id") if isinstance(user_data, dict) else None
            if resolved_id is not None:
                self.session.headers.update({"New-Api-User": str(resolved_id)})
                if getattr(self, "_auto_user_app_name", False):
                    self.app_name = f"new-api-{self.app_key}-{resolved_id}"
            return True
        if self.skip_login:
            return True
        payload = {"username": self.username, "password": self.password}
        try:
            resp = self.session.post(f"{self.base_url}/api/user/login", json=payload)
        except Exception as e:
            self.pwl(f"登录请求失败: {e}")
            return False
        if resp.status_code != 200:
            self.pwl(f"登录失败: HTTP {resp.status_code}")
            return False
        try:
            data = resp.json()
        except Exception:
            self.pwl(f"登录解析失败: {resp.text}")
            return False
        if not data.get("success", False):
            self.pwl(data.get("message", "登录失败"))
            return False
        if data.get("data", {}).get("require_2fa"):
            self.pwl("已启用 2FA，跳过登录")
            return False
        user_id = data.get("data", {}).get("id")
        if user_id is None:
            self.pwl("登录返回缺少用户ID，无法设置 New-Api-User")
            return False
        self.session.headers.update({"New-Api-User": str(user_id)})
        return True

    def sign(self):
        if self.skip_login:
            self.pwl(f"跳过签到: {self.skip_reason}")
            return True
        try:
            resp = self.session.get(f"{self.base_url}/api/user/checkin")
        except Exception as e:
            self.pwl(f"签到状态请求失败: {e}")
            return False
        if resp.status_code != 200:
            self.pwl(f"签到状态请求失败: HTTP {resp.status_code}")
            return False
        try:
            data = resp.json()
        except Exception:
            self.pwl(f"签到状态解析失败: {resp.text}")
            return False
        if not data.get("success", False):
            self.pwl(data.get("message", "获取签到状态失败"))
            return False
        stats = data.get("data", {}).get("stats", {})
        if stats.get("checked_in_today"):
            self.pwl("今日已签到")
            return True

        try:
            resp = self.session.post(f"{self.base_url}/api/user/checkin")
        except Exception as e:
            self.pwl(f"签到请求失败: {e}")
            return False
        if resp.status_code != 200:
            self.pwl(f"签到失败: HTTP {resp.status_code}")
            return False
        try:
            data = resp.json()
        except Exception:
            self.pwl(f"签到解析失败: {resp.text}")
            return False
        if not data.get("success", False):
            self.pwl(data.get("message", "签到失败"))
            return False
        self.pwl(data.get("message", "签到成功"))
        return True


def collect_token_entries(app_key):
    raw_value = os.getenv(f"SIGN_TOKENS_{app_key}", "")
    entries = []
    for index, line in enumerate(raw_value.splitlines(), 1):
        value = line.strip()
        if not value:
            continue
        if "|" in value:
            parts = value.split("|", 1)
            user_id, token = parts[0].strip(), parts[1].strip()
            if not user_id or not token:
                raise ValueError(f"SIGN_TOKENS_{app_key} 第 {index} 行格式无效，应为 user_id|token 或纯 token")
            entries.append((user_id, token))
        else:
            if any(ch.isspace() for ch in value):
                raise ValueError(f"SIGN_TOKENS_{app_key} 第 {index} 行格式无效，应为 user_id|token 或纯 token")
            entries.append((None, value))
    return entries


def discover_app_keys():
    return sorted(set(
        re.sub(r"^SIGN_URL_", "", key)
        for key in os.environ
        if key.startswith("SIGN_URL_NEWAPI")
    ))


def run_site(app_key):
    token_entries = collect_token_entries(app_key)
    if token_entries:
        all_success = True
        for index, token_entry in enumerate(token_entries, 1):
            user_id, _ = token_entry
            if user_id:
                app_name = f"new-api-{app_key}-{user_id}"
                auto_user_app_name = False
            else:
                app_name = f"new-api-{app_key}" if len(token_entries) == 1 else f"new-api-{app_key}-{index}"
                auto_user_app_name = True
            print(f"[{app_key}] Token {index}/{len(token_entries)} user_id={user_id or 'auto'}")
            try:
                signer = NewApiSign(
                    app_key=app_key,
                    app_name=app_name,
                    token_entry=token_entry,
                    auto_user_app_name=auto_user_app_name,
                )
                signer.run()
            except Exception as e:
                print(f"[{app_key}] Token user_id={user_id or 'auto'} failed: {e}")
                if not isinstance(e, SignExecutionError):
                    try:
                        record_daily_result(app_name, False)
                    except Exception as rec_err:
                        print(f"记录每日汇总结果失败: {rec_err}")
                all_success = False
        return all_success

    signer = NewApiSign(app_key=app_key, app_name=f"new-api-{app_key}")
    signer.run()
    return True


def main():
    keys = discover_app_keys()
    failed = False
    if not keys:
        print("No SIGN_URL_NEWAPI* environment variables found")
        failed = True
    for i, app_key in enumerate(keys, 1):
        print(f"[{i}/{len(keys)}] Processing: {app_key}")
        try:
            if not run_site(app_key):
                failed = True
        except Exception as e:
            print(f"[{app_key}] Failed: {e}")
            if not isinstance(e, SignExecutionError):
                try:
                    record_daily_result(f"new-api-{app_key}", False)
                except Exception as rec_err:
                    print(f"记录每日汇总结果失败: {rec_err}")
            failed = True
    return not failed


if __name__ == "__main__":
    if not main():
        sys.exit(1)
