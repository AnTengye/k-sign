# k-sign 青龙部署

## 启动青龙

项目镜像基于青龙 `2.20.2-debian`，并在构建时安装签到脚本所需的 Python 依赖：

```bash
docker compose build
docker compose up -d
```

默认监听 `0.0.0.0:5700`。可以通过 `QL_BIND_ADDRESS` 和 `QL_PORT` 调整，例如仅允许本机访问：

```bash
QL_BIND_ADDRESS=127.0.0.1 docker compose up -d
```

## 拉取签到脚本

```bash
ql repo "https://github.com/AnTengye/k-sign.git" "" "onnx|json|base|notify|gifcode|tools|expired|slidecode|test|dupan_signing|examples" "onnx|json|base.py|notify.py|gifcode.py|tools.py|slidecode.py|dupan_signing.py" "" "py|onnx|json" ""
```

## 每日签到汇总通知

各个签到任务执行完毕后默认不再单独推送通知，而是将当日执行结果写入 `/ql/data/ksign_summary/YYYY-MM-DD.json`（本地回退 `data/ksign_summary/`），由 `daily_summary.py`（默认每天 `20:30`）统一汇总推送一条通知：

```text
【今日成功X条，失败X条，失败任务：xx、xx】
```

如需恢复每个任务单独推送通知，可在青龙环境变量中设置 `SIGN_NOTIFY_EACH=1`。

## 本地测试

```bash
python3 -m unittest discover -v
```

## 独立登录示例

`examples/` 仅存放手动运行的示例，不注册青龙定时任务，拉库命令将其排除。
欧洲GO登录示例 `examples/eurgo.py` 继承 `BaseSign`，处理登录表单和图片验证码，
回读订单页确认登录态后输出 Cookie。默认执行只显示用法，不发起登录请求。

需要使用时，在仓库根目录手动运行：

```bash
export SIGN_UP_EURGO='用户名|密码'
python3 -m examples.eurgo --run
```

账号密码通过环境变量提供，Cookie 仅输出到终端，不加入通知内容。

## New API 站点签到

`newapi.py` 支持多个站点，可在青龙环境变量中为每个站点使用相同后缀配置。
例如南梁 API（`api.llm.pm`）使用个人访问令牌签到：

```text
SIGN_URL_NEWAPI_LLMPM=https://api.llm.pm
SIGN_TOKENS_NEWAPI_LLMPM=5073|<个人访问令牌>
```

账号 ID 使用 `/api/user/self` 返回的 `id`。令牌配置每行一个 `user_id|token`，
无需同时设置该站点的 `SIGN_UP_NEWAPI_LLMPM`；其他站点仍可使用原有的账号密码配置。
只在青龙环境变量中保存真实令牌，不要写入仓库。

已有的 `newapi.py` 定时任务会自动发现这些站点，无需为每个站点新建任务。
脚本先读取今日签到状态，已签到时直接跳过。

## 魔性论坛签到

`moxing.py` 使用论坛 2.0 登录及签到接口，沿用现有配置：

```text
SIGN_UP_MOXING=用户名|密码
SIGN_URL_MOXING=https://mox.live
```

`SIGN_URL_MOXING` 可省略，旧地址 `https://moxing.app` 会自动映射到 2.0 域名。
脚本默认将登录后的持久会话 Cookie 以 `0600` 权限保存在状态目录（可通过 `SIGN_STATE_DIR_MOXING` 指定，容器默认 `/app/Dumb-Panel/moxing` 或 `/ql/data/moxing`，本地默认 `data/moxing`），次日起优先复用有效会话直接完成无验证码签到，仅在会话过期时自动回退账号密码登录。
也可选配置 `SIGN_COOKIE_MOXING`（可单独使用免填 `SIGN_UP_MOXING`，或与 `SIGN_UP_MOXING` 同时配置作失效兜底）。
脚本从页面读取各场景的验证方式：登录的原生 GoCaptcha 文字点选使用现有
`ddddocr==1.5.6` 的文字检测、默认和 Beta OCR 模型匹配坐标，服务端校验通过后
提交 `captcha_pass` 登录；每日签到场景为 `none` 时直接提交，不再请求图片验证码。
已签到时跳过提交，成功后重新读取账号签到状态确认结果。

点选识别或校验每轮最多尝试三题，无法唯一匹配时换题；遇到限流立即停止。
如站点改为 Turnstile 等未支持的验证方式或账号启用两步验证，脚本会提示人工处理并报失败。
2026-11-14 已通过真实账号登录、签到及重复执行验证，无需升级依赖或手动导入 Cookie。

## 百度网盘任务中心签到

`dupan.py` 已切换为 App「成长值任务 / 去签到」对应的 `/coins/taskcenter/signin`。
只执行签到。每日答题、任务上报和答题领奖已停用，人工 `--claim-probe` 入口已撤下；无需额外添加参数。

当前使用 2026-09-08 成功验证的 S1 集合：完整 Cookie、8 个已验证静态客户端字段和
User-Agent，以及本地新生成的 `rand/time`。支持导入私有登录资料，或使用
`SIGN_COOKIE_DUPAN`、`SIGN_CLIENT_DUPAN`、`SIGN_USER_AGENT_DUPAN` 三个变量。
仅沿用旧 Cookie 变量不够，缺少静态字段时会停止。

```bash
# 离线导入登录资料（不会覆盖已有文件，不请求百度）
python3 dupan.py --import-auth /private/path/baidu-auth.json

# 登录及签到状态只读检查，不提交也不推送通知
python3 dupan.py --status

# 正常签到，使用现有 k-sign 通知设置
python3 dupan.py
```

完整配置、持久目录和验证范围见 [百度网盘签到说明](docs/dupan.md)。

## 爱丽丝书屋每日经验任务

`alicesw.py` 对接爱丽丝书屋新版 `/api/v1` 接口，自动完成三项每日经验任务并回读 `/api/v1/users/me/experience` 与 `/api/v1/users/me/experience-logs` 核验到账状态：

- **每日登录**：`+10 EXP`（通过 `POST /api/v1/auth/login` + 图片验证码自动识别触发；当日已入账时直接复用持久会话，不再重复登录）
- **每日阅读**：`+5 EXP / 章`，上限 `50 EXP`（拉取未读免费章节并按 `Asia/Shanghai` 自然日校验剩余额度）
- **每日分享**：`+5 EXP / 本`，上限 `15 EXP`（调用 `POST /api/v1/books/{id}/share`，`channel="link"`，不发公开动态）

环境变量配置：

```text
SIGN_UP_ALICESW=邮箱|密码
# 可选：自定义站源，留空默认使用 https://www.alicesw.com 并在遇到拦截/不可达时自动切换可用镜像
SIGN_URL_ALICESW=https://www.alicesw.com
# 可选：令牌会话（refresh_token 或 access_token|refresh_token）；注意刷新令牌不会触发每日登录 +10 EXP
SIGN_TOKEN_ALICESW=
# 可选：代理开关（默认开启，未设置 SIGN_UP_PROXY 时自动直连）
SIGN_PROXY_ALICESW=on
```

会话令牌及已读/已分享记录默认以 `0600` 权限保存在状态目录（`SIGN_STATE_DIR_ALICESW` / `/app/Dumb-Panel/alicesw` / `/ql/data/alicesw` / `data/alicesw`）。也支持只读状态检查：

```bash
python3 alicesw.py --status
```
