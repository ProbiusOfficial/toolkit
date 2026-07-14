# PyRevKit - Python 逆向综合工具

基于 `Python逆向知识点与反编译工具设计.md` 实现的 Windows GUI + CLI 工具，支持：

- `.pyc` 文件版本识别、无头修复、反编译
- PyInstaller 打包的 `.exe` 自动解包
- 多引擎反编译调度（`pycdc` / `uncompyle6` / `decompyle3` / `pylingual`）
- pycdc 不完整时**自动追加 PyLingual 本地 AI 兜底**（3.11+ 推荐）
- 反编译失败时自动降级为 `xdis` 反汇编 + 字符串常量提取
- 图形界面拖放（可选 `tkinterdnd2`），模块树、多标签预览

## 目录结构

```
tiyp-pyit/
├── PyRevKit.py              # 入口：CLI + GUI
├── pyrevkit_core.py         # 核心：识别/解包/反编译/反汇编
├── pyrevkit_gui.py          # ttkbootstrap GUI
├── build.py                 # PyInstaller 打包脚本
├── requirements.txt         # Python 依赖
├── .gitignore
├── tools/
│   └── pycdc.exe            # Windows 预编译反编译器
├── demo题目/                # 示例题目（.pyc + writeup）
└── README.md                # 本文件
```

## 开箱即用（推荐）

执行 `python build.py` 生成独立程序：

- `dist/PyRevKit/` —— 便携文件夹（约 60 MB）
- `dist/PyRevKit.zip` —— 便携压缩包（约 25 MB）

直接解压 `PyRevKit.zip`，双击运行 `PyRevKit.exe` 即可使用 GUI；也可在命令行执行：

```powershell
PyRevKit.exe demo题目\pyc.exe -o out
```

> 注意：独立程序由 PyInstaller 生成，部分杀毒软件可能会误报。如遇拦截，请添加信任或白名单。

## 从源码运行

### 1. Python 环境

建议 **Windows + Python 3.10+**。工具主体使用标准库 + 可选第三方库。

### 2. 安装 Python 包

```powershell
pip install -r requirements.txt
```

核心引擎：

| 依赖 | 版本 | 用途 | 必须 |
|------|------|------|------|
| `xdis` | ≥6.1.0 | 跨版本解析 pyc / 反汇编 | ✅ |
| `pyinstxtractor-ng` | — | PyInstaller exe 解包 | 推荐 |
| `tkinterdnd2` | — | GUI 拖放支持 | 推荐 |
| `ttkbootstrap` | ≥1.10 | GUI 主题美化 | 推荐 |
| `uncompyle6` | — | ≤3.8 pyc 反编译 | 可选 |
| `decompyle3` | — | ≤3.8 pyc 反编译 | 可选 |
| `pylingual` | — | 3.11+ pyc 本地 AI 反编译 | 推荐 |

> **注意：依赖冲突**
>
> `pyinstxtractor-ng` 要求 `xdis==6.3.0`，而 `uncompyle6` / `decompyle3` 要求 `xdis<6.3,>=6.1.0`。
> 在 Python 3.13 宿主上，`uncompyle6` / `decompyle3` 本身也无法正确反编译旧版本 pyc（宿主 opcode 表不兼容），因此工具将其作为可选引擎，失败自动降级。
> 若需完整使用 `uncompyle6` / `decompyle3`，建议在 **Python 3.8 虚拟环境** 中运行本工具。

### 3. pycdc 二进制

由于本机未安装 `cmake / g++ / MSVC`，无法即时编译 `pycdc`。已下载 `extremecoders-re/decompyle-builds` 提供的 Windows 预编译二进制：

- 来源：`https://github.com/extremecoders-re/decompyle-builds/releases`
- 版本：`build-28-May-2026-b428976`
- 文件：`pycdc.exe`、`pycdas.exe`

下载后放置于 `tools/` 目录下。

> **注意**：部分 Windows 环境可能无法直接运行下载的预编译二进制（系统拦截、缺少运行时库等）。若运行 `python PyRevKit.py --check` 显示 `pycdc: 不可用`，或执行时进程挂死，请：
> 1. 右键 `pycdc.exe` → 属性 → 勾选“解除锁定”；
> 2. 仍不行则暂时移出/删除 `tools/pycdc.exe`，工具会自动降级到 `xdis` 反汇编；
> 3. 或自行编译源码（见下文）。

如需自行编译，可使用 `tools/pycdc-src/` 中的源码：

```bash
# 需要 cmake
mkdir build && cd build
cmake ..
cmake --build . --config Release
```

## 使用方法

### GUI 模式

直接运行：

```powershell
python PyRevKit.py
```

- 拖入 `.pyc` 或 PyInstaller `.exe` 到窗口
- 或点击“添加文件/文件夹”
- 选择输出目录，点击“开始处理”

### CLI 模式

```powershell
# 检测环境
python PyRevKit.py --check

# 处理 pyc
python PyRevKit.py demo题目\check_flag.pyc -o out/

# 处理 PyInstaller exe（自动反编译入口点及其引用的用户模块）
python PyRevKit.py demo题目\pyc.exe -o out/

# 全量反编译所有模块
python PyRevKit.py demo题目\pyc.exe -o out/ --all

> **自动处理引用**：默认模式下，工具会反编译入口脚本，解析其中的 `import` / `from ... import`，自动找到并反编译引用的用户模块（如 `main.py` → `extra.py`），同时跳过标准库和 PyInstaller 内部运行时模块。

# 指定引擎
python PyRevKit.py demo题目\check_flag.pyc -o out/ --engine pycdc
python PyRevKit.py demo题目\check_flag.pyc -o out/ --engine pylingual

# pycdc 不完整时自动调用 PyLingual 兜底（需本地安装 pylingual）
python PyRevKit.py demo题目\pyc.exe -o out/ --pylingual
```

