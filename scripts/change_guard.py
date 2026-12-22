#!/usr/bin/env python3
"""Local source snapshots and candidate impact search; never modifies project code."""
from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIRS = ("core", "steps", "tools", "webui", "scripts", "tests", "docs", "api", "agent", "frontend", "workflow", "prompts", "flapper_render")
EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".vue", ".html", ".css", ".md", ".toml", ".ini", ".sql", ".sh", ".ps1"}
ROOT_FILES = {"AGENTS.md", "README.md", "pyproject.toml", "pytest.ini", "requirements.txt"}
EXCLUDE = {"node_modules", "__pycache__", ".git", ".venv", "venv", "dist", "build", ".pytest_cache", "work", "data"}
LABEL = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def files(root: Path) -> dict[str, bytes]:
    result = {}
    root_paths = {root / name for name in ROOT_FILES} | set(root.glob("*.py"))
    for path in sorted(root_paths):
        if path.is_file() and not path.is_symlink():
            result[path.name] = path.read_bytes()
    for name in DIRS:
        base = root / name
        if not base.is_dir() or base.is_symlink():
            continue
        for folder, dirs, names in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDE and not (Path(folder) / d).is_symlink())
            for item in sorted(names):
                path = Path(folder) / item
                if path.suffix.lower() in EXTENSIONS and not path.is_symlink():
                    result[path.relative_to(root).as_posix()] = path.read_bytes()
    return result


def guard_dir(root: Path) -> Path:
    return root / "work" / "change_guard"


def baseline_path(root: Path, name: str) -> Path:
    if not LABEL.fullmatch(name):
        raise ValueError("快照名只能包含字母、数字、下划线或连字符，且最多 64 字符")
    return guard_dir(root) / "snapshots" / (name + ".zip")


def snapshot(root: Path, name: str) -> tuple[Path, int]:
    path = baseline_path(root, name)
    content = files(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps({"version": 1, "files": {k: digest(v) for k, v in content.items()}}, ensure_ascii=False, indent=2))
        for key, value in content.items():
            z.writestr("files/" + key, value)
    return path, len(content)


def read_snapshot(root: Path, name: str) -> dict[str, bytes]:
    with zipfile.ZipFile(baseline_path(root, name)) as z:
        manifest = json.loads(z.read("manifest.json"))
        if manifest.get("version") != 1 or not isinstance(manifest.get("files"), dict):
            raise ValueError("不支持的快照格式")
        result = {}
        for path, expected in manifest["files"].items():
            if path.startswith("/") or ".." in Path(path).parts or "\\" in path:
                raise ValueError("快照包含非法路径")
            data = z.read("files/" + path)
            if digest(data) != expected:
                raise ValueError("快照校验失败: " + path)
            result[path] = data
        return result


def definitions(data: bytes) -> dict[str, str]:
    try:
        tree = ast.parse(data)
    except (SyntaxError, ValueError, UnicodeError):
        return {}
    result = {}

    def walk(nodes, prefix=""):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + node.name
                result[name] = digest(ast.dump(node, include_attributes=False).encode())
                if isinstance(node, ast.ClassDef):
                    walk(node.body, name + ".")
    walk(tree.body)
    return result


def candidate_matches(content: dict[str, bytes], terms: list[str], limit: int = 120) -> tuple[list[str], bool]:
    result = []
    for path, data in sorted(content.items()):
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            hits = [term for term in terms if term in line]
            if hits:
                result.append(f"{path}:{number}  [{', '.join(hits)}]")
                if len(result) >= limit:
                    return result, True
    return result, False


