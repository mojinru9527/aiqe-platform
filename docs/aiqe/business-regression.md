---
title: "AIQE 业务知识回归与主干对照"
owner: "qa-team"
last_reviewed: "2026-12-28"
status: "active"
tags: ["qa-agent", "regression", "baseline"]
related: ["business-knowledge-acceptance.md", "business-knowledge.md"]
---

# AIQE 业务知识回归与主干对照

[五阶段验收](business-knowledge-acceptance.md)以主干 `2c3d6a0` 为基线。用同一 Python 3.12 环境、独立工作树和相同的测试参数运行。每个用例的比较键是 JUnit 里的类名和含参数的测试名，收集失败也计入集合。运行器的退出状态、每项状态和缺少用例分别核查。

## 逐项变动

| 主干状态 | 功能分支状态 | 用例数 |
|---|---|---:|
| 通过 | 通过 | 4796 |
| 失败 | 通过 | 25 |
| 不存在 | 通过 | 179 |
| 失败 | 失败 | 17 |
| 报错 | 报错 | 32 |
| 跳过 | 跳过 | 3 |

主干共有 4873 项，分支共有 5052 项。原用例未删除，没有原本通过的用例转为失败、报错或跳过。跳过的 3 项需要显式指定 PostgreSQL 测试实例，已单独运行通过。下表只统计两边共有的失败和报错。缺文件会导致部分测试无法收集，完整收集命令的通过数只覆盖能够运行的用例。

| 数量 | 范围 | 复现时缺失的输入 |
|---:|---|---|
| 2 | 收集失败 | 旧版 Test5 端到端脚本和体育用例导入模块 |
| 30 | 测试准备失败 | 第 182 批次的领域命名回填脚本 |
| 6 | 本地运行器 | 旧版心跳及定位脚本 |
| 8 | 历史验收 | v1.6 追踪矩阵所引用的脚本、v1.6.2 生产分阶段证据和产品验收、只读数据库角色凭据说明及审计索引 |
| 1 | 部署契约 | 第 56 批次验收启动脚本 |
| 2 | 交互用例知识 | 旧版历史缺陷模式库 |

上述输入在两次检出中均未提供。本次未补写历史生产签收或使用新沙箱数据覆盖旧证明。持续集成使用指定测试文件，不能用其结果替代完整收集。

## 依赖与本地综合检查

`python -m pip_audit -r requirements.txt` 在两次检出中均退出 1，报告 Pillow 13.0.0 的 [CVE-2026-137940](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)。两边的后端依赖清单字节相同，SHA-256 为 `dbe652af0b4906919960864ca9201cc31154c77294663c17958dd88290b02117`。应用目录未找到直接引用 `ImageMath` 的 Python 文件。此次未修改依赖、忽略条目或审计脚本。生产推广前需确认上游修复版本可用，升级并重跑依赖和图像处理回归。

本地 `dev-gate.ps1` 仍返回 1。变更不增加 Ruff 和 mypy 的既有诊断。前端依赖基线检查及高危生产依赖检查通过。详细操作及范围见[验收记录](business-knowledge-acceptance.md)。

## 后端完整失败集合

### 两边共有

