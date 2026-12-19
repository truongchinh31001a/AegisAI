"""FND-02: guard the allowed dependency direction, including relative imports."""

import ast
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def dependency_violations(source: str, package: str) -> list[str]:
    allowed_packages = ("aegis.core", "pydantic", "pydantic_settings")
    if package.startswith("aegis.harness"):
        allowed_packages += ("aegis.harness",)
    if package.startswith("aegis.llm"):
        allowed_packages += ("aegis.llm",)
    if package.startswith("aegis.prompts"):
        allowed_packages += ("aegis.prompts", "jsonschema")
    if package.startswith("aegis.rag"):
        allowed_packages += ("aegis.rag",)
    if package.startswith("aegis.evaluation"):
        allowed_packages += ("aegis.evaluation",)
    if package.startswith("aegis.mcp"):
        allowed_packages += ("aegis.mcp", "jsonschema")
    if package.startswith("aegis.sandbox"):
        allowed_packages += ("aegis.sandbox",)
    if package.startswith("aegis.gateway"):
        allowed_packages += ("aegis.gateway",)

    imports: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            imports.extend(f"{module}.{alias.name}" for alias in node.names)

    return [
        name
        for name in imports
        if name.split(".")[0] not in sys.stdlib_module_names
        and not any(
            name == allowed or name.startswith(allowed + ".") for allowed in allowed_packages
        )
    ]


def test_domain_packages_depend_only_on_core_validation_and_standard_library() -> None:
    violations: dict[str, list[str]] = {}
    for directory in (
        REPOSITORY_ROOT / "aegis/core",
        REPOSITORY_ROOT / "aegis/harness",
        REPOSITORY_ROOT / "aegis/llm",
        REPOSITORY_ROOT / "aegis/prompts",
        REPOSITORY_ROOT / "aegis/rag",
        REPOSITORY_ROOT / "aegis/evaluation",
        REPOSITORY_ROOT / "aegis/mcp",
        REPOSITORY_ROOT / "aegis/sandbox",
        REPOSITORY_ROOT / "aegis/gateway",
    ):
        for path in directory.rglob("*.py"):
            relative = path.relative_to(REPOSITORY_ROOT)
            package = ".".join(relative.parent.parts)
            forbidden = dependency_violations(path.read_text(encoding="utf-8"), package)
            if forbidden:
                violations[str(relative)] = forbidden
    assert violations == {}


@pytest.mark.parametrize(
    "source",
    [
        "import fastapi",
        "from apps.api import main",
        "import sqlalchemy as database",
        "import openai",
        "from aegis.mcp import client",
        "from ..security import policy",
        "from .. import sandbox",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import redis",
    ],
)
def test_dependency_guard_detects_forbidden_import_forms(source: str) -> None:
    assert dependency_violations(source, "aegis.core")


@pytest.mark.parametrize(
    "source",
    [
        "from decimal import Decimal",
        "from pydantic import BaseModel",
        "from .errors import ErrorCode",
        "from aegis.core.contracts import ToolResult",
    ],
)
def test_dependency_guard_accepts_framework_independent_imports(source: str) -> None:
    assert dependency_violations(source, "aegis.core") == []