def render_report(before: dict[str, bytes], after: dict[str, bytes], name: str) -> str:
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    lines = [f"# 改动审查报告：{name}", "", f"纳入快照范围的变动文件：{len(changed)} 个。", "", "自动差异只能说明文本及语法变化，不能证明业务正确；须结合调用链、数据契约和测试人工审核。", ""]
    for path in changed:
        old, new = before.get(path), after.get(path)
        status = "新增" if old is None else "删除" if new is None else "修改"
        lines += [f"## {path}（{status}）", ""]
        if path.endswith(".py"):
            a, b = definitions(old or b""), definitions(new or b"")
            names = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
            lines += ["语法结构变化的函数/类：" + ("、".join(names) if names else "无可识别的函数或类变化（仍需检查模块级代码和语法错误）"), ""]
        old_text = (old or b"").decode("utf-8", errors="replace").splitlines()
        new_text = (new or b"").decode("utf-8", errors="replace").splitlines()
        diff = list(difflib.unified_diff(old_text, new_text, fromfile="修改前/" + path, tofile="修改后/" + path, lineterm=""))
        lines += ["完整文本差异：", "", "````diff", *diff, "````", "", "业务意图、调用方、输入与产物契约、下游和展示影响、测试结果：待审查者逐项填写。", ""]
    if not changed:
        lines += ["快照范围内没有检测到变化。", ""]
    lines += ["## 审查结论", "", "- 修改前影响评估与具体调用方：待填写", "- 输入、落盘、下游、展示及双仓差异：待填写", "- 实际执行的检查、结果及未覆盖风险：待填写", "- 自审或独立审查、已发现问题与处理：待填写", "", "范围限制：仅扫描指定源码目录和文件扩展名，不扫描 data、配置数据、缓存及依赖目录；动态调用和隐式依赖不能由本工具保证发现。", ""]
    return "\n".join(lines)


def verify(root: Path, paths: list[str], tests: list[str]) -> int:
    selected = []
    for name in paths:
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.suffix != ".py":
            raise ValueError("检查文件必须是仓库内现有 Python 文件: " + name)
        ast.parse(path.read_bytes(), filename=name)
        selected.append(name)
    if selected:
        print("Python 语法检查通过：", ", ".join(selected), flush=True)
        try:
            rc = subprocess.run(["ruff", "check", "--no-cache", "--select", "E9,F63,F7,F82", *selected], cwd=root, check=False).returncode
        except FileNotFoundError:
            print("未安装 Ruff，静态检查未执行。", flush=True)
            rc = 0
        if rc:
            return rc
    if tests:
        for test in tests:
            raw = test.split("::", 1)[0]
            path = (root / raw).resolve()
            if test.startswith("-") or not path.is_relative_to(root / "tests") or not path.is_file() or not path.name.startswith("test_") or path.suffix != ".py":
                raise ValueError("仅允许明确指定 tests/ 下的 test_*.py 测试: " + test)
        with tempfile.TemporaryDirectory(prefix="change_guard_") as tmp:
            return subprocess.run([sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "--basetemp", str(Path(tmp) / "pytest"), *tests], cwd=root, check=False).returncode
    print("未指定测试；测试未执行。", flush=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="本地源码快照、影响候选检索和改动对照；不调用网络或模型")
    parser.add_argument("--root", type=Path, default=ROOT, help="仓库根目录")
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot", help="修改前建立源码快照")
    snap.add_argument("name")
    impact = sub.add_parser("impact", help="搜索符号、路径、配置键等候选引用")
    impact.add_argument("terms", nargs="+")
    impact.add_argument("--limit", type=int, default=120)
    report = sub.add_parser("report", help="对比快照并生成完整文本差异")
    report.add_argument("name")
    report.add_argument("--output", action="store_true", help="保存到本地 work/change_guard/reports")
    check = sub.add_parser("verify", help="对明确指定的 Python 文件和测试执行验证")
    check.add_argument("--files", nargs="*", default=[])
    check.add_argument("--tests", nargs="*", default=[])
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "snapshot":
            path, count = snapshot(root, args.name)
            print(f"快照已保存：{path}（{count} 个源码文件）")
        elif args.command == "impact":
            if args.limit < 1 or any(not t.strip() for t in args.terms):
                raise ValueError("搜索词不能为空，limit 必须大于 0")
            matches, truncated = candidate_matches(files(root), args.terms, args.limit)
            print("\n".join(matches) or "未发现文本匹配。")
            print(f"候选命中 {len(matches)} 条" + ("（已截断，请缩小范围或提高 --limit）" if truncated else "") + "；仅供人工核查，不代表完整调用关系。")
        elif args.command == "report":
            body = render_report(read_snapshot(root, args.name), files(root), args.name)
            if args.output:
                directory = guard_dir(root) / "reports"
                directory.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".md", prefix=args.name + "-", dir=directory, delete=False) as f:
                    f.write(body)
                    print(f"报告已保存：{f.name}")
            else:
                print(body)
        else:
            return verify(root, args.files, args.tests)
    except (OSError, ValueError, SyntaxError, zipfile.BadZipFile, KeyError) as exc:
        print(f"检查失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
