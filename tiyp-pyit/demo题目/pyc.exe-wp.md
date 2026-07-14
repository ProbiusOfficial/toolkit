# pyc.exe 逆向题 Writeup

## 1. 题目信息

- 文件：`pyc.exe`
- 类型：Windows PE 可执行文件（由 PyInstaller 打包的 Python 程序）
- 目标：输入正确的 flag，程序输出 `You get flag!`

## 2. 初步分析

使用 Python 读取文件头，可以看到它是标准的 Windows PE 文件：

```
b'MZ\x90\x00'
```

文件大小约 8 MB，怀疑是 PyInstaller 打包的 Python 程序（会把 Python 解释器、依赖库以及编译后的 `.pyc` 一起打包进一个 exe）。

## 3. 解包 PyInstaller exe

使用 `pyinstxtractor-ng` 提取 PyInstaller 打包的内容：

```bash
python -m pyinstxtractor_ng pyc.exe
```

关键输出：

```
[+] Processing pyc.exe
[+] Pyinstaller version: 2.1+
[+] Python version: 3.12
[+] Length of package: 7882425 bytes
[+] Found 67 files in CArchive
[+] Possible entry point: main.pyc
[+] Found 103 files in PYZ archive
[+] Successfully extracted pyinstaller archive: pyc.exe
```

解包后得到目录 `pyc.exe_extracted/`，核心文件：

- `pyc.exe_extracted/main.pyc`（入口脚本）
- `pyc.exe_extracted/PYZ-00.pyz_extracted/extra.pyc`（被导入的模块）

## 4. 反编译 / 反汇编 pyc

由于目标使用 Python 3.12 编译，普通反编译器可能不支持，因此使用 `xdis` 的 `pydisasm` 直接反汇编字节码。

### 4.1 `main.pyc`

```bash
pydisasm main.pyc
```

核心逻辑如下（已整理为伪代码）：

```python
import extra

user_input = input("plz input flag: ")
res = []
enc = [52, 41, 41, 57, 46, 60, 1, 10, 3, 25, 37, 19, 9, 37, 10, 3,
       14, 18, 21, 20, 37, 24, 3, 14, 31, 25, 21, 30, 31, 7]

for i in user_input:
    res.append(extra.cul(ord(i)))

for j in range(len(res)):
    if res[j] != enc[j]:
        print("Wrong flag!")
        exit()

print("You get flag!")
```

也就是说：

1. 读取用户输入；
2. 对每个字符的 ASCII 码调用 `extra.cul()`；
3. 将结果与内置列表 `enc` 逐位比较；
4. 全部相等则通过。

### 4.2 `extra.pyc`

```bash
pydisasm PYZ-00.pyz_extracted/extra.pyc
```

反汇编后得到 `extra.cul` 函数：

```python
def cul(data):
    return data ^ 122
```

即对输入整数与 `122` 做异或。

## 5. 还原 flag

已知：

```
extra.cul(ord(flag[i])) == enc[i]
=> ord(flag[i]) ^ 122 == enc[i]
=> flag[i] = chr(enc[i] ^ 122)
```

编写还原脚本：

```python
enc = (52, 41, 41, 57, 46, 60, 1, 10, 3, 25, 37, 19, 9, 37, 10, 3,
       14, 18, 21, 20, 37, 24, 3, 14, 31, 25, 21, 30, 31, 7)
flag = ''.join(chr(x ^ 122) for x in enc)
print(flag)
```

运行得到：

```
NSSCTF{pyc_is_python_bytecode}
```

## 6. 验证

将得到的 flag 输入原程序：

```powershell
'NSSCTF{pyc_is_python_bytecode}' | .\pyc.exe
```

输出：

```
plz input flag: You get flag!
```

验证通过。

## 7. Flag

```
NSSCTF{pyc_is_python_bytecode}
```

## 8. 用到的工具

- `pyinstxtractor-ng`：提取 PyInstaller 打包的 exe
- `xdis`（`pydisasm`）：Python 字节码反汇编
- Python 3.13（运行解包与计算脚本）

## 9. 总结

本题是一个典型的“PyInstaller 打包 Python 程序”逆向题。解题思路为：

1. 识别出程序为 PyInstaller 打包；
2. 提取出 `main.pyc` 与 `extra.pyc`；
3. 反汇编字节码，还原出 flag 校验逻辑；
4. 发现校验为简单的 XOR（密钥 `122`），直接逆运算得到 flag。
