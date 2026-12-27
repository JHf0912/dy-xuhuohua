# 火花管家 · dy-xuhuohua

抖音「火花」自动续期工具：每天在你设定的时间，自动给勾选的火花好友发一条消息或一个「续火花」表情，把连续聊天天数一直养下去。

- 一个服务可以管理多个抖音号，每个号的好友、配置、定时互不干扰
- 用手机抖音扫码登录，不用手动提取 Cookie
- 登录态保存在本地磁盘，重启不丢
- 中文 Web 控制台，浏览器里点点就行

> 仅供个人学习与自用。请遵守抖音用户协议，控制发送频率，账号风险自负。

---

## 功能一览

| 功能 | 说明 |
| --- | --- |
| ⏰ 定时发送 | 每天在设定时间（可加随机浮动）自动发送，好友之间可设间隔上下限 |
| ⚡ 立即发送 | 手动发一次：输入文字或直接发「续火花」表情，勾选好友后一键发出 |
| 🔥 火花概览 | 好友总数、正常火花 / 重燃中 / 即将消失，以及火花最久 Top5 |
| 👥 多账号 | 扫码添加多个抖音号，支持多选批量启用 / 停用定时 |
| 🚀 同步好友 | 一键抓取好友列表与火花天数，自动分类 |
| 📜 实时日志 | 发送过程实时可看，方便排查 |

## 控制台四个页面

- **📊 概览**：账号数、登录态、任务状态、版本；定时任务表；火花概览
- **👥 账号**：抖音号列表（登录状态 / 好友数 / 定时开关）；多选批量启停；每行「重新扫码 / 移除」；右上角「＋ 扫码登录」
- **💬 好友**：顶部「⏰ 定时发送 / ⚡ 立即发送」切换，下方是好友列表（左侧竖排筛选 + 每行火花天数）
- **📜 日志**：实时运行日志

---

## 快速开始

### Windows

```powershell
.\setup.ps1      # 首次：建 .venv、装依赖与 Chromium、生成 .env
.\start.ps1      # 启动
```

浏览器打开 <http://127.0.0.1:8020>，输入 `.env` 里的 `AUTH_TOKEN` 进入控制台。

### Linux / macOS

```bash
chmod +x start.sh
./start.sh              # 无头模式（默认，服务器推荐）
./start.sh --headed     # 有头模式（无显示器的 Linux 会自动用 xvfb）
```

首次运行会自动创建 `.venv`、安装依赖和 Chromium，并生成带随机令牌的 `.env`（令牌会打印出来，请记好）。

---

## 使用流程

1. **登录**：进「👥 账号」→ 右上角「＋ 扫码登录」，用抖音 App 扫一次二维码；若抖音要求二次安全验证，会自动切到短信验证，在弹出的框里输入手机收到的验证码即可（不用再扫一次码）
2. **同步好友**：「💬 好友」→「🚀 同步联系人」拉取好友 →「✨ 一键勾选火花好友」→「💾 保存勾选」
3. **选发送方式**
   - **⏰ 定时发送**：设定时时间、随机浮动、发送间隔、发送文案（仅「文字」方式需要），点「保存设置」
   - **⚡ 立即发送**：发送方式选「文字」→ 填「发送内容」→ 点「📤 一键发送」；选「续火花表情」→ 点「🔥 一键发送续火花表情」
4. **打开定时**：「👥 账号」里把该账号的定时开关滑到「已启动」，就会按设定时间自动跑
5. **看过程**：「📜 日志」页实时查看

---

## 配置说明

