# Python 逆向知识点全解 & 反编译综合工具设计

> 面向 CTF Reverse 方向 / 安全研究场景。本文先讲透 Python 逆向的知识点体系，再给出综合工具 **PyRevKit** 的完整设计（已实现并测试通过）。

---

## 一、Python 字节码基础

### 1.1 py → pyc → 执行 的完整链路

```
xxx.py  --(compile)-->  字节码(Bytecode, code object)  --(marshal 序列化 + 文件头)-->  xxx.pyc
                                                            |
                                                     Python VM 逐条解释执行 opcode
```

- CPython 是**栈式虚拟机**，字节码指令（opcode）每个版本都可能增删改，这是所有反编译工具最大的痛点。
- `.pyc` = **文件头 + marshal 序列化的 code object**。code object 内嵌套子 code object（函数/类/推导式），常量、变量名、字符串全部明文保存在 `co_consts`/`co_names` 里——**Python 程序对用户没有秘密**。

### 1.2 pyc 文件头结构（逆向修复的核心）

| Python 版本 | 头部长度 | 结构 |
|---|---|---|
| ≤ 3.2 | 8 字节 | magic(4) + timestamp(4) |
| 3.3 – 3.6 | 12 字节 | magic(4) + timestamp(4) + source_size(4) |
| ≥ 3.7 (PEP 552) | 16 字节 | magic(4) + bit_field/flags(4) + timestamp 或 hash(4) + source_size(4) |

- **magic** 前 2 字节标识版本，后 2 字节固定为 `\r\n`（0x0D0A）。
- 修复无头 pyc 时，时间戳/大小字段**可以全部填 0**，反编译器不校验。
- 3.7+ 的 flags 字段 bit0=1 表示 hash-based pyc（后 8 字节是源码 hash），填 0 即 timestamp 模式。

### 1.3 Magic Number 对照表（CTF 高频）

| Python | magic(int) | 前4字节(hex) | 头长 |
|---|---|---|---|
| 2.7 | 62211 | `03 f3 0d 0a` | 8 |
| 3.0 | 3130 | `3a f2 0d 0a` 附近* | 8 |
| 3.3 | 3180 | `9e 0c 0d 0a` | 12 |
| 3.4 | 3310 | `ee 0c 0d 0a` | 12 |
| 3.5 | 3350 | `16 0d 0d 0a` | 12 |
| 3.6 | 3379 | `33 0d 0d 0a` | 12 |
| 3.7 | 3394 | `42 0d 0d 0a` | 16 |
| 3.8 | 3413 | `55 0d 0d 0a` | 16 |
| 3.9 | 3425 | `61 0d 0d 0a` | 16 |
| 3.10 | 3439 | `6f 0d 0d 0a` | 16 |
| 3.11 | 3495 | `a7 0d 0d 0a` | 16 |
| 3.12 | 3531 | `cb 0d 0d 0a` | 16 |
| 3.13 | 3571 | `f3 0d 0d 0a` | 16 |
| 3.14 | 3627 | — | 16 |

\* 精确值以 `importlib.util.MAGIC_NUMBER` 为准；同一大版本的小版本间 magic 可能微调（如 3.5.2 为 3351），反编译时取最接近的即可。

查看本机 magic：

```python
import importlib.util
print(importlib.util.MAGIC_NUMBER.hex())   # 3.12 输出: cb0d0d0a
```

### 1.4 关键版本的字节码断层（反编译器为什么总翻车）

| 版本 | 关键变化 |
|---|---|
| 3.6 | wordcode：每条指令固定 2 字节 |
| 3.8 | 海象运算符 `:=`、positional-only 参数 |
| 3.10 | `match` 语句、`MATCH_CLASS` 等新 opcode |
| 3.11 | **异常表取代 SETUP_FINALLY**、PRECALL+CALL 拆分、零开销异常——控制流大变，老引擎全灭 |
| 3.12 | **PEP 709 推导式内联**（genexpr/listcomp 不再生成独立 code object）——pycdc 至今对此支持不完整，会输出 `WARNING: Decompyle incomplete` |
| 3.13 | `CALL_INTRINSIC_1`、MAKE_FUNCTION 拆分 |

> 实战教训：3.11+ 的 pyc 用 uncompyle6/decompyle3 必挂，**只能 pycdc / PyLingual / 反汇编硬啃**。

---

## 二、反编译引擎全景对比

