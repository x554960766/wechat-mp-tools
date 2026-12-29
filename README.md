# 微信公众号 / 视频号 / 抖音 / 快手 / 小红书 / 哔哩哔哩 下载与转码工具箱

一款功能强大的全能多平台内容下载、归档备份与 RSS 订阅工具箱。支持 Windows / macOS 客户端桌面开箱即用，同时支持 Docker 容器化服务端部署。

> [!TIP]
> **桌面端开箱即用，无需配置 Python 开发环境！**
> 本项目已通过 GitHub Actions 自动构建 Windows 与 macOS（同时支持 Apple Silicon ARM64 及 Intel x86_64 架构）客户端。可直接前往 [👉 GitHub Releases 下载最新客户端](https://github.com/x554960766/wechat-mp-tools/releases)。

---

## 🌟 核心功能特性

### 📱 微信公众号

> [!TIP]
> **降低风控建议**：强烈建议在「账号池」中扫码添加 2~3 个账号（小号/备用号）。系统会自动多账号轮换、负载均衡并智能退避，大幅提升大批量抓取稳定性并规避频控限制。

- **批量与一键增量采集**：支持按时间范围/数量全量抓取，支持单号或全部关注公众号一键采集最新 50 篇，自动跳过本地已下载文章；内置关注列表与文章元数据内存缓存，减少重复请求触发风控。
- **多格式导出与精准展示**：支持离线 HTML、语义 Markdown 与矢量 PDF 导出；推文发布时间精确到分钟，精准识别原创标记；内置广告与引导关注内容清洗。
- **标准 RSS 2.0 订阅与分时段智能调度**：为各公众号提供独立与全聚合专属 Feed，完整抓取同日多篇推文推送不遗漏；支持后台定时增量抓取、5 分钟至多小时多档间隔、单号/全局分时间段抓取规则（如白天高频、夜间低频，支持跨午夜 `22:00-08:00` 动态切换）、全文/摘要输出及访问令牌鉴权。
- **会话保活与单飞续期**：内置客户端终端在线态激活保活与 40 分钟后台主动续期机制，支持动态 Guest Token 签名校验、并发 401 单飞去重刷新及凭证失效优雅提示。
- **多级风控自愈、列表缓存保护与流畅交互**：实现全局请求节流、`-2014` 频控触发时自动轮换备用可用账号、本地冷却与防水墙解耦、`-2041` 会话自愈与网页滑块验证，禁止 `mp/cover` 1 篇降级污染列表缓存并支持手动刷新穿透内存缓存；修正 `mp/chapters` 非 2xx 响应误报与瞬时 5xx 退避重试，按时间范围下载与 RSS 翻页部分失败时自动保留前序进度或降级使用本地缓存列表；统一跨平台文件名清洗（防 Windows 尾部点号/空格/保留名与 macOS 255 字节 UTF-8 上限）；默认内置零配置 SQLite，支持无缝切换 MySQL 且具备平滑容灾回退；弹窗开关与折叠面板采用柔和 CSS 过渡动效；支持下载失败逐篇原因展示与 Docker 容器跨平台路径自动回落。

### 🎥 微信视频号
- **客户端沉浸式增强（兼容微信 4.2.x LiteApp 与经典网页内核）**：自动注入推荐流/详情页/作者主页下载与「同步作品」按钮（含 Vue SPA 路由监听、切号缓存隔离与右下角悬浮兜底条），支持最高画质优选、封面与 MP3 音频提取、图文打包下载及作者 RSS 2.0 订阅输出。
- **「采集与队列」工作台与持久化并发下载队列**：集中浏览最近浏览、收藏/点赞列表与作者已同步作品，自动标记本机已下载状态；支持 1~4 路并发队列调度、`.part` 断点续传、暂停/恢复/失败重试与失败列表导出、自定义文件名模板，以及微信 4.2.x LiteApp 灰度配置一键检测与开关备份恢复（缺失 `handleFinder` 时显式提示待核验并配合页面心跳引导重启验证）。
- **跨平台缓存自清、双代理模式与稳定保护**：支持「系统代理（自动）」与「微信内置代理（不改系统代理，不影响 Clash/Surge）」双模式切换；支持 macOS（Simple Cache v5）与 Windows（Chromium Blockfile + Simple Cache）旧版 LiteApp 缓存自动备份清理（保留登录态，微信运行中则等待退出后自动清理）、动态端口与系统代理链式协同、CDN TLS IPv4 回退及文件并发写入原子锁保护；支持 Windows 管理员静默/PowerShell 回退与 macOS 钥匙串授权安装及 `verify-cert -p ssl` 真实 SSL 信任链校验（防「永不信任/Deny」误判），并提供「没看到同步按钮」一键排查引导弹窗。
- **单视频解析下载与本地历史同步**：粘贴分享链接一键无水印下载高清视频，自动识别本地已下载文件并补齐历史记录。

### 🎵 抖音
- **无水印视频与实况照片**：支持单视频、高清图集以及 Live Photo 实况照片（原图 + 动态短视频 + 可选原生 BGM）无水印下载。
- **主页筛选规则与多博主持久化下载队列**：支持按发布时间（近 7/30/365 天或自定义日期）、内容类型、数量上限及点赞/收藏门槛筛选，支持最多 5 位博主并行与依次排队模式切换、暂停/继续/重试、重启恢复与已完成资源去重。
- **收藏小卡片浏览与本地文件定位**：紧凑多列收藏视图，实时同步本地下载/缺失状态，支持一键在文件管理器中定位已下载视频或图集目录。
- **评论深度抓取**：完整保留一级主评与二级楼中楼回复，支持自定义抓取条数并同目录导出 JSON 数据。
- **批量采集与收藏同步**：支持创作者主页全量作品采集、个人公开/私密喜欢列表下载、收藏夹及合集播单批量备份。
- **直播间与回放解析**：支持直播间实时流解析及历史直播回放列表采集。

### ⚡ 快手
- **高清音视频无水印解析**：支持单视频、图集无水印下载及批量采集。
- **断点续传与重试自愈**：内置分段流式下载与断点续传机制，大文件下载稳定可靠。

### 📕 小红书
- **多类型笔记解析**：支持图文笔记、视频以及 Live 实况图无水印下载，支持可选导出正文文案与离线阅读网页（`index.html`）。
- **博主主页深度采集**：一键获取博主主页所有笔记作品，支持多候选 CDN 自动重试与高清流优选。

### 📺 哔哩哔哩
- **单视频 / 多分P / 番剧下载**：支持 BV/AV 号输入，按需选择或批量下载多分P剧集。
- **UP 主空间投稿批量采集**：一键拉取 UP 主全部作品列表，支持增量下载与自动去重。
- **最高画质混流与弹幕字幕**：自动合并最高清画质音视频轨；支持按需将弹幕导出为 ASS 格式、提取 CC 字幕为 SRT 文件及保存封面图（兼容旧版弹幕/字幕配置）。

### 🔗 统一链接工作台与灵活媒体保存
- **前台剪贴板自动识别与同页历史**：支持各平台链接自动提取、防误覆盖防重、自动解析预览（需手动点击下载），并在下载页下方同页展示实时任务进度与可搜索的本机下载历史。
- **统一规范命名与媒体保存开关**：默认以 `博主名_发布时间_短文案关键词` 规范命名直接保存纯媒体；支持按需切换「是否使用文件夹下载」（按作者归类）、文案保存、小红书离线 HTML、B 站封面/弹幕/字幕及抖音图集 BGM。

### 🎬 视频转码与空间优化
- **全格式互转与音频提取**：支持 MP4、MKV、MOV、WebM、AVI、FLV、TS 等格式互转及提取 MP3 音频。
- **硬件加速与高压缩比**：支持 H.264 / H.265 硬件加速转码，大幅节省磁盘空间并实时显示压缩比率。
- **一键批量扫描**：自动递归扫描本地所有已下载媒体，一键批量处理。

---

## 🐳 Docker 部署（服务端 / NAS / VPS）

本项目全面支持容器化部署，提供轻量版（专注公众号 + RSS）与全功能版两种运行形态。

### 1. ⚡ 一键极速部署（推荐）

#### 方式 A：Docker CLI 一行命令启动（开箱即用）
无需先配置复杂的环境或目录，只需执行一行命令即可在后台启动：
```bash
docker run -d \
  --name wechat-mp-tools \
  --restart unless-stopped \
  -p 5200:5200 \
  -v $(pwd)/data:/app/data \
  -e TZ=Asia/Shanghai \
  -e BIND_ADDR=0.0.0.0 \
  -e DB_TYPE=sqlite \
  ghcr.io/x554960766/wechat-mp-tools:latest
```

#### 方式 B：Docker Compose 一键构建与启动
```bash
# 1. 克隆代码进入部署目录并一键启动
git clone https://github.com/x554960766/wechat-mp-tools.git
cd wechat-mp-tools/deploy/docker
cp -n .env.example .env && mkdir -p data
docker compose up -d --build
```
启动完成后，在浏览器中访问：`http://<服务器IP>:5200` 即可开始使用。

---

### 2. 🗄️ 数据库配置（SQLite 与 MySQL）

本系统在 Docker 容器化环境下完美支持 **SQLite** 与 **MySQL** 双引擎：

- **方式 1：默认本地 SQLite（推荐，零配置）**
  无需任何额外设置，容器默认使用内置 SQLite 存储，数据库文件直接落在宿主机持久化卷 `./data/wechat_tools.db`，容器重启或重建数据丝毫不丢。

- **方式 2：连接外部/局域网 MySQL（NAS、RDS、自建数据库）**
  在 `deploy/docker/.env` 或运行参数中传入以下环境变量即可自动切换：
  ```ini
  DB_TYPE=mysql
  DB_HOST=192.168.1.100    # MySQL 宿主机或服务 IP
  DB_PORT=3306
  DB_USER=root
  DB_PASSWORD=your_password
  DB_NAME=wechat_tools
  ```

- **方式 3：Docker Compose 一键附带启动 MySQL 8 服务**
  `docker-compose.yaml` 内置了独立的 MySQL 8 服务，执行以下命令即可一键同时拉起应用容器与 MySQL 容器：
  ```bash
  # 启用 with-mysql profile 一键启动应用与 MySQL
  docker compose --profile with-mysql up -d
  ```
  在 `.env` 中指定 `DB_TYPE=mysql`、`DB_HOST=db` 即可直接容器间内网互联。

*安全保障：系统内置多级平滑容灾机制。若 MySQL 服务在启动初期尚未就绪或网络闪断，程序会自动平滑降级至本地 SQLite 守护业务，待 MySQL 恢复后自动重新握手。*

---

### 3. 镜像形态切换说明

编辑 `deploy/docker/.env` 文件可灵活切换部署形态：

| 形态 | 配置参数 (`.env`) | 特点说明 |
| :--- | :--- | :--- |
| **公众号 + RSS 版**<br>*(默认)* | `DOCKERFILE=deploy/docker/Dockerfile`<br>`IMAGE=wechat-mp-tools-mp:latest` | **镜像小（约 100MB）、内存占用极低**；包含公众号登录、文章拉取、HTML/Markdown 导出、内容过滤与 RSS 服务。 |
| **全功能版** | `DOCKERFILE=deploy/docker/Dockerfile.full`<br>`IMAGE=wechat-mp-tools-full:latest` | 包含所有平台功能（公众号 + 抖音 + 快手 + 小红书 + B站 + 视频号 + 转码工具）。 |
| **PDF 导出支持** | `INSTALL_BROWSERS=1` | 安装 Chromium 内核以启用公众号文章导出为 PDF 功能（体积增大约 1.5GB）。 |

### 4. 数据持久化与常用参数

容器运行仅需持久化挂载 `./data` 目录（存放登录凭据、系统配置、下载历史、RSS 缓存及下载文章）：
- `PORT`：服务端监听端口（默认 `5200`）
- `BIND_ADDR`：绑定地址（如需局域网或公网直接访问可设为 `0.0.0.0`，默认 `127.0.0.1` 配合 Nginx 反向代理）
- `RSS_BASE_URL`：可选，反向代理时指定对外公开的 RSS 基准网址（前端复制订阅链接及 XML 导出的图片、链接将统一使用该域名）
- `RSS_TOKEN`：可选，为 RSS 订阅源设置访问密钥（设置后需在订阅链接后附加 `?token=your_secret`）
- `ADMIN_PASSWORD`：可选（仅 Docker / 服务端部署生效，桌面客户端免登录）。首次启动配置后即开启管理后台登录（多用户 + 管理员/只读角色）并初始化 `admin` 账号密码；留空则保持免密直连，也可用 `WMP_AUTH_ENABLED=1` 强制开启（未设密码时自动生成随机初始密码写入 `data/initial-admin-password.txt` 并打印到日志，首次登录后强制改密）。注：RSS 订阅不受此限制，继续由 `RSS_TOKEN` 独立保护
- `WMP_AUTH_ENABLED`：可选，显式开关 Docker 管理后台登录（`1` 强制开启 / `0` 强制关闭；留空时仅在配置了 `ADMIN_PASSWORD` 或已生成 `data/users.json` 时启用）
- `DB_TYPE`：数据库引擎类型（`sqlite` 或 `mysql`，默认 `sqlite`）

### 5. 反向代理与公网安全最佳实践 (Lucky / Nginx / Caddy)

当你在家里的 NAS 或服务器部署并通过 Lucky / Nginx 暴露至公网供外部 RSS 阅读器使用时，建议采用以下安全实践：

- **方案 A：最小暴露面隔离（强烈推荐）**
  - **Lucky / Nginx 规则中仅反代以下 3 个路径**：
    1. `/api/articles/rss`（RSS 订阅源）
    2. `/api/articles/avatars/`（公众号头像静态资源）
    3. `/api/articles/serve-file/`（文章离线图片与 HTML 静态资源）
  - **管理后台完全留在内网**：根路径 `/`、账号管理、扫码登录等接口不配置公网转发，公网无法接触到后台管理，实现物理级网络隔离。
- **方案 B：全量反代 + 管理登录防御纵深**
  - 若反代了整个站点根路径，务必在 `.env` 中配置强密码 `ADMIN_PASSWORD`（或开启 `WMP_AUTH_ENABLED=1`）启用管理后台登录与多用户权限体系（`admin` / `viewer`）。登录后使用 HttpOnly 会话 Cookie（支持滑动过期、修改密码与吊销全部会话）；外部 RSS 阅读器抓取继续走白名单放行。
  - 若位于 Nginx / Lucky / Caddy 后，可同时设置 `WMP_TRUST_PROXY=1` 以记录真实客户端 IP。
  - 注意：`data/users.json` 生成后再次修改 `.env` 中的 `ADMIN_PASSWORD` 不会覆盖已有密码；忘记密码时可在容器内执行 `python -m backend.admin_auth reset-password admin` 重置并吊销全部会话。

---

## 💻 桌面端客户端安装

在 [Releases 发布页面](https://github.com/x554960766/wechat-mp-tools/releases) 提供以下安装包：

| 版本类型 | 体积大小 | 内置浏览器内核 | 运行要求 | 推荐场景 |
| :--- | :--- | :--- | :--- | :--- |
| **Full (完整版)** | 约 200 MB ~ 240 MB | ✅ 内置独立 Chromium | 零外部依赖，解压即用 | **强烈推荐大部分用户选择**，运行最稳定 |
| **Lite (轻量版)** | 约 40 MB ~ 60 MB | ❌ 不内置 | 电脑已装有 Chrome 或 Edge | 适合网络带宽有限或追求小体积的用户 |

---

## 🛠️ 本地源码运行与开发

如果你希望直接运行源码：

```bash
# 1. 克隆代码
git clone https://github.com/x554960766/wechat-mp-tools.git
cd wechat-mp-tools

# 2. 安装 Python 依赖
pip install -r requirements.txt
playwright install chromium

# 3. 运行服务
python app.py     # 完整版 Web 界面（访问 http://localhost:5200）
# 或
python app_mp.py  # 仅公众号与 RSS 服务端（访问 http://localhost:5200）
```

---

## 📂 数据存储目录

- **桌面客户端**：
  - macOS: `~/Library/Application Support/WeChat MP Tools/data/`
  - Windows: 程序同级目录下的 `data/`
- **Docker 容器**：映射到宿主机挂载的 `./data` 目录

---

## 📝 更新日志

### v2.6.2 (2026-12-29)
- **修复**：解决标题/账号名以 `...` 结尾或含非法/控制字符及 Windows 保留名（`CON`/`PRN`/`AUX`/`NUL` 等）时报 `FileNotFoundError [WinError 3]` 的问题（[#66](https://github.com/x554960766/wechat-mp-tools/issues/66)）；统一收口公众号、B站、快手、小红书、抖音等全平台路径名清洗至 `finalize_filename_component()`，增加 Unicode NFC 规范化与 180 字节 UTF-8 上限保护，避免 macOS APFS 报 `Errno 63 File name too long`。
- **修复**：修正 `backend/articles.py` 与 `backend/accounts.py` 中 `requests.Response` 布尔值误判导致的 HTTP 4xx/5xx 误报为「`mp/chapters 请求无响应`」问题；新增瞬时 `408/500/502/503/504` 退避重试，超时放宽至 15s。
- **优化**：按时间范围下载与一键采集新增分页级退避重试；后续页失败时保留前序已下载/已扫描进度，首页失败且非鉴权/防水墙拦截时自动降级使用本地缓存列表；RSS 翻页部分失败时保留前序新文章继续入库下载，并继续安排短间隔重试。
- **优化**：`open-folder` 接口清洗账号名并防路径穿越（同时兼容旧目录）。
- **增强**：视频号新增可选「微信内置代理（不改系统代理）」模式（`channels_proxy_mode: system | manual`），便于与 Clash/Surge/VPN 并存。
- **增强**：macOS 证书信任校验新增 `security verify-cert -p ssl` 真实 SSL 信任链校验，精准识别「已导入但未信任」及显式「永不信任 / Deny」。
- **增强**：LiteApp `engineConfig.json` 缺失或非布尔值 `handleFinder` 时明确标记为 `unknown`（待核验），并结合页面心跳提示是否需要彻底退出并重开微信。

---

## ⚠️ 免责声明

1. 本项目所有功能仅供个人学习、技术研究与离线备份使用，严禁用于任何商业用途或非法牟利行为。
2. 使用本工具下载内容时，请严格遵守相关平台的用户服务协议及法律法规。因不当使用所引发的账号限制或法律纠纷，由使用者本人承担全部责任。
3. 本项目为开源软件，按“现状”提供，不包含任何形式的明示或暗示担保。
