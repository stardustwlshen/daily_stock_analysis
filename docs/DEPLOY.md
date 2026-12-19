# 🚀 部署指南

本文档介绍如何将 A股自选股智能分析系统部署到服务器。

## 📋 部署方案对比

| 方案 | 优点 | 缺点 | 推荐场景 |
|------|------|------|----------|
| **Docker Compose** ⭐ | 一键部署、环境隔离、易迁移、易升级 | 需要安装 Docker | **推荐**：大多数场景 |
| **直接部署** | 简单直接、无额外依赖 | 环境依赖、迁移麻烦 | 临时测试 |
| **Systemd 服务** | 系统级管理、开机自启 | 配置繁琐 | 长期稳定运行 |
| **Supervisor** | 进程管理、自动重启 | 需要额外安装 | 多进程管理 |

**结论：推荐使用 Docker Compose，迁移最快最方便！**

---

## 🐳 方案一：Docker Compose 部署（推荐）

### 1. 安装 Docker

```bash
# Ubuntu/Debian
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER

# CentOS
sudo yum install -y docker docker-compose
sudo systemctl start docker
sudo systemctl enable docker
```

### 2. 准备配置文件

```bash
# 克隆代码（或上传代码到服务器）
git clone <your-repo-url> /opt/stock-analyzer
cd /opt/stock-analyzer

# 复制并编辑配置文件
cp .env.example .env
vim .env  # 填入真实的 API Key 等配置
```

### 3. 一键启动

```bash
# 构建并启动（同时包含定时分析和 Web 界面服务）
docker-compose -f ./docker/docker-compose.yml up -d

# 查看日志
docker-compose -f ./docker/docker-compose.yml logs -f

# 查看运行状态
docker-compose -f ./docker/docker-compose.yml ps
```

启动成功后，在浏览器输入 `http://服务器公网IP:8000` 即可打开 Web 管理界面。如果打不开，记得先在云服务器控制台的「安全组」里放行 8000 端口。

> 不知道怎么访问？→ [云服务器 Web 界面访问指南](deploy-webui-cloud.md)

### 4. 常用管理命令

```bash
# 停止服务
docker-compose -f ./docker/docker-compose.yml down

# 重启服务
docker-compose -f ./docker/docker-compose.yml restart

# 更新代码后重新部署
git pull
docker-compose -f ./docker/docker-compose.yml build --no-cache
docker-compose -f ./docker/docker-compose.yml up -d

# 进入容器调试
docker-compose -f ./docker/docker-compose.yml exec -u dsa stock-analyzer bash

# 手动执行一次分析
docker-compose -f ./docker/docker-compose.yml exec -u dsa stock-analyzer python main.py --no-notify
```

### 5. 数据持久化

数据自动保存在宿主机目录：
- `./data/` - 数据库文件
- `./logs/` - 日志文件
- `./reports/` - 分析报告

### 6. 权限说明

Docker 镜像启动入口会自动创建并修复 `./data`、`./logs`、`./reports` 对应挂载目录的权限，然后降权为非 root 用户 (`dsa`, UID 1000) 运行应用。普通部署不需要手动 `chown` / `chmod`。

如果你显式指定了 `--user` / Compose `user:`，或使用只读挂载、rootless Docker、NFS 等不允许容器修复属主的环境，请确保实际运行用户对这些目录具备写入权限。

---

## 🖥️ 方案二：直接部署

### 1. 安装 Python 环境

```bash
# 安装 Python 3.10+
sudo apt update
sudo apt install -y python3.10 python3.10-venv python3-pip

# 创建虚拟环境
python3.10 -m venv /opt/stock-analyzer/venv
source /opt/stock-analyzer/venv/bin/activate
```

### 2. 安装依赖

```bash
cd /opt/stock-analyzer
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 3. 配置环境变量

```bash
cp .env.example .env
vim .env  # 填入配置
```

### 4. 运行

```bash
# 单次运行
python main.py

# 定时任务模式（前台运行）
python main.py --schedule

# 后台运行（使用 nohup）
nohup python main.py --schedule > /dev/null 2>&1 &

# 启动 Web 管理界面（云服务器需先在 .env 中设置 WEBUI_HOST=0.0.0.0）
python main.py --webui-only

# 启动 Web 界面（启动时执行一次分析；需每日定时请加 --schedule 或设 SCHEDULE_ENABLED=true）
python main.py --webui
```

> 不知道怎么访问？→ [云服务器 Web 界面访问指南](deploy-webui-cloud.md)

---

## 🔧 方案三：Systemd 服务

创建 systemd 服务文件实现开机自启和自动重启：

### 1. 创建服务文件

```bash
sudo vim /etc/systemd/system/stock-analyzer.service
```

内容：
```ini
[Unit]
Description=A股自选股智能分析系统
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/stock-analyzer
Environment="PATH=/opt/stock-analyzer/venv/bin"
ExecStart=/opt/stock-analyzer/venv/bin/python main.py --schedule
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
```

### 2. 启动服务

```bash
# 重载配置
sudo systemctl daemon-reload

