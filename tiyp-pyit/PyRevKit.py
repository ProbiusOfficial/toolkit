#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PyRevKit
Python 逆向综合工具：GUI + CLI

用法:
    python PyRevKit.py                              # 启动 GUI
    python PyRevKit.py sample.pyc -o out/           # 处理 pyc
    python PyRevKit.py target.exe -o out/ --all     # 解包并全量反编译 exe
    python PyRevKit.py --check                      # 检测引擎环境
    python PyRevKit.py x.pyc --engine pycdc         # 指定反编译引擎
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

# Windows 控制台默认 GBK，强制使用 UTF-8 避免中文乱码
if sys.platform == "win32":
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from pyrevkit_core import check_environment, format_environment, process_file


def print_result(res: Dict[str, Any]) -> None:
    """CLI 结果打印。"""
    if res.get("type") == "exe":
        if not res.get("success"):
            print(f"[x] 解包失败: {res.get('error')}")
            return
        print(f"[+] PyInstaller 解包成功")
        print(f"    输出目录: {res.get('extracted_dir')}")
        print(f"    入口点:   {', '.join(res.get('entry_points', []))}")
        resolved = res.get('resolved_modules', [])
        if resolved:
            print(f"    自动解析引用: {', '.join(resolved)}")
        print(f"    处理模块数: {len(res.get('results', []))}")
        for r in res.get("results", []):
            bp = r.get("best_py")
            if bp:
                status = "OK" if bp.get("success") and not bp.get("hard_broken") else "PARTIAL"
                print(f"    [{status}] {r['path']}")
                print(f"          -> {bp.get('engine')}: {bp.get('output')}")
                if bp.get("warning"):
                    print(f"          warning: {bp.get('warning')[:120]}")
            else:
                print(f"    [FAIL] {r['path']}")
    elif res.get("type") in ("pyc", "headless_pyc"):
        print(f"[+] 文件: {res.get('path')}")
        info = res.get("info", {})
        if info.get("version"):
            print(f"    Python 版本: {info['version'][0]}.{info['version'][1]}")
        bp = res.get("best_py")
        if bp:
            status = "OK" if bp.get("success") and not bp.get("hard_broken") else "PARTIAL"
            print(f"    [{status}] 反编译 -> {bp.get('engine')}: {bp.get('output')}")
            if bp.get("warning"):
                print(f"          warning: {bp.get('warning')[:120]}")
        else:
            print("    [FAIL] 反编译失败")
        for o in res.get("outputs", []):
            if o.get("engine") in ("xdis", "strings") and o.get("success"):
                print(f"    [INFO] {o['engine']} 报告: {o.get('output')}")
    else:
        print(f"[x] 无法处理: {res.get('error', '未知类型')}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="PyRevKit",
        description="Python 逆向综合工具：pyc 修复/反编译/反汇编、PyInstaller 解包",
    )
    parser.add_argument("files", nargs="*", help="待处理的 .pyc / .exe / 文件夹")
    parser.add_argument("-o", "--output", default="pyrevkit_out", help="输出目录")
    parser.add_argument("--all", action="store_true", help="全量反编译 PyInstaller 内所有模块")
    parser.add_argument("--engine", choices=["auto", "pycdc", "uncompyle6", "decompyle3", "pylingual"], default="auto", help="指定反编译引擎")
    parser.add_argument("--pylingual", action="store_true", default=False, help="pycdc 不完整时自动调用本地 PyLingual 兜底（3.11+ 推荐）")
    parser.add_argument("--pylingual-full", action="store_true", default=False, help="PyLingual 使用完整 AI 模型（默认快速模式 --trust-lnotab）")
    parser.add_argument("--check", action="store_true", help="检测引擎环境")
    parser.add_argument("--gui", action="store_true", help="强制启动 GUI")
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.check:
        print(format_environment(check_environment()))
        return 0

    # 无文件参数且未要求 GUI -> 启动 GUI
    if not args.files and not args.gui:
        try:
            from pyrevkit_gui import main as gui_main

            gui_main()
            return 0
        except Exception as e:
            print(f"GUI 启动失败: {e}")
            parser.print_help()
            return 1

    # 强制 GUI
    if args.gui:
        try:
            from pyrevkit_gui import main as gui_main

            gui_main()
            return 0
        except Exception as e:
            print(f"GUI 启动失败: {e}")
            return 1

    # CLI 模式
    out_dir = args.output
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    exit_code = 0

    for src in args.files:
        src_path = Path(src)
        if not src_path.exists():
            print(f"[x] 文件不存在: {src}")
            exit_code = 1
            continue
        print(f"\n[>] 处理: {src}")
        res = process_file(
            str(src_path.resolve()),
            out_dir,
            engine=args.engine,
            all_modules=args.all,
            use_pylingual=args.pylingual,
            pylingual_fast=not args.pylingual_full,
        )
        print_result(res)
        if not res.get("success") and res.get("type") not in ("pyc", "headless_pyc"):
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
