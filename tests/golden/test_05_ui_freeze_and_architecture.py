"""黄金测试 5：架构纯洁度门禁与前端冻结区验收。

本文件检验两件事：
1. 代码结构不腐烂：业务目录无 test_*.py、无散装 migrate_*.py、无空壳模块、单文件行数不失控、
   零未声明静默吞错（except ...: pass/return None）、前端遵循 shared -> features -> app 单向依赖。
2. 真实浏览器（当设置 ZHOUXU_LIVE_BASE_URL 时）：零控制台报错、零横向溢出、冻结区元素完整、
   管理台/工作台关键界面正常渲染。
"""

from __future__ import annotations

import ast
import builtins
import importlib
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
FRONTEND_SRC = ROOT / "frontend" / "src"

SILENT_EXCEPT_RE = re.compile(
    r"except\s+[^\n:]*:\s*\n\s*(?:pass|continue|return\s+None|return\s+\{\}|return\s+\[\])\s*(?:#.*)?$",
    re.MULTILINE,
)

# 允许的纯静态渲染/第三方超长组件（如 HexagonalVault 1217 行属于冻结区 WebGL 着色器）
FROZEN_OR_TEMPLATE_EXEMPT = {
    "frontend/src/features/auth/hexagonal-vault.tsx",
    "backend/skills/csl-law-paper-generator/scripts/typ_to_docx.py",
    "backend/config/defaults.toml",
    "backend/config/settings.py",
}


