"""Guard the platform-independence boundary: only the composition root and
adapters may reach beyond langchain-core and the core langgraph library."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src" / "pidemo"
VENDOR_PREFIXES = (
    "langchain_",
    "langgraph",  # includes langgraph_sdk / langgraph_api (Platform client/server)
    "langsmith",
    "openai",
    "anthropic",
    "ollama",
    "psycopg",
    "aiosqlite",
)
# Open-source orchestration primitives the domain may use. Storage backends
# (langgraph.checkpoint.memory/sqlite/postgres) are deliberately not listed.
ALLOWED = (
    "langchain_core",
    "langgraph.graph",
    "langgraph.types",
    "langgraph.checkpoint.base",
)
CORE = [SRC / "domain", SRC / "api.py", SRC / "config.py"]


def is_forbidden(module: str) -> bool:
    allowed = any(module == a or module.startswith(a + ".") for a in ALLOWED)
    return not allowed and module.startswith(VENDOR_PREFIXES)


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_core_modules_import_no_vendor_packages():
    files = [f for p in CORE for f in ([p] if p.is_file() else p.rglob("*.py"))]
    assert files
    for f in files:
        for mod in imported_modules(f):
            assert not is_forbidden(mod), f"{f.name} imports {mod}"


@pytest.mark.parametrize(
    "module",
    [
        "langgraph.checkpoint.postgres.aio",
        "langgraph.checkpoint.sqlite",
        "langgraph.checkpoint.memory",
        "langgraph_sdk",
        "langgraph_api",
        "langchain_ollama",
        "langsmith",
        "psycopg_pool",
        "langgraph.graphx",  # prefix lookalike, not langgraph.graph
    ],
)
def test_forbidden_modules_are_caught(module):
    assert is_forbidden(module)


@pytest.mark.parametrize(
    "module",
    [
        "langchain_core.prompts",
        "langgraph.graph",
        "langgraph.graph.state",
        "langgraph.types",
        "langgraph.checkpoint.base",
        "pidemo.domain.errors",
    ],
)
def test_allowed_modules_pass(module):
    assert not is_forbidden(module)