### `.env`

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PORT` | 8020 | Web 服务端口 |
| `HOST` | 0.0.0.0 | 监听地址（只本机访问可改 `127.0.0.1`） |
| `AUTH_TOKEN` | — | 控制台访问令牌，**务必改成随机长字符串** |
| `TZ` | Asia/Shanghai | 时区 |
| `DATA_DIR` | ./data | 数据目录 |
| `MAX_BROWSERS` | 5 | 浏览器会话并发上限 |
| `HEADLESS` | 1 | `1`=无头，`0`=有头 |

### 每个账号的 `config.json`

一般不用手改，在「💬 好友」页里保存即可（每个抖音号各一套）：

| 字段 | 说明 |
| --- | --- |
| `schedule_time` | 每天发送时间，如 `"21:00"` |
| `jitter_minutes` | 随机浮动分钟数（0~180） |
| `send_gap_min` / `send_gap_max` | 好友之间的发送间隔（分钟） |
| `send_mode` | `text`=文字（文案池随机挑一条）/ `emoji`=续火花表情 |
| `messages` | 文案池，每行一条 |
| `quick_message` | 立即发送时默认填的文字（自动保存） |
| `quick_gap_seconds` | 立即发送时每个好友之间的等待秒数 |

---

## 数据与安全

- 所有运行数据放在 `data/`：登录态 `state.json`、好友 `friends.json`、配置 `config.json`
- `.env`、`data/`、`.cache/`、`.venv/` 都已在 `.gitignore` 中，**不会进 git**
- 默认监听 `0.0.0.0`。放到公网时请务必设置足够长的 `AUTH_TOKEN`，并优先用 SSH 隧道或反向代理 + HTTPS

---

## 云服务器部署（可选）

```bash
sudo apt update && sudo apt install -y python3-venv python3-pip
cd ~/dy-xuhuohua
chmod +x start.sh
./start.sh --headless
```

缺系统库时：

```bash
sudo .venv/bin/python -m playwright install-deps chromium
```

无头服务器不需要显示器，也不需要 xvfb；扫码登录的二维码会直接显示在网页里。

### 用 SSH 隧道打开控制台（推荐，不用开放公网端口）

在本地电脑执行（Windows 10/11 自带 `ssh`）：

```bash
ssh -N -L 8020:127.0.0.1:8020 用户名@服务器IP
```

这条命令保持不关，然后本地浏览器打开 <http://127.0.0.1:8020> 即可，流量全部走 SSH 加密。

也可以直接访问 `http://服务器IP:8020`，但需要在云控制台安全组放行 8020 端口，并且务必设置强 `AUTH_TOKEN`。

### systemd 开机自启

```ini
# /etc/systemd/system/dy-xuhuohua.service
[Unit]
Description=dy-xuhuohua spark keeper
After=network.target

[Service]
WorkingDirectory=/opt/dy-xuhuohua
ExecStart=/opt/dy-xuhuohua/start.sh --headless
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now dy-xuhuohua
```

---

## 目录结构

```
dy-xuhuohua/
├── app.py              # FastAPI 入口与全部 Web API
├── keeper/             # 后端模块
│   ├── settings.py     # 环境变量与账号配置
│   ├── accounts.py     # 多账号注册表
│   ├── login.py        # 扫码登录会话
│   ├── douyin.py       # 抖音页面操作（同步好友/发消息/发表情）
│   ├── runtime.py      # 任务锁与运行
│   ├── scheduler.py    # 定时任务（APScheduler）
│   ├── browser.py      # Playwright 浏览器会话池
│   ├── auth.py         # 控制台令牌鉴权
│   ├── store.py        # JSON 原子读写
│   └── logger.py       # 日志
├── static/             # 前端（原生 HTML/CSS/JS）
│   ├── index.html
│   ├── app.js
│   └── app.css
├── data/               # 运行数据（git 忽略）
├── setup.ps1           # Windows 首次安装
├── start.ps1           # Windows 启动
├── start.sh            # Linux/macOS 启动
├── requirements.txt
└── .env.example
```

---

## 常见问题

| 问题 | 处理 |
| --- | --- |
| 扫码登录报 EPERM（临时目录无权访问） | 用 `.\start.ps1` 启动，临时目录会切到 `.cache\tmp` |
| `Executable doesn't exist ... ms-playwright` | 还没装浏览器内核，执行 `.\setup.ps1` 或 `.venv/bin/python -m playwright install chromium` |
| 登录失效 / 提示未登录 | 「👥 账号」页对那个号点「重新扫码」 |
| 扫码时 `BrowserType.launch: Target page, context or browser has been closed` | Chromium 缺系统库 → `sudo .venv/bin/python -m playwright install-deps chromium`，装完重启服务 |
| 想换访问令牌 | 改 `.env` 里的 `AUTH_TOKEN` 后重启服务 |
| 定时开关在哪 | 「👥 账号」页每行的「定时发送」滑块 |

---

## License

MIT（见 [LICENSE](LICENSE)）
