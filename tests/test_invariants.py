"""Structural invariant tests enforcing cstack code quality guardrails."""

import ast
import configparser
import importlib
import io
import ipaddress
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tokenize
import tomllib
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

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
LAYER_2_APP = {"main"}

PRIVATE_IPV4_NETWORKS = (
    ipaddress.IPv4Network((10 << 24, 8)),
    ipaddress.IPv4Network(((172 << 24) | (16 << 16), 12)),
    ipaddress.IPv4Network(((192 << 24) | (168 << 16), 16)),
    ipaddress.IPv4Network(((100 << 24) | (64 << 16), 10)),
)
IPV4_CANDIDATE_PATTERN = re.compile(r"(?<![0-9A-Za-z_.])(\d{1,3}(?:\.\d{1,3}){3})(?![0-9A-Za-z_.])")
TAILNET_DOMAIN_PATTERN = re.compile(
    r"(?<![a-z0-9.-])\.?[a-z0-9-]+(?:\.[a-z0-9-]+)*\." + "ts" + r"\." + r"net\b",
    re.IGNORECASE,
)
HOME_PATH_PATTERN = re.compile(r"(?<![A-Za-z0-9_.-])/" + "(?:Users|home)" + r"/[A-Za-z0-9._-]+")

CLAIMS_DOMAIN_CONSTANTS: tuple[tuple[str, str], ...] = (
    ("src/database.py", "DEFAULT_DAILY_API_LIMIT"),
    ("src/snapshot.py", "DAILY_CALL_BUDGET"),
    ("src/targeted_snapshot.py", "DEFAULT_BUDGET"),
    ("src/sealed_snapshot.py", "DEFAULT_BUDGET"),
    ("src/market_report.py", "MIN_PRICE"),
    ("src/market_report.py", "MAX_PRICE"),
)
DECISIONS_TOKEN_PATTERN = re.compile(
    r"(?P<module>(?<![A-Za-z0-9_./-])src/[A-Za-z0-9_/]+\.py(?!(?:\.[A-Za-z0-9_]|[A-Za-z0-9_/-])))"
    r"|(?P<const>(?<![A-Za-z0-9_])[A-Z][A-Z0-9_]*)\s*(?<![=!<>:])=(?!=)\s*"
    r"(?P<value>[+-]?\d+(?:[_,]\d+)*(?:\.\d+(?:_\d+)*)?)(?!(?:\.\d|[0-9A-Za-z_]))"
)


def _iter_python_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for dirname in GUARDED_DIRS:
        base = REPO_ROOT / dirname
        if base.is_dir():
            files.extend(sorted(base.rglob("*.py")))
    return files


def _resolve_internal_imports_from_source(
    source: str,
    filename: str = "<memory>",
    package_parts: tuple[str, ...] = (),
) -> list[tuple[int, str]]:
    tree = ast.parse(source, filename=filename)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = node.level - 1
                if up > len(package_parts):
                    continue
                base = package_parts if up == 0 else package_parts[:-up]
                if node.module:
                    resolved = base + tuple(node.module.split("."))
                    found.append((node.lineno, resolved[0]))
                else:
                    for alias in node.names:
                        resolved = base + tuple(alias.name.split("."))
                        found.append((node.lineno, resolved[0]))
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


def _resolve_internal_imports(
    path: pathlib.Path,
    package_parts: tuple[str, ...] = (),
) -> list[tuple[int, str]]:
    return _resolve_internal_imports_from_source(
        path.read_text(encoding="utf-8"),
        filename=str(path),
        package_parts=package_parts,
    )


def _iter_tracked_files() -> list[pathlib.Path]:
    proc = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        check=True,
    )
    entries = [raw.decode("utf-8") for raw in proc.stdout.split(b"\x00") if raw]
    return [REPO_ROOT / rel for rel in sorted(entries)]


def _find_private_network_or_local_path_violations(text: str, rel_path: str) -> list[str]:
    violations: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in IPV4_CANDIDATE_PATTERN.finditer(line):
            candidate = match.group(1)
            try:
                addr = ipaddress.IPv4Address(candidate)
            except ValueError:
                continue
            if any(addr in network for network in PRIVATE_IPV4_NETWORKS):
                violations.append(f"{rel_path}:{lineno}: private/CGNAT IPv4 address {candidate!r}")
        for match in TAILNET_DOMAIN_PATTERN.finditer(line):
            violations.append(f"{rel_path}:{lineno}: Tailnet domain {match.group(0)!r}")
        for match in HOME_PATH_PATTERN.finditer(line):
            violations.append(f"{rel_path}:{lineno}: workstation home path {match.group(0)!r}")
    return violations