### PyLingual 集成（3.11+ 离线推荐）

PyLingual 是目前对 Python 3.11–3.14 还原度最高的反编译器。PyRevKit 支持**本地自动调用**：

```powershell
# 安装 PyLingual
pip install pylingual
# 或源码安装
git clone https://github.com/syssec-utd/pylingual && cd pylingual && pip install .

# 之后即可使用
python PyRevKit.py target.exe -o out/ --pylingual
```

PyRevKit 在 GUI 中默认开启「PyLingual 兜底」；CLI 加 `--pylingual`。  
默认使用 `--trust-lnotab` 快速模式（无需 GPU，适用于未混淆 pyc）；`--pylingual-full` 启用完整 AI 模型。  
引擎列表增加 `pylingual`，`--check` 会检测是否可用。

## demo题目 测试

对 `demo题目/pyc.exe` 运行：

```powershell
python PyRevKit.py demo题目\pyc.exe -o out/
```

工具会自动：

1. 识别为 PyInstaller 打包的 exe
2. 解包到 `out/pyc.exe_extracted/`
3. 反编译入口点 `main.pyc`
4. **自动解析 `main.pyc` 中的 `import extra`，反编译 `extra.pyc`**
5. 输出 `out/modules/main/decompiled/main_v312_pycdc.py` 与 `out/modules/PYZ-00.pyz_extracted/extra/decompiled/extra_v312_pycdc.py`

`main.pyc` 反编译结果核心逻辑：

```python
import extra
user_input = input('plz input flag: ')
res = []
enc = [52, 41, 41, 57, ...]
for i in user_input:
    res.append(extra.cul(ord(i)))
for j in range(len(res)):
    if not res[j] != enc[j]:
        continue
    print('Wrong flag!')
    exit()
print('You get flag!')
```

默认模式下即可得到 `extra.pyc` 输出（也支持 `--all` 全量）：

```python
def cul(data):
    return data ^ 122
```

由此可还原 flag：

```python
enc = (52, 41, 41, 57, 46, 60, 1, 10, 3, 25, 37, 19, 9, 37, 10, 3,
       14, 18, 21, 20, 37, 24, 3, 14, 31, 25, 21, 30, 31, 7)
flag = ''.join(chr(x ^ 122) for x in enc)
print(flag)  # NSSCTF{pyc_is_python_bytecode}
```

## 引擎选择策略

| pyc 版本 | 默认引擎顺序 |
|---|---|
| ≤ 3.8 | `uncompyle6` → `decompyle3` → `pycdc` |
| ≥ 3.9 | `pycdc` → `uncompyle6` → `decompyle3` |
| 启用 PyLingual 兜底 | pycdc 不完整时**自动追加** `pylingual`（快速模式） |

所有反编译输出均经过 `ast.parse` 语法校验，防止引擎误报。`pycdc` 对 3.11+ 复杂语法可能输出伪代码，工具会标记为 `PARTIAL` 但仍保留输出。

**PyLingual**（本地 AI 反编译器）对 3.11–3.14 还原度显著优于 pycdc，推荐离线环境安装后启用。需 Python 3.12+ 宿主；Docker 也支持：`docker pull remnux/pylingual`。

若所有反编译引擎失败，自动降级生成：

- `disassembly/<name>_disasm.txt`：xdis 跨版本反汇编
- `strings/<name>_strings.txt`：常量字符串提取报告

## GUI 说明

- 启动后可将 `.pyc` / `.exe` / 文件夹拖入窗口（依赖 `tkinterdnd2`；不可用时用「添加文件」）
- **左侧文件列表**：待处理样本；摘要列会显示「入口 N + 依赖 M」
- **中间模块树**：处理完成后按 **入口点 / 依赖模块** 分组列出（如 `main.pyc` + `extra.pyc`）
- **下方预览区**：多标签查看 **源码 / 反汇编 / 字符串 / 摘要**；选中不同模块即可切换
- 双击文件打开解包目录；双击模块打开对应输出目录
- 支持主题切换、添加后自动处理、Ctrl+O 添加、F5 / Ctrl+Enter 开始处理
- 选项：PyLingual 本地兜底（默认开启）、全量反编译
- 处理过程中可点「取消」中止后续任务

## 自行打包

如需重新生成独立程序：

```powershell
pip install -r requirements.txt
python build.py
```

打包脚本 `build.py` 默认生成 one-dir 便携文件夹（启动快、杀软误报低）。如需单文件 exe，可修改 `ONE_FILE = True`。

## 注意事项

- `pycdc` 为第三方 C++ 二进制，来源请自行判断可信度。
- **PyLingual 已集成本地模式**，不会上传文件到在线服务；需单独安装 `pip install pylingual`。
- 处理大文件或大量模块时，建议使用 CLI 模式并耐心等待。

## 参考

- `Python逆向知识点与反编译工具设计.md`
- `demo题目/pyc.exe-wp.md`
