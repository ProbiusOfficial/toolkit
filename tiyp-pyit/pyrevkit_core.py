#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PyRevKit Core
文件识别 / PyInstaller 解包 / pyc 头修复 / 反编译调度 / 反汇编兜底 / 字符串提取
"""

from __future__ import annotations

import argparse
import ast
import io
import marshal
import contextlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import warnings
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@contextlib.contextmanager
def _capture_stderr(log_path: Optional[str] = None):
    """临时重定向 stderr，避免 xdis 等库直接向控制台打印警告/回溯。"""
    old_stderr = sys.stderr
    if log_path:
        buf = open(log_path, "a", encoding="utf-8", errors="replace")
    else:
        buf = io.StringIO()
    sys.stderr = buf
    try:
        yield buf
    finally:
        sys.stderr = old_stderr
        if log_path:
            buf.close()

import xdis
from xdis import disassemble_file
from xdis.magics import magics, magicint2version
from xdis.unmarshal import load_code

# ---------------------------------------------------------------------------
# 常量：Magic / 版本 / 路径
# ---------------------------------------------------------------------------

PYINST_COOKIE_MAGIC = b"MEI\014\013\012\013\016"
PYINST20_COOKIE_SIZE = 24
PYINST21_COOKIE_SIZE = 24 + 64


def _build_magic_table() -> Dict[Tuple[int, int], Tuple[int, bytes, int]]:
    """
    返回 {(major, minor): (magic_int, magic_bytes, header_len)}。
    优先使用 xdis 内部标准 CPython 数据，对高频 CTF 版本兜底。
    """
    table: Dict[Tuple[int, int], Tuple[int, bytes, int]] = {}
    known_header_len = {
        (2, 7): 8,
        (3, 0): 8,
        (3, 1): 8,
        (3, 2): 8,
        (3, 3): 12,
        (3, 4): 12,
        (3, 5): 12,
        (3, 6): 12,
        (3, 7): 16,
        (3, 8): 16,
        (3, 9): 16,
        (3, 10): 16,
        (3, 11): 16,
        (3, 12): 16,
        (3, 13): 16,
        (3, 14): 16,
    }
    import re

    # 只取标准 CPython 版本字符串，如 "3.10"、"3.10.1"，排除 Graal/PyPy
    std_re = re.compile(r"^(\d+)\.(\d+)(?:\.\d+)?$")
    for ver_str, magic_bytes in magics.items():
        m = std_re.match(ver_str)
        if not m:
            continue
        major, minor = int(m.group(1)), int(m.group(2))
        magic_int = magic_bytes[1] << 8 | magic_bytes[0]
        hlen = known_header_len.get((major, minor), 16)
        # 同一 major.minor 保留最长标准版本串对应的数据；xdis 中越新的 patch 通常 magic 越新
        if (major, minor) not in table or magic_int > table[(major, minor)][0]:
            table[(major, minor)] = (magic_int, magic_bytes, hlen)

    # 兜底：确保文档中列出的高频版本存在
    fallback = {
        (2, 7): (62211, b"\x03\xf3\r\n", 8),
        (3, 3): (3180, b"\x9e\x0c\r\n", 12),
        (3, 4): (3310, b"\xee\x0c\r\n", 12),
        (3, 5): (3350, b"\x16\r\r\n", 12),
        (3, 6): (3379, b"3\r\r\n", 12),
        (3, 7): (3394, b"B\r\r\n", 16),
        (3, 8): (3413, b"U\r\r\n", 16),
        (3, 9): (3425, b"a\r\r\n", 16),
        (3, 10): (3439, b"o\r\r\n", 16),
        (3, 11): (3495, b"\xa7\r\r\n", 16),
        (3, 12): (3531, b"\xcb\r\r\n", 16),
        (3, 13): (3571, b"\xf3\r\r\n", 16),
        (3, 14): (3627, b"\x8b\x0e\r\n", 16),
    }
    for ver, info in fallback.items():
        table.setdefault(ver, info)
    return table


MAGIC_TABLE = _build_magic_table()


def get_tools_dir() -> Path:
    """工具二进制文件所在目录。"""
    return Path(__file__).resolve().parent / "tools"


def find_binary(name: str, verify: bool = False, timeout: int = 5) -> Optional[Path]:
    """在 tools/ 目录、Python Scripts 目录与 PATH 中查找可执行文件。
    verify=True 时会用 --help 简单验证该二进制可执行。"""
    py_dir = Path(sys.executable).parent
    major = sys.version_info.major
    minor = sys.version_info.minor
    search_bases = [
        get_tools_dir(),
        py_dir,
        py_dir / "Scripts",
        Path.home() / "AppData" / "Roaming" / "Python" / f"Python{major}{minor}" / "Scripts",
        Path.home() / ".local" / "bin",
    ]
    candidates: List[Path] = []
    for base in search_bases:
        cand = base / name
        if cand.exists():
            candidates.append(cand)
        cand = base / (name + ".exe")
        if cand.exists():
            candidates.append(cand)
    # PATH
    found = shutil.which(name)
    if found:
        candidates.append(Path(found))

    for cand in candidates:
        if not verify:
            return cand
        if _verify_binary(cand, timeout):
            return cand
    return None


def _verify_binary(path: Path, timeout: int = 5) -> bool:
    """用 --help 验证二进制可执行，避免下载的 exe 被系统拦截导致挂死。"""
    try:
        proc = subprocess.run(
            [str(path), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 文件识别
# ---------------------------------------------------------------------------


def detect_file(path: str) -> Dict[str, Any]:
    """
    识别文件类型。
    返回字典，至少包含：type 字段 ('pyc'|'pyinstaller'|'pe'|'unknown'),
    magic, version, header_len 等。
    """
    p = Path(path)
    if not p.exists():
        return {"type": "not_found", "path": str(p)}

    data = p.read_bytes()[:8]
    result: Dict[str, Any] = {"path": str(p), "size": p.stat().st_size}

    # PE / PyInstaller
    if data[:2] == b"MZ":
        result["type"] = "pe"
        result["is_pyinstaller"] = False
        cookie = _find_pyinstaller_cookie(p)
        if cookie:
            result["is_pyinstaller"] = True
            result["type"] = "pyinstaller"
            result["pyinstaller"] = cookie
        return result

    # 标准 pyc
    ver = guess_python_version(data[:4])
    if ver:
        result["type"] = "pyc"
        result["magic"] = data[:4]
        result["version"] = ver
        result["header_len"] = MAGIC_TABLE.get(ver, (0, data[:4], 16))[2]
        return result

    # 无头 marshal 数据：尝试按当前 magic 解析
    result["type"] = "unknown"
    if _is_marshal_code_object(p.read_bytes()):
        result["type"] = "headless_pyc"
        result["note"] = "可能的裸 marshal code object"
    return result


def _find_pyinstaller_cookie(p: Path) -> Optional[Dict[str, Any]]:
    """在 PE 文件末尾查找 PyInstaller cookie。"""
    data = p.read_bytes()
    pos = data.rfind(PYINST_COOKIE_MAGIC)
    if pos == -1:
        return None

    try:
        tail = data[pos + PYINST20_COOKIE_SIZE : pos + PYINST21_COOKIE_SIZE]
        is_21 = b"python" in tail.lower()
        if is_21:
            (magic, length, toc_offset, toc_len, pyver, pylibname) = struct.unpack(
                "!8sIIii64s", data[pos : pos + PYINST21_COOKIE_SIZE]
            )
        else:
            (magic, length, toc_offset, toc_len, pyver) = struct.unpack(
                "!8siiii", data[pos : pos + PYINST20_COOKIE_SIZE]
            )
        pymaj, pymin = (
            (pyver // 100, pyver % 100) if pyver >= 100 else (pyver // 10, pyver % 10)
        )
        return {
            "cookie_pos": pos,
            "version": "2.1+" if is_21 else "2.0",
            "python_version": (pymaj, pymin),
            "package_length": length,
            "toc_offset": toc_offset,
            "toc_length": toc_len,
        }
    except Exception:
        return None


def guess_python_version(magic: bytes) -> Optional[Tuple[int, int]]:
    """根据 pyc magic 前 2 字节反查 Python 版本。"""
    if len(magic) < 2:
        return None
    magic_int = magic[1] << 8 | magic[0]
    # 优先 xdis 内部映射
    ver_str = magicint2version.get(magic_int)
    if ver_str:
        parts = ver_str.split(".")
        if len(parts) >= 2:
            try:
                return int(parts[0]), int(parts[1])
            except ValueError:
                pass
    # 兜底查表
    for ver, (mi, mb, hl) in MAGIC_TABLE.items():
        if mb[:2] == magic[:2]:
            return ver
    return None


def _is_marshal_code_object(data: bytes) -> bool:
    """简单判断是否为 marshal 序列化的 code object。"""
    if not data:
        return False
    # Python3 marshal TYPE_CODE = 'c' (0x63)
    if data[0:1] != b"c":
        return False
    try:
        marshal.loads(data)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# pyc 头修复
# ---------------------------------------------------------------------------


def build_pyc_header(magic: bytes, header_len: int) -> bytes:
    """构造标准 pyc 文件头，时间戳/大小/hash 全部置 0。"""
    header = bytearray(magic)
    if header_len >= 8:
        header += b"\x00" * (header_len - 4)
    return bytes(header)


def repair_pyc_header(
    src: str, out_dir: str, preferred_version: Optional[Tuple[int, int]] = None
) -> List[Dict[str, Any]]:
    """
    修复无头/坏头 pyc。
    返回候选文件信息列表（按可信度排序），每个元素包含 out_path / version / score。
    """
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    data = Path(src).read_bytes()

    # 如果已经有合法头，直接返回原文件副本
    ver = guess_python_version(data[:4])
    if ver:
        dst = out_root / (Path(src).stem + f"_v{ver[0]}{ver[1]}.pyc")
        shutil.copy(src, dst)
        return [{"path": str(dst), "version": ver, "score": 1000, "source": "original"}]

    # 去掉可能的前缀：无头裸数据
    candidates: List[Dict[str, Any]] = []
    for ver, (magic_int, magic_bytes, header_len) in MAGIC_TABLE.items():
        header = build_pyc_header(magic_bytes, header_len)
        dst = out_root / (Path(src).stem + f"_v{ver[0]}{ver[1]}_repaired.pyc")
        dst.write_bytes(header + data)
        score = _score_pyc_candidate(str(dst), ver)
        if preferred_version and ver == preferred_version:
            score += 500
        candidates.append({"path": str(dst), "version": ver, "score": score, "source": "repaired"})

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates


def _score_pyc_candidate(path: str, ver: Tuple[int, int]) -> int:
    """
    对候选 pyc 打分：能否用 xdis 完整反汇编、opcode 是否合法、反汇编输出长度。
    """
    try:
        magic_int = MAGIC_TABLE[ver][0]
        with open(path, "rb") as f:
            _ = f.read(16)  # skip header
            with _capture_stderr():
                code = load_code(f, magic_int)
        if code is None:
            return -1000
        # 反汇编到内存测长度
        out = io.StringIO()
        with _capture_stderr():
            disassemble_file(path, outstream=out)
        length = len(out.getvalue())
        # 合法版本加分，新加分（错误版本通常会崩溃截断）
        return length + (ver[0] * 10 + ver[1])
    except Exception as e:
        return -1000


# ---------------------------------------------------------------------------
# 反编译引擎
# ---------------------------------------------------------------------------


def _safe_write(path: str, text: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8", errors="replace")


def _validate_python(text: str) -> Tuple[bool, str]:
    """用 ast.parse 粗略校验输出是否为合法 Python。"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(text)
        return True, ""
    except SyntaxError as e:
        return False, str(e)


