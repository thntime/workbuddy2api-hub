# 小浣熊每日积分领取工作器

## 范围

提供可测试的领取状态机、可选官方页面适配、自动滑块领取、面板手动领取入口和定时领取。仅在用户显式配置并开启后运行；默认 `daily_claim_browser=false`。

- `backend/wb_raccoon_claim_worker.py`：mock-first 领取状态机与单账号锁（不自动过验证码，遇验证码转人工）。
- `backend/wb_raccoon_claim_browser.py`：mock-first 的官方页面适配（不自动过验证码）。
- `backend/wb_raccoon_claim_service.py`：依赖注入的进程内服务，无 HTTP 端点。
- `backend/wb_raccoon_claim_live.py`：复用账号网页会话的单账号领取入口，包含自动滑块助手：在官方工作台页面内调用 prepare、加载官方阿里云验证码 SDK，在 `captchaVerifyCallback` 内直接提交 `daily-claim`，并用带弧度、加速、回抽的拟人轨迹把滑块拖到轨道右端。
- `backend/wb_raccoon_claim_agent.py`：按账号串行执行并回读领取状态。
- `backend/wb_raccoon_claim_api.py`：面板异步任务与状态查询。

导入模块不会启动浏览器，也不会访问账号目录。浏览器测试使用本地假站点，不请求真实上游。

## 状态机

以下为 `wb_raccoon_claim_worker.py` / `wb_raccoon_claim_browser.py` 的 mock-first 契约；真实账号的 live 自动领取在此之前会先按下方「自动滑块」流程尝试。

| 输入 | 行为 | 输出 |
| --- | --- | --- |
| 已领取或当天 `daily_grant` 已确认 | 不启动领取 | `already_claimed` |
| `claimable`，官方页面无需人工验证 | 页面准备、点击领取、状态回读 | `claimed` |
| 出现官方人机验证 | 停止并交给用户，不自动处理 | `action_required` / `human_required` |
| `1000204` | 已领取 | `already_claimed` |
| `1000205` 或结果未确认 | 只读核验，绝不重复提交 | `processing` / `unknown` |
| `1000203` / `1000207` | 重新准备一次，仍失败则停止 | `not_eligible` |
| 风控冷却 / 登录失效 | 不启动领取 | `cooldown` / `auth_required` |
| 同账号重复启动 | 拒绝并发 | `busy` |

## 自动滑块（live）

真实账号走 `wb_raccoon_claim_live.run` → `attempt` → `auto_claim`：

1. 沿用账号自带的官方网页登录态，在 `/work/home` 里用账号 Bearer token 调 `daily-claim/prepare`；
2. 在官方页面注入官方 `AliyunCaptcha.js`，用 `initAliyunCaptcha`（popup、320×40、`SceneId=1pkmy0x3`、`prefix=hk1r5l`）起验证；
3. 在 `captchaVerifyCallback` 回调里直接以 `{claim_token, captcha_param}` 提交 `POST /api/web/points/v2/daily-claim`，不在回调外重放验证码参数；
4. 用曲线、变速、微回抽的拟人轨迹把 `#aliyunCaptcha-sliding-slider` 拖到轨道右端；
5. 成功以 `setting_info` 回读 `daily_claim.status == claimed` 为准。`0` 领取成功；`1000204` 记为 `already_claimed`；`1000201` 在每档最多 2 轮内重试；`1000205` 或结果未知只读核验并停止，绝不重放 `daily-claim`；
6. 画像按 `android-webview` → `iphone-safari` → `chrome-desktop` 顺序，每档最多 2 轮、每轮最多拖动 3 次；全部失败才落 `human_required`，`--wait-human` 人工兜底保留。

**代理环境**：账号没有自己的 proxy 时，`make_session` 给浏览器进程一份去掉继承的 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`（含小写）的环境（不改 `os.environ`），让 `xiaohuanxiong.com` 走直连；容器全局 Clash 出口经实测会让阿里云滑块稳定返回 `1000201 captcha_invalid`。该处理只影响这次浏览器会话，其它请求仍走原环境；账号级 `proxy` 存在时保持原行为。

自动领取默认 `headless=True`；`--force` 是仅 CLI 的自检参数（默认关，不接入调度/面板），对已领取账号只验证滑块回执，不重复加分。旧 `wb_raccoon_claim_worker.py` 与 `wb_raccoon_claim_browser.py` 仍保持「不自动过验证码」的 mock-first 契约。

## 启用条件

此功能需要用户自行准备：

1. Python Playwright；
2. 可执行的 Chromium（Playwright 自带或 `WB_RACCOON_BROWSER` 指定）；
3. 官方网页登录会话所需的账号凭据；
4. 如使用 `--wait-human` 人工兜底，需要可见的图形环境。

仓库本身的分发包不携带 Playwright/Chromium，因此 `daily_claim_browser` 默认关闭；探测功能不受影响。

通过环境变量或启动参数指定实际部署路径：

- `WB_ACCOUNTS_DIR`：账号目录；
- `WB_RACCOON_CLAIM_PYTHON`：安装了 Playwright 的 Python 解释器；
- `WB_RACCOON_BROWSER`：Chromium 可执行文件。

以上路径不会硬编码到仓库。调度器沿用部署中的 `schedule.checkin` 时段；面板手动入口为 `POST /raccoon/accounts/daily-claim`，使用 `mode=status` 查询异步任务。

## 手动执行

在应用源码目录运行：

```bash
python -u backend/wb_raccoon_claim_live.py <uid> \
  --accounts-dir /path/to/accounts \
  --executable /path/to/chromium \
  --profile /path/to/browser-profile \
  --output /path/to/claim-result.json
```

人工兜底时加 `--headed --wait-human`。仅用于自有账号。网页凭据不通过 HTTP 接口传递；不保存手机号或密码。自动流程的用户代理、画像与轨迹移植自 Bring5/raccoon-checkin（MIT），验证码通过率随上游风控波动，不保证每次成功；失败后不要频繁重试。

## 运行测试

```bash
python tests/_test_raccoon_claim_slider.py
python tests/_test_raccoon_claim_worker.py
python tests/_test_raccoon_claim_agent.py
WB_TEST_BROWSER_EXECUTABLE=/path/to/chromium \
  python tests/_test_raccoon_claim_browser.py
```

`_test_raccoon_claim_slider.py` 用本地假页和假阿里云 SDK 跑真实 Playwright；不访问真阿里云或生产，缺少 Playwright 时跳过。浏览器测试仅访问测试启动的 `127.0.0.1` 假站点；缺少 Playwright 或 `WB_TEST_BROWSER_EXECUTABLE` 时跳过。生产接入使用跨平台 UID 文件锁，成功后回读领取状态和余额；失败必须保留失败结果，不得记为已到账。
