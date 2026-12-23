"""Tests for playground service — compile and execute."""
from __future__ import annotations

import json
import subprocess
import tempfile

from app.schemas.playground import CompileRequest, ExecuteRequest, SourceType
from app.services.playground_service import (
    build_gherkin_from_case, compile_case_batch, compile_spec, execute_spec,
)


class TestCompileGherkin:
    def test_navigate_and_see_text(self):
        source = """Feature: Login
Given I am on "/login"
When I click "#submit"
Then I should see "Welcome"
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "page.goto('/login')" in result.spec_code
        assert "page.click('#submit')" in result.spec_code
        assert "toContainText('Welcome')" in result.spec_code
        assert result.spec_type == "playwright"
        assert result.compile_ms > 0

    def test_fill_and_expect_visible(self):
        source = """Feature: Search
Given I am on "/"
When I type "hello" in "#search"
Then the "#results" should be visible
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "page.fill('#search', 'hello')" in result.spec_code
        assert "toBeVisible()" in result.spec_code

    def test_url_assertion(self):
        source = """Feature: Redirect
Given I am on "/login"
Then the url should contain "dashboard"
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "toHaveURL(/dashboard/)" in result.spec_code

    def test_unmatched_line_becomes_todo_comment(self):
        source = """Feature: Unknown
When I do something weird
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "TODO" in result.spec_code

    def test_feature_becomes_test_name(self):
        source = """Feature: User Registration
Given I am on "/register"
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "User Registration" in result.spec_code

    def test_empty_source(self):
        source = ""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "No steps parsed" in result.spec_code


class TestCompileMarkdown:
    def test_extracts_gherkin_code_block(self):
        source = """# Login Test
```gherkin
Feature: Login
Given I am on "/login"
Then I should see "Sign In"
```
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.markdown))
        assert "page.goto('/login')" in result.spec_code
        assert "toContainText('Sign In')" in result.spec_code


class TestCompileGherkinChinese:
    """Batch 74: 中文 Gherkin 步骤 → 可执行 Playwright 动作，无 TODO。"""

    def test_chinese_navigate_click_fill_assert(self):
        source = """Feature: 登录
当 打开「/login」
当 在「#username」输入「admin」
当 点击「#submit」
则 看到「欢迎回来」
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "page.goto('/login')" in result.spec_code
        assert "page.fill('#username', 'admin')" in result.spec_code
        assert "page.click('#submit')" in result.spec_code
        assert "toContainText('欢迎回来')" in result.spec_code
        assert "TODO" not in result.spec_code

    def test_chinese_visible_wait_screenshot_and_fill_alt(self):
        source = """Feature: 直播
当 打开「https://es.example.com」
当 等待 2 秒
则 「#video」可见
当 输入「搜索词」到「#search」
当 截图
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "page.goto('https://es.example.com')" in result.spec_code
        assert "page.waitForTimeout(2 * 1000)" in result.spec_code
        assert "toBeVisible()" in result.spec_code
        assert "page.fill('#search', '搜索词')" in result.spec_code
        assert "page.screenshot" in result.spec_code
        assert "TODO" not in result.spec_code

    def test_expected_line_maps_to_assert(self):
        source = """Feature: 详情
当 打开「/detail」
则 url 应包含「detail」
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "toHaveURL(/detail/)" in result.spec_code
        assert "TODO" not in result.spec_code

    def test_chinese_click_by_text_uses_get_by_text(self):
        source = """Feature: 登录
当 打开「http://localhost:5211/login」
当 点击「登录」
"""
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "page.goto('http://localhost:5211/login')" in result.spec_code
        assert "page.getByText('登录').first().click()" in result.spec_code
        assert "TODO" not in result.spec_code


class TestBuildGherkinFromCase:
    def test_case_steps_become_gherkin_source(self):
        class FakeCase:
            title = "进入直播间默认播放视频流"
            preconditions = '["打开「/」"]'
            steps = json.dumps([
                {"step": 1, "desc": "打开「https://es.example.com」", "expected": "页面打开"},
                {"step": 2, "desc": "点击「直播入口」", "expected": ""},
                {"step": 3, "desc": "等待 3 秒", "expected": ""},
                {"step": 4, "desc": "看到「播放中」", "expected": "看到「播放中」"},
            ])

        source = build_gherkin_from_case(FakeCase())
        assert "Feature: 进入直播间默认播放视频流" in source
        assert "当 打开「https://es.example.com」" in source
        assert "当 点击「直播入口」" in source
        assert "则 看到「播放中」" in source
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.gherkin))
        assert "TODO" not in result.spec_code


class TestCompilePlain:
    def test_basic_skeleton(self):
        source = "Check that the homepage loads."
        result = compile_spec(CompileRequest(source=source, source_type=SourceType.plain))
        assert "page.goto('/')" in result.spec_code
        assert "toBeVisible()" in result.spec_code


class TestExecute:
    def test_execute_returns_response_structure(self):
        """Execute a minimal spec — may fail without Playwright but returns proper structure."""
        source = """Feature: Minimal
