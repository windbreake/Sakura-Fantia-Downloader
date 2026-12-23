<p align="center">
  <img src="assets/banner.png" alt="Sakura Fantia Downloader" width="760">
</p>

<p align="center">
  <strong>自托管的 Fantia 订阅资源库与批量下载器</strong><br>
  樱花粉现代 Web 界面 · 增量缓存同步 · 下载优先调度 · 系统原生目录选择
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-f472b6.svg"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776ab.svg">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-ready-2496ed.svg">
  <img alt="Storage: SQLite" src="https://img.shields.io/badge/Storage-SQLite-0f80cc.svg">
</p>

---

## 简介

**Sakura Fantia Downloader** 是一个可复现、可自托管的开源工具，用于整理你已订阅的 Fantia 创作者资源，并提供本地化的筛选、预览、批量打包下载与任务管理体验。

项目采用轻量的 **Python 标准库 HTTP 服务 + SQLite + 原生前端** 架构，无需 Node.js 构建流程，既可在本机桌面环境直接运行，也支持 Docker Compose 部署。

## 核心特性

| 模块 | 说明 |
| --- | --- |
| **账户绑定** | 支持打开系统浏览器登录后通过 CDP 读取会话，也支持手动粘贴 Cookie / `_session_id` 作为兜底；切换账户时自动清理旧库状态。 |
| **增量缓存同步** | 以月份标记复用已完成的历史月份缓存，仅实时刷新最近月份；默认只扫描已加入/免费档次，降低无效请求。 |
| **下载优先调度** | 后台定时同步（默认每 30 分钟）在检测到活动下载任务时自动暂停让行；遇到 HTTP 429 自动退避并自适应调整请求间隔。 |
| **资源库与筛选** | 支持按创作者、会员档次、资源类型、月份、标签与关键词组合筛选；提供真实缩略图缓存、SQL 分页与跨页全选。 |
| **下载管理侧边栏** | 随时查看进行中与历史下载任务，支持进度追踪、输出详情展开、重新下载、打开文件位置及二次确认删除记录/本地文件。 |
| **原生目录选择** | 在桌面环境中直接调用系统文件夹选择器（Linux 支持 `kdialog` / `zenity` / `yad`，macOS 使用 `osascript`，Windows 使用 PowerShell），无图形界面环境自动回退到应用内目录浏览器。 |
| **打包与原文件** | 支持按帖子打包为 ZIP 或按「创作者 / 帖子」目录保存原文件；下载完成浮窗 5 秒后自动收起。 |
| **实时运行日志** | 内置实时日志抽屉，按同步、下载、账户、系统来源筛选，关闭时仍通过全局游标统计未读日志数。 |

## 系统架构

```mermaid
flowchart LR
    UI["Web UI<br/>(HTML / CSS / JS)"] --> API["HTTP Server & JSON API<br/>(fantia_sakura/server.py)"]
    API --> AUTH["会话绑定<br/>(auth.py)"]
    API --> SYNC["增量同步与调度<br/>(sync.py)"]
    API --> DL["下载队列与任务管理<br/>(downloader.py)"]
    API --> FS["系统目录选择/打开<br/>(fsutil.py)"]
    API --> LOG["实时日志总线<br/>(logbus.py)"]
    SYNC --> DB[("SQLite 资源库<br/>(store.py)")]
    DL --> DB
    AUTH --> FANTIA["Fantia API"]
    SYNC --> FANTIA
    DL --> FANTIA
    DL --> OUT["本地下载目录<br/>ZIP / 原文件"]
```

## 快速开始

### 方式一：本机运行（推荐桌面环境）

需要 **Python 3.10+**。

```bash
git clone https://github.com/windbreake/Sakura-Fantia-Downloader.git
cd Sakura-Fantia-Downloader

# 创建并配置环境变量
cp .env.example .env

# 安装依赖
python3 -m pip install -r requirements.txt

# 启动服务（会自动加载 .env）
./web.sh
```

或者直接以模块方式启动：

```bash
python3 -m fantia_sakura
```

启动后访问 `http://127.0.0.1:8787`。

> **提示**：在 KDE Plasma / GNOME 等 Linux 桌面环境下，安装 `kdialog` 或 `zenity` 后即可在网页中直接弹出系统自带的文件夹选择器与文件管理器。

### 方式二：Docker Compose

```bash
cp .env.example .env
docker compose up -d --build
```

默认将数据持久化到容器内的 `/data`，下载输出到 `/downloads`（可在 `docker-compose.yml` 中调整挂载路径）。容器内无图形界面时，点击「选择」会自动切换为应用内目录浏览器。

## 配置说明

