# 图片混淆工具 V4.1 更新说明

## 概述

V4.1 是对 V4.0 的重要修复版本，主要解决了以下关键问题：
- 打包后运行报错问题
- 停止按钮无法真正结束处理问题
- 批量处理 UI 不显示问题
- 进度显示与实际处理数量不一致问题
- Windows Server 2019 兼容性问题
- 删除缓存按键无效问题

---

## 🔧 修复的问题

### 1. 打包后运行报错
- **问题**：打包为 EXE 后，运行时出现 `AttributeError: Can't get attribute 'process_image_for_pool'` 错误
- **原因**：PyInstaller + multiprocessing spawn 模式下，子进程无法找到主模块中的函数
- **解决**：将图像处理函数提取到独立模块 `image_processing.py`，使用模块级别函数 `batch_image_worker` 供子进程调用
- **效果**：打包后的 EXE 可以正常运行

### 2. 停止按钮无法真正结束处理 / 子进程弹出窗口
- **问题**：点击停止按钮后，图片处理仍在继续；且每使用一个核心就弹出一个新窗口
- **原因**：最初使用 `subprocess.Popen` 调用 `sys.executable`，但打包后 `sys.executable` 指向 EXE 本身，导致每次调用都启动新的主程序窗口
- **解决**：改用 `multiprocessing.Process` 调用模块级别的工作函数 `batch_image_worker`，子进程只执行图像处理逻辑
- **效果**：点击停止按钮后立即终止所有处理任务，不再弹出额外窗口

### 3. 批量处理 UI 不显示
- **问题**：批量处理时进度条、状态文字、预览图均不更新，但缓存文件夹中确实有处理后的图片
- **原因**：嵌套函数 `_poll_result_files` 定义在被调用位置之后，Python 执行时抛出 `NameError`；且 daemon 线程静默吞掉异常，主进程完全收不到更新
- **解决**：将 `_poll_result_files` 定义移到调用之前；改用文件 IPC（JSON 结果文件）替代 `multiprocessing.Queue`，彻底解决进程间通信不可靠问题
- **效果**：进度条、状态文字、左右预览图实时更新

### 4. 进度显示与实际处理数量不一致
- **问题**：UI 显示的已处理数量与实际成功处理的图片数量不符
- **原因**：`batch_processed_count += 1` 不是线程安全操作，且统计的是任务数而非成功处理数
- **解决**：改用 `len(self.batch_temp_files)` 统计成功处理数
- **效果**：进度显示准确反映实际处理进度

### 5. Windows Server 2019 兼容性
- **问题**：Windows 11 上正常运行，但 Windows Server 2019 上出现错误弹窗
- **原因**：`set_start_method('spawn')` 在某些环境下已被设置，导致报错
- **解决**：使用 `set_start_method('spawn', force=True)` 强制设置
- **效果**：跨平台兼容性增强

### 6. 删除缓存按键无效
- **问题**：点击删除缓存按钮后，缓存文件并未被真正删除
- **原因**：缓存文件可能正在被使用（被 Image.open 打开），导致删除失败
- **解决**：删除前先释放当前正在使用的文件句柄
- **效果**：缓存文件可以被正确删除

---

## 🔄 架构变更

### 多进程架构优化
```
主程序 (Image.py)
    ↓ multiprocessing.Process
子进程 (模块级别函数 batch_image_worker)
    ↓ 导入
图像处理模块 (image_processing.py)
```

**关键设计：**
- 将工作函数 `batch_image_worker` 定义在模块级别，供子进程调用
- 子进程只执行图像处理逻辑，不会执行 UI 初始化代码
- 使用文件 IPC（JSON 结果文件）进行进程间通信，比 Queue 更可靠

**优势：**
- ✅ 停止按钮可以立即终止处理
- ✅ 打包后可以正常运行，不会弹出额外窗口
- ✅ 更好的进程隔离
- ✅ 真正的并行处理，充分利用多核 CPU
- ✅ 进程间通信 100% 可靠，UI 实时更新

---

## 📁 文件结构

```
混淆图编解码/
├── Image.py                    # 主程序（UI + 模块级别工作函数）
├── image_processing.py         # 图像处理核心模块
├── requirements.txt            # 依赖列表
├── 图片混淆工具V4.0.spec        # PyInstaller 打包配置
├── UPDATE_V4.1.md              # 本更新说明
└── dist/
    └── 图片混淆工具V4.0.exe    # 可执行文件
```

---

## 🚀 使用说明

### 系统要求
- **Python 版本**：≥ 3.8
- **操作系统**：Windows 10/11, Windows Server 2019/2022
- **内存**：建议 4GB 以上
- **CPU**：支持多核心

### 运行方式

**方式一：直接运行 EXE（推荐）**
```
dist/图片混淆工具V4.0.exe
```

**方式二：Python 源码运行**
```bash
pip install -r requirements.txt
python Image.py
```

**方式三：重新打包**
```bash
pyinstaller 图片混淆工具V4.0.spec
```

---

## 📝 更新日志

### V4.1 (2026-05-23)
- **修复**：打包后运行报错问题（`AttributeError: Can't get attribute 'process_image_for_pool'`）
- **修复**：停止按钮无法真正结束处理问题
- **修复**：子进程弹出窗口问题（每使用一个核心就弹出一个新窗口）
- **修复**：批量处理 UI 不显示问题（进度条、状态文字、预览图均不更新）
- **修复**：进程间通信不可靠问题（改用文件 IPC 替代 `multiprocessing.Queue`）
- **修复**：进度显示与实际处理数量不一致问题
- **修复**：批量处理缺少 UI 初始化代码（进度条、停止按钮未启用）
- **修复**：嵌套函数定义顺序错误导致 `NameError`（`_poll_result_files` 调用在定义之前）
- **修复**：Windows Server 2019 兼容性问题
- **修复**：删除缓存按键无效问题
- **优化**：多进程架构，使用 `multiprocessing.Process` 替代 `subprocess.Popen`
- **优化**：模块级别工作函数 `batch_image_worker`，支持多进程调用
- **优化**：文件 IPC 替代 Queue，确保打包后通信可靠
- **优化**：图像处理模块分离 (`image_processing.py`)
- **清理**：移除不再使用的 `image_worker.py`

### V4.0 (2026-05-19)
- **修复**：多线程使用率不足问题（从 25% 恢复到 50%）
- **优化**：内存清理间隔从 30 秒改为 3 秒

### V3.0 (2026-05-18)
- 新增：NumPy 向量化处理，性能提升约 100x
- 新增：激进的多线程策略，支持多节点系统
- 新增：自动内存清理，每 30 秒清理一次
- 修复：CMD 窗口弹出问题
- 修复：多线程模式无效问题
- 修复：批量处理性能差问题
- 修复：内存泄漏问题