| 引擎 | 类型 | 支持版本 | 还原度 | 备注 |
|---|---|---|---|---|
| **uncompyle6** | Python 库 | 1.x – 3.8 | ★★★★★（支持范围内近乎完美） | 项目停滞；**运行宿主**建议 ≤3.8，高版本宿主安装/运行均可能报错 |
| **decompyle3** | Python 库 | 3.7 – 3.8 | ★★★★☆ | uncompyle6 的 3.x 分支，同样停滞 |
| **pycdc** (Decompyle++) | C++ 二进制 | 1.0 – 3.13（跟随主干） | ★★★★（结构好，复杂表达式偶发 incomplete） | 新版本唯一稳定选择；输出伪代码级，失败块标 `# Unrecoverable` |
| **pycdas** | C++ 二进制 | 同上 | 反汇编 | pycdc 同包的反汇编器，比 Python dis 支持更多版本 |
| **PyLingual** | NLP 模型（PLDI'25 / IEEE S&P'25） | 3.6 – 3.14 | ★★★★★（论文级 SOTA） | pylingual.io 在线服务 + **可完全本地部署**；支持 `--trust-lnotab` 快速模式 |
| pychaos / toolnb / lddgo | 在线 | 各异（pychaos 支持 3.11-3.14） | 中 | 应急可用，同样存在上传隐私问题 |
| parallel-decompiler | Python | ≤3.8 | — | 按函数并行调用 u6/d3，解决大文件超时 |
| **xdis** | Python 库 | 全版本 | 反汇编/解析 | 不是反编译器，但是**跨版本解析 pyc/code object 的基石**，pylingual 也基于它 |

### 选型决策树

```
pyc 版本 ≤ 3.8 ? ──是──> uncompyle6 → decompyle3 → pycdc
      |
      否(3.9+) ──> pycdc ──失败/不完整──> PyLingual 本地兜底 ──仍失败──> xdis/pycdas 反汇编人工分析
```

### 宿主版本陷阱（极易踩坑）

- uncompyle6/decompyle3 用 **pip 装在本机 Python 3.12/3.13 上**，import 可能成功，但运行时对 opcode 表不兼容直接报错。
- 稳妥做法：`pyenv`/`conda` 起一个 **Python 3.8 虚拟环境**专门跑老引擎；高版本宿主上只依赖 pycdc 二进制 + xdis。
- pycdc 官方**不提供预编译二进制**，需自行 `cmake` 编译（Windows 也有第三方编译版流传，注意来源可信）。

---

## 三、PyInstaller 解包原理

### 3.1 打包产物结构（onefile）

```
[ ELF/PE 引导程序 bootloader ]
[ CArchive 归档 ]
   ├── TOC (目录): 每个条目 = 偏移/压缩长度/原始长度/压缩标志/类型码/名称
   ├── 用户脚本 pyc (类型码 's', 无文件头!)       <- 主目标
   ├── pyiboot01_bootstrap / pyi_rth_* 运行时钩子
   ├── pyimod01_archive / pyimod02_importers
   ├── PYZ-00.pyz (类型码 'z', 依赖模块集合)
   ├── struct.pyc / 各种 .pyd .dll .so
   └── ...
[ Cookie ]  位于文件尾部: magic "MEI\014\013\012\013\016" + 包长度 + TOC偏移 + Python版本号 + 运行库名
```

关键事实：

1. **PyInstaller 2.1+ 存入的脚本 pyc 被剥掉了 16 字节文件头**——这就是"补头"步骤的由来。
2. **PYZ** = ZlibArchive：`PYZ\0`(4) + pyc magic(4) + TOC偏移(4, 大端) + 各模块的 zlib 压缩 marshal 数据 + TOC（PyInstaller 6.x 的 TOC 为裸 marshal，旧版为 zlib 压缩）。
3. Cookie 中直接带有 **Python 版本号**（如 312 → 3.12），补头时不必盲猜。
4. `--key` 加密的包产出 `.pyc.encrypted`，密钥在 `pyimod00_crypto_key.pyc` 里（AES-CTR/CFB）。**PyInstaller ≥ 6.0 已移除 --key 加密功能**（官方认为形同虚设）。

### 3.2 标准手工流程（理解工具自动化的每一步）

```bash
# 1. 解包(优先 -ng 分支: 支持自动解密、自动补头)
python pyinstxtractor-ng.py target.exe
# 生成 target.exe_extracted/ 和 PYZ-00.pyz_extracted/

# 2. 找主文件: 与 exe 同名无后缀 / ng 版直接给出 *.pyc 且标注 Possible entry point
# 3. 老版 pyinstxtractor 需要手工补头:
#    打开 struct.pyc, 复制前 16 字节, 粘贴到主文件开头, 改名加 .pyc 后缀
# 4. 反编译
pycdc sample.pyc > sample.py          # 3.9+
uncompyle6 sample.pyc > sample.py     # ≤3.8
```

### 3.3 高频坑位

