#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import math
import os
import sys
import time
import shutil
import psutil
import gc
import multiprocessing
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from PIL import Image, ImageTk
import numpy as np
from image_processing import process_image_for_pool, encrypt_image, decrypt_image, invert_colors, tile_process
import ctypes
from ctypes import wintypes

# ===== 多进程工作函数（必须放在模块级别，供 multiprocessing.Process 调用）=====
def batch_image_worker(task):
    """
    批量处理图片的工作函数 - 必须定义在模块级别，供 multiprocessing.Process 调用
    处理完成后将结果写入临时JSON文件（避免Queue通信不可靠问题）
    """
    result_file = task['result_file']
    result = {'success': False, 'filename': task['original_name'], 'temp_path': None, 'error': None}
    
    try:
        from image_processing import encrypt_image, decrypt_image, invert_colors, tile_process
        
        input_path = task['input_path']
        output_path = task['output_path']
        mode = task['mode']
        tile_size = task['tile_size']
        
        if mode == 'encrypt':
            process_func = encrypt_image
        elif mode == 'decrypt':
            process_func = decrypt_image
        elif mode == 'invert':
            process_func = invert_colors
        else:
            process_func = encrypt_image
        
        tile_process(input_path, output_path, process_func, tile_size, None)
        result['success'] = True
        result['temp_path'] = output_path
    except Exception as e:
        result['success'] = False
        result['error'] = str(e)
    
    # 写入结果文件
    try:
        import json
        with open(result_file, 'w', encoding='utf-8') as f:
            json.dump(result, f)
    except Exception:
        pass  # 静默失败，结果文件写入失败不影响整体流程

# 希尔伯特曲线坐标缓存
_gilbert_cache = {}

# 增加PIL图片大小限制，支持处理更大的图片
Image.MAX_IMAGE_PIXELS = 1024 * 1024 * 1024  # 10亿像素限制

# 内存清理配置
MEMORY_CLEANUP_INTERVAL = 3  # 每3秒清理一次
_last_cleanup_time = 0
_memory_cleanup_enabled = True
_memory_cleanup_thread = None

def cleanup_memory(force=False):
    """
    清理内存中的无用内容
    
    Args:
        force (bool): 是否强制清理（忽略时间间隔）
    """
    global _last_cleanup_time
    
    now = time.time()
    
    # 如果不是强制清理，检查时间间隔
    if not force and (now - _last_cleanup_time) < MEMORY_CLEANUP_INTERVAL:
        return
    
    _last_cleanup_time = now
    
    try:
        # 收集垃圾
        gc.collect()
        
        # 清理希尔伯特曲线缓存（如果存在）
        if '_gilbert_cache' in globals():
            _gilbert_cache.clear()
        
        # 清理其他缓存（如果存在）
        # 可以在这里添加更多的缓存清理逻辑
        
    except Exception as e:
        # 忽略清理过程中的异常
        pass

def memory_cleanup_worker():
    """
    内存清理工作线程，每30秒清理一次内存
    """
    global _memory_cleanup_enabled
    
    while _memory_cleanup_enabled:
        cleanup_memory(force=True)
        time.sleep(MEMORY_CLEANUP_INTERVAL)

def start_memory_cleanup_thread():
    """
    启动内存自动清理线程
    """
    global _memory_cleanup_thread
    
    if _memory_cleanup_thread is None or not _memory_cleanup_thread.is_alive():
        _memory_cleanup_thread = threading.Thread(
            target=memory_cleanup_worker,
            daemon=True,
            name='MemoryCleanup'
        )
        _memory_cleanup_thread.start()

def stop_memory_cleanup_thread():
    """
    停止内存自动清理线程
    """
    global _memory_cleanup_enabled
    _memory_cleanup_enabled = False

# 修复 Windows 下多进程弹窗问题
# 设置 multiprocessing 启动方式为 spawn（Windows 推荐方式）
if sys.platform.startswith('win'):
    # 确保在打包后也能正常工作
    multiprocessing.freeze_support()
    # 设置启动方法为 spawn，避免创建控制台窗口
    try:
        multiprocessing.set_start_method('spawn', force=True)
    except RuntimeError:
        pass  # 如果已经设置过，忽略错误

# 移除有问题的 SilentProcessPoolExecutor，使用标准的 ProcessPoolExecutor
# 在 Windows 上，通过 pyinstaller 的 --windowed 参数来隐藏控制台窗口
# 对于 spawn 方式，子进程会继承父进程的窗口模式，所以不需要额外设置

# 模块级别的图片处理函数，供多进程调用
def process_image_for_pool(args):
    """
    供ProcessPoolExecutor调用的图片处理函数
    
    Args:
        args: (filename, input_dir, mode, temp_dir, tile_size)
    """
    filename, input_dir, mode, temp_dir, tile_size = args
    input_path = os.path.join(input_dir, filename)
    name, ext = os.path.splitext(filename)
    temp_path = os.path.join(temp_dir, f"{name}_{mode}{ext}")
    
    try:
        # 根据模式选择处理函数
        if mode == 'encrypt':
            process_func = encrypt_image
        elif mode == 'decrypt':
            process_func = decrypt_image
        elif mode == 'invert':
            process_func = invert_colors
        else:
            process_func = encrypt_image
        
        # 使用流式切片处理
        tile_process(
            input_path,
            temp_path,
            process_func,
            tile_size,
            None  # 单张图片不报告进度
        )
        return (True, filename, temp_path, None)
    except Exception as e:
        return (False, filename, None, str(e))