# 启动服务
sudo systemctl start stock-analyzer

# 开机自启
sudo systemctl enable stock-analyzer

# 查看状态
sudo systemctl status stock-analyzer

# 查看日志
journalctl -u stock-analyzer -f
```

---

## ⚙️ 配置说明

### 必须配置项

| 配置项 | 说明 | 获取方式 |
|--------|------|----------|
| `ANSPIRE_API_KEYS` / `AIHUBMIX_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | AI 模型至少配置一个；推荐优先 Anspire 或 AIHubMix | 对应服务商控制台 |
| `STOCK_LIST` | 自选股列表 | 逗号分隔的股票代码 |
| 通知渠道 | 至少配置一个，如企业微信、飞书、Telegram 或邮件 | 对应通知平台 |

### 可选配置项

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `SCHEDULE_ENABLED` | `false` | 是否启用定时任务 |
| `SCHEDULE_TIME` | `18:00` | 每日执行时间 |
| `MARKET_REVIEW_ENABLED` | `true` | 是否启用大盘复盘 |
| `ANSPIRE_API_KEYS` | - | Anspire 大模型与新闻搜索（推荐） |
| `AIHUBMIX_KEY` | - | AIHubMix 一 Key 多模型（推荐） |
| `SERPAPI_API_KEYS` | - | SerpAPI 实时金融新闻搜索（推荐） |
| `TAVILY_API_KEYS` | - | Tavily 新闻搜索（可选） |
| `MINIMAX_API_KEYS` | - | MiniMax 搜索（可选） |

---

## 🌐 代理配置

如果服务器在国内，访问 Gemini API 需要代理：

### Docker 方式

编辑 `docker-compose.yml`：
```yaml
environment:
  - http_proxy=http://your-proxy:port
  - https_proxy=http://your-proxy:port
```

### 直接部署方式

编辑 `main.py` 顶部：
```python
os.environ["http_proxy"] = "http://your-proxy:port"
os.environ["https_proxy"] = "http://your-proxy:port"
```

---

## 📊 监控与维护

### 日志查看

```bash
# Docker 方式
docker-compose -f ./docker/docker-compose.yml logs -f --tail=100

# 直接部署
tail -f /opt/stock-analyzer/logs/stock_analysis_*.log
```

### 健康检查

```bash
# 检查进程
ps aux | grep main.py

# 检查最近的报告
ls -la /opt/stock-analyzer/reports/
```

### 定期维护

```bash
# 清理旧日志（保留7天）
find /opt/stock-analyzer/logs -mtime +7 -delete

# 清理旧报告（保留30天）
find /opt/stock-analyzer/reports -mtime +30 -delete
```

---

## ❓ 常见问题

### 1. Docker 构建失败

```bash
# 清理缓存重新构建
docker-compose -f ./docker/docker-compose.yml build --no-cache
```

### 2. API 访问超时

检查代理配置，确保服务器能访问 Gemini API。

### 3. 数据库锁定

```bash
# 停止服务后删除 lock 文件
rm /opt/stock-analyzer/data/*.lock
```

### 4. 内存不足

调整 `docker-compose.yml` 中的内存限制：
```yaml
deploy:
  resources:
    limits:
      memory: 1G
```

### 5. WebUI 打开后 UI 元素异常变大 / 布局错乱

**症状**：能访问 8000 端口，但页面上的文字、按钮、卡片异常放大，没有正常布局。

**根因**：`static/index.html` 存在，但 CSS/JS 资源文件缺失（`static/assets/` 为空或不存在），浏览器无法加载样式与脚本，导致裸 HTML 渲染。

**解决方法**：

- **Docker 部署**：执行以下命令重新构建镜像（确保前端已正确打包进镜像）：
  ```bash
  docker-compose -f ./docker/docker-compose.yml down
  docker-compose -f ./docker/docker-compose.yml build --no-cache
  docker-compose -f ./docker/docker-compose.yml up -d
  ```
  构建完成后刷新浏览器缓存（`Ctrl+Shift+R`）再访问。

- **直接部署（pip + python）**：先构建前端，再启动服务：
  ```bash
  # 安装 Node.js 18+（推荐 20+，如尚未安装）
  # 构建前端
  cd apps/dsa-web
  npm ci
  npm run build
  cd ../..
  # 启动服务
  python main.py --webui-only
  ```

**验证**：用浏览器开发者工具（F12 → Network）检查是否有 `/assets/index-*.js` 和 `/assets/index-*.css` 的 404 错误；如有，说明资源缺失，按上述步骤重新构建即可。

---

## 🔄 快速迁移

从一台服务器迁移到另一台：

