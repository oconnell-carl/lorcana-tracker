"""Structural invariant tests enforcing cstack code quality guardrails."""

import ast
import importlib
import io
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tokenize

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
GUARDED_DIRS = ("src", "tests", "scripts")

SUPPRESSION_PATTERN = re.compile(
    "|".join(
        [
            "no" + "qa",
            "type:" + r"\s*" + "ignore",
            "pyright:" + r"\s*" + "ignore",
            "pylint:" + r"\s*" + "disable",
        ]
    ),
    re.IGNORECASE,
)

LAYER_0_LEAF = {"database", "api"}
LAYER_1_JOBS = {
    "snapshot",
    "targeted_snapshot",
    "sealed_snapshot",
    "enrich_subtitles",
    "market_report",
}
LAYER_2_APP = {"main"}


def _iter_python_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for dirname in GUARDED_DIRS:
        base = REPO_ROOT / dirname
        if base.is_dir():
            files.extend(sorted(base.rglob("*.py")))
    return files


def _resolve_internal_imports_from_source(source: str, filename: str = "<memory>") -> list[tuple[int, str]]:
    tree = ast.parse(source, filename=filename)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level > 0:
                if node.module:
                    found.append((node.lineno, node.module.split(".")[0]))
                else:
                    for alias in node.names:
                        found.append((node.lineno, alias.name.split(".")[0]))
            elif node.module == "src":
                for alias in node.names:
                    found.append((node.lineno, alias.name.split(".")[0]))
            elif node.module and node.module.startswith("src."):
                found.append((node.lineno, node.module.split(".")[1]))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("src."):
                    found.append((node.lineno, alias.name.split(".")[1]))
    return found


def _resolve_internal_imports(path: pathlib.Path) -> list[tuple[int, str]]:
    return _resolve_internal_imports_from_source(path.read_text(encoding="utf-8"), filename=str(path))


def test_no_lint_or_type_suppressions() -> None:
    violations: list[str] = []
    for path in _iter_python_files():
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            match = SUPPRESSION_PATTERN.search(line)
            if match:
                rel = path.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{lineno}: forbidden suppression token {match.group(0)!r}")
    assert not violations, "Lint/type suppressions are forbidden:\n" + "\n".join(violations)


def test_no_hash_comments() -> None:
    violations: list[str] = []
    for path in _iter_python_files():
        text = path.read_text(encoding="utf-8")
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                if tok.start == (1, 0) and tok.string.startswith("#!"):
                    continue
                rel = path.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{tok.start[0]}: forbidden comment {tok.string!r}")
    assert not violations, "Inline/block # comments are forbidden (move constraints to docs/decisions.md):\n" + "\n".join(
        violations
    )


def test_module_layer_import_boundaries() -> None:
    violations: list[str] = []
    src_dir = REPO_ROOT / "src"
    for path in sorted(src_dir.glob("*.py")):
        module = path.stem
        if module == "__init__":
            continue
        for lineno, target in _resolve_internal_imports(path):
            if module in LAYER_0_LEAF and target != module:
                violations.append(
                    f"src/{module}.py:{lineno}: leaf module '{module}' must not import 'src.{target}'"
                )
            elif module in LAYER_1_JOBS and target in LAYER_2_APP:
                violations.append(
                    f"src/{module}.py:{lineno}: collector/report module '{module}' must not import 'src.{target}'"
                )
    assert not violations, "Cross-layer import violations:\n" + "\n".join(violations)


def test_all_src_modules_import_cleanly() -> None:
    modules = (
        "src.database",
        "src.api",
        "src.market_report",
        "src.enrich_subtitles",
        "src.snapshot",
        "src.targeted_snapshot",
        "src.sealed_snapshot",
        "src.main",
    )
    for mod in modules:
        importlib.import_module(mod)


def test_sealed_snapshot_route_precedes_product_id_route() -> None:
    from src import main as main_mod

    paths = [getattr(route, "path", None) for route in main_mod.app.routes]
    assert "/api/sealed/snapshot" in paths
    assert "/api/sealed/{product_id}" in paths
    assert paths.index("/api/sealed/snapshot") < paths.index("/api/sealed/{product_id}")


def test_internal_import_resolver_catches_all_spellings() -> None:
    samples = (
        "from src.main import app",
        "import src.main",
        "import src.main as m",
        "from . import main",
        "from src import main",
        "from src import main as m",
    )
    for sample in samples:
        targets = [target for _lineno, target in _resolve_internal_imports_from_source(sample)]
        assert targets == ["main"], f"Failed to detect internal import spelling: {sample!r}"


def test_dotenv_loads_before_module_level_env_reads(tmp_path: pathlib.Path) -> None:
    repo_copy = tmp_path / "repo"
    pkg_dir = repo_copy / "src"
    pkg_dir.mkdir(parents=True)
    for filename in (
        "__init__.py",
        "database.py",
        "api.py",
        "market_report.py",
        "snapshot.py",
        "targeted_snapshot.py",
        "sealed_snapshot.py",
    ):
        shutil.copy2(REPO_ROOT / "src" / filename, pkg_dir / filename)

    custom_db = tmp_path / "custom.db"
    custom_base = "https://example.test"
    (repo_copy / ".env").write_text(
        f"LORCANA_DB_PATH={custom_db}\nRAPIDAPI_BASE_URL={custom_base}\n",
        encoding="utf-8",
    )
    foreign_cwd = tmp_path / "elsewhere"
    foreign_cwd.mkdir()

    base_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("LORCANA_DB_PATH", "RAPIDAPI_BASE_URL", "RAPIDAPI_HOST", "RAPIDAPI_KEY")
    }
    foreign_env = {**base_env, "PYTHONPATH": str(repo_copy)}
    code = (
        "import src.snapshot, src.targeted_snapshot, src.sealed_snapshot, "
        "src.database, src.api, src.market_report; "
        "print(src.database.DB_PATH); "
        "print(src.market_report.DB_PATH); "
        "print(src.api.BASE_URL)"
    )
    foreign_proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(foreign_cwd),
        env=foreign_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert foreign_proc.stdout.strip().splitlines() == [str(custom_db), str(custom_db), custom_base]

    override_env = {**foreign_env, "LORCANA_DB_PATH": "/override/path.db"}
    override_proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(foreign_cwd),
        env=override_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert override_proc.stdout.strip().splitlines() == [
        "/override/path.db",
        "/override/path.db",
        custom_base,
    ]
