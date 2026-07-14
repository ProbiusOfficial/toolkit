#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PyRevKit 打包脚本
生成可在其他 Windows 机器上开箱即用的独立程序。

默认生成 one-dir（文件夹形式，启动快、杀软误报低）。
如需单文件 exe，可修改 ONE_FILE = True。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

# 配置
ONE_FILE = False
APP_NAME = "PyRevKit"
WORK_PATH = Path("build")
DIST_PATH = Path("dist")


def clean():
    """清理旧的构建产物。"""
    for p in [WORK_PATH, DIST_PATH]:
        if p.exists():
            shutil.rmtree(p)
            print(f"[*] 清理 {p}")


def get_tkdnd_dir() -> str:
    """找到 tkinterdnd2 的 tkdnd 运行时目录，用于打包。"""
    try:
        import tkinterdnd2
        base = Path(tkinterdnd2.__file__).parent
        # tkinterdnd2 目录下通常有 tkdnd/<平台>/ 子目录
        for candidate in [base / "tkdnd", base]:
            if candidate.exists():
                return str(candidate)
    except Exception as e:
        print(f"[!] 未找到 tkinterdnd2: {e}")
    return ""


def build():
    clean()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        "--name",
        APP_NAME,
        "--noconsole",
        "--hidden-import",
        "pyrevkit_core",
        "--hidden-import",
        "pyrevkit_gui",
        "--hidden-import",
        "ttkbootstrap",
        "--hidden-import",
        "tkinterdnd2",
        "--collect-data",
        "ttkbootstrap",
        "--add-data",
        f"tools{os.pathsep}tools",
    ]

    if ONE_FILE:
        cmd.append("--onefile")
    else:
        cmd.append("--onedir")

    # 包含 tkinterdnd2 的 tkdnd 运行时
    tkdnd_dir = get_tkdnd_dir()
    if tkdnd_dir:
        cmd.extend(["--add-data", f"{tkdnd_dir}{os.pathsep}tkdnd"])

    cmd.append("PyRevKit.py")

    print("[*] 执行:", " ".join(cmd))
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print("[x] PyInstaller 打包失败")
        sys.exit(1)

    # 复制说明文档到输出目录
    for doc in ["README.md", "requirements.txt"]:
        src = Path(doc)
        if src.exists():
            dst = DIST_PATH / APP_NAME / doc
            shutil.copy(src, dst)
            print(f"[*] 复制 {doc} -> {dst}")

    # 最终产物路径
    if ONE_FILE:
        exe = DIST_PATH / f"{APP_NAME}.exe"
        print(f"[+] 打包完成: {exe}")
    else:
        exe = DIST_PATH / APP_NAME / f"{APP_NAME}.exe"
        zip_path = DIST_PATH / f"{APP_NAME}.zip"
        shutil.make_archive(str(DIST_PATH / APP_NAME), "zip", root_dir=DIST_PATH / APP_NAME)
        print(f"[+] 打包完成: {exe}")
        print(f"[+] 便携压缩包: {zip_path}")


if __name__ == "__main__":
    build()
