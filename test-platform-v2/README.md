---
title: "CamelTv 测试平台 v2（前后端分离重构）"
owner: "qa-team"
last_reviewed: "2026-08-09"
status: "active"
expires: "2026-12-26"
tags: ["test-platform", "v2", "fullstack", "fastapi", "react"]
related: ["test-platform-v2/backend/README.md", "test-platform-v2/frontend/README.md", "test-platform-v2/docs/CamelTv测试平台-完整PRD.md"]
---

# CamelTv 测试平台 v2（前后端分离重构）

> 按《测试平台-前后端分离重构方案 v2.1》搭建的全新项目；重构前的 v1（`../test-platform/`）已于 Batch 100 退役移除。

## 架构

```
test-platform-v2/
├── backend/     # FastAPI + SQLAlchemy + SQLite
├── frontend/    # React 19 + shadcn/ui (Radix + Tailwind) + Vite
└── deploy/      # docker-compose 一键部署
```

## 功能清单与成熟度

> 成熟度只描述当前证据，不等同于发布准入：✅ 为本地/生产受控链路已验证；🟡 为真实实现但验收不完整；⛔ 为缺外部条件或明确延期。Batch 127 已完成生产只读全路由走查与本地真实后端矩阵；外部设备、Test5、蓝湖凭据仍按各自条件管理。

| 模块 | 路由 | 成熟度 | 当前事实 |
|------|------|--------|----------|
| 登录、项目、系统管理 | `/login` `/register` `/change-password` `/my-projects` `/system` | 🟡 | Cookie 主会话、首次强制改密、项目上下文和 RBAC 已实现；高风险系统写操作仍以自动化权限矩阵为准（组织概念已删除，项目成员直管） |
| 工作台、用例、缺陷、定时 | `/workbench` `/testcase` `/defect` `/schedule` | 🟡 | 本地真实 CRUD/状态流/审计主链及生产只读路由矩阵已验证；外部回写与破坏性流程不在生产只读验收范围 |
| 需求、脑图、知识中心 | `/requirement` `/mindmap` `/knowledge` | 🟡 | 本地持久化链和动态详情存在；需求→AI 生成用例走平台直连 LLM，未配置有效 Key 时必须 fail closed |
| 版本验收任务与发布包 | `/version-tasks` `/release-bundles` | 🟡 | 版本唯一事实源（Batch 216/269/270）；执行走 ExecutionJob 协议 + cameltv-node 本地节点 |
| API 测试 | `/apitest` | 🟡 | OpenAPI/Swagger 预览与导入、httpx 真实执行、任务和快照、智能生成用例/泛化已实现；五入口一致性、生产保护、当前 Test5 六服务契约与业务回归仍待验收 |
| UI 自动化 | `/uitest` | 🟡 | 本地 Runner 可启动真实 Playwright 并持久化结果/产物；这不等于 `tests/automation/ui/` 的体育 Test5/生产业务 E2E 已通过 |
| 环境、AI 配置、蓝湖证据 | `/environment` `/ai-config` `/lanhu-evidence` | 🟡 / ⛔ | 环境变量链与项目级 AI 提供方池可用；蓝湖真实采集/OCR 取决于 Provider、登录态与外部页面授权 |
| 运维发布控制 | **独立控制台**（无平台路由） | 🟡 / ⛔ | 发布事实与状态机在 `deploy/release-console/`（自带只读页面）；平台前端从未实现 `/operations-release` 路由（原文档条目为陈旧描述，平台简化批次已更正） |

> (平台简化批次 2026-10-07) AITDE 智能测试任务、DSH 任务、报告中心、测试数据集、通知、集成、组织管理、主题实验室、音视频专项、性能监控、Playground 与知识图谱/AI 审核台已整体删除（代码 + 库表）；**测试计划仅保留只读 API 与历史表**（工作台/缺陷统计底座，写入口已删除）。评估与删除清单见
> [../work-logs/platform-simplification-production-eval-20261007.md](../work-logs/platform-simplification-production-eval-20261007.md)、
> [../docs/platform-refactor/11-platform-simplification-design.md](../docs/platform-refactor/11-platform-simplification-design.md)。

## 技术栈

| 层 | 技术 |
|----|------|
| 后端框架 | FastAPI 0.140.13（`requirements.lock`；声明下限 `>=0.110`） |
| ORM | SQLAlchemy 2.0.51（`requirements.lock`） |
| 数据库 | SQLite (WAL, 可升 PostgreSQL) |
| 鉴权 | BCrypt + JWT；httpOnly Cookie 主会话，Bearer 兼容回退 |
| 调度 | APScheduler |
| 前端框架 | React 19.2.8 + React Router 8.3.0 + TypeScript 5.6 |
| UI | shadcn/ui (Radix UI + Tailwind CSS) |
| 构建 | Vite 7.3.6 |
| 部署 | Docker + Nginx |

## 快速启动（本地开发）

### 固定环境入口

测试平台自身只采用两套独立实例，不在页面内热切数据库。浏览器地址即环境，
每个实例只连接自己的数据库：