Given I am on "about:blank"
"""
        compile_result = compile_spec(CompileRequest(source=source))
        exec_result = execute_spec(ExecuteRequest(spec_code=compile_result.spec_code, timeout_ms=15000))
        assert hasattr(exec_result, "passed")
        assert hasattr(exec_result, "stdout")
        assert hasattr(exec_result, "stderr")
        assert exec_result.duration_ms > 0


class _FakeScalars:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _FakeDb:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self, stmt):
        return _FakeScalars(self.rows)


class TestBatch166CompileCaseBatch:
    def test_batch_compile_returns_one_item(self):
        class FakeCase:
            id = 101
            title = "登录成功"
            preconditions = '[]'
            steps = json.dumps([
                {"step": 1, "desc": "打开「/login」", "expected": ""},
                {"step": 2, "desc": "点击「#submit」", "expected": ""},
            ])

        result = compile_case_batch(_FakeDb([FakeCase()]), 1, [101])
        assert result.total == 1
        assert result.items[0].case_id == 101
        assert "page.goto('/login')" in result.items[0].spec_code
        assert "page.click('#submit')" in result.items[0].spec_code
        assert result.items[0].has_todo is False


class TestBatch177PlaygroundUiJobWriteback:
    """Batch 177（FIX-173-P1-08）：Playground 回写 UI 任务 —— 幂等 + 环境绑定。"""

    def test_writeback_is_idempotent_and_binds_default_env(self, db_session, monkeypatch):
        from app.models.environment import Environment
        from app.models.test_case import TestCase
        from app.models.ui_test import UiTestJob
        from app.services.playground_service import _write_spec_as_ui_job

        # 项目默认环境
        env = Environment(project_id=1, name="B177-ENV", env_type="test", base_url="https://example.com")
        db_session.add(env)
        db_session.flush()
        case = TestCase(project_id=1, title="B177-回写用例", case_type="manual")
        db_session.add(case)
        db_session.commit()

        # 避免真实写文件（patch playwright_executor 模块的 PLAYWRIGHT_DIR 为假 Path）
        fake_file = type(
            "FakeFile", (),
            {"write_text": lambda *a, **k: None},
        )
        fake_generated = type(
            "FakeGenerated", (),
            {
                "mkdir": lambda *a, **k: None,
                "write_text": lambda *a, **k: None,
                "__truediv__": lambda self, other: fake_file(),
            },
        )
        fake_dir = type(
            "FakeDir", (),
            {"__truediv__": lambda self, other: fake_generated(), "mkdir": lambda *a, **k: None},
        )()
        monkeypatch.setattr(
            "app.services.playwright_executor.PLAYWRIGHT_DIR",
            fake_dir,
        )
        monkeypatch.setattr(
            "app.services.playwright_executor.GENERATED_SPECS_STORAGE",
            fake_dir,
        )

        job1 = _write_spec_as_ui_job(db_session, case, "// spec", 1, 1)
        job2 = _write_spec_as_ui_job(db_session, case, "// spec", 1, 1)

        # 幂等：同一用例两次回写只产生一个任务
        assert job1 == job2
        jobs = db_session.query(UiTestJob).filter_by(case_id=case.id).all()
        assert len(jobs) == 1
        assert jobs[0].environment_id == env.id  # 已绑定默认环境
        assert jobs[0].test_spec == f"generated/playground-case-{case.id}.spec.ts"

    def test_writeback_keeps_existing_job_when_no_env(self, db_session, monkeypatch):
        """无环境时不崩溃，environment_id 为 None（保持兼容）。"""
        from app.models.test_case import TestCase
        from app.models.ui_test import UiTestJob
        from app.services.playground_service import _write_spec_as_ui_job

        case = TestCase(project_id=1, title="B177-无环境用例", case_type="manual")
        db_session.add(case)
        db_session.commit()

        fake_file = type(
            "FakeFile", (),
            {"write_text": lambda *a, **k: None},
        )
        fake_generated = type(
            "FakeGenerated", (),
            {
                "mkdir": lambda *a, **k: None,
                "write_text": lambda *a, **k: None,
                "__truediv__": lambda self, other: fake_file(),
            },
        )
        fake_dir = type(
            "FakeDir", (),
            {"__truediv__": lambda self, other: fake_generated(), "mkdir": lambda *a, **k: None},
        )()
        monkeypatch.setattr(
            "app.services.playwright_executor.PLAYWRIGHT_DIR",
            fake_dir,
        )
        monkeypatch.setattr(
            "app.services.playwright_executor.GENERATED_SPECS_STORAGE",
            fake_dir,
        )

        job_id = _write_spec_as_ui_job(db_session, case, "// spec", 1, 1)
        assert job_id is not None
        job = db_session.get(UiTestJob, job_id)
        assert job.environment_id is None


class TestBatch190GeneratedSpecPersistence:
    """Batch 190: 回写生成的 spec 必须同步写持久卷副本（重部署后由执行器恢复）。"""

    def test_writeback_persists_storage_copy(self, db_session, monkeypatch, tmp_path):
        from app.models.test_case import TestCase
        from app.services.playground_service import _write_spec_as_ui_job

        case = TestCase(project_id=1, title="B190-持久化用例", case_type="manual")
        db_session.add(case)
        db_session.commit()

        fake_file = type("FakeFile", (), {"write_text": lambda *a, **k: None})
        fake_generated = type(
            "FakeGenerated", (),
            {"mkdir": lambda *a, **k: None, "__truediv__": lambda self, other: fake_file()},
        )
        fake_dir = type("FakeDir", (), {"__truediv__": lambda self, other: fake_generated()})()
        monkeypatch.setattr("app.services.playwright_executor.PLAYWRIGHT_DIR", fake_dir)

        storage = tmp_path / "playground-specs"
        monkeypatch.setattr("app.services.playwright_executor.GENERATED_SPECS_STORAGE", storage)

        job_id = _write_spec_as_ui_job(db_session, case, "// spec", 1, 1)
        assert job_id is not None
        persisted = storage / f"playground-case-{case.id}.spec.ts"
        assert persisted.is_file(), "持久卷应存在生成的 spec 副本"
        assert persisted.read_text(encoding="utf-8") == "// spec"


class TestExecuteSpecRuntimeSelection:
    """Batch 191: execute_spec 优先复用 UI Runner 的 Playwright 运行时。"""

    def _fake_run(self, **kwargs):
        return subprocess.CompletedProcess(kwargs.get("args", []), 0, stdout="ok", stderr="")

    def test_uses_runner_dir_when_playwright_test_installed(self, tmp_path, monkeypatch):
        from app.schemas.playground import ExecuteRequest
        from app.services.playground_service import execute_spec

        runner = tmp_path / "runner"
        (runner / "node_modules" / "@playwright" / "test").mkdir(parents=True)
        (runner / "node_modules" / "@playwright" / "test" / "package.json").write_text(
            "{}", encoding="utf-8"
        )
        monkeypatch.setattr(
            "app.services.playground_service._playground_runner_dir",
            lambda: runner,
        )
        captured: dict = {}
        import subprocess as _sp

        def fake_run(args, **kwargs):
            captured["args"] = args
            captured["cwd"] = kwargs.get("cwd")
            return _sp.CompletedProcess(args, 0, stdout="ok", stderr="")

        monkeypatch.setattr("app.services.playground_service.subprocess.run", fake_run)

        result = execute_spec(ExecuteRequest(spec_code="// spec", timeout_ms=10000))

        assert result.passed is True
        assert captured["cwd"], "应使用 runner 内的工作目录"
        assert str(captured["cwd"]).startswith(str(runner / ".playground-tmp"))
        # 临时工作目录执行后应清理
        leftovers = list((runner / ".playground-tmp").iterdir()) if (runner / ".playground-tmp").exists() else []
        assert leftovers == [], f"执行后残留临时目录: {leftovers}"

    def test_falls_back_to_system_temp_without_runner(self, tmp_path, monkeypatch):
        from app.schemas.playground import ExecuteRequest
        from app.services.playground_service import execute_spec

        monkeypatch.setattr(
            "app.services.playground_service._playground_runner_dir",
            lambda: None,
        )
        captured: dict = {}
        import subprocess as _sp

        def fake_run(args, **kwargs):
            captured["args"] = args
            captured["cwd"] = kwargs.get("cwd")
            return _sp.CompletedProcess(args, 0, stdout="ok", stderr="")

        monkeypatch.setattr("app.services.playground_service.subprocess.run", fake_run)

        result = execute_spec(ExecuteRequest(spec_code="// spec", timeout_ms=10000))

        assert result.passed is True
        assert captured["cwd"], "应使用系统临时目录"
        cwd = str(captured["cwd"])
        assert cwd.startswith(tempfile.gettempdir()), f"cwd 应在系统临时目录: {cwd}"
        assert ".playground-tmp" not in cwd

    def test_runner_dir_helper_detects_missing_deps(self, tmp_path, monkeypatch):
        """runner 缺少 @playwright/test 时 helper 返回 None（回退旧行为）。"""
        from app.services.playground_service import _playground_runner_dir

        empty_runner = tmp_path / "empty-runner"
        empty_runner.mkdir()
        monkeypatch.setattr(
            "app.services.playwright_executor._runner_dir",
            lambda: empty_runner,
        )
        assert _playground_runner_dir() is None
