#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图片处理模块 - 供多进程调用"""

import os
import math
import time
import gc
from PIL import Image
import numpy as np

# 增加PIL图片大小限制
Image.MAX_IMAGE_PIXELS = 1024 * 1024 * 1024  # 10亿像素限制

def gilbert2d(width, height):
    """
    生成希尔伯特曲线坐标（带缓存优化）
    
    Args:
        width: 图片宽度
        height: 图片高度
    
    Returns:
        numpy数组: 希尔伯特曲线坐标 [N, 2]
    """
    coordinates = []
    
    def generate2d(x, y, ax, ay, bx, by):
        w = abs(ax + ay)
        h = abs(bx + by)
        
        dax = 1 if ax > 0 else (-1 if ax < 0 else 0)
        day = 1 if ay > 0 else (-1 if ay < 0 else 0)
        dbx = 1 if bx > 0 else (-1 if bx < 0 else 0)
        dby = 1 if by > 0 else (-1 if by < 0 else 0)
        
        if h == 1:
            for i in range(w):
                coordinates.append((x, y))
                x += dax
                y += day
            return
        
        if w == 1:
            for i in range(h):
                coordinates.append((x, y))
                x += dbx
                y += dby
            return
        
        ax2, ay2 = ax // 2, ay // 2
        bx2, by2 = bx // 2, by // 2
        
        w2 = abs(ax2 + ay2)
        h2 = abs(bx2 + by2)
        
        if 2 * w > 3 * h:
            if (w2 % 2) and (w > 2):
                ax2 += dax
                ay2 += day
            
            generate2d(x, y, ax2, ay2, bx, by)
            generate2d(x + ax2, y + ay2, ax - ax2, ay - ay2, bx, by)
        else:
            if (h2 % 2) and (h > 2):
                bx2 += dbx
                by2 += dby
            
            generate2d(x, y, bx2, by2, ax2, ay2)
            generate2d(x + bx2, y + by2, ax, ay, bx - bx2, by - by2)
            generate2d(x + (ax - dax) + (bx2 - dbx), y + (ay - day) + (by2 - dby),
                      -bx2, -by2, -(ax - ax2), -(ay - ay2))
    
    if width >= height:
        generate2d(0, 0, width, 0, 0, height)
    else:
        generate2d(0, 0, 0, height, width, 0)
    
    return np.array(coordinates, dtype=np.int64)

def encrypt_image(img):
    """
    混淆图片（使用numpy向量化优化）
    
    Args:
        img: PIL Image对象
    
    Returns:
        混淆后的PIL Image对象
    """
    width, height = img.size
    
    # 将图片转换为numpy数组
    img_array = np.array(img)
    
    # 获取希尔伯特曲线坐标
    curve = gilbert2d(width, height)
    
    # 计算偏移量：基于黄金分割比例
    total_pixels = width * height
    offset = round((math.sqrt(5) - 1) / 2 * total_pixels)
    
    # 计算索引映射
    old_indices = curve[:, 0] + curve[:, 1] * width
    new_indices = curve[(np.arange(total_pixels) + offset) % total_pixels]
    new_indices = new_indices[:, 0] + new_indices[:, 1] * width
    
    # 扁平化数组并重新排列
    if img_array.ndim == 3:
        # RGB/RGBA模式
        flat_array = img_array.reshape(-1, img_array.shape[-1])
        result_flat = flat_array[old_indices]
        result_flat = result_flat[np.argsort(new_indices)]
        result_array = result_flat.reshape(height, width, -1)
    else:
        # 灰度模式
        flat_array = img_array.ravel()
        result_flat = flat_array[old_indices]
        result_flat = result_flat[np.argsort(new_indices)]
        result_array = result_flat.reshape(height, width)
    
    # 转换回PIL Image
    result_img = Image.fromarray(result_array)
    return result_img

def decrypt_image(img):
    """
    解混淆图片（使用numpy向量化优化）
    
    Args:
        img: PIL Image对象
    
    Returns:
        解混淆后的PIL Image对象
    """
    width, height = img.size
    
    # 将图片转换为numpy数组
    img_array = np.array(img)
    
    # 获取希尔伯特曲线坐标
    curve = gilbert2d(width, height)
    
    # 计算偏移量：基于黄金分割比例
    total_pixels = width * height
    offset = round((math.sqrt(5) - 1) / 2 * total_pixels)
    
    # 计算索引映射（解密是加密的逆过程）
    new_indices = curve[:, 0] + curve[:, 1] * width
    old_indices = curve[(np.arange(total_pixels) + offset) % total_pixels]
    old_indices = old_indices[:, 0] + old_indices[:, 1] * width
    
    # 扁平化数组并重新排列
    if img_array.ndim == 3:
        # RGB/RGBA模式
        flat_array = img_array.reshape(-1, img_array.shape[-1])
        result_flat = flat_array[old_indices]
        result_flat = result_flat[np.argsort(new_indices)]
        result_array = result_flat.reshape(height, width, -1)
    else:
        # 灰度模式
        flat_array = img_array.ravel()
        result_flat = flat_array[old_indices]
        result_flat = result_flat[np.argsort(new_indices)]
        result_array = result_flat.reshape(height, width)
    
    # 转换回PIL Image
    result_img = Image.fromarray(result_array)
    return result_img

def invert_colors(img):
    """
    反色处理图片（使用numpy向量化优化）
    
    Args:
        img: PIL Image对象
    
    Returns:
        反色后的PIL Image对象
    """
    # 将图片转换为numpy数组
    img_array = np.array(img)
    
    # 反色处理：255 - 像素值
    if img_array.ndim == 3:
        # RGB/RGBA模式
        if img_array.shape[-1] == 4:
            # RGBA模式，保留alpha通道
            result_array = img_array.copy()
            result_array[:, :, :3] = 255 - result_array[:, :, :3]
        else:
            # RGB模式
            result_array = 255 - img_array
    else:
        # 灰度模式
        result_array = 255 - img_array
    
    # 转换回PIL Image
    result_img = Image.fromarray(result_array)
    return result_img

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
        progress_callback: 进度回调函数
    """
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
        if mode == 'encrypt':
            process_func = encrypt_image
        elif mode == 'decrypt':
            process_func = decrypt_image
        elif mode == 'invert':
            process_func = invert_colors
        else:
            process_func = encrypt_image
        
        tile_process(
            input_path,
            temp_path,
            process_func,
            tile_size,
            None
        )
        return (True, filename, temp_path, None)
    except Exception as e:
        return (False, filename, None, str(e))
