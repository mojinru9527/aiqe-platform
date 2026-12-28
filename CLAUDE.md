---
title: "CamelTv 测试自动化平台 — AI 编码助手入口"
owner: "qa-team"
last_reviewed: "2026-06-26"
status: "active"
expires: "2026-12-26"
tags: ["project-overview", "ai-entry", "architecture"]
related: ["test-platform-v2/CLAUDE.md", "docs/adr/README.md", "COMMANDS.md"]
---

# CamelTv 测试自动化平台

> AI 编码助手入口文件。本文件为仓库级 system prompt，为 AI 提供项目全景、架构原则和导航索引。

## 项目定位

为 **CamelTv 体育平台**（用户端 + 运营后台）提供全链路测试能力的一体化测试平台。覆盖：
- **管理闭环**：需求 → AI 生成用例 → 用例库 → 执行 → 缺陷；版本验收任务（VersionTask）为版本唯一事实源
- **专项测试**：API 测试、UI 自动化、环境管理、项目知识库（含蓝湖证据包）
- **CI/CD 集成**：Jenkins Pipeline + GitHub Actions 双通道

> 平台简化批次（2026-10-07）：AITDE 智能测试任务、DSH 测试 Agent、报告中心、测试数据集、通知、集成、组织管理、主题实验室、音视频专项、知识图谱/AI 审核台等已整体删除（代码 + 库表）。详见 [docs/platform-refactor/11-platform-simplification-design.md](docs/platform-refactor/11-platform-simplification-design.md) 与 [work-logs/platform-simplification-production-eval-20261007.md](work-logs/platform-simplification-production-eval-20261007.md)。

## 仓库地图

| 路径 | 模块 | 技术栈 | 状态 | 说明 |
|------|------|--------|------|------|
| [test-platform-v2/](test-platform-v2/CLAUDE.md) | 测试平台 v2 主力 | FastAPI + React 19 | **活跃开发** | 前后端分离，RBAC，需求 AI 生成用例 |
| ~~test-platform/~~ | 测试平台 v1 旧版 | FastAPI + React 18 | ✅ 已退役（Batch 100） | 整体移除；API 回归资产迁移至 tests/api-testing/ |
| [lanhu-mcp/](lanhu-mcp/CLAUDE.md) | 蓝湖 MCP 服务 | FastMCP + Playwright | 稳定 | 桥接蓝湖原型与 AI 编码助手 |
| ~~knowledge-mcp/~~ | 知识中心 MCP 服务 | FastMCP + httpx | ✅ 已删除（平台简化批次） | 随 DSH 测试 Agent 一并移除；如需恢复从 git 历史取回 |
| [tests/](tests/CLAUDE.md) | 测试资产 | Markdown + Playwright | 持续积累 | 功能用例 + API 测试 + 自动化 |
| [deploy/](deploy/CLAUDE.md) | CI/CD 部署 | Jenkins + Docker + GitHub Actions | 稳定 | 11 阶段 Pipeline |

## 架构原则

1. **前后端物理隔离**：v2 的 `backend/` 和 `frontend/` 独立部署、独立 CI/CD，仅通过 REST API 通信
2. **SQLite 优先，可升级 PostgreSQL**：开发/测试环境用 SQLite WAL，通过 Alembic 迁移支持升级
3. **纯 Python 单栈**：后端全栈采用 Python FastAPI，放弃 Java/PHP 多栈方案
4. **测试金字塔**：P0（核心必测）→ P3（次要），自动化优先覆盖 P0/P1
5. **AI 原生**：DeepSeek LLM 驱动用例生成，蓝湖 MCP 驱动需求分析
6. **执行资源归属**：可选 API/runner 拆分由 runner 持有重任务、消费者与调度；API 先持久化异步任务，重任务共享宿主预算。生产启用前验证容量和完整回滚，见 [ADR-0026](docs/adr/0026-production-execution-resource-ownership.md)。

## 关键约定

- 体育专项 Agent：`docs/sports-qa/README.md`；`SPORTS_QA_PROJECT_IDS` 默认空值。新功能以 `/sports-qa` 和 `source_type=sports_qa` 隔离；禁止将只读本地演示宣传为体育真实环境或App验收。
- 体育设计候选：`docs/sports-qa/候选落库与内容审核说明.md`；候选及内容审核独立持久化，不能替代套件批准或派发。模型必须使用当前项目配置，原建议、资料指纹和审核历史保留。
- 体育候选执行关联：`docs/sports-qa/候选执行关联与结果追溯说明.md`；人工映射现有套件与版本任务，启动复核冻结指纹和独立批准；历史运行不回填，候选覆盖与整套结论分列。

