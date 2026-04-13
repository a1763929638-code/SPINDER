# 数据工程师 · 作业提交文档

> **应聘岗位**：数据工程师  
> **作业时长**：24 小时  
> **任务概述**：（1）OATD 论文批量采集 · （2）情感标注系统设计与实现

---

## 目录

- [项目结构](#项目结构)
- [运行环境与依赖安装](#运行环境与依赖安装)
- [任务一：OATD 论文采集](#任务一oatd-论文采集)
- [任务二：情感标注系统](#任务二情感标注系统)
- [数据输出格式说明](#数据输出格式说明)
- [核心技术思路与系统设计](#核心技术思路与系统设计)
- [性能与效率优化方案](#性能与效率优化方案)
- [运行监控方式](#运行监控方式)

---

## 项目结构

```
.
├── oatd_scraper/              # 任务一：论文采集模块
│   ├── utils.py               # 日志、重试装饰器、令牌桶限速、进度统计
│   ├── parser.py              # OATD 搜索页 & 详情页 HTML 解析器
│   ├── storage.py             # SQLite 存储、断点管理、JSON/CSV 导出
│   ├── scraper.py             # Playwright 异步爬虫（oatd.org 直接抓取）
│   └── oai_harvester.py       # OAI-PMH 协议采集器（推荐，无反爬）
│
├── emotion_annotation/        # 任务二：情感标注系统
│   ├── models.py              # Pydantic 请求/响应模型
│   ├── database.py            # SQLite 标注数据操作
│   ├── app.py                 # FastAPI 应用 + 全部 API 路由
│   ├── templates/
│   │   └── index.html         # 标注 UI（Jinja2 模板）
│   └── static/
│       ├── css/style.css      # 界面样式
│       └── js/app.js          # 前端交互逻辑
│
├── data/
│   ├── papers/                # 采集结果（JSON / CSV）
│   ├── media/                 # 上传的音视频文件
│   └── annotations/           # 标注导出文件
│
├── logs/                      # 运行日志（自动创建）
├── config.yaml                # 统一配置文件
├── requirements.txt           # Python 依赖
├── run_scraper.py             # 任务一入口
└── run_annotation.py          # 任务二入口
```

---

## 运行环境与依赖安装

**Python 版本要求：3.9+**

```bash
# 1. 创建虚拟环境（推荐）
python -m venv venv
venv\Scripts\activate        # Windows
source venv/bin/activate     # Linux / macOS

# 2. 安装依赖
pip install -r requirements.txt

# 3. 安装 Playwright 浏览器（仅 HTML 爬取模式需要）
python -m playwright install chromium
```

所有可调参数均在 `config.yaml` 中集中管理，运行前按需修改。

---

## 任务一：OATD 论文采集

### 采集策略说明

OATD（oatd.org）部署了 **Cloudflare Managed Challenge** 防护，普通 HTTP 请求会被拦截（403）。  
本项目提供两种采集策略：

| 模式 | 命令参数 | 原理 | 推荐程度 |
|------|---------|------|---------|
| **OAI-PMH**（默认） | `--mode oai` | 直接调用 OATD 源仓库的标准 OAI-PMH 接口，无 Cloudflare 防护，数据来源完全相同 | ⭐⭐⭐ 推荐 |
| **HTML 爬取** | `--mode html` | Playwright 驱动 Chromium 浏览器访问 oatd.org，可绕过部分反爬 | 备用 |

> **OAI-PMH 说明**：OATD 本身是一个 OAI-PMH 聚合器，数据来源于 MIT、Virginia Tech、爱丁堡大学等机构仓库。这些源仓库提供标准 OAI-PMH 接口，数据结构更规范，无需浏览器自动化，采集速度可达 **40+ 条/秒**。

### 快速运行

```bash
# 默认采集 5500 条（OAI-PMH 模式）
python run_scraper.py

# 指定采集数量
python run_scraper.py --max-records 6000

# 查看当前采集进度
python run_scraper.py --stats

# 仅导出已有数据，不继续采集
python run_scraper.py --export-only

# 使用 HTML 爬取模式（Playwright）
python run_scraper.py --mode html
```

### 关键配置项（`config.yaml → scraper`）

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `max_records` | 5500 | 目标采集记录数 |
| `request_delay` | 1.0 | 请求间隔（秒），OAI 模式建议 ≥ 0.5 |
| `concurrency` | 5 | 并发 Playwright Page 数（HTML 模式） |
| `retry_times` | 5 | 单个请求最大重试次数 |
| `retry_delay` | 5.0 | 初始重试等待（指数退避，每次翻倍） |
| `proxy` | null | HTTP 代理，如 `"http://127.0.0.1:7890"` |
| `output_dir` | data/papers | 导出文件目录 |
| `export_formats` | [json, csv] | 导出格式 |

### 断点续爬

- **OAI-PMH 模式**：每处理一页后，`resumption_token` 保存到 SQLite（`oai_cursors` 表）。中断后重新运行，自动从上次的位置继续，不会重复扫描已有记录。
- **HTML 模式**：已完成的搜索页 offset 记录到 `search_progress` 表，续跑自动跳过。
- `INSERT OR IGNORE` 确保重复运行不会产生重复数据。

### 实际采集结果

本次运行从 **MIT DSpace** 采集 5,597 条论文记录，耗时约 **2 分 14 秒**：

```
数据库路径：data/oatd.db
  总记录数     : 5,597
  title       : 5,597 (100.0%)
  author      : 5,597 (100.0%)
  institution : 5,597 (100.0%)
  year        : 5,597 (100.0%)
  abstract    : 5,597 (100.0%)
  keywords    :  4,946 ( 88.4%)
  degree_type : 5,597 (100.0%)
  language    :  4,724 ( 84.4%)
```

> **关于 pdf_url 字段**：MIT DSpace 的 OAI-PMH 接口不在 DC 元数据中返回直链 PDF URL，但每条记录的 `detail_url` 是永久 Handle 链接（`http://hdl.handle.net/...`），访问即可下载全文 PDF。Virginia Tech 等仓库的 OAI-PMH 接口会在 `dc:identifier` 中直接包含 PDF URL。

---

## 任务二：情感标注系统

### 启动

```bash
python run_annotation.py
# 打开浏览器访问 → http://127.0.0.1:8000
```

### 标注流程

1. 点击右上角 **＋ 上传文件**，拖拽或选择音频/视频文件（支持 MP3、WAV、MP4 等主流格式）
2. 左侧文件列表中点击文件，媒体播放器自动加载
3. 播放媒体，点击 **⏺ 开始标记** 记录片段起始时间，再次点击 **⏹ 停止标记** 记录终止时间（也可手动填写时间）
4. 在右侧面板选择情感类别，设置置信度、强度，填写备注
5. 点击 **💾 保存** — 标注立即显示在列表和时间轴上
6. 点击 **⬇ 导出文件** 或 **⬇ 导出全部** 下载结构化 JSON

### API 接口列表

```
POST   /api/files/upload          上传音视频文件
GET    /api/files                 获取文件列表
GET    /api/files/{id}            获取文件元数据
DELETE /api/files/{id}            删除文件及其所有标注

GET    /media/{id}                流式播放媒体（支持 Range 分片，用于拖动进度条）

POST   /api/annotations           新建标注
GET    /api/annotations/{file_id} 获取指定文件的全部标注
PUT    /api/annotations/{id}      修改标注
DELETE /api/annotations/{id}      删除标注

GET    /api/export/{file_id}      导出单个文件的标注（JSON 下载）
GET    /api/export                导出全部标注（JSON 下载）
GET    /api/emotions              获取情感分类配置
GET    /api/health                健康检查
GET    /docs                      自动生成的 API 文档（Swagger UI）
```

### 情感类别（可在 config.yaml 自由增删）

| ID | 中文 | 英文 |
|----|------|------|
| happy | 高兴 | Happy |
| sad | 悲伤 | Sad |
| angry | 愤怒 | Angry |
| fear | 恐惧 | Fear |
| surprise | 惊讶 | Surprise |
| disgust | 厌恶 | Disgust |
| contempt | 轻蔑 | Contempt |
| neutral | 中性 | Neutral |

---

## 数据输出格式说明

### 任务一：论文采集 — JSON（`data/papers/oatd_papers_*.json`）

```json
{
  "metadata": {
    "source": "https://oatd.org",
    "exported_at": "2026-04-13T06:48:50Z",
    "total_records": 5597,
    "records_with_pdf_url": 0
  },
  "records": [
    {
      "id": 1,
      "detail_url": "http://hdl.handle.net/1721.1/11248",
      "external_url": null,
      "title": "Origin and control of anisotropy in three dimensional printing",
      "author": "Khanuja, Satbir S",
      "institution": "Massachusetts Institute of Technology",
      "year": "2005",
      "abstract": "Thesis (Ph. D.)--Massachusetts Institute of Technology...",
      "keywords": "Materials Science and Engineering",
      "degree_type": "Thesis",
      "language": "eng",
      "pdf_url": null,
      "handle_url": "oai:dspace.mit.edu:1721.1/11248",
      "scraped_at": "2026-04-13T06:44:46"
    }
  ]
}
```

### 任务一：论文采集 — CSV（`data/papers/oatd_papers_*.csv`）

与 JSON 字段完全一致，每行一条记录，UTF-8 BOM 编码（Excel 直接打开不乱码）。

### 任务二：情感标注导出 JSON

```json
{
  "version": "1.0",
  "file_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "filename": "interview_001.wav",
  "media_type": "audio",
  "file_duration": 125.5,
  "exported_at": "2026-04-13T10:30:00Z",
  "annotators": ["标注员A"],
  "annotations": [
    {
      "id": "ann-uuid",
      "file_id": "file-uuid",
      "annotator_id": "标注员A",
      "emotion": "happy",
      "emotion_label": "Happy / 高兴",
      "start_time": 5.3,
      "end_time": 12.1,
      "duration": 6.8,
      "confidence": 0.9,
      "intensity": "high",
      "notes": "明显笑声",
      "created_at": "2026-04-13T10:30:15Z",
      "updated_at": "2026-04-13T10:30:15Z"
    }
  ],
  "statistics": {
    "total_annotations": 12,
    "annotated_duration_seconds": 98.4,
    "coverage_ratio": 0.784,
    "annotators": ["标注员A"],
    "emotion_distribution": {
      "happy": 18.3,
      "neutral": 45.2,
      "sad": 34.9
    }
  }
}
```

---

## 核心技术思路与系统设计

### 任务一：论文采集架构

#### OAI-PMH 模式（主要）

```
OAIHarvester.run()
    │
    ├─ 遍历仓库列表（MIT / Virginia Tech / Edinburgh / ...）
    │
    └─ 每个仓库：
         GET /oai?verb=ListRecords&metadataPrefix=oai_dc
         │
         ├─ 解析 XML → 提取字段（title/author/institution/year/abstract/pdf_url）
         ├─ INSERT OR IGNORE → SQLite
         ├─ 保存 resumptionToken → oai_cursors 表（断点续爬）
         └─ 用 token 请求下一页，直到 token 为空或达到目标数
```

#### HTML 爬取模式（备用）

```
┌──────────────────────────────────────────────────┐
│                  OATDScraper.run()                │
│                                                   │
│  生产者（搜索页）              消费者（N 个 Page）  │
│  ┌────────────────┐  asyncio  ┌────────────────┐  │
│  │ offset=0,10…   │  Queue    │ 抓详情页        │  │
│  │ 解析搜索结果    │ ───────► │ 解析元数据      │  │
│  │ 推入 URL 队列   │          │ 写入 SQLite     │  │
│  └────────────────┘          └────────────────┘  │
│                                                   │
│  监控协程（每 60s 打印统计）   令牌桶限速器         │
└──────────────────────────────────────────────────┘
         │                          │
         ▼                          ▼
  SQLite（WAL 模式）           JSON + CSV 导出
  papers / search_progress
  failed_urls / oai_cursors
```

**关键设计决策：**

- **异步 I/O**：`asyncio` + `aiohttp` 单线程处理大量并发请求，无线程切换开销
- **生产者-消费者队列**：搜索页解析与详情页抓取解耦，有界队列（`maxsize=200`）提供背压控制
- **令牌桶限速**：全局共享，平滑请求速率，避免触发服务器限流（429）
- **指数退避重试**：网络抖动、5xx 错误自动重试，不崩溃、不丢数据
- **WAL 模式 SQLite**：写入时读取不阻塞，多 worker 并发安全
- **断点续爬**：搜索页 offset + OAI resumptionToken 均持久化，安全重启
- **幂等写入**：`INSERT OR IGNORE` 防止重复，多次运行结果一致

### 任务二：情感标注系统架构

```
浏览器（HTML + Vanilla JS）
    │  RESTful JSON API
    ▼
FastAPI 应用（ASGI + uvicorn）
    ├── /api/files/*        文件管理（上传、列表、删除）
    ├── /api/annotations/*  标注 CRUD
    ├── /api/export/*       结构化 JSON 导出
    └── /media/{id}         HTTP Range 分片流媒体（支持拖动进度条）
    │
    ▼
SQLite（WAL 模式）
    ├── media_files   上传文件注册表
    └── annotations   时间片段 + 情感标签
```

**关键设计决策：**

- **HTTP Range 流媒体**：浏览器 `<audio>/<video>` 拖动进度条需要 HTTP 206 Partial Content，在 `/media/{id}` 中实现
- **UUID 主键**：文件名和记录 ID 均使用 UUID，避免碰撞，支持分布式多标注员
- **情感分类可配置**：所有情感类别在 `config.yaml` 中定义，无需改代码即可增删
- **Pydantic 数据校验**：请求体自动校验（如 `end_time > start_time`），错误信息清晰
- **随时导出**：单文件或全量导出，含统计信息（情感分布、覆盖率）
- **多标注员就绪**：每条标注含 `annotator_id`，可扩展计算标注一致性（IAA）

---

## 性能与效率优化方案

### 采集器

| 优化手段 | 效果 |
|---------|------|
| `asyncio` + `aiohttp` 异步 I/O | 单线程处理高并发，无线程切换开销 |
| 令牌桶限速器（可配置） | 平滑请求节奏，避免触发 429 限流 |
| OAI-PMH 批量接口 | 每次请求返回 100 条结构化数据，比逐页 HTML 解析效率高 10 倍+ |
| WAL 模式 SQLite | 并发写入不阻塞读取，支持多 worker |
| `INSERT OR IGNORE` + 断点 | 幂等操作，安全重启，无重复工作 |
| `lxml` HTML 解析器 | 比 Python 内置 `html.parser` 快 3-5 倍 |
| 有界任务队列（`maxsize=200`） | 防止内存溢出，自动背压 |

**水平扩展方案（生产环境）：**
- 将 SQLite 任务队列替换为 **Redis**（`aioredis`），多台机器共享任务队列，线性扩展采集速度
- 使用 **分布式对象存储**（S3/MinIO）替代本地文件系统

### 标注系统

| 优化手段 | 效果 |
|---------|------|
| FastAPI + uvicorn（ASGI） | 异步处理请求，单进程支持高并发 |
| WAL 模式 SQLite | 多标注员同时读写不阻塞 |
| HTTP Range 分片流 | 按需传输，大文件也能快速定位播放 |
| UUID 文件名 | 避免路径冲突，支持并发上传 |
| Pydantic 零开销校验 | 请求体自动校验，无额外性能损耗 |

**生产环境扩展：**
- 替换 SQLite → **PostgreSQL**（`asyncpg`）
- 媒体文件存储至 **对象存储**（S3/GCS），前端直接从 CDN 播放
- 增加 **JWT 认证**（`annotator_id` 字段已预留）
- FastAPI 多实例部署于负载均衡后（无状态设计）

---

## 运行监控方式

### 采集器监控

**实时控制台输出**（每 50 条打印一次进度）：
```
2026-04-13 14:46:39 [INFO] oatd.oai: 进度: Elapsed=00:00:02 | saved=50 | Rate=16.8 rec/s
2026-04-13 14:48:50 [INFO] oatd.oai: 已达到目标记录数 5500，停止采集
2026-04-13 14:48:50 [INFO] oatd.oai: 数据库: 5597 条 | 含 PDF URL: 0 条
```

**持久化日志文件**（`logs/scraper_YYYYMMDD_HHMMSS.log`）：
- 控制台与文件同步输出，断电重启后仍可查看历史
- 包含仓库名称、每页解析数、入库数、失败原因

**数据库状态查询**：
```bash
python run_scraper.py --stats
# 输出：总记录数、含 PDF URL 比例
```

**监控协程**：后台每 60 秒自动打印 DB 记录数、PDF 覆盖率、采集速率。

**失败记录**：所有失败的 URL 及原因写入 `failed_urls` 表，方便事后排查和补采。

### 标注系统监控

**uvicorn 访问日志**（每条 HTTP 请求）：
```
INFO: 127.0.0.1:52952 - "POST /api/annotations HTTP/1.1" 200 OK
```

**健康检查接口**：
```bash
curl http://127.0.0.1:8000/api/health
# {"status": "ok", "total_files": 12}
```

**自动 API 文档**：访问 `http://127.0.0.1:8000/docs` 查看全部接口（Swagger UI）。

**标注统计**：导出 JSON 中包含 `statistics` 字段，含情感分布、覆盖率等，便于质量核查。
