# AIQE Project Packs（声明式多平台多业务配置包）

本目录将「**业务私有配置、域名边界、接口契约与测试套件**」与「**AIQE 通用评测 Agent 核心引擎 (`app/qa_agent/` & `app/services/eval/`)**」彻底物理隔离。

**面向所有用户的设计原则**：
- 公开仓库 `packs/` 中只保留**脱敏后的通用示范配置包**（`demo-webapp`、`demo-mobile-app`），用于快速体验、本地验证与 CI 回归。
- 任何企业或个人的**私有业务配置包**（包含内部测试域名、接口清单、业务知识库与账号槽位引用）请放在以下任一私有位置，平台启动后会自动叠加加载，**严禁提交到公开 Git 仓库**：
  1. `packs/local/<your-business-slug>/`（已被 `.gitignore` 永久忽略）；
  2. 仓库外独立私有目录，通过环境变量 `QA_AGENT_PACKS_DIR=/path/to/private/packs` 注入（Windows 多路径用 `;` 分隔，Linux/macOS 用 `:` 分隔）。

## 目录结构规范

```text
packs/
├── demo-webapp/          # 公开示例包：多端 Web + API + Admin + Mobile H5
├── demo-mobile-app/      # 公开示例包：零代码多业务接入示范
└── local/                # [Git Ignored] 本地私有业务配置包目录
    └── <your-project>/
        ├── project.yaml  # 项目元信息、环境地址、域名安全白名单、禁写红线、L0/L1/L2 自治策略
        ├── auth.yaml     # 各端认证模板（仅写 ${SECRET:ENV_KEY} 凭据引用，严禁明文密码）
        ├── resolvers.yaml# 可选：动态取数器
        ├── sources.yaml  # OpenAPI / 需求源 / 业务规则 Oracle
        ├── knowledge/    # 私有业务知识文档（MD）
        ├── probes/*.py   # 可选（v2.1）：自定义只读 Python 探针（加载时强制 AST 安全审计）
        ├── cross_checks.yaml # 可选（v2.1）：多角色跨系统一致性对账模板（配合 extra_urls）
        └── suites/*.yaml # 声明式可执行评测套件
```

### Private Pack v2.1 深度扩展说明

在不改动平台内核源码的前提下，可通过私有 Pack 深度覆盖复杂多系统业务：

1. **多系统端点（`environments.<env>.extra_urls`）**：
   ```yaml
   environments:
     test:
       web_url: https://web.example.test
       api_url: https://api.example.test
       admin_url: https://admin.example.test
       extra_urls:
         config_center: https://config.example.test
   ```
2. **自定义安全探针（`probes/*.py`）**：
   加载时自动执行 AST 白名单审计（禁止 `os` / `subprocess` / 写盘），仅允许在 `allowed_origins` 域名内执行并通过 `AgentRuntime` 流式输出。
3. **跨系统一致性对账（`cross_checks.yaml`）**：
   ```yaml
   checks:
     entitlement_sync:
       title: 后台配置 × 配置中心 × 用户端下发对账
       compare_mode: match_expected
       sources:
         - system_key: admin
           label: 管理后台
           role: admin_ro
           path: /api/entitlement/status
           extract_path: data.enabled
           expected_value: false
         - system_key: config_center
           label: 配置中心
           role: config_ro
           path: /api/rules/active
           extract_path: data.enabled
           expected_value: false
   ```

## 5 步新业务零代码接入

1. **创建私有配置包**：在 `packs/local/<slug>/` 或 `$QA_AGENT_PACKS_DIR/<slug>/` 下新建 `project.yaml`，配置目标测试环境 URL、允许域名白名单与禁写红线（也可直接在前端「项目配置包」页面创建）。
2. **注入凭据句柄**：在 `.env` 或外部密钥库中配置 `${SECRET:ENV_KEY}`，严禁将任何明文密码/Token 写入 YAML 或代码。
3. **一键环境预检**：在「任务中心」执行环境预检，验证连通性、密钥槽位、LLM 模型与浏览器/真机驱动。
4. **AI 自主探索与编译**：通过自主探索或 OpenAPI/需求导入自动编译声明式 YAML 套件，沉淀可复用回归资产。
5. **风险分级自治执行**：
   - **L0（测试环境只读）**：命中 `allowed_origins` 且未触碰 `denied_paths`，自动放行；
   - **L1（测试环境受控写后回滚）**：必须声明 `teardown_steps`，模板首次确认后可复用；
   - **L2（生产只读巡检 / 提单 / 放行）**：必须人工显式确认，**任何生产写操作硬禁止（`PROD_WRITE_FORBIDDEN`）**。