- **版本号**：引用蓝湖「更新日志」页产品手写版本号（用户端 14.1.0 / 运营后台 8.2.0），非系统版本号
- **用例规范**：所有功能用例和接口用例必须遵循 [tests/test-case-standards/](tests/test-case-standards/) 下的标准
- **命名规范**：测试用例 `TC-{模块}-{编号}.md`，需求文档 `{系统}-{版本}-需求规格说明书.md`
- **Git 规范**：唯一主干 `main`；功能分支 `feature/xxx`、修复分支 `fix/xxx`，必须使用独立 worktree 和 PR，禁止直接 push 主干
- **任务完成**：每次任务完成后需明确回复"该任务已完成"

## 环境速览

| 环境 | 用途 | 部署方式 |
|------|------|---------|
| localhost | 本地开发 | `uvicorn` + `npm run dev` |
| test | 测试环境 | 本地/测试实例 Docker Compose（staging 替代，见 docs/agent-team/staging-environment.md） |
| staging | 预发布 | 未单独启用（以 test/生产同构实例承担） |
| prod | 生产环境 | 腾讯云广州单机（`https://platform.example.com`，Caddy→Nginx→FastAPI→PostgreSQL；ICP 粤ICP备2026121122号-1；旧 Vercel/Railway/Supabase 已于 2026-08-22 下线） |

## 常用命令入口

- 命令速查：[COMMANDS.md](COMMANDS.md)
- v1 CLI: `tp --help`
- v2 后端: `uvicorn app.main:app --reload --port 8000`
- v2 前端: `npm run dev`（端口 5173）
- 蓝湖 MCP: `python lanhu_mcp_server.py`（端口 8000）
- Jenkins 本地: `cd deploy/jenkins && docker compose up -d`（端口 8080）

## 文档索引

| 文档 | 路径 | 说明 |
|------|------|------|
| 体育多端核验 | [跨端业务核验](docs/sports-qa/跨端业务核验.md) | 项目包提供站点到 node 的映射，后台选中集合与球类确定预期，各端分别取证 |
| 建设方案 | [CamelTv-测试自动化平台-建设方案.md](CamelTv-测试自动化平台-建设方案.md) | 顶层架构方案 |
| 重构方案 | [测试平台-前后端分离重构方案.md](测试平台-前后端分离重构方案.md) | v1→v2 重构设计 |
| v2 PRD | [test-platform-v2/docs/CamelTv测试平台-完整PRD.md](test-platform-v2/docs/CamelTv测试平台-完整PRD.md) | v2 完整产品需求 |
| v2 接入指南 | [test-platform-v2/docs/onboarding.md](test-platform-v2/docs/onboarding.md) | 新项目接入流程 |
| v2 改进 Backlog | [test-platform-v2/docs/改进任务backlog.md](test-platform-v2/docs/改进任务backlog.md) | 待领任务清单 |
| ADR | [docs/adr/](docs/adr/) | 架构决策记录 |
| 业务知识与验收 | [操作手册](docs/aiqe/business-knowledge.md) · [验收记录](docs/aiqe/business-knowledge-acceptance.md) | 从契约接入、关系审批到证据重算和规则迭代 |
| 命令速查 | [COMMANDS.md](COMMANDS.md) | 所有服务的命令速查 |

## AI 协作指引

- 本文件为 AI 第一入口。各子项目 CLAUDE.md 包含模块级约定和细节。Agent 工作流规范见 [AGENTS.md](AGENTS.md)
- 仓库内 `AGENTS.md`、`docs/adr/`、`work-logs/` 是 Claude Code、ChatGPT/Codex 和 Agent Team 的共同事实源；路径绑定的个人 Memory 只能作为辅助，不能替代仓库交付物
- 蓝湖原型内容通过 lanhu-mcp 工具获取，不要在 CLAUDE.md 中硬编码原型内容
- 做架构级决策时，先查阅 [docs/adr/](docs/adr/)，并在 PR 中考虑是否需新增 ADR
