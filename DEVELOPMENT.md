# 出口退税数据平台 — 项目开发文档

> **版本**: 3.0.0
> **最后更新**: 2026-07-23
> **项目路径**: `D:\JMH\外汇退税\Date-Project`

---

## 目录

1. [项目概述](#1-项目概述)
2. [系统架构](#2-系统架构)
3. [技术栈](#3-技术栈)
4. [目录结构](#4-目录结构)
5. [数据库设计](#5-数据库设计)
6. [ERP RESTful API 设计](#6-erp-restful-api-设计)
7. [ETL 与定时任务](#7-etl-与定时任务)
8. [模块设计](#8-模块设计)
9. [开发路线图](#9-开发路线图)
10. [部署与运维](#10-部署与运维)

---

## 1. 项目概述

### 1.1 业务背景

本项目是 Java ERP 系统的**数据处理子服务**，负责出口退税申报全流程的数据解析、库存匹配和文件生成。

### 1.2 当前八张核心业务表

| # | 表名 | 职责 | 业务主键 |
|---|------|------|----------|
| 1 | `customs_declaration_items` | 报关资料商品明细（Excel+PDF配对上传） | `contract_no` + `item_no` |
| 2 | `customs_export_dates` | 报关单出口日期（Excel/截图OCR上传） | `customs_declaration_no` (18位) |
| 3 | `purchase_invoice_items` | 进项电子发票商品明细（PDF解析） | `invoice_no` + `item_sequence` |
| 4 | `purchase_invoice_inventory` | 发票商品FIFO库存（上传即同步） | `invoice_no` + `item_sequence` |
| 5 | `purchase_inventory_allocations` | FIFO库存扣减流水 | `export_detail_id` + `inventory_id` |
| 6 | `tax_refund_export_details` | 出口退税申报明细 | `correlation_no` |
| 7 | `tax_refund_purchase_details` | 进货退税申报明细 | `detail_key` |
| 8 | `foreign_exchange_receipts` | 外汇回款明细 | `contract_no` + `customs_declaration_no` |

每张表均包含 `upload_batch_id`、`source_hash`、`source_row` 等完整追溯到原始文件/页面的字段。

### 1.3 核心业务流程

```
┌─────────────────────────────────────────────────────────────┐
│                     数  据  导  入                           │
│                                                              │
│  报关Excel+PDF ──→ customs_declaration_items (整单覆盖)       │
│  出口日期Excel/截图 ──→ customs_export_dates (upsert)         │
│                        ──→ 回填报关商品 export_date           │
│  进项发票PDF ──→ purchase_invoice_items (整单覆盖)            │
│              ──→ purchase_invoice_inventory (同步，已耗不恢复) │
│  出口明细Excel ──→ tax_refund_export_details (upsert)        │
│  进货明细Excel ──→ tax_refund_purchase_details (upsert)      │
│  外汇回款Excel ──→ foreign_exchange_receipts (upsert)        │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                   FIFO 出口明细生成                           │
│                                                              │
│  报关单 + 申报年月/批次                                       │
│       │                                                      │
│       ├── 生成出口明细 (correlation_no = 年月+批次+序号)       │
│       ├── 按 SKU+单位 匹配库存 → FOR UPDATE 锁定              │
│       ├── 按开票日期 FIFO 扣减 → purchase_inventory_allocations│
│       └── 生成进货明细 (detail_key = FIFO:export_id:inventory_id)│
│                                                              │
│  同一事务提交：出口明细 + 库存扣减流水 + 进货明细               │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                    最终文件生成                               │
│                                                              │
│  出口 ←→ 进货 按 correlation_no 关联(一对多)                  │
│  报关单21位→18位匹配回款                                      │
│  回款按FOB比例分配                                            │
│  供应商按可退税额降序 → 生成批次号(001,003,004...)             │
│  按模板输出 Excel                                             │
└─────────────────────────────────────────────────────────────┘
```

### 1.4 部署架构

```
┌──────────────────────┐       HTTP/REST       ┌──────────────────────┐
│    Java ERP 系统       │ ────────────────────▶│   Python 数据服务      │
│                       │   内网，无公网暴露      │   (FastAPI :8000)     │
│   用户认证 ●          │                       │                       │
│   菜单权限 ●          │                       │  数据导入 API         │
│   业务路由 ●          │                       │  报关单→出口明细 API   │
│   ...                │                       │  最终文件生成 API      │
│                       │                       │  定时 ETL (APScheduler)│
└──────────────────────┘                       └───────────┬───────────┘
                                                           │
                                                    ┌──────▼──────┐
                                                    │  MySQL 8.0  │
                                                    │  8张业务表   │
                                                    └─────────────┘
```

- **权限在 Java ERP 侧**，Python 不做登录/鉴权
- Python 绑 `127.0.0.1` 或内网 IP；跨机器部署时 ERP 通过 Nginx 反向代理转发
- 跨机器时增加：内网 IP 白名单 + 服务间共享 Secret 的简单 HMAC 签名

---

## 2. 系统架构

### 2.1 分层设计

采用 **三层 + 独立调度进程**：

```
┌──────────────────────────────────────────────┐
│               API 层 (FastAPI)                │
│  api/upload.py    api/erp_api.py              │
│  api/export.py    api/customs.py              │
│  职责: 路由注册、参数校验、响应格式化            │
└──────────────────┬───────────────────────────┘
                   │
┌──────────────────▼───────────────────────────┐
│              服务层 (services/)                │
│  customs_export_service.py                    │
│  inventory_service.py   (FIFO)                │
│  import_service.py                            │
│  export_service.py                            │
│  query_service.py       (ERP 查询)            │
│  职责: 业务逻辑编排、事务控制                   │
└──────────────────┬───────────────────────────┘
                   │
┌──────────────────▼───────────────────────────┐
│             仓库层 (repository/)               │
│  base.py   export_repo.py  purchase_repo.py   │
│  customs_repo.py  inventory_repo.py           │
│  receipt_repo.py                              │
│  职责: 数据访问封装、接收调用方传入的连接/事务     │
└──────────────────┬───────────────────────────┘
                   │
┌──────────────────▼───────────────────────────┐
│           MySQL OLTP 唯一事实库                │
│  导入审计: 上传批次、文件哈希、解析错误          │
│  业务表: 八张核心表                            │
│  生成快照: generation_runs / suppliers / files │
│  读取视图: 报表查询用视图/物化表                │
└──────────────────────────────────────────────┘

┌──────────────────────────────────────────────┐
│          调度进程 (独立于 API)                  │
│  etl/scheduler.py (APScheduler)               │
│  etl/pipelines.py                             │
│  职责: 定时刷新读取视图、数据质量检查            │
└──────────────────────────────────────────────┘
```

### 2.2 关键设计原则

1. **OLTP 是唯一事实来源**。出口明细、进货明细、库存扣减流水在一次事务中提交，不经过夜间 ETL 二次计算。
2. **Repository 不管理事务**。连接/事务由 Service 层控制并传入，Repository 只执行 SQL。
3. **读取模型与写入模型分离**。导出和 ERP 查询走视图/快照，不直接 JOIN 业务表。
4. **生成结果可复现**。每次文件生成记录运行批次、供应商排名、模板版本和输出哈希。
5. **调度进程独立**。定时任务不在 FastAPI 进程内运行，避免阻塞 API。

---

## 3. 技术栈

| 组件 | 技术 | 说明 |
|------|------|------|
| **后端框架** | FastAPI 0.116+ | 保持现有，OpenAPI 文档自动生成 |
| **ASGI 服务器** | Uvicorn | 单进程，内部服务够用 |
| **数据库驱动** | PyMySQL | 保持现有，直接可控的事务管理 |
| **数据库连接池** | DBUtils.PooledDB | 稳定可靠 |
| **数据校验** | Pydantic v2 | 请求/响应模型 |
| **配置管理** | pydantic-settings | .env 自动加载 |
| **Excel 读写** | openpyxl + pandas | 保持现有 |
| **PDF 解析** | pdfplumber | 报关单/发票 PDF 文本提取 |
| **定时调度** | APScheduler 3.x | 独立进程，轻量级 |
| **日志** | loguru | 结构化日志 |
| **数据库迁移** | 版本化 SQL 文件 (`sql/migrations/`) | 简单可靠，不引入 Alembic |

### 3.1 依赖清单

```txt
# 现有 (保持不变)
fastapi==0.116.1
uvicorn[standard]==0.35.0
pymysql==1.1.1
pandas==2.3.1
openpyxl==3.1.5
python-multipart==0.0.20
pdfplumber==0.11.0

# 新增
pydantic==2.10.0
pydantic-settings==2.6.0
apscheduler==3.10.4
loguru==0.7.3
DBUtils==3.1.0

# 开发/测试
pytest==8.0.0
httpx==0.28.0
```

---

## 4. 目录结构

```
Date-Project/
├── README.md
├── DEVELOPMENT.md
├── .env / .env.example
├── requirements.txt
├── restart-all.cmd / restart-all.ps1

├── backend/                           # FastAPI 应用
│   ├── __init__.py
│   ├── main.py                        # app 入口，CORS，路由注册
│   ├── config.py                      # 统一配置
│   ├── database.py                    # 连接池，init_database
│   │
│   ├── api/                           # 路由层
│   │   ├── __init__.py
│   │   ├── router.py                  # include_router 汇总
│   │   ├── health.py                  # GET /api/health
│   │   ├── upload.py                  # 所有 /api/upload/* 端点
│   │   ├── customs.py                 # 报关单查询+转换端点
│   │   ├── export.py                  # /api/export/final-package
│   │   └── erp_api.py                 # /api/v1/erp/* 查询端点
│   │
│   ├── schemas/                       # Pydantic 模型
│   │   ├── __init__.py
│   │   ├── request.py                 # 请求体
│   │   ├── response.py                # 统一响应 {code, message, data, request_id}
│   │   └── entities.py                # 业务实体
│   │
│   ├── services/                      # 业务逻辑层（控制事务）
│   │   ├── __init__.py
│   │   ├── import_service.py          # 导入业务
│   │   ├── customs_export_service.py  # 报关单→出口明细 FIFO 生成
│   │   ├── inventory_service.py       # 发票库存 + FIFO 扣减
│   │   ├── export_service.py          # 最终文件生成
│   │   └── query_service.py           # ERP 查询（读视图/快照）
│   │
│   ├── repository/                    # 数据访问层（不做事务控制）
│   │   ├── __init__.py
│   │   ├── base.py                    # 接收 connection/cursor 参数
│   │   ├── export_repo.py
│   │   ├── purchase_repo.py
│   │   ├── customs_repo.py
│   │   ├── inventory_repo.py
│   │   └── receipt_repo.py
│   │
│   ├── middleware/
│   │   ├── __init__.py
│   │   └── request_log.py             # API 请求日志
│   │
│   └── utils/
│       ├── __init__.py
│       ├── parsers/                   # 各类文件解析器
│       │   ├── __init__.py
│       │   ├── tax_refund_parser.py
│       │   ├── receipt_parser.py
│       │   ├── customs_declaration_parser.py
│       │   ├── customs_declaration_pdf_parser.py
│       │   ├── customs_export_date_parser.py
│       │   ├── purchase_invoice_parser.py
│       │   └── ocr_service.py
│       └── helpers.py                 # decimal_value, text, clean 等
│
├── etl/                               # 定时调度（独立进程）
│   ├── __init__.py
│   ├── scheduler.py                   # APScheduler 实例，两个 cron job
│   ├── pipelines.py                   # ODS→DWD→DWS（顺序执行）
│   └── tasks.py                       # 任务函数
│
├── cli/                               # 命令行工具
│   ├── __init__.py
│   ├── main.py                        # CLI 入口
│   ├── db_commands.py                 # init-db, show-status
│   ├── import_commands.py             # 各类导入命令
│   ├── export_commands.py             # export-final
│   └── etl_commands.py                # run-etl, start-scheduler, list-jobs
│
├── sql/
│   ├── schema.sql                     # 当前全量建表语句
│   └── migrations/                    # 版本化增量 DDL
│       ├── V001__init_ods.sql
│       ├── V002__customs_tables.sql
│       └── ...
│
├── tools/                             # 分析/校验脚本（现有保留）
├── exports/                           # 最终文件输出
│   └── 汇总/
├── frontend/                          # Vue 3 + Vite（现有）
└── tests/
    ├── conftest.py
    ├── test_parsers.py
    ├── test_fifo.py
    ├── test_api.py
    └── fixtures/
```

---

## 5. 数据库设计

### 5.1 数据分层模型

当前项目首先是**业务事务系统（OLTP）**，在此基础上建设读取模型：

```
┌──────────────────────────────────┐
│         导入审计层                 │
│  upload_batch_id                 │
│  source_hash                    │
│  source_row / source_page       │
│  uploaded_file_name             │
│  imported_at                    │
│  → 每张业务表都自带这些字段        │
└──────────────┬───────────────────┘
               │
┌──────────────▼───────────────────┐
│        OLTP 业务库（唯一事实）     │
│  八张核心表                       │
│  FIFO 事务保证一致性              │
│  → 不做 ETL 二次计算              │
└──────────────┬───────────────────┘
               │
┌──────────────▼───────────────────┐
│       读取模型（视图/快照）        │
│  报表查询视图                    │
│  文件生成运行快照表               │
│  → ERP API 查询入口              │
└──────────────────────────────────┘
```

### 5.2 八张核心业务表

#### 5.2.1 customs_declaration_items（报关资料商品明细）

上传方式：Excel（商品明细） + PDF（报关单号、申报日期）配对上传，按合同号整单覆盖。

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | BIGINT UNSIGNED PK | 自增主键 |
| `contract_no` | VARCHAR(100) NOT NULL | 合同协议号，与 item_no 组成业务唯一键 |
| `invoice_no` | VARCHAR(100) NOT NULL | 发票号码 |
| `customs_declaration_no` | VARCHAR(30) NULL | 18位海关编号（从PDF提取） |
| `declaration_date` | DATE NULL | 申报日期（从PDF提取） |
| `export_date` | DATE NULL | 出口日期（从 customs_export_dates 回填） |
| `declaration_month` | CHAR(6) NULL | 申报年月（生成出口明细时填写） |
| `declaration_batch` | CHAR(3) NULL | 申报批次（生成出口明细时填写） |
| `sequence_no` | CHAR(8) NULL | 申报序号（生成出口明细时填写） |
| `correlation_no` | VARCHAR(50) NULL | 关联号（生成出口明细时填写） |
| `item_no` | VARCHAR(20) NOT NULL | 商品项号 |
| `product_code` | VARCHAR(30) NOT NULL | 海关商品编码 |
| `product_name` | VARCHAR(500) NULL | 商品名称（拆分自名称及规格） |
| `specification` | VARCHAR(500) NULL | 规格型号（拆分自名称及规格，用作库存SKU） |
| `quantity_value` | DECIMAL(20,6) NULL | 第一数量（出口数量） |
| `quantity_unit` | VARCHAR(50) NULL | 第一单位（出口计量单位） |
| `total_price` | DECIMAL(20,4) NULL | 总价（美元离岸价） |
| `currency` | VARCHAR(20) NULL | 币制 |
| + 追溯字段 | | upload_batch_id, uploaded_file_name, source_hash, source_sheet, source_row, imported_at, updated_at |

业务唯一键：`(contract_no, item_no)`

#### 5.2.2 customs_export_dates（报关单出口日期）

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | BIGINT UNSIGNED PK | 自增主键 |
| `customs_declaration_no` | VARCHAR(30) NOT NULL UNIQUE | 18位报关单号（业务唯一键） |
| `export_date` | DATE NOT NULL | 出口日期 |
| + 追溯字段 | | upload_batch_id, uploaded_file_name, source_hash, source_sheet, source_row, imported_at, updated_at |

#### 5.2.3 purchase_invoice_items（进项电子发票商品明细）

按发票号码整单覆盖。

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | BIGINT UNSIGNED PK | 自增主键 |
| `invoice_no` | VARCHAR(30) NOT NULL | 发票号码 |
| `invoice_date` | DATE NOT NULL | 开票日期 |
| `seller_name` | VARCHAR(500) NOT NULL | 销售方名称 |
| `seller_tax_id` | VARCHAR(50) NOT NULL | 销售方纳税号 |
| `item_sequence` | INT NOT NULL | 商品顺序号（从1开始） |
| `project_name` | VARCHAR(1000) NOT NULL | 项目名称 |
| `specification` | VARCHAR(500) NULL | 规格型号（库存SKU来源） |
| `unit` | VARCHAR(50) NULL | 单位 |
| `quantity` | DECIMAL(20,6) NULL | 数量 |
| `amount` | DECIMAL(20,2) NOT NULL | 不含税金额 |
| `tax_rate` | VARCHAR(30) NOT NULL | 税率 |
| `tax_amount` | DECIMAL(20,2) NOT NULL | 税额 |
| + 追溯字段 | | upload_batch_id, uploaded_file_name, source_hash, source_page, imported_at, updated_at |

业务唯一键：`(invoice_no, item_sequence)`

#### 5.2.4 purchase_invoice_inventory（发票商品FIFO库存）

与发票上传在同一事务中同步。**已消耗数量永不因重新上传恢复。**

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | BIGINT UNSIGNED PK | 库存批次自增主键 |
| `invoice_no` | VARCHAR(30) NOT NULL | 发票号码 |
| `invoice_date` | DATE NOT NULL | 开票日期（FIFO排序依据） |
| `seller_tax_id` | VARCHAR(50) NOT NULL | 销售方纳税号 |
| `item_sequence` | INT NOT NULL | 商品序号 |
| `normalized_sku` | VARCHAR(500) NOT NULL | 去空格大写后的SKU（匹配报关商品规格） |
| `unit` | VARCHAR(50) NOT NULL | 单位（匹配报关商品计量单位） |
| `original_quantity` | DECIMAL(20,6) NOT NULL | 原始入库数量 |
| `available_quantity` | DECIMAL(20,6) NOT NULL | 可用数量 = original - consumed |
| `original_amount` | DECIMAL(20,2) NOT NULL | 原始金额 |
| `available_amount` | DECIMAL(20,2) NOT NULL | 可用金额 |
| `tax_rate` | VARCHAR(30) NOT NULL | 税率 |
| `original_tax_amount` | DECIMAL(20,2) NOT NULL | 原始税额 |
| `available_tax_amount` | DECIMAL(20,2) NOT NULL | 可用税额 |
| + 追溯字段 | | source_hash, created_at, updated_at |

业务唯一键：`(invoice_no, item_sequence)`。FIFO 索引：`(normalized_sku, unit, invoice_date, invoice_no, item_sequence)`。

#### 5.2.5 purchase_inventory_allocations（FIFO库存扣减流水）

每次库存扣减一条记录。同一出口商品可有多条分配（跨发票拆分）。

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | BIGINT UNSIGNED PK | 自增主键 |
| `generation_id` | CHAR(36) NOT NULL | 业务批次UUID |
| `export_detail_id` | BIGINT UNSIGNED NOT NULL | 出口明细ID（外键） |
| `correlation_no` | VARCHAR(50) NOT NULL | 出口关联号 |
| `inventory_id` | BIGINT UNSIGNED NOT NULL | 发票库存批次ID（外键） |
| `allocation_sequence` | INT NOT NULL | FIFO拆分顺序，从1开始 |
| `allocated_quantity` | DECIMAL(20,6) NOT NULL | 本次扣减数量 |
| `allocated_amount` | DECIMAL(20,2) NOT NULL | 按数量分摊的金额 |
| `allocated_tax_amount` | DECIMAL(20,2) NOT NULL | 按数量分摊的税额 |
| `created_at` | DATETIME NOT NULL | 扣减时间 |

唯一键：`(export_detail_id, inventory_id)`。外键约束均 `ON DELETE RESTRICT`。

#### 5.2.6 tax_refund_export_details（出口退税申报明细）

来源：手工 Excel 上传，或报关资料通过 FIFO 生成。

| 关键字段 | 类型 | 说明 |
|----------|------|------|
| `id` | BIGINT UNSIGNED PK | 自增主键 |
| `correlation_no` | VARCHAR(50) UNIQUE NOT NULL | 业务唯一键 |
| `declaration_month` | CHAR(6) NOT NULL | 申报年月 YYYYMM |
| `declaration_batch` | VARCHAR(20) NOT NULL | 申报批次 |
| `sequence_no` | VARCHAR(20) NOT NULL | 申报序号(8位) |
| `export_invoice_no` | VARCHAR(100) NOT NULL | 出口发票号码 |
| `customs_declaration_no` | VARCHAR(100) NOT NULL | 报关单号(18位+3位项号) |
| `export_date` | DATE NULL | 出口日期 |
| `export_product_code` | VARCHAR(30) NOT NULL | 海关商品编码 |
| `export_product_name` | VARCHAR(500) NOT NULL | 出口商品名称 |
| `measurement_unit` | VARCHAR(50) NOT NULL | 计量单位 |
| `export_quantity` | DECIMAL(20,6) NOT NULL | 出口数量 |
| `fob_value_usd` | DECIMAL(20,4) NOT NULL | 美元离岸价 |
| `contract_no` | VARCHAR(100) NULL | FBA/RVG 合同号 |
| + 追溯字段 | | upload_batch_id, uploaded_file_name, source_hash, source_sheet, source_row, imported_at |

#### 5.2.7 tax_refund_purchase_details（进货退税申报明细）

来源：手工 Excel 上传（`MANUAL_EXCEL`），或 FIFO 库存自动生成（`FIFO_INVOICE`）。

| 关键字段 | 类型 | 说明 |
|----------|------|------|
| `id` | BIGINT UNSIGNED PK | 自增主键 |
| `detail_key` | VARCHAR(200) UNIQUE NOT NULL | 业务唯一键 |
| `source_type` | VARCHAR(30) NOT NULL | `MANUAL_EXCEL` 或 `FIFO_INVOICE` |
| `inventory_allocation_id` | BIGINT UNSIGNED NULL UNIQUE | 关联库存扣减流水ID |
| `allocation_sequence` | INT NOT NULL | 同关联号跨发票拆分顺序 |
| `correlation_no` | VARCHAR(50) NOT NULL | 与出口明细的关联号（一对多） |
| `supplier_tax_id` | VARCHAR(50) NOT NULL | 供货方纳税号 |
| `purchase_voucher_no` | VARCHAR(100) NOT NULL | 进货凭证号/发票号 |
| `quantity` | DECIMAL(20,6) NOT NULL | 进货数量 |
| `taxable_amount` | DECIMAL(20,4) NOT NULL | 计税金额 |
| `refundable_tax_amount` | DECIMAL(20,4) NOT NULL | 可退税额 |
| + 追溯字段 | | upload_batch_id, uploaded_file_name, source_hash, source_sheet, source_row, imported_at |

> **一对多关系**：一个出口商品可能跨多张发票 FIFO 扣减，因此 `correlation_no` 在进货明细中**不是唯一的**。唯一键是 `detail_key` (`MANUAL:关联号` 或 `FIFO:出口ID:库存ID`)。

#### 5.2.8 foreign_exchange_receipts（外汇回款明细）

| 关键字段 | 类型 | 说明 |
|----------|------|------|
| `contract_no` | VARCHAR(100) NOT NULL | 合同协议号 |
| `customs_declaration_no` | VARCHAR(100) NOT NULL | 报关单号 |
| `payment_amount_usd` | DECIMAL(20,4) NULL | 回款金额(USD) |
| `foreign_exchange_received_usd` | DECIMAL(20,4) NULL | 收汇金额(USD) |
| `monthly_exchange_rate` | DECIMAL(20,6) NULL | 月度汇率 |
| `actual_exchange_rate` | DECIMAL(20,6) NULL | 实际汇率 |
| + 其他 | | 出口日期、口岸、银行流水号、收汇时间、差额等 |

业务唯一键：`(contract_no, customs_declaration_no)`

### 5.3 文件生成审计表（新增）

每次"生成最终文件"操作记录运行快照，确保历史结果可复现。

#### 5.3.1 export_generation_runs

```sql
CREATE TABLE IF NOT EXISTS export_generation_runs (
    id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    generation_id   CHAR(36)        NOT NULL UNIQUE COMMENT '生成运行UUID',
    declaration_month CHAR(6)       NOT NULL COMMENT '申报年月',
    generated_at    DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
    total_suppliers INT             NOT NULL COMMENT '供应商总数',
    total_exports   INT             NOT NULL COMMENT '出口明细行数',
    total_purchases INT             NOT NULL COMMENT '进货明细行数',
    total_receipts  INT             NOT NULL COMMENT '回款行数',
    output_dir      VARCHAR(1000)   NOT NULL COMMENT '输出目录路径',
    template_hashes JSON            NOT NULL COMMENT '四套模板的SHA-256',
    status          ENUM('success','partial','failed') NOT NULL,
    error_message   TEXT            NULL,
    PRIMARY KEY (id),
    KEY idx_generation_month (declaration_month),
    KEY idx_generated_at (generated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='最终文件生成运行记录';
```

#### 5.3.2 export_generation_suppliers

```sql
CREATE TABLE IF NOT EXISTS export_generation_suppliers (
    id                  BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    generation_id       CHAR(36)        NOT NULL COMMENT '关联 export_generation_runs',
    supplier_tax_id     VARCHAR(50)     NOT NULL COMMENT '供货方纳税号',
    rank_position       INT             NOT NULL COMMENT '本次排名(1-based)',
    generated_batch_code VARCHAR(3)     NOT NULL COMMENT '本次生成的批次号',
    total_refundable    DECIMAL(20,4)   NOT NULL COMMENT '本次可退税额',
    purchase_count      INT             NOT NULL,
    export_count        INT             NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uk_generation_supplier (generation_id, supplier_tax_id),
    KEY idx_supplier (supplier_tax_id),
    CONSTRAINT fk_generation_supplier_run
        FOREIGN KEY (generation_id) REFERENCES export_generation_runs(generation_id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='每次生成时的供应商排名和批次号快照';
```

#### 5.3.3 export_generation_files

```sql
CREATE TABLE IF NOT EXISTS export_generation_files (
    id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    generation_id   CHAR(36)        NOT NULL COMMENT '关联 export_generation_runs',
    supplier_tax_id VARCHAR(50)     NULL COMMENT '供应商目录文件；汇总文件为NULL',
    file_type       ENUM('purchase','export','forex','enterprise','all_forex') NOT NULL,
    relative_path   VARCHAR(1000)   NOT NULL COMMENT '相对输出目录的路径',
    file_hash       CHAR(64)        NOT NULL COMMENT '生成文件SHA-256',
    file_size_bytes BIGINT UNSIGNED NOT NULL,
    row_count       INT             NOT NULL COMMENT '文件数据行数',
    template_name   VARCHAR(500)    NOT NULL COMMENT '使用的模板文件名',
    PRIMARY KEY (id),
    KEY idx_generation (generation_id),
    KEY idx_supplier_file (supplier_tax_id, file_type),
    CONSTRAINT fk_generation_file_run
        FOREIGN KEY (generation_id) REFERENCES export_generation_runs(generation_id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='每次生成的文件清单及哈希';
```

### 5.4 读取视图（ERP API 查询入口）

以下视图直接面向 ERP 查询和文件导出，**不做业务逻辑计算，只做展示聚合**。

#### 5.4.1 v_export_purchase_link（出口-进货关联视图）

```sql
CREATE OR REPLACE VIEW v_export_purchase_link AS
SELECT
    e.id                    AS export_detail_id,
    e.correlation_no,
    e.declaration_month,
    e.declaration_batch,
    e.customs_declaration_no,
    e.export_date,
    e.export_product_code,
    e.export_product_name,
    e.measurement_unit,
    e.export_quantity,
    e.fob_value_usd,
    e.contract_no,
    p.id                    AS purchase_detail_id,
    p.detail_key,
    p.source_type,
    p.inventory_allocation_id,
    p.allocation_sequence,
    p.supplier_tax_id,
    p.purchase_voucher_no,
    p.invoice_date,
    p.quantity              AS purchase_quantity,
    p.taxable_amount,
    p.refundable_tax_amount,
    p.levy_rate_percent,
    p.refund_rate_percent
FROM tax_refund_export_details e
JOIN tax_refund_purchase_details p ON p.correlation_no = e.correlation_no;
```

> `correlation_no` 可以重复（一对多），读取时按 `export_detail_id + purchase_detail_id` 确定唯一行。

#### 5.4.2 v_export_receipt_allocation（出口-回款分配视图）

```sql
CREATE OR REPLACE VIEW v_export_receipt_allocation AS
SELECT
    e.id                    AS export_detail_id,
    e.correlation_no,
    e.customs_declaration_no,
    SUBSTRING(e.customs_declaration_no, 1, 18) AS customs_18digit,
    e.fob_value_usd,
    r.id                    AS receipt_id,
    r.contract_no           AS receipt_contract_no,
    r.payment_amount_usd,
    r.foreign_exchange_received_usd,
    r.monthly_exchange_rate,
    r.actual_exchange_rate,
    r.receipt_date,
    r.bank_transaction_no
FROM tax_refund_export_details e
LEFT JOIN foreign_exchange_receipts r
    ON SUBSTRING(e.customs_declaration_no, 1, 18) = r.customs_declaration_no;
```

> 此视图先按报关单18位做连接。回款按 FOB 比例分配的计算放在文件生成 Service 中完成（涉及同一报关单下多条出口的 FOB 汇总和比例分配，不适合用视图直接 JOIN 后 SUM）。

#### 5.4.3 v_supplier_summary（供应商汇总视图）

```sql
CREATE OR REPLACE VIEW v_supplier_summary AS
SELECT
    p.supplier_tax_id,
    e.declaration_month,
    SUM(p.refundable_tax_amount)    AS total_refundable,
    COUNT(DISTINCT e.id)            AS export_count,
    COUNT(DISTINCT p.id)            AS purchase_count,
    COUNT(DISTINCT r.id)            AS matched_receipt_count
FROM tax_refund_purchase_details p
JOIN tax_refund_export_details e ON e.correlation_no = p.correlation_no
LEFT JOIN foreign_exchange_receipts r
    ON SUBSTRING(e.customs_declaration_no, 1, 18) = r.customs_declaration_no
GROUP BY p.supplier_tax_id, e.declaration_month;
```

> 先在正确的粒度上聚合（供应商+申报年月），再做 JOIN，避免一对多导致金额重复。

---

## 6. ERP RESTful API 设计

### 6.1 设计原则

- **版本化**: `/api/v1/erp/` 前缀
- **可过滤**: `?page=&page_size=&sort_by=&order=desc`
- **可追踪**: 每个响应包含 `request_id`（UUID）
- **读视图/快照**：API 查询走读取视图，不做复杂的多表 JOIN

### 6.2 统一响应格式

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "records": [...],
    "pagination": { "page": 1, "page_size": 50, "total": 230, "total_pages": 5 }
  },
  "request_id": "req_a1b2c3d4-..."
}
```

### 6.3 路由表

```
Base URL: http://{host}:8000/api/v1/erp

── 出口明细 ─────────────────────────────────────────────────
GET  /exports                         出口明细列表(分页/筛选)
GET  /exports/{correlation_no}        按关联号查单条
GET  /exports/search?q=INV15...       模糊搜索(发票号/报关单号)

── 进货明细 ─────────────────────────────────────────────────
GET  /purchases                       进货明细列表
GET  /purchases/by-export/{correlation_no}   按关联号查(一对多)
GET  /purchases/by-supplier/{tax_id}  按供货方纳税号查

── 外汇回款 ─────────────────────────────────────────────────
GET  /receipts                        回款列表
GET  /receipts/{contract_no}/{customs_no}  按组合键查
GET  /receipts/by-customs/{18digit}   按报关单18位查

── 关联视图 ─────────────────────────────────────────────────
GET  /linked/export-purchase          出口-进货关联(读 v_export_purchase_link)
GET  /linked/export-receipt           出口-回款关联(读 v_export_receipt_allocation)

── 汇总 ─────────────────────────────────────────────────────
GET  /summary/supplier-ranking        供应商退税排名
GET  /summary/tax-refund-by-month?declaration_month=202509
GET  /summary/receipt-diff            回款差额分析

── 文件生成审计 ─────────────────────────────────────────────
GET  /generations                     生成运行历史列表
GET  /generations/{generation_id}     某次生成的供应商+文件详情

── 元数据 ───────────────────────────────────────────────────
GET  /meta/health                     各表行数、最后ETL时间
GET  /meta/tables                     可用视图/表清单
```

### 6.4 鉴权说明

- Python 服务为**内部服务**，Java ERP 在调用前已完成用户认证和权限校验
- 同机部署时绑 `127.0.0.1`；跨机器时通过 Nginx 反向代理 + 内网 IP 白名单
- 跨机器建议增加服务间共享 Secret 的简单 HMAC 签名
- 调用方可传 `X-Caller: erp-system` 请求头用于日志

---

## 7. ETL 与定时任务

### 7.1 设计定位

当前项目首先是 OLTP 系统，**出口明细生成、FIFO 库存扣减、进货明细写入在一个事务中完成**，不经过夜间 ETL 二次计算。

定时任务只做两类事情：
1. **数据质量检查**（关联号一致性、报关单匹配状态等）
2. **读取视图/物化表刷新**（如果未来使用物化表替代实时视图）

### 7.2 调度配置

```python
# etl/scheduler.py
# 独立进程运行，不在 FastAPI 进程内

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

scheduler = BackgroundScheduler()

# 每日凌晨 2:07: 数据质量检查
scheduler.add_job(
    run_data_quality_check,
    trigger=CronTrigger(hour=2, minute=7),
    id='quality_check_daily',
    replace_existing=True,
    max_instances=1,
)

# 每日凌晨 3:13: 读取视图健康检查
scheduler.add_job(
    check_read_views,
    trigger=CronTrigger(hour=3, minute=13),
    id='view_check_daily',
    replace_existing=True,
    max_instances=1,
)
```

### 7.3 任务幂等性保障

```sql
-- 任务锁表，防止重复执行
CREATE TABLE IF NOT EXISTS etl_job_run (
    id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    job_name    VARCHAR(100)    NOT NULL,
    started_at  DATETIME        NOT NULL,
    completed_at DATETIME       NULL,
    status      ENUM('running','success','failed') NOT NULL,
    error_message TEXT          NULL,
    watermark   DATETIME        NULL COMMENT '增量水位',
    PRIMARY KEY (id),
    UNIQUE KEY uk_job_running (job_name, status)  -- 同一job同时只能有一条running
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

---

## 8. 模块设计

### 8.1 Repository 层设计（关键约束）

**Repository 不管理事务、不创建连接。** 连接/事务由 Service 层传入：

```python
# backend/repository/inventory_repo.py

class InventoryRepository:
    """库存数据访问 —— 接收外部传入的 cursor，不做事务控制"""

    @staticmethod
    def fetch_available(cursor, sku: str, unit: str) -> list[dict]:
        cursor.execute(
            "SELECT * FROM purchase_invoice_inventory "
            "WHERE normalized_sku = %s AND unit = %s AND available_quantity > 0 "
            "ORDER BY invoice_date, invoice_no, item_sequence FOR UPDATE",
            (sku, unit),
        )
        return cursor.fetchall()

    @staticmethod
    def deduct(cursor, inventory_id: int, quantity, amount, tax_amount) -> None:
        cursor.execute(
            "UPDATE purchase_invoice_inventory "
            "SET available_quantity = available_quantity - %s, "
            "    available_amount = available_amount - %s, "
            "    available_tax_amount = available_tax_amount - %s "
            "WHERE id = %s",
            (quantity, amount, tax_amount, inventory_id),
        )

    @staticmethod
    def insert_allocation(cursor, generation_id: str, export_id: int,
                          correlation_no: str, inventory_id: int,
                          sequence: int, quantity, amount, tax_amount) -> int:
        cursor.execute(
            "INSERT INTO purchase_inventory_allocations "
            "(generation_id, export_detail_id, correlation_no, inventory_id, "
            "allocation_sequence, allocated_quantity, allocated_amount, allocated_tax_amount) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (generation_id, export_id, correlation_no, inventory_id,
             sequence, quantity, amount, tax_amount),
        )
        return cursor.lastrowid
```

Service 层统一控制事务：

```python
# backend/services/customs_export_service.py (关键事务边界)

def convert_customs_declaration_to_export_details(...) -> dict:
    with db_connection() as connection:        # Service 管理连接
        try:
            with connection.cursor() as cursor:
                # 1. 读取报关商品 + 生成出口明细
                # 2. FOR UPDATE 锁定库存
                # 3. FIFO 扣减库存
                # 4. 写入 purchase_inventory_allocations
                # 5. 写入 tax_refund_purchase_details
                # → 以上全部在同一个事务中
            connection.commit()
        except Exception:
            connection.rollback()
            raise
```

### 8.2 导出生成时的读取模型

`export_service.py` 不直接 JOIN 业务表，而是：

```python
def generate_final_package() -> dict:
    generation_id = str(uuid4())
    
    with db_connection() as conn:
        with conn.cursor() as cursor:
            # 读出口-进货链接视图（已包含一对多拆分）
            cursor.execute("SELECT * FROM v_export_purchase_link ORDER BY correlation_no")
            linked = cursor.fetchall()
            
            # 读回款
            cursor.execute("SELECT * FROM foreign_exchange_receipts ORDER BY id")
            receipts = cursor.fetchall()
    
    # 在 Python 中完成：
    # - 报关单18位→回款匹配
    # - FOB 比例分配
    # - 供应商排名 + 批次号生成（跳过002仅当 month='202512'）
    # - 写入 export_generation_runs / suppliers / files
    
    return {"generation_id": generation_id, ...}
```

### 8.3 供应商批次号生成规则

```python
def generated_batch_code(position: int, declaration_month: str) -> str:
    """供应商排名 → 批次号
    
    规则: 编号 001, 003, 004... 仅当 month=='202512' 时跳过 002。
    其他申报年月按正常连续编号: 001, 002, 003...
    """
    if declaration_month == "202512" and position >= 2:
        return f"{position + 1:03d}"  # 跳过002
    return f"{position:03d}"
```

---

## 9. 开发路线图

### 第一期：结构重组（预计 1-2 天）

**不改功能，只搬家。**

| # | 任务 |
|---|------|
| 1.1 | 创建 `api/` `services/` `repository/` `utils/parsers/` `cli/` `etl/` 目录 |
| 1.2 | `main.py` 中的端点拆分到 `api/upload.py` `api/customs.py` `api/export.py` |
| 1.3 | `importer.py` 拆分到 `services/import_service.py` + 各 `repository/` |
| 1.4 | `exporter.py` 迁入 `services/export_service.py` |
| 1.5 | parser 文件迁入 `utils/parsers/` |
| 1.6 | `cli.py` 重构为 `cli/` 模块，补充 `import_customs` 等缺失命令 |
| 1.7 | 回归测试：所有上传/生成功能一致 |

### 第二期：ERP 查询 API（预计 1-2 天）

| # | 任务 |
|---|------|
| 2.1 | 创建读取视图 `v_export_purchase_link` `v_export_receipt_allocation` `v_supplier_summary` |
| 2.2 | 实现 `api/erp_api.py` 全部端点（读视图） |
| 2.3 | 实现 `services/query_service.py` |
| 2.4 | 实现 `schemas/response.py` 统一响应格式 |
| 2.5 | 实现 `middleware/request_log.py` 请求日志 |

### 第三期：生成审计表（预计 1 天）

| # | 任务 |
|---|------|
| 3.1 | 创建 `export_generation_runs` `export_generation_suppliers` `export_generation_files` |
| 3.2 | 修改 `export_service.py`：生成时写入审计记录 |
| 3.3 | 补充 ERP API：`GET /generations` `GET /generations/{id}` |

### 第四期：定时任务（预计 0.5 天）

| # | 任务 |
|---|------|
| 4.1 | 实现 `etl/scheduler.py`（APScheduler 独立进程） |
| 4.2 | 实现数据质量检查任务 |
| 4.3 | 创建 `etl_job_run` 任务锁表 |
| 4.4 | 添加 `cli/etl_commands.py` |

### 第五期：增强（按需）

| 增强项 | 说明 |
|------|------|
| DBUtils 连接池 | 当前 PyMySQL 直连，连接池可提升并发稳定性 |
| 异步导入任务 | `POST /imports` + `GET /imports/{job_id}` 用于 OCR/批量PDF |
| 数据质量看板 | 前端监控数据质量标记 |
| 容器化 | docker-compose 一键部署 |
| 物化表 | 若视图查询变慢，改为定时刷新的物化表 |

---

## 10. 部署与运维

### 10.1 环境变量

```ini
# 数据库
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_password
MYSQL_DATABASE=Date-Project

# 文件路径
TEMPLATE_DIR=D:\JMH\出口业务收汇情况表\外汇退税\数据源\模版
EXPORT_OUTPUT_DIR=D:\JMH\外汇退税\Date-Project\exports

# 业务参数
PAYER_NAME=Hong Kong Cammy Yeson Limited

# 服务绑定
SERVER_HOST=127.0.0.1
SERVER_PORT=8000

# ETL
ETL_ENABLED=true
```

### 10.2 首次部署

```bash
cd D:\JMH\外汇退税\Date-Project
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env   # 编辑密码

python -m cli.main init-db
# 按顺序导入数据:
# 1. 报关资料 + PDF  2. 出口日期  3. 进项发票PDF
# 4. 报关单→出口明细  5. 出口/进货/回款Excel(可选)
# 6. 生成最终文件

uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

### 10.3 运维检查

| 检查项 | 方式 |
|------|------|
| API 健康 | `GET /api/health` |
| 数据库状态 | `python -m cli.main show-status` |
| 库存可用量 | `SELECT normalized_sku, unit, SUM(available_quantity) FROM purchase_invoice_inventory GROUP BY 1,2` |
| 未匹配回款 | 查 `v_export_receipt_allocation` 中 `receipt_id IS NULL` 的行 |
| 生成历史 | `GET /api/v1/erp/generations` |
| ETL 任务状态 | `python -m cli.main list-jobs` |

---

> **文档维护**: 数据库表结构或业务流程变更后请同步更新本文档。
