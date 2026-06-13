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
import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from PIL import Image
import numpy as np
from image_processing import process_image_for_pool, encrypt_image, decrypt_image, invert_colors, encrypt_columns, decrypt_columns, tile_process
import ctypes
from ctypes import wintypes

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QRadioButton, QButtonGroup, QProgressBar,
    QFrame, QSplitter, QFileDialog, QMessageBox, QScrollArea,
    QSizePolicy, QSpinBox
)
from PySide6.QtCore import Qt, QThread, Signal, QRect
from PySide6.QtGui import QPixmap, QImage, QFont, QIcon, QPalette, QColor, QDragEnterEvent, QDropEvent

# ===== 模块级多进程工作函数 =====
def batch_image_worker(task):
    result_file = task['result_file']
    result = {'success': False, 'filename': task['original_name'], 'temp_path': None, 'error': None, 'task_index': task.get('task_index', 0)}
    try:
        from image_processing import encrypt_image, decrypt_image, invert_colors, encrypt_columns, decrypt_columns, tile_process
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
        elif mode == 'encrypt_col':
            process_func = encrypt_columns
        elif mode == 'decrypt_col':
            process_func = decrypt_columns
        else:
            process_func = encrypt_image
        tile_process(input_path, output_path, process_func, tile_size, None)
        result['success'] = True
        result['temp_path'] = output_path
    except Exception as e:
        result['success'] = False
        result['error'] = str(e)
    try:
        with open(result_file, 'w', encoding='utf-8') as f:
            json.dump(result, f)
    except Exception:
        pass

_gilbert_cache = {}
Image.MAX_IMAGE_PIXELS = 1024 * 1024 * 1024
MEMORY_CLEANUP_INTERVAL = 3
_last_cleanup_time = 0
_memory_cleanup_enabled = True
_memory_cleanup_thread = None

def cleanup_memory(force=False):
    global _last_cleanup_time
    now = time.time()
    if not force and (now - _last_cleanup_time) < MEMORY_CLEANUP_INTERVAL:
        return
    _last_cleanup_time = now
    try:
        gc.collect()
        if '_gilbert_cache' in globals():
            _gilbert_cache.clear()
    except Exception:
        pass

def memory_cleanup_worker():
    global _memory_cleanup_enabled
    while _memory_cleanup_enabled:
        cleanup_memory(force=True)
        time.sleep(MEMORY_CLEANUP_INTERVAL)

def start_memory_cleanup_thread():
    global _memory_cleanup_thread
    if _memory_cleanup_thread is None or not _memory_cleanup_thread.is_alive():
        _memory_cleanup_thread = threading.Thread(target=memory_cleanup_worker, daemon=True, name='MemoryCleanup')
        _memory_cleanup_thread.start()

def stop_memory_cleanup_thread():
    global _memory_cleanup_enabled
    _memory_cleanup_enabled = False

if sys.platform.startswith('win'):
    multiprocessing.freeze_support()
    try:
        multiprocessing.set_start_method('spawn', force=True)
    except RuntimeError:
        pass

def process_image_for_pool(args):
    filename, input_dir, mode, temp_dir, tile_size = args
    input_path = os.path.join(input_dir, filename)
    name, ext = os.path.splitext(filename)
    temp_path = os.path.join(temp_dir, f"{name}_{mode}{ext}")
    try:
        if mode == 'encrypt':
            process_func = encrypt_image
        elif mode == 'decrypt':
            process_func = decrypt_image
        elif mode == 'invert':
            process_func = invert_colors
        elif mode == 'encrypt_col':
            process_func = encrypt_columns
        elif mode == 'decrypt_col':
            process_func = decrypt_columns
        else:
            process_func = encrypt_image
        tile_process(input_path, temp_path, process_func, tile_size, None)
        return (True, filename, temp_path, None)
    except Exception as e:
        return (False, filename, None, str(e))