def calculate_optimal_tile_size():
    """
    根据系统内存自动计算最佳切片尺寸
    
    Returns:
        int: 最佳切片尺寸（像素）
    """
    resources = get_system_resources()
    total_memory = resources['total_memory']
    
    # 内存65%可用，RGBA模式每像素4字节
    usable_memory = total_memory * 0.65
    max_tile_area = usable_memory / 4  # RGBA模式
    max_tile_size = int(math.sqrt(max_tile_area))
    
    # 与物理安全上限16384取最小值
    max_tile_size = min(max_tile_size, 16384)
    
    # 向下取整到1024的倍数
    tile_size = (max_tile_size // 1024) * 1024
    tile_size = max(tile_size, 1024)  # 最小1024
    
    return tile_size


def format_eta(seconds):
    """格式化剩余时间"""
    if seconds < 0 or seconds > 86400:
        return "--:--"
    seconds = int(seconds)
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def tile_process(image_path, output_path, process_func, tile_size, progress_callback=None):
    """
    流式切片处理大图片
    
    Args:
        image_path: 输入图片路径
        output_path: 输出图片路径
        process_func: 处理函数（接受PIL Image，返回PIL Image）
        tile_size: 切片尺寸
        progress_callback: 进度回调函数，接收参数 (progress, eta)
            - progress: 0-100 的浮点数，表示完成百分比
            - eta: 预计剩余时间字符串，格式为 MM:SS 或 HH:MM:SS
    """
    start_time = time.time()
    
    with Image.open(image_path) as img:
        width, height = img.size
        mode = img.mode
        
        # 创建输出图像
        result_img = Image.new(mode, (width, height))
        
        # 计算总切片数
        tile_count_x = (width + tile_size - 1) // tile_size
        tile_count_y = (height + tile_size - 1) // tile_size
        total_tiles = tile_count_x * tile_count_y
        processed_tiles = 0
        
        # 逐切片处理
        for y in range(0, height, tile_size):
            for x in range(0, width, tile_size):
                # 计算切片边界
                box = (x, y, min(x + tile_size, width), min(y + tile_size, height))
                
                # 读取切片
                tile = img.crop(box)
                
                # 处理切片
                processed_tile = process_func(tile)
                
                # 粘贴回结果
                result_img.paste(processed_tile, box)
                
                # 释放内存
                del tile, processed_tile
                
                # 更新进度
                processed_tiles += 1
                if progress_callback:
                    progress = (processed_tiles / total_tiles) * 100
                    
                    # 计算预计剩余时间 - 基于已用时间和进度比例
                    elapsed_time = time.time() - start_time
                    if processed_tiles > 0:
                        # 计算总预计时间 = 已用时间 / 已完成比例
                        estimated_total_time = elapsed_time / (processed_tiles / total_tiles)
                        # 剩余时间 = 总预计时间 - 已用时间
                        eta_seconds = estimated_total_time - elapsed_time
                    else:
                        eta_seconds = 0
                    
                    # 确保剩余时间不为负数
                    eta_seconds = max(0, eta_seconds)
                    
                    eta_str = format_eta(eta_seconds)
                    should_continue = progress_callback(progress, eta_str)
                    if should_continue is False:
                        return  # 停止处理
                
                # 每处理10个切片执行一次垃圾回收，减轻CPU负担
                if processed_tiles % 10 == 0:
                    gc.collect()
        
        # 保存结果
        result_img.save(output_path, quality=95)
        return os.path.basename(output_path)


def get_system_resources():
    """
    获取系统资源信息
    
    Returns:
        dict: 包含CPU核心数、内存总量等信息
    """
    cpu_count = psutil.cpu_count(logical=True)
    total_memory = psutil.virtual_memory().total  # 字节
    
    return {
        'cpu_count': cpu_count,
        'total_memory': total_memory,
        'total_memory_gb': total_memory / (1024 ** 3)
    }


def detect_system_node_count():
    """
    检测系统实际可用的节点数量
    
    通过检测逻辑核心数来判断系统配置：
    - 小型系统：< 32 逻辑核心（单节点）
    - 中型系统：32-63 逻辑核心（可能是高性能单节点或低配多节点）
    - 大型系统：>= 64 逻辑核心（多节点工作站）
    
    Returns:
        int: 检测到的节点数量
    """
    try:
        logical_cpus = psutil.cpu_count(logical=True)
        
        if logical_cpus is None:
            return 1
        
        # 判断节点数量
        # 单节点通常最多64逻辑核心（考虑超线程）
        # 多节点工作站通常有>=64逻辑核心（如双路Xeon每路32核/64线程）
        if logical_cpus >= 64:
            # 多节点系统，假设是双节点（最常见配置）
            return 2
        elif logical_cpus >= 32:
            # 可能是高性能单节点或低配多节点，保守判断为单节点
            return 1
        else:
            # 小型系统，单节点
            return 1
    except Exception:
        return 1


def get_numa_socket_cores():
    """
    检测NUMA节点/物理CPU插槽数量，返回当前进程应绑定的CPU核心列表
    
    在多插槽（多路）服务器上，跨插槽访问内存会产生额外的总线调度延迟。
    此函数将工作进程绑定到同一个物理CPU插槽，避免跨NUMA节点通信。
    
    Returns:
        list or None: 应绑定的CPU核心列表（单插槽系统返回None）
    """
    try:
        import subprocess as _subprocess
        
        # 通过wmic获取物理CPU插槽数量
        result = _subprocess.run(
            'wmic cpu get NumberOfCores /format:csv',
            capture_output=True, text=True, shell=True,
            timeout=5
        )
        lines = [l.strip() for l in result.stdout.strip().split('\n') if l.strip()]
        socket_count = len(lines) - 1  # 减去csv表头行
        
        if socket_count < 2:
            return None
        
        total_logical = psutil.cpu_count(logical=True)
        cores_per_socket = total_logical // socket_count
        
        return list(range(cores_per_socket))
    except Exception:
        return None


def calculate_efficiency_mode_workers():
    """
    计算效率模式下的工作进程数和内存限制
    
    策略：
    - 双插槽（多节点）系统：仅使用单个物理CPU插槽的核心，避免跨总线调度延迟
    - 单插槽系统：使用总核心数的50%
    - 内存限制：系统总内存的65%
    
    Returns:
        dict: 包含worker数量、内存限制和CPU亲和性配置
    """
    resources = get_system_resources()
    cpu_count = resources['cpu_count']
    
    # 检测物理CPU插槽并获取应绑定的核心
    socket_cores = get_numa_socket_cores()
    
    if socket_cores is not None:
        # 双插槽系统：仅使用单个插槽的核心
        available_cores = len(socket_cores)
        worker_count = max(1, available_cores // 2)
        socket_count = cpu_count // available_cores
        mode_desc = f"NUMA优化 ({socket_count}路CPU，使用1路{available_cores}核)"
    else:
        # 单插槽系统：使用总核心数的50%
        worker_count = max(1, int(cpu_count * 0.5))
        mode_desc = "单节点模式"
        socket_cores = None
    
    # 内存限制：系统总内存的65%
    memory_limit = resources['total_memory'] * 0.65
    
    return {
        'worker_count': worker_count,
        'memory_limit': memory_limit,
        'memory_limit_gb': memory_limit / (1024 ** 3),
        'mode_desc': mode_desc,
        'socket_cores': socket_cores
    }


# 希尔伯特曲线坐标缓存
_gilbert_cache = {}




def process_single_image(input_path, output_path, mode):
    """
    处理单张图片（修复内存泄漏）
    
    Args:
        input_path: 输入图片路径
        output_path: 输出图片路径
        mode: 处理模式 ('encrypt', 'decrypt', 'invert')
    """
    result = None
    try:
        with Image.open(input_path) as img:
            if mode == 'encrypt':
                result = encrypt_image(img)
            elif mode == 'decrypt':
                result = decrypt_image(img)
            elif mode == 'invert':
                result = invert_colors(img)
            else:
                raise ValueError(f"未知的处理模式: {mode}")
        
        if result:
            result.save(output_path, quality=95)
            # 显式释放内存
            result.close()
            del result
            gc.collect()
        
        return os.path.basename(output_path)
    except Exception as e:
        # 清理可能存在的结果对象
        if result:
            try:
                result.close()
            except:
                pass
            del result
        gc.collect()
        raise e


def process_directory(input_dir, output_dir, mode, efficiency_mode=False, progress_callback=None):
    """
    批量处理目录中的图片
    
    Args:
        input_dir: 输入目录
        output_dir: 输出目录
        mode: 处理模式
        efficiency_mode: 是否使用效率模式
        progress_callback: 进度回调函数，返回False表示停止处理
    """
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
    
    supported_formats = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
    image_files = [f for f in os.listdir(input_dir) 
                   if f.lower().endswith(supported_formats)]
    
    if not image_files:
        msg = f"在 {input_dir} 中未找到支持的图片文件"
        if progress_callback:
            progress_callback(msg, type='info')
        else:
            print(msg)
        return
    
    total = len(image_files)
    msg = f"找到 {total} 张图片"
    if progress_callback:
        result = progress_callback(msg, type='info')
        if result is False:
            return
    else:
        print(msg)
    
    stop_processing = False
    
    if efficiency_mode:
        # 效率模式：多线程处理
        efficiency_config = calculate_efficiency_mode_workers()
        worker_count = efficiency_config['worker_count']
        
        msg = f"效率模式: 使用 {worker_count} 个线程"
        if progress_callback:
            result = progress_callback(msg, type='info')
            if result is False:
                return
        else:
            print(msg)
        
        processed = 0
        
        def worker_task(filename):
            input_path = os.path.join(input_dir, filename)
            name, ext = os.path.splitext(filename)
            output_filename = f"{name}_{mode}{ext}"
            output_path = os.path.join(output_dir, output_filename)
            
            try:
                result_filename = process_single_image(input_path, output_path, mode)
                return (True, result_filename, None)
            except Exception as e:
                return (False, filename, str(e))
        
        # 使用多进程代替多线程，突破GIL限制，充分利用多核CPU
        with ProcessPoolExecutor(max_workers=worker_count) as executor:
            # 提交所有任务
            futures = {}
            for f in image_files:
                input_path = os.path.join(input_dir, f)
                name, ext = os.path.splitext(f)
                output_filename = f"{name}_{mode}{ext}"
                output_path = os.path.join(output_dir, output_filename)
                future = executor.submit(process_single_image, input_path, output_path, mode)
                futures[future] = f
            
            for future in as_completed(futures):
                if stop_processing:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break
                    
                filename = futures[future]
                processed += 1
                
                try:
                    result_filename = future.result()
                    success = True
                    error = None
                except Exception as e:
                    success = False
                    error = str(e)
                    result_filename = filename
                
                if progress_callback:
                    result = progress_callback(
                        None, 
                        progress=(processed, total),
                        success=success,
                        filename=result_filename if success else filename,
                        error=error
                    )
                    if result is False:
                        stop_processing = True
                        executor.shutdown(wait=False, cancel_futures=True)
                        break
                else:
                    if success:
                        print(f"✓ {result_filename}")
                    else:
                        print(f"✗ {filename} - {error}")
                    print(f"进度: {processed}/{total} ({(processed/total*100):.1f}%)")
    else:
        # 节能模式：单线程处理
        msg = "节能模式: 单线程处理"
        if progress_callback:
            result = progress_callback(msg, type='info')
            if result is False:
                return
        else:
            print(msg)
        
        for idx, filename in enumerate(image_files, 1):
            if stop_processing:
                break
                
            input_path = os.path.join(input_dir, filename)
            name, ext = os.path.splitext(filename)
            output_filename = f"{name}_{mode}{ext}"
            output_path = os.path.join(output_dir, output_filename)
            
            try:
                process_single_image(input_path, output_path, mode)
                if progress_callback:
                    result = progress_callback(
                        None,
                        progress=(idx, total),
                        success=True,
                        filename=output_filename
                    )
                    if result is False:
                        stop_processing = True
                        break
                else:
                    print(f"✓ {output_filename}")
                    print(f"进度: {idx}/{total} ({(idx/total*100):.1f}%)")
            except Exception as e:
                if progress_callback:
                    result = progress_callback(
                        None,
                        progress=(idx, total),
                        success=False,
                        filename=filename,
                        error=str(e)
                    )
                    if result is False:
                        stop_processing = True
                        break
                else:
                    print(f"✗ 处理失败: {filename} - {str(e)}")
    
    done_msg = "处理完成！" if not stop_processing else "处理已停止"
    if progress_callback:
        progress_callback(done_msg, type='done')
    else:
        print(done_msg)


class ImageObfuscationApp:
    def __init__(self, root):
        self.root = root
        self.root.title("图片混淆工具 V5.0 - 希尔伯特曲线")
        self.root.geometry("1024x680")
        self.root.minsize(700, 550)
        
        # 设置窗口图标（如果有）
        try:
            self.root.iconbitmap(default=None)
        except:
            pass
        
        # 当前处理的图片
        self.current_image = None
        self.current_image_path = None
        self.processed_image = None
        self.processed_image_path = None
        self.processing = False
        self.should_stop = False  # 停止标志
        
        # 批量处理状态
        self.batch_processing = False
        self.batch_temp_files = []
        self.batch_errors = []
        
        # 初始化样式
        self.setup_styles()
        
        # 初始化UI
        self.setup_ui()
        self.update_system_info()
        
        # 计算最佳切片尺寸
        self.optimal_tile_size = calculate_optimal_tile_size()
    
    def setup_styles(self):
        """设置自定义样式"""
        style = ttk.Style()
        
        # 配置主题
        style.theme_use('clam')
        
        # 自定义按钮样式
        style.configure('Action.TButton',
                       padding=8,
                       font=('Microsoft YaHei', 10),
                       background='#4a90d9',
                       foreground='white')
        
        style.map('Action.TButton',
                  background=[('active', '#3a7bc8'), ('pressed', '#2d6ab3')])
        
        # 自定义标签样式
        style.configure('Header.TLabel',
                       font=('Microsoft YaHei', 16, 'bold'),
                       foreground='#2c3e50')
        
        style.configure('Status.TLabel',
                       font=('Microsoft YaHei', 9),
                       foreground='#7f8c8d')
        
        style.configure('Info.TLabel',
                       font=('Microsoft YaHei', 9),
                       foreground='#3498db')
        
        # 自定义框架样式
        style.configure('Card.TFrame',
                       background='#ffffff',
                       relief='solid',
                       borderwidth=1)
        
        # 自定义进度条样式
        style.configure('Custom.Horizontal.TProgressbar',
                       troughcolor='#ecf0f1',
                       background='#3498db',
                       thickness=8)
    
    def setup_ui(self):
        # 主容器 - 左右分栏布局
        self.main_container = ttk.Frame(self.root)
        self.main_container.pack(fill=tk.BOTH, expand=True)
        
        # 左侧控制面板
        self.left_panel = ttk.Frame(self.main_container, width=350)
        self.left_panel.pack(side="left", fill="y", padx=10, pady=10)
        self.left_panel.pack_propagate(False)  # 固定宽度
        
        # 右侧预览区域 - 覆盖剩余空白
        self.right_panel = ttk.Frame(self.main_container)
        self.right_panel.pack(side="right", fill=tk.BOTH, expand=True, padx=(0, 10), pady=10)
        
        # 主框架（左侧面板内）
        main_frame = ttk.Frame(self.left_panel)
        main_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        
        # 标题
        title_label = ttk.Label(
            main_frame, 
            text="📷 图片混淆工具", 
            font=("Microsoft YaHei", 16, "bold")
        )
        title_label.pack(pady=(0, 10))
        
        # 系统资源信息
        self.system_info_frame = ttk.LabelFrame(main_frame, text="系统资源", padding="10")
        self.system_info_frame.pack(fill=tk.X, pady=5)
        
        self.system_info_label = ttk.Label(
            self.system_info_frame,
            text="检测中...",
            font=("Microsoft YaHei", 9)
        )
        self.system_info_label.pack(anchor="w")
        
        # 运行模式选择
        mode_frame = ttk.LabelFrame(main_frame, text="运行模式", padding="10")
        mode_frame.pack(fill=tk.X, pady=5)
        
        self.efficiency_mode_var = tk.BooleanVar(value=True)
        
        ttk.Radiobutton(
            mode_frame,
            text="🌱 节能模式 (单进程)",
            variable=self.efficiency_mode_var,
            value=False,
            command=self.on_mode_changed
        ).pack(side=tk.LEFT, padx=(0, 30))
        
        ttk.Radiobutton(
            mode_frame,
            text="⚡ 效率模式 (多进程)",
            variable=self.efficiency_mode_var,
            value=True,
            command=self.on_mode_changed
        ).pack(side=tk.LEFT)
        
        self.mode_detail_label = ttk.Label(
            mode_frame,
            text="",
            foreground="gray",
            font=("Microsoft YaHei", 8)
        )
        self.mode_detail_label.pack(anchor="w", pady=(5, 0))
        
        # 处理模式选择
        process_mode_frame = ttk.LabelFrame(main_frame, text="处理模式", padding="10")
        process_mode_frame.pack(fill=tk.X, pady=5)
        
        self.process_mode_var = tk.StringVar(value="encrypt")
        process_modes = [
            ("🔒 混淆", "encrypt"),
            ("🔓 解混淆", "decrypt"),
            ("🎨 反色", "invert")
        ]
        
        mode_btn_frame = ttk.Frame(process_mode_frame)
        mode_btn_frame.pack(fill=tk.X)
        
        for text, mode in process_modes:
            ttk.Radiobutton(
                mode_btn_frame, 
                text=text, 
                variable=self.process_mode_var, 
                value=mode
            ).pack(side=tk.LEFT, padx=5)
        
        # 文件操作区
        file_frame = ttk.LabelFrame(main_frame, text="文件操作", padding="10")
        file_frame.pack(fill=tk.X, pady=5)
        
        btn_frame = ttk.Frame(file_frame)
        btn_frame.pack(fill=tk.X)
        
        ttk.Button(
            btn_frame, 
            text="📂 选择图片", 
            command=self.select_image
        ).pack(side=tk.LEFT, padx=5)
        
        ttk.Button(
            btn_frame, 
            text="📁 批量处理", 
            command=self.batch_process
        ).pack(side=tk.LEFT, padx=5)
        
        ttk.Button(
            btn_frame, 
            text="🗑️ 清除缓存", 
            command=self.clear_cache
        ).pack(side=tk.LEFT, padx=5)
        
        self.file_label = ttk.Label(
            file_frame, 
            text="拖拽图片或目录到窗口 | 或点击上方按钮选择文件", 
            foreground="gray"
        )
        self.file_label.pack(pady=5)
        
        # 处理按钮
        process_frame = ttk.LabelFrame(main_frame, text="操作", padding="10")
        process_frame.pack(fill=tk.X, pady=5)
        
        btn_container = ttk.Frame(process_frame)
        btn_container.pack(fill=tk.X)
        
        self.process_btn = ttk.Button(
            btn_container, 
            text="🚀 开始处理", 
            command=self.process_image,
            state=tk.DISABLED,
            width=10
        )
        self.process_btn.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        
        self.save_btn = ttk.Button(
            btn_container, 
            text="💾 保存结果", 
            command=self.save_image,
            state=tk.DISABLED,
            width=10
        )
        self.save_btn.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        
        self.stop_btn = ttk.Button(
            btn_container, 
            text="🛑 停止", 
            command=self.stop_process,
            state=tk.DISABLED,
            width=6
        )
        self.stop_btn.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        
        self.reset_btn = ttk.Button(
            btn_container, 
            text="🔄 复位", 
            command=self.reset_app,
            state=tk.NORMAL,
            width=6
        )
        self.reset_btn.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        
        # 进度条 - 改为实际进度
        self.progress = ttk.Progressbar(
            main_frame, 
            mode='determinate'
        )
        self.progress.pack(fill=tk.X, pady=5)
        
        # 状态栏
        self.status_label = ttk.Label(
            main_frame, 
            text="就绪", 
            foreground="gray"
        )
        self.status_label.pack(pady=(5, 2))
        
        # 硬件状态显示区域
        self.hardware_frame = ttk.LabelFrame(main_frame, text="硬件状态", padding="5")
        self.hardware_frame.pack(fill=tk.X, pady=(0, 10))
        
        # CPU 占用率
        self.cpu_label = ttk.Label(self.hardware_frame, text="CPU: --%")
        self.cpu_label.pack(side=tk.LEFT, padx=10)
        
        # 内存使用量
        self.memory_label = ttk.Label(self.hardware_frame, text="内存: -- GB / -- GB")
        self.memory_label.pack(side=tk.LEFT, padx=10)
        
        # 磁盘占用率
        self.disk_label = ttk.Label(self.hardware_frame, text="磁盘: --%")
        self.disk_label.pack(side=tk.LEFT, padx=10)
        
        # GPU 占用率
        self.gpu_label = ttk.Label(self.hardware_frame, text="GPU: --%")
        self.gpu_label.pack(side=tk.LEFT, padx=10)
        
        # 启动硬件状态更新定时器
        self.update_hardware_status()
        
        # 右侧预览区域 - 覆盖剩余空白
        self.preview_frame = ttk.LabelFrame(self.right_panel, text="预览", padding="10")
        self.preview_frame.pack(fill=tk.BOTH, expand=True)
        
        # 获取屏幕分辨率
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        self.max_preview_height = screen_height - 150  # 减去窗口边框
        
        # 创建左右分栏布局
        self.preview_splitter = ttk.PanedWindow(self.preview_frame, orient=tk.HORIZONTAL)
        self.preview_splitter.pack(fill=tk.BOTH, expand=True)
        
        # 左侧：处理前图片
        self.original_frame = ttk.LabelFrame(self.preview_splitter, text="处理前", padding="5")
        self.preview_splitter.add(self.original_frame, weight=1)
        
        # 右侧：处理后图片
        self.processed_frame = ttk.LabelFrame(self.preview_splitter, text="处理后", padding="5")
        self.preview_splitter.add(self.processed_frame, weight=1)
        
        # 左侧画布
        self.original_canvas = tk.Canvas(self.original_frame, bg="#f5f5f5")
        self.original_scrollbar_y = ttk.Scrollbar(self.original_frame, orient="vertical", command=self.original_canvas.yview)
        self.original_scrollbar_x = ttk.Scrollbar(self.original_frame, orient="horizontal", command=self.original_canvas.xview)
        
        self.original_canvas.configure(
            yscrollcommand=self.original_scrollbar_y.set,
            xscrollcommand=self.original_scrollbar_x.set
        )
        
        self.original_inner = ttk.Frame(self.original_canvas)
        self.original_canvas.create_window((0, 0), window=self.original_inner, anchor="nw")
        
        self.original_inner.bind(
            "<Configure>",
            lambda e: self.original_canvas.configure(scrollregion=self.original_canvas.bbox("all"))
        )
        
        self.original_label = ttk.Label(
            self.original_inner, 
            text="请选择图片", 
            foreground="gray"
        )
        self.original_label.pack(expand=True, pady=30)
        
        # 左侧布局
        self.original_canvas.pack(side="left", fill="both", expand=True)
        self.original_scrollbar_y.pack(side="right", fill="y")
        self.original_scrollbar_x.pack(side="bottom", fill="x")
        
        # 右侧画布
        self.processed_canvas = tk.Canvas(self.processed_frame, bg="#f5f5f5")
        self.processed_scrollbar_y = ttk.Scrollbar(self.processed_frame, orient="vertical", command=self.processed_canvas.yview)
        self.processed_scrollbar_x = ttk.Scrollbar(self.processed_frame, orient="horizontal", command=self.processed_canvas.xview)
        
        self.processed_canvas.configure(
            yscrollcommand=self.processed_scrollbar_y.set,
            xscrollcommand=self.processed_scrollbar_x.set
        )
        
        self.processed_inner = ttk.Frame(self.processed_canvas)
        self.processed_canvas.create_window((0, 0), window=self.processed_inner, anchor="nw")
        
        self.processed_inner.bind(
            "<Configure>",
            lambda e: self.processed_canvas.configure(scrollregion=self.processed_canvas.bbox("all"))
        )
        
        self.processed_label = ttk.Label(
            self.processed_inner, 
            text="处理后图片", 
            foreground="gray"
        )
        self.processed_label.pack(expand=True, pady=30)
        
        # 右侧布局
        self.processed_canvas.pack(side="left", fill="both", expand=True)
        self.processed_scrollbar_y.pack(side="right", fill="y")
        self.processed_scrollbar_x.pack(side="bottom", fill="x")
        
        # 绑定鼠标滚轮事件
        self.original_canvas.bind("<MouseWheel>", self.on_original_mousewheel)
        self.original_canvas.bind("<Button-4>", self.on_original_mousewheel_linux)
        self.original_canvas.bind("<Button-5>", self.on_original_mousewheel_linux)
        self.processed_canvas.bind("<MouseWheel>", self.on_processed_mousewheel)
        self.processed_canvas.bind("<Button-4>", self.on_processed_mousewheel_linux)
        self.processed_canvas.bind("<Button-5>", self.on_processed_mousewheel_linux)
        
        # 保存当前预览图片尺寸
        self.current_original_width = 0
        self.current_original_height = 0
        self.current_processed_width = 0
        self.current_processed_height = 0
    
    def update_system_info(self):
        """更新系统资源信息"""
        try:
            resources = get_system_resources()
            efficiency = calculate_efficiency_mode_workers()
            mode_desc = efficiency.get('mode_desc', '效率模式')
            
            info_text = (
                f"CPU: {resources['cpu_count']} 核 | "
                f"内存: {resources['total_memory_gb']:.1f} GB | "
                f"{mode_desc}: {efficiency['worker_count']} 进程"
            )
            
            self.system_info_label.config(text=info_text)
        except Exception as e:
            self.system_info_label.config(text=f"无法获取系统信息: {str(e)}")
    
    def on_mode_changed(self):
        """运行模式改变时的回调"""
        efficiency = calculate_efficiency_mode_workers()
        
        if self.efficiency_mode_var.get():
            mode_desc = efficiency.get('mode_desc', '效率模式')
            detail = (
                f"{mode_desc} | {efficiency['worker_count']} 个进程 | "
                f"内存限制: {efficiency['memory_limit_gb']:.1f} GB"
            )
        else:
            detail = "单线程处理，资源占用较低 | 适用于小批量处理"
        
        self.mode_detail_label.config(text=detail)
    
    def select_image(self):
        file_path = filedialog.askopenfilename(
            title="选择图片",
            filetypes=[
                ("图片文件", "*.jpg *.jpeg *.png *.bmp *.webp"),
                ("所有文件", "*.*")
            ]
        )
        
        if file_path:
            # 删除上一张处理后的临时文件
            self.cleanup_temp_file()
            
            # 重置停止标志和按钮状态
            self.should_stop = False
            self.stop_btn.config(state=tk.DISABLED)
            
            # 清除批量处理状态
            self.batch_input_dir = None
            self.batch_files = None
            self.batch_total = 0
            self.batch_mode = None
            
            self.current_image_path = file_path
            self.file_label.config(text=os.path.basename(file_path))
            
            try:
                # 只临时加载图片生成缩略图用于预览
                with Image.open(file_path) as img:
                    self.show_preview(img)
                self.process_btn.config(state=tk.NORMAL)
                self.processed_image = None
                self.processed_image_path = None
                self.save_btn.config(state=tk.DISABLED)
                self.status_label.config(text="已加载图片")
            except Exception as e:
                messagebox.showerror("错误", f"无法打开图片: {str(e)}")
    
    def cleanup_temp_file(self):
        """清理上一张处理后的临时文件"""
        if hasattr(self, 'processed_image_path') and self.processed_image_path:
            try:
                # 检查是否是临时文件夹中的文件
                temp_dir = os.path.join(os.getcwd(), 'obfuscation')
                if self.processed_image_path.startswith(temp_dir):
                    if os.path.exists(self.processed_image_path):
                        os.remove(self.processed_image_path)
            except Exception as e:
                pass
            self.processed_image_path = None
    
    def clear_cache(self):
        """清除临时文件夹内所有文件"""
        # 先清理当前正在使用的临时文件
        self.cleanup_temp_file()
        
        temp_dir = os.path.join(os.getcwd(), 'obfuscation')
        
        if not os.path.exists(temp_dir):
            messagebox.showinfo("提示", "缓存文件夹不存在")
            return
        
        # 统计要删除的文件数量
        files_to_delete = []
        for filename in os.listdir(temp_dir):
            file_path = os.path.join(temp_dir, filename)
            if os.path.isfile(file_path):
                files_to_delete.append(file_path)
        
        if not files_to_delete:
            messagebox.showinfo("提示", "缓存文件夹为空")
            return
        
        # 确认删除
        confirm = messagebox.askyesno(
            "确认删除", 
            f"确定要删除缓存文件夹中的 {len(files_to_delete)} 个文件吗？"
        )
        
        if confirm:
            deleted_count = 0
            for file_path in files_to_delete:
                try:
                    os.remove(file_path)
                    deleted_count += 1
                except Exception as e:
                    pass
            
            messagebox.showinfo("成功", f"已删除 {deleted_count} 个缓存文件")
            self.status_label.config(text=f"已清理 {deleted_count} 个缓存文件")
    
    def stop_process(self):
        """停止当前处理"""
        self.should_stop = True
        self.stop_btn.config(state=tk.DISABLED)
        self.status_label.config(text="正在停止...")
        
        # 终止所有正在运行的子进程
        if hasattr(self, 'processes') and self.processes:
            for p in self.processes:
                try:
                    if p.is_alive():
                        p.terminate()
                except Exception:
                    pass
            self.processes = []
        
        # 如果是批量处理，也设置批量处理标志
        if hasattr(self, 'batch_processing') and self.batch_processing:
            self.batch_processing = False
    
    def reset_app(self):
        """复位应用到初始状态 - 不清空缓存文件夹"""
        # 停止正在进行的处理
        if self.processing or (hasattr(self, 'batch_processing') and self.batch_processing):
            self.should_stop = True
            if hasattr(self, 'batch_processing'):
                self.batch_processing = False
        
        # 终止所有正在运行的子进程
        if hasattr(self, 'processes') and self.processes:
            for p in self.processes:
                try:
                    if p.is_alive():
                        p.terminate()
                except Exception:
                    pass
            self.processes = []
        
        # 重置所有状态
        self.current_image = None
        self.current_image_path = None
        self.processed_image = None
        self.processed_image_path = None
        self.processing = False
        self.should_stop = False
        
        # 重置批量处理状态
        self.batch_input_dir = None
        self.batch_files = None
        self.batch_total = 0
        self.batch_mode = None
        if hasattr(self, 'batch_processing'):
            self.batch_processing = False
            self.batch_temp_files = []
            self.batch_errors = []
        
        # 重置UI
        self.file_label.config(text="未选择文件")
        self.progress['value'] = 0
        self.status_label.config(text="就绪")
        
        # 重置按钮状态
        self.process_btn.config(state=tk.DISABLED)
        self.save_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.DISABLED)
        
        # 清空左侧预览区域（处理前）
        self.original_label.config(text="请选择图片", image="")
        for widget in self.original_inner.winfo_children():
            if widget != self.original_label:
                widget.destroy()
        
        # 清空右侧预览区域（处理后）
        self.processed_label.config(text="处理后图片", image="")
        for widget in self.processed_inner.winfo_children():
            if widget != self.processed_label:
                widget.destroy()
    
    def show_preview(self, img):
        """显示图片预览（兼容旧代码）"""
        self.show_original_preview(img)
    
    def show_original_preview(self, img):
        """显示处理前图片预览"""
        canvas_width = self.original_canvas.winfo_width()
        if canvas_width < 100:
            canvas_width = 400
        
        max_preview_width = canvas_width - 40
        max_preview_height = self.max_preview_height
        
        img_width, img_height = img.size
        
        width_ratio = max_preview_width / img_width
        height_ratio = max_preview_height / img_height
        ratio = min(width_ratio, height_ratio, 1.0)
        
        new_width = int(img_width * ratio)
        new_height = int(img_height * ratio)
        
        self.current_original_width = new_width
        self.current_original_height = new_height
        
        self.original_inner.config(width=new_width, height=new_height)
        
        if new_height > max_preview_height or new_width > max_preview_width:
            self.original_canvas.config(height=max_preview_height)
            self.original_scrollbar_y.pack(side="right", fill="y")
            if new_width > max_preview_width:
                self.original_scrollbar_x.pack(side="bottom", fill="x")
            else:
                self.original_scrollbar_x.pack_forget()
        else:
            self.original_canvas.config(height=new_height + 20)
            self.original_scrollbar_y.pack_forget()
            self.original_scrollbar_x.pack_forget()
        
        img_resized = img.copy()
        img_resized.thumbnail((new_width, new_height), Image.Resampling.LANCZOS)
        
        photo = ImageTk.PhotoImage(img_resized)
        self.original_label.config(image=photo, text="")
        self.original_label.image = photo
        
        self.original_canvas.update_idletasks()
        self.original_canvas.configure(scrollregion=self.original_canvas.bbox("all"))
    
    def show_processed_preview(self, img):
        """显示处理后图片预览"""
        canvas_width = self.processed_canvas.winfo_width()
        if canvas_width < 100:
            canvas_width = 400
        
        max_preview_width = canvas_width - 40
        max_preview_height = self.max_preview_height
        
        img_width, img_height = img.size
        
        width_ratio = max_preview_width / img_width
        height_ratio = max_preview_height / img_height
        ratio = min(width_ratio, height_ratio, 1.0)
        
        new_width = int(img_width * ratio)
        new_height = int(img_height * ratio)
        
        self.current_processed_width = new_width
        self.current_processed_height = new_height
        
        self.processed_inner.config(width=new_width, height=new_height)
        
        if new_height > max_preview_height or new_width > max_preview_width:
            self.processed_canvas.config(height=max_preview_height)
            self.processed_scrollbar_y.pack(side="right", fill="y")
            if new_width > max_preview_width:
                self.processed_scrollbar_x.pack(side="bottom", fill="x")
            else:
                self.processed_scrollbar_x.pack_forget()
        else:
            self.processed_canvas.config(height=new_height + 20)
            self.processed_scrollbar_y.pack_forget()
            self.processed_scrollbar_x.pack_forget()
        
        img_resized = img.copy()
        img_resized.thumbnail((new_width, new_height), Image.Resampling.LANCZOS)
        
        photo = ImageTk.PhotoImage(img_resized)
        self.processed_label.config(image=photo, text="")
        self.processed_label.image = photo
        
        self.processed_canvas.update_idletasks()
        self.processed_canvas.configure(scrollregion=self.processed_canvas.bbox("all"))
    
    def on_original_mousewheel(self, event):
        """左侧画布Windows鼠标滚轮事件处理"""
        scroll_speed = 3
        current_y = self.original_canvas.yview()[0]
        delta = event.delta / 120
        new_y = current_y - delta * scroll_speed * 0.1
        new_y = max(0.0, min(new_y, 1.0))
        self.original_canvas.yview_moveto(new_y)
    
    def on_original_mousewheel_linux(self, event):
        """左侧画布Linux鼠标滚轮事件处理"""
        scroll_speed = 3
        if event.num == 4:
            self.original_canvas.yview_scroll(-scroll_speed, "units")
        elif event.num == 5:
            self.original_canvas.yview_scroll(scroll_speed, "units")
    
    def on_processed_mousewheel(self, event):
        """右侧画布Windows鼠标滚轮事件处理"""
        scroll_speed = 3
        current_y = self.processed_canvas.yview()[0]
        delta = event.delta / 120
        new_y = current_y - delta * scroll_speed * 0.1
        new_y = max(0.0, min(new_y, 1.0))
        self.processed_canvas.yview_moveto(new_y)
    
    def on_processed_mousewheel_linux(self, event):
        """右侧画布Linux鼠标滚轮事件处理"""
        scroll_speed = 3
        if event.num == 4:
            self.processed_canvas.yview_scroll(-scroll_speed, "units")
        elif event.num == 5:
            self.processed_canvas.yview_scroll(scroll_speed, "units")
    
    def process_image(self):
        """处理图片 - 根据当前模式选择单张或批量处理"""
        # 检查是否处于批量模式
        if hasattr(self, 'batch_input_dir') and self.batch_input_dir:
            # 批量处理模式
            self.should_stop = False  # 重置停止标志
            self.start_batch_process(self.batch_input_dir, self.batch_mode, self.batch_files)
            return
        
        # 单张处理模式
        if not self.current_image_path:
            return
        
        mode = self.process_mode_var.get()
        self.should_stop = False  # 重置停止标志
        
        def do_process():
            self.processing = True
            self.process_btn.config(state=tk.DISABLED)
            self.stop_btn.config(state=tk.NORMAL)  # 启用停止按钮
            self.progress['value'] = 0
            self.status_label.config(text="处理中... 0%")
            
            try:
                # 创建临时文件夹
                temp_dir = os.path.join(os.getcwd(), 'obfuscation')
                if not os.path.exists(temp_dir):
                    os.makedirs(temp_dir)
                
                # 生成临时输出路径
                filename = os.path.basename(self.current_image_path)
                name, ext = os.path.splitext(filename)
                output_path = os.path.join(temp_dir, f"{name}_{mode}{ext}")
                
                # 根据模式选择处理函数
                if mode == 'encrypt':
                    process_func = encrypt_image
                elif mode == 'decrypt':
                    process_func = decrypt_image
                elif mode == 'invert':
                    process_func = invert_colors
                else:
                    raise ValueError(f"未知处理模式: {mode}")
                
                # 使用流式切片处理
                def progress_update(progress, eta="--:--"):
                    if self.should_stop:
                        self.processing = False
                        return False
                    if not self.processing:
                        return
                    self.progress['value'] = progress
                    self.status_label.config(text=f"处理中... {progress:.1f}%")
                    return True
                
                tile_process(
                    self.current_image_path,
                    output_path,
                    process_func,
                    self.optimal_tile_size,
                    progress_update
                )
                
                # 保存输出路径
                self.processed_image_path = output_path
                
                if self.processing and not self.should_stop:
                    # 处理完成后自动显示结果图
                    self.root.after(0, lambda: self.load_processed_image(output_path))
                else:
                    self.root.after(0, lambda: self.on_process_stopped())
            except Exception as e:
                self.root.after(0, lambda: self.on_process_error(e))
            finally:
                self.processing = False
                self.root.after(0, lambda: self.stop_btn.config(state=tk.DISABLED))
        
        threading.Thread(target=do_process, daemon=True).start()
    
    def load_processed_image(self, image_path):
        """加载并展示处理后的结果图"""
        try:
            with Image.open(image_path) as img:
                self.show_processed_preview(img)
                # 保存图片对象用于保存
                self.processed_image = img.copy()
            self.save_btn.config(state=tk.NORMAL)
            self.process_btn.config(state=tk.NORMAL)
            self.progress['value'] = 100
            self.status_label.config(text="处理完成！")
        except Exception as e:
            self.on_process_error(e)
    
    def on_process_stopped(self):
        """处理停止后的回调"""
        self.progress['value'] = 0
        self.status_label.config(text="已停止")
        self.process_btn.config(state=tk.NORMAL)
    
    def on_process_complete(self):
        """处理完成后的回调"""
        self.progress['value'] = 100
        self.status_label.config(text="处理完成！请点击保存按钮输出图片")
        self.save_btn.config(state=tk.NORMAL)
        self.process_btn.config(state=tk.NORMAL)
    
    def on_process_error(self, error):
        """处理错误"""
        messagebox.showerror("错误", f"处理失败: {str(error)}")
        self.process_btn.config(state=tk.NORMAL)
        self.status_label.config(text="处理失败")
    
    def save_image(self):
        """保存图片"""
        if not self.processed_image_path:
            return
        
        default_name = ""
        if self.current_image_path:
            name, ext = os.path.splitext(os.path.basename(self.current_image_path))
            mode = self.process_mode_var.get()
            default_name = f"{name}_{mode}{ext}"
        
        save_path = filedialog.asksaveasfilename(
            title="保存图片",
            defaultextension=".jpg",
            initialfile=default_name,
            filetypes=[
                ("JPEG图片", "*.jpg"),
                ("PNG图片", "*.png"),
                ("BMP图片", "*.bmp"),
                ("所有文件", "*.*")
            ]
        )
        
        if save_path:
            try:
                # 从临时文件读取处理后的图片并保存
                with Image.open(self.processed_image_path) as img:
                    img.save(save_path, quality=95)
                self.status_label.config(text=f"已保存: {os.path.basename(save_path)}")
                messagebox.showinfo("成功", "图片保存成功！")
            except Exception as e:
                messagebox.showerror("错误", f"保存失败: {str(e)}")
    
    def batch_process(self):
        """批量处理 - 仅选择输入目录，不自动开始处理"""
        input_dir = filedialog.askdirectory(title="选择输入目录")
        if not input_dir:
            return
        
        # 收集所有要处理的图片
        supported_formats = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
        image_files = [f for f in os.listdir(input_dir) 
                       if f.lower().endswith(supported_formats)]
        
        if not image_files:
            messagebox.showinfo("提示", "在输入目录中未找到支持的图片文件")
            return
        
        # 保存批量处理参数，不自动开始处理
        self.batch_input_dir = input_dir
        self.batch_files = image_files
        self.batch_total = len(image_files)
        self.batch_mode = self.process_mode_var.get()
        
        # 更新状态显示
        self.file_label.config(text=f"批量模式: {os.path.basename(input_dir)} ({len(image_files)} 张图片)")
        self.status_label.config(text=f"已选择批量处理目录，共 {len(image_files)} 张图片")
        
        # 启用开始处理按钮
        self.process_btn.config(state=tk.NORMAL)
    
    def handle_dropped_files(self, file_paths):
        """处理拖拽进来的文件"""
        supported_formats = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
        image_files = []
        dirs = []
        
        for path in file_paths:
            if os.path.isfile(path) and path.lower().endswith(supported_formats):
                image_files.append(path)
            elif os.path.isdir(path):
                dirs.append(path)
        
        # 如果拖入的是目录，按批量处理模式处理
        if dirs and not image_files:
            for d in dirs:
                files = [f for f in os.listdir(d) if f.lower().endswith(supported_formats)]
                if files:
                    self.batch_input_dir = d
                    self.batch_files = files
                    self.batch_total = len(files)
                    self.batch_mode = self.process_mode_var.get()
                    self.file_label.config(text=f"批量模式: {os.path.basename(d)} ({len(files)} 张)")
                    self.status_label.config(text=f"拖入目录，共 {len(files)} 张图片，点击开始处理")
                    self.process_btn.config(state=tk.NORMAL)
                    return
            return
        
        # 拖入的是单张图片
        if len(image_files) == 1:
            self.cleanup_temp_file()
            self.should_stop = False
            self.stop_btn.config(state=tk.DISABLED)
            self.batch_input_dir = None
            self.batch_files = None
            self.batch_total = 0
            self.batch_mode = None
            self.current_image_path = image_files[0]
            self.file_label.config(text=os.path.basename(image_files[0]))
            try:
                with Image.open(image_files[0]) as img:
                    self.show_preview(img)
                self.process_btn.config(state=tk.NORMAL)
                self.processed_image = None
                self.processed_image_path = None
                self.save_btn.config(state=tk.DISABLED)
                self.status_label.config(text="已加载图片（拖拽）")
            except Exception as e:
                messagebox.showerror("错误", f"无法打开图片: {str(e)}")
        elif len(image_files) > 1:
            parent_dir = os.path.dirname(image_files[0])
            self.batch_input_dir = parent_dir
            self.batch_files = [os.path.basename(f) for f in image_files]
            self.batch_total = len(self.batch_files)
            self.batch_mode = self.process_mode_var.get()
            self.file_label.config(text=f"批量模式: {len(image_files)} 张图片（拖拽）")
            self.status_label.config(text=f"拖入 {len(image_files)} 张图片，点击开始处理")
            self.process_btn.config(state=tk.NORMAL)
    
    def start_batch_process(self, input_dir, mode, image_files):
        """开始多进程并行批量处理"""
        self.batch_input_dir = input_dir
        self.batch_mode = mode
        self.batch_files = image_files
        self.batch_total = len(image_files)
        self.batch_processing = True
        self.should_stop = False  # 重置停止标志
        self.batch_temp_files = []  # 存储临时文件路径
        self.batch_errors = []  # 错误记录
        self.processes = []  # 存储正在运行的子进程
        self.batch_start_time = time.time()  # 记录开始时间
        
        # 创建临时文件夹
        self.temp_dir = os.path.join(os.getcwd(), 'obfuscation')
        if not os.path.exists(self.temp_dir):
            os.makedirs(self.temp_dir)
        
        self.status_label.config(text=f"批量处理开始，共 {self.batch_total} 张图片")
        self.process_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)  # 启用停止按钮
        self.save_btn.config(state=tk.DISABLED)
        self.progress['value'] = 0  # 重置进度条
        
        # 根据效率模式选择工作进程数
        if self.efficiency_mode_var.get():
            efficiency_config = calculate_efficiency_mode_workers()
            worker_count = efficiency_config['worker_count']
            socket_cores = efficiency_config.get('socket_cores')
        else:
            worker_count = 1
            socket_cores = None
        
        if socket_cores:
            self.status_label.config(text=f"NUMA亲和: 使用 {worker_count} 个进程 (绑定于 {len(socket_cores)} 核)")
        else:
            self.status_label.config(text=f"并行处理模式: 使用 {worker_count} 个进程")
        
        # 获取可用内存（GB）
        available_memory_gb = psutil.virtual_memory().available / (1024 ** 3)
        
        # 动态调整进程数：限制内存使用
        # 每张图片处理大约需要 200MB-500MB 内存，保守估计按 500MB 计算
        max_workers_by_memory = max(1, int(available_memory_gb * 0.4 / 0.5))  # 使用40%可用内存，每进程500MB
        worker_count = min(worker_count, max_workers_by_memory)
        
        # 至少保留1个核心给系统和UI
        cpu_count = psutil.cpu_count(logical=True)
        if cpu_count:
            worker_count = min(worker_count, cpu_count - 1)
        
        worker_count = max(1, worker_count)
        
        # 使用多进程并行处理（文件IPC通信，比Queue更可靠）
        def batch_worker():
            import json
            from multiprocessing import Process
            
            def _poll_result_files(tasks, processed_indices, result_file_dir):
                """轮询结果文件，处理已完成的子进程结果"""
                for idx, task in enumerate(tasks):
                    if idx in processed_indices:
                        continue
                    result_file = task['result_file']
                    if not os.path.exists(result_file):
                        continue
                    try:
                        with open(result_file, 'r', encoding='utf-8') as f:
                            result = json.load(f)
                        processed_indices.add(idx)
                        
                        if result['success']:
                            temp_path = result['temp_path']
                            filename = result['filename']
                            self.batch_temp_files.append(temp_path)
                            self.root.after(0, lambda tp=temp_path, fn=filename: self.on_batch_image_processed(tp, fn))
                        else:
                            self.batch_errors.append((result['filename'], result['error']))
                        
                        # 更新进度
                        success_count = len(self.batch_temp_files)
                        progress = (success_count / self.batch_total) * 100
                        self.root.after(0, lambda p=progress, cnt=success_count: self.update_batch_progress(p, cnt))
                        
                        # 删除已完成的结果文件
                        try:
                            os.remove(result_file)
                        except Exception:
                            pass
                    except Exception:
                        pass
            
            # 创建结果文件目录
            result_file_dir = os.path.join(self.temp_dir, '_results')
            if not os.path.exists(result_file_dir):
                os.makedirs(result_file_dir)
            
            # 准备任务参数（每个任务有一个唯一的结果文件）
            tasks = []
            for i, f in enumerate(image_files):
                name, ext = os.path.splitext(f)
                input_path = os.path.join(input_dir, f)
                output_filename = f"{name}_{mode}{ext}"
                output_path = os.path.join(self.temp_dir, output_filename)
                result_file = os.path.join(result_file_dir, f"_result_{i}.json")
                tasks.append({
                    'input_path': input_path,
                    'output_path': output_path,
                    'mode': mode,
                    'tile_size': self.optimal_tile_size,
                    'original_name': f,
                    'result_file': result_file
                })
            
            self.processes = []
            processed_indices = set()
            
            # 分批启动进程
            for i, task in enumerate(tasks):
                if self.should_stop:
                    break
                
                p = Process(target=batch_image_worker, args=(task,))
                self.processes.append(p)
                p.start()
                
                # 设置CPU亲和性：绑定到同一物理CPU插槽
                if socket_cores:
                    try:
                        psutil.Process(p.pid).cpu_affinity(socket_cores)
                    except Exception:
                        pass
                
                # 控制并发数，同时检查已完成的结果
                while len([p for p in self.processes if p.is_alive()]) >= worker_count:
                    if self.should_stop:
                        break
                    _poll_result_files(tasks, processed_indices, result_file_dir)
                    import time
                    time.sleep(0.1)
            
            # 等待所有进程完成
            while len(processed_indices) < len(tasks) and not self.should_stop:
                _poll_result_files(tasks, processed_indices, result_file_dir)
                import time
                time.sleep(0.1)
            
            # 如果需要停止，终止所有进程
            if self.should_stop:
                for p in self.processes:
                    if p.is_alive():
                        p.terminate()
            
            # 清理结果文件目录
            try:
                import shutil
                shutil.rmtree(result_file_dir, ignore_errors=True)
            except Exception:
                pass
            
            # 清空进程列表
            self.processes = []
            
            # 处理完成
            self.root.after(0, self.on_batch_finished)
        
        # 在单独的线程中执行批量处理，避免阻塞UI
        threading.Thread(target=batch_worker, daemon=True).start()
    
    def update_batch_progress(self, progress, success_count=0):
        """更新批量处理进度条和速度"""
        elapsed = time.time() - self.batch_start_time
        speed = success_count / elapsed if elapsed > 0 else 0
        self.progress['value'] = progress
        self.status_label.config(text=f"处理中: {success_count}/{self.batch_total} ({progress:.1f}%) - {speed:.1f}张/秒")
    
    def on_batch_image_processed(self, temp_path, filename):
        """单张图片处理完成后的回调"""
        # 在预览区域显示处理前和处理后的图片
        try:
            # 显示处理前的图片（左侧）
            input_path = os.path.join(self.batch_input_dir, filename)
            with Image.open(input_path) as img:
                self.show_original_preview(img)
            
            # 显示处理后的图片（右侧）
            with Image.open(temp_path) as img:
                self.show_processed_preview(img)
            
            # 保存当前处理结果路径（用于单张保存）
            self.processed_image_path = temp_path
            self.save_btn.config(state=tk.NORMAL)
            
        except Exception as e:
            pass  # 并行处理中单个图片预览失败不影响整体流程
    
    def on_batch_finished(self):
        """批量处理完成后的回调"""
        self.batch_processing = False
        self.process_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        
        success_count = len(self.batch_temp_files)
        error_count = len(self.batch_errors)
        elapsed = time.time() - self.batch_start_time
        speed = success_count / elapsed if elapsed > 0 else 0
        
        summary = (
            f"批量处理完成！\n"
            f"成功: {success_count} 张\n"
            f"失败: {error_count} 张\n"
            f"耗时: {elapsed:.1f}秒\n"
            f"速度: {speed:.1f}张/秒"
        )
        
        if error_count > 0:
            error_msg = "\n".join([f"{fname}: {err}" for fname, err in self.batch_errors[:5]])
            if len(self.batch_errors) > 5:
                error_msg += f"\n...还有{len(self.batch_errors)-5}个错误"
            summary += f"\n\n失败详情:\n{error_msg}"
        
        self.status_label.config(text=f"完成！{success_count}张, {speed:.1f}张/秒")
        self.progress['value'] = 100
        
        messagebox.showinfo("V5.0 处理完成", summary)
        
        # 询问是否导出
        if success_count > 0:
            if messagebox.askyesno("导出", f"批量处理完成！共 {success_count} 张图片，是否导出？"):
                self.export_batch_results()
    
    def on_batch_stopped(self):
        """批量处理停止后的回调"""
        self.batch_processing = False
        self.process_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        
        success_count = len(self.batch_temp_files)
        if success_count > 0:
            self.status_label.config(text=f"已停止，处理了 {success_count} 张图片")
            self.progress['value'] = 0
            if messagebox.askyesno("导出", f"已处理 {success_count} 张图片，是否导出？"):
                self.export_batch_results()
        else:
            self.status_label.config(text="已停止")
            self.progress['value'] = 0
    
    def export_batch_results(self):
        """导出批量处理结果"""
        # 询问用户输出目录
        output_dir = filedialog.askdirectory(title="选择输出目录")
        if not output_dir:
            return
        
        # 在输出目录中新建 output 文件夹
        final_output_dir = os.path.join(output_dir, 'output')
        if not os.path.exists(final_output_dir):
            os.makedirs(final_output_dir)
        
        # 复制所有临时文件到输出目录
        success_count = 0
        for temp_path in self.batch_temp_files:
            try:
                filename = os.path.basename(temp_path)
                final_path = os.path.join(final_output_dir, filename)
                shutil.copy2(temp_path, final_path)
                success_count += 1
            except Exception as e:
                pass
        
        messagebox.showinfo("成功", f"已导出 {success_count} 张图片到:\n{final_output_dir}")
        self.status_label.config(text=f"已导出 {success_count} 张图片")
    
    def update_hardware_status(self):
        """更新硬件状态显示"""
        try:
            # CPU 占用率
            cpu_percent = psutil.cpu_percent()
            self.cpu_label.config(text=f"CPU: {cpu_percent}%")
            
            # 内存使用量
            memory = psutil.virtual_memory()
            used_gb = memory.used / (1024 ** 3)
            total_gb = memory.total / (1024 ** 3)
            self.memory_label.config(text=f"内存: {used_gb:.1f} GB / {total_gb:.1f} GB")
            
            # 磁盘占用率
            disk = psutil.disk_usage('/')
            disk_percent = (disk.used / disk.total) * 100
            self.disk_label.config(text=f"磁盘: {disk_percent:.1f}%")
            
            # GPU 占用率（通过 psutil 获取，可能不准确）
            try:
                gpu_percent = "--"
                result = subprocess.run(
                    ['nvidia-smi', '--query-gpu=utilization.gpu', '--format=csv,noheader,nounits'],
                    capture_output=True, text=True,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
                if result.returncode == 0 and result.stdout.strip():
                    gpu_percent = result.stdout.strip()
            except:
                gpu_percent = "--"
            self.gpu_label.config(text=f"GPU: {gpu_percent}%")
            
        except Exception as e:
            pass
        
        # 每2秒更新一次
        self.root.after(2000, self.update_hardware_status)


def enable_windows_drag_drop(app):
    """
    启用 Windows 原生拖拽支持 (WM_DROPFILES)
    通过子类化窗口过程捕获文件拖拽事件
    """
    try:
        hwnd = ctypes.windll.user32.GetParent(app.root.winfo_id())
        ctypes.windll.shell32.DragAcceptFiles(hwnd, True)

        WM_DROPFILES = 0x0233
        GWL_WNDPROC = -4

        WndProcType = ctypes.WINFUNCTYPE(
            ctypes.c_int,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM
        )

        original_proc = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_WNDPROC)

        def new_proc(hwnd, msg, wparam, lparam):
            if msg == WM_DROPFILES:
                hdrop = wparam
                count = ctypes.windll.shell32.DragQueryFileW(hdrop, -1, None, 0)
                files = []
                buf = ctypes.create_unicode_buffer(260)
                for i in range(count):
                    ctypes.windll.shell32.DragQueryFileW(hdrop, i, buf, 260)
                    files.append(buf.value)
                ctypes.windll.shell32.DragFinish(hdrop)
                if files:
                    app.root.after(0, lambda: app.handle_dropped_files(files))
                return 0
            return ctypes.windll.user32.CallWindowProcW(original_proc, hwnd, msg, wparam, lparam)

        proc_ptr = WndProcType(new_proc)
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_WNDPROC, ctypes.cast(proc_ptr, ctypes.c_void_p).value)

        import atexit
        atexit.register(lambda: ctypes.windll.user32.SetWindowLongW(hwnd, GWL_WNDPROC, original_proc))
        return proc_ptr
    except Exception:
        return None


def gui_main():
    """图形界面入口"""
    # 启动内存自动清理线程
    start_memory_cleanup_thread()
    
    root = tk.Tk()
    
    try:
        pass
    except:
        pass
    
    app = ImageObfuscationApp(root)
    
    # 启用 Windows 拖拽支持
    if sys.platform.startswith('win'):
        enable_windows_drag_drop(app)
    
    try:
        root.mainloop()
    finally:
        # 退出时停止内存清理线程
        stop_memory_cleanup_thread()


if __name__ == '__main__':
    # 多进程支持 - PyInstaller 打包必需
    multiprocessing.freeze_support()
    
    # 设置多进程启动方式（强制设置，解决 Windows Server 2019 问题）
    if sys.platform.startswith('win'):
        try:
            multiprocessing.set_start_method('spawn', force=True)
        except RuntimeError:
            pass
    
    # 直接启动图形界面
    gui_main()
