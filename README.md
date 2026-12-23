<p align="center">
  <img src="assets/banner.png" alt="Sakura Fantia Downloader" width="760">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-f472b6.svg"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776ab.svg">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-ready-2496ed.svg">
</p>

一个自托管的 Fantia 订阅资源库与下载工具。在本地跑起来后打开网页就能浏览、筛选和下载你已订阅的内容，用 Python + SQLite + 原生前端写成，不依赖 Node.js 构建。

## 功能

- **绑定账户**：支持打开浏览器登录后通过 CDP 自动读取会话，也支持手动粘贴 Cookie / `_session_id`。
- **增量同步**：历史月份复用本地缓存，只刷新最近几个月；默认仅扫描已加入/免费档次，定时同步（默认 30 分钟）在下载时自动暂停让行，遇到 429 自动退避。
- **浏览与筛选**：左侧按创作者分类，支持按会员档次、类型、月份、标签和关键词组合筛选，带缩略图缓存、分页和跨页全选。
- **下载与管理**：支持单条快捷下载和批量下载，可选择按帖子打包成 ZIP 或保存原文件；侧边栏「下载管理」支持查看进度、展开输出详情、重新下载、打开文件位置和删除记录/文件。
- **目录选择**：点击「选择」直接弹出系统自带的文件夹选择器（Linux 支持 `kdialog` / `zenity` / `yad`，macOS 使用 `osascript`，Windows 使用 PowerShell）；在 Docker 等无图形界面环境下自动切到内置目录浏览器。
- **实时日志**：侧边栏可查看同步、下载和账户操作日志，支持按来源筛选。

## 项目结构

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

```text
Sakura-Fantia-Downloader/
├── assets/                   # README 横幅和图标
├── fantia_sakura/            # 核心代码
│   ├── auth.py               # 账户绑定与会话读取
│   ├── config.py             # 环境变量配置
│   ├── downloader.py         # 下载执行与任务记录
│   ├── fantia.py             # Fantia 请求与限速退避
│   ├── fsutil.py             # 系统文件夹选择与打开
│   ├── logbus.py             # 实时日志
│   ├── server.py             # HTTP 服务与接口
│   ├── store.py              # SQLite 存储与筛选分页
│   ├── sync.py               # 增量同步与调度
│   ├── __main__.py           # 命令行入口
│   └── static/               # 前端页面、样式、脚本和图标
├── tests/                    # 离线单元测试
├── .env.example              # 配置示例
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── requirements.txt
├── web.sh                    # 本地启动脚本
└── webapp.py                 # 兼容启动入口
```

## 使用指南

### 1. 本地运行

需要 Python 3.10+。

```bash
git clone https://github.com/windbreake/Sakura-Fantia-Downloader.git
cd Sakura-Fantia-Downloader
cp .env.example .env
python3 -m pip install -r requirements.txt
./web.sh
```

启动后打开 `http://127.0.0.1:8787`。

Linux 桌面环境建议安装 `kdialog` 或 `zenity`，方便在网页里直接呼出系统文件夹选择器。常用配置（代理、端口、下载目录、同步间隔等）都在 `.env` 中修改，详见 [`.env.example`](.env.example)。

### 2. Docker 运行

```bash
cp .env.example .env
docker compose up -d --build
```

默认数据保存在容器 `/data`，下载输出到 `/downloads`，可在 `docker-compose.yml` 里调整挂载目录。

### 3. 基本操作

1. 点击右上角「绑定 Fantia 账户」，通过浏览器登录读取或手动粘贴 Cookie 完成绑定。
2. 绑定后会自动同步订阅；之后也可以点左下角「同步全部订阅」手动刷新。
3. 筛选后勾选资源（或点「全选当前结果」），也可以直接点每行右侧的「下载」。
4. 在底部选择保存方式（ZIP 打包 / 原文件）和下载目录，点「开始下载」。
5. 下载进度完成后浮窗会保留 5 秒自动收起，历史任务和文件操作在左下角「下载管理」中查看。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

## 许可

[MIT License](LICENSE)