def decompile_with_uncompyle6(pyc_path: str, out_path: str) -> Dict[str, Any]:
    result = {"engine": "uncompyle6", "success": False, "output": out_path, "error": ""}
    exe = find_binary("uncompyle6")
    if not exe:
        result["error"] = "未找到 uncompyle6 可执行文件"
        return result
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # uncompyle6 -o 期望目录，会在目录内生成同名 .py
            out_dir_p = Path(out_path).parent
            out_dir_p.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                [str(exe), "-o", str(out_dir_p), pyc_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            src_py = out_dir_p / (Path(pyc_path).stem + ".py")
            if src_py.exists():
                shutil.move(str(src_py), out_path)
            if Path(out_path).exists() and Path(out_path).stat().st_size > 0:
                text = Path(out_path).read_text(encoding="utf-8", errors="replace")
                ok, err = _validate_python(text)
                if ok:
                    result["success"] = True
                else:
                    result["error"] = f"语法校验失败: {err}"
            else:
                result["error"] = proc.stderr or proc.stdout or "empty output"
    except Exception as e:
        result["error"] = str(e)
    return result


def decompile_with_decompyle3(pyc_path: str, out_path: str) -> Dict[str, Any]:
    result = {"engine": "decompyle3", "success": False, "output": out_path, "error": ""}
    exe = find_binary("decompyle3")
    if not exe:
        result["error"] = "未找到 decompyle3 可执行文件"
        return result
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            out_dir_p = Path(out_path).parent
            out_dir_p.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                [str(exe), "-o", str(out_dir_p), pyc_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            src_py = out_dir_p / (Path(pyc_path).stem + ".py")
            if src_py.exists():
                shutil.move(str(src_py), out_path)
            if Path(out_path).exists() and Path(out_path).stat().st_size > 0:
                text = Path(out_path).read_text(encoding="utf-8", errors="replace")
                ok, err = _validate_python(text)
                if ok:
                    result["success"] = True
                else:
                    result["error"] = f"语法校验失败: {err}"
            else:
                result["error"] = proc.stderr or proc.stdout or "empty output"
    except Exception as e:
        result["error"] = str(e)
    return result


def decompile_with_pycdc(pyc_path: str, out_path: str, pycdc: Optional[Path] = None) -> Dict[str, Any]:
    result = {"engine": "pycdc", "success": False, "output": out_path, "error": ""}
    if pycdc is None:
        pycdc = find_binary("pycdc", verify=True)
    if not pycdc:
        result["error"] = "未找到可用的 pycdc 可执行文件（可能被系统拦截或不存在）"
        return result

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            proc = subprocess.run(
                [str(pycdc), pyc_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            text = proc.stdout or ""
            err = proc.stderr or ""
            # pycdc 可能在 stderr 输出警告但 stdout 仍有价值
            has_warning = (
                "WARNING" in text
                or "Unrecoverable" in text
                or "Unsupported opcode" in err
                or "Decompyle incomplete" in text
            )
            if text.strip():
                _safe_write(out_path, text)
                ok, parse_err = _validate_python(text)
                if ok and not has_warning:
                    result["success"] = True
                elif ok:
                    result["success"] = True
                    result["warning"] = err or "syntax_ok_but_warning"
                else:
                    # 伪代码级输出仍保留，标记为硬破损但 success=True（作为兜底）
                    result["success"] = True
                    result["hard_broken"] = True
                    result["warning"] = f"pseudo_code; ast error: {parse_err}; stderr: {err}"
            else:
                result["error"] = err or "empty output"
    except Exception as e:
        result["error"] = str(e)
    return result


# ---------------------------------------------------------------------------
# PyLingual 引擎（可选，需单独安装）
# ---------------------------------------------------------------------------


def _find_pylingual_cmd() -> Optional[List[str]]:
    """查找本机可用的 pylingual 调用方式，返回命令前缀 list 或 None。

    优先级：
      1. pylingual（PATH 中的可执行文件 / pip-installed entry point）
      2. python -m pylingual
      3. uvx pylingual（uv 一键运行）
      4. docker run remnux/pylingual（Docker 部署）
    """
    # 1) 直接命令
    if shutil.which("pylingual"):
        return ["pylingual"]

    # 2) python -m
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pylingual", "--help"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode in (0, 1):
            return [sys.executable, "-m", "pylingual"]
    except Exception:
        pass

    # 3) uvx（uv 的即用模式，自动拉取）
    if shutil.which("uvx"):
        try:
            proc = subprocess.run(
                ["uvx", "--from", "pylingual", "pylingual", "--help"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode in (0, 1):
                return ["uvx", "--from", "pylingual", "pylingual"]
        except Exception:
            pass

    # 4) Docker
    if shutil.which("docker"):
        try:
            proc = subprocess.run(
                ["docker", "images", "-q", "remnux/pylingual"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.stdout.strip():
                return ["docker", "run", "--rm", "-v", "", "remnux/pylingual"]
        except Exception:
            pass

    return None


def _pylingual_available() -> bool:
    """快速判断 pylingual 是否可用。"""
    return _find_pylingual_cmd() is not None


def decompile_with_pylingual(
    pyc_path: str, out_path: str, *, fast: bool = True, python_version: Optional[Tuple[int, int]] = None
) -> Dict[str, Any]:
    """使用 PyLingual 反编译单个 pyc。

    fast=True 时使用 --trust-lnotab 模式（跳过 AI 模型，速度快，适合未混淆文件）。
    fast=False 时使用完整深度学习模型（较慢但适合混淆/加密字节码）。
    """
    result = {"engine": "pylingual", "success": False, "output": out_path, "error": ""}

    cmd_parts = _find_pylingual_cmd()
    if not cmd_parts:
        result["error"] = "未找到 pylingual（安装: pip install pylingual 或参考 pylingual.io）"
        return result

    out_dir = str(Path(out_path).parent)
    # PyLingual 输出到目录，文件名固定为 {stem}.py
    stem = Path(pyc_path).stem

    cmd = list(cmd_parts)
    # 如果是 Docker 模式，需要挂载卷（简化处理：回退非 Docker）
    if cmd[0] == "docker":
        # Docker 模式较复杂：需要挂载输入/输出目录
        # 这里先改为调用 docker run
        in_dir = str(Path(pyc_path).parent.resolve())
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{in_dir}:/input:ro",
            "-v", f"{Path(out_dir).resolve()}:/output",
            "remnux/pylingual",
            "-o", "/output",
        ]
        if fast:
            cmd.append("--trust-lnotab")
        if python_version:
            cmd.extend(["-v", f"{python_version[0]}.{python_version[1]}"])
        cmd.append(f"/input/{Path(pyc_path).name}")
    else:
        cmd.extend(["-o", out_dir])
        if fast:
            cmd.append("--trust-lnotab")
        if python_version:
            cmd.extend(["-v", f"{python_version[0]}.{python_version[1]}"])
        cmd.append(pyc_path)

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,  # 完整模型可能很慢
            )
            # PyLingual 输出到 {out_dir}/{stem}.py
            expected_output = Path(out_dir) / f"{stem}.py"
            if expected_output.exists() and expected_output.stat().st_size > 0:
                shutil.move(str(expected_output), out_path)
            if Path(out_path).exists() and Path(out_path).stat().st_size > 0:
                text = Path(out_path).read_text(encoding="utf-8", errors="replace")
                ok, parse_err = _validate_python(text)
                if ok:
                    result["success"] = True
                else:
                    # PyLingual 可能仍输出接近正确的代码，保留
                    result["success"] = True
                    result["warning"] = f"ast incomplete: {parse_err}"
                    result["hard_broken"] = False
            else:
                result["error"] = proc.stderr or proc.stdout or "empty output"
    except subprocess.TimeoutExpired:
        result["error"] = "PyLingual 超时（>10 min）"
    except Exception as e:
        result["error"] = str(e)
    return result


def decompile_pyc(
    pyc_path: str,
    out_dir: str,
    engine: Optional[str] = None,
    pycdc: Optional[Path] = None,
    use_pylingual: bool = False,
    pylingual_fast: bool = True,
) -> Dict[str, Any]:
    """
    反编译调度。
    engine 可选 'uncompyle6' / 'decompyle3' / 'pycdc' / 'pylingual' / 'auto'。
    3.11+ 时若 pycdc 产出 incomplete，且 pylingual 可用，自动追加 pylingual 兜底。
    返回最优结果及备选记录。
    """
    out_dir_p = Path(out_dir)
    out_dir_p.mkdir(parents=True, exist_ok=True)
    base = Path(pyc_path).stem
    info = detect_file(pyc_path)
    ver = info.get("version")

    results: List[Dict[str, Any]] = []

    if engine in (None, "auto"):
        if ver and ver <= (3, 8):
            engines = ["uncompyle6", "decompyle3", "pycdc"]
        else:
            engines = ["pycdc", "uncompyle6", "decompyle3"]
    else:
        engines = [engine]

    for eng in engines:
        out_path = str(out_dir_p / f"{base}_{eng}.py")
        if eng == "uncompyle6":
            r = decompile_with_uncompyle6(pyc_path, out_path)
        elif eng == "decompyle3":
            r = decompile_with_decompyle3(pyc_path, out_path)
        elif eng == "pycdc":
            r = decompile_with_pycdc(pyc_path, out_path, pycdc)
        elif eng == "pylingual":
            r = decompile_with_pylingual(pyc_path, out_path, fast=pylingual_fast, python_version=ver)
        else:
            continue
        results.append(r)
        if r.get("success") and not r.get("warning"):
            break

    # 高版本 pyc：pycdc 失败/不完整时自动追加 PyLingual 兜底
    best_so_far = None
    for r in results:
        if r.get("success") and not r.get("warning") and not r.get("hard_broken"):
            best_so_far = r
            break
    if best_so_far is None:
        for r in results:
            if r.get("success") and not r.get("hard_broken"):
                best_so_far = r
                break

    pycdc_incomplete = (
        best_so_far
        and best_so_far.get("engine") == "pycdc"
        and (best_so_far.get("hard_broken") or best_so_far.get("warning"))
    )
    if use_pylingual and pycdc_incomplete and _pylingual_available():
        out_path = str(out_dir_p / f"{base}_pylingual.py")
        r = decompile_with_pylingual(pyc_path, out_path, fast=pylingual_fast, python_version=ver)
        results.append(r)

    # 选最优：优先无警告成功 > 有警告成功 > 硬破损成功 > 第一个结果
    best = None
    for r in results:
        if r.get("success") and not r.get("warning") and not r.get("hard_broken"):
            best = r
            break
    if best is None:
        for r in results:
            if r.get("success") and not r.get("hard_broken"):
                best = r
                break
    if best is None:
        for r in results:
            if r.get("success"):
                best = r
                break
    if best is None and results:
        best = results[0]

    return {"best": best, "results": results, "version": ver}


# ---------------------------------------------------------------------------
# 反汇编兜底
# ---------------------------------------------------------------------------


def disassemble_pyc(pyc_path: str, out_path: str) -> Dict[str, Any]:
    """使用 xdis 输出跨版本反汇编。"""
    result = {"engine": "xdis", "success": False, "output": out_path, "error": ""}
    try:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            with _capture_stderr():
                disassemble_file(pyc_path, outstream=f)
        result["success"] = True
    except Exception as e:
        result["error"] = str(e)
    return result


def extract_strings_from_pyc(pyc_path: str) -> List[str]:
    """递归提取 pyc 中所有字符串常量。"""
    strings: List[str] = []

    def _rec(obj):
        if isinstance(obj, (str, bytes)):
            s = obj.decode("utf-8", errors="replace") if isinstance(obj, bytes) else obj
            if s and len(s) >= 2:
                strings.append(s)
        elif hasattr(obj, "co_consts"):
            for c in obj.co_consts:
                _rec(c)
        elif isinstance(obj, (list, tuple)):
            for c in obj:
                _rec(c)

    try:
        data = Path(pyc_path).read_bytes()
        magic = data[:4]
        ver = guess_python_version(magic)
        magic_int = MAGIC_TABLE.get(ver, (0, magic, 16))[0] if ver else (magic[1] << 8 | magic[0])
        with io.BytesIO(data) as f:
            _ = f.read(16)
            with _capture_stderr():
                code = load_code(f, magic_int)
        if code:
            _rec(code)
    except Exception:
        pass

    # 去重并保持顺序
    seen = set()
    uniq = []
    for s in strings:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def generate_strings_report(pyc_path: str, out_path: str) -> Dict[str, Any]:
    """生成字符串常量提取报告。"""
    result = {"engine": "strings", "success": False, "output": out_path, "error": ""}
    try:
        strings = extract_strings_from_pyc(pyc_path)
        lines = [f"# Strings extracted from {pyc_path}", f"# Total: {len(strings)}", ""]
        for s in strings:
            # 多行字符串显示首行
            display = s.replace("\n", "\\n").replace("\r", "\\r")
            lines.append(display)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text("\n".join(lines), encoding="utf-8")
        result["success"] = True
        result["count"] = len(strings)
    except Exception as e:
        result["error"] = str(e)
    return result


# ---------------------------------------------------------------------------
# PyInstaller 解包（内置零依赖 + 可选 pyinstxtractor-ng）
# ---------------------------------------------------------------------------


class _CTOCEntry:
    __slots__ = ("position", "cmprsdDataSize", "uncmprsdDataSize", "cmprsFlag", "typeCmprsData", "name")

    def __init__(self, position, cmprsdDataSize, uncmprsdDataSize, cmprsFlag, typeCmprsData, name):
        self.position = position
        self.cmprsdDataSize = cmprsdDataSize
        self.uncmprsdDataSize = uncmprsdDataSize
        self.cmprsFlag = cmprsFlag
        self.typeCmprsData = typeCmprsData
        self.name = name


def _safe_path(base: Path, name: str) -> Path:
    """防止写入到 extraction 目录之外。"""
    target = (base / name).resolve()
    try:
        target.relative_to(base.resolve())
    except ValueError:
        # 越界：替换为安全名称
        target = base / re.sub(r"[^\w\-\.]", "_", name)
    return target


def _write_pyc(dst: Path, magic: bytes, pyver: Tuple[int, int], data: bytes) -> None:
    """按 Python 版本写标准 pyc 文件头。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as f:
        f.write(magic)
        if pyver >= (3, 7):
            f.write(b"\x00" * 12)  # flags + timestamp/hash + size
        elif pyver >= (3, 3):
            f.write(b"\x00" * 8)   # timestamp + size
        else:
            f.write(b"\x00" * 4)   # timestamp
        f.write(data)


def builtin_extract_pyinstaller(exe_path: str, out_dir: str) -> Dict[str, Any]:
    """
    内置 PyInstaller 解包器（支持 2.1+、PEP 552 pyc）。
    返回 {'success': bool, 'extracted_dir': str, 'entry_points': [...], 'pyz_files': [...], 'error': str}
    """
    result = {"success": False, "extracted_dir": "", "entry_points": [], "pyz_files": [], "error": ""}
    exe = Path(exe_path)
    base_out = Path(out_dir)
    base_out.mkdir(parents=True, exist_ok=True)
    extract_dir = base_out / (exe.name + "_extracted")
    extract_dir.mkdir(parents=True, exist_ok=True)

    data = exe.read_bytes()
    cookie_pos = data.rfind(PYINST_COOKIE_MAGIC)
    if cookie_pos == -1:
        result["error"] = "未找到 PyInstaller cookie"
        return result

    try:
        tail = data[cookie_pos + PYINST20_COOKIE_SIZE : cookie_pos + PYINST21_COOKIE_SIZE]
        is_21 = b"python" in tail.lower()
        if is_21:
            (magic, pkg_len, toc_offset, toc_len, pyver, pylibname) = struct.unpack(
                "!8sIIii64s", data[cookie_pos : cookie_pos + PYINST21_COOKIE_SIZE]
            )
        else:
            (magic, pkg_len, toc_offset, toc_len, pyver) = struct.unpack(
                "!8siiii", data[cookie_pos : cookie_pos + PYINST20_COOKIE_SIZE]
            )
        pymaj, pymin = (
            (pyver // 100, pyver % 100) if pyver >= 100 else (pyver // 10, pyver % 10)
        )
        pyver_tuple = (pymaj, pymin)

        cookie_size = PYINST21_COOKIE_SIZE if is_21 else PYINST20_COOKIE_SIZE
        tail_bytes = len(data) - cookie_pos - cookie_size
        overlay_size = pkg_len + tail_bytes
        overlay_pos = len(data) - overlay_size
        toc_pos = overlay_pos + toc_offset

        pyc_magic = b"\x00" * 4
        bare_pycs: List[Tuple[Path, bytes]] = []

        # 解析 CArchive TOC
        toc_list: List[_CTOCEntry] = []
        pos = toc_pos
        parsed = 0
        while parsed < toc_len:
            (entry_size,) = struct.unpack("!i", data[pos : pos + 4])
            pos += 4
            name_len = struct.calcsize("!iIIIBc")
            body_size = entry_size - name_len
            (
                entry_pos,
                cmprsd_size,
                uncmprsd_size,
                cmprs_flag,
                type_code,
                name_bytes,
            ) = struct.unpack(f"!IIIBc{body_size}s", data[pos : pos + entry_size - 4])
            pos += entry_size - 4
            parsed += entry_size

            name = name_bytes.decode("utf-8", errors="replace").rstrip("\0").lstrip("/")
            if not name:
                name = f"unnamed_{len(toc_list)}"
            toc_list.append(
                _CTOCEntry(
                    overlay_pos + entry_pos,
                    cmprsd_size,
                    uncmprsd_size,
                    cmprs_flag,
                    type_code,
                    name,
                )
            )

        # 提取文件
        for entry in toc_list:
            raw = data[entry.position : entry.position + entry.cmprsdDataSize]
            if entry.cmprsFlag == 1:
                try:
                    raw = zlib.decompress(raw)
                except zlib.error:
                    continue

            type_code = entry.typeCmprsData
            if type_code in (b"d", b"o"):
                continue

            if type_code == b"s":
                # 入口脚本，无头
                dst = _safe_path(extract_dir, entry.name + ".pyc")
                if pyc_magic != b"\x00" * 4:
                    _write_pyc(dst, pyc_magic, pyver_tuple, raw)
                else:
                    bare_pycs.append((dst, raw))
                result["entry_points"].append(entry.name + ".pyc")

            elif type_code in (b"M", b"m"):
                # 模块/包
                dst = _safe_path(extract_dir, entry.name + ".pyc")
                if raw[2:4] == b"\r\n":
                    # 带头
                    pyc_magic = raw[:4]
                    dst.write_bytes(raw)
                else:
                    # 无头
                    if pyc_magic != b"\x00" * 4:
                        _write_pyc(dst, pyc_magic, pyver_tuple, raw)
                    else:
                        bare_pycs.append((dst, raw))

            elif type_code in (b"z", b"Z"):
                # PYZ 归档
                dst = _safe_path(extract_dir, entry.name)
                dst.write_bytes(raw)
                result["pyz_files"].append(str(dst))
                pyz_result = _extract_pyz(dst, pyver_tuple, pyc_magic)
                if pyz_result.get("pyc_magic"):
                    pyc_magic = pyz_result["pyc_magic"]
            else:
                dst = _safe_path(extract_dir, entry.name)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(raw)

        # 修复之前未拿到 magic 的无头 pyc
        if pyc_magic == b"\x00" * 4 and bare_pycs:
            # 从 PYZ 无法获得则按 cookie 版本推导
            pyc_magic = MAGIC_TABLE.get(pyver_tuple, (0, b"\x00\x00\r\n", 16))[1]
        for dst, raw in bare_pycs:
            _write_pyc(dst, pyc_magic, pyver_tuple, raw)

        result["success"] = True
        result["extracted_dir"] = str(extract_dir)
        result["python_version"] = pyver_tuple

    except Exception as e:
        result["error"] = f"内置解包失败: {e}"

    return result


def _extract_pyz(pyz_path: Path, pyver: Tuple[int, int], fallback_magic: bytes) -> Dict[str, Any]:
    """解析 PYZ-00.pyz 归档。"""
    result = {"success": False, "pyc_magic": fallback_magic, "count": 0, "error": ""}
    try:
        data = pyz_path.read_bytes()
        if data[:4] != b"PYZ\0":
            result["error"] = "非 PYZ 归档"
            return result
        pyz_magic = data[4:8]
        (toc_offset,) = struct.unpack("!i", data[8:12])
        result["pyc_magic"] = pyz_magic

        with io.BytesIO(data) as f:
            f.seek(toc_offset)
            try:
                toc = load_code(f, pyz_magic[1] << 8 | pyz_magic[0])
            except Exception as e:
                result["error"] = f"PYZ TOC 解析失败: {e}"
                return result

        if isinstance(toc, list):
            toc = dict(toc)

        out_dir = pyz_path.parent / (pyz_path.name + "_extracted")
        out_dir.mkdir(parents=True, exist_ok=True)

        for key, value in toc.items():
            try:
                file_name = key.decode("utf-8") if isinstance(key, bytes) else str(key)
            except Exception:
                file_name = str(key)

            file_name = file_name.replace("..", "__").replace(".", os.sep)
            is_pkg, pos, length = value
            if is_pkg:
                dst = out_dir / file_name / "__init__.pyc"
            else:
                dst = out_dir / (file_name + ".pyc")
            dst = _safe_path(out_dir, str(dst.relative_to(out_dir)) if dst.is_relative_to(out_dir) else file_name)

            if length == 0:
                _write_pyc(dst, pyz_magic, pyver, b"")
                continue

            compressed = data[pos : pos + length]
            try:
                body = zlib.decompress(compressed)
            except zlib.error:
                continue
            _write_pyc(dst, pyz_magic, pyver, body)
            result["count"] += 1

        result["success"] = True
    except Exception as e:
        result["error"] = str(e)
    return result


def extract_pyinstaller(exe_path: str, out_dir: str, use_ng: bool = True) -> Dict[str, Any]:
    """
    PyInstaller 解包入口。
    - 非打包环境：优先调用 pyinstxtractor-ng；失败时回退内置解包器。
    - PyInstaller 打包后的 exe 中：sys.executable 不是 python.exe，无法使用 -m，
      因此直接使用内置解包器。
    """
    is_frozen = getattr(sys, "frozen", False)

    if use_ng and not is_frozen:
        try:
            ng = find_binary("pyinstxtractor_ng")
            if ng is None:
                ng_path = shutil.which("pyinstxtractor_ng")
                if ng_path is None:
                    raise FileNotFoundError("pyinstxtractor_ng")
                ng = Path(ng_path)

            # pyinstxtractor-ng 会把输出放到当前工作目录，因此切换 cwd
            base_out = Path(out_dir)
            base_out.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                [sys.executable, "-m", "pyinstxtractor_ng", str(Path(exe_path).resolve())],
                cwd=str(base_out),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            # 解析输出找入口点
            entry_points = re.findall(r"\[\+\] Possible entry point:\s*(\S+)", proc.stdout)
            extracted_dir = base_out / (Path(exe_path).name + "_extracted")
            if extracted_dir.exists():
                return {
                    "success": True,
                    "method": "pyinstxtractor-ng",
                    "extracted_dir": str(extracted_dir),
                    "entry_points": entry_points,
                    "stdout": proc.stdout,
                    "stderr": proc.stderr,
                }
        except Exception as e:
            pass

    return builtin_extract_pyinstaller(exe_path, out_dir)


# ---------------------------------------------------------------------------
# 顶层处理流程
# ---------------------------------------------------------------------------


def process_pyc(
    pyc_path: str,
    out_dir: str,
    engine: Optional[str] = None,
    fallback_disasm: bool = True,
    fallback_strings: bool = True,
    pycdc: Optional[Path] = None,
    use_pylingual: bool = False,
    pylingual_fast: bool = True,
) -> Dict[str, Any]:
    """
    处理单个 pyc 文件：修复头 → 反编译 → 反汇编兜底 → 字符串报告。
    """
    out_dir_p = Path(out_dir)
    out_dir_p.mkdir(parents=True, exist_ok=True)

    info = detect_file(pyc_path)
    outputs: List[Dict[str, Any]] = []

    # 1. 修复头（若需要）
    pref_ver = info.get("version") or info.get("pyinstaller", {}).get("python_version")
    repaired = repair_pyc_header(pyc_path, str(out_dir_p / "repaired"), preferred_version=pref_ver)
    working_pyc = repaired[0]["path"] if repaired else pyc_path

    # 2. 反编译
    dec = decompile_pyc(
        working_pyc,
        str(out_dir_p / "decompiled"),
        engine=engine,
        pycdc=pycdc,
        use_pylingual=use_pylingual,
        pylingual_fast=pylingual_fast,
    )
    outputs.extend(dec["results"])

    # 3. 反汇编兜底
    if fallback_disasm:
        dis_path = str(out_dir_p / "disassembly" / (Path(pyc_path).stem + "_disasm.txt"))
        dis = disassemble_pyc(working_pyc, dis_path)
        outputs.append(dis)

    # 4. 字符串报告
    if fallback_strings:
        str_path = str(out_dir_p / "strings" / (Path(pyc_path).stem + "_strings.txt"))
        sr = generate_strings_report(working_pyc, str_path)
        outputs.append(sr)

    # 选最优输出
    best_py = None
    for r in dec["results"]:
        if r.get("success") and not r.get("warning") and not r.get("hard_broken"):
            best_py = r
            break
    if best_py is None:
        for r in dec["results"]:
            if r.get("success") and not r.get("hard_broken"):
                best_py = r
                break
    if best_py is None:
        for r in dec["results"]:
            if r.get("success"):
                best_py = r
                break

    return {
        "type": "pyc",
        "path": pyc_path,
        "info": info,
        "repaired": repaired,
        "best_py": best_py,
        "outputs": outputs,
    }


def _extract_imports_from_source(source: str) -> List[str]:
    """从 Python 源码中提取顶层 import/from 模块名。"""
    imports: List[str] = []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top:
                        imports.append(top)
            elif isinstance(node, ast.ImportFrom):
                if node.module and not node.level:  # 忽略相对导入
                    top = node.module.split(".")[0]
                    if top:
                        imports.append(top)
    except SyntaxError:
        # 伪代码/硬破损输出：用简单正则兜底
        for line in source.splitlines():
            m = re.match(r"^\s*import\s+([\w.]+)", line)
            if m:
                imports.append(m.group(1).split(".")[0])
            m = re.match(r"^\s*from\s+([\w.]+)\s+import", line)
            if m:
                imports.append(m.group(1).split(".")[0])
    return imports


def _resolve_module_to_pyc(module_name: str, extracted_dir: Path) -> Optional[Path]:
    """将模块名解析为 extracted_dir 内的 pyc 路径。"""
    candidates = [
        extracted_dir / (module_name + ".pyc"),
        extracted_dir / module_name / "__init__.pyc",
        extracted_dir / "PYZ-00.pyz_extracted" / (module_name + ".pyc"),
        extracted_dir / "PYZ-00.pyz_extracted" / module_name / "__init__.pyc",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def _stdlib_module_names() -> set:
    """返回 Python 标准库模块名集合（用于过滤依赖）。"""
    try:
        return set(sys.stdlib_module_names)
    except AttributeError:
        # Python < 3.10 兜底
        return set()


def _is_pyinstaller_internal_pyc(pyc: Path) -> bool:
    """判断是否为 PyInstaller 内部运行时模块/引导钩子。"""
    name = pyc.stem
    return name.startswith("pyi") or name == "struct"


def _collect_dependencies(
    entry_pycs: List[Path], extracted_dir: Path, pycdc: Optional[Path]
) -> List[Path]:
    """
    递归收集入口点引用的模块 pyc。
    先快速反编译入口点，解析 import，再扩展到依赖模块。
    默认跳过标准库模块和 PyInstaller 内部模块，避免无关输出泛滥。
    """
    stdlib = _stdlib_module_names()
    processed: set = set()
    queue: List[Path] = list(entry_pycs)
    result: List[Path] = list(entry_pycs)

    while queue:
        pyc = queue.pop(0)
        if pyc in processed:
            continue
        processed.add(pyc)

        # 不解析 PyInstaller 内部引导钩子的 import，避免引入 pyimod* 等运行时模块
        if _is_pyinstaller_internal_pyc(pyc):
            continue

        # 用 pycdc 快速反编译，不重写输出；只关心源码里的 import
        source = ""
        if pycdc:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    proc = subprocess.run(
                        [str(pycdc), str(pyc)],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=60,
                    )
                    source = proc.stdout or ""
            except Exception:
                source = ""

        if not source.strip():
            # pycdc 失败则尝试读已有的反编译结果
            pass

        for mod in _extract_imports_from_source(source):
            if mod in stdlib:
                continue
            dep = _resolve_module_to_pyc(mod, extracted_dir)
            if dep and dep not in processed and dep not in result:
                result.append(dep)
                queue.append(dep)

    return result


def process_exe(
    exe_path: str,
    out_dir: str,
    all_modules: bool = False,
    use_pylingual: bool = False,
    pylingual_fast: bool = True,
) -> Dict[str, Any]:
    """处理 PyInstaller exe：解包 → 处理入口 pyc 及其引用（默认）或全部 pyc。"""
    out_dir_p = Path(out_dir)
    out_dir_p.mkdir(parents=True, exist_ok=True)

    ext = extract_pyinstaller(exe_path, out_dir)
    if not ext.get("success"):
        return {"type": "exe", "path": exe_path, "success": False, "error": ext.get("error", "解包失败")}

    extracted_dir = Path(ext["extracted_dir"])
    pycdc = find_binary("pycdc", verify=True)

    # 入口点
    entry_names = set(ext.get("entry_points", []))
    entry_pycs: List[Path] = []
    for ep in entry_names:
        ep_path = extracted_dir / ep
        if ep_path.exists():
            entry_pycs.append(ep_path)

    if all_modules:
        targets: List[Path] = []
        for pyc in extracted_dir.rglob("*.pyc"):
            targets.append(pyc)
    else:
        # 默认：入口点 + 递归引用
        targets = _collect_dependencies(entry_pycs, extracted_dir, pycdc)

    results: List[Dict[str, Any]] = []
    for pyc in targets:
        rel = pyc.relative_to(extracted_dir)
        sub_out = out_dir_p / "modules" / rel.parent / rel.stem
        res = process_pyc(str(pyc), str(sub_out), pycdc=pycdc, use_pylingual=use_pylingual, pylingual_fast=pylingual_fast)
        results.append(res)

    return {
        "type": "exe",
        "path": exe_path,
        "success": True,
        "extracted_dir": str(extracted_dir),
        "entry_points": list(entry_names),
        "resolved_modules": [str(t.relative_to(extracted_dir)) for t in targets if t not in entry_pycs],
        "results": results,
    }


def process_file(
    path: str,
    out_dir: str,
    engine: Optional[str] = None,
    all_modules: bool = False,
    pycdc: Optional[Path] = None,
    use_pylingual: bool = False,
    pylingual_fast: bool = True,
) -> Dict[str, Any]:
    """根据文件类型自动分发处理。"""
    info = detect_file(path)
    ftype = info.get("type", "unknown")
    if ftype == "pyinstaller":
        return process_exe(path, out_dir, all_modules=all_modules, use_pylingual=use_pylingual, pylingual_fast=pylingual_fast)
    elif ftype == "pyc":
        return process_pyc(path, out_dir, engine=engine, pycdc=pycdc, use_pylingual=use_pylingual, pylingual_fast=pylingual_fast)
    elif ftype == "headless_pyc":
        # 按无头 pyc 修复后再处理
        repaired = repair_pyc_header(path, str(Path(out_dir) / "repaired"))
        if repaired:
            return process_pyc(repaired[0]["path"], out_dir, engine=engine, pycdc=pycdc, use_pylingual=use_pylingual, pylingual_fast=pylingual_fast)
        return {"type": "headless_pyc", "path": path, "success": False, "error": "头修复失败"}
    else:
        return {"type": ftype, "path": path, "success": False, "error": f"不支持的文件类型: {ftype}"}


# ---------------------------------------------------------------------------
# 环境检测
# ---------------------------------------------------------------------------


def check_environment() -> Dict[str, Any]:
    """检测本地可用引擎。"""
    env = {
        "python": sys.version,
        "xdis": getattr(xdis, "__version__", "unknown"),
        "pyinstxtractor_ng": shutil.which("pyinstxtractor_ng") is not None,
        "tkinterdnd2": False,
        "pycdc": False,
        "pycdas": False,
        "uncompyle6": False,
        "decompyle3": False,
        "pylingual": False,
        "pylingual_fast": False,  # --trust-lnotab 快速模式
    }
    try:
        import tkinterdnd2

        env["tkinterdnd2"] = True
    except ImportError:
        pass

    env["pycdc"] = find_binary("pycdc", verify=True) is not None
    env["pycdas"] = find_binary("pycdas", verify=True) is not None

    # 通过子进程探测 uncompyle6 / decompyle3 是否可调用
    for mod in ("uncompyle6", "decompyle3"):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", mod, "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            env[mod] = proc.returncode in (0, 1)  # --help 返回 0 或 1 都算存在
        except Exception:
            env[mod] = False

    # PyLingual 探测
    pylingual_cmd = _find_pylingual_cmd()
    if pylingual_cmd:
        env["pylingual"] = True
        # 快速模式总是可用（--trust-lnotab 无需模型）
        env["pylingual_fast"] = True

    return env


def format_environment(env: Dict[str, Any]) -> str:
    lines = ["PyRevKit 环境检测", "=" * 40]
    lines.append(f"Python: {env['python'].split()[0]}")
    lines.append(f"xdis:   {env['xdis']}")
    lines.append(f"pyinstxtractor_ng: {'可用' if env['pyinstxtractor_ng'] else '不可用'}")
    lines.append(f"tkinterdnd2:       {'可用' if env['tkinterdnd2'] else '不可用'}")
    lines.append(f"pycdc:             {'可用' if env['pycdc'] else '不可用'}")
    lines.append(f"pycdas:            {'可用' if env['pycdas'] else '不可用'}")
    lines.append(f"uncompyle6:        {'可用' if env['uncompyle6'] else '不可用'}")
    lines.append(f"decompyle3:        {'可用' if env['decompyle3'] else '不可用'}")
    lines.append(f"pylingual:         {'可用' if env.get('pylingual') else '不可用'}  (本地 AI 反编译，3.11+ 推荐)")
    return "\n".join(lines)


if __name__ == "__main__":
    # 简单自测
    print(format_environment(check_environment()))
