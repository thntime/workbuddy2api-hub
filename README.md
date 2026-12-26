# WorkBuddy2API-Hub — 多出口本地 API 网关中枢

**简体中文** | [English](README_EN.md)

> [!IMPORTANT]
> **项目说明**：本项目为原仓库 `ardeyouxipianyi/workbuddy2api-hub` 原作者继续开发与持续维护的后续版本。
>
> **官方交流群**：[https://t.me/wb2api_hub](https://t.me/wb2api_hub)
>
> **赞助与合作**：诚邀赞助本项目持续开发与维护，欢迎联系 [ardeyouxipianyi@gmail.com](mailto:ardeyouxipianyi@gmail.com)，或通过官方交流群联系。
>
> **凭证安全**：本网关在本地运行并仅从本地账号目录（源码新装 `data/accounts/`，便携/Docker 发行包 `accounts/`）读取用户导入的凭证，不包含任何第三方上传或隐蔽收集逻辑。如曾暴露到公网，请立即停止暴露并前往官方吊销授权。

> [!WARNING]
> **风险提示**：2026-10-23 起上游显著收紧非官方客户端拦截；本项目仅供协议学习与个人自用，请优先使用官方客户端，勿用主账号、勿共享或转售，使用导致的限流、风控或封禁由使用者自行承担。

<p align="center">
  <a href="https://github.com/thntime/workbuddy2api-hub/releases"><img src="https://img.shields.io/badge/Release-v2.8.8.3-2496ED?style=flat-square" alt="Version 2.8.8.3"></a>
  <img src="https://img.shields.io/badge/Python-3.9+-blue.svg?style=flat-square" alt="Python">
  <img src="https://img.shields.io/badge/API-OpenAI_Compatible-412991?style=flat-square" alt="OpenAI API">
  <img src="https://img.shields.io/badge/Dual_Engine-Python_&_Go-0DBD8B?style=flat-square" alt="Dual Engine">
  <img src="https://img.shields.io/badge/License-MIT-green.svg?style=flat-square" alt="License">
</p>

## 合作伙伴

<a href="https://www.ipwo.net/?ref=githubworkbuddy2apihub"><img width="5120" height="601" alt="IPWO 住宅代理" src="https://github.com/user-attachments/assets/e74e1c0a-d60f-46df-ae2f-84cbfb796db2" /></a>

IPWO动态住宅代理免费测试，静态住宅代理低至9.9元/月/条，覆盖195+地区纯净代理资源。
支持 HTTP(S) 和 SOCKS5 协议、国家与城市级定位及灵活会话设置，可为 AI API 网关、多账号管理和跨区域网络访问提供代理支持。优惠码：`0204`

注册地址：https://www.ipwo.net/?ref=githubworkbuddy2apihub

---

<a href="https://proxylane.dev/go/wb2api-gh"><img width="2560" height="320" alt="ProxyLane 住宅代理" src="https://github.com/thntime/workbuddy2api-hub/releases/download/v2.8.0/proxylane_workbuddy2api_2560x320.png" /></a>

ProxyLane：原生静态 ISP 和动态住宅代理，支持 HTTP 和 SOCKS5，可以给每个账号的代理槽配一个固定 IP。98.7%的住宅 IP 经 Scamalytics 评定为低风险。群友首单输入优惠码 `WB2API30` 享 7 折，静态ISP、住宅、手机代理都适用。

注册地址：https://proxylane.dev/go/wb2api-gh

## 核心特性

- **五出口统一接口**：聚合 WorkBuddy（国际版 / 国内版）、CodeArts、小浣熊（Raccoon）与 QuWork（网页版登录态，默认关闭），提供标准 OpenAI Chat / Responses（及可选 Anthropic Messages）接口，适配 Codex、Claude Code、NextChat 等客户端。
- **开箱即用与多端部署**：提供 Windows 便携版、Docker / NAS（群晖 / 飞牛 / 绿联）一键部署与源码运行，内置 Python / Go 双内核可随时切换。
- **多账号池与出口隔离**：支持浏览器 OAuth 导入、每账号独立 HTTP/SOCKS5 代理槽、设备指纹隔离、配额轮转与自动故障转移。
- **自动化福利与签到**：内置国内版成长任务与运营福利、国际版每日签到、CodeArts 自动签到与 QuWork 每日签到；需真人操作的手机端/关注/公益任务只提示、不伪造。
- **可视化看板与 Key 分发**：实时请求与积分透视、多 API Key 权限分发（出口/模型/账号白名单）与额度护栏。
- **一键工作台启动**：Windows 下 `start-workbuddy-all.bat` 会先通过 `--probe-only` 探测已有健康实例，未运行时再拉起网关并打开工作台，避免重复启动。

> ⚡ **100% Vibe Coding**：由人类开发者提出架构与业务方向，AI 协同完成协议分析、调度与界面实现。提交贡献请先阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md)。

