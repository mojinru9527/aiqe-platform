---
title: "架构决策记录 (ADR) — 索引"
owner: "tech-lead"
last_reviewed: "2026-07-30"
status: "active"
expires: "2027-06-26"
tags: ["adr", "architecture", "decisions", "index"]
related: ["template.md", "0001-use-python-fastapi-monostack.md", "../document-standards.md"]
---

# Architecture Decision Records (ADR)

> 架构决策记录——记录重要的架构决策及其背景、后果和弃选方案。
> 格式遵循 [Michael Nygard 的 ADR 模式](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions)。

## 决策索引

| ADR | 标题 | 状态 | 日期 |
|-----|------|------|------|
| [0001](0001-use-python-fastapi-monostack.md) | 采用 Python FastAPI 纯单栈 | ✅ 已采纳 | 2025-12 |
| [0002](0002-sqlite-with-postgresql-upgrade-path.md) | SQLite 优先，保留 PostgreSQL 升级路径 | ✅ 已采纳 | 2025-12 |
| [0003](0003-frontend-backend-physical-separation.md) | 前后端物理隔离架构 | ✅ 已采纳 | 2025-12 |
| [0004](0004-jwt-bcrypt-rbac-auth.md) | JWT + BCrypt + RBAC 认证授权方案 | ✅ 已采纳 | 2025-12 |
| [0005](0005-zustand-over-redux.md) | Zustand 替代 Redux 作为前端状态管理 | ✅ 已采纳 | 2026-01 |
| [0006](0006-shadcn-ui-over-antd.md) | shadcn/ui 替代 Ant Design 作为 v2 前端 UI 库 | ✅ 已采纳 | 2026-01 |
| [0007](0007-deepseek-llm-test-case-generation.md) | DeepSeek LLM 驱动 AI 测试用例生成 | ✅ 已采纳 | 2026-03 |
| [0008](0008-jenkins-github-actions-dual-cicd.md) | Jenkins + GitHub Actions 双通道 CI/CD | ✅ 已采纳 | 2026-01 |
| [0013](0013-llm-wiki-structured-knowledge-diff.md) | 自建 LLM-Wiki 结构化知识层与 RAG/Wiki 差异对比 | ✅ 已采纳 | 2026-07 |
| [0015](0015-operations-release-control-plane.md) | 采用统一运维发布控制面交付测试平台 | ✅ 已采纳 | 2026-07 |
| [0016](0016-three-repository-separation.md) | 测试平台三仓分离（前端 / 后端 / 运维平台） | ✅ 已采纳 | 2026-08 |
| [0017](0017-test5-runner-network-isolation.md) | Test5 验收执行器网络隔离（WSL/容器） | ✅ 已采纳 | 2026-08 |
| [0018](0018-dsh-harness-integration.md) | 接入 DeepSeek Harness（dsh）执行型智能体能力 | ❌ 已被平台简化批次取代（2026-10-07） | 2026-08 |
| [0019](0019-task-queue-and-soft-delete-conventions.md) | 认领式任务队列统一与删除语义唯一约定 | ✅ 已采纳 | 2026-08 |
| [0020](0020-os-level-sandbox-deployment-assessment.md) | OS 级沙箱（seccomp/nsjail）部署层评估结论 | ✅ 已采纳 | 2026-08 |
| [0021](0021-aitde-v3-1-unified-execution.md) | AITDE V3.1 统一执行 + Proof Replay（确定性结论、无 AI 裁决） | ❌ 已被平台简化批次取代（2026-10-07） | 2026-08 |
| [0026](0026-production-execution-resource-ownership.md) | 生产执行资源归属、持久队列与完整版本回滚 | ✅ 已采纳（生产待验收） | 2026-09 |
| [0027](0027-ai-local-first-gateway.md) | 本地优先 AI Gateway 与精确响应缓存 | ✅ 已采纳（Phase 1） | 2026-09 |
| [0028](0028-local-ai-runtime-shadow-mode.md) | 独立本地 AI Runtime 与 Shadow Mode | ✅ 已采纳（Phase 2） | 2026-09 |
| [0029](0029-local-first-routing-fallback.md) | 本地优先路由与云端失败兜底 | ✅ 已采纳（Phase 3） | 2026-09 |
| [0030](0030-image-split-build-cache.md) | AI 镜像拆分与 BuildKit 缓存 | ✅ 已采纳（Phase 4） | 2026-09 |
| [0031](0031-ai-rag-python-dependency-layers.md) | AI/RAG Python 依赖分层 | ❌ 已被平台简化批次取代（2026-10-07） | 2026-09 |
| [0032](0032-aiqe-v16-product-tc-baseline-mapping.md) | AIQE V1.6 产品 TC 基线与编号映射（V1.6.2 整改） | 🟡 提议中（批准人待定） | 2026-11 |
| [0033](0033-qa-agent-client-evidence.md) | 按业务对象和必需端核验体育项目任务 | 🟡 提议中 | 2026-12 |
| [0034](0034-reviewed-business-evidence.md) | 用经评审的业务关系驱动自然语言验收 | 🟡 提议中 | 2026-12 |

> **平台简化批次（2026-10-07）取代的 ADR**：除上表标注的 0018 / 0021 / 0031 外，未列入本索引的
> [0009](0009-knowledge-center-agent-continuous-learning.md)（知识中心与 Agent 持续学习）与
> [0022](0022-ai-chain-reality-gate.md)（AI 全链路 Reality Gate）同样被本次批次取代。
> 取代原因是相关能力被整体删除（代码 + 数据库表），不是被后续 ADR 替代；
> 删除清单见 [平台全面简化设计](../platform-refactor/11-platform-simplification-design.md)。

## ADR 状态

| 状态 | 含义 |
|------|------|
| ✅ 已采纳 (Accepted) | 已实施且当前仍在使用 |
| 🟡 提议中 (Proposed) | 提出但尚未决策 |
| ❌ 已废弃 (Superseded) | 被后续 ADR 替代（需标注替代者） |
| 📦 已弃用 (Deprecated) | 不再适用但未正式替代 |

## 新建 ADR

1. 复制 [template.md](template.md)
2. 命名为 `NNNN-{slug}.md`（NNNN 为连续编号）
3. 填写各章节
4. 在本 README 的索引表中新增一行
5. 提交 PR

**何时需要 ADR**：
- 选择一项新技术/框架/工具（有多个备选方案时）
- 做出影响多个模块的架构变更
- 放弃一项已采用的模式或技术
- 设定项目级的编码/设计约束

**何时不需要 ADR**：
- 单一模块内部的实现细节
- 可轻易回退的决策
- 团队已有共识的常规选择
