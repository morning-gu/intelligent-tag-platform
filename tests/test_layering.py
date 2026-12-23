"""分层红线 lint（数据层重构 Task 14）：AST 解析直接 import 语句。

固化设计文档 §分层总览的红线——**任务核心不 import storage**：核心模块
目录（生成 run 链 / 评测链 / run 协议 / 数据集读器 / 标签库 xlsx）不允许
出现 sqlalchemy / capabilities.storage 的直接 import（Task 3 裁决口径：
按直接 import 语句执行，传递性引入不在本 lint 检查范围）。

检查树与排除清单（与计划/brief 的 T14 接口契约逐字对齐）：

- `services/generation/**`、`services/eval/**`、`services/runs/**`、
  `services/content/dataset.py`、`services/tags/library_xlsx.py`；
- 排除（控制者裁决 R2 + T10）：`services/eval/metrics.py`（审核运营
  指标域，非评测 run 链）——原 `services/generation/repository.py` 与
  `services/tags/repository.py` 两个仓储接口模块已随单实现 Protocol
  清理删除（其 sqlalchemy 引用豁免随之失效）；
- 另排除（实现裁定，报告披露）：`services/generation/persist.py` 与
  `services/generation/review/service.py`——计划 Task 6 文件清单显式
  落位的入库/审核 DB 语义载体（仓储实现包 import 它们），与 metrics.py
  同类的域豁免。

第二个断言（T7 契约）：`api/routers/generation.py` 全部响应模型**无任何
审核字段**——AST 收集 router 装饰器上的 response_model 名（含 list[X]
下标形式），在其定义文件（router 或编排层 generation_runs）里查该类的
显式字段名，断言不出现 review 字样（结构保证而非约定，T7 显式模型
字段查）。
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "tagplatform"

# 检查树（glob 相对 services/）：generation 全树、eval 全树、runs 全树、
# dataset 单文件、library_xlsx 单文件
_CHECKED_GLOBS = (
    "generation/**/*.py",
    "eval/**/*.py",
    "runs/**/*.py",
    "content/dataset.py",
    "tags/library_xlsx.py",
)

# 排除清单（相对 services/ 的 posix 路径；见模块 docstring 的裁决记录。
# 原 generation/repository.py 与 tags/repository.py 已随 Protocol 删除）
_EXCLUDED = {
    "eval/metrics.py",
    "generation/persist.py",
    "generation/review/service.py",
}

# 禁止的直接 import 目标（模块名前缀匹配）
_FORBIDDEN_PREFIXES = ("sqlalchemy", "tagplatform.capabilities.storage")


def _is_forbidden(module: str) -> bool:
    return any(module == prefix or module.startswith(prefix + ".")
               for prefix in _FORBIDDEN_PREFIXES)


def _direct_imports(tree: ast.Module) -> list[str]:
    """收集模块级与函数体内全部 import 语句的模块名（含 TYPE_CHECKING
    块内的——静态依赖也是依赖，杜绝注释掉运行时 import 换 TYPE_CHECKING
    的绕行）。"""
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module is not None and node.level == 0:
                modules.append(node.module)
    return modules


def _checked_files() -> list[Path]:
    """检查树内待扫描文件（services/ 起 glob，按排除清单过滤）。"""
    services = SRC / "services"
    files: list[Path] = []
    for pattern in _CHECKED_GLOBS:
        files.extend(services.glob(pattern))
    return sorted(path for path in files
                  if path.relative_to(services).as_posix() not in _EXCLUDED)


def test_core_modules_have_no_storage_imports():
    """核心模块目录零 sqlalchemy / capabilities.storage 直接 import。"""
    violations: list[str] = []
    checked = _checked_files()
    assert checked, "没扫到任何待检查文件，glob 配置可能坏了"
    for path in checked:
        # utf-8-sig 兼容带 BOM 的既有源码；Python 解释器本身可加载 BOM 源。
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for module in _direct_imports(tree):
            if _is_forbidden(module):
                violations.append(
                    f"{path.relative_to(SRC)}: import {module}")
    assert not violations, "分层红线违例（核心模块直接 import storage）:\n" + \
        "\n".join(violations)


# ---------- 响应模型无审核字段（T7 契约） ----------

def _model_classes(tree: ast.Module) -> dict[str, list[str]]:
    """文件内全部 BaseModel 子类的 {类名: [显式字段名]}。"""
    models: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if not any(isinstance(base, ast.Name) and base.id == "BaseModel"
                   for base in node.bases):
            continue
        fields = [stmt.target.id for stmt in node.body
                  if isinstance(stmt, ast.AnnAssign)
                  and isinstance(stmt.target, ast.Name)]
        models[node.name] = fields
    return models


def _response_model_names(tree: ast.Module) -> set[str]:
    """router 装饰器上 response_model= 引用的模型名（含 list[X] 下标）。"""
    names: set[str] = set()

    def _name_of(node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Subscript):
            # list[X] / X | None → 取元素名（容器类型本身不是响应模型）
            return _name_of(node.slice)
        if isinstance(node, ast.Attribute):
            return _name_of(node.value)
        return None

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not (isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)):
                continue
            keywords = [kw for kw in decorator.keywords
                        if kw.arg == "response_model"]
            for kw in keywords:
                name = _name_of(kw.value)
                if name is not None:
                    names.add(name)
    return names


def test_generation_response_models_have_no_review_fields():
    """`/generation/runs*` 响应模型无任何审核字段（审核口径只在 pre 表
    与 review 端点——结构保证而非约定，T7）。"""
    router_path = SRC / "api" / "routers" / "generation.py"
    runs_path = SRC / "orchestration" / "generation_runs.py"
    router_tree = ast.parse(router_path.read_text(encoding="utf-8"))
    runs_tree = ast.parse(runs_path.read_text(encoding="utf-8"))

    model_names = _response_model_names(router_tree)
    assert model_names, "没收集到任何 response_model，解析逻辑可能坏了"
    models = {**_model_classes(router_tree), **_model_classes(runs_tree)}

    violations: list[str] = []
    for name in sorted(model_names):
        fields = models.get(name)
        assert fields is not None, f"响应模型 {name} 未在两文件内找到定义"
        review_fields = [field for field in fields
                         if "review" in field.lower()]
        if review_fields:
            violations.append(f"{name}: {review_fields}")
    assert not violations, "生成响应模型混入审核字段:\n" + "\n".join(violations)