---

## 一、快速启动

### 1. 本机便携版（推荐）

从 [Releases](https://github.com/thntime/workbuddy2api-hub/releases/latest) 下载 `WorkBuddy2API-windows-x64-v*.zip`（Windows 整理版，解压双击 `WorkBuddy2API.exe`）或常规压缩包：

- **Windows**：双击 `start-wb-proxy.bat`（静默后台 + 日志窗口）或 `start-wb-proxy-visible.bat`（前台控制台）
- **macOS / Linux**：运行 `./start-wb-proxy.sh [端口]`（默认 `8788`，需 Python 3.9+）
- **局域网共享**：运行 `start-wb-proxy-lan.bat` / `./start-wb-proxy-lan.sh`（自动生成 API Key）
- **管理面板**：`http://127.0.0.1:8788/`（默认密码 `admin`，登录后请及时修改）· **API 地址**：`http://127.0.0.1:8788/v1`

### 2. Docker / NAS 部署

**一键脚本**：

> 本仓库是私有仓库，`raw.githubusercontent.com` 的匿名地址读不到内容，请先 clone 再本地执行。

```bash
git clone https://github.com/thntime/workbuddy2api-hub.git
bash workbuddy2api-hub/quick-deploy.sh
```

> 公网反代部署请在管道前指定 `WB_DEPLOY_MODE=public bash`，并搭配 Nginx / Caddy / Cloudflare Tunnel 启用 HTTPS。

**Docker Compose（示例）**：

```yaml
services:
  wb-proxy:
    image: ghcr.io/thntime/workbuddy2api-hub:latest
    container_name: wb-proxy
    restart: unless-stopped
    ports:
      - "8788:8788"
    environment:
      - PORT=8788
      - TZ=Asia/Shanghai
    volumes:
      - ./accounts:/app/accounts
      - ./usage:/app/usage
```

更新镜像：`docker compose pull && docker compose up -d --force-recreate`。群晖 / 飞牛 / 绿联 NAS 权限与部署细节见 **[docs/NAS-DOCKER.md](docs/NAS-DOCKER.md)**。

### 3. 从源码运行

```bash
python -X utf8 backend/wb_proxy.py --port 8788
```

- 源码新装默认把数据写入 `data/accounts/` 与 `data/usage/`（已有根目录 `accounts/`、`usage/` 会自动沿用，注意不要同时在两处保留两套数据）。
- 若需在源码环境体验 Go 内核，可先构建二进制再用统一入口启动：`go -C gateway build -buildvcs=false -o ../bin/wb-gateway ./cmd/wb-gateway && python3 -X utf8 backend/wb_upgrade.py`（Windows 输出 `../bin/wb-gateway.exe` 并运行 `start-go-panel.bat`）。

---

## 二、双内核与回退

> 本仓库为私有自用分支，仅供个人使用。

本项目**同时维护两套内核**，首次进入新版面板会弹出统一向导供确认，之后可在「设置 → 网关内核」随时切换（两者共用账号、配置与 SQLite 账本）：

| 内核 | 定位 | 存储与特性 |
| --- | --- | --- |
| **Python 经典内核（稳定 · 推荐）** | 新装默认，成熟稳定、兼容性最佳 | 支持 JSONL 与 SQLite；支持智能多进程计算池与 SQLite 并发分组提交 |
| **Go 原生内核（性能好）** | 低内存、高并发 | 需使用 SQLite 账本（向导自动备份并核对转换）；仍可能存在少量 Bug，稳定性不如 Python，支持随时切回 |

### 内核切换与回退（v2.6.1 / v2.4.1）

- **方案一：保留当前版本，切回 Python（首选）**：在「设置 → 网关内核」切换为 Python 并按提示重启（Go 切回 Python 会等待在途请求结束后平滑重启，共用全部账号、配置与 SQLite 账本）。若面板无法打开，可设置环境变量 `WB_GATEWAY_ENGINE=python` 并重启（Docker 写入 `environment` 后重建容器；日后想恢复面板自由切换需移除该变量）。
- **方案二：停服备份后回退旧版**：先停服并完整备份数据目录（或先在「设置 → 系统与维护 → 数据备份与恢复」导出完整 ZIP），再按原有账本选择：
  - 保留 SQLite 账本优先回退 **[v2.6.1](https://github.com/thntime/workbuddy2api-hub/releases/tag/v2.6.1)**（Docker 镜像 `ghcr.io/thntime/workbuddy2api-hub:v2.6.1`）；
  - 仅保留旧版 JSONL 备份时可选 **[v2.4.1](https://github.com/thntime/workbuddy2api-hub/releases/tag/v2.4.1)**（Docker 镜像 `ghcr.io/thntime/workbuddy2api-hub:v2.4.1`）。

<details>
<summary>查看 Windows / Docker 回退步骤</summary>

- **Windows 便携版**：暂停使用并完整备份 `accounts/` 与 `usage/`（整理版为 `data/`）→ 下载对应旧版压缩包解压到**新目录**（勿直接覆盖当前目录）→ 将对应账本时期的备份放入旧包目录后运行 `start-wb-proxy.bat`。
- **Docker / NAS**：先备份 Compose 文件与挂载卷，将镜像固定为 `:v2.6.1` 或 `:v2.4.1`，移除仅 Go 内核使用的参数并确保挂载的是对应旧版数据的副本（**切勿执行 `docker compose down -v`**，也不要让旧版直写新版账本），然后更新启动：

```bash
docker compose pull wb-proxy
docker compose up -d --no-build wb-proxy
docker compose logs --tail=50 wb-proxy
```

</details>

---

## 三、出口接入与客户端配置

### 1. 账号与多出口管理

- **WorkBuddy（国际版 / 国内版）**：看板点「+ 添加账号 (OAuth)」浏览器登录入库，支持按账号绑定独立代理槽（HTTP / SOCKS5）。
- **CodeArts / 小浣熊（Raccoon）**：在「设置 → 接入」开启开关后切到对应顶部视图导入；CodeArts 按 `/v1/models?realm=codearts` 返回的精确 ID 调用；小浣熊支持浏览器 OAuth、`auth.json` 扫描导入、Chat/Responses/Messages 对话及 `raccoon-image-gen` 生图/改图。
- **多 API Key 权限**：在「设置 → API Key」可限制单个 Key 允许访问的出口、模型通配符（如 `deepseek*`）、指定账号及日/累计/并发上限。
- **QuWork（第五出口，`realm=quwork`，默认关闭）**：在「设置 → QuWork 接入」打开「启用 QuWork 出口」并保存，然后切到顶部 QuWork 视图。在「QuWork 账号」下可以直接点「手机号登录」输入手机号和短信验证码，或点「微信扫码登录」用手机微信扫码并确认；成功后账号自动加入账号池（未绑定微信的账号会提示改用手机号验证码完成绑定）。也可以继续用浏览器登录 [quwork.cn/chat](https://quwork.cn/chat)，把 localStorage 里 `quwork-chat-auth` 的整段 JSON 粘进下方输入框点「导入账号」（不要用桌面客户端）。出口用网页登录态换取/自动续期模型 key，目录固定为 12 个模型（`deepseek-flash`、`deepseek-v4-pro`、`deepseek-v4-flash`、`glm-5.3-flash`、`glm-5.2`、`kimi-k2.7-code`、`kimi-k3`、`qwen3.8-max`、`qwen3.8-flash`、`qwen3.7-plus`、`MiniMax-M2.5`、`Doubao-Seed-2.0-Code`），支持 Chat / Responses / Messages 与思考档位；Python 与 Go 双内核均支持该出口目录、三协议、思考档位与互备模型表（Go 自 v2.8.5.2 起），Go 请求会记录推理强度、首字与速度。积分为 `points_entitlement.total_points`，每次请求的积分由余额差回填（Go 托管下需设 `WB_CREDIT_AUTO_SYNC=1`，以 `≈` 显示分摊估值），每日签到按 `next_refresh_at` 自动领取。仅文本/视觉对话，不含生图、视频、TTS、embedding。
  - 验证：`curl -H "Authorization: Bearer <你的Key>" "http://127.0.0.1:8788/v1/models?realm=quwork"` 应返回 12 个模型；再向 `/v1/chat/completions` 用 `model: deepseek-flash` 发一条短消息，流式与非流式各试一次；余额和签到可在 QuWork 视图里点「刷新积分」「签到」核对。

### 2. 客户端连接

- **Base URL**：`http://127.0.0.1:8788/v1`（局域网用 `<局域网IP>`）
- **Codex CLI（Responses）**：设置 `OPENAI_BASE_URL="http://127.0.0.1:8788/v1"` 与 `OPENAI_API_KEY`
- **Claude Code（Messages）**：网关开启 `WB_ENABLE_ANTHROPIC_MESSAGES=1` 后，设置 `ANTHROPIC_BASE_URL="http://127.0.0.1:8788"` 与 `ANTHROPIC_API_KEY`
- **Claude Desktop 映射与推理档位**：`claude-*` 前缀映射及 `xhigh` / `ultra` 档位归一化详情见 **[docs/CLAUDE-DIRECT-AND-EFFORT.md](docs/CLAUDE-DIRECT-AND-EFFORT.md)**

### 3. 主要 API 端点

| 能力 | 方法 | 路径 | 说明 |
| --- | --- | --- | --- |
| 聊天补全 / Responses | `POST` | `/v1/chat/completions` · `/v1/responses` | OpenAI 标准对话与 Codex Responses |
| Anthropic Messages | `POST` | `/v1/messages` | 实验性 Messages 适配（需环境变量开启） |
| 模型目录 / 健康检查 | `GET` | `/v1/models` · `/health` · `/health/live` | 模型清单、号池就绪度与轻量存活探针 |
| 媒体与语音 | `POST`/`GET` | `/v1/images/*` · `/v1/videos/*` · `/v1/audio/*` | 生图/改图/去水印、异步生视频、TTS/ASR |
| 文本嵌入 / MCP | `POST` | `/v1/embeddings` · `/mcp` | `bge-m3` 向量与 MCP 2025-06-18 工具集 |
| 外部 OAuth 授权入池 | `POST`/`GET` | `/v1/accounts/authorize` · `/v1/accounts` | 按 `realm=cn\|intl` 发起浏览器授权与查号 |

---

## 四、常用环境变量

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PORT` | `8788` | 监听端口 |
| `API_KEY` | 自动生成 | 初始推理 Key（面板配置多 Key 后由面板接管） |
| `WB_GATEWAY_ENGINE` | 留空 | `python` 或 `go`；显式设置将锁定面板内核切换 |
| `WB_DEPLOY_MODE` | `lan` | `quick-deploy.sh` 部署模式：`lan` / `local` / `public` |
| `WB_TLS_FINGERPRINT` | `auto` | 出站 TLS：`auto`（优先 Go/uTLS 桥，失败自动回退 Python）/`python`/`node` |
| `WB_CREDIT_AUTO_SYNC` | `0` | 设为 `1` 开启请求后活跃账号余额防抖刷新（估值为 `≈` 标记） |
| `WB_ENABLE_ANTHROPIC_MESSAGES` | `0` | 设为 `1` 开启实验性 `/v1/messages` 协议转换 |
| `WB_MAX_PAYLOAD_BYTES` | `16777216` | 单次请求体上限（字节，1–256 MB） |
| `WB_CHAT_SLOT_WAIT` | `30` | 并发槽位排队等待秒数，超时返回 429 |
| `WB_PANEL_LOOPBACK_OPEN` | `0` | 设为 `1` 允许本机回环免密看面板（反代/共享主机勿开） |

<details>
<summary>进阶环境变量、TLS 桥边界与常见排查</summary>

- **Go 战略与流量策略**（均可在「设置 → 网关内核」可视化配置，环境变量优先）：`WB_GO_AUTO_ROUTE`、`WB_GO_AUTO_TRIM`、`WB_GO_CONTEXT_GUARD`、`WB_GO_RETRY_TRANSIENT`。
- **协议与账本**：`WB_USAGE_ROTATE_BYTES`（默认 `8388608`）、`WB_CLAUDE_ALIASES_ENABLED` / `WB_CLAUDE_ALIASES`、`WB_EFFORT_ALIASES_ENABLED` / `WB_EFFORT_ALIASES`、`WB_BACKGROUND_MODEL_TARGET`、`WB_SANITIZE_LOOSE_BILLING`、`WB_MSGSTAT_SHARDS`、`WB_MSGSTAT_DAILY_SALT`、`WB_PROXY_CATALOG_REMOTE`、`WB_CA_BUNDLE`、`WB_CN_CHAT_UPSTREAM`、`WB_IDENTITY_OS` / `WB_IDENTITY_ARCH` / `WB_IDENTITY_NODE_VERSION`。
- **TLS 桥细节**：各路径头顺序与桥隔离说明见 [`docs/OUTBOUND-HEADER-AUDIT.md`](docs/OUTBOUND-HEADER-AUDIT.md)；`WB_BRIDGE_RECOVERY=0` 可关闭桥异常退出自动退避恢复。
- **故障排查**：遇到 `400 / 11-128` 请按 [`docs/TROUBLESHOOTING-11-128.md`](docs/TROUBLESHOOTING-11-128.md) 抓取最小对照样本；遇到 `invalid_grant` / `refresh token revoked` 通常是多实例或与官方客户端同时刷新一次性 `refresh_token` 所致，在看板重新扫码登录即可。

</details>

---

## 五、测试与更新日志

```bash
export PYTHONPATH=backend   # PowerShell: $env:PYTHONPATH = "backend"
python -X utf8 tests/run_all.py
```

- 416 个套件：316 个 Python + 100 个 JS（`node` 须在 `PATH` 上）。
- 完整版本更新历史请参阅 [**docs/CHANGELOG.md**](https://github.com/thntime/workbuddy2api-hub/blob/main/docs/CHANGELOG.md)。

---

### Unreleased

- **小浣熊每日积分自动过阿里云滑块（v2.8.8.3）**：`wb_raccoon_claim_live.py` 的自动领取改为 Bring5/raccoon-checkin 实测成功路线：官方工作台 `prepare` 后走官方阿里云验证码，`captchaVerifyCallback` 内直接提交 `daily-claim`，按 android-webview → iphone-safari → chrome-desktop 三档（每档最多 2 轮、每轮最多 3 次拖动）用拟人轨迹拖滑块；成功以 `setting_info` 回读 `claimed` 为准，`1000205` / 未知只读核验不重放，失败仍保留 `human_required` 与 `--wait-human`。`daily_claim_browser` 默认仍关闭，新增仅 CLI 的 `--force` 自检；新增 `tests/_test_raccoon_claim_slider.py`（9 项本地假页/假 SDK 测试）。全套 416 个套件：415 passed / 1 failed（既有 `_test_quwork_credits.py` 时间边界）/ 0 skipped。
- **v2.8.8.3 (English)**: `wb_raccoon_claim_live.py` now follows the Bring5/raccoon-checkin path: after the official workbench `prepare`, call the official Aliyun captcha and submit `daily-claim` directly from `captchaVerifyCallback`; try android-webview → iphone-safari → chrome-desktop, at most two rounds per profile and three drags per round, with a human-like trajectory. Success is only reported after `setting_info` reads back `claimed`; `1000205` or an unknown result is read back without replaying, and a real failure still falls back to `human_required` / `--wait-human`. `daily_claim_browser` stays off by default; a CLI-only `--force` self-check is added, plus `tests/_test_raccoon_claim_slider.py` (9 local fake-page/fake-SDK tests). 416 test suites: 415 passed / 1 failed (pre-existing `_test_quwork_credits.py` time-boundary failure) / 0 skipped.
- **账号列表显示并编辑保留积分 + 轮播下拉按出口过滤（v2.8.8.2）**：CodeArts 账号表新增可编辑「保留积分」列：单账号覆盖优先，留空时 placeholder 显示设置 → 账号限额解析出的继承门槛，0 = 不保留；小浣熊 / QuWork 同口径。保存账号限额后自动重取各出口账号列表，不刷新整页也生效。API Key 编辑里绑定固定出口并选轮播模式时，「选择要加入的账号」下拉只列该出口且不在轮播名单里的账号，切换出口即时刷新。Python 与 Go 两个内核都按单账号覆盖优先判定保留线。全套 415 个套件通过。
- **v2.8.8.2 (English)**: The CodeArts account table now has an editable "Reserved credits" column: per-account overrides win, a blank value shows the inherited threshold from account limits as placeholder, and 0 means no reserve; Raccoon / QuWork follow the same rules. Saving account limits refreshes all account lists without a full page reload. When editing an API key bound to a fixed exit in rotation mode, the add-account dropdown lists only unselected accounts from that exit and refreshes when the exit changes. Both the Python pools and the Go gateway honor per-account overrides. Full suite: 415 test suites.
- **账号限额扩到五出口（v2.8.7.6）**：设置 → 账号限额新增 CodeArts / 小浣熊 / QuWork 三列，四条账号护栏（保留积分、每日 Token、每日积分、按模型每日 Token）都支持五出口作用域，留空继承 global、0 = 关闭；临期两条不适用显示「—」且后端拒绝三出口作用域。Python 三池与 Go 原生网关都按 (realm, uid) 每日统计生效：保存立即重算、每请求前带 TTL 刷新，达线自动换号，全池被限额回含「限额」的 429，未知不拦，0 点恢复；账号行 / 总览健康数同步。小浣熊 / QuWork 的今日已耗积分按余额快照下降额记账（口径与误差见 PROGRESS.md）。全套 413 个套件通过。
- **v2.8.7.6 (English)**: Account limits now cover CodeArts / Raccoon / QuWork: the four account guards accept five outlet scopes (blank inherits global, 0 disables), while the two expiring-preference rows show "—" and reject outlet scopes. Both the Python pools and the native Go gateway apply per-(realm, uid) daily usage: settings save recomputes immediately, every request refreshes with TTL, blocked accounts rotate out, an all-limited pool returns a readable 429 mentioning the limit, unknown usage never blocks and limits reset at local midnight. Account rows and overview health reflect the limits. Raccoon / QuWork daily credit spend is tracked from balance-snapshot drops. Full suite: 413 test suites.
- **QuWork 账号自动维护轮播 Key**：新号写盘成功后追加进 `realm=quwork`、`account_mode=rotation` 的未删除 Key（原顺序保留、重登不重复），删号同步移除；设置写入失败不挡账号操作。**用量页请求列表加「渠道类型」列**：`#recentList` 按行 realm 显示国际版 / 国内版 / CodeArts / 小浣熊 / QuWork，缺失或未知显示 `—`，表头四列可读且 1400/390 宽不溢出。**API 等价补回 CodeArts**：Go chat 行按 realm 写 `codearts:unpriced` / `raccoon:unpriced` / `quwork:unpriced`，缺字段的历史/Go 行在估价入口按 realm 兼容推断（不改账本），旧聚合缓存随统计口径版本自动失效重折；intl/cn/raccoon/quwork 基线与未知模型不变。**QuWork 出口开关只留设置页**：账号区批量操作里的 `#quworkEnabledToggle` 及其文案包装、`QuWorkAccounts.setEnabled`/回填/导出删除，逐账号与批量启用停用保留，`#setQuworkEnabled` 保存切换有效。全套 412 个套件通过。
- **v2.8.7.5 (English)**: QuWork accounts now automatically join and leave realm=quwork rotation API keys; the live activity stream shows a channel-type column; Go and legacy rows without `cost_policy` are priced through the realm-specific branch (stale aggregate caches invalidate automatically); the QuWork exit switch now lives only on the Settings page. Full suite: 412 test suites.
- 任务与福利页改为六出口页签（全部 / 国际版 / 国内版 / CodeArts / 小浣熊 / QuWork），三出口补齐状态卡、账号选择、签到、随机窗口、延时/错峰与记录；签到与活跃记录按出口分开，五渠道积分明细补齐小浣熊逐条流水与 QuWork 真实积分流水。详见 v2.8.7.4 更新日志。
- The Tasks & Rewards page now has six outlet tabs (All / Global / China / CodeArts / Raccoon / QuWork), with complete check-in, random-window, delay/jitter and per-outlet history views. Credit details now include Raccoon transaction bills and the QuWork credit breakdown. See the v2.8.7.1 changelog.

- CodeArts 的 `glm-5.3-flash` 已作为普通模型发布，但旧福利种子仍把它排除在 `provider-catalog.json` 的 `models` 之外，导致勾选后 Magpie 只拉到 3 个。现在按上游实际 `benefit` 标志分类同步到 Go 目录，并持久化与 `model_entries()` 一致的推理元数据（`glm-5.3-flash` 标记为不可关闭思考，其它已知模型保留支持的推理档位）。
- `glm-5.3-flash` is now a regular CodeArts model, but the stale benefit seed kept it out of `provider-catalog.json` `models`, leaving Magpie with three of four selected models. Classification now follows the live `benefit` flag and persists reasoning metadata consistent with `model_entries()` (including always-thinking `glm-5.3-flash`).

- Go 内核 `/v1/models` 现在以缓存 `product-config` 的 `agents[].models` 作为当前模型清单，不再混入硬编码历史模型或仅存在于 `models[]` 元数据中的已下架模型；外部客户端的模型发现同时遵循面板「模型清单」勾选。
- The Go engine now builds `/v1/models` from the cached product-config `agents[].models` active list instead of merging the bundled legacy list or stale `models[]` metadata, and external model discovery follows the panel's model selection.

- 修正 CodeArts 渠道 `glm-5.3-flash` 的视觉能力声明：此前 WorkBuddy 针对该模型的「纯文本」覆盖被不分渠道套用到 Go `/v1/models` 与面板徽章上，而实测 CodeArts 的 `glm-5.3-flash` 支持读图。现在该覆盖仅在 WorkBuddy 国内版和国际版生效，CodeArts 按真实目录返回 `supports_vision`。
- Fix CodeArts `glm-5.3-flash` vision metadata: the WorkBuddy-specific text-only override no longer applies to CodeArts in Go `/v1/models` or the panel capability badge, matching the verified vision support of CodeArts `glm-5.3-flash`.

- Go 内核下，CodeArts 账号的用量明细现在显示「平均速度」和「消耗积分」：平均速度按首个响应帧计时，消耗积分按账号累计 `package_credit_used` 的请求前后差值结算。仅对新增请求生效，历史行不回填。
- With the Go engine, CodeArts usage rows now show average speed and consumed credits: speed is measured from the first response frame, and credits settle from the per-account cumulative `package_credit_used` delta around each request. Applies to new requests only; historical rows are unchanged.

- 使用 Go 托管面板时，可设置 `WB_GO_DISABLE_ON_11140=1`。WorkBuddy 返回 HTTP 403 且错误码为 11140 时，网关会立即停止本次请求，停用该账号的模型调用和自动任务。重启后仍然生效，确认限制解除后可在面板手动启用。默认关闭，沿用 12 小时冷却。其他 403 不会触发停用。
- With the Go-managed panel, set `WB_GO_DISABLE_ON_11140=1` to stop the current request and disable both dispatch and scheduled tasks when WorkBuddy returns HTTP 403 with code 11140. The account stays disabled across restarts until you re-enable it in the panel. The default remains a 12-hour cooldown. Other 403 responses do not disable accounts.

- 上游明确吊销会话时，账号页会提示重新登录，即使本地令牌尚未到期。国内版选择 CLI 或将其加入自动切换时会显示相关风险提示。详见 [#199](https://github.com/thntime/workbuddy2api-hub/issues/199)。
- The dashboard now asks you to sign in again when the upstream explicitly revokes a session, even before local expiry. A notice appears when selecting CLI for a CN account or including it in automatic switching.

- 新导航的外观菜单新增「黑白布局」，调整登录页、总览、账号工具栏和移动端排版。默认关闭，选择仅保存在当前浏览器。再次点击即可恢复原布局，切换时页面会重新加载。
- The appearance menu in the new navigation now offers a **Monochrome layout** for sign-in, the overview, account tools and mobile screens. It is off by default and saved in this browser only. Toggle it again to restore the original layout. Switching reloads the page.

## 六、致谢与免责声明

本项目在协议逆向、风控规避与工程化过程中参考并致谢以下开源项目（排名不分先后）：

- **协议与风控参考**：[Sliverkiss/workbuddy2api](https://github.com/Sliverkiss/workbuddy2api) · [L0NE-6/WorkBuddy-Daily](https://github.com/L0NE-6/WorkBuddy-Daily) · [88lin/workbuddy-auto-signin](https://github.com/88lin/workbuddy-auto-signin) · [linguo2625469/workbuddy2api-panel](https://github.com/linguo2625469/workbuddy2api-panel) · [misakano7545/workbuddy2api-panel](https://github.com/misakano7545/workbuddy2api-panel) · [Zhengyuuuui/workbuddy2api](https://github.com/Zhengyuuuui/workbuddy2api) · [yuanyuanyuan430/workbuddy2api-hub](https://github.com/yuanyuanyuan430/workbuddy2api-hub) · [CangShui/workbuddy-cliproxy-fix](https://github.com/CangShui/workbuddy-cliproxy-fix) · [lovingfish/workbuddy-cliproxy](https://github.com/lovingfish/workbuddy-cliproxy) · [mmqz/cpa-multi-plugins](https://github.com/mmqz/cpa-multi-plugins) · [rsfree/xhx2api](https://github.com/rsfree/xhx2api) · [aimod-cc/Agent2API](https://github.com/aimod-cc/Agent2API) · [ardeyouxipianyi/workbuddy2api](https://github.com/ardeyouxipianyi/workbuddy2api) · [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness)
- **打包与生态**：[aodianjun/workbuddy2api-hub](https://github.com/aodianjun/workbuddy2api-hub)（OpenWrt）· [YTjungle666/workbuddy2api-hub](https://github.com/YTjungle666/workbuddy2api-hub)（Rust 分支）· [astral-sh/python-build-standalone](https://github.com/astral-sh/python-build-standalone)（便携运行时）

**免责声明**：本项目仅用于协议研究与个人开发测试，不提供商业服务或可用性担保。因使用非官方客户端导致的一切风险由使用者自行承担。