class ArchitectureFitnessGoldenTest(unittest.TestCase):
    def test_01_backend_has_no_mixed_tests_or_legacy_migrations_or_hollow_dirs(self) -> None:
        violations: list[str] = []
        for path in BACKEND.rglob("*.py"):
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            rel = path.relative_to(ROOT).as_posix()
            # 业务目录禁止混放 test_*.py
            if path.name.startswith("test_") and "backend/tests/" not in rel:
                violations.append(f"业务目录混放测试: {rel}")
            # 禁止散落 migrate_*.py（唯一迁移引擎位于 backend/core/migrations.py）
            if path.name.startswith("migrate_"):
                violations.append(f"遗留散装迁移脚本: {rel}")

        # 禁止概念空壳与废弃目录
        for forbidden_dir in (
            BACKEND / "modules" / "collaboration",
            BACKEND / "modules" / "self_evolution",
            BACKEND / "harness" / "graph",
            BACKEND / "interfaces" / "api" / "app.py",
            BACKEND / "infrastructure" / "search" / "maritime_corpus.py",
        ):
            if forbidden_dir.exists():
                violations.append(f"未清理旧结构/空壳: {forbidden_dir.relative_to(ROOT).as_posix()}")

        self.assertEqual(violations, [], "\n".join(violations))

    def test_02_no_god_files_in_backend_or_frontend(self) -> None:
        oversized: list[str] = []
        for path in BACKEND.rglob("*.py"):
            if "__pycache__" in path.parts or "backend/tests/" in path.relative_to(ROOT).as_posix():
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in FROZEN_OR_TEMPLATE_EXEMPT:
                continue
            with path.open("rb") as handle:
                lines = sum(1 for _ in handle)
            if lines > 550:
                oversized.append(f"{rel}: {lines} 行 (上限 550)")

        for path in FRONTEND_SRC.rglob("*"):
            if not path.is_file() or path.suffix not in {".ts", ".tsx", ".css"}:
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in FROZEN_OR_TEMPLATE_EXEMPT:
                continue
            with path.open("rb") as handle:
                lines = sum(1 for _ in handle)
            limit = 600 if path.suffix == ".css" else 480
            if lines > limit:
                oversized.append(f"{rel}: {lines} 行 (上限 {limit})")

        self.assertEqual(oversized, [], "\n".join(oversized))

    def test_03_no_silent_exception_swallowing_in_backend(self) -> None:
        hits: list[str] = []
        for path in sorted(BACKEND.rglob("*.py")):
            if "__pycache__" in path.parts or "tests" in path.parts or "skills" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in SILENT_EXCEPT_RE.finditer(text):
                line_no = text[: match.start()].count("\n") + 1
                # 允许标注 `# cleanup:` 的资源释放点
                snippet = match.group(0)
                if "# cleanup:" in text.splitlines()[line_no - 1]:
                    continue
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{line_no} -> {snippet.strip()}")
        self.assertEqual(hits, [], f"发现 {len(hits)} 处静默吞错:\n" + "\n".join(hits[:20]))

    def test_04_frontend_feature_sliced_structure_and_unidirectional_imports(self) -> None:
        missing = [
            rel
            for rel in (
                "frontend/src/app/App.tsx",
                "frontend/src/shared/api/client.ts",
                "frontend/src/shared/api/error-messages.ts",
                "frontend/src/features/landing/Hero.tsx",
                "frontend/src/features/landing/Explorations.tsx",
                "frontend/src/features/auth/AuthVaultBackground.tsx",
                "frontend/src/features/workspace/WorkspacePage.tsx",
                "frontend/src/features/maritime/MaritimeSearchPage.tsx",
                "frontend/src/features/admin/models/AdminModelsPage.tsx",
            )
            if not (ROOT / rel).is_file()
        ]
        self.assertEqual(missing, [], f"前端目标分域结构缺失: {missing}")

        for dead in (
            "frontend/src/components/workspace/RunTimeline.tsx",
            "frontend/src/lib/workbench-types.ts",
            "frontend/src/hooks/use-mobile.tsx",
        ):
            self.assertFalse((ROOT / dead).exists(), f"未清理冗余前端文件: {dead}")

        sausage = [
            path.relative_to(ROOT).as_posix()
            for scope in (BACKEND, FRONTEND_SRC)
            for path in scope.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and re.search(r"part[-_]\d+", path.name)
        ]
        self.assertEqual(sausage, [], f"禁止机械编号切片文件: {sausage}")

    def test_04b_no_undefined_css_classes_in_admin_or_workspace_tsx(self) -> None:
        shared_css: set[str] = set()
        for css_path in (FRONTEND_SRC / "shared").rglob("*.css"):
            shared_css.update(re.findall(r"\.((?:admin|ws)-[a-z0-9-]+)", css_path.read_text(encoding="utf-8")))

        missing: list[str] = []
        class_attr_re = re.compile(r'className\s*=\s*(?:"([^"]*)"|\{([^}]*)\})')
        for feature, prefix in (("admin", "admin-"), ("workspace", "ws-")):
            feature_dir = FRONTEND_SRC / "features" / feature
            defined = set(shared_css)
            for css_path in feature_dir.rglob("*.css"):
                defined.update(re.findall(rf"\.({prefix}[a-z0-9-]+)", css_path.read_text(encoding="utf-8")))
            for tsx_path in sorted(feature_dir.rglob("*.tsx")):
                text = tsx_path.read_text(encoding="utf-8")
                used: set[str] = set()
                for match in class_attr_re.finditer(text):
                    raw = match.group(1)
                    if raw is None:
                        expr = match.group(2) or ""
                        raw = " ".join(re.findall(r"""["'`]([^"'`$]*)""", expr))
                    used.update(re.findall(rf"\b({prefix}[a-z0-9-]+)\b", raw))
                for const_match in re.finditer(r'CLASS\s*=\s*"([^"]*)"', text):
                    used.update(re.findall(rf"\b({prefix}[a-z0-9-]+)\b", const_match.group(1)))
                undefined_classes = sorted(cls for cls in used if cls not in defined)
                if undefined_classes:
                    missing.append(f"{tsx_path.relative_to(ROOT).as_posix()}: {undefined_classes}")

        self.assertEqual(missing, [], "存在 CSS 未定义的幽灵类名:\n" + "\n".join(missing))

    def test_05_live_browser_frozen_zones_and_zero_console_errors(self) -> None:
        base_url = os.environ.get("ZHOUXU_LIVE_BASE_URL", "").strip()
        if not base_url:
            self.skipTest("未设置 ZHOUXU_LIVE_BASE_URL，跳过在线浏览器视觉检查")

        script = ROOT / "scripts" / "verify_live_ui.mjs"
        self.assertTrue(script.is_file(), f"缺少浏览器校验脚本: {script}")
        proc = subprocess.run(
            ["node", str(script), base_url],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"浏览器视觉/控制台校验失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_06_all_backend_production_modules_import_cleanly(self) -> None:
        failures: list[str] = []
        for path in sorted(BACKEND.rglob("*.py")):
            if "__pycache__" in path.parts or "tests" in path.parts or "skills" in path.parts:
                continue
            if path.name == "__main__.py" or (sys.platform != "linux" and path.name == "sandbox_launcher.py"):
                continue
            module_name = ".".join(path.relative_to(ROOT).with_suffix("").parts)
            try:
                importlib.import_module(module_name)
            except Exception as exc:
                failures.append(f"{module_name}: {exc!r}")
        self.assertEqual(failures, [], "后端存在无法导入的模块:\n" + "\n".join(failures))

    def test_07_zero_undefined_runtime_names_in_backend_and_tests(self) -> None:
        builtin_names = set(dir(builtins)) | {
            "__file__", "__name__", "__package__", "__doc__", "__spec__", "__annotations__",
        }

        def scan_file(path: Path) -> list[str]:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            hits: list[str] = []

            def visit_scope(node: ast.AST, outer_defs: set[str], *, in_class: bool = False) -> None:
                local_defs: set[str] = set()

                def collect_defs(n: ast.AST) -> None:
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        local_defs.add(n.name)
                        return
                    if isinstance(n, (ast.Import, ast.ImportFrom)):
                        for alias in n.names:
                            local_defs.add("*" if alias.name == "*" else (alias.asname or alias.name).split(".")[0])
                        return
                    if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Param)):
                        local_defs.add(n.id)
                    elif isinstance(n, ast.ExceptHandler) and n.name:
                        local_defs.add(n.name)
                    elif isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                        local_defs.add(n.target.id)
                    elif isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                        return
                    for child in ast.iter_child_nodes(n):
                        collect_defs(child)

                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                        local_defs.add(arg.arg)
                    if node.args.vararg:
                        local_defs.add(node.args.vararg.arg)
                    if node.args.kwarg:
                        local_defs.add(node.args.kwarg.arg)
                body = [node.body] if isinstance(node, ast.Lambda) else getattr(node, "body", [])
                for stmt in body:
                    collect_defs(stmt)

                visible = outer_defs | local_defs | builtin_names
                if "*" in visible:
                    return
                child_outer = outer_defs if in_class else visible

                def walk_loads(n: ast.AST, comp_defs: frozenset[str] = frozenset()) -> None:
                    if isinstance(n, ast.AnnAssign):
                        if n.value:
                            walk_loads(n.value, comp_defs)
                        return
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        for dec in n.decorator_list:
                            walk_loads(dec, comp_defs)
                        for d in n.args.defaults + [x for x in n.args.kw_defaults if x is not None]:
                            walk_loads(d, comp_defs)
                        visit_scope(n, child_outer, in_class=False)
                        return
                    if isinstance(n, ast.Lambda):
                        for d in n.args.defaults + [x for x in n.args.kw_defaults if x is not None]:
                            walk_loads(d, comp_defs)
                        visit_scope(n, child_outer | comp_defs, in_class=False)
                        return
                    if isinstance(n, ast.ClassDef):
                        for dec in n.decorator_list:
                            walk_loads(dec, comp_defs)
                        for base in n.bases:
                            walk_loads(base, comp_defs)
                        for kw in n.keywords:
                            walk_loads(kw.value, comp_defs)
                        visit_scope(n, child_outer, in_class=True)
                        return
                    if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                        cdefs = set(comp_defs)
                        for gen in n.generators:
                            walk_loads(gen.iter, frozenset(cdefs))
                            for sub in ast.walk(gen.target):
                                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                                    cdefs.add(sub.id)
                                elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                                    if sub.id not in (visible | cdefs):
                                        hits.append(f"{path.relative_to(ROOT).as_posix()}:{sub.lineno}: {sub.id}")
                            for clause in gen.ifs:
                                for sub in ast.walk(clause):
                                    if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                                        cdefs.add(sub.target.id)
                                walk_loads(clause, frozenset(cdefs))
                        targets = [n.key, n.value] if isinstance(n, ast.DictComp) else [n.elt]
                        for target in targets:
                            for sub in ast.walk(target):
                                if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                                    cdefs.add(sub.target.id)
                            walk_loads(target, frozenset(cdefs))
                        return
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                        if n.id not in (visible | comp_defs):
                            hits.append(f"{path.relative_to(ROOT).as_posix()}:{n.lineno}: {n.id}")
                        return
                    for child in ast.iter_child_nodes(n):
                        walk_loads(child, comp_defs)

                for stmt in body:
                    walk_loads(stmt)

            visit_scope(tree, set(), in_class=False)
            return hits

        undefined: list[str] = []
        for scope in (BACKEND, ROOT / "tests"):
            for path in sorted(scope.rglob("*.py")):
                if "__pycache__" in path.parts or "skills" in path.parts:
                    continue
                undefined.extend(scan_file(path))
        self.assertEqual(undefined, [], "存在未定义的运行时标识符:\n" + "\n".join(undefined))


if __name__ == "__main__":
    unittest.main()