```bash
# 源服务器：打包
cd /opt/stock-analyzer
tar -czvf stock-analyzer-backup.tar.gz .env data/ logs/ reports/

# 目标服务器：部署
mkdir -p /opt/stock-analyzer
cd /opt/stock-analyzer
git clone <your-repo-url> .
tar -xzvf stock-analyzer-backup.tar.gz
docker-compose -f ./docker/docker-compose.yml up -d
```

---

## ☁️ 方案四：GitHub Actions 部署（免服务器）

**最简单的方案！** 无需服务器，利用 GitHub 免费计算资源。

### 优势
- ✅ **完全免费**（每月 2000 分钟）
- ✅ **无需服务器**
- ✅ **自动定时执行**
- ✅ **零维护成本**

### 限制
- ⚠️ 无状态（每次运行是新环境）
- ⚠️ 定时可能有几分钟延迟
- ⚠️ 无法提供 HTTP API

### 部署步骤

#### 1. 创建 GitHub 仓库

```bash
# 初始化 git（如果还没有）
cd /path/to/daily_stock_analysis
git init
git add .
git commit -m "Initial commit"

# 创建 GitHub 仓库并推送
# 在 GitHub 网页上创建新仓库后：
git remote add origin https://github.com/你的用户名/daily_stock_analysis.git
git branch -M main
git push -u origin main
```

#### 2. 配置 Secrets（重要！）

打开仓库页面 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**

添加以下 Secrets：

| Secret 名称 | 说明 | 必填 |
|------------|------|------|
| `ANSPIRE_API_KEYS` | Anspire Open API Key（一 Key 启用大模型与搜索） | 推荐 |
| `AIHUBMIX_KEY` | AIHubMix API Key（一 Key 多模型） | 推荐 |
| `ANTHROPIC_API_KEY` | Anthropic API Key | 可选 |
| `GEMINI_API_KEY` | Gemini AI API Key | 可选 |
| `OPENAI_API_KEY` | OpenAI 兼容 API Key | 可选 |
| `WECHAT_WEBHOOK_URL` | 企业微信机器人 Webhook | 可选* |
| `FEISHU_WEBHOOK_URL` | 飞书机器人 Webhook | 可选* |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot Token | 可选* |
| `TELEGRAM_CHAT_ID` | Telegram Chat ID | 可选* |
| `TELEGRAM_MESSAGE_THREAD_ID` | Telegram Topic ID | 可选* |
| `EMAIL_SENDER` | 发件人邮箱 | 可选* |
| `EMAIL_PASSWORD` | 邮箱授权码 | 可选* |
| `SERVERCHAN3_SENDKEY` | Server酱³ Sendkey | 可选* |
| `CUSTOM_WEBHOOK_URLS` | 自定义 Webhook（多个逗号分隔） | 可选* |
| `STOCK_LIST` | 自选股列表，如 `600519,300750` | ✅ |
| `SERPAPI_API_KEYS` | SerpAPI Key | 推荐 |
| `TAVILY_API_KEYS` | Tavily 搜索 API Key | 可选 |
| `BOCHA_API_KEYS` | 博查搜索 API Key | 可选 |
| `BRAVE_API_KEYS` | Brave Search API Key | 可选 |
| `MINIMAX_API_KEYS` | MiniMax Coding Plan Web Search | 可选 |
| `SEARXNG_BASE_URLS` | SearXNG 自建实例（无配额兜底，需在 settings.yml 启用 format: json）；留空时默认自动发现公共实例 | 可选 |
| `SEARXNG_PUBLIC_INSTANCES_ENABLED` | 是否在 `SEARXNG_BASE_URLS` 为空时自动从 `searx.space` 获取公共实例（默认 `true`） | 可选 |
| `TUSHARE_TOKEN` | Tushare Token | 可选 |
| `GEMINI_MODEL` | 模型名称（默认 gemini-2.0-flash） | 可选 |

> *注：通知渠道至少配置一个，支持多渠道同时推送

#### 3. 验证 Workflow 文件

确保 `.github/workflows/00-daily-analysis.yml` 文件存在且已提交：

```bash
git add .github/workflows/00-daily-analysis.yml
git commit -m "Add GitHub Actions workflow"
git push
```

#### 4. 手动测试运行

1. 打开仓库页面 → **Actions** 标签
2. 选择 **"每日股票分析"** workflow
3. 点击 **"Run workflow"** 按钮
4. 选择运行模式：
   - `full` - 完整分析（股票+大盘）
   - `market-only` - 仅大盘复盘
   - `stocks-only` - 仅股票分析
5. 点击绿色 **"Run workflow"** 按钮

#### 5. 查看执行日志

- Actions 页面可以看到运行历史
- 点击具体的运行记录查看详细日志
- 普通手动模式会保存分析报告和日志。公开仓库如需处理私人自选，仅用以下加密日报模式。

### 自选与发现日报