- ERROR `tests.test_aiqe_test5_e2e_runner`
- ERROR `tests.test_import_sports_cases`
- FAILURE `tests.test_aiqe_local_runner_heartbeat::test_heartbeat_missing_manifest_is_non_fatal`
- FAILURE `tests.test_aiqe_local_runner_heartbeat::test_heartbeat_success_returns_data`
- FAILURE `tests.test_aiqe_local_runner_heartbeat::test_heartbeat_unauthorized_is_non_fatal`
- FAILURE `tests.test_aiqe_local_runner_resolver::test_local_runner_declares_api_kind`
- FAILURE `tests.test_aiqe_local_runner_resolver::test_resolve_missing_secret_raises_without_echoing_value`
- FAILURE `tests.test_aiqe_local_runner_resolver::test_resolve_node_outputs_secret_fixture_env`
- FAILURE `tests.test_aiqe_release_audit::test_repo_release_audit_is_clean`
- FAILURE `tests.test_aiqe_v162_product_status::test_f10_repo_gate_f_passes_with_bound_signoff`
- FAILURE `tests.test_aiqe_v162_product_status::test_f10_repo_production_evidence_has_real_stages`
- FAILURE `tests.test_aiqe_v162_product_tc::test_committed_product_results_pass_verification_but_not_require_pass`
- FAILURE `tests.test_aiqe_v16_004_pg_readonly::test_committed_evidence_is_honest`
- FAILURE `tests.test_aiqe_v16_004_pg_readonly::test_committed_pass_evidence_declares_scope_and_version`
- FAILURE `tests.test_aiqe_v16_025_audit_closure::test_ledger_covers_required_audit_items`
- FAILURE `tests.test_aiqe_v16_025_audit_closure::test_report_is_fresh_and_check_passes`
- ERROR `tests.test_backfill_domain_naming_b182::test_apply_is_idempotent`
- ERROR `tests.test_backfill_domain_naming_b182::test_apply_no_changes_short_circuit`
- ERROR `tests.test_backfill_domain_naming_b182::test_apply_writes_and_keeps_soft_deleted`
- ERROR `tests.test_backfill_domain_naming_b182::test_collect_changed_empty_db`
- ERROR `tests.test_backfill_domain_naming_b182::test_collect_changed_ignores_soft_deleted`
- ERROR `tests.test_backfill_domain_naming_b182::test_collect_changed_mapping_and_counts`
- ERROR `tests.test_backfill_domain_naming_b182::test_load_database_url_env_priority`
- ERROR `tests.test_backfill_domain_naming_b182::test_load_database_url_from_env_file`
- ERROR `tests.test_backfill_domain_naming_b182::test_load_database_url_in_memory_not_resolved`
- ERROR `tests.test_backfill_domain_naming_b182::test_load_database_url_missing_raises`
- ERROR `tests.test_backfill_domain_naming_b182::test_load_database_url_windows_abs_not_resolved`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_idempotent`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[   -   ]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[   UGC  -用户端/UGC]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[ 用户端/首页 -用户端/首页]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[-]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[UGC-用户端/UGC]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[UGC内容管理-用户端/UGC内容管理]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[WEB-第三方社媒引导移除-用户端/WEB-第三方社媒引导移除]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[体育-运营后台-体育-运营后台]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[体育-运营后台-功能-体育-运营后台-功能]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[体育数据-篮球-用户端/体育数据-篮球]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[广告-用户端/广告]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[接口测试-接口测试]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[接口测试/登录-接口测试/登录]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[用户端-用户端]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[用户端/首页-用户端/首页]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[运营后台-热门比赛配置-运营后台-热门比赛配置]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[运营后台-运营后台]`
- ERROR `tests.test_backfill_domain_naming_b182::test_normalize_domain_rules[首页-用户端/首页]`
- FAILURE `tests.test_deploy_compose_contract::test_acceptance_launcher_binds_evidence_to_owned_clean_processes`
- FAILURE `tests.test_interaction_skill_context::test_bug_pattern_library_matches_schema_and_policy`
- FAILURE `tests.test_interaction_skill_context::test_repo_interaction_assets_exist[.claude/skills/interaction-case-augmenter/references/historical-bug-pattern-library.json]`

### 仅基线

- FAILURE `tests.e2e.aiqe.test_v16_017_platform_chain::test_tc_010_agent_task_platform_chain`
- FAILURE `tests.test_aiqe_v16_024_image_evidence::test_git_head_is_full_sha`
- FAILURE `tests.test_aiqe_v16_025_traceability_gate::test_accepts_matching_migration_head`
- FAILURE `tests.test_aiqe_v16_025_traceability_gate::test_expected_commit_must_equal_baseline`
- FAILURE `tests.test_aiqe_v16_025_traceability_gate::test_rejects_migration_head_drift`
- FAILURE `tests.test_eval_vnext3::test_content_signal_without_path_hints_and_no_source_leak`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[apps/android/News.kt]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[backend/DeleteNews.go]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[common/Login.py]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[db/migrations/news.sql]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[docs/news.md]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[gateway/Payment.java]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[ios/News.swift]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[lib/unknown.py]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[src/News.spec.ts]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[src/用户权限.vue]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[src/comment.js]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[src/news/NewsList.tsx]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[src/player.ts]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[src/search.py]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[src/session.ts]`
- FAILURE `tests.test_eval_vnext3::test_fixed_strategy[tests/news.py]`
- FAILURE `tests.test_eval_vnext3::test_integrated_strategy`
- FAILURE `tests.test_eval_vnext3::test_invalid_sources`
- FAILURE `tests.test_p1_security_regression.TestJWTHttpOnlyCookie::test_authorization_header_fallback`

### 仅本分支

无。

### 本分支跳过

- SKIP `tests.test_batch48_postgresql_concurrency::test_parallel_admin_link_requests_return_one_success_and_conflicts`
- SKIP `tests.test_batch48_postgresql_concurrency::test_parallel_import_is_idempotent_and_counts_do_not_drift`
- SKIP `tests.test_batch48_postgresql_concurrency::test_parallel_module_extraction_converges_on_one_tree`