| 现象 | 原因 | 对策 |
|---|---|---|
| `PYZ-00.pyz_extracted` 为空 | 解包宿主 Python 版本与打包版本不一致，marshal 解析失败 | 换对应版本宿主 / 用 xdis 跨版本解析（PyRevKit 内置） |
| 反编译报 `Bad MAGIC` | 没补头或补错版本 | 按 cookie 版本号补头；或暴力枚举 |
| 主文件找不到 | ng 版已加 `.pyc` 后缀 / 被改名 | 按大小+入口点提示识别 |
| `.pyc.encrypted` | `--key` 打包 | 反编译 `pyimod00_crypto_key.pyc` 取密钥，AES 解密后再反编译 |
| exe 里搜不到 MEI cookie | 非 PyInstaller / 被二次加壳 | 换 Nuitka/py2exe 检测思路 |

---

## 四、其他打包器特征与对策

| 打包器 | 特征字符串 | 能否还原源码 | 对策 |
|---|---|---|---|
| **PyInstaller** | `MEI\014...` cookie、`_MEIPASS`、`python3x.dll` | ✅ 完全可还原 | pyinstxtractor-ng + 补头 + 反编译 |
| **py2exe** | `PY2EXE`、资源段 `PYTHONSCRIPT` | ✅ 可还原 | unpy2exe（需对应 Python 版本环境） |
| **cx_Freeze** | `cx_Freeze` | ✅ 可还原 | 直接在其 `library.zip` 里找 pyc |
| **Nuitka** | `Nuitka`、`__compiled__` | ❌ **C 编译，无字节码** | strings 提取常量/密钥；nuitka-static-unpacker 提取内嵌常量与模块结构；必要时 IDA/Ghidra |
| **Cython (.pyd)** | 原生扩展 | ❌ 编译为 C | 当 native 逆向处理 |
| **PyArmor** | `pyarmor_` 运行时、`__pyarmor__` | ⚠️ 加密字节码 | 运行时 dump、内存取证；CTF 中较少见 |

---

## 五、常见反反编译手段与应对（CTF 出题/解题双向视角）

| 手段 | 原理 | 应对 |
|---|---|---|
| **magic 篡改/抹除** | 改头让工具拒绝加载 | 按 §1.3 表修复；或暴力枚举所有 magic + marshal/xdis 校验（PyRevKit 自动） |
| **opcode 重映射** | 修改 opcode 数值表再定制解释器 | 对照标准表还原映射，xdis 自定义 opcode 表 |
| **字节码加密** | marshal 后 XOR/AES，运行时解密 exec | 动态调试 hook `exec`/`marshal.loads`；或静态找密钥 |
| **`exec(marshal.loads(...))` 嵌套** | 源码只剩一行 loader | 递归 dump 内层 code object |
| **PyInstaller --key** | AES 加密 pyc | pyimod00_crypto_key → AES-CTR 解密 |
| **Nuitka 编译** | 消灭字节码 | 放弃还原，转常量提取/动态分析 |
| **大文件拖垮 u6/d3** | 单函数失败则整体中断 | parallel-decompiler 按函数并行；或换 pycdc |
| **3.12+ 新语法** | 引擎跟不上版本 | PyLingual / pycdc 主干 / 反汇编人工读 |

---

## 六、PyRevKit 工具设计

### 6.1 设计目标

> 拖入 `.pyc` / 无头 pyc / PyInstaller exe，**一键**输出 `.py`。版本自动识别、头自动修复、引擎自动兜底、失败自动降级反汇编——把 §1~§5 的所有手工步骤全部自动化。

### 6.2 架构

```
                 ┌──────────────────────────────────────────────┐
 拖放/CLI ──────>│ ① 文件识别层 detect_file                     │
                 │   magic→pyc版本 / MZ+MEI→PyInstaller /       │
                 │   Nuitka/py2exe特征 / marshal裸数据→无头pyc  │
                 └──────┬───────────────────────────────────────┘
                        │
        ┌───────────────┼───────────────────┐
        ▼               ▼                   ▼
  ② PyInstaller    ③ 无头修复层         ④ 直接反编译
  解包层            repair_pyc_header      (标准pyc)
  - pyinstxtractor  - marshal初筛
    -ng(优先,支持    - xdis逐版本精校
     加密/自动补头)  - 非法opcode计分
  - 内置CArchive/    - cookie版本置顶
    PYZ解析器(零依赖)       │
        │               ▼
        │        ⑤ 反编译调度层
        │        ≤3.8: uncompyle6→decompyle3→pycdc
        │        ≥3.9: pycdc→PyLingual(可选)→…
        │        - ast.parse 语法验证防误报
        │        - 软/硬破损分级 + 长度评分选最优候选
        └──────>  ⑥ 兜底: xdis 反汇编 + co_consts/co_names
                  字符串提取报告(找flag直接 grep)
```