在 GitHub 的 Environments 创建 `stock-daily`，仅允许 `main` 分支部署。设置环境 Secrets `WATCHLIST_APP_ID`、`WATCHLIST_APP_SECRET`、`WATCHLIST_CHAT_ID`、`WATCHLIST_ARCHIVE_KEY`。归档密钥使用 Base64 编码的 32 字节随机值，另行安全保管。更换前保留旧密钥和历史备份。仓库中需配置 `STOCK_LIST`、模型和数据源。机器人需能查看群列表及群消息并发送卡片，群 ID 和程序中的群名摘要必须同时匹配。

- `watchlist-clock.yml` 按实际启动时的北京时间选择任务。工作日 18:54 触发当日备稿，21:04 开始投递，22:34 和次日 05:19、08:04 查缺。工作日 14:49 只读核查。计划时间可能受队列影响。可在 Actions 手动运行「股票日报定时检查」，无需在个人电脑上常驻进程。
- 18:45 至 21:04 前使用 `watchlist-stage`，只生成或恢复当天的加密稿并验证群聊。21:04 至次日 09:15 前使用 `watchlist-auto`，先查期号和回执，优先恢复原稿。两种模式都按交易所日历跳过休市日。09:15 至 18:45 前只执行 `watchlist-check`，对照最近一次加密回执和飞书群里的实际消息。缺稿且已过安全时段标记为 `expired`。次一交易日集合竞价开始后，手动补发也只能使用已有原稿。未来第 5 个交易日超出日历时暂缓计算，无法核实当期日期时停止。
- 定时任务只用仓库临时令牌调度 `main` 分支的 `00-daily-analysis.yml`，不读取业务密钥。工作流按编号核验具体结果。备稿、已有回执、新回执和只读核查分别为 `draft-ready`、`already-delivered`、`receipt-saved` 和 `check-only`。后者不代表当期已投递。分派请求不自动重发，读取状态时允许重试。
- 外部定时器可调用同一脚本。使用 Python 3.11 和已授权该仓库 Actions 读写的 GitHub CLI 运行 `python scripts/watchlist_clock.py OWNER/REPO` 只读核查。加 `--deliver` 根据实际时间执行对应操作。停用自动调度时在 Actions 禁用 `watchlist-clock.yml` 并停用另行配置的外部定时器。
- `watchlist-discovery` 生成独立加密预览。`watchlist-prepare` 生成或恢复正式稿并核实群聊，不发消息。`watchlist-publish` 尝试投递。后两者必须填写最近已收盘交易日 `trading_date`，例如 `2026-12-11`。跨日补发标明实际发送时间，资讯可能包含收盘后更新。
- 正式稿及历史存为 `watchlist-private-v2`，投递回执存为 `watchlist-receipt-v2`，保留 30 天。用同一密钥和 `scripts.watchlist_issue.unpack(归档名, ZIP字节)` 可离线读取。无回执时优先恢复同日原稿，发卡前再按应用与期号核对群消息。临时网络错误最多尝试三次。

补发前如需校订，`reviewed_cards` 只接受经归档密钥 SecretBox 加密后再用 Base64 编码的 JSON。字段 `day` 为期号，`source` 为原始卡片文件的 SHA-256 十六进制摘要，`cards` 为同一期、同张数的校订卡片。保留原稿，投递版本与回执一起加密存档。切勿在工作流输入中填写明文。

#### 筛选、个股证据与复盘

- 沿用现有配置。按交易日读取 AlphaSift 十套未降级的 A 股规则榜，每榜最多取前五，单榜命中须在前三。按命中榜数、名次倒数之和排序，排除自选、近五个交易日已列入的候选和风险警示股。同一已知行业保留一只，最多复核四只。自选命中榜单会单独标注。
- 行情来自腾讯证券，财报与公告来自东方财富。请求会带股票代码。模型接收资料截点内的证据、上期判断和观察条件。缺行情或与榜单收盘价不符、缺财报或净利增速、公告查询失败、存在重大风险标题、归母净利同比下降至少 50%、模型偏空或缺少判断、风险或跟踪条件时暂缓入选。每期允许零至三只。相关阈值是研究规则，未经收益优化。
- 备稿后至投递前再查公告，原卡最多列出三条新增标题并注明未纳入原判断。查询失败会标明截点。人工校订卡保持原样。行情和公告查询不触发额外投递。
- 在滚动更新的加密历史中保留最近 180 个自然日的记录。T+1、3 用次日开盘至目标日收盘的不复权日线估算，缺价或起止日为一字行情时待核。T+5、10、20 核对原榜运行、代码及起止日期，按原榜结算。相对沪深 300 的超额用百分点表示，未计入交易成本，除权除息会影响结果。收盘区间核对只反映价格变化，经营判断仍须核实。日历未覆盖的节点延后，数据补齐时列出补录。
- 每周最后一个交易日在同一份日报内汇总，只统计已核对投递回执、初筛与复核均有样本且该节点全数结算的批次。按笔计算正收益比例，缺少可比样本时隐藏成绩单。旧档未关联回执的记录只展示。单份归档仍保留 30 天，长期停用前请备份。