def _is_truthy_mypy_flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "on"}
    return False


def _find_shadowing_mypy_config_violations(repo_root: pathlib.Path) -> list[str]:
    violations: list[str] = []
    for name in ("mypy.ini", ".mypy.ini"):
        if (repo_root / name).exists():
            violations.append(f"{name} shadows pyproject.toml [tool.mypy] configuration")
    setup_cfg = repo_root / "setup.cfg"
    if setup_cfg.is_file():
        parser = configparser.RawConfigParser(strict=False)
        parser.read_string(setup_cfg.read_text(encoding="utf-8", errors="replace"))
        if any(section == "mypy" or section.startswith("mypy-") for section in parser.sections()):
            violations.append("setup.cfg defines [mypy] section shadowing pyproject.toml [tool.mypy]")
    return violations


def _find_mypy_ignore_missing_imports_violations(
    pyproject_data: dict[str, object],
    repo_root: pathlib.Path | None = None,
) -> list[str]:
    violations: list[str] = []
    if repo_root is not None:
        violations.extend(_find_shadowing_mypy_config_violations(repo_root))
    tool = pyproject_data.get("tool")
    if not isinstance(tool, dict):
        violations.append("pyproject.toml is missing [tool.mypy] configuration")
        return violations
    mypy_cfg = tool.get("mypy")
    if not isinstance(mypy_cfg, dict):
        violations.append("pyproject.toml is missing [tool.mypy] configuration")
        return violations
    if _is_truthy_mypy_flag(mypy_cfg.get("ignore_missing_imports")):
        violations.append("[tool.mypy] must not set ignore_missing_imports = true")
    overrides = mypy_cfg.get("overrides")
    if isinstance(overrides, list):
        for idx, entry in enumerate(overrides):
            if isinstance(entry, dict) and _is_truthy_mypy_flag(entry.get("ignore_missing_imports")):
                module = entry.get("module", "<unspecified>")
                violations.append(
                    f"[tool.mypy.overrides[{idx}]] (module={module!r}) must not set ignore_missing_imports = true"
                )
    return violations


