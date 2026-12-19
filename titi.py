# -*- coding:utf-8 -*-
"""
cron: 0 2 8 * * *
new Env('titi签到');
"""
import json

from base import BaseSign


class TitiSign(BaseSign):
    def __init__(self):
        super(TitiSign, self).__init__("https://www.titizz.com", app_name="titi", app_key="TITI", proxy=True)
        # 登录配置
        self.login_type = "login"
        # 支持的方法
        self.is_sign = False
        self.exec_method = ["sign"]
        self.sign_path = "wp-json/b2/v1/userMission"

    def _api_headers(self):
        return {
            'authority': self.url_info.hostname,
            'accept': 'application/json, text/plain, */*',
            'accept-language': 'zh-CN,zh;q=0.9',
            'cache-control': 'no-cache',
            'origin': self.base_url,
            'pragma': 'no-cache',
            'referer': f'{self.base_url}/post',
            'sec-ch-ua': '"Google Chrome";v="119", "Chromium";v="119", "Not?A_Brand";v="24"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"Windows"',
            'sec-fetch-dest': 'empty',
            'sec-fetch-mode': 'cors',
            'sec-fetch-site': 'same-origin',
            'content-type': 'application/json'
        }

    @staticmethod
    def _mission_signed(mission) -> bool:
        if not isinstance(mission, dict):
            return False
        raw_credit = mission.get("credit")
        try:
            credit = float(raw_credit or 0)
        except (TypeError, ValueError):
            credit = 0.0
        date_text = str(mission.get("date") or "").strip()
        return credit > 0 or bool(date_text)

    def _login(self):
        """
        通用登录（不含验证码）
        :return:
        """
        print(f"进行 {self.username} 登录")
        url = f"{self.base_url}/wp-json/jwt-auth/v1/token"

        response = self.session.post(url, headers=self._api_headers(), json={
            "username": self.username,
            "password": self.password
        })
        if response.status_code == 200:
            response_info = json.loads(response.text)
            name = response_info.get("name")
            if not name:
                self.pwl("登录失败，请检查返回值")
                return False
            score = response_info.get("credit")
            token = response_info.get("token")
            if not token:
                self.pwl("登录失败，缺少 token")
                return False
            token_header = {
                "Authorization": "Bearer " + token
            }
            self.session.headers.update(token_header)
            self.pwl(f"登录信息：用户名{name},当前积分：{score}")
            return self.get_mission()
        self.pwl('登录失败' + response.text)
        return False

    def get_info(self):
        url = f"{self.base_url}/wp-json/b2/v1/getUserInfo"
        response = self.session.post(url, headers=self._api_headers())
        if response.status_code == 200:
            response_info = json.loads(response.text)
            finish = response_info.get("user_data", {}).get("task_", {}).get("finish")
            if finish not in (0, 1):
                self.pwl("用户信息缺少有效的签到状态")
                return False
            self.is_sign = finish == 1
            self.pwl(f"签到状态:{self.is_sign}")
            return True
        else:
            self.pwl(f"获取用户信息失败：HTTP {response.status_code}")
            return False

    def get_mission(self) -> bool:
        url = f"{self.base_url}/wp-json/b2/v1/getUserMission"
        response = self.session.post(url, headers=self._api_headers(), json={
            "count": 1,
            "paged": 1
        })
        if response.status_code != 200:
            self.pwl(f"获取签到任务状态失败：HTTP {response.status_code}")
            return False
        try:
            response_info = json.loads(response.text)
        except ValueError:
            self.pwl("获取签到任务状态失败：返回值不是有效 JSON")
            return False
        mission = response_info.get("mission") if isinstance(response_info, dict) else None
        if not isinstance(mission, dict) or ("credit" not in mission and "date" not in mission):
            self.pwl("获取签到任务状态失败：返回值缺少 mission 字段")
            return False
        self.is_sign = self._mission_signed(mission)
        self.pwl(
            f"签到状态:{self.is_sign}（今日签到积分：{mission.get('credit', 0)}，"
            f"连续签到：{mission.get('always', 0)}天）"
        )
        return True

    def sign(self) -> bool:
        if self.is_sign:
            self.pwl("已经签到过了，跳过")
            return True
        response = self.session.post(f"{self.base_url}/{self.sign_path}", headers=self._api_headers())
        if response.status_code == 200:
            try:
                response_info = json.loads(response.text)
            except ValueError:
                self.pwl("签到失败，返回值不是有效 JSON")
                return False
            if isinstance(response_info, str):
                self.pwl(f"签到失败，请检查返回值:{response_info}")
                return False
            if not isinstance(response_info, dict):
                self.pwl(f"签到失败，请检查返回值:{response_info}")
                return False
            mission = response_info.get("mission") if isinstance(response_info.get("mission"), dict) else response_info
            raw_score = mission.get("credit")
            try:
                score = float(raw_score or 0)
            except (TypeError, ValueError):
                score = 0.0
            if score > 0:
                score_display = int(score) if score.is_integer() else score
                if self.get_mission() and self.is_sign:
                    self.pwl(f"签到成功：获得积分：{score_display}")
                    return True
                self.pwl("签到后回读未确认今日签到状态")
                return False
            if self.get_mission() and self.is_sign:
                self.pwl("今日已签到，已回读确认状态")
                return True
            self.pwl(f"签到失败，请检查返回值:{response_info}")
            return False
        self.pwl('签到失败' + response.text)
        return False


if __name__ == "__main__":
    s = TitiSign()
    s.run()