#### 如何读往期跟踪

- 每只股票的原评保留当期模型意见和情绪分，分数不代表获利概率。首屏按风险、强度变化、新披露和到期结算等情况列出至多四只。重复入选时首屏取最近一笔，各期表现独立留存，网页可展开每日行情。飞书仅展示摘要、阶段回报及关键依据。
- 跟踪期间按批查询最新可用的财报和近七日披露。强度优先标记重要风险公告，归母净利同比下降至少 50%、跌破原五日区间下沿，或低于五日均价且跑输沪深 300 至少 3 个百分点时标为“谨慎”。行情、公告或财报关键字段无法核实时标为“待核”。跟踪满三个交易日后，盈利增长、每股经营现金流为正、价格不低于五日均价、累计及超额表现均为正才能标为“重点”。其余为“观察”。这是复核顺序，不代表交易指令。最大回撤从次日开盘起按逐日收盘计算。
- 新一期正式备稿可在原有环境内读取近 30 天主分支同仓库的加密记录，最多回查 10 份回执和 12 份原稿。核对期号、候选和运行后，从旧稿对应股票提取原模型观点。原稿可能与人工校订卡有差异。无记录时不推断原始评级，未核实投递的记录不进首屏或统计。未新增凭据、模型请求或推送任务。

#### 三个期限的投资建议与复盘

- 自选股和本期入选股分别给出 5、20、60 个交易日的模拟建议及复核条件。短线看涨跌、均线及相对前五日的量能，波段结合二十日趋势、盈利增速和经营现金流，中线要求营收与归母净利增长、经营现金流和滚动每股收益为正、估算市盈率不高于 25 倍。滚动每股收益用最近年报加本期减上年同期的累计基本每股收益估算，股本变化会影响可比性。
- 重大风险公告或归母净利润同比下降至少 50% 时回避。模型偏空、近期问询或立案、收盘高于二十日均价逾 10% 时暂停试买。证据不足标为待核。规则未经收益优化，试买只模拟新开仓，不执行交易。
- 正式成绩仅纳入当日收盘后、下一交易日上海时间 09:15 前有完整回执且卡片建议与原稿匹配的记录。样报、人工校订、仅从群历史找回消息编号的期次、未确认或迟到的建议均不评分。同股同期限连续同向只记一次，直到原建议到期。观望或回避另记，原判断仍按原期限结算。旧档不倒填建议。
- 首页按股票列出新增模拟试买和期限。原试买到期前，即使改判后再转强也只跟踪，保留原到期日和经回执验证的复查价。到期后若仍是旧重叠信号，先观察，等方向再变或该信号到期。原到期日收盘即可评估新信号。
- 每周复盘列出首笔超额中位数，多股时另算剔除累计超额贡献最高股票后其余首笔的平均超额。已确认的重叠信号只在每周复盘与首笔对照。两组按可评笔数统计命中与平均超额，排除同日同期限试买尚未全部定价的批次。取价排在正式复盘、未入选对照和中线进度之后。每周复盘随该周最后一个交易日合并，下一交易日超出日历时仅在周五汇总。
- 从下一交易日开盘到到期收盘，用腾讯前复权日线和同期沪深 300 价格指数，最大回撤按开盘与逐日收盘计算。缺失交易日、起止日一字行情或交易日历未覆盖时暂缓，后续备稿再核对。每期最多补取 32 组股票与到期日。滚动历史保留 180 个自然日。
- 试买收益扣除假设往返成本 0.20 个百分点，净收益为正且超过指数才记命中。回避统计避开下跌和错过上涨的次数，观望统计错过符合上述命中条件的次数。按期限与方向分开汇总。自选、候选和无法分类的旧记录分别对照，只用同日同时有两组且全部结算的期次，先比较试买组和其余组的等权毛收益，再按期等权平均。少于十期提示样本少，重叠区间可能相关。
- 投递回执增加确认时间、人工校订与历史找回标记。沿用原加密归档、投递时段、群聊和凭据，无需新配置。恢复旧格式可回退本次提交。

#### 经营核对与规则对照