所有运行参数均通过 `.env` 或环境变量控制（完整注释见 [`.env.example`](.env.example)）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `FANTIA_DATA_DIR` | `./data` | SQLite 数据库、会话、缓存与任务记录存放目录 |
| `FANTIA_DOWNLOAD_ROOT` | `./downloads` | 默认下载根目录（可在 Web UI 中随时修改） |
| `FANTIA_HOST` | `127.0.0.1` | HTTP 服务监听地址 |
| `FANTIA_PORT` | `8787` | HTTP 服务端口 |
| `FANTIA_PROXY` | *(空)* | 可选 HTTP(S) 代理地址，例如 `http://127.0.0.1:7890` |
| `FANTIA_API_INTERVAL` | `0.9` | API 请求基准间隔（秒），自动附加轻微抖动 |
| `FANTIA_DOWNLOAD_INTERVAL` | `0.25` | 下载请求基准间隔（秒） |
| `FANTIA_SYNC_INTERVAL_MINUTES` | `30` | 后台自动增量同步周期（分钟） |
| `FANTIA_CACHE_TTL_HOURS` | `24` | 启动非强制同步时，最近月份缓存有效期（小时） |
| `FANTIA_SCAN_UNJOINED_PLANS` | `0` | 是否扫描未加入的付费档次（建议保持 `0`） |
| `FANTIA_AUTO_SYNC_ON_START` | `1` | 启动时是否自动触发同步检查 |
| `FANTIA_FORCE_SCAN_ON_START` | `0` | 启动时是否忽略 TTL 强制刷新最近月份 |
| `FANTIA_CDP_URL` | `http://127.0.0.1:9222` | 读取浏览器会话时连接的 CDP 地址 |
| `FANTIA_BROWSER_CMD` | *(空)* | 可选：指定打开登录页的浏览器命令 |
| `FANTIA_ALLOW_ABSOLUTE_PATHS` | `1` | 是否允许在 Web UI 中输入绝对保存路径 |
| `FANTIA_LOGIN_URL` | `https://fantia.jp/sessions/signin` | 登录页地址 |

## 使用流程

1. **绑定账户**：点击右上角「绑定 Fantia 账户」，可通过打开浏览器登录后读取调试会话（CDP）完成绑定，或展开高级选项手动粘贴 Cookie / `_session_id`。
2. **同步订阅**：绑定后会自动开始增量扫描，也可以随时点击左下角「同步全部订阅」手动触发。
3. **筛选与勾选**：在左侧切换创作者，在顶部工具栏按会员档次、资源类型、月份、标签或关键词筛选；支持单行右侧快捷下载或跨页全选批量下载。
4. **选择保存位置**：在底部下载栏选择「ZIP 打包」或「原文件」，点击「选择」弹出系统文件夹选择器（所选路径会记住在浏览器本地）。
5. **管理任务与日志**：点击左下角「下载管理」查看进度、展开输出详情、重新下载或删除记录/文件；点击「运行日志」查看实时同步与下载日志。

## 主要 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 健康检查与版本号 |
| `GET` | `/api/auth/status` | 当前绑定状态 |
| `POST` | `/api/auth/browser/open` | 打开系统浏览器登录页 |
| `POST` | `/api/auth/import/browser` | 从 CDP 读取浏览器会话并绑定 |
| `POST` | `/api/auth/import/cookie` | 导入粘贴的 Cookie 并绑定 |
| `GET` | `/api/artists` | 获取已订阅创作者列表与资源统计 |
| `GET` | `/api/meta` | 获取筛选选项（档次、类型、月份、标签） |
| `GET` | `/api/resources` | 分页查询资源列表 |
| `GET` | `/api/resource-ids` | 获取当前筛选条件下的全部资源 ID（跨页全选） |
| `POST` | `/api/sync` | 触发增量同步 |
| `POST` | `/api/download` | 创建批量或单条下载任务 |
| `GET` | `/api/jobs` / `/api/jobs/{id}` | 查询下载任务列表或单个任务 |
| `POST` | `/api/jobs/{id}/retry` | 按原参数重新下载 |
| `DELETE` | `/api/jobs/{id}` | 删除任务记录（`?files=1` 同时删除本地输出） |
| `POST` | `/api/fs/pick-folder` | 调用系统原生文件夹选择器 |
| `POST` | `/api/fs/open-folder` | 在系统文件管理器中打开目录或定位文件 |
| `GET` | `/api/fs/list-dirs` | 应用内目录浏览器兜底列表 |
| `GET` | `/api/logs` | 增量查询实时日志 |

## 目录结构

```text
sakura-fantia-downloader/
├── assets/                   # README 横幅与品牌图标资源
├── fantia_sakura/            # 核心后端包
│   ├── auth.py               # 账户绑定与会话管理
│   ├── config.py             # 环境变量配置加载
│   ├── downloader.py         # 下载执行与任务持久化
│   ├── fantia.py             # Fantia HTTP 客户端与限速退避
│   ├── fsutil.py             # 系统文件夹选择与文件管理器调用
│   ├── logbus.py             # 实时日志总线
│   ├── server.py             # HTTP 服务、静态资源与 JSON API
│   ├── store.py              # SQLite 存储与查询分页
│   ├── sync.py               # 增量同步与下载优先调度器
│   ├── __main__.py           # CLI 入口
│   └── static/               # 原生前端（HTML / CSS / JS / 图标）
├── tests/                    # 离线单元测试
├── .env.example              # 环境变量示例
├── Dockerfile                # 容器镜像构建文件
├── docker-compose.yml        # Docker Compose 编排
├── pyproject.toml            # Python 包元数据
├── requirements.txt          # 运行依赖
├── web.sh                    # 本机启动脚本
└── webapp.py                 # 兼容启动入口
```

## 运行测试

所有测试均为离线测试，不依赖网络或真实账户凭证：

```bash
python3 -m unittest discover -s tests -v
```

## 隐私与安全说明

- 本项目仅在本地保存你的会话 Cookie、资源索引数据库与下载文件；请勿将 `.env`、`data/`、`state/`、`output/`、`downloads/` 或 `logs/` 提交到公开仓库。
- 项目不提供绕过付费墙或未授权访问的功能，仅扫描并下载当前绑定账户有权限访问的内容。
- 内置保守的请求间隔、缓存复用与 HTTP 429 自动退避机制；请合理配置 `FANTIA_API_INTERVAL`，避免高频请求触发账号风控。

## 许可证

基于 [MIT License](LICENSE) 开源。