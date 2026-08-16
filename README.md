# ConfusionIMG 图片混淆工具

基于 **Hilbert 曲线** 与 **列置换算法** 的图片混淆/加密工具，提供图形界面（GUI）与命令行（CLI）两种使用方式，支持单张处理与批量处理。

## 特性

- 🖼️ **两种混淆核心**
  - **Hilbert 曲线**：对图像像素进行空间重排（`image_processing.py`）
  - **列置换**：对图像列做置换重排，内置基序列密钥（`极速混淆算法/`）
- 🖥️ **GUI（PySide6）**：单张 + 批量处理、拖拽导入、实时预览翻页、进度与 ETA 展示
- ⚙️ **CLI**：加密 / 解密 / 提取密钥，适合脚本化调用
- 🚀 **性能优化**：分块（tile）处理、多进程并行、CPU 与内存资源自适应、内存自动清理
- 🔧 **热替换进程数**：批量处理运行中可动态调整工作进程数（含 CPU 90% + 内存上限双重保护）

## 模块结构

```
Image.py                  # PySide6 图形界面主程序（单张/批量处理）
image_processing.py       # 核心图像处理模块（Hilbert 曲线、分块、多进程）
极速混淆算法/
├── main.py               # CLI 三合一：加密 / 解密 / 提取密钥
├── encrypt.py            # 独立加密工具（内置基序列 B）
├── decrypt.py            # 独立解密工具（内置基序列 B）
└── README.md             # 列置换算法原理说明
requirements.txt          # Python 依赖
```

## 安装

需要 Python 3.9+。

```bash
pip install -r requirements.txt
```

## 用法

### GUI 模式

```bash
python Image.py
```

支持拖拽图片或选择文件夹，选择「加密 / 解密 / 反色」模式后处理。

### CLI 模式（列置换算法）

```bash
# 加密
python 极速混淆算法/main.py encrypt 原图.png [输出.png]
python 极速混淆算法/encrypt.py 原图.png [输出.png]

# 解密
python 极速混淆算法/main.py decrypt 加密图.png [输出.png]
python 极速混淆算法/decrypt.py 加密图.png [输出.png]

# 提取密钥（用于扩展支持宽度 >25000 的图片）
python 极速混淆算法/main.py extract 原图.png 加密图.png
```

## 依赖

- `Pillow` — 图片读写
- `numpy` — 数组 / 置换运算
- `PySide6` — GUI 框架
- `psutil` — 系统资源检测
- `opencv-python` — CLI 工具读写（支持中文路径）

## 许可证

[MIT](./LICENSE)

---

> 更新日志见 [UPDATE_V7.0.md](./UPDATE_V7.0.md)。