- 自选与候选按每批最多六只查询东方财富现金流量表、利润表和资产负债表。按代码、合并报表、报告期、披露与更新日期过滤，重复期次不采用。另查巨潮资讯证券目录和定期报告，只链接与代码、期间、公告日期和附件编号一致的唯一全文。缺源时省略对应信息，保留原有流程。原文链接方便人工查证，结构化数值来自东方财富。
- 单季经营现金流取年内累计减上一季累计，首季直接取本期。近十二个月取上年全年加本期减上年同期，年报直接取全年。扣非净利和应收账款、存货同比只用正基数。每股与总额方向冲突时停用现金流对照。利润增长而经营现金流走弱、单季流入但年内累计流出、应收或存货正增长且超过营收增速至少 20 个百分点时，优先提示一项核查问题。提示不直接改变方向。
- 参考 [Qlib 时点数据](https://qlib.readthedocs.io/en/stable/advanced/PIT.html) 和 [Freqtrade 前视偏差检验](https://www.freqtrade.io/en/latest/lookahead-analysis/)，在原加密历史中按期保存当时财务输入，测试截断未来行情和后来修订的财报后结果是否一致。未取得的历史版本不倒填。
- 仅在原建议日改变一个条件进行模拟。20 日比较改用近十二个月经营现金流后会新增或剔除的试买，三个期限分别统计只有模型阻止的试买，按模型系列分组。原规则照常执行。仅统计准时确认、去重、同日同期限全部结算的样本，按笔平均扣费后超额，另列剔除累计超额贡献最高个股后的结果。不同模型覆盖的日期可能不同，不能直接排出优劣。
- 建议详情标记相对上一期确认方向的变化。中线试买从第 25 至 55 个交易日每五日显示一次暂估表现，不提前计分，沿用每期 32 组行情预算并优先结算到期建议。无需新增密钥或模型调用，回退本次提交即可恢复旧版。

#### 模型筛掉的机会与选股复核

- 初筛股票因模型偏谨慎落选时，逐一去掉这一个限制，保留当时的行情、公告、财报及其他约束。仅当轮到该股时尚有名额且相应期限原本符合试买条件，才在未入选原因中标出股票代码、模型系列和复核期限。模型缺席、重大风险、问询、价格过高及名额用尽等情况不归功于模型。
- 对照独立保存在加密历史。仅当未入选说明与准时回执逐字匹配才跟踪，排除预览、校订、历史找回和迟到的回执。5、20、60 日分别按前复权价格和原模拟成本统计。连续同股同期限独立去重。复核优先级依次为正式建议到期、未入选对照、未到期中线进度，合计仍最多 32 组。迟到的行情按原截止日补录。未入选对照单列，待补数据不计胜负，不改变正式建议、成绩或投递。
- 每周复盘另列整个复核过程相对原始初筛的收益差。只看已投递、结果齐全、起止日一致、入选名单为非空真子集的期次。先分别算当期两份名单的等权毛收益，再按期等权汇总差值，减少每天入选数量不同造成的偏差。这个差值包括全部筛选条件，不单独归因于模型。
- 本次无需开通新通道。若另行接入 OpenAI，先核对 API 组织额度和模型权限。在 `stock-daily` 用独立的 `LLM_OPENAI_API_KEY` 环境密钥，`LLM_OPENAI_PROTOCOL` 设为 `openai`，`LLM_OPENAI_BASE_URL` 设为 `https://api.openai.com/v1`。按已有渠道机制明确配置 `LLM_CHANNELS`、`LLM_OPENAI_MODELS`、`LITELLM_MODEL` 和独立的备用渠道。有效的 LiteLLM YAML 配置优先。避免把官方密钥发到原兼容地址。先用隔离预览验证凭据和返回格式，再决定是否切换。

#### 调研与产业跟踪

- 沿用原来的自选日报生成与投递流程。更新依赖时按仓库 `requirements.txt` 安装，新增的 `pypdf` 用于公开调研文件。无需配置额外密钥或购买数据包。新增来源不调用收费搜索，不新增模型请求。现有模型的输入会增加少量文字。
- 从东方财富公告目录核对代码、实际展示时间与原文编号，回看 75 个自然日。下载公开 PDF 或 DOCX，限制体积、处理时间和页数。只有证券代码与记录类型匹配时才摘录明确的答复或公司介绍，区分说明会、调研、现场参观等。摘要不能代替原文。若无法提取，保留公司记录入口并说明。公告目录超过 100 条时标识不完整。
- 从国家发改委通知目录和中国政府网政策搜索按行业筛选，区分文件和解读。仅有发布日期的文件从次日起采用。标题和日期核对一致时才摘录正文。对电力、通信设备、电网设备等已映射行业，展示产业链参照企业的交流记录或近期财务数据。参照不证明直接交易关系，未映射行业不强行匹配。调研、项目计划或政策消息不会直接给股票加分。
- 当期优先查自选和初筛候选，最多查询 12 家目标公司交流记录，有余量时跟进最多 6 家仍在跟踪的往期推荐。另查最多 12 家产业链企业、6 个政策主题。抓取并发上限为 7，主流程等待预算 43 秒。个别来源异常独立降级。前一周首次出现的材料可进入“本期变化”，按已确认投递的加密历史去重。背景资料保留在折叠区。预览、备稿不列入正式历史。

#### 信源对照

- 只在已通过行情、财务、公告和模型复核的当期候选内重排，保留正式名单和原试买。按材料优先的对照名单发生变化才显示。同级沿用初筛顺序。自选和入选股的新增模拟试买另标对照组保留或仅观察，无新增交易或模型请求。
- 使用近 45 天公司经营交流原文中的非计划性内容、明确中标或签约投产公告、已匹配的正式政策文件，以及近 120 天参照企业已披露的营收同比。参照企业交流纪要不能代替财报。公司增收增利，且有公司经营材料或政策与参照营收增长两项证据时，对照组保留试买。公司经营材料同时有行业依据时优先。参照企业增减并存时不算一致增长。本公司和参照企业营收同降且没有增长的参照时排后。资料缺失维持中性，不能仅靠政策、调研热度或参照企业推定公司新增订单。
- 对照名单或逐股建议须与收盘后至下个交易日 09:15 前的投递回执逐字匹配，编辑、找回、迟到及历史样报不计分。周末前最后一期按有差异的完整批次比较 5/10/20 日原榜同起止日毛收益，名单等权与首位分列。另按原建议口径，比较 5/20/60 日保留的首笔与所有有对照记录的首笔，扣除 0.20 个百分点。两组交易数量不同，不能直接视作组合收益。回退提交即可移除对照，原有归档仍可读。

#### 市场和集中度模拟

- 用沪深 300 最近 20 日与 60 日收盘均线确定新增模拟规模。低于两线时暂停新增，达到较高均线时按原额，其余减半。10 日对照在短线新试买中按代码顺序处理，同时跟踪同业至多两只，与已纳入股票近 60 个交易日日收益相关系数达到 0.75 时跳过。使用未复权收盘，仅比较共同连续的交易日，剔除单日绝对涨跌幅超过 21% 的极端值，少于 45 对、行业或指数资料不足时标待核。20 日市场对照单独使用原波段新试买，只检验市场规模。均不改原建议或实际持仓。
- 仍按已发布、及时回执与逐字匹配的首笔结算。每周只统计可核完整批次，跳过的模拟收益记零，减半按一半净收益计算，另与相同平均投入的原建议对照。独立记录 10 日内沪深 300 首次收于双线下方后，在下个可核非一字价交易日开盘退出的结果，到期不延长。历史资料不足时不作提前退出推断。
- 在原公开资料的 43 秒等待预算内，最多核对三份经营公告，按已支持的发行人表格提取收入、电量、销量、合同或客运量。每天轮询至多两只股票，检查当年 4 月以来同机构两次明确的年度归母净利预测，最新报告须在信号日之前 75 天内。至多两家机构，复用已投递记录，无法核对则不推断方向。资料仅作展示，沿用原加密归档和投递设置。回退提交可停用。

#### 年报核验和 10 日模拟

- 研报取样截止到同财年可见的首份预告、快报与正式年报中最早者。原公司预告区间仍使用快报或年报前最近的可比版本。近七日发布的年报优先轮询，不增加查询上限。允许提取明确标注归母净利润、百万元或亿元、连续三年预测和前一年实绩的表格。用可见上年实绩核对，差异不超过 0.5% 或表格单位的约半个单位，正文与表格相差超过 0.051 亿元时不采纳。缺上年值时只读明确的正文预测，历史缺失不推断。
- 独立记录两组 10、20、40 日观察。第一组跟踪新短线模拟试买，同股 40 个交易日只取首笔。第二组仅在年报披露日之后的第一个交易日跟踪有至少两家可比预测的自选股和入选股，标明此前是否发现预告或快报，即使没有试买也可跟踪。错过当期不补录。只使用当期披露数据，归档回执须及时且逐字匹配，预览、编辑和恢复的回执不计。观察不改变正式建议、通知时段或交易。
- 首笔记录年报经营条件、当期收盘价除以最近年报正基本每股收益的静态市盈率和近 20 日相对沪深 300 的未复权涨幅。静态市盈率可能受股本变化影响，区别于中线滚动口径。第 40 日后用同一组复权行情、次日开盘和三个期末收盘计算，往返扣 0.20 个百分点。缺价、停牌或起止一字时整组待核。周报同日完整批次按笔比较，经营达标且静态市盈率不超过 25 倍的 20 日结果、预测差异分组与年报观察分别列示。共用原 32 项复核上限，正式建议优先。旧档不回填，回退本次提交停用。

- 每期轮询至多两只尚无机构样本的股票。从东方财富公开研报中选取目标年 9 至 12 月、可见公司预告和快报之前每家最新一份，最多四家。隔离读取原文，仅提取明确年份与单位的三年归母净利预测，至少两家且中位数为正才展示年报差异。沿用已投递且日期相同的样本，区分预告点值与区间。机构数据只解释预期，不改变建议。

- 每六只股票合并查询东方财富的归母净利预告和业绩快报。取此前已公布、公告距今不超过 400 天的最近完整年报，用年报归母净利与同年快报和年报二者较早日期之前的最后一份可比预告核对。营收、归母净利同比均增，归母净利和每股经营现金流为正且未低于预告下限才保留。未找到可比预告时仅看经营。查询失败、冲突或区间残缺标为待核，缺少年报不启动对照。公司预告不能代替市场一致预期。
- 以新短线模拟试买为起点，同股十个交易日内只记首笔。回执须匹配建议、复查条件和对照原文。到期后无论保留或跳过，都按次日开盘到第十日收盘扣除 0.20 个百分点，对照沪深 300，周末前按完整批次汇总。原建议、发送时段和模型调用不变。输入和结果随原加密归档保存，旧记录不补造，回退本次改动即可停用。

#### 持续跟踪与原条件复查

- 建议期限只按上交所交易日历计算。覆盖不足时显示“到期日待核”，日历更新后按原信号日补算。跨年前核对运行环境中 `exchange-calendars` 的 XSHG 覆盖范围。若当天超出交易日历范围，原定时投递保护仍然生效。
- “本期变化”优先显示自选和跟踪期内往期推荐的风险公告、复查条件变化，其余折叠。取最近七天实际披露的公告，对照已投递历史中的公告编号去重。查询不完整时列为待核，在数据窗口内补查。财报显示新旧报告期及归母净利、营收同比和每股经营现金流的关键变化。公告标题只用于提示核实方向。
- 往期推荐沿用次日开盘起算，列出由盈转亏、由亏转盈或相对沪深 300 领先状态切换的日期，并给出下一项可核查条件。跟踪强度单独更新，保留原意见。仅对当时已确认送达、准时且能核对原文的新模拟试买复查条件。此前没有记录条件的建议仍按原期限评分。
- 短线、波段分别以当期印出的五日低点、二十日均价为固定复查价。按未复权收盘价检查首次跌破、收复和再度跌破，行情缺口不推断。中线继续核对后续已披露财报中归母净利同比或累计每股经营现金流转负的情况，离开自选仍跟到期。未投递草稿的近期变化可在七天内补记。
- 对照假设首次跌破后的下一交易日开盘退出，此后现金零收益。两种情形按同一前复权序列和往返成本 0.20 个百分点计算。期末才跌破、缺少可比价格、退出日一字行情或信号日至首次跌破日复权价差变化的记录不做该项对照。除权除息可能影响未复权价格，须复核。原到期成绩独立保留。此功能不下单，不增加模型请求或群发时段，无需新增密钥。

#### 次日波动范围与执行时间

- 取连续 61 个交易日的不复权日线。每天以最高价和最低价相对前收盘的较大绝对偏离为样本，将近 60 个样本从小到大排序，取第 49 个值乘当日收盘价作为半宽，上下界四舍五入到分。目标是覆盖约八成的下一交易日完整高低区间，跳空、除权及突发信息都可能造成越界。该范围不预测涨跌方向，也不代表止损、目标价或盈利概率。
- 核对回执原文与确认时间后，次日用实际最高和最低价复核。按股票和交易日统计区间覆盖与平均半宽，单列新越界记录，停牌或缺数据留待核验，30 个自然日内主动补查。统计与试买成绩分开，旧期不补造预测。
- 新浪 60 分钟行情用于核对腾讯当日开盘价和收盘价，并比较首小时成交量与之前 20 个交易日同时段均量。两源开盘价或收盘价相差超过 0.006 元时暂缓新增入选、操作判断及区间预测。新浪数据缺失时只略去盘中信息。财报可用时增加扣非每股收益。
- 自选日报未显式设置 `MAX_WORKERS` 时默认并行分析两只股票，已有配置优先。主营资料与行情并行读取。工作流只从生成日志提取 `watchlist-timing` 三段秒数，分别涵盖取数、分析和复盘渲染。原有时段、群聊和模型配置不变，无额外盘中推送。并发受服务限流时可将 `MAX_WORKERS` 设为 1。

### 修改自选股

方法一：修改仓库 Secret `STOCK_LIST`

方法二：直接修改代码后推送：
```bash
# 修改 .env.example 或在代码中设置默认值
git commit -am "Update stock list"
git push
```

### 常见问题

**Q: 为什么定时任务没有执行？**
A: GitHub Actions 高峰时可能延迟或丢弃调度。先查看工作流是否启用，再查看运行记录中的交易日和回执。

**Q: 如何查看历史报告？**
A: Actions → 选择运行记录 → Artifacts → 下载 `analysis-reports-xxx`

**Q: 免费额度够用吗？**
A: 每次运行约 2-5 分钟，一个月 22 个工作日 = 44-110 分钟，远低于 2000 分钟限制。

---

## 🌐 云服务器上部署了，但不知道怎么用浏览器访问？

详见 → [云服务器 Web 界面访问指南](deploy-webui-cloud.md)

涵盖：直接部署和 Docker 两种方式的启动与访问、安全组/防火墙配置、常见问题排查、Nginx 反向代理（可选）。

---

**祝部署顺利！🎉**