| 环境 | 固定入口 | 数据库 | 启动方式 |
|------|----------|--------|----------|
| local | `http://localhost:5173` | 独立 SQLite `platform-local.db` | `scripts/start-platform-environment.ps1` |
| production | `https://platform.example.com` | 生产 PostgreSQL（`docker compose` 卷 `pg-data`） | 腾讯云广州轻量单机 Docker Compose（Caddy→Nginx→FastAPI→PostgreSQL）；2026-08-22 起替代旧 Vercel+Railway+Supabase；生产验收默认只读 |

> 2026-08-22 生产已迁移至国内（腾讯云广州，域名 `platform.example.com`，ICP 粤ICP备2026121122号-1）；
> 旧 Vercel/Railway/Supabase 已下线，迁移与运维手册见 `docs/ops/tencent-cloud-migration.md`。

local 与 production 保持实例、数据库和凭据隔离。页面 `/environment` 只管理被测系统目标，
不得用它切换测试平台自身的数据源。生产写操作、发布和迁移仍需各自的审批与发布门禁；
“已部署”不等于“任意功能已获生产写入授权”。

```powershell
# 首次运行：安全生成受 Git 忽略的 local.env 和固定本地凭据
pwsh scripts/start-platform-environment.ps1 `
  -Target local -Action start -InitializeLocal

# 后续运行
pwsh scripts/start-platform-environment.ps1 -Target local -Action start
```

> 页面 `/environment` 管理的是**被测系统**的 dev/test/staging/prod 地址和
> 变量，不会也不应切换测试平台自身的数据库。

### 后端
```bash
cd backend
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.lock
uvicorn app.main:app --reload --port 8000
```

### 前端（另开终端）
```bash
cd frontend
npm ci
npm run dev
```

浏览器打开 http://localhost:5173，使用管理员分配的账号登录。平台不预填或公开通用默认密码。


## 生产部署边界

当前生产前端与后端已独立部署。生产发布、数据库迁移、备份和回滚必须通过仓库发布流程与审批窗口，
不得把本地 `start-platform-environment.ps1` 当作生产发布入口。部署与发布火车说明见
[deploy/README.md](deploy/README.md) 和 [release-cadence.md](../docs/agent-team/release-cadence.md)。

## CI/CD（Jenkins 自动化构建）

### 一键启动 Jenkins

```bash
cd ..\deploy\jenkins
docker compose up -d
```

首次启动约 3~5 分钟（拉取镜像 + 构建 + 自动配置）。

### 访问

```
浏览器打开 http://localhost:8080
用户名和密码由 `deploy/jenkins/.env` 注入，不保存在仓库中。
```

Jenkins 已通过 CasC 自动完成安全配置——跳过安装向导和插件安装。

首次登录后创建一个 **Pipeline Job**：`New Item` → `Pipeline` → SCM 选 Git，URL 填 `file:///workspace`，Script Path 填 `Jenkinsfile`。

Pipeline 流程：Checkout → Backend Lint → Backend Test(pytest) → Frontend TypeCheck → Frontend Test+Build → Docker Build → Deploy → Smoke Test → Quality Gate

详见 [deploy/jenkins/README.md](../deploy/jenkins/README.md)

## 使用与接入指南

新项目接入流程：[docs/onboarding.md](docs/onboarding.md)

完整用户与管理员手册：[docs/测试平台使用手册.md](docs/测试平台使用手册.md)

## API 文档

后端由 FastAPI 运行时生成 OpenAPI：`/openapi.json`、`/docs`（Swagger UI）和 `/redoc`。业务路由统一位于 `/api/v1`，健康检查位于 `/health`。生产前端 Nginx 已显式代理这些固定路径，不能再由 SPA fallback 返回 `200 text/html`。前端类型需在后端契约可访问时显式运行 `npm run gen:api` 生成，仓库中的生成文件不能替代运行时契约核对。

API 测试资产导入支持 OpenAPI 3.x 与 Swagger 2.0 的 JSON/YAML 文本或 URL，并提供预览/确认流程；Knife4j/Swagger 文档 URL 作为来源类型记录。该导入能力只证明契约解析与资产入库，不代表当前 Test5 六服务或生产接口已经执行通过。

## UI 自动化证据边界

- `backend/tests/playwright/specs/` 是测试平台 UI Runner 的本地 smoke 资产，验证 Runner、浏览器、状态和产物闭环。
- `tests/automation/ui/` 是体育用户端/运营后台业务 E2E 资产，必须在获授权的 Test5/生产只读目标上以当前契约、账号和稳定数据单独执行。
- 脚本可收集、本地 Runner 绿色、历史截图或历史接口数量，均不能换算成体育业务 E2E 通过。

## 运维发布项目边界

`deploy/release-console/` 是发布事实、状态机与执行器的实现，并自带只读控制台页面；
**测试平台前端不提供 `/operations-release` 路由**（从未实现，平台简化批次更正了原描述）。
发布控制台不会执行未经审批的发布、审批或回滚；未配置 release-control store 时返回受控 503，
并在 UI 说明配置条件，不得用空列表或模拟记录伪装为发布控制已启用。

## 凭据管理

部署人员通过未跟踪的 `.env` 设置首批账号密码；普通用户由管理员在“系统管理”中创建。真实密码、Token、API Key、Webhook 和 VPN 文件不得提交到 Git。