def _find_layer_import_violations(src_dir: pathlib.Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(src_dir.rglob("*.py")):
        rel = path.relative_to(src_dir)
        rel_display = (pathlib.Path("src") / rel).as_posix()
        package_parts = rel.parts[:-1]
        top_module = rel.parts[0] if len(rel.parts) > 1 else path.stem
        for lineno, target in _resolve_internal_imports(path, package_parts=package_parts):
            if top_module in LAYER_0_LEAF and target != top_module:
                violations.append(
                    f"{rel_display}:{lineno}: leaf module '{top_module}' must not import 'src.{target}'"
                )
            elif top_module not in LAYER_2_APP and target in LAYER_2_APP:
                violations.append(
                    f"{rel_display}:{lineno}: non-app module '{top_module}' must not import 'src.{target}'"
                )
    return violations


def _extract_numeric_literal(node: ast.expr) -> Decimal | None:
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return Decimal(value)
        if isinstance(value, float) and math.isfinite(value):
            return Decimal(str(value))
        return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _extract_numeric_literal(node.operand)
        if operand is None:
            return None
        return -operand if isinstance(node.op, ast.USub) else operand
    return None


def _extract_module_numeric_constants(source: str, filename: str = "<memory>") -> dict[str, Decimal]:
    tree = ast.parse(source, filename=filename)
    constants: dict[str, Decimal] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            value = _extract_numeric_literal(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if value is None:
                        constants.pop(target.id, None)
                    else:
                        constants[target.id] = value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            value = _extract_numeric_literal(node.value)
            if value is None:
                constants.pop(node.target.id, None)
            else:
                constants[node.target.id] = value
    return constants


def _extract_documented_module_constants(decisions_text: str) -> dict[tuple[str, str], list[Decimal]]:
    bindings: dict[tuple[str, str], list[Decimal]] = {}
    current_module: str | None = None
    for line in decisions_text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith(("#", "- ", "* ", "|")):
            current_module = None
        for match in DECISIONS_TOKEN_PATTERN.finditer(line):
            module = match.group("module")
            if module is not None:
                current_module = module
                continue
            if current_module is None:
                continue
            const_name = match.group("const")
            raw_value = match.group("value")
            if const_name is None or raw_value is None:
                continue
            normalized = raw_value.replace("_", "").replace(",", "")
            try:
                parsed_value = Decimal(normalized)
            except InvalidOperation:
                continue
            bindings.setdefault((current_module, const_name), []).append(parsed_value)
    return bindings


def _find_claims_constant_doc_violations(
    repo_root: pathlib.Path,
    tracked_constants: Sequence[tuple[str, str]] = CLAIMS_DOMAIN_CONSTANTS,
) -> list[str]:
    decisions_path = repo_root / "docs" / "decisions.md"
    if not decisions_path.is_file():
        return ["docs/decisions.md is missing"]

    documented = _extract_documented_module_constants(decisions_path.read_text(encoding="utf-8"))
    constants_by_module: dict[str, dict[str, Decimal]] = {}
    violations: list[str] = []

    for rel_path, const_name in tracked_constants:
        module_path = repo_root / rel_path
        if not module_path.is_file():
            violations.append(f"{rel_path}: claims module file is missing")
            continue
        if rel_path not in constants_by_module:
            constants_by_module[rel_path] = _extract_module_numeric_constants(
                module_path.read_text(encoding="utf-8"),
                filename=str(module_path),
            )
        actual = constants_by_module[rel_path].get(const_name)
        if actual is None:
            violations.append(f"{rel_path}: missing numeric module-level constant {const_name!r}")
            continue
        doc_values = documented.get((rel_path, const_name), [])
        if not doc_values:
            violations.append(
                f"{rel_path}: {const_name} = {actual} is not documented with its module and value in docs/decisions.md"
            )
            continue
        mismatched = [str(val) for val in doc_values if val != actual]
        if mismatched:
            violations.append(
                f"{rel_path}: {const_name} = {actual} diverges from docs/decisions.md (documented: {', '.join(mismatched)})"
            )

    return violations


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


def test_no_private_network_or_local_paths() -> None:
    tracked_files = _iter_tracked_files()
    assert tracked_files, "Expected tracked repository files from git ls-files"
    violations: list[str] = []
    for path in tracked_files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        if path.is_symlink():
            violations.extend(_find_private_network_or_local_path_violations(str(path.readlink()), rel))
            continue
        if not path.is_file():
            continue
        raw = path.read_bytes()
        if b"\x00" in raw:
            continue
        text = raw.decode("utf-8", errors="replace")
        violations.extend(_find_private_network_or_local_path_violations(text, rel))
    assert not violations, "Private network metadata or local workstation paths are forbidden:\n" + "\n".join(
        violations
    )


def test_private_network_and_local_path_detector_catches_leaks() -> None:
    rfc1918_192 = str(ipaddress.IPv4Address((192 << 24) | (168 << 16) | 1))
    rfc1918_10 = str(ipaddress.IPv4Address((10 << 24) | 1))
    rfc1918_172 = str(ipaddress.IPv4Address((172 << 24) | (16 << 16) | 1))
    cgnat_low = str(ipaddress.IPv4Address((100 << 24) | (64 << 16) | 1))
    cgnat_high = str(ipaddress.IPv4Address((100 << 24) | (127 << 16) | 1))
    tailnet_host = "box.tail0000." + "ts" + "." + "net"
    mac_home = "/" + "Users" + "/demo/project"
    linux_home = "/" + "home" + "/demo/project"

    for sample in (
        f"host={rfc1918_192}",
        f"http://{rfc1918_10}:8000",
        f"db={rfc1918_172}",
        f"peer={cgnat_low}",
        f"peer={cgnat_high}",
        f"https://{tailnet_host}:8443",
        f"cwd={mac_home}",
        f"file://{linux_home}/app.py",
    ):
        found = _find_private_network_or_local_path_violations(sample, "fixture.txt")
        assert len(found) == 1, f"Expected violation for {sample!r}, got {found!r}"

    safe_doc_ip = str(ipaddress.IPv4Address((192 << 24) | (2 << 8) | 1))
    outside_cgnat = str(ipaddress.IPv4Address((100 << 24) | (128 << 16) | 1))
    for safe_sample in (
        "bind 127.0.0.1:8000 and 0.0.0.0:8000",
        f"doc ip {safe_doc_ip} and public {outside_cgnat}",
        "version v" + ".".join(map(str, (10, 1, 2, 3))),
        "https://example.org/home/dashboard",
        "api /users/42",
        "prose mentioning `.ts." + "net` and `/" + "Users/` or `/" + "home/` prefixes",
    ):
        assert _find_private_network_or_local_path_violations(safe_sample, "fixture.txt") == [], (
            f"Unexpected violation for safe sample {safe_sample!r}"
        )


def test_mypy_does_not_ignore_missing_imports() -> None:
    pyproject_path = REPO_ROOT / "pyproject.toml"
    pyproject_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    violations = _find_mypy_ignore_missing_imports_violations(pyproject_data, repo_root=REPO_ROOT)
    assert not violations, "Weakened mypy configuration is forbidden:\n" + "\n".join(violations)


def test_mypy_config_validator_rejects_ignore_missing_imports(tmp_path: pathlib.Path) -> None:
    for bad_value in ("true", '"true"', '"True"', '"1"', '"yes"', '"on"', "1"):
        top_level_bad = tomllib.loads(f"[tool.mypy]\nignore_missing_imports = {bad_value}\n")
        assert _find_mypy_ignore_missing_imports_violations(top_level_bad), (
            f"Expected violation for ignore_missing_imports = {bad_value}"
        )

    for bad_override_value in ("true", '"true"', '"yes"', "1"):
        override_bad = tomllib.loads(
            '[tool.mypy]\npython_version = "3.11"\n[[tool.mypy.overrides]]\n'
            f'module = ["external.*"]\nignore_missing_imports = {bad_override_value}\n'
        )
        assert _find_mypy_ignore_missing_imports_violations(override_bad), (
            f"Expected override violation for ignore_missing_imports = {bad_override_value}"
        )

    missing_section = tomllib.loads("[tool.ruff]\nline-length = 110\n")
    assert _find_mypy_ignore_missing_imports_violations(missing_section)

    strict_ok = tomllib.loads(
        '[tool.mypy]\npython_version = "3.11"\nignore_missing_imports = false\n'
        '[[tool.mypy.overrides]]\nmodule = ["tests.*"]\nignore_missing_imports = "false"\n'
    )
    assert _find_mypy_ignore_missing_imports_violations(strict_ok, repo_root=tmp_path) == []

    for shadow_file, content in (
        ("mypy.ini", "[mypy]\nignore_missing_imports = True\n"),
        (".mypy.ini", "[mypy]\nignore_missing_imports = True\n"),
        ("setup.cfg", "[mypy]\nignore_missing_imports = True\n"),
    ):
        shadow_dir = tmp_path / shadow_file.replace(".", "_")
        shadow_dir.mkdir()
        (shadow_dir / shadow_file).write_text(content, encoding="utf-8")
        assert _find_mypy_ignore_missing_imports_violations(strict_ok, repo_root=shadow_dir), (
            f"Expected shadowing config violation for {shadow_file}"
        )


def test_module_layer_import_boundaries() -> None:
    violations = _find_layer_import_violations(REPO_ROOT / "src")
    assert not violations, "Cross-layer import violations:\n" + "\n".join(violations)


def test_module_layer_import_boundaries_traverses_nested_subpackages(tmp_path: pathlib.Path) -> None:
    src_dir = tmp_path / "src"
    (src_dir / "database" / "sub").mkdir(parents=True)
    (src_dir / "market_report").mkdir(parents=True)
    (src_dir / "nested").mkdir(parents=True)
    (src_dir / "main").mkdir(parents=True)

    (src_dir / "database" / "helpers.py").write_text("from . import sub\n", encoding="utf-8")
    (src_dir / "database" / "sub" / "bad.py").write_text("from ... import api\n", encoding="utf-8")
    (src_dir / "market_report" / "leak.py").write_text("from ..main import app\n", encoding="utf-8")
    (src_dir / "nested" / "leak.py").write_text("from src.main import app\n", encoding="utf-8")
    (src_dir / "main" / "routes.py").write_text("from src.database import init_db\n", encoding="utf-8")

    violations = _find_layer_import_violations(src_dir)
    assert len(violations) == 3, f"Expected 3 nested violations, got: {violations!r}"
    assert any("src/database/sub/bad.py:1" in v for v in violations)
    assert any("src/market_report/leak.py:1" in v for v in violations)
    assert any("src/nested/leak.py:1" in v for v in violations)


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


def test_claims_domain_constants_pinned_to_decisions() -> None:
    violations = _find_claims_constant_doc_violations(REPO_ROOT)
    assert not violations, "Claims-path domain constants diverged from docs/decisions.md:\n" + "\n".join(
        violations
    )


def test_claims_domain_constants_validator_detects_drift(tmp_path: pathlib.Path) -> None:
    src_dir = tmp_path / "src"
    docs_dir = tmp_path / "docs"
    src_dir.mkdir()
    docs_dir.mkdir()

    tracked = (
        ("src/alpha.py", "QUOTA"),
        ("src/beta.py", "QUOTA"),
        ("src/pricing.py", "FLOOR"),
        ("src/pricing.py", "CEILING"),
    )

    (src_dir / "alpha.py").write_text("QUOTA = 42\n", encoding="utf-8")
    (src_dir / "beta.py").write_text("QUOTA: int = 7\n", encoding="utf-8")
    (src_dir / "pricing.py").write_text("FLOOR = 1.5\nCEILING = 5_000.0\n", encoding="utf-8")
    (docs_dir / "decisions.md").write_text(
        "- **Quotas:** `src/alpha.py` (`QUOTA = 42`) and `src/beta.py` (`QUOTA = 7`).\n"
        "- **Pricing (`src/pricing.py`):** `FLOOR = 1.5` and `CEILING = 5,000`.\n",
        encoding="utf-8",
    )
    assert _find_claims_constant_doc_violations(tmp_path, tracked) == []

    (src_dir / "alpha.py").write_text("QUOTA = 43\n", encoding="utf-8")
    drift = _find_claims_constant_doc_violations(tmp_path, tracked)
    assert len(drift) == 1 and "src/alpha.py: QUOTA = 43 diverges" in drift[0]

    (src_dir / "alpha.py").write_text("QUOTA = 7\n", encoding="utf-8")
    (src_dir / "beta.py").write_text("QUOTA = 42\n", encoding="utf-8")
    swapped = _find_claims_constant_doc_violations(tmp_path, tracked)
    assert len(swapped) == 2
    assert any("src/alpha.py: QUOTA = 7 diverges" in v for v in swapped)
    assert any("src/beta.py: QUOTA = 42 diverges" in v for v in swapped)

    (src_dir / "alpha.py").write_text("QUOTA = 42\n", encoding="utf-8")
    (src_dir / "beta.py").write_text("QUOTA = 7\n", encoding="utf-8")
    (docs_dir / "decisions.md").write_text(
        "- **Quotas:** `src/alpha.py` (`QUOTA = 42`) and `src/beta.py` (`QUOTA = 7`).\n"
        "- **Stale:** `src/alpha.py` (`QUOTA = 99`).\n"
        "- **Pricing (`src/pricing.py`):** `FLOOR = 1.5`.\n",
        encoding="utf-8",
    )
    stale_and_missing = _find_claims_constant_doc_violations(tmp_path, tracked)
    assert len(stale_and_missing) == 2
    assert any("src/alpha.py: QUOTA = 42 diverges" in v for v in stale_and_missing)
    assert any("src/pricing.py: CEILING = 5000.0 is not documented" in v for v in stale_and_missing)

    (src_dir / "pricing.py").write_text("FLOOR = True\nCEILING = 5_000.0\n", encoding="utf-8")
    non_numeric = _find_claims_constant_doc_violations(tmp_path, tracked)
    assert any("src/pricing.py: missing numeric module-level constant 'FLOOR'" in v for v in non_numeric)

    (docs_dir / "decisions.md").unlink()
    assert _find_claims_constant_doc_violations(tmp_path, tracked) == ["docs/decisions.md is missing"]