def calculate_optimal_tile_size():
    resources = get_system_resources()
    total_memory = resources['total_memory']
    usable_memory = total_memory * 0.65
    max_tile_area = usable_memory / 4
    max_tile_size = int(math.sqrt(max_tile_area))
    max_tile_size = min(max_tile_size, 16384)
    tile_size = (max_tile_size // 1024) * 1024
    tile_size = max(tile_size, 1024)
    return tile_size

def format_eta(seconds):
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
    start_time = time.time()
    with Image.open(image_path) as img:
        width, height = img.size
        mode = img.mode
        result_img = Image.new(mode, (width, height))
        tile_count_x = (width + tile_size - 1) // tile_size
        tile_count_y = (height + tile_size - 1) // tile_size
        total_tiles = tile_count_x * tile_count_y
        processed_tiles = 0
        for y in range(0, height, tile_size):
            for x in range(0, width, tile_size):
                box = (x, y, min(x + tile_size, width), min(y + tile_size, height))
                tile = img.crop(box)
                processed_tile = process_func(tile)
                result_img.paste(processed_tile, box)
                del tile, processed_tile
                processed_tiles += 1
                if progress_callback:
                    progress = (processed_tiles / total_tiles) * 100
                    elapsed_time = time.time() - start_time
                    if processed_tiles > 0:
                        estimated_total_time = elapsed_time / (processed_tiles / total_tiles)
                        eta_seconds = estimated_total_time - elapsed_time
                    else:
                        eta_seconds = 0
                    eta_seconds = max(0, eta_seconds)
                    eta_str = format_eta(eta_seconds)
                    should_continue = progress_callback(progress, eta_str)
                    if should_continue is False:
                        return
                if processed_tiles % 10 == 0:
                    gc.collect()
        result_img.save(output_path, quality=95)
        return os.path.basename(output_path)

def get_system_resources():
    cpu_count = psutil.cpu_count(logical=True)
    total_memory = psutil.virtual_memory().total
    return {'cpu_count': cpu_count, 'total_memory': total_memory, 'total_memory_gb': total_memory / (1024 ** 3)}

def detect_system_node_count():
    try:
        logical_cpus = psutil.cpu_count(logical=True)
        if logical_cpus is None:
            return 1
        if logical_cpus >= 64:
            return 2
        elif logical_cpus >= 32:
            return 1
        else:
            return 1
    except Exception:
        return 1

def get_numa_socket_cores():
    try:
        result = subprocess.run(
            'wmic cpu get NumberOfCores /format:csv',
            capture_output=True, text=True, shell=True, timeout=5
        )
        lines = [l.strip() for l in result.stdout.strip().split('\n') if l.strip()]
        socket_count = len(lines) - 1
        if socket_count < 2:
            return None
        total_logical = psutil.cpu_count(logical=True)
        cores_per_socket = total_logical // socket_count
        return list(range(cores_per_socket))
    except Exception:
        return None

def calculate_efficiency_mode_workers():
    resources = get_system_resources()
    cpu_count = resources['cpu_count']
    socket_cores = get_numa_socket_cores()
    if socket_cores is not None:
        available_cores = len(socket_cores)
        worker_count = max(1, available_cores // 2)
        socket_count = cpu_count // available_cores
        mode_desc = f"NUMA优化 ({socket_count}路CPU，使用1路{available_cores}核)"
    else:
        worker_count = max(1, int(cpu_count * 0.5))
        mode_desc = "单节点模式"
        socket_cores = None
    memory_limit = resources['total_memory'] * 0.65
    return {
        'worker_count': worker_count, 'memory_limit': memory_limit,
        'memory_limit_gb': memory_limit / (1024 ** 3), 'mode_desc': mode_desc, 'socket_cores': socket_cores
    }

def process_single_image(input_path, output_path, mode):
    result = None
    try:
        with Image.open(input_path) as img:
            if mode == 'encrypt':
                result = encrypt_image(img)
            elif mode == 'decrypt':
                result = decrypt_image(img)
            elif mode == 'invert':
                result = invert_colors(img)
            elif mode == 'encrypt_col':
                result = encrypt_columns(img)
            elif mode == 'decrypt_col':
                result = decrypt_columns(img)
            else:
                raise ValueError(f"未知的处理模式: {mode}")
        if result:
            result.save(output_path, quality=95)
            result.close()
            del result
            gc.collect()
        return os.path.basename(output_path)
    except Exception as e:
        if result:
            try:
                result.close()
            except Exception:
                pass
            del result
        gc.collect()
        raise e

def process_directory(input_dir, output_dir, mode, efficiency_mode=False, progress_callback=None):
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
    supported_formats = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
    image_files = [f for f in os.listdir(input_dir) if f.lower().endswith(supported_formats)]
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
        with ProcessPoolExecutor(max_workers=worker_count) as executor:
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
                    result = progress_callback(None, progress=(processed, total), success=success,
                                               filename=result_filename if success else filename, error=error)
                    if result is False:
                        stop_processing = True
                        executor.shutdown(wait=False, cancel_futures=True)
                        break
    else:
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
                    result = progress_callback(None, progress=(idx, total), success=True, filename=output_filename, error=None)
                    if result is False:
                        stop_processing = True
                        break
            except Exception as e:
                if progress_callback:
                    result = progress_callback(None, progress=(idx, total), success=False, filename=filename, error=str(e))
                    if result is False:
                        stop_processing = True
                        break
    done_msg = f"批量处理完成！共处理 {total} 张图片"
    if progress_callback:
        progress_callback(done_msg, type='done')
    else:
        print(done_msg)


# ===== PySide6 批量处理工作线程 =====
class BatchWorker(QThread):
    progress_updated = Signal(float, int)
    image_processed = Signal(str, str, int)
    finished = Signal()
    error_occurred = Signal(str, str)

    def __init__(self, tasks, worker_count, socket_cores):
        super().__init__()
        self.tasks = tasks
        self.worker_count = worker_count
        self.socket_cores = socket_cores
        self.processes = []
        self.should_stop = False
        self.processed_indices = set()
        self.batch_temp_files = []
        self.batch_errors = []

    def set_worker_count(self, count):
        self.worker_count = max(1, count)

    def run(self):
        from multiprocessing import Process
        result_file_dir = os.path.join(os.getcwd(), 'obfuscation', '_results')
        if not os.path.exists(result_file_dir):
            os.makedirs(result_file_dir)

        for i, task in enumerate(self.tasks):
            if self.should_stop:
                break
            p = Process(target=batch_image_worker, args=(task,))
            self.processes.append(p)
            p.start()
            if self.socket_cores:
                try:
                    psutil.Process(p.pid).cpu_affinity(self.socket_cores)
                except Exception:
                    pass
            while len([p for p in self.processes if p.is_alive()]) >= self.worker_count:
                if self.should_stop:
                    break
                self._poll_results()
                time.sleep(0.1)

        while len(self.processed_indices) < len(self.tasks) and not self.should_stop:
            self._poll_results()
            time.sleep(0.1)

        if self.should_stop:
            for p in self.processes:
                if p.is_alive():
                    p.terminate()

        try:
            shutil.rmtree(result_file_dir, ignore_errors=True)
        except Exception:
            pass
        self.processes = []
        self.finished.emit()

    def _poll_results(self):
        for idx, task in enumerate(self.tasks):
            if idx in self.processed_indices:
                continue
            result_file = task['result_file']
            if not os.path.exists(result_file):
                continue
            try:
                with open(result_file, 'r', encoding='utf-8') as f:
                    result = json.load(f)
                self.processed_indices.add(idx)
                if result['success']:
                    self.batch_temp_files.append(result['temp_path'])
                    self.image_processed.emit(result['temp_path'], result['filename'], result.get('task_index', idx))
                else:
                    self.batch_errors.append((result['filename'], result['error']))
                    self.error_occurred.emit(result['filename'], result['error'] or '未知错误')
                success_count = len(self.batch_temp_files)
                progress = (success_count / len(self.tasks)) * 100
                self.progress_updated.emit(progress, success_count)
                try:
                    os.remove(result_file)
                except Exception:
                    pass
            except Exception:
                pass

    def stop(self):
        self.should_stop = True
        for p in self.processes:
            if p.is_alive():
                p.terminate()


# ===== PySide6 单张处理线程 =====
class SingleImageWorker(QThread):
    progress_updated = Signal(float, str)
    finished = Signal(str)
    error = Signal(str)

    def __init__(self, input_path, output_path, mode, tile_size):
        super().__init__()
        self.input_path = input_path
        self.output_path = output_path
        self.mode = mode
        self.tile_size = tile_size
        self.should_stop = False

    def run(self):
        def progress_callback(progress, eta):
            if self.should_stop:
                return False
            self.progress_updated.emit(progress, eta)
            return True

        try:
            if self.mode == 'encrypt':
                process_func = encrypt_image
            elif self.mode == 'decrypt':
                process_func = decrypt_image
            elif self.mode == 'invert':
                process_func = invert_colors
            elif self.mode == 'encrypt_col':
                process_func = encrypt_columns
            elif self.mode == 'decrypt_col':
                process_func = decrypt_columns
            else:
                raise ValueError(f"未知处理模式: {self.mode}")

            tile_process(self.input_path, self.output_path, process_func, self.tile_size, progress_callback)
            if not self.should_stop:
                self.finished.emit(self.output_path)
        except Exception as e:
            self.error.emit(str(e))

    def stop(self):
        self.should_stop = True


# ===== PySide6 主界面 =====
class ImageObfuscationApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("图片混淆工具 V7.0 - 希尔伯特曲线")
        self.setMinimumSize(960, 680)
        self.resize(1100, 720)

        self.current_image_path = None
        self.processed_image_path = None
        self.batch_input_dir = None
        self.batch_files = None
        self.batch_total = 0
        self.batch_mode = None
        self.batch_temp_files = []
        self.batch_original_files = []
        self.batch_current_index = -1
        self.batch_latest_index = -1
        self.batch_errors = []
        self.batch_start_time = 0
        self.temp_dir = None
        self.processes = []
        self.worker_thread = None
        self.single_worker = None
        self.optimal_tile_size = calculate_optimal_tile_size()
        self._nav_in_progress = False

        self._setup_ui()
        self._update_system_info()

        self.setAcceptDrops(True)

    # ----- 拖拽支持 -----
    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        urls = event.mimeData().urls()
        paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        if paths:
            self._handle_dropped_files(paths)

    def _handle_dropped_files(self, file_paths):
        supported_formats = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
        image_files = []
        dirs = []
        for path in file_paths:
            if os.path.isfile(path) and path.lower().endswith(supported_formats):
                image_files.append(path)
            elif os.path.isdir(path):
                dirs.append(path)
        if dirs and not image_files:
            for d in dirs:
                files = [f for f in os.listdir(d) if f.lower().endswith(supported_formats)]
                if files:
                    self.batch_input_dir = d
                    self.batch_files = files
                    self.batch_total = len(files)
                    self.batch_mode = self._get_process_mode()
                    self.file_label.setText(f"批量模式: {os.path.basename(d)} ({len(files)} 张)")
                    self.status_label.setText(f"拖入目录，共 {len(files)} 张图片，点击开始处理")
                    self.process_btn.setEnabled(True)
                    return
            return
        if len(image_files) == 1:
            self._clear_batch_state()
            self.current_image_path = image_files[0]
            self.file_label.setText(os.path.basename(image_files[0]))
            try:
                pixmap = QPixmap(image_files[0])
                self._show_preview(pixmap)
                self.process_btn.setEnabled(True)
                self.processed_image_path = None
                self.save_btn.setEnabled(False)
                self.status_label.setText("已加载图片（拖拽）")
            except Exception as e:
                QMessageBox.critical(self, "错误", f"无法打开图片: {str(e)}")
        elif len(image_files) > 1:
            parent_dir = os.path.dirname(image_files[0])
            self.batch_input_dir = parent_dir
            self.batch_files = [os.path.basename(f) for f in image_files]
            self.batch_total = len(self.batch_files)
            self.batch_mode = self._get_process_mode()
            self.file_label.setText(f"批量模式: {len(image_files)} 张图片（拖拽）")
            self.status_label.setText(f"拖入 {len(image_files)} 张图片，点击开始处理")
            self.process_btn.setEnabled(True)

    # ----- UI 构建 -----
    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(8)

        # ===== 左侧面板 =====
        left_panel = QFrame()
        left_panel.setObjectName("leftPanel")
        left_panel.setFixedWidth(400)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(8, 8, 8, 8)
        left_layout.setSpacing(6)

        # 标题
        title = QLabel("图片混淆工具")
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #2c3e50; padding: 4px 0;")
        left_layout.addWidget(title)

        # 系统资源
        self.sys_info_label = QLabel("检测中...")
        self.sys_info_label.setStyleSheet("color: #7f8c8d; font-size: 11px; padding: 2px;")
        left_layout.addWidget(self.sys_info_label)

        # 运行模式
        run_mode_group = QFrame()
        run_mode_group.setObjectName("runModeGroup")
        run_mode_layout = QVBoxLayout(run_mode_group)
        run_mode_layout.setContentsMargins(8, 8, 8, 8)

        mode_label = QLabel("运行模式")
        mode_label.setStyleSheet("font-weight: bold; color: #2c3e50; font-size: 13px;")
        run_mode_layout.addWidget(mode_label)

        mode_row = QHBoxLayout()
        self.eco_radio = QRadioButton("节能模式")
        self.perf_radio = QRadioButton("效率模式")
        self.manual_radio = QRadioButton("手动模式")
        self.perf_radio.setChecked(True)
        self.eco_radio.toggled.connect(self._on_mode_changed)
        self.perf_radio.toggled.connect(self._on_mode_changed)
        self.manual_radio.toggled.connect(self._on_mode_changed)
        mode_row.addWidget(self.eco_radio)
        mode_row.addWidget(self.perf_radio)
        mode_row.addWidget(self.manual_radio)
        run_mode_layout.addLayout(mode_row)

        manual_row = QHBoxLayout()
        worker_label = QLabel("进程数:")
        worker_label.setStyleSheet("color: #2c3e50; font-size: 12px;")
        self.worker_spin = QSpinBox()
        self.worker_spin.setRange(1, 9999)
        self.worker_spin.setValue(4)
        self.worker_spin.setEnabled(False)
        self.worker_spin.setFixedWidth(60)
        self.worker_spin.valueChanged.connect(self._on_worker_count_changed)
        manual_row.addWidget(worker_label)
        manual_row.addWidget(self.worker_spin)
        manual_row.addSpacing(12)
        mem_label = QLabel("内存上限:")
        mem_label.setStyleSheet("color: #2c3e50; font-size: 12px;")
        self.mem_spin = QSpinBox()
        self.mem_spin.setRange(1, 90)
        self.mem_spin.setValue(65)
        self.mem_spin.setSuffix("%")
        self.mem_spin.setEnabled(False)
        self.mem_spin.setFixedWidth(60)
        self.mem_spin.valueChanged.connect(self._on_mem_spin_changed)
        manual_row.addWidget(mem_label)
        manual_row.addWidget(self.mem_spin)
        manual_row.addStretch()
        run_mode_layout.addLayout(manual_row)

        self.mode_detail = QLabel("")
        self.mode_detail.setStyleSheet("color: #95a5a6; font-size: 11px;")
        run_mode_layout.addWidget(self.mode_detail)
        left_layout.addWidget(run_mode_group)

        # 处理模式
        proc_mode_group = QFrame()
        proc_mode_group.setObjectName("procModeGroup")
        proc_mode_layout = QVBoxLayout(proc_mode_group)
        proc_mode_layout.setContentsMargins(8, 8, 8, 8)

        proc_label = QLabel("处理模式")
        proc_label.setStyleSheet("font-weight: bold; color: #2c3e50; font-size: 13px;")
        proc_mode_layout.addWidget(proc_label)

        proc_row = QHBoxLayout()
        self.process_mode_var = "encrypt"
        self.encrypt_radio = QRadioButton("混淆")
        self.decrypt_radio = QRadioButton("解混淆")
        self.invert_radio = QRadioButton("反色")
        self.encrypt_col_radio = QRadioButton("列置换加密")
        self.decrypt_col_radio = QRadioButton("列置换解密")
        self.encrypt_radio.setChecked(True)
        self.encrypt_radio.toggled.connect(lambda: self._set_process_mode("encrypt"))
        self.decrypt_radio.toggled.connect(lambda: self._set_process_mode("decrypt"))
        self.invert_radio.toggled.connect(lambda: self._set_process_mode("invert"))
        self.encrypt_col_radio.toggled.connect(lambda: self._set_process_mode("encrypt_col"))
        self.decrypt_col_radio.toggled.connect(lambda: self._set_process_mode("decrypt_col"))
        proc_row.addWidget(self.encrypt_radio)
        proc_row.addWidget(self.decrypt_radio)
        proc_row.addWidget(self.invert_radio)
        proc_row.addWidget(self.encrypt_col_radio)
        proc_row.addWidget(self.decrypt_col_radio)
        proc_mode_layout.addLayout(proc_row)
        left_layout.addWidget(proc_mode_group)

        # 文件操作
        file_group = QFrame()
        file_group.setObjectName("fileGroup")
        file_layout = QVBoxLayout(file_group)
        file_layout.setContentsMargins(8, 8, 8, 8)

        file_label_title = QLabel("文件操作")
        file_label_title.setStyleSheet("font-weight: bold; color: #2c3e50; font-size: 13px;")
        file_layout.addWidget(file_label_title)

        btn_row = QHBoxLayout()
        self.select_btn = QPushButton("选择图片")
        self.batch_btn = QPushButton("批量处理")
        self.clear_btn = QPushButton("清除缓存")
        self.clear_btn.setObjectName("clearBtn")
        btn_row.addWidget(self.select_btn)
        btn_row.addWidget(self.batch_btn)
        btn_row.addWidget(self.clear_btn)
        file_layout.addLayout(btn_row)

        self.file_label = QLabel("拖拽图片或目录到窗口 | 或点击上方按钮选择文件")
        self.file_label.setStyleSheet("color: #95a5a6; font-size: 11px; padding: 2px 0;")
        file_layout.addWidget(self.file_label)
        left_layout.addWidget(file_group)

        # 操作按钮
        action_group = QFrame()
        action_group.setObjectName("actionGroup")
        action_layout = QVBoxLayout(action_group)
        action_layout.setContentsMargins(8, 8, 8, 8)

        action_label = QLabel("操作")
        action_label.setStyleSheet("font-weight: bold; color: #2c3e50; font-size: 13px;")
        action_layout.addWidget(action_label)

        action_row1 = QHBoxLayout()
        self.process_btn = QPushButton("开始处理")
        self.process_btn.setEnabled(False)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("stopBtn")
        self.stop_btn.setEnabled(False)
        action_row1.addWidget(self.process_btn)
        action_row1.addWidget(self.stop_btn)

        action_row2 = QHBoxLayout()
        self.save_btn = QPushButton("保存结果")
        self.save_btn.setObjectName("saveBtn")
        self.save_btn.setEnabled(False)
        self.reset_btn = QPushButton("复位")
        action_row2.addWidget(self.save_btn)
        action_row2.addWidget(self.reset_btn)

        action_layout.addLayout(action_row1)
        action_layout.addLayout(action_row2)
        left_layout.addWidget(action_group)

        # 进度
        progress_group = QFrame()
        progress_layout = QVBoxLayout(progress_group)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        progress_layout.addWidget(self.progress_bar)
        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #7f8c8d; font-size: 11px;")
        progress_layout.addWidget(self.status_label)
        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet("color: #e67e22; font-size: 10px;")
        self.hint_label.setVisible(False)
        progress_layout.addWidget(self.hint_label)
        left_layout.addWidget(progress_group)

        left_layout.addStretch()

        # ===== 右侧预览面板 =====
        right_panel = QFrame()
        right_panel.setObjectName("rightPanel")

        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(4, 4, 4, 4)
        right_layout.setSpacing(2)

        preview_title = QLabel("预览")
        preview_title.setObjectName("previewTitle")
        preview_title.setFixedHeight(20)
        right_layout.addWidget(preview_title)

        splitter = QSplitter(Qt.Horizontal)

        # 左侧预览
        left_preview_frame = QFrame()
        left_preview_frame.setObjectName("leftPreviewFrame")
        left_preview_layout = QVBoxLayout(left_preview_frame)
        left_preview_layout.setContentsMargins(4, 4, 4, 4)
        left_before_label = QLabel("处理前")
        left_before_label.setStyleSheet("color: #7f8c8d; font-size: 11px; font-weight: bold;")
        left_preview_layout.addWidget(left_before_label)
        scroll_left = QScrollArea()
        scroll_left.setWidgetResizable(True)
        scroll_left.setStyleSheet("border: none;")
        self.original_label = QLabel("拖入图片以预览")
        self.original_label.setAlignment(Qt.AlignCenter)
        self.original_label.setStyleSheet("color: #b0bec5; font-size: 12px;")
        scroll_left.setWidget(self.original_label)
        left_preview_layout.addWidget(scroll_left)
        splitter.addWidget(left_preview_frame)

        # 右侧预览
        right_preview_frame = QFrame()
        right_preview_frame.setObjectName("rightPreviewFrame")
        right_preview_layout = QVBoxLayout(right_preview_frame)
        right_preview_layout.setContentsMargins(4, 4, 4, 4)
        right_after_label = QLabel("处理后")
        right_after_label.setStyleSheet("color: #7f8c8d; font-size: 11px; font-weight: bold;")
        right_preview_layout.addWidget(right_after_label)
        scroll_right = QScrollArea()
        scroll_right.setWidgetResizable(True)
        scroll_right.setStyleSheet("border: none;")
        self.processed_label = QLabel("处理后的图片将在此显示")
        self.processed_label.setAlignment(Qt.AlignCenter)
        self.processed_label.setStyleSheet("color: #b0bec5; font-size: 12px;")
        scroll_right.setWidget(self.processed_label)
        right_preview_layout.addWidget(scroll_right)
        splitter.addWidget(right_preview_frame)

        right_layout.addWidget(splitter)

        # 批量结果翻页导航
        nav_frame = QFrame()
        nav_frame.setObjectName("navFrame")
        nav_frame.setFixedHeight(36)
        nav_layout = QHBoxLayout(nav_frame)
        nav_layout.setContentsMargins(4, 2, 4, 2)
        nav_layout.setSpacing(8)

        self.prev_btn = QPushButton("◀")
        self.prev_btn.setObjectName("navBtn")
        self.prev_btn.setFixedWidth(40)
        self.prev_btn.setEnabled(False)
        self.prev_btn.clicked.connect(self._go_prev)

        self.page_label = QLabel("")
        self.page_label.setAlignment(Qt.AlignCenter)

        self.next_btn = QPushButton("▶")
        self.next_btn.setObjectName("navBtn")
        self.next_btn.setFixedWidth(40)
        self.next_btn.setEnabled(False)
        self.next_btn.clicked.connect(self._go_next)

        nav_layout.addWidget(self.prev_btn)
        nav_layout.addWidget(self.page_label)
        nav_layout.addSpacing(4)
        nav_layout.addWidget(self.next_btn)
        right_layout.addWidget(nav_frame)

        # 组装主布局
        main_layout.addWidget(left_panel)
        main_layout.addWidget(right_panel, 1)

        # 连接信号
        self.select_btn.clicked.connect(self._select_image)
        self.batch_btn.clicked.connect(self._batch_process)
        self.clear_btn.clicked.connect(self._clear_cache)
        self.process_btn.clicked.connect(self._process_image)
        self.save_btn.clicked.connect(self._save_image)
        self.stop_btn.clicked.connect(self._stop_process)
        self.reset_btn.clicked.connect(self._reset_app)

        self._on_mode_changed()

    # ----- 辅助方法 -----
    def _get_process_mode(self):
        if self.encrypt_radio.isChecked():
            return "encrypt"
        elif self.decrypt_radio.isChecked():
            return "decrypt"
        elif self.invert_radio.isChecked():
            return "invert"
        elif self.encrypt_col_radio.isChecked():
            return "encrypt_col"
        else:
            return "decrypt_col"

    def _set_process_mode(self, mode):
        self.process_mode_var = mode

    def _clear_batch_state(self):
        self.batch_input_dir = None
        self.batch_files = None
        self.batch_total = 0
        self.batch_mode = None
        self.batch_temp_files = []
        self.batch_original_files = []
        self.batch_current_index = -1
        self.batch_latest_index = -1
        self.batch_errors = []
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        self.page_label.setText("")

    def _show_preview(self, pixmap):
        if pixmap.isNull():
            return
        label_size = self.original_label.size()
        if label_size.width() > 0 and label_size.height() > 0:
            scaled = pixmap.scaled(label_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        else:
            scaled = pixmap.scaled(400, 300, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.original_label.setPixmap(scaled)
        self.original_label.setAlignment(Qt.AlignCenter)

    def _show_processed_preview(self, pixmap):
        if pixmap.isNull():
            return
        label_size = self.processed_label.size()
        if label_size.width() > 0 and label_size.height() > 0:
            scaled = pixmap.scaled(label_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        else:
            scaled = pixmap.scaled(400, 300, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.processed_label.setPixmap(scaled)
        self.processed_label.setAlignment(Qt.AlignCenter)

    def _update_batch_nav(self):
        completed = [t for t in self.batch_temp_files if t is not None]
        total = len(completed)
        if total == 0:
            self.page_label.setText("")
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            return
        idx = self.batch_current_index


        self.page_label.setText(f"第 {idx + 1}/{self.batch_total} 张")
        # 按钮始终可用，导航时自动跳过未完成的图片
        self.prev_btn.setEnabled(idx > 0)
        self.next_btn.setEnabled(idx < self.batch_total - 1)

    def _go_prev(self):
        if self._nav_in_progress:
            return
        self._nav_in_progress = True
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        idx = self.batch_current_index
        prev_idx = next((i for i in range(idx - 1, -1, -1) if self.batch_temp_files[i] is not None), None)
        if prev_idx is not None and self._load_batch_preview(prev_idx):
            self.batch_current_index = prev_idx
        self._update_batch_nav()
        self._nav_in_progress = False

    def _go_next(self):
        if self._nav_in_progress:
            return
        self._nav_in_progress = True
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        idx = self.batch_current_index
        next_idx = next((i for i in range(idx + 1, self.batch_total) if self.batch_temp_files[i] is not None), None)
        if next_idx is not None and self._load_batch_preview(next_idx):
            self.batch_current_index = next_idx
        self._update_batch_nav()
        self._nav_in_progress = False

    def _load_batch_preview(self, index):
        if index < 0 or index >= len(self.batch_temp_files):
            return False
        orig_ok = False
        proc_ok = False
        try:
            orig_path = self.batch_original_files[index]
            if os.path.exists(orig_path):
                orig_pixmap = QPixmap(orig_path)
                if not orig_pixmap.isNull():
                    self._show_preview(orig_pixmap)
                    orig_ok = True
        except Exception:
            pass
        try:
            proc_path = self.batch_temp_files[index]
            if proc_path and os.path.exists(proc_path):
                proc_pixmap = QPixmap(proc_path)
                if not proc_pixmap.isNull():
                    self._show_processed_preview(proc_pixmap)
                    proc_ok = True
            if proc_ok:
                self.processed_image_path = proc_path
                self.save_btn.setEnabled(True)
            else:
                self.processed_image_path = None
                self.save_btn.setEnabled(False)
        except Exception:
            self.processed_image_path = None
            self.save_btn.setEnabled(False)
        return orig_ok or proc_ok

    def _update_system_info(self):
        resources = get_system_resources()
        efficiency = calculate_efficiency_mode_workers()
        mode_desc = efficiency.get('mode_desc', '效率模式')
        self.sys_info_label.setText(
            f"CPU: {resources['cpu_count']} 核 | "
            f"内存: {resources['total_memory_gb']:.1f} GB | "
            f"{mode_desc}: {efficiency['worker_count']} 进程"
        )

    def _on_mode_changed(self):
        efficiency = calculate_efficiency_mode_workers()
        resources = get_system_resources()
        total_cores = resources['cpu_count']
        total_mem_gb = resources['total_memory_gb']

        if self.eco_radio.isChecked():
            self.worker_spin.setEnabled(False)
            self.mem_spin.setEnabled(False)
            self.mode_detail.setText(
                f"单进程处理，资源占用较低 | 适用于小批量处理"
            )
        elif self.perf_radio.isChecked():
            self.worker_spin.setEnabled(False)
            self.mem_spin.setEnabled(False)
            auto_workers = efficiency['worker_count']
            auto_mem_gb = efficiency['memory_limit_gb']
            self.mode_detail.setText(
                f"自动优化 | 建议 {auto_workers} 进程, 内存 ≤{auto_mem_gb:.1f}GB"
            )
        else:
            self.worker_spin.setEnabled(True)
            self.mem_spin.setEnabled(True)
            mem_pct = self.mem_spin.value()
            mem_gb = total_mem_gb * mem_pct / 100
            self.mode_detail.setText(
                f"手动模式 | {self.worker_spin.value()} 进程, 内存 ≤{mem_gb:.1f}GB"
            )

    def _on_worker_count_changed(self, value):
        if self.manual_radio.isChecked():
            resources = get_system_resources()
            mem_pct = self.mem_spin.value()
            mem_gb = resources['total_memory_gb'] * mem_pct / 100

            total_cores = psutil.cpu_count(logical=True) or 1
            cpu_cap = max(1, int(total_cores * 0.9))
            total_mem = psutil.virtual_memory().total
            mem_limit = total_mem * min(mem_pct, 90) / 100
            mem_cap = max(1, int(mem_limit / (256 * 1024 * 1024)))
            capped = max(1, min(value, cpu_cap, mem_cap))

            if capped != value:
                self.worker_spin.blockSignals(True)
                self.worker_spin.setValue(capped)
                self.worker_spin.blockSignals(False)
                self.hint_label.setText(
                    f"已限制为 {capped} 进程（需求 {value} 超资源上限）"
                )
                self.hint_label.setVisible(True)
                value = capped
            else:
                self.mode_detail.setText(
                    f"手动模式 | {value} 进程, 内存 ≤{mem_gb:.1f}GB"
                )

            if self.worker_thread is not None and self.worker_thread.isRunning():
                self.worker_thread.set_worker_count(value)
                if capped == value:
                    self.status_label.setText(f"运行中 | 已热替换进程数: {value}")

    def _on_mem_spin_changed(self, value):
        if self.manual_radio.isChecked():
            resources = get_system_resources()
            mem_gb = resources['total_memory_gb'] * value / 100
            self.mode_detail.setText(
                f"手动模式 | {self.worker_spin.value()} 进程, 内存 ≤{mem_gb:.1f}GB"
            )

    # ----- 文件操作 -----
    def _select_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择图片", "",
            "图片文件 (*.jpg *.jpeg *.png *.bmp *.webp);;所有文件 (*.*)"
        )
        if not path:
            return
        self._clear_batch_state()
        self.current_image_path = path
        self.file_label.setText(os.path.basename(path))
        try:
            pixmap = QPixmap(path)
            self._show_preview(pixmap)
            self.process_btn.setEnabled(True)
            self.processed_image_path = None
            self.save_btn.setEnabled(False)
            self.status_label.setText("已加载图片")
        except Exception as e:
            QMessageBox.critical(self, "错误", f"无法打开图片: {str(e)}")

    def _batch_process(self):
        input_dir = QFileDialog.getExistingDirectory(self, "选择输入目录")
        if not input_dir:
            return
        supported = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
        image_files = [f for f in os.listdir(input_dir) if f.lower().endswith(supported)]
        if not image_files:
            QMessageBox.information(self, "提示", "在输入目录中未找到支持的图片文件")
            return
        self.batch_input_dir = input_dir
        self.batch_files = image_files
        self.batch_total = len(image_files)
        self.batch_mode = self._get_process_mode()
        self.file_label.setText(f"批量模式: {os.path.basename(input_dir)} ({len(image_files)} 张图片)")
        self.status_label.setText(f"已选择批量处理目录，共 {len(image_files)} 张图片")
        self.process_btn.setEnabled(True)

    def _clear_cache(self):
        self.cleanup_temp_file()
        cache_dir = os.path.join(os.getcwd(), 'obfuscation')
        if os.path.exists(cache_dir):
            try:
                for f in os.listdir(cache_dir):
                    fp = os.path.join(cache_dir, f)
                    try:
                        if os.path.isfile(fp):
                            os.remove(fp)
                        elif os.path.isdir(fp):
                            shutil.rmtree(fp, ignore_errors=True)
                    except Exception:
                        pass
                self.status_label.setText("缓存已清除")
            except Exception as e:
                self.status_label.setText(f"清除缓存失败: {e}")
        else:
            self.status_label.setText("缓存已清除")

    def cleanup_temp_file(self):
        if hasattr(self, 'processed_image_path') and self.processed_image_path:
            try:
                if os.path.exists(self.processed_image_path):
                    with Image.open(self.processed_image_path) as img:
                        img.load()
                self.processed_image_path = None
            except Exception:
                pass

    # ----- 处理流程 -----
    def _process_image(self):
        if self.batch_input_dir and self.batch_files:
            self._start_batch_process()
            return
        if not self.current_image_path:
            return

        mode = self._get_process_mode()
        temp_dir = os.path.join(os.getcwd(), 'obfuscation')
        if not os.path.exists(temp_dir):
            os.makedirs(temp_dir)
        filename = os.path.basename(self.current_image_path)
        name, ext = os.path.splitext(filename)
        output_path = os.path.join(temp_dir, f"{name}_{mode}{ext}")

        self.process_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.save_btn.setEnabled(False)
        self.reset_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_label.setText("处理中... 0%")
        self.hint_label.setVisible(False)

        self.single_worker = SingleImageWorker(self.current_image_path, output_path, mode, self.optimal_tile_size)
        self.single_worker.progress_updated.connect(lambda p, eta: self._on_single_progress(p, eta))
        self.single_worker.finished.connect(self._on_single_finished)
        self.single_worker.error.connect(self._on_single_error)
        self.single_worker.start()

    def _on_single_progress(self, progress, eta):
        if not self.single_worker or self.single_worker.should_stop:
            return
        self.progress_bar.setValue(int(progress))
        self.status_label.setText(f"处理中... {progress:.1f}%")

    def _on_single_finished(self, output_path):
        self.processed_image_path = output_path
        self.progress_bar.setValue(100)
        self.status_label.setText("处理完成！")
        self.hint_label.setVisible(False)
        self.save_btn.setEnabled(True)
        self.process_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.reset_btn.setEnabled(True)
        try:
            pixmap = QPixmap(output_path)
            self._show_processed_preview(pixmap)
        except Exception:
            pass

    def _on_single_error(self, err_msg):
        QMessageBox.critical(self, "错误", f"处理失败: {err_msg}")
        self.process_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.reset_btn.setEnabled(True)
        self.status_label.setText("处理失败")
        self.hint_label.setVisible(False)

    def _start_batch_process(self):
        input_dir = self.batch_input_dir
        mode = self.batch_mode
        image_files = self.batch_files
        self.batch_total = len(image_files)
        self.batch_errors = []
        self.batch_start_time = time.time()

        self.temp_dir = os.path.join(os.getcwd(), 'obfuscation')
        # 开始前自动清空缓存文件夹
        if os.path.exists(self.temp_dir):
            try:
                for f in os.listdir(self.temp_dir):
                    fp = os.path.join(self.temp_dir, f)
                    try:
                        if os.path.isfile(fp):
                            os.remove(fp)
                        elif os.path.isdir(fp):
                            shutil.rmtree(fp, ignore_errors=True)
                    except Exception:
                        pass
            except Exception:
                pass
        if not os.path.exists(self.temp_dir):
            os.makedirs(self.temp_dir)

        # 按原始顺序预分配数组，确保结果按索引存放
        self.batch_temp_files = [None] * self.batch_total
        self.batch_original_files = [os.path.join(input_dir, f) for f in image_files]
        self.batch_current_index = -1
        self.batch_latest_index = -1

        self.status_label.setText(f"批量处理开始，共 {self.batch_total} 张图片")
        self.hint_label.setVisible(False)
        self.process_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.save_btn.setEnabled(False)
        self.reset_btn.setEnabled(False)
        self.progress_bar.setValue(0)

        capped = False
        if self.eco_radio.isChecked():
            worker_count = 1
            socket_cores = None
        elif self.perf_radio.isChecked():
            config = calculate_efficiency_mode_workers()
            worker_count = config['worker_count']
            socket_cores = config.get('socket_cores')
        else:
            raw_workers = self.worker_spin.value()
            socket_cores = None
            total_cores = psutil.cpu_count(logical=True) or 1
            cpu_cap = max(1, int(total_cores * 0.9))
            total_mem = psutil.virtual_memory().total
            mem_limit = total_mem * min(self.mem_spin.value(), 90) / 100
            mem_cap = max(1, int(mem_limit / (256 * 1024 * 1024)))
            worker_count = min(raw_workers, cpu_cap, mem_cap)
            worker_count = max(1, worker_count)
            capped = worker_count < raw_workers
            if capped:
                suggested = max(1, int(worker_count * 0.9))
                self.worker_spin.setValue(suggested)
                worker_count = suggested
                self.hint_label.setText(
                    f"已调整为 {suggested} 进程（"
                    f"{(raw_workers * 256) / 1024:.1f}GB 需求 > "
                    f"{mem_limit / (1024**3):.1f}GB 上限）"
                )
                self.hint_label.setVisible(True)

        if socket_cores:
            self.status_label.setText(f"NUMA亲和: 使用 {worker_count} 个进程 (绑定于 {len(socket_cores)} 核)")
        elif not capped:
            self.status_label.setText(f"使用 {worker_count} 个进程处理")
        else:
            self.status_label.setText(f"使用 {worker_count} 个进程处理")

        result_file_dir = os.path.join(self.temp_dir, '_results')
        if not os.path.exists(result_file_dir):
            os.makedirs(result_file_dir)

        tasks = []
        for i, f in enumerate(image_files):
            ext = os.path.splitext(f)[1]
            input_path = os.path.join(input_dir, f)
            output_filename = f"{i + 1:04d}_{mode}{ext}"
            output_path = os.path.join(self.temp_dir, output_filename)
            result_file = os.path.join(result_file_dir, f"_result_{i}.json")
            tasks.append({
                'input_path': input_path, 'output_path': output_path,
                'mode': mode, 'tile_size': self.optimal_tile_size,
                'original_name': f, 'result_file': result_file,
                'task_index': i
            })

        self.worker_thread = BatchWorker(tasks, worker_count, socket_cores)
        self.worker_thread.progress_updated.connect(self._update_batch_progress)
        self.worker_thread.image_processed.connect(self._on_batch_image_processed)
        self.worker_thread.error_occurred.connect(lambda fname, err: self.batch_errors.append((fname, err)))
        self.worker_thread.finished.connect(self._on_batch_finished)
        self.worker_thread.start()

    def _update_batch_progress(self, progress, success_count):
        elapsed = time.time() - self.batch_start_time
        speed = success_count / elapsed if elapsed > 0 else 0
        self.progress_bar.setValue(int(progress))
        self.status_label.setText(f"处理中: {success_count}/{self.batch_total} ({progress:.1f}%) - {speed:.1f}张/秒")

    def _on_batch_image_processed(self, temp_path, filename, index):
        self.batch_temp_files[index] = temp_path
        orig_path = os.path.join(self.batch_input_dir, filename)
        self.batch_original_files[index] = orig_path
        self.processed_image_path = temp_path
        # 只在以下情况自动更新当前索引：
        # 1. 还没有选中任何图片（首次完成）
        # 2. 用户当前正好在看最新的那张（追更模式）
        prev_latest = self.batch_latest_index
        if index > self.batch_latest_index:
            self.batch_latest_index = index
        if self.batch_current_index < 0 or self.batch_current_index == prev_latest:
            self.batch_current_index = index
            self._load_batch_preview(self.batch_current_index)
        self.save_btn.setEnabled(True)
        self._update_batch_nav()
        if len([t for t in self.batch_temp_files if t is not None]) >= self.batch_total:
            self._load_batch_preview(self.batch_current_index)

    def _on_batch_finished(self):
        if self.worker_thread is None:
            return
        self.process_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.reset_btn.setEnabled(True)

        success_count = len([t for t in self.batch_temp_files if t is not None])
        error_count = len(self.batch_errors)
        elapsed = time.time() - self.batch_start_time
        speed = success_count / elapsed if elapsed > 0 else 0

        summary = f"批量处理完成！\n成功: {success_count} 张\n失败: {error_count} 张\n耗时: {elapsed:.1f}秒\n速度: {speed:.1f}张/秒"
        if error_count > 0:
            errors = "\n".join([f"{f}: {e}" for f, e in self.batch_errors[:5]])
            if len(self.batch_errors) > 5:
                errors += f"\n...还有{len(self.batch_errors)-5}个错误"
            summary += f"\n\n失败详情:\n{errors}"
        if success_count > 0:
            summary += "\n\n请点击「保存结果」按钮导出图片"

        self.status_label.setText(f"完成！{success_count}张, {speed:.1f}张/秒")
        self.hint_label.setVisible(False)
        self.progress_bar.setValue(100)
        QMessageBox.information(self, "V7.0 处理完成", summary)

        if success_count > 0:
            self.file_label.setText(f"批量结果: {success_count} 张图片 (可用 ◀ ▶ 翻页浏览)")
            self._update_batch_nav()

        self.worker_thread = None

    def _stop_process(self):
        if self.single_worker and self.single_worker.isRunning():
            self.single_worker.stop()
            self.single_worker.wait(2000)
            self.single_worker = None
            self.progress_bar.setValue(0)
            self.status_label.setText("已停止")
            self.hint_label.setVisible(False)
            self.process_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            self.reset_btn.setEnabled(True)
        elif self.worker_thread and self.worker_thread.isRunning():
            try:
                self.worker_thread.finished.disconnect(self._on_batch_finished)
            except TypeError:
                pass
            self.worker_thread.stop()
            self.worker_thread.wait(3000)
            error_count = len(self.worker_thread.batch_errors)
            
            self.worker_thread = None
            self.process_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            self.reset_btn.setEnabled(True)
            success_count = len([t for t in self.batch_temp_files if t is not None])
            elapsed = time.time() - self.batch_start_time
            speed = success_count / elapsed if elapsed > 0 else 0
            if success_count > 0 or error_count > 0:
                summary = f"批量处理已停止\n成功: {success_count} 张\n失败: {error_count} 张\n耗时: {elapsed:.1f}秒\n速度: {speed:.1f}张/秒"
                if error_count > 0:
                    errors = "\n".join([f"{f}: {e}" for f, e in self.batch_errors[:5]])
                    if len(self.batch_errors) > 5:
                        errors += f"\n...还有{len(self.batch_errors)-5}个错误"
                    summary += f"\n\n失败详情:\n{errors}"
                if success_count > 0:
                    summary += "\n\n请点击「保存结果」按钮导出图片"
                QMessageBox.information(self, "V7.0 已停止", summary)
                self.status_label.setText(f"已停止，处理了 {success_count} 张图片")
                if success_count > 0:
                    last_idx = max(i for i, t in enumerate(self.batch_temp_files) if t is not None)
                    self.batch_current_index = last_idx
                    self._load_batch_preview(self.batch_current_index)
                    self._update_batch_nav()
                    self.file_label.setText(f"批量结果: {success_count} 张图片 (可用 ◀ ▶ 翻页浏览)")
            else:
                self.status_label.setText("已停止")
                self.hint_label.setVisible(False)
                self.progress_bar.setValue(0)

    def _export_batch_results(self):
        output_dir = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if not output_dir:
            return
        final_dir = os.path.join(output_dir, 'output')
        if not os.path.exists(final_dir):
            os.makedirs(final_dir)
        saved = 0
        for temp_path in self.batch_temp_files:
            if temp_path is None:
                continue
            try:
                shutil.copy2(temp_path, os.path.join(final_dir, os.path.basename(temp_path)))
                saved += 1
            except Exception:
                pass
        QMessageBox.information(self, "成功", f"已导出 {saved} 张图片到:\n{final_dir}")
        self.status_label.setText(f"已导出 {saved} 张图片")

    # ----- 保存与复位 -----
    def _save_image(self):
        if self.batch_temp_files and len(self.batch_temp_files) > 0:
            self._export_batch_results()
            return
        if not self.processed_image_path:
            return
        default_name = ""
        if self.current_image_path:
            name, ext = os.path.splitext(os.path.basename(self.current_image_path))
            default_name = f"{name}_{self._get_process_mode()}{ext}"
        path, _ = QFileDialog.getSaveFileName(
            self, "保存图片", default_name,
            "JPEG图片 (*.jpg);;PNG图片 (*.png);;BMP图片 (*.bmp);;所有文件 (*.*)"
        )
        if not path:
            return
        try:
            with Image.open(self.processed_image_path) as img:
                img.save(path, quality=95)
            self.status_label.setText(f"已保存: {os.path.basename(path)}")
            QMessageBox.information(self, "成功", "图片保存成功！")
        except Exception as e:
            QMessageBox.critical(self, "错误", f"保存失败: {str(e)}")

    def _reset_app(self):
        self.cleanup_temp_file()
        self.current_image_path = None
        self.processed_image_path = None
        self._clear_batch_state()
        self.original_label.setPixmap(QPixmap())
        self.original_label.setText("拖入图片以预览")
        self.original_label.setAlignment(Qt.AlignCenter)
        self.processed_label.setPixmap(QPixmap())
        self.processed_label.setText("处理后的图片将在此显示")
        self.processed_label.setAlignment(Qt.AlignCenter)
        self.file_label.setText("拖拽图片或目录到窗口 | 或点击上方按钮选择文件")
        self.status_label.setText("就绪")
        self.hint_label.setVisible(False)
        self.progress_bar.setValue(0)
        self.process_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)


# ===== 入口 =====
def enable_windows_drag_drop(app):
    try:
        hwnd = ctypes.windll.user32.GetParent(int(app.winId()))
        ctypes.windll.shell32.DragAcceptFiles(hwnd, True)
        WM_DROPFILES = 0x0233
        GWL_WNDPROC = -4
        WndProcType = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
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
                    app._handle_dropped_files(files)
                return 0
            return ctypes.windll.user32.CallWindowProcW(original_proc, hwnd, msg, wparam, lparam)
        proc_ptr = WndProcType(new_proc)
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_WNDPROC, ctypes.cast(proc_ptr, ctypes.c_void_p).value)
        import atexit
        atexit.register(lambda: ctypes.windll.user32.SetWindowLongW(hwnd, GWL_WNDPROC, original_proc))
    except Exception:
        pass


def gui_main():
    start_memory_cleanup_thread()
    app = QApplication(sys.argv)

    app.setStyle('Fusion')
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(245, 246, 250))
    palette.setColor(QPalette.Base, QColor(255, 255, 255))
    app.setPalette(palette)

    app.setStyleSheet("""
        #leftPanel { background-color: #f8f9fa; border-radius: 8px; padding: 4px; }
        #rightPanel { background: white; border-radius: 8px; }
        #runModeGroup, #procModeGroup, #fileGroup, #actionGroup {
            border: 1px solid #dde1e6; border-radius: 6px; background: white; padding: 8px;
        }
        #leftPreviewFrame, #rightPreviewFrame {
            border: 1px solid #dde1e6; border-radius: 6px; background: #fafafa;
        }
        #navFrame {
            border: 1px solid #dde1e6; border-radius: 6px; background: #f8f9fa; padding: 2px;
        }
        QPushButton {
            background: #4a90d9; color: white; border: none; border-radius: 5px;
            padding: 8px 12px; font-size: 13px; min-height: 26px; min-width: 80px;
        }
        QPushButton:hover { background: #3a7bc8; }
        QPushButton:pressed { background: #2d6ab3; }
        QPushButton:disabled { background: #b0bec5; color: #e0e0e0; }
        QPushButton#stopBtn { background: #e74c3c; }
        QPushButton#stopBtn:hover { background: #c0392b; }
        QPushButton#clearBtn { background: #7f8c8d; }
        QPushButton#clearBtn:hover { background: #6c7a7d; }
        QPushButton#saveBtn { background: #27ae60; }
        QPushButton#saveBtn:hover { background: #219a52; }
        QPushButton#navBtn { background: #6c7a7d; min-width: 36px; min-height: 28px; padding: 4px; font-size: 14px; }
        QPushButton#navBtn:hover { background: #5a686b; }
        QPushButton#navBtn:disabled { background: #d5d8dc; }
        QProgressBar {
            border: none; border-radius: 4px; background: #ecf0f1;
            height: 8px; text-align: center; font-size: 10px;
        }
        QProgressBar::chunk {
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3498db, stop:1 #2ecc71);
            border-radius: 4px;
        }
        QRadioButton { spacing: 6px; font-size: 13px; }
        QLabel#previewTitle { font-weight: bold; color: #2c3e50; font-size: 13px; padding: 2px 0; }
    """)

    window = ImageObfuscationApp()
    window.show()

    if sys.platform.startswith('win'):
        enable_windows_drag_drop(window)

    sys.exit(app.exec())


if __name__ == '__main__':
    multiprocessing.freeze_support()
    if sys.platform.startswith('win'):
        try:
            multiprocessing.set_start_method('spawn', force=True)
        except RuntimeError:
            pass
    gui_main()