### 6.3 关键工程决策（均经过实测验证）

1. **引擎误报必须拦截**：decompyle3 对错误版本的 pyc 会以 returncode=0 输出错误文本。对策：输出强制过 `ast.parse`，老引擎语法不过即判失败；pycdc 允许伪代码但标记"硬破损"。
2. **多候选版本评分**：无头 pyc 修复会产生多个合法候选（3.11~3.14 的 code object 布局相近，xdis 全部通过）。实测发现**正确版本的反编译输出通常最长**（错误版本解析提前崩溃截断），故评分 = `长度 − 软破损100 − 硬破损300`，全部候选输出保留并打印评分榜。
3. **入口点优先**：一个 PyInstaller 包里有 100+ 标准库 pyc，全量反编译是灾难。pyinstxtractor-ng 输出中的 `Possible entry point` / CArchive 类型码 `s` 精确标识用户脚本，默认只反编译入口，`--all` 才全量。
4. **零依赖降级**：所有第三方组件（xdis/pyinstxtractor-ng/u6/d3/tkinterdnd2/pycdc）均为可选；内置 CArchive+PYZ 解包器保证裸 Python 环境也能解包，GUI 缺 tkinterdnd2 自动退化为文件选择框。
5. **console script 找不到的兼容**：pip 装的脚本常在 `~/.local/bin`（不在 PATH），工具按 PATH → ~/.local/bin → Windows Scripts 目录 → `python -c` 模块入口四级回退。
6. **不可 chmod 挂载点**：某些文件系统 chmod 静默失效，pycdc 二进制会被复制到缓存目录再赋权执行。

### 6.4 使用

```bash
# GUI（推荐）
python PyRevKit.py
#   拖入文件/文件夹 → 自动处理 → 日志区双击 [输出] 行预览源码

# CLI（可集成进 CTF Panel）
python PyRevKit.py sample.pyc -o out/
python PyRevKit.py target.exe --all          # 全量反编译所有模块
python PyRevKit.py --check                   # 检测引擎环境
python PyRevKit.py x.pyc --engine pycdc      # 指定引擎
python PyRevKit.py x.pyc --pylingual         # 启用在线 PyLingual 兜底(会上传!)
```

依赖（全部可选）：`pip install xdis pyinstxtractor-ng uncompyle6 decompyle3 tkinterdnd2`
pycdc 需自行编译放入 `tools/` 或在 GUI「引擎环境」中配置路径：

```bash
git clone https://github.com/zrax/pycdc && cd pycdc
# 有 cmake: cmake . && make -j
# 无 cmake 的应急编译法(单文件直编):
g++ -O2 -std=c++11 -I. $(ls *.cpp | grep -vE '^pycd(as|c)\.cpp') bytes/*.cpp pycdc.cpp -o pycdc
g++ -O2 -std=c++11 -I. $(ls *.cpp | grep -vE '^pycd(as|c)\.cpp') bytes/*.cpp pycdas.cpp -o pycdas
```

---

## 七、CTF 实战速查

1. 拿到 exe 先 `strings | grep -iE "python3[0-9]+\.dll|nuitka|py2exe"` 判打包器。
2. PyInstaller：直接拖进 PyRevKit；手工党 pyinstxtractor-ng → 补头 → pycdc。
3. pyc 反编译失败先看 magic（`xxd | head -1`），3.9+ 别浪费时间在 uncompyle6 上。
4. 全引擎失败时读反汇编报告：`co_consts`/`co_names` 里 flag、密钥、URL 经常是明文的。
5. PyLingual 对 3.10~3.13 复杂语法还原最好，但**上传即泄密**，比赛外传样本注意。
6. 出题人视角：想加难度就用 opcode remap / marshal 加密 / Nuitka，而不是删文件头——删头只是 10 秒的事。

---

## 参考

- zrax/pycdc（Decompyle++）: https://github.com/zrax/pycdc
- extremecoders-re/pyinstxtractor-ng: https://github.com/extremecoders-re/pyinstxtractor-ng
- rocky/python-uncompyle6 / python-decompile3: https://github.com/rocky
- PyLingual (Oakland 2025): https://pylingual.io / https://github.com/syssec-utd/pylingual
- pychd（3.0–3.14 magic 表与版本差异）: https://github.com/diohabara/pychd
- xdis: https://github.com/rocky/python-xdis
- nuitka-static-unpacker: https://github.com/DimaReverse/nuitka-static-unpacker
- parallel-decompiler（大 pyc 并行反编译）: https://github.com/ekcbw/parallel-decompiler
- PyInstaller 移除 --key 加密: https://github.com/pyinstaller/pyinstaller/pull/6999
