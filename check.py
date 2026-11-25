"""统一检查命令：依次跑 Ruff、Ruff Formatter、mypy、JS 语法检查和全部测试。

用法：python check.py
任何一项失败就打印那一项的完整输出并以非零码退出。
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run_step(title: str, argv: list[str]) -> bool:
    print(f"== {title} ==")
    proc = subprocess.run(
        argv,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    if output.strip():
        print(output.rstrip())
    if proc.returncode != 0:
        print(f"== {title} 失败（退出码 {proc.returncode}）==")
        return False
    print(f"== {title} 通过 ==")
    return True


def run_js_checks() -> bool:
    node = shutil.which("node")
    js_files = (
        sorted((ROOT / "web" / "js").glob("*.js"))
        if (ROOT / "web" / "js").is_dir()
        else []
    )
    if node is None:
        print("== JS 语法检查：未安装 Node，跳过 ==")
        return True
    if not js_files:
        print("== JS 语法检查：没有找到脚本文件，跳过 ==")
        return True
    for js in js_files:
        rel = js.relative_to(ROOT)
        if not run_step(f"node --check {rel}", [node, "--check", str(rel)]):
            return False
    return True


def main() -> int:
    steps: list[tuple[str, list[str]]] = [
        ("ruff check", [sys.executable, "-m", "ruff", "check", "."]),
        (
            "ruff format --check",
            [sys.executable, "-m", "ruff", "format", "--check", "."],
        ),
        ("mypy", [sys.executable, "-m", "mypy", "."]),
    ]
    for title, argv in steps:
        if not run_step(title, argv):
            return 1
    if not run_js_checks():
        return 1
    if not run_step("unittest", [sys.executable, "-m", "unittest", "discover"]):
        return 1
    print("全部检查通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
