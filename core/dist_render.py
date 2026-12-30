# -*- coding: utf-8 -*-
"""
局域网分布式渲染模块

架构说明：
- Master (主控): 负责任务分发、节点管理、结果收集、帧进度跟踪
- Worker (工作节点): 接收任务、执行渲染、返回帧级进度和结果
- 支持一机多 Worker（通过多个端口连接）

通信协议：
- 使用 TCP Socket 进行通信
- JSON 格式消息传输
"""

import json
from .render_layers import (
    frame_number as _frame_number,
    frame_key as _frame_key,
    build_frame_plan,
    validate_layer_frames,
)
import socket
import threading
import time
import os
import subprocess
import shutil
import tempfile
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, Optional, List, Set
from .original_env import get_original_env
from .render_layers import resolve_layer_mode


# ==================== 消息协议 ====================

class MessageType:
    """消息类型定义"""
    # Worker -> Master
    REGISTER = "register"           # Worker 注册
    HEARTBEAT = "heartbeat"         # 心跳包
    TASK_COMPLETE = "task_complete" # 任务完成
    TASK_FAILED = "task_failed"     # 任务失败
    UNREGISTER = "unregister"       # Worker 注销
    FRAME_PROGRESS = "frame_progress"  # 帧渲染进度
    FRAME_SKIPPED = "frame_skipped"    # 帧已跳过（已存在）
    
    # Master -> Worker
    REGISTER_OK = "register_ok"     # 注册成功
    TASK_ASSIGN = "task_assign"     # 分配任务
    TASK_PAUSE = "task_pause"       # 暂停任务
    TASK_RESUME = "task_resume"     # 恢复任务
    TASK_STOP = "task_stop"         # 停止任务
    SHUTDOWN = "shutdown"           # 关闭指令
    
    # UDP 广播发现
    DISCOVERY_BROADCAST = "discovery_broadcast"  # Worker 广播自己
    DISCOVERY_RESPONSE = "discovery_response"    # Master 响应发现


# ==================== UDP 广播发现 ====================

DISCOVERY_PORT = 9998  # UDP 广播端口（与 TCP 端口区分）
DISCOVERY_INTERVAL = 3  # Worker 广播间隔（秒）


class DiscoveryBroadcaster:
    """Worker 端：定期广播自己的存在"""
    
    def __init__(self, worker_port: int, worker_name: str = ""):
        self.worker_port = worker_port
        self.worker_name = worker_name or socket.gethostname()
        self.running = False
        self._thread = None
    
    def start(self):
        """开始广播"""
        self.running = True
        self._thread = threading.Thread(target=self._broadcast_loop, daemon=True)
        self._thread.start()
    
    def stop(self):
        """停止广播"""
        self.running = False
        if self._thread:
            self._thread.join(timeout=2)
    
    def _broadcast_loop(self):
        """广播循环"""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        
        # 获取本机局域网 IP：连一个外部地址取出口网卡地址，比 gethostbyname 可靠
        # （多网卡或主机名解析到回环时会拿到 127.0.0.1，Master 那边就连不上了）
        local_ip = ""
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.settimeout(1.0)
            probe.connect(("8.8.8.8", 80))
            local_ip = probe.getsockname()[0]
            probe.close()
        except Exception:
            local_ip = ""
        if not local_ip or local_ip.startswith("127."):
            try:
                local_ip = socket.gethostbyname(socket.gethostname())
            except Exception:
                local_ip = "127.0.0.1"
        
        # 计算子网广播地址 (e.g., 192.168.1.100 -> 192.168.1.255)
        broadcast_addresses = ['255.255.255.255']
        try:
            parts = local_ip.split('.')
            if len(parts) == 4:
                subnet_broadcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
                if subnet_broadcast not in broadcast_addresses:
                    broadcast_addresses.append(subnet_broadcast)
        except Exception:
            pass
        
        def _send_broadcast():
            message = json.dumps({
                'type': DISCOVERY_BROADCAST,
                'ip': local_ip,
                'port': self.worker_port,
                'name': self.worker_name,
            }).encode('utf-8')
            for addr in broadcast_addresses:
                try:
                    sock.sendto(message, (addr, DISCOVERY_PORT))
                except Exception:
                    pass
        
        while self.running:
            _send_broadcast()
            time.sleep(DISCOVERY_INTERVAL)
        
        sock.close()


class DiscoveryListener:
    """Master 端：监听 Worker 广播"""
    
    def __init__(self, main_window):
        self.main_window = main_window
        self.running = False
        self._thread = None
        self.discovered_workers: Dict[str, Dict[str, Any]] = {}  # {ip: {ip, port, name, last_seen}}
        self._lock = threading.Lock()
        self._callback = None
    
    def start(self, callback=None):
        """开始监听"""
        self.running = True
        self._callback = callback
        self._thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._thread.start()
    
    def stop(self):
        """停止监听"""
        self.running = False
        if self._thread:
            self._thread.join(timeout=2)
    
    def get_discovered_workers(self) -> Dict[str, Dict[str, Any]]:
        """获取发现的 Worker 列表"""
        with self._lock:
            return dict(self.discovered_workers)
    
    def _listen_loop(self):
        """监听循环"""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('0.0.0.0', DISCOVERY_PORT))
        except Exception as e:
            self.main_window._log(f"监听 Worker 广播失败 (UDP {DISCOVERY_PORT} 可能被占用): {e}", "ERROR")
            sock.close()
            return
        sock.settimeout(1.0)
        
        self.main_window._log(f"开始监听 Worker 广播 (UDP {DISCOVERY_PORT})", "INFO")
        
        last_cleanup = time.time()
        recv_count = 0
        
        while self.running:
            try:
                data, addr = sock.recvfrom(1024)
                recv_count += 1
                message = json.loads(data.decode('utf-8'))
                
                if message.get('type') == DISCOVERY_BROADCAST:
                    ip = message.get('ip', addr[0])
                    port = message.get('port', 0)
                    name = message.get('name', '未知')
                    
                    # 一机多 Worker 时同一 IP 会有多个端口，按 ip:port 记录才不会互相覆盖
                    key = f"{ip}:{port}"
                    is_new = False
                    with self._lock:
                        is_new = key not in self.discovered_workers
                        self.discovered_workers[key] = {
                            'ip': ip,
                            'port': port,
                            'name': name,
                            'last_seen': time.time(),
                        }
                    
                    if is_new:
                        self.main_window._log(f"发现 Worker: {name} ({ip}:{port})", "INFO")
                    
                    if self._callback:
                        self._callback(ip, port, name)
                        
            except socket.timeout:
                # 定期清理超时的 Worker（每 60 秒）
                current_time = time.time()
                if current_time - last_cleanup > 60:
                    self.cleanup_stale(timeout=60)
                    last_cleanup = current_time
                continue
            except Exception as e:
                if self.running:
                    self.main_window._log(f"处理 Worker 广播失败: {e}", "WARNING")
        
        sock.close()
    
    def cleanup_stale(self, timeout: int = 60):
        """清理超时的 Worker"""
        current_time = time.time()
        with self._lock:
            stale_keys = [
                key for key, info in self.discovered_workers.items()
                if current_time - info.get('last_seen', 0) > timeout
            ]
            for key in stale_keys:
                del self.discovered_workers[key]


# ==================== MtoA 路径检测 ====================

def _find_mtoa_path(maya_exe: str, log_func=None) -> str:
    """查找 ArnoldRenderer.xml 所在目录（即 MAYA_RENDER_DESC_PATH 的值）"""
    if not maya_exe:
        return ""
    
    def log(msg):
        if log_func:
            log_func(msg)
    
    maya_dir = os.path.dirname(os.path.dirname(maya_exe))
    maya_drive = os.path.splitdrive(maya_dir)[0]
    maya_version = os.path.basename(maya_dir).replace("Maya", "")
    
    msg = f"开始查找: Maya={maya_dir}, 版本={maya_version}, 驱动器={maya_drive}"
    log(msg)

    # 收集所有需要检查的候选目录
    candidate_dirs = []
    
    # 1. 从 .mod 模块文件解析出的安装路径
    mod_candidates = [
        os.path.join(maya_drive, os.sep, "Program Files", "Common Files", "Autodesk Shared", "Modules", "Maya", maya_version, "MtoA.mod"),
        os.path.join(maya_drive, os.sep, "Program Files", "Common Files", "Autodesk Shared", "Modules", "Maya", maya_version, "mtoa.mod"),
        os.path.join(maya_drive, os.sep, "Program Files", "Common Files", "Autodesk Shared", "Modules", "Maya", maya_version, "MtoA.module"),
        os.path.join(maya_drive, os.sep, "Program Files", "Common Files", "Autodesk Shared", "Modules", "MtoA.mod"),
        os.path.join("C:", os.sep, "Program Files", "Common Files", "Autodesk Shared", "Modules", "Maya", maya_version, "MtoA.mod"),
    ]
    
    for mod_path in mod_candidates:
        if os.path.exists(mod_path):
            log(f"  发现模块文件: {mod_path}")
            try:
                with open(mod_path, 'r', encoding='utf-8', errors='ignore') as f:
                    for line in f:
                        line_stripped = line.strip()
                        if line_stripped.startswith('+'):
                            parts = line_stripped.split(None, 3)
                            if len(parts) >= 4:
                                install_path = parts[3].strip()
                            elif len(parts) == 3:
                                install_path = parts[2].strip()
                            else:
                                continue
                            candidate_dirs.append(install_path)
                            candidate_dirs.append(os.path.join(install_path, "mtoa"))
            except Exception as e:
                log(f"  读取模块文件失败: {e}")
    
    # 2. 常见安装路径（所有驱动器）
    for drive in [maya_drive, "C:", "D:"]:
        if not drive:
            continue
        base = drive + os.sep
        candidate_dirs.extend([
            os.path.join(base, "Program Files", "Autodesk", "Arnold", f"maya{maya_version}"),
            os.path.join(base, "Program Files", "Autodesk", "Arnold", f"Maya{maya_version}"),
            os.path.join(base, "Program Files", "Autodesk", "Arnold", f"maya{maya_version}", "mtoa"),
            os.path.join(base, "Program Files", "Autodesk", "Arnold", "mtoa"),
            os.path.join(base, "Program Files", "Autodesk", "MtoA"),
            os.path.join(base, "Program Files", "Autodesk", "Arnold"),
            os.path.join(base, "solidangle", "mtoadeploy", maya_version),
            os.path.join(base, "solidangle", "MtoA"),
            os.path.join(base, "Program Files", "Arnold"),
        ])
    
    # Maya 安装目录附近
    candidate_dirs.append(os.path.join(maya_dir, "MtoA"))
    candidate_dirs.append(os.path.join(maya_dir, "plug-ins", "mtoa"))
    candidate_dirs.append(os.path.join(maya_dir, "..", "MtoA"))
    candidate_dirs.append(os.path.join(maya_dir, "..", "Arnold", f"maya{maya_version}", "mtoa"))
    
    # 3. 去重并检查每个候选目录
    seen = set()
    for path in candidate_dirs:
        normalized = os.path.normpath(path)
        if normalized in seen or not os.path.exists(normalized):
            continue
        seen.add(normalized)
        
        # 检查 ArnoldRenderer.xml 是否直接在这个目录中
        if os.path.exists(os.path.join(normalized, "ArnoldRenderer.xml")):
            msg = f"  ✓ 找到 ArnoldRenderer.xml: {normalized}"
            log(msg)
            return normalized
        
        # 检查 rendererDesc 子目录
        desc_dir = os.path.join(normalized, "rendererDesc")
        if os.path.exists(os.path.join(desc_dir, "ArnoldRenderer.xml")):
            msg = f"  ✓ 找到 ArnoldRenderer.xml (rendererDesc): {desc_dir}"
            log(msg)
            return desc_dir
    
    # 4. os.walk 搜索（限制深度 4 层）
    log(f"  候选目录未找到，尝试 os.walk 搜索...")
    search_roots = set()
    for drive in [maya_drive, "C:", "D:"]:
        if drive:
            search_roots.add(os.path.join(drive, os.sep, "Program Files"))
    
    for root in search_roots:
        if not os.path.exists(root):
            continue
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                rel_depth = dirpath.replace(root, '').strip(os.sep).count(os.sep)
                if rel_depth > 4:
                    dirnames.clear()
                    continue
                if 'ArnoldRenderer.xml' in filenames:
                    msg = f"  ✓ os.walk 找到 ArnoldRenderer.xml: {dirpath}"
                    log(msg)
                    return dirpath
        except Exception:
            pass
    
    # 5. 注册表
    try:
        import winreg
        reg_keys = [
            r"SOFTWARE\Autodesk\Arnold\Common",
            r"SOFTWARE\Autodesk\MtoA",
            r"SOFTWARE\SolidAngle\MtoA",
        ]
        for reg_key, root_hive in [(k, winreg.HKEY_LOCAL_MACHINE) for k in reg_keys] + [(k, winreg.HKEY_CURRENT_USER) for k in reg_keys]:
            try:
                with winreg.OpenKey(root_hive, reg_key) as key:
                    i = 0
                    while True:
                        try:
                            name, value, _ = winreg.EnumValue(key, i)
                            if name and isinstance(value, str):
                                # 检查值是否指向包含 ArnoldRenderer.xml 的目录
                                for check_path in [value, os.path.join(value, "rendererDesc")]:
                                    if os.path.exists(os.path.join(check_path, "ArnoldRenderer.xml")):
                                        log(f"  ✓ 从注册表找到: {check_path}")
                                        return check_path
                            i += 1
                        except WindowsError:
                            break
            except WindowsError:
                pass
        
        maya_version_short = maya_version.split('.')[0]
        reg_modules = f"SOFTWARE\\Autodesk\\Maya\\{maya_version_short}\\Modules"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_modules) as key:
                i = 0
                while True:
                    try:
                        module_name, module_path, _ = winreg.EnumValue(key, i)
                        if 'mtoa' in module_name.lower() and isinstance(module_path, str):
                            for check_path in [module_path, os.path.join(module_path, "rendererDesc")]:
                                if os.path.exists(os.path.join(check_path, "ArnoldRenderer.xml")):
                                    log(f"  ✓ 从 Maya Modules 注册表找到: {check_path}")
                                    return check_path
                        i += 1
                    except WindowsError:
                        break
        except WindowsError:
            pass
    except ImportError:
        pass
    
    log(f"  ✗ 未找到 ArnoldRenderer.xml")
    return ""


# ==================== 渲染器名称映射 ====================

RENDERER_SHORT_NAMES = {
    "V-Ray": "vray", "Arnold": "arnold", "Maya Software": "sw",
    "Pencil+ 4 Line": "pencil4line",
    "Maya Hardware": "hw", "Maya Hardware 2.0": "hw2",
    "Redshift": "redshift", "RenderMan": "renderman",
    "Mental Ray": "mr", "IRay": "iray", "FinalRender": "fr", "Octane": "octane",
}


def _renderer_short_name(renderer: str) -> str:
    """把界面上的渲染器名映射成 Render.exe 的 -r 参数值，空/file_parser 表示用场景设置"""
    if not renderer or renderer == 'file_parser':
        return ''
    return RENDERER_SHORT_NAMES.get(renderer, renderer.lower())


def _prepare_renderer_description(renderer, maya_exe, env, directory):
    # 两种插件都在读取场景后、解析输出格式前需要自己的设置节点。
    if renderer not in ('arnold', 'redshift'):
        return
    paths = env.get('MAYA_RENDER_DESC_PATH', '').split(os.pathsep)
    if renderer == 'arnold':
        paths.append(_find_mtoa_path(maya_exe))
        marker = b'loadPlugin -quiet mtoa;'
        replacement = marker + b' if (!`objExists defaultArnoldDriver`) python("import mtoa.core; mtoa.core.createOptions()");'
    else:
        marker = b'redshiftRegisterRenderer();'
        replacement = b'if (!`pluginInfo -q -loaded redshift4maya`) loadPlugin -quiet redshift4maya; ' + marker
    filename = renderer + 'Renderer.xml'
    for folder in paths:
        if not folder or not os.path.isfile(os.path.join(folder, filename)):
            continue
        with open(os.path.join(folder, filename), 'rb') as source:
            xml = source.read()
        if marker not in xml:
            return
        with open(os.path.join(directory, filename), 'wb') as target:
            target.write(xml.replace(marker, replacement, 1))
        env['MAYA_RENDER_DESC_PATH'] = os.pathsep.join([directory] + [p for p in paths if p])
        return


def _read_render_output(path):
    with open(path, 'rb') as stream:
        raw = stream.read()
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('gb18030', errors='replace')


def _stage_rendered_frame(staging_dir, final_output_path, output_frame):
    """把临时目录中的单帧改名为确定的整数输出编号。

    小数采样在不同渲染器中的默认扩展名规则不一致。每帧使用独立暂存目录，
    渲染成功后只移动一个图片，彻底避免 10.5/11 等采样相互覆盖。
    """
    images = []
    for root, _, files in os.walk(staging_dir):
        for filename in files:
            if re.search(r'\.(?:exr|png|jpe?g|tiff?|iff|tga|bmp|hdr|dpx|sgi|rgb|pic|psd|rla|cin|webp)$',
                         filename, re.I):
                path = os.path.join(root, filename)
                if os.path.getsize(path) > 0:
                    images.append(path)
    if len(images) != 1:
        raise RuntimeError(f'小数采样暂存目录应只有一张图片，实际找到 {len(images)} 张')
    source = images[0]
    rel_dir = os.path.relpath(os.path.dirname(source), staging_dir)
    target_dir = final_output_path if rel_dir == os.curdir else os.path.join(final_output_path, rel_dir)
    os.makedirs(target_dir, exist_ok=True)
    source_name = os.path.basename(source)
    source_stem, source_ext = os.path.splitext(source_name)
    # 同时识别常规 -001 和 Arnold 的 00-1 负数帧后缀。
    match = re.match(r'^(.*?)(0*-?\d+)$', source_stem)
    if match:
        prefix, old_token = match.groups()
        digit_width = max(4, len(re.sub(r'\D', '', old_token)))
        target_name = f'{prefix}{int(output_frame):0{digit_width}d}{source_ext}'
    else:
        target_name = f'{source_stem}.{int(output_frame):04d}{source_ext}'
    target = os.path.join(target_dir, target_name)
    if os.path.exists(target):
        raise RuntimeError(f'整数输出文件已存在，拒绝覆盖: {target}')
    shutil.move(source, target)
    return target


def _contiguous_runs(frames: List[int]) -> List[tuple]:
    """把帧号列表切成连续区间 [(start, end), ...]，给不支持间断帧的渲染器用"""
    runs = []
    for f in sorted(frames):
        if runs and f == runs[-1][1] + 1:
            runs[-1][1] = f
        else:
            runs.append([f, f])
    return [(start, end) for start, end in runs]


def _find_frame_files(output_path: str, file_name: str, layer_name: str, frame: int) -> List[str]:
    """查找指定帧的渲染输出文件（支持各种命名格式，递归搜索子目录）"""
    if not os.path.exists(output_path):
        return []
    
    frame = _frame_number(frame)
    # Arnold 的负号可能位于补零之后，例如 00-1；其他渲染器常用 -001。
    number = (r'0*-0*' if frame < 0 else r'0*') + str(abs(frame))
    ext = r'(?:exr|png|jpe?g|tiff?|iff|tga|bmp|hdr|dpx|sgi|rgb|pic|psd|rla|cin|webp)'
    suffix = re.compile(rf'(?:[._]{number}\.{ext}|\.{ext}[._]{number})$', re.I)
    # Render Setup 的层名常带 rs_ 前缀（如 rs_CH_KEY），但 Maya 写出的目录名/文件名
    # 会把前缀去掉（CH_KEY/CH_KEY.0101.exr），两种写法都要能匹配上。
    layer_names = []
    if layer_name:
        layer_names.append(layer_name)
        stripped = re.sub(r'^rs_', '', layer_name, flags=re.I)
        if stripped and stripped.casefold() != layer_name.casefold():
            layer_names.append(stripped)
    layer_token = (
        re.compile(
            r'(?:^|[._-])(?:%s)$' % '|'.join(re.escape(n) for n in layer_names), re.I)
        if layer_names else None
    )
    layer_folders = {n.casefold() for n in layer_names}
    found_files = []
    for root, _, files in os.walk(output_path):
        parts = os.path.relpath(root, output_path).split(os.sep)
        parts.insert(0, os.path.basename(os.path.normpath(output_path)))
        in_layer = any(part.casefold() in layer_folders for part in parts) if layer_folders else False
        for filename in files:
            match = suffix.search(filename)
            if not match:
                continue
            prefix = filename[:match.start()]
            if layer_token and not in_layer and not layer_token.search(prefix):
                continue
            full_path = os.path.join(root, filename)
            try:
                if os.path.getsize(full_path) > 0:
                    found_files.append(full_path)
            except OSError:
                continue
    return found_files


def _is_frame_rendered(output_path: str, file_name: str, layer_name: str, frame: int) -> bool:
    """检查指定帧是否已经渲染完成"""
    return len(_find_frame_files(output_path, file_name, layer_name, frame)) > 0


# ==================== Master 服务端 ====================

class DistMaster:
    """分布式渲染主控端"""
    
    def __init__(self, port: int, main_window):
        self.port = port
        self.main_window = main_window
        self.server_socket = None
        self.running = False
        self._main_window_alive = True
        self._stopped = False
        self.nodes: Dict[str, Dict[str, Any]] = {}  # {ip: {socket, status, current_task, completed, frame_progress, worker_id}}
        self.task_queue = []
        self._pending_normal_frames: Dict[str, tuple] = {}  # {task_id: (剩余帧列表, 参考任务)}
        self._failed_task_ids: Set[str] = set()
        self._priority_task_ids: Set[str] = set()  # 有优先帧设置的 task_id
        self._priority_completed_ids: Set[str] = set()  # 优先帧已完成的 task_id
        self._fully_completed_ids: Set[str] = set()  # 已发出"全部完成"信号的 task_id
        self._layer_task_counts: Dict[str, int] = {}  # {task_id: 总任务数}
        self._layer_task_completed: Dict[str, int] = {}  # {task_id: 已完成任务数}
        # 按渲染层统计任务数/完成数，用于某一层全部帧任务完成后单独打勾记录
        self._layer_totals: Dict[str, Dict[str, int]] = {}  # {task_id: {层名: 该层总任务数}}
        self._layer_done: Dict[str, Dict[str, int]] = {}  # {task_id: {层名: 该层已完成任务数}}
        self._layer_pending: Dict[str, Set[str]] = {}  # {task_id: 还有剩余帧未分发的层名}
        self._layer_done_notified: Dict[str, Set[str]] = {}  # {task_id: 已通知层完成的层名}
        self._task_render_durations: Dict[str, int] = {}  # {task_id: 累计渲染耗时(秒)}
        self.lock = threading.RLock()
        self._send_lock = threading.Lock()  # 同一连接的并发发送要串行，避免 JSON 行交错
        self._paused = False  # 暂停期间不再分发新任务
        self._threads = []
        self._worker_counter = 0
    
    def start(self):
        """启动 Master 服务"""
        self.running = True
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # Windows 上 SO_REUSEADDR 允许和已经在监听的进程共用同一端口，
        # Worker 连上来可能被那个进程抢走（协议不同就会出现"消息解析失败"），
        # 所以这里用独占绑定：端口被占用就直接报错，而不是悄悄共用。
        if os.name == 'nt':
            exclusive = getattr(socket, 'SO_EXCLUSIVEADDRUSE', None)
            if exclusive is not None:
                try:
                    self.server_socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
                except Exception:
                    pass
        else:
            self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.server_socket.bind(('0.0.0.0', self.port))
        except OSError as e:
            self.running = False
            try:
                self.server_socket.close()
            except Exception:
                pass
            self.server_socket = None
            raise OSError(f"端口 {self.port} 已被占用（可能已有 Master 在运行）: {e}")
        self.server_socket.listen(20)  # 增加连接数以支持一机多 Worker
        
        # 启动接受连接线程
        accept_thread = threading.Thread(target=self._accept_connections, daemon=True)
        accept_thread.start()
        self._threads.append(accept_thread)
        
        # 启动心跳检测线程
        heartbeat_thread = threading.Thread(target=self._check_heartbeats, daemon=True)
        heartbeat_thread.start()
        self._threads.append(heartbeat_thread)
    
    def stop(self):
        """停止 Master 服务"""
        self.running = False
        self._main_window_alive = False
        if self.server_socket:
            try:
                self.server_socket.close()
            except Exception:
                pass
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=1.0)
    
    def get_nodes(self) -> Dict[str, Dict[str, Any]]:
        """获取所有节点信息（包含帧进度）"""
        with self.lock:
            result = {}
            for worker_id, info in self.nodes.items():
                frame_progress = info.get('frame_progress', {})
                result[worker_id] = {
                    'worker_id': worker_id,
                    'ip': info.get('ip', '未知'),
                    'status': info.get('status', '未知'),
                    'current_task': info.get('current_task', '-'),
                    'completed': info.get('completed', 0),
                    'current_layer': frame_progress.get('layer_name', '-'),
                    'current_frame': frame_progress.get('current_frame', '-'),
                    'total_frames': frame_progress.get('total_frames', '-'),
                }
            return result
    
    def assign_task(self, task_data: Dict[str, Any]):
        """添加任务到队列并分发（按帧拆分）"""
        self._all_done_called = False
        self._stopped = False
        task_id = task_data.get('task_id', '')
        nothing_to_render = False
        with self.lock:
            # 重新分发同一任务时，清掉上一轮遗留的优先帧/剩余帧状态
            if task_id:
                self._failed_task_ids.discard(task_id)
                self._priority_task_ids.discard(task_id)
                self._priority_completed_ids.discard(task_id)
                self._fully_completed_ids.discard(task_id)
                self._pending_normal_frames.pop(task_id, None)
                self._task_render_durations.pop(task_id, None)
                self._layer_totals.pop(task_id, None)
                self._layer_done.pop(task_id, None)
                self._layer_pending.pop(task_id, None)
                self._layer_done_notified.pop(task_id, None)
            # 将文件任务拆分成帧级别任务
            try:
                frame_tasks = self._split_task_to_frames(task_data)
            except ValueError as exc:
                self._failed_task_ids.add(task_id)
                self.main_window._log(f'任务 {task_id} 帧设置无效：{exc}', 'ERROR')
                self.main_window.signals.dist_task_failed.emit(task_id, str(exc))
                self._check_all_tasks_done()
                return
            self.task_queue.extend(frame_tasks)
            # 记录该文件的总任务数（用于判断是否所有层都完成）
            if task_id:
                # 设置为当前拆分成的任务数，不是累加（每次assign_task处理整个文件）
                self._layer_task_counts[task_id] = len(frame_tasks)
                self._layer_task_completed[task_id] = 0
                # 按层记录初始任务数；优先帧对应的剩余帧分发前，该层不能算完成
                layer_totals: Dict[str, int] = {}
                for frame_task in frame_tasks:
                    layer_name = frame_task.get('layer_name', '')
                    if layer_name:
                        layer_totals[layer_name] = layer_totals.get(layer_name, 0) + 1
                self._layer_totals[task_id] = layer_totals
                self._layer_done[task_id] = {name: 0 for name in layer_totals}
                self._layer_done_notified[task_id] = set()
                pending = self._pending_normal_frames.get(task_id)
                pending_layer_names: Set[str] = set()
                if pending:
                    ref_task = pending[1] if isinstance(pending, tuple) and len(pending) > 1 else {}
                    for layer_entry in ref_task.get('pending_layers') or []:
                        if layer_entry and layer_entry[0]:
                            pending_layer_names.add(layer_entry[0])
                self._layer_pending[task_id] = pending_layer_names
            self.main_window._log(f"任务 {task_data.get('file_name', '')} 已拆分为 {len(frame_tasks)} 个帧任务", "INFO")
            # 所有帧都已存在（跳过已存在帧）且没有暂存的剩余帧时，直接标记完成，
            # 否则计数为 0 永远等不到"全部完成"信号，任务会一直挂在等待中
            nothing_to_render = (not frame_tasks and task_id
                                 and task_id not in self._pending_normal_frames)
        if nothing_to_render:
            self.main_window._log(f"任务 {task_data.get('file_name', '')} 没有需要渲染的帧，标记为完成", "INFO")
            if hasattr(self.main_window, 'signals') and hasattr(self.main_window.signals, 'dist_task_fully_completed'):
                self.main_window.signals.dist_task_fully_completed.emit(task_id, 0)
            self._check_all_tasks_done()
            return
        self._dispatch_tasks()
    
    def _split_task_to_frames(self, task_data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """将文件任务拆分成帧级别任务"""
        frame_tasks = []
        task_id = task_data.get('task_id', '')
        file_name = task_data.get('file_name', '')
        file_path = task_data.get('file_path', '')
        maya_exe = task_data.get('maya_exe', '')
        output_path = task_data.get('output_path', '')
        renderer = task_data.get('renderer', '')
        output_format = task_data.get('output_format', 'png')
        name_format = task_data.get('name_format', '')
        project_path = task_data.get('project_path', '')
        gpu_accel = task_data.get('gpu_accel', False)
        gpu_device = task_data.get('gpu_device', '')
        thread_count = task_data.get('thread_count', 0)
        plugins = task_data.get('plugins', [])
        env_vars = task_data.get('env_vars', {})
        skip_existing = task_data.get('skip_existing_frames', False)
        timeout = task_data.get('timeout', 86400)
        preset_path = task_data.get('preset_path', '')
        # 单节点并发帧数：优先用任务自带值，缺失时读 Master 配置
        concurrent_frames = task_data.get('concurrent_frames')
        if concurrent_frames is None:
            concurrent_frames = (self.main_window._config_manager.get_dist_concurrent_frames()
                                 if hasattr(self.main_window, '_config_manager') else 1)
        clean_env = task_data.get('clean_env', False)
        # 输出设置
        override_resolution = task_data.get('override_resolution', False)
        resolution_width = task_data.get('resolution_width', 1920)
        resolution_height = task_data.get('resolution_height', 1080)
        override_format = task_data.get('override_format', False)
        override_name = task_data.get('override_name', False)
        
        # 初始化变量（避免 UnboundLocalError）
        sf = ef = bf = None
        priority_list = []
        normal_frame_tasks = []
        pending_layers = []  # [(层名, [等待手动触发的普通帧])]
        layer_name = ''
        
        def _make_frame_task():
            """生成帧任务的基础字段（优先帧与普通帧共用）"""
            return {
                'type': 'frame_task',
                'task_id': task_id,
                'file_name': file_name,
                'file_path': file_path,
                'maya_exe': maya_exe,
                'layer_name': layer_name,
                'output_path': output_path,
                'renderer': renderer,
                'output_format': output_format,
                'name_format': name_format,
                'project_path': project_path,
                'gpu_accel': gpu_accel,
                'gpu_device': gpu_device,
                'thread_count': thread_count,
                'plugins': plugins,
                'env_vars': env_vars,
                'timeout': timeout,
                'preset_path': preset_path,
                'skip_existing_frames': skip_existing,
                'clean_env': clean_env,
                'override_resolution': override_resolution,
                'resolution_width': resolution_width,
                'resolution_height': resolution_height,
                'override_format': override_format,
                'override_name': override_name,
            }
        
        # 获取层帧数据
        layer_frame_data = task_data.get('layer_frame_data', [])
        if layer_frame_data:
            # 新版：有帧范围数据
            for layer_info in layer_frame_data:
                layer_name = layer_info.get('layer_name', '')
                # 跳过 masterLayer
                if layer_name == 'masterLayer':
                    continue
                validate_layer_frames(layer_info)
                start_frame = layer_info.get('start_frame', 1)
                end_frame = layer_info.get('end_frame', 100)
                by_frame = layer_info.get('by_frame', 1)
                priority_frames = layer_info.get('priority_frames')
                seq_frames = layer_info.get('seq_frames')
                
                plan = build_frame_plan(layer_info)
                sf = _frame_number(start_frame) if start_frame not in (None, '') else None
                ef = _frame_number(end_frame) if end_frame not in (None, '') else None
                bf = _frame_number(by_frame) if by_frame not in (None, '') else None
                if not plan and not seq_frames:
                    # 无有效帧范围，生成一个无帧参数的任务（非分布式风格）
                    task = _make_frame_task()
                    task.update({'frame': None, 'end_frame': None, 'by_frame': None})
                    frame_tasks.append(task)
                    continue

                frame_output_map = {_frame_key(item['sample']): item['output'] for item in plan}
                all_frames = []
                for item in plan:
                    sample = item['sample']
                    output_frame = item['output']
                    if skip_existing and _is_frame_rendered(output_path, file_name, layer_name, output_frame):
                        continue
                    all_frames.append(sample)

                if not all_frames:
                    continue

                # 小数采样或显式重新编号时，一帧一个独立暂存任务，最后改成整数扩展名。
                needs_stage = bool(layer_info.get('renumber_frames')) or any(
                    isinstance(f, float) and not f.is_integer() for f in all_frames)
                is_seq_frames = bool(seq_frames) and not needs_stage

                # 当并发帧数为 0 时，整数连续范围可整段提交；小数采样必须逐帧安全改名。
                if concurrent_frames == 0 and not priority_frames and not needs_stage:
                    task = _make_frame_task()
                    if is_seq_frames or skip_existing:
                        # 间断帧必须原样带上，否则会退化成渲染场景默认帧范围
                        task.update({'frame': None, 'end_frame': None, 'by_frame': None,
                                     'seq_frames': list(all_frames)})
                    else:
                        task.update({'frame': sf, 'end_frame': ef, 'by_frame': bf})
                    frame_tasks.append(task)
                    continue

                batch_size = 1 if needs_stage else (concurrent_frames or len(all_frames))
                
                # 如果有优先帧，拆分为优先帧列表和普通帧列表
                priority_list = []
                normal_list = list(all_frames)  # 默认所有帧为普通帧
                normal_frame_tasks = []  # 暂存普通帧任务
                if priority_frames:
                    priority_set = {_frame_key(f) for f in priority_frames}
                    # 重新拆分：优先帧和普通帧
                    priority_list = []
                    normal_list = []
                    for f in all_frames:
                        (priority_list if _frame_key(f) in priority_set else normal_list).append(f)
                    # 并发为零时按层派发，优先帧与剩余帧仍分两阶段执行。
                    if concurrent_frames == 0 and priority_list and not needs_stage:
                        task = _make_frame_task()
                        task.update(priority=True, seq_frames=priority_list)
                        frame_tasks.append(task)
                        if normal_list:
                            pending_layers.append((layer_name, normal_list, frame_output_map))
                        continue
                    for f in priority_list:
                        task = _make_frame_task()
                        task['priority'] = True
                        task['output_frame'] = frame_output_map[_frame_key(f)]
                        task['stage_output'] = needs_stage
                        if is_seq_frames:
                            task['seq_frames'] = [f]
                        else:
                            task['frame'] = f
                            task['end_frame'] = f
                            task['by_frame'] = 1
                        frame_tasks.append(task)
                
                has_priority = bool(priority_list)
                
                # 构建普通帧任务：按并发帧数打包
                # 当并发帧数 > 1 时，使用 seq_frames 模式实现一机多帧
                # 否则使用连续帧模式
                for i in range(0, len(normal_list), batch_size):
                    batch = normal_list[i:i + batch_size]
                    if has_priority:
                        # 有优先帧的层：普通帧只暂存，等用户手动触发后再分发
                        # （这里不能再入队，否则优先帧和普通帧会同时渲染）
                        normal_frame_tasks.extend(batch)
                        continue
                    task = _make_frame_task()
                    task['stage_output'] = needs_stage
                    if is_seq_frames or (batch_size > 1 and len(batch) > 1):
                        # 序列帧模式或并发帧数>1且批次帧数>1：使用 seq_frames（一机多帧）
                        task['seq_frames'] = batch
                        task['output_frames'] = [frame_output_map[_frame_key(f)] for f in batch]
                    else:
                        # 连续帧模式：使用 frame-end_frame
                        task['frame'] = batch[0]
                        task['end_frame'] = batch[-1]
                        task['by_frame'] = 1
                        task['output_frame'] = frame_output_map[_frame_key(batch[0])]
                    frame_tasks.append(task)

                if has_priority and normal_frame_tasks:
                    pending_layers.append((layer_name, sorted(normal_frame_tasks), frame_output_map))
        else:
            # 无层模式：创建一个无帧参数的任务
            task = _make_frame_task()
            task.update({'layer_name': '', 'frame': None, 'end_frame': None, 'by_frame': None})
            frame_tasks.append(task)
        
        # 有优先帧的层：把普通帧按层暂存，等优先帧完成、用户手动触发后再分发
        if pending_layers:
            all_pending_frames = sorted(f for _, frames, *_ in pending_layers for f in frames)
            priority_count = sum(1 for t in frame_tasks if t.get('priority'))
            self._priority_task_ids.add(task_id)
            self._pending_normal_frames[task_id] = (all_pending_frames, {
                'task_id': task_id, 'file_name': file_name, 'file_path': file_path,
                'maya_exe': maya_exe, 'layer_name': pending_layers[0][0], 'output_path': output_path,
                'renderer': renderer, 'output_format': output_format, 'name_format': name_format,
                'project_path': project_path, 'gpu_accel': gpu_accel, 'gpu_device': gpu_device,
                'thread_count': thread_count, 'plugins': plugins, 'env_vars': env_vars,
                'timeout': timeout, 'preset_path': preset_path,
                'skip_existing_frames': skip_existing,
                'clean_env': clean_env,
                'render_layer_mode': task_data.get('render_layer_mode', ''),
                'override_resolution': override_resolution,
                'resolution_width': resolution_width,
                'resolution_height': resolution_height,
                'override_format': override_format,
                'override_name': override_name,
                'concurrent_frames': concurrent_frames,
                'pending_layers': pending_layers,
            })
            self.main_window._log(
                f"任务 {file_name} 优先帧 {priority_count} 个已入队，剩余 {len(all_pending_frames)} 个等待手动触发",
                "INFO")
        
        # 帧任务都是从 task_data 拆出来的，层系统信息要一并带上，
        # Worker 端构建环境时才能判断是否要启用传统渲染层模式
        layer_mode = task_data.get('render_layer_mode', '')
        for frame_task in frame_tasks:
            frame_task.setdefault('render_layer_mode', layer_mode)
            frame_task.setdefault('concurrent_frames', concurrent_frames)

        return frame_tasks

    def dispatch_pending_frames(self, task_id: str) -> bool:
        """分发暂存的普通帧（优先帧完成后用户手动触发）
        按层、按并发帧数拆成 seq_frames 批次，与非分布式一致"""
        with self.lock:
            if (task_id not in self._pending_normal_frames or task_id in self._failed_task_ids
                    or task_id not in self._priority_completed_ids):
                return False
            pending_data = self._pending_normal_frames.pop(task_id)
            self._priority_task_ids.discard(task_id)
            # 保留 _priority_completed_ids，用于判断剩余帧是否也完成
            
            remaining_frames, ref_task = pending_data
            remaining_frames = sorted(remaining_frames)
            
            # 按层拆分：多图层时每层的剩余帧必须渲在各自的层上
            pending_layers = ref_task.get('pending_layers')
            if not pending_layers:
                pending_layers = [(ref_task.get('layer_name', ''), remaining_frames)]
            
            # 按并发帧数拆分为多个 seq 批次
            concurrent = ref_task.get('concurrent_frames')
            if concurrent is None:
                concurrent = (self.main_window._config_manager.get_dist_concurrent_frames()
                              if hasattr(self.main_window, '_config_manager') else 1)
            concurrent = int(concurrent)
            self._all_done_called = False
            
            new_tasks = []
            layer_added_tasks: Dict[str, int] = {}
            for pending_layer in pending_layers:
                layer_name, layer_frames = pending_layer[0], sorted(pending_layer[1])
                output_map = pending_layer[2] if len(pending_layer) > 2 else {}
                needs_stage = any(isinstance(f, float) and not float(f).is_integer() for f in layer_frames)
                needs_stage = needs_stage or any(
                    output_map.get(_frame_key(f), f) != _frame_number(f) for f in layer_frames)
                batch_size = 1 if needs_stage else (concurrent or max(1, len(layer_frames)))
                for i in range(0, len(layer_frames), batch_size):
                    batch = layer_frames[i:i + batch_size]
                    if layer_name:
                        layer_added_tasks[layer_name] = layer_added_tasks.get(layer_name, 0) + 1
                    new_tasks.append({
                        'type': 'frame_task',
                        'task_id': ref_task['task_id'],
                        'file_name': ref_task['file_name'],
                        'file_path': ref_task['file_path'],
                        'maya_exe': ref_task['maya_exe'],
                        'layer_name': layer_name,
                        'frame': None,
                        'end_frame': None,
                        'by_frame': None,
                        'seq_frames': batch if not needs_stage else None,
                        'frame': batch[0] if needs_stage else None,
                        'end_frame': batch[0] if needs_stage else None,
                        'output_frame': output_map.get(_frame_key(batch[0]), batch[0]),
                        'stage_output': needs_stage,
                        'output_frames': [output_map.get(_frame_key(f), f) for f in batch],
                        'output_path': ref_task.get('output_path', ''),
                        'renderer': ref_task.get('renderer', ''),
                        'output_format': ref_task.get('output_format', 'png'),
                        'name_format': ref_task.get('name_format', ''),
                        'project_path': ref_task.get('project_path', ''),
                        'gpu_accel': ref_task.get('gpu_accel', False),
                        'gpu_device': ref_task.get('gpu_device', ''),
                        'thread_count': ref_task.get('thread_count', 0),
                        'plugins': ref_task.get('plugins', []),
                        'env_vars': ref_task.get('env_vars', {}),
                        'timeout': ref_task.get('timeout', 86400),
                        'preset_path': ref_task.get('preset_path', ''),
                        'skip_existing_frames': ref_task.get('skip_existing_frames', False),
                        # 剩余帧：优先帧已经渲过，强制跳过已存在帧，避免重复渲染
                        'force_skip_existing': True,
                        'clean_env': ref_task.get('clean_env', False),
                        'render_layer_mode': ref_task.get('render_layer_mode', ''),
                        'override_resolution': ref_task.get('override_resolution', False),
                        'resolution_width': ref_task.get('resolution_width', 1920),
                        'resolution_height': ref_task.get('resolution_height', 1080),
                        'override_format': ref_task.get('override_format', False),
                        'override_name': ref_task.get('override_name', False),
                        'concurrent_frames': concurrent,
                    })
            self.task_queue.extend(new_tasks)
            # 剩余帧也要计入总任务数，否则第一个批次完成就会被判成"全部完成"
            if task_id:
                self._layer_task_counts[task_id] = self._layer_task_counts.get(task_id, 0) + len(new_tasks)
                # 剩余帧计入对应层，并从"等待剩余帧"集合中移除该层
                layer_totals = self._layer_totals.setdefault(task_id, {})
                layer_done = self._layer_done.setdefault(task_id, {})
                for added_layer, added_count in layer_added_tasks.items():
                    layer_totals[added_layer] = layer_totals.get(added_layer, 0) + added_count
                    layer_done.setdefault(added_layer, layer_done.get(added_layer, 0))
                self._layer_pending.setdefault(task_id, set()).difference_update(layer_added_tasks.keys())
            self.main_window._log(
                f"任务 {task_id} 剩余 {len(remaining_frames)} 帧已拆为 {len(new_tasks)} 个间断帧批次 (并发={concurrent})",
                "INFO")
        self._dispatch_tasks()
        return True
    
    def assign_task_to_worker(self, worker_id: str, task_data: Dict[str, Any]) -> bool:
        """指定 Worker 分配任务"""
        with self.lock:
            if worker_id not in self.nodes:
                return False
            if self.nodes[worker_id].get('status') != '空闲':
                return False
            if self.nodes[worker_id].get('disabled', False):
                return False
            
            # 直接分配给指定 Worker，不进入队列
            self.nodes[worker_id]['status'] = '渲染中'
            self.nodes[worker_id]['current_task'] = task_data.get('task_id') or task_data.get('file_name', '')
            self.nodes[worker_id]['current_task_data'] = task_data
            self.nodes[worker_id]['current_priority'] = bool(task_data.get('priority'))
            self.nodes[worker_id]['frame_progress'] = {}
            
            # 尝试发送消息
            try:
                self._send_message(worker_id, {
                    'type': MessageType.TASK_ASSIGN,
                    'task': task_data
                })
                self.main_window._log(f"任务已指定分配到 {worker_id}: {task_data.get('file_name', '')}", "INFO")
                return True
            except Exception as e:
                # 发送失败，恢复状态
                self.nodes[worker_id]['status'] = '空闲'
                self.nodes[worker_id]['current_task'] = '-'
                self.main_window._log(f"任务分配到 {worker_id} 失败: {e}", "ERROR")
                return False
    
    def get_available_workers(self) -> Dict[str, Dict[str, Any]]:
        """获取空闲的 Worker 列表"""
        with self.lock:
            return {
                wid: info for wid, info in self.nodes.items()
                if info.get('status') == '空闲' and not info.get('disabled', False)
            }
    
    def set_worker_disabled(self, worker_id: str, disabled: bool):
        """设置 Worker 是否禁用（禁用后不再接收新任务）"""
        with self.lock:
            if worker_id in self.nodes:
                self.nodes[worker_id]['disabled'] = disabled
    
    def _accept_connections(self):
        """接受 Worker 连接"""
        while self.running and self._main_window_alive:
            try:
                self.server_socket.settimeout(1.0)
                try:
                    client_socket, addr = self.server_socket.accept()
                except socket.timeout:
                    continue
                
                ip = addr[0]
                # 生成唯一 worker_id，支持一机多 Worker
                with self.lock:
                    self._worker_counter += 1
                    worker_id = f"{ip}:{self._worker_counter}"
                
                self.main_window._log(f"Worker 连接: {worker_id}", "INFO")
                
                # 启动处理线程
                handler_thread = threading.Thread(
                    target=self._handle_worker,
                    args=(client_socket, worker_id, ip),
                    daemon=True
                )
                handler_thread.start()
                self._threads.append(handler_thread)
            except Exception as e:
                if self.running and self._main_window_alive:
                    self.main_window._log(f"接受连接错误: {e}", "ERROR")
    
    def _handle_worker(self, client_socket: socket.socket, worker_id: str, ip: str):
        """处理 Worker 通信"""
        with self.lock:
            self.nodes[worker_id] = {
                'socket': client_socket,
                'ip': ip,
                'status': '空闲',  # 连接后立即设为空闲状态
                'current_task': '-',
                'current_task_data': None,
                'current_priority': False,
                'completed': 0,
                'last_heartbeat': time.time(),
                'frame_progress': {}
            }
        
        try:
            client_socket.settimeout(5.0)
            buffer = ""
            
            while self.running and self._main_window_alive:
                try:
                    data = client_socket.recv(4096).decode('utf-8')
                    if not data:
                        break
                    
                    buffer += data
                    while '\n' in buffer:
                        line, buffer = buffer.split('\n', 1)
                        if not line.strip():
                            continue
                        try:
                            message = json.loads(line)
                        except Exception as e:
                            # 单行解析失败只丢这一行，不能因此断开连接（否则在途任务会丢）
                            self.main_window._log(
                                f"Worker {worker_id} 消息解析失败: {e} | 收到内容: {line[:120]!r}",
                                "WARNING")
                            continue
                        try:
                            self._process_message(worker_id, message)
                        except Exception as e:
                            # 单条消息处理失败同样不能踢掉 Worker
                            self.main_window._log(f"处理 Worker {worker_id} 消息失败: {e}", "ERROR")
                except socket.timeout:
                    continue
        except Exception as e:
            if self._main_window_alive:
                self.main_window._log(f"Worker {worker_id} 断开: {e}", "WARNING")
        finally:
            self._release_worker(worker_id)
            try:
                client_socket.close()
            except Exception:
                pass
    
    def _release_worker(self, worker_id: str, close_socket: bool = False, reason: str = "断开"):
        """移除节点；节点上还在渲染的任务放回队列，避免这一帧悄悄丢失"""
        requeued = None
        with self.lock:
            info = self.nodes.pop(worker_id, None)
            if info:
                client_socket = info.get('socket')
                task = info.get('current_task_data')
                if task and info.get('status') == '渲染中' and not self._stopped:
                    self.task_queue.insert(0, task)
                    requeued = task
                if close_socket and client_socket:
                    try:
                        client_socket.close()
                    except Exception:
                        pass
        if requeued:
            self.main_window._log(
                f"Worker {worker_id} {reason}，未完成的任务已放回队列: {requeued.get('file_name', '')}",
                "WARNING")
            self._dispatch_tasks()
    
    def _notify_task_status(self, task_id: str, status: str):
        """通过信号更新任务状态（网络线程不能直接改 Qt 控件）"""
        try:
            signals = getattr(self.main_window, 'signals', None)
            with self.lock:
                if task_id not in self._failed_task_ids and hasattr(signals, 'status_updated'):
                    signals.status_updated.emit(task_id, status)
        except Exception:
            pass

    def _notify_layer_completed(self, task_id: str, layer_name: str):
        """通过信号通知主界面：某个渲染层的全部帧任务已完成"""
        if not task_id or not layer_name:
            return
        try:
            signals = getattr(self.main_window, 'signals', None)
            if signals is not None and hasattr(signals, 'layer_status_updated'):
                # 与本地渲染 RenderStatus.COMPLETED 保持一致
                signals.layer_status_updated.emit(task_id, layer_name, '完成')
        except Exception:
            pass
    
    def _process_message(self, worker_id: str, message: Dict[str, Any]):
        """处理来自 Worker 的消息"""
        if not self._main_window_alive:
            return
        msg_type = message.get('type')
        
        if msg_type == MessageType.REGISTER:
            with self.lock:
                if worker_id in self.nodes:
                    self.nodes[worker_id]['status'] = '空闲'
            self._send_message(worker_id, {'type': MessageType.REGISTER_OK, 'message': '注册成功'})
            self.main_window._log(f"Worker {worker_id} 注册成功", "SUCCESS")
            # 注册成功后立即尝试分发任务（支持一机多 Worker 同时获取任务）
            self._dispatch_tasks()
        
        elif msg_type == MessageType.HEARTBEAT:
            with self.lock:
                if worker_id in self.nodes:
                    self.nodes[worker_id]['last_heartbeat'] = time.time()
        
        elif msg_type == MessageType.FRAME_PROGRESS:
            # 更新帧进度
            with self.lock:
                if worker_id in self.nodes:
                    self.nodes[worker_id]['frame_progress'] = {
                        'layer_name': message.get('layer_name', ''),
                        'current_frame': message.get('current_frame', 0),
                        'total_frames': message.get('total_frames', 0),
                    }
            # 向主窗口报告进度
            self.main_window._log(
                f"Worker {worker_id} 进度: {message.get('layer_name', '')} "
                f"帧 {message.get('current_frame', 0)}/{message.get('total_frames', 0)}",
                "INFO"
            )
            # 更新任务状态为渲染中
            task_id = message.get('task_id', '')
            if task_id:
                self._notify_task_status(task_id, '渲染中')
        
        elif msg_type == MessageType.FRAME_SKIPPED:
            # 帧已跳过（已存在）
            self.main_window._log(
                f"Worker {worker_id} 跳过已存在帧: {message.get('layer_name', '')} "
                f"帧 {message.get('frame_number', 0)}",
                "INFO"
            )
        
        elif msg_type == MessageType.TASK_COMPLETE:
            task_id = message.get('task_id', '')
            layer_name = message.get('layer_name', '')
            with self.lock:
                if worker_id in self.nodes:
                    if not layer_name:
                        current_task_data = self.nodes[worker_id].get('current_task_data') or {}
                        layer_name = current_task_data.get('layer_name', '')
                    self.nodes[worker_id]['status'] = '空闲'
                    self.nodes[worker_id]['current_task'] = '-'
                    self.nodes[worker_id]['current_task_data'] = None
                    self.nodes[worker_id]['current_priority'] = False
                    self.nodes[worker_id]['completed'] = self.nodes[worker_id].get('completed', 0) + 1
                    self.nodes[worker_id]['frame_progress'] = {}
            render_duration = message.get('render_duration', 0)
            self.main_window._log(f"Worker {worker_id} 完成任务: {task_id}", "SUCCESS")
            
            # 累积渲染耗时
            if task_id and render_duration > 0:
                self._task_render_durations[task_id] = self._task_render_durations.get(task_id, 0) + render_duration
            
            # 检查是否为优先帧完成
            completed_layers_now = []
            with self.lock:
                # 仅成功回执计数，不能根据队列为空判定阶段完成。
                if task_id:
                    self._layer_task_completed[task_id] = self._layer_task_completed.get(task_id, 0) + 1
                    if layer_name:
                        layer_totals = self._layer_totals.get(task_id, {})
                        layer_done = self._layer_done.setdefault(task_id, {})
                        layer_done[layer_name] = layer_done.get(layer_name, 0) + 1
                        layer_total = layer_totals.get(layer_name, 0)
                        layer_pending = self._layer_pending.get(task_id, set())
                        notified = self._layer_done_notified.setdefault(task_id, set())
                        if (layer_total > 0 and layer_done[layer_name] >= layer_total
                                and layer_name not in layer_pending
                                and layer_name not in notified):
                            notified.add(layer_name)
                            completed_layers_now.append(layer_name)
                
                # 检查是否该任务全部完成（所有层的任务都做完）
                total_tasks = self._layer_task_counts.get(task_id, 0)
                completed_tasks = self._layer_task_completed.get(task_id, 0)
                has_priority_frames = task_id in self._priority_completed_ids or task_id in self._priority_task_ids
                pending = self._pending_normal_frames.get(task_id)
                has_remaining_frames = bool(pending and pending[0])
                
                # 调试信息
                self.main_window._log(f"任务 {task_id} 进度: {completed_tasks}/{total_tasks}", "DEBUG")
                
                # 所有任务都完成时，标记任务完全完成
                all_tasks_completed = (total_tasks > 0 and completed_tasks >= total_tasks)
                
                if all_tasks_completed and task_id not in self._failed_task_ids:
                    if (has_remaining_frames and task_id in self._priority_task_ids
                            and task_id not in self._priority_completed_ids):
                        self._priority_completed_ids.add(task_id)
                        self.main_window._log(f"任务 {task_id} 优先帧全部完成！", "SUCCESS")
                        if hasattr(self.main_window, 'signals') and hasattr(self.main_window.signals, 'dist_priority_completed'):
                            self.main_window.signals.dist_priority_completed.emit(task_id)
                    self.main_window._log(f"任务 {task_id} 当前阶段已完成", "SUCCESS")
                    # 获取累积的渲染耗时
                    total_duration = self._task_render_durations.get(task_id, 0)
                    ready = (task_id in self._priority_completed_ids and not has_remaining_frames) \
                        if has_priority_frames else True
                    # 同一个任务只发一次，避免重复写历史
                    if ready and task_id not in self._fully_completed_ids:
                        self._fully_completed_ids.add(task_id)
                        if hasattr(self.main_window, 'signals') and hasattr(self.main_window.signals, 'dist_task_fully_completed'):
                            self.main_window.signals.dist_task_fully_completed.emit(task_id, total_duration)
            
            # 某一层的所有帧任务都已完成：通知主界面打勾并持久化记录
            for done_layer in completed_layers_now:
                self._notify_layer_completed(task_id, done_layer)
            
            self._dispatch_tasks()
            self._check_all_tasks_done()
        
        elif msg_type == MessageType.TASK_FAILED:
            task_id = message.get('task_id', '')
            with self.lock:
                if task_id:
                    self._failed_task_ids.add(task_id)
                    self._pending_normal_frames.pop(task_id, None)
                    self._priority_task_ids.discard(task_id)
                    self._priority_completed_ids.discard(task_id)
                if worker_id in self.nodes:
                    self.nodes[worker_id]['status'] = '空闲'
                    self.nodes[worker_id]['current_task'] = '-'
                    self.nodes[worker_id]['current_task_data'] = None
                    self.nodes[worker_id]['current_priority'] = False
                    self.nodes[worker_id]['frame_progress'] = {}
            error_message = message.get('error') or f"Worker {worker_id} 任务失败"
            self.main_window._log(f"Worker {worker_id} 任务失败: {task_id}", "ERROR")
            if task_id and hasattr(self.main_window, 'signals') and hasattr(self.main_window.signals, 'dist_task_failed'):
                self.main_window.signals.dist_task_failed.emit(task_id, error_message)
            self._dispatch_tasks()
            self._check_all_tasks_done()
        
        elif msg_type == MessageType.UNREGISTER:
            # 注销时如果还有任务在渲，同样要放回队列
            self._release_worker(worker_id)
            self.main_window._log(f"Worker {worker_id} 已注销", "INFO")
    
    def _send_message(self, worker_id: str, message: Dict[str, Any]):
        """发送消息到指定 Worker"""
        with self.lock:
            if worker_id not in self.nodes:
                raise ConnectionError(f"Worker {worker_id} 不存在")
            client_socket = self.nodes[worker_id].get('socket')
        
        if not client_socket:
            raise ConnectionError(f"Worker {worker_id} 没有有效的连接")
        
        data = (json.dumps(message) + '\n').encode('utf-8')
        try:
            # 同一连接的并发发送必须串行，否则 JSON 行会交错，对端解析失败就断连了
            with self._send_lock:
                client_socket.sendall(data)
        except Exception as e:
            self.main_window._log(f"发送消息到 {worker_id} 失败: {e}", "ERROR")
            raise
    
    def _dispatch_tasks(self):
        """分发任务到空闲 Worker（支持一机多 Worker 同时接收任务）"""
        dispatch_list = []
        with self.lock:
            if not self.task_queue:
                return
            if self._paused:
                # 暂停期间不再派新任务，否则新任务会在 Worker 端被重置成"未暂停"直接开渲
                return
            
            # 显示任务队列信息
            self.main_window._log(f"任务队列待分发: {len(self.task_queue)} 个任务", "INFO")
            
            # 获取所有空闲 Worker
            idle_workers = [worker_id for worker_id, info in self.nodes.items()
                            if info.get('status') == '空闲' and not info.get('disabled', False)]
            self.main_window._log(f"空闲 Worker: {len(idle_workers)} 个 ({idle_workers})", "INFO")
            
            for worker_id, info in list(self.nodes.items()):
                if info.get('status') != '空闲' or info.get('disabled', False):
                    continue
                if not self.task_queue:
                    break
                task = self.task_queue.pop(0)
                info['status'] = '渲染中'
                info['current_task'] = task.get('task_id') or task.get('file_name', '')
                info['current_task_data'] = task
                info['current_priority'] = bool(task.get('priority'))
                info['frame_progress'] = {}
                dispatch_list.append((worker_id, task))
        
        # 在锁外发送消息，避免阻塞其他操作
        for worker_id, task in dispatch_list:
            try:
                self._send_message(worker_id, {
                    'type': MessageType.TASK_ASSIGN,
                    'task': task
                })
                # 显示详细的任务信息
                layer_name = task.get('layer_name', '')
                frame = task.get('frame')
                end_frame = task.get('end_frame')
                seq_frames = task.get('seq_frames')
                if seq_frames:
                    frame_info = f"帧 {seq_frames}"
                elif frame is not None and end_frame is not None and frame != end_frame:
                    frame_info = f"帧 {frame}-{end_frame}"
                elif frame is not None:
                    frame_info = f"帧 {frame}"
                else:
                    frame_info = "无帧"
                self.main_window._log(f"任务已分发到 {worker_id}: {task.get('file_name', '')} {layer_name} {frame_info}", "INFO")
                # 更新任务状态为渲染中
                task_id = task.get('task_id', '')
                if task_id:
                    self._notify_task_status(task_id, '渲染中')
            except Exception as e:
                # 发送失败，恢复 Worker 状态
                with self.lock:
                    if worker_id in self.nodes:
                        self.nodes[worker_id]['status'] = '空闲'
                        self.nodes[worker_id]['current_task'] = '-'
                        self.nodes[worker_id]['current_task_data'] = None
                        self.nodes[worker_id]['current_priority'] = False
                    # 将任务放回队列
                    self.task_queue.insert(0, task)
                self.main_window._log(f"任务分发到 {worker_id} 失败: {e}", "ERROR")
    
    def _check_all_tasks_done(self):
        """检查是否所有任务已完成（队列空且所有Worker空闲）"""
        with self.lock:
            if self._stopped:
                return
            if self.task_queue:
                return
            if not self.nodes:
                return
            all_idle = all(info.get('status') == '空闲' for info in self.nodes.values())
            if all_idle:
                if getattr(self, '_all_done_called', False):
                    return
                self._all_done_called = True
                if self._failed_task_ids:
                    self.main_window._log(f"分布式队列已结束，失败任务：{sorted(self._failed_task_ids)}", "ERROR")
                else:
                    self.main_window._log("分布式渲染当前阶段已完成", "SUCCESS")
                if hasattr(self.main_window, 'signals') and hasattr(self.main_window.signals, 'dist_all_tasks_done'):
                    self.main_window.signals.dist_all_tasks_done.emit()

    def pause_all_tasks(self):
        """暂停所有 Worker 的当前任务"""
        with self.lock:
            self._paused = True
            for worker_id, info in self.nodes.items():
                if info.get('status') == '渲染中':
                    try:
                        self._send_message(worker_id, {'type': MessageType.TASK_PAUSE})
                        self.main_window._log(f"已发送暂停指令到 {worker_id}", "INFO")
                    except Exception as e:
                        self.main_window._log(f"发送暂停指令到 {worker_id} 失败: {e}", "ERROR")
    
    def resume_all_tasks(self):
        """恢复所有 Worker 的当前任务"""
        with self.lock:
            self._paused = False
            for worker_id, info in self.nodes.items():
                if info.get('status') == '渲染中':
                    try:
                        self._send_message(worker_id, {'type': MessageType.TASK_RESUME})
                        self.main_window._log(f"已发送恢复指令到 {worker_id}", "INFO")
                    except Exception as e:
                        self.main_window._log(f"发送恢复指令到 {worker_id} 失败: {e}", "ERROR")
        # 暂停期间攒下的任务现在可以派了
        self._dispatch_tasks()
    
    def stop_all_tasks(self):
        """停止所有 Worker 的当前任务"""
        with self.lock:
            self._all_done_called = False
            self._stopped = True
            self._paused = False
            
            # 记录正在渲染的任务，用于更新状态
            rendering_tasks = set()
            for worker_id, info in self.nodes.items():
                if info.get('status') == '渲染中':
                    current_task = info.get('current_task', '')
                    if current_task:
                        rendering_tasks.add(current_task)
            
            self.task_queue.clear()
            self._pending_normal_frames.clear()
            self._failed_task_ids.clear()
            self._priority_task_ids.clear()
            self._priority_completed_ids.clear()
            self._fully_completed_ids.clear()
            self._layer_task_counts.clear()
            self._layer_task_completed.clear()
            self._layer_totals.clear()
            self._layer_done.clear()
            self._layer_pending.clear()
            self._layer_done_notified.clear()
            self._task_render_durations.clear()
            
            for worker_id, info in self.nodes.items():
                if info.get('status') == '渲染中':
                    try:
                        self._send_message(worker_id, {'type': MessageType.TASK_STOP})
                        info['status'] = '空闲'
                        info['current_task'] = '-'
                        info['current_task_data'] = None
                        info['current_priority'] = False
                        info['frame_progress'] = {}
                        self.main_window._log(f"已发送停止指令到 {worker_id}", "WARNING")
                    except Exception as e:
                        self.main_window._log(f"发送停止指令到 {worker_id} 失败: {e}", "ERROR")
        
        # 更新正在渲染的任务状态为等待中
        for task_id in rendering_tasks:
            if hasattr(self.main_window, 'signals') and hasattr(self.main_window.signals, 'dist_task_stopped'):
                # 通过信号通知主窗口更新状态为等待中
                self.main_window.signals.dist_task_stopped.emit(task_id)
    
    def _check_heartbeats(self):
        """心跳检测"""
        while self.running and self._main_window_alive:
            time.sleep(10)
            current_time = time.time()
            
            timeout_workers = []
            with self.lock:
                for worker_id, info in list(self.nodes.items()):
                    if current_time - info.get('last_heartbeat', 0) > 30:
                        timeout_workers.append(worker_id)
            
            # 在锁外移除节点并回队任务，避免发送消息时长时间占着锁
            for worker_id in timeout_workers:
                self.main_window._log(f"Worker {worker_id} 心跳超时，已断开", "WARNING")
                self._release_worker(worker_id, close_socket=True, reason="心跳超时")


# ==================== Worker 客户端 ====================

class _TaskRunState:
    """单个任务的暂停/停止状态。
    
    每个任务线程各持有一份，避免"停止后立刻派新任务"时新旧任务共用一组标志，
    导致旧渲染进程没被杀掉、新任务又被重置成未暂停。
    """
    
    def __init__(self):
        self._task_paused = False
        self._task_stopped = False
        self._task_event = threading.Event()
        self._task_event.set()


class DistWorker:
    """分布式渲染工作节点"""
    
    def __init__(self, master_addr: str, master_port: int, main_window):
        self.master_addr = master_addr
        self.master_port = master_port
        self.main_window = main_window
        self.socket = None
        self.running = False
        self._main_window_alive = True
        self._threads = []
        self.current_task = None
        # 以下三个是旧版兼容路径用的实例级标志；帧任务用 _TaskRunState
        self._task_paused = False
        self._task_stopped = False
        self._task_event = threading.Event()
        self._task_event.set()
        self._send_lock = threading.Lock()  # 心跳/进度/结果并发发送要串行
        self._run_lock = threading.Lock()
        self._active_runs = []  # 正在执行的任务状态（可能同时有多个任务线程）
        self._temp_counter = 0  # 临时日志文件名计数
        self._maya_path_map = {}  # {version: render_exe_path}
        self._scan_local_maya()
    
    def _safe_log(self, msg: str, level: str = "INFO"):
        """安全记录日志（主窗口已销毁时跳过）"""
        if self._main_window_alive and self.main_window:
            try:
                self.main_window._log(msg, level)
            except Exception:
                pass
    
    def _scan_local_maya(self):
        """扫描本机 Maya 安装路径"""
        try:
            program_files = os.environ.get("ProgramFiles", "C:\\Program Files")
            program_files_x86 = os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")
            
            autodesk_paths = [
                os.path.join(program_files, "Autodesk"),
                os.path.join(program_files_x86, "Autodesk"),
                r"A:\Program Files\Autodesk",
                r"A:\Program Files (x86)\Autodesk",
                r"D:\Program Files\Autodesk",
                r"E:\Program Files\Autodesk",
            ]
            
            for autodesk_path in autodesk_paths:
                if os.path.exists(autodesk_path):
                    try:
                        for folder in os.listdir(autodesk_path):
                            if folder.startswith("Maya") and not folder.startswith("MayaCreative"):
                                match = re.search(r'Maya(\d{4})', folder)
                                if match:
                                    version = match.group(1)
                                    render_exe = os.path.join(autodesk_path, folder, "bin", "Render.exe")
                                    if os.path.exists(render_exe):
                                        self._maya_path_map[version] = render_exe
                    except Exception:
                        pass

        except Exception as e:
            self.main_window._log(f"扫描 Maya 路径失败: {e}", "WARNING")
    
    def _resolve_maya_exe(self, master_maya_exe: str) -> str:
        """根据 Master 发送的 Maya 路径，解析为本机对应的路径"""
        if not master_maya_exe:
            return ""
        
        # 提取版本号（如 Maya2020 -> 2020）
        match = re.search(r'Maya(\d{4})', master_maya_exe)
        if match:
            version = match.group(1)
            if version in self._maya_path_map:
                local_path = self._maya_path_map[version]
                self.main_window._log(f"Maya 路径映射: {master_maya_exe} -> {local_path}", "INFO")
                return local_path
        
        # 如果 Master 路径在本机也存在，直接使用
        if os.path.exists(master_maya_exe):
            return master_maya_exe
        
        # 找不到对应路径，返回第一个可用的 Maya
        if self._maya_path_map:
            first_path = list(self._maya_path_map.values())[0]
            self.main_window._log(f"使用本机默认 Maya: {first_path}", "WARNING")
            return first_path
        
        self.main_window._log(f"错误: 本机未找到 Maya 渲染器", "ERROR")
        return ""
    
    def start(self):
        """启动 Worker 并连接 Master"""
        self.running = True
        
        # 全局设置 Qt 平台为 offscreen，避免 AdSSO 等子进程弹窗
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.connect((self.master_addr, self.master_port))
        self.socket.settimeout(5.0)
        
        # 发送注册消息
        self._send_message({'type': MessageType.REGISTER})
        
        # 启动心跳线程
        heartbeat_thread = threading.Thread(target=self._send_heartbeats, daemon=True)
        heartbeat_thread.start()
        self._threads.append(heartbeat_thread)
        
        # 启动接收消息线程
        recv_thread = threading.Thread(target=self._receive_messages, daemon=True)
        recv_thread.start()
        self._threads.append(recv_thread)
    
    def stop(self):
        """停止 Worker"""
        self.running = False
        self._task_stopped = True
        with self._run_lock:
            active_runs = list(self._active_runs)
        for run in active_runs:
            run._task_stopped = True
            run._task_event.set()
        current_process = getattr(self, '_current_process', None)
        if current_process and current_process.poll() is None:
            try:
                current_process.kill()
                current_process.wait(timeout=5)
            except Exception:
                pass
        self._main_window_alive = False
        try:
            self._send_message({'type': MessageType.UNREGISTER})
        except Exception:
            pass
        if self.socket:
            try:
                self.socket.close()
            except Exception:
                pass
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=1.0)
    
    def _send_message(self, message: Dict[str, Any]) -> bool:
        """发送消息到 Master，返回是否发送成功"""
        if not self.socket:
            return False
        data = (json.dumps(message) + '\n').encode('utf-8')
        try:
            # 心跳线程和任务线程会并发发送，不串行的话 JSON 行可能交错
            with self._send_lock:
                self.socket.sendall(data)
            return True
        except Exception:
            return False
    
    def _send_heartbeats(self):
        """定时发送心跳"""
        while self.running and self._main_window_alive:
            time.sleep(5)
            try:
                if not self._send_message({'type': MessageType.HEARTBEAT}):
                    break
            except Exception:
                break
    
    def _receive_messages(self):
        """接收来自 Master 的消息"""
        buffer = ""
        while self.running and self._main_window_alive:
            try:
                data = self.socket.recv(4096).decode('utf-8')
                if not data:
                    break
                
                buffer += data
                while '\n' in buffer:
                    line, buffer = buffer.split('\n', 1)
                    if not line.strip():
                        continue
                    try:
                        message = json.loads(line)
                    except Exception as e:
                        # 单行解析失败只丢这一行，不能因此断开与 Master 的连接
                        # 带上原始内容，方便判断是不是连到了协议不一致的旧 Master
                        self._safe_log(
                            f"Worker 消息解析失败: {e} | 收到内容: {line[:120]!r} "
                            f"(Master {self.master_addr}:{self.master_port})",
                            "WARNING")
                        continue
                    try:
                        self._process_message(message)
                    except Exception as e:
                        self._safe_log(f"Worker 处理消息失败: {e}", "ERROR")
            except socket.timeout:
                continue
            except Exception as e:
                if self.running and self._main_window_alive:
                    self.main_window._log(f"Worker 接收消息错误: {e}", "ERROR")
                break
    
    def _process_message(self, message: Dict[str, Any]):
        """处理来自 Master 的消息"""
        if not self._main_window_alive:
            return
        msg_type = message.get('type')
        
        self._safe_log(f"Worker 收到消息: {msg_type}", "DEBUG")
        
        if msg_type == MessageType.REGISTER_OK:
            self._safe_log("Worker 注册成功", "SUCCESS")
        
        elif msg_type == MessageType.TASK_ASSIGN:
            task = message.get('task', {})
            task_type = task.get('type', 'unknown')
            self._safe_log(f"收到任务分配: type={task_type}, task_id={task.get('task_id', '')}", "INFO")
            # 在独立线程中执行任务，避免阻塞消息接收
            task_thread = threading.Thread(
                target=self._execute_task,
                args=(task,),
                daemon=True
            )
            task_thread.start()
            self._threads.append(task_thread)
        
        elif msg_type == MessageType.TASK_PAUSE:
            self._set_run_state(paused=True)
            self._safe_log("收到暂停指令，任务已暂停", "WARNING")
        
        elif msg_type == MessageType.TASK_RESUME:
            self._set_run_state(paused=False)
            self._safe_log("收到恢复指令，任务已恢复", "INFO")
        
        elif msg_type == MessageType.TASK_STOP:
            self._set_run_state(stopped=True)
            self._safe_log("收到停止指令，任务已停止", "WARNING")
        
        elif msg_type == MessageType.SHUTDOWN:
            self._safe_log("收到关闭指令", "INFO")
            self.stop()
    
    def _set_run_state(self, paused: bool = None, stopped: bool = None):
        """把暂停/停止指令同步给所有在跑的任务（旧版兼容路径用实例级标志）"""
        with self._run_lock:
            active_runs = list(self._active_runs)
        if paused is not None:
            self._task_paused = paused
            if paused:
                self._task_event.clear()
            else:
                self._task_event.set()
            for run in active_runs:
                run._task_paused = paused
                if paused:
                    run._task_event.clear()
                else:
                    run._task_event.set()
        if stopped is not None:
            self._task_stopped = stopped
            self._task_event.set()
            for run in active_runs:
                run._task_stopped = stopped
                run._task_event.set()
    
    def _execute_task(self, task: Dict[str, Any]):
        """执行渲染任务（支持帧级别任务分配）"""
        if not self._main_window_alive:
            return
        
        task_type = task.get('type', '')
        
        # 处理帧级别任务（新版）：每个任务用独立的状态，避免和新旧任务互相干扰
        if task_type == 'frame_task':
            run = _TaskRunState()
            with self._run_lock:
                self._active_runs.append(run)
            try:
                self._execute_frame_task(task, run)
            finally:
                with self._run_lock:
                    if run in self._active_runs:
                        self._active_runs.remove(run)
            return
        
        # 处理层级别任务（旧版兼容）
        self._task_paused = False
        self._task_stopped = False
        self._task_event.set()
        if task_type == 'layer_task':
            self._execute_layer_task(task)
            return
    
    def _execute_frame_task(self, task: Dict[str, Any], run: '_TaskRunState'):
        """执行帧渲染任务（支持单帧、帧范围批次、间断帧和无帧模式）"""
        task_id = task.get('task_id', '')
        layer_name = task.get('layer_name', '')
        try:
            file_path = task.get('file_path', '')
            file_name = task.get('file_name', '')
            frame = task.get('frame')
            end_frame = task.get('end_frame')
            by_frame = task.get('by_frame')
            output_path = task.get('output_path', '')
            renderer = task.get('renderer', '')
            validate_layer_frames(task)
            seq_frames = [_frame_number(f) for f in task.get('seq_frames') or []]

            # 判断是否为无帧模式（无 frame/end_frame/by_frame，且无 seq_frames）
            no_frames = (frame is None and end_frame is None and by_frame is None and not seq_frames)
            if not no_frames and not seq_frames:
                frame = _frame_number(frame) if frame is not None else 1
                end_frame = _frame_number(end_frame) if end_frame is not None else frame
                by_frame = _frame_number(by_frame) if by_frame is not None else 1
            
            # 解析 Maya 路径为本机路径
            maya_exe = self._resolve_maya_exe(task.get('maya_exe', ''))
            if not maya_exe:
                # 必须通知 Master，否则 Master 那边节点会一直卡在"渲染中"
                error = "本机未找到可用的 Maya 渲染器"
                self.main_window._log(f"错误: {error}", "ERROR")
                self._send_message({
                    'type': MessageType.TASK_FAILED,
                    'task_id': task_id,
                    'layer_name': layer_name,
                    'error': error,
                })
                return
            
            # 把任务拆成若干渲染单元（一个单元 = 一个 Render.exe 进程）
            if no_frames:
                desc = f"文件 {file_name}" if not layer_name else f"层 {layer_name}"
                units = [dict(frame=None, end_frame=None, by_frame=None, seq_frames=None)]
            elif seq_frames:
                desc = f"帧 {seq_frames}"
                if _renderer_short_name(renderer) == 'arnold':
                    # Arnold 支持 -seq，一个进程渲完所有间断帧
                    units = [dict(frame=None, end_frame=None, by_frame=None, seq_frames=list(seq_frames))]
                else:
                    # 其他渲染器不支持间断帧：按连续区间逐段渲染，只渲指定帧
                    units = [dict(frame=start, end_frame=end, by_frame=1, seq_frames=None)
                             for start, end in _contiguous_runs(seq_frames)]
            else:
                desc = f"帧 {frame}" if frame == end_frame else f"帧 {frame}-{end_frame}"
                units = [dict(frame=frame, end_frame=end_frame, by_frame=by_frame, seq_frames=None)]
            
            total_duration = 0
            failure = None
            for unit in units:
                # 检查是否收到停止指令
                if run._task_stopped:
                    self.main_window._log(f"任务 {task_id} 已停止", "WARNING")
                    return
                
                # 等待暂停恢复
                while run._task_paused and not run._task_stopped:
                    run._task_event.wait(timeout=1.0)
                if run._task_stopped:
                    return
                
                ok, duration, error = self._render_single_frame(
                    task, task_id, file_path, maya_exe, layer_name, output_path,
                    unit['frame'], unit['end_frame'], unit['by_frame'],
                    seq_frames=unit['seq_frames'], run=run,
                )
                total_duration += duration or 0
                if not ok:
                    failure = error or f"{desc} 渲染失败"
                    break
            
            # 再次检查任务是否已停止（防止竞态条件）
            if run._task_stopped:
                self.main_window._log(f"任务 {task_id} 已停止，跳过状态消息发送", "WARNING")
                return
            
            if failure is None:
                self.main_window._log(f"{desc} 渲染完成", "SUCCESS")
                self._send_message({
                    'type': MessageType.TASK_COMPLETE,
                    'task_id': task_id,
                    'layer_name': layer_name,
                    'frame': frame,
                    'end_frame': end_frame,
                    'render_duration': total_duration,
                })
            else:
                self.main_window._log(f"{desc} 渲染失败: {failure}", "ERROR")
                self._send_message({
                    'type': MessageType.TASK_FAILED,
                    'task_id': task_id,
                    'layer_name': layer_name,
                    'frame': frame,
                    'error': failure,
                })
        except Exception as e:
            import traceback
            self.main_window._log(f"_execute_frame_task 异常: {e}", "ERROR")
            self.main_window._log(f"异常详情: {traceback.format_exc()}", "ERROR")
            # 异常同样要通知 Master
            if not run._task_stopped:
                self._send_message({
                    'type': MessageType.TASK_FAILED,
                    'task_id': task_id,
                    'layer_name': layer_name,
                    'error': str(e),
                })
    
    def _execute_layer_task(self, task: Dict[str, Any]):
        """执行层级别渲染任务（旧版兼容）"""
        task_id = task.get('task_id', '')
        file_path = task.get('file_path', '')
        file_name = task.get('file_name', '')
        layer_name = task.get('layer_name', '')
        output_path = task.get('output_path', '')
        maya_exe = task.get('maya_exe', '')
        renderer = task.get('renderer', '')
        output_format = task.get('output_format', 'png')
        name_format = task.get('name_format', '')
        project_path = task.get('project_path', '')
        gpu_accel = task.get('gpu_accel', False)
        gpu_device = task.get('gpu_device', '')
        thread_count = task.get('thread_count', 0)
        plugins = task.get('plugins', [])
        env_vars = task.get('env_vars', {})
        preset_path = task.get('preset_path', '')
        
        self.main_window._log(f"任务环境变量: {json.dumps(env_vars if isinstance(env_vars, list) else list(env_vars.keys()) if isinstance(env_vars, dict) else '')}", "DEBUG")
        
        # 解析 Maya 路径为本机路径
        maya_exe = self._resolve_maya_exe(maya_exe)
        if not maya_exe:
            self.main_window._log(f"错误: 无法找到 Maya 渲染器，跳过层 {layer_name}", "ERROR")
            return
        
        self.main_window._log(f"开始渲染层: {layer_name}" if layer_name else f"开始渲染任务: {task_id}（使用场景默认设置）", "INFO")
        
        # 检查是否收到停止指令
        if self._task_stopped:
            self.main_window._log(f"任务 {task_id} 已停止", "WARNING")
            return
        
        # 等待暂停恢复
        while self._task_paused and not self._task_stopped:
            self._task_event.wait(timeout=1.0)
        if self._task_stopped:
            return
        
        clean_env = task.get('clean_env', False)
        cmd, env_dict = self._build_render_command(
            maya_exe, file_path, layer_name, output_path,
            renderer, output_format, name_format, project_path,
            gpu_accel, gpu_device, thread_count, plugins, env_vars,
            preset_path, clean_env, task.get('render_layer_mode', '')
        )
        
        if cmd:
            self.main_window._log(f"渲染层 {layer_name}: {cmd}" if layer_name else f"默认渲染: {cmd}", "INFO")
            
            # 直接使用构建好的环境变量，不继承 os.environ（避免 PyQt5 污染）
            run_env = env_dict
            
            # 调试：显示所有自定义环境变量
            env_debug_full = {k: v for k, v in env_dict.items() if k != 'MAYA_SKIP_USER_SETUP'}
            self.main_window._log(f"渲染环境变量: {json.dumps(env_debug_full, indent=2, ensure_ascii=False)}", "DEBUG")
            
            # 使用 Popen 启动进程，支持暂停/停止中断
            try:
                process = subprocess.Popen(
                    cmd,
                    shell=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=run_env,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )
                
                # 记录实际渲染开始时间（进程启动后）
                actual_start_time = time.time()
                
                # 轮询进程状态，检查暂停/停止信号
                timeout_seconds = task.get('timeout', 86400)
                start_time = time.time()
                
                while process.poll() is None:
                    # 检查是否收到停止指令
                    if self._task_stopped:
                        self.main_window._log(f"任务 {task_id} 已停止，终止渲染进程", "WARNING")
                        process.kill()
                        process.wait()
                        return
                    
                    # 等待暂停恢复
                    while self._task_paused and not self._task_stopped:
                        self._task_event.wait(timeout=0.5)
                    if self._task_stopped:
                        process.kill()
                        process.wait()
                        return
                    
                    # 检查超时（仅在超时配置有效时启用）
                    if timeout_seconds > 0 and time.time() - start_time > timeout_seconds:
                        self.main_window._log(f"层 {layer_name} 渲染超时" if layer_name else f"任务 {task_id} 渲染超时", "ERROR")
                        process.kill()
                        process.wait()
                        return
                    
                    time.sleep(0.5)
                
                stdout, stderr = process.communicate()
                result_returncode = process.returncode
                
            except Exception as e:
                self.main_window._log(f"渲染进程启动失败: {e}", "ERROR")
                return
            
            if self._task_stopped:
                return
            
            if result_returncode != 0:
                self.main_window._log(f"层 {layer_name} 渲染失败" if layer_name else f"任务 {task_id} 渲染失败", "ERROR")
                self._send_message({
                    'type': MessageType.TASK_FAILED,
                    'task_id': task_id,
                    'layer': layer_name,
                    'error': stderr
                })
                return
            
            self.main_window._log(f"层 {layer_name} 渲染完成", "SUCCESS")
            # 计算实际渲染耗时
            actual_duration = int(time.time() - actual_start_time)
            return True, actual_duration
    
    def _execute_file_task(self, task: Dict[str, Any]):
        """执行完整文件渲染任务（最旧版兼容）"""
        # 重置暂停/停止状态
        self._task_paused = False
        self._task_stopped = False
        self._task_event.set()
        
        task_id = task.get('task_id', '')
        file_path = task.get('file_path', '')
        file_name = task.get('file_name', '')
        maya_exe = task.get('maya_exe', '')
        output_path = task.get('output_path', '')
        skip_existing = task.get('skip_existing_frames', False)
        concurrent_frames = task.get('concurrent_frames', 1)
        
        # 优先使用 layer_frame_data（包含每层的帧范围）
        layer_frame_data = task.get('layer_frame_data', [])
        layers = [info.get('layer_name', '') for info in layer_frame_data] if layer_frame_data else []
        task_layers = task.get('layers', [])
        
        if layer_frame_data:
            self.main_window._log(f"开始渲染任务 {task_id}，共 {len(layers)} 个渲染层", "INFO")
        elif task_layers:
            self.main_window._log(f"开始渲染任务 {task_id}，共 {len(task_layers)} 个渲染层（无帧范围）", "INFO")
        else:
            self.main_window._log(f"开始渲染任务 {task_id}（使用场景默认设置）", "INFO")
        if skip_existing:
            self.main_window._log("已启用跳过已存在帧功能", "INFO")
        if concurrent_frames > 1:
            self.main_window._log(f"一机多帧模式: 并发渲染 {concurrent_frames} 帧", "INFO")
        
        try:
            if layer_frame_data:
                # 使用帧范围数据渲染
                for frame_info in layer_frame_data:
                    layer_name = frame_info.get('layer_name', '')
                    start_frame = frame_info.get('start_frame', 1)
                    end_frame = frame_info.get('end_frame', 100)
                    by_frame = frame_info.get('by_frame', 1)
                    
                    # 计算总帧数
                    total_frames = int((end_frame - start_frame) / by_frame) + 1 if by_frame > 0 else 0
                    
                    self.main_window._log(
                        f"渲染层 {layer_name}: 帧 {start_frame}-{end_frame}, 步长 {by_frame}, 共 {total_frames} 帧",
                        "INFO"
                    )
                    
                    # 收集所有需要渲染的帧
                    frames_to_render = []
                    frame_index_map = {}  # 帧号 -> 进度序号
                    
                    current_frame_num = 0
                    for frame in range(int(start_frame), int(end_frame) + 1, int(by_frame)):
                        current_frame_num += 1
                        frame_index_map[frame] = current_frame_num
                        
                        # 检查帧是否已存在
                        if skip_existing and _is_frame_rendered(output_path, file_name, layer_name, frame):
                            self.main_window._log(f"跳过已存在帧: {layer_name} 帧 {frame}", "INFO")
                            self._send_message({
                                'type': MessageType.FRAME_SKIPPED,
                                'task_id': task_id,
                                'layer_name': layer_name,
                                'frame_number': frame,
                            })
                            # 报告进度（跳过的帧也算进度）
                            self._send_message({
                                'type': MessageType.FRAME_PROGRESS,
                                'task_id': task_id,
                                'layer_name': layer_name,
                                'current_frame': current_frame_num,
                                'total_frames': total_frames,
                                'frame_number': frame,
                            })
                        else:
                            frames_to_render.append((frame, current_frame_num))
                    
                    # 根据并发模式渲染
                    if concurrent_frames <= 1:
                        # 逐帧渲染模式
                        for frame, frame_num in frames_to_render:
                            # 检查是否收到停止指令
                            if self._task_stopped:
                                self.main_window._log(f"任务 {task_id} 已停止", "WARNING")
                                return
                            
                            # 等待暂停恢复
                            while self._task_paused and not self._task_stopped:
                                self._task_event.wait(timeout=1.0)
                            if self._task_stopped:
                                return
                            
                            success, _, _ = self._render_single_frame(
                                task, task_id, file_path, maya_exe, layer_name, output_path, frame
                            )
                            if not success:
                                return
                            
                            self._send_message({
                                'type': MessageType.FRAME_PROGRESS,
                                'task_id': task_id,
                                'layer_name': layer_name,
                                'current_frame': frame_num,
                                'total_frames': total_frames,
                                'frame_number': frame,
                            })
                    else:
                        # 一机多帧并发渲染模式
                        self._render_frames_concurrent(
                            task, task_id, file_path, maya_exe, layer_name, output_path,
                            frames_to_render, total_frames, concurrent_frames
                        )
            else:
                # 兼容旧版本：使用 layers 列表（没有帧范围）
                layers = task.get('layers', [])
                renderer = task.get('renderer', '')
                output_format = task.get('output_format', 'png')
                name_format = task.get('name_format', '')
                project_path = task.get('project_path', '')
                gpu_accel = task.get('gpu_accel', False)
                gpu_device = task.get('gpu_device', '')
                thread_count = task.get('thread_count', 0)
                plugins = task.get('plugins', [])
                env_vars = task.get('env_vars', {})
                
                if layers:
                    for layer in layers:
                        if self._task_stopped:
                            self.main_window._log(f"任务 {task_id} 已停止", "WARNING")
                            return
                        while self._task_paused and not self._task_stopped:
                            self._task_event.wait(timeout=1.0)
                        if self._task_stopped:
                            return
                        
                        clean_env = task.get('clean_env', False)
                        cmd, env_dict = self._build_render_command(
                            maya_exe, file_path, layer, output_path,
                            renderer, output_format, name_format, project_path,
                            gpu_accel, gpu_device, thread_count, plugins, env_vars,
                            '', clean_env, task.get('render_layer_mode', '')
                        )
                        if cmd:
                            self.main_window._log(f"渲染层 {layer}: {cmd}", "INFO")
                            # 直接使用构建好的环境变量，不继承 os.environ（避免 PyQt5 污染）
                            run_env = env_dict
                            try:
                                process = subprocess.Popen(
                                    cmd,
                                    shell=True,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE,
                                    text=True,
                                    env=run_env,
                                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                                )
                                timeout_seconds = task.get('timeout', 86400)
                                start_time = time.time()
                                while process.poll() is None:
                                    if self._task_stopped:
                                        self.main_window._log(f"任务 {task_id} 已停止，终止渲染进程", "WARNING")
                                        process.kill()
                                        process.wait()
                                        return
                                    while self._task_paused and not self._task_stopped:
                                        self._task_event.wait(timeout=0.5)
                                    if self._task_stopped:
                                        process.kill()
                                        process.wait()
                                        return
                                    if timeout_seconds > 0 and time.time() - start_time > timeout_seconds:
                                        self.main_window._log(f"层 {layer} 渲染超时", "ERROR")
                                        process.kill()
                                        process.wait()
                                        return
                                    time.sleep(0.5)
                                stdout, stderr = process.communicate()
                                result_returncode = process.returncode
                            except Exception as e:
                                self.main_window._log(f"渲染进程启动失败: {e}", "ERROR")
                                return
                            if result_returncode != 0:
                                self.main_window._log(f"层 {layer} 渲染失败", "ERROR")
                                self._send_message({
                                    'type': MessageType.TASK_FAILED,
                                    'task_id': task_id,
                                    'layer': layer,
                                    'error': stderr
                                })
                                return
                else:
                    # 没有层也没有帧范围：使用场景默认设置渲染（和非分布式一致）
                    clean_env = task.get('clean_env', False)
                    cmd, env_dict = self._build_render_command(
                        maya_exe, file_path, '', output_path,
                        renderer, output_format, name_format, project_path,
                        gpu_accel, gpu_device, thread_count, plugins, env_vars,
                        '', clean_env, task.get('render_layer_mode', '')
                    )
                    if cmd:
                        self.main_window._log(f"默认渲染: {cmd}", "INFO")
                        # 直接使用构建好的环境变量，不继承 os.environ（避免 PyQt5 污染）
                        run_env = env_dict
                        try:
                            process = subprocess.Popen(
                                cmd,
                                shell=True,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                text=True,
                                env=run_env,
                                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                            )
                            timeout_seconds = task.get('timeout', 86400)
                            start_time = time.time()
                            while process.poll() is None:
                                if self._task_stopped:
                                    self.main_window._log(f"任务 {task_id} 已停止，终止渲染进程", "WARNING")
                                    process.kill()
                                    process.wait()
                                    return
                                while self._task_paused and not self._task_stopped:
                                    self._task_event.wait(timeout=0.5)
                                if self._task_stopped:
                                    process.kill()
                                    process.wait()
                                    return
                                if timeout_seconds > 0 and time.time() - start_time > timeout_seconds:
                                    self.main_window._log(f"任务 {task_id} 渲染超时", "ERROR")
                                    process.kill()
                                    process.wait()
                                    return
                                time.sleep(0.5)
                            stdout, stderr = process.communicate()
                            result_returncode = process.returncode
                        except Exception as e:
                            self.main_window._log(f"渲染进程启动失败: {e}", "ERROR")
                            return
                        if result_returncode != 0:
                            self.main_window._log(f"任务 {task_id} 渲染失败", "ERROR")
                            self._send_message({
                                'type': MessageType.TASK_FAILED,
                                'task_id': task_id,
                                'error': stderr
                            })
                            return
            
            # 任务完成
            self._send_message({
                'type': MessageType.TASK_COMPLETE,
                'task_id': task_id
            })
            self.main_window._log(f"任务 {task_id} 完成", "SUCCESS")
        
        except Exception as e:
            self.main_window._log(f"任务 {task_id} 执行失败: {e}", "ERROR")
            self._send_message({
                'type': MessageType.TASK_FAILED,
                'task_id': task_id,
                'error': str(e)
            })
    
    def _render_single_frame(self, task: Dict[str, Any], task_id: str, file_path: str,
                            maya_exe: str, layer_name: str, output_path: str, frame=None, end_frame=None, by_frame=1,
                            seq_frames=None, run: '_TaskRunState' = None) -> tuple:
        """渲染帧（支持单帧、帧范围批次、间断帧和无帧模式）
        
        返回 (是否成功, 渲染耗时秒数, 失败原因)
        """
        # 暂停/停止状态：帧任务用自己的 _TaskRunState，旧版路径用实例级标志
        state = run if run is not None else self
        
        renderer = task.get('renderer', '')
        renderer_short = _renderer_short_name(renderer)
        
        no_frames = (frame is None and end_frame is None and by_frame is None and not seq_frames)
        if seq_frames and renderer_short != 'arnold':
            # 不支持 -seq 的渲染器退化成首尾帧范围
            # （正常路径已经在 _execute_frame_task 里按连续区间拆好了）
            frame, end_frame, by_frame = min(seq_frames), max(seq_frames), 1
            seq_frames = None
            no_frames = False
        if not no_frames and not seq_frames:
            if end_frame is None:
                end_frame = frame
            frame = _frame_number(frame)
            end_frame = _frame_number(end_frame)
            by_frame = _frame_number(by_frame)
        
        # 确保最终输出目录存在
        final_output_path = output_path
        staging_dir = None
        output_frame = task.get('output_frame', frame)
        if output_path and not os.path.exists(output_path):
            try:
                os.makedirs(output_path, exist_ok=True)
                self.main_window._log(f"创建输出目录: {output_path}", "INFO")
            except Exception as e:
                self.main_window._log(f"无法创建输出目录 {output_path}: {e}", "ERROR")
                return False, 0, f"无法创建输出目录 {output_path}: {e}"
        if task.get('stage_output'):
            staging_dir = tempfile.mkdtemp(prefix='maya_frame_stage_', dir=output_path or None)
            render_output_path = staging_dir
        else:
            render_output_path = output_path

        # 获取渲染器设置
        output_format = task.get('output_format', 'png')
        name_format = task.get('name_format', '')
        project_path = task.get('project_path', '')
        gpu_accel = task.get('gpu_accel', False)
        gpu_device = task.get('gpu_device', '')
        thread_count = task.get('thread_count', 0)
        plugins = task.get('plugins', [])
        env_vars = task.get('env_vars', {})
        preset_path = task.get('preset_path', '')
        clean_env = task.get('clean_env', False)
        
        # 获取输出设置
        override_resolution = task.get('override_resolution', False)
        resolution_width = task.get('resolution_width', 1920)
        resolution_height = task.get('resolution_height', 1080)
        override_format = task.get('override_format', False)
        override_name = task.get('override_name', False)
        
        show_env_log = task.get('show_env_log', False)
        if env_vars and show_env_log:
            self.main_window._log(f"加载自定义环境变量 {env_vars}", "INFO")
        
        # 统一走带帧参数的构建函数：Arnold 间断帧用 -seq，其余用 -s/-e/-b，
        # 覆盖尺寸/格式/名称、线程数、插件、预设都不会漏
        cmd_str, env_dict, cmd_list = self._build_render_command_with_frame(
            maya_exe, file_path, layer_name, render_output_path,
            None if seq_frames else frame, None if seq_frames else end_frame,
            renderer, output_format, name_format, project_path,
            gpu_accel, gpu_device, thread_count, plugins, env_vars,
            preset_path, 1 if seq_frames else by_frame, clean_env,
            override_resolution, resolution_width, resolution_height,
            override_format, override_name,
            task.get('render_layer_mode', ''),
            seq_frames=seq_frames,
        )
        
        if no_frames:
            frame_desc = f"文件 {os.path.basename(file_path)}" if not layer_name else f"层 {layer_name}"
        elif seq_frames:
            seq_str = " ".join(str(f) for f in seq_frames)
            frame_desc = f"层 {layer_name} (间断帧: {seq_str[:50]}{'...' if len(seq_str) > 50 else ''})" \
                if layer_name else f"文件 (间断帧: {seq_str[:50]}{'...' if len(seq_str) > 50 else ''})"
        else:
            frame_desc = f"帧 {frame}" if frame == end_frame else f"帧 {frame}-{end_frame}"
        
        # 跳过已存在帧：剩余帧强制跳过（优先帧已经渲过），其余按任务设置
        skip_existing = task.get('skip_existing_frames', False) or task.get('force_skip_existing', False)
        if cmd_str and skip_existing:
            # 在文件路径之前插入跳帧参数（cmd_list 中文件路径在最后一项）
            cmd_list.insert(-1, "-skipExistingFrames")
            cmd_list.insert(-1, "1")
            cmd_str = ' '.join(f'"{p}"' if ' ' in p else p for p in cmd_list)
        
        if not cmd_str:
            self.main_window._log(f"无法构建渲染命令: maya_exe={maya_exe}, file_path={file_path}", "ERROR")
            return False, 0, "无法构建渲染命令"
        
        # 直接使用构建好的环境变量，不继承 os.environ（避免 PyQt5 污染）
        run_env = env_dict
        
        # 调试：显示所有自定义环境变量（包括 Qt 相关）
        env_debug_full = dict(env_dict)
        self.main_window._log(f"渲染环境变量: {json.dumps(env_debug_full, indent=2, ensure_ascii=False)}", "DEBUG")
        
        # 验证关键环境变量是否在 run_env 中
        key_vars = ['PATH', 'MAYA_PLUG_IN_PATH', 'MAYA_SCRIPT_PATH', 'MAYA_RENDER_DESC_PATH', 'QT_QPA_PLATFORM']
        for k in key_vars:
            val = run_env.get(k, 'NOT_SET')
            self.main_window._log(f"run_env[{k}]={val[:100] if len(val) > 100 else val}", "DEBUG")
        
        self.main_window._log(f"解析后的输出路径: {output_path}", "INFO")
        self.main_window._log(f"Render.exe 路径: {maya_exe}", "INFO")
        self.main_window._log(f"文件路径: {file_path}", "INFO")
        if renderer and renderer != "file_parser":
            self.main_window._log(f"渲染器: {renderer}", "INFO")
        else:
            self.main_window._log("渲染器: 使用场景文件设置", "INFO")
        
        self.main_window._log(f"渲染命令: {cmd_str}", "INFO")
        self.main_window._log(f"正在渲染层 {layer_name} ({frame_desc})", "INFO")
        
        # 使用 Popen 启动进程，支持暂停/停止中断
        render_duration = 0
        try:
            self.main_window._log(f"启动渲染进程 (PID 获取中)...", "INFO")
            
            # 使用临时文件捕获输出，避免 PIPE 缓冲区满导致 Maya 阻塞
            # 文件名不能带全部帧号：一机多帧批次很大时会超过 Windows 260 字符上限
            tmp_dir = tempfile.gettempdir()
            self._temp_counter += 1
            file_tag = f"{os.getpid()}_{threading.get_ident()}_{time.time_ns()}_{self._temp_counter}"
            stdout_file = os.path.join(tmp_dir, f"maya_render_{file_tag}_stdout.log")
            stderr_file = os.path.join(tmp_dir, f"maya_render_{file_tag}_stderr.log")
            
            with tempfile.TemporaryDirectory(prefix='maya_desc_') as desc_dir, \
                 open(stdout_file, 'w', encoding='utf-8') as out_f, \
                 open(stderr_file, 'w', encoding='utf-8') as err_f:
                _prepare_renderer_description(_renderer_short_name(renderer), maya_exe, run_env, desc_dir)
                process = subprocess.Popen(
                    cmd_list,
                    shell=False,
                    stdout=out_f,
                    stderr=err_f,
                    text=True,
                    env=run_env,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )
                self._current_process = process
                self.main_window._log(f"渲染进程已启动，PID: {process.pid}", "INFO")
                
                # 轮询进程状态，检查暂停/停止信号
                timeout_seconds = task.get('timeout', 86400)
                start_time = time.time()
                last_log_time = time.time()
                
                while process.poll() is None:
                    # 检查是否收到停止指令
                    if state._task_stopped:
                        self.main_window._log(f"任务 {task_id} 已停止，终止渲染进程", "WARNING")
                        process.kill()
                        process.wait()
                        return False, 0, ""
                    
                    # 等待暂停恢复
                    while state._task_paused and not state._task_stopped:
                        state._task_event.wait(timeout=0.5)
                    if state._task_stopped:
                        process.kill()
                        process.wait()
                        return False, 0, ""
                    
                    # 检查超时（仅在超时配置有效时启用）
                    if timeout_seconds > 0 and time.time() - start_time > timeout_seconds:
                        self.main_window._log(f"{frame_desc} 渲染超时", "ERROR")
                        process.kill()
                        process.wait()
                        return False, int(time.time() - start_time), f"{frame_desc} 渲染超时"
                    
                    # 每 10 秒输出一次进度提示
                    if time.time() - last_log_time > 10:
                        elapsed = int(time.time() - start_time)
                        self.main_window._log(f"渲染进行中... 已耗时 {elapsed} 秒", "INFO")
                        last_log_time = time.time()
                    
                    # 短暂休眠，避免 CPU 占用过高
                    time.sleep(0.5)
                
                result_returncode = process.returncode
                render_duration = int(time.time() - start_time)
                if self._current_process is process:
                    self._current_process = None
            
            # 读取输出文件
            try:
                result_stdout = _read_render_output(stdout_file)
                result_stderr = _read_render_output(stderr_file)
            except OSError as exc:
                result_stdout = ''
                result_stderr = str(exc)
            
            # 清理临时文件
            try:
                os.remove(stdout_file)
                os.remove(stderr_file)
            except:
                pass
            
        except Exception as e:
            self.main_window._log(f"渲染进程启动失败: {e}", "ERROR")
            return False, 0, f"渲染进程启动失败: {e}"
        
        # 记录渲染输出（用于调试）
        self.main_window._log(f"渲染退出码: {result_returncode}", "DEBUG")
        if result_stdout:
            self.main_window._log(f"渲染 stdout: {result_stdout[:1000]}", "DEBUG")
        if result_stderr:
            self.main_window._log(f"渲染 stderr: {result_stderr[:1000]}", "DEBUG")
        
        # 检查任务是否已停止（在返回前再次检查，防止进程被kill后仍报告成功）
        if state._task_stopped:
            self.main_window._log(f"任务 {task_id} 已停止，跳过后续处理", "WARNING")
            return False, 0, ""
        
        if result_returncode != 0:
            output = (result_stdout + '\n' + result_stderr).strip()
            errors = [line.strip() for line in output.splitlines()
                      if re.search(r'错误|error|fatal|failed|license failure', line, re.I)]
            detail = '\n'.join(errors[-6:]) if errors else output[-1800:]
            self.main_window._log(output[-4000:], 'DEBUG')
            if 'defaultArnoldDriver.aiTranslator' in output:
                detail = '请在 Maya 中初始化 Arnold 输出设置并保存场景。\n' + detail
            elif 'rsDefines' in output or 'RedshiftOptions' in output:
                detail = '请检查 Redshift 插件和脚本路径，并在 Maya 中保存渲染设置。\n' + detail
            error = f'渲染进程退出码 {result_returncode}\n{detail[:1800]}'
            self.main_window._log(f"层 {layer_name} {frame_desc} 渲染失败 (退出码: {result_returncode})", "ERROR")
            # 失败消息由 _execute_frame_task 统一发送，这里只返回原因，避免重复上报
            return False, render_duration, error

        if staging_dir:
            try:
                moved_file = _stage_rendered_frame(staging_dir, final_output_path, output_frame)
                self.main_window._log(f"小数采样帧 {frame} 已重新编号为 {output_frame}: {moved_file}", "SUCCESS")
                frame = end_frame = output_frame
                by_frame = 1
                seq_frames = None
            except Exception as exc:
                return False, render_duration, f'整数编号输出失败: {exc}'
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)

        # 检查输出文件是否生成（无帧模式跳过批次检查）
        if no_frames:
            # 无帧模式：渲染完成后检查是否有新文件生成
            if os.path.exists(output_path):
                self.main_window._log(f"文件 {os.path.basename(file_path)} 渲染完成，输出目录: {output_path}", "SUCCESS")
            return True, render_duration, ""
        
        file_name = task.get('file_name', '')
        
        # 根据帧类型确定要检查的帧列表
        if seq_frames:
            # seq_frames 模式：检查 seq_frames 中的每一帧
            batch_frames = list(seq_frames)
        else:
            # 帧范围模式：使用 frame-end_frame 范围
            batch_frames = range(frame, end_frame + 1, by_frame)
        
        missing_frames = []
        batch_total = len(batch_frames)
        for idx, bf in enumerate(batch_frames, 1):
            self.main_window._log(f"查找输出文件: output_path={output_path}, file_name={file_name}, layer={layer_name}, frame={bf}", "DEBUG")
            output_files = _find_frame_files(output_path, file_name, layer_name, bf)
            if output_files:
                self.main_window._log(f"{frame_desc} 中帧 {bf} 渲染成功，输出文件: {output_files[0]}", "SUCCESS")
            else:
                # 进程退出码为 0 但没找到输出文件：只告警，不影响任务成功判定
                # （不同渲染器的命名/子目录规则差异太大，判失败容易误伤）
                missing_frames.append(bf)
                self.main_window._log(f"{frame_desc} 中帧 {bf} 未找到输出文件", "WARNING")
                # 列出输出目录内容帮助调试
                if os.path.exists(output_path):
                    dir_contents = os.listdir(output_path)
                    self.main_window._log(f"输出目录内容 ({len(dir_contents)} 个文件): {dir_contents[:20]}", "DEBUG")
                else:
                    self.main_window._log(f"输出目录不存在: {output_path}", "DEBUG")
            # 报告每帧进度
            self._send_message({
                'type': MessageType.FRAME_PROGRESS,
                'task_id': task_id,
                'layer_name': layer_name,
                'current_frame': idx,
                'total_frames': batch_total,
                'frame_number': bf,
            })
        if missing_frames:
            self.main_window._log(
                f"{frame_desc} 渲染进程正常退出，但有 {len(missing_frames)} 帧未找到输出文件: {missing_frames[:20]}",
                "WARNING")
        return True, render_duration, ""
    
    def _render_frames_concurrent(self, task: Dict[str, Any], task_id: str, file_path: str,
                                  maya_exe: str, layer_name: str, output_path: str,
                                  frames_to_render: list, total_frames: int, concurrent_frames: int):
        """并发渲染多帧（一机多帧模式）"""
        # 判断原始任务是否有 seq_frames
        has_seq_frames = 'seq_frames' in task and task['seq_frames'] is not None
        # 使用线程池并发渲染
        with ThreadPoolExecutor(max_workers=concurrent_frames) as executor:
            # 提交所有帧到线程池
            future_to_frame = {}
            for frame, frame_num in frames_to_render:
                if has_seq_frames:
                    # 序列帧模式：传递单个帧作为 seq_frames
                    future = executor.submit(
                        self._render_single_frame,
                        task, task_id, file_path, maya_exe, layer_name, output_path,
                        None, None, None, seq_frames=[frame]
                    )
                else:
                    # 连续帧模式：传递 frame=frame, end_frame=frame
                    future = executor.submit(
                        self._render_single_frame,
                        task, task_id, file_path, maya_exe, layer_name, output_path,
                        frame, frame, 1, seq_frames=None
                    )
                future_to_frame[future] = (frame, frame_num)
            
            # 等待所有帧完成
            completed_frames = 0
            for future in as_completed(future_to_frame):
                frame, frame_num = future_to_frame[future]
                try:
                    success, _, _ = future.result()
                    if not success:
                        return  # 渲染失败，直接返回
                    completed_frames += 1
                    
                    # 报告帧进度
                    self._send_message({
                        'type': MessageType.FRAME_PROGRESS,
                        'task_id': task_id,
                        'layer_name': layer_name,
                        'current_frame': frame_num,
                        'total_frames': total_frames,
                        'frame_number': frame,
                    })
                except Exception as e:
                    self.main_window._log(f"层 {layer_name} 帧 {frame} 渲染异常: {e}", "ERROR")
                    self._send_message({
                        'type': MessageType.TASK_FAILED,
                        'task_id': task_id,
                        'layer': layer_name,
                        'frame': frame,
                        'error': str(e)
                    })
                    return
            
            # 所有帧渲染完成，发送 TASK_COMPLETE 消息
            if has_seq_frames:
                seq_frames = task.get('seq_frames', [])
                self.main_window._log(f"层 {layer_name} 帧 {seq_frames} 渲染完成", "SUCCESS")
            else:
                first_frame = frames_to_render[0][0] if frames_to_render else None
                last_frame = frames_to_render[-1][0] if frames_to_render else None
                if first_frame == last_frame:
                    self.main_window._log(f"层 {layer_name} 帧 {first_frame} 渲染完成", "SUCCESS")
                else:
                    self.main_window._log(f"层 {layer_name} 帧 {first_frame}-{last_frame} 渲染完成", "SUCCESS")
            self._send_message({
                'type': MessageType.TASK_COMPLETE,
                'task_id': task_id,
                'layer_name': layer_name,
                'frame': frames_to_render[0][0] if frames_to_render else None,
                'end_frame': frames_to_render[-1][0] if frames_to_render else None,
            })
    
    def _build_dist_env(self, maya_exe: str, env_vars: list, plugins: list, clean_env: bool = False,
                        render_layer_mode: str = '', file_path: str = '') -> dict:
        """
        构建渲染环境变量，与非分布式 render_task.py 的 _build_render_environment 保持一致。
        只包含必要的系统环境变量，过滤掉第三方软件的环境变量。
        """
        # 基础环境变量（必须包含的系统变量）
        essential_vars = [
            "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR",
            "TEMP", "TMP", "USERPROFILE", "USERNAME",
            "HOMEDRIVE", "HOMEPATH", "USERDOMAIN", "COMPUTERNAME",
            "PROCESSOR_ARCHITECTURE", "OS", "NUMBER_OF_PROCESSORS",
            "SYSTEMDRIVE", "PROGRAMFILES", "COMMONPROGRAMFILES",
            "PROGRAMDATA", "PUBLIC", "SESSIONNAME",
            "ALLUSERSPROFILE", "APPDATA", "LOCALAPPDATA",
        ]
        
        # 获取原始环境变量（程序启动时的环境）
        original_env = get_original_env()
        
        # 只保留必要的系统变量，过滤掉所有第三方软件的环境变量
        env = {}
        for key in essential_vars:
            if key in original_env:
                env[key] = original_env[key]
        
        # 添加渲染器相关的所有环境变量（特别是许可证相关的）
        # 添加所有Redshift和RLM许可证相关的环境变量
        for key in original_env:
            key_upper = key.upper()
            if (key_upper.startswith("REDSHIFT") or  # Redshift自身的环境变量
                key_upper.startswith("RLM_")):  # RLM许可证系统环境变量
                if key in original_env:
                    env[key] = original_env[key]
        
        # 添加系统PATH（只保留关键目录）
        system_path = original_env.get("PATH", "")
        if system_path:
            # 保留Windows系统关键目录
            key_paths = [
                "C:\\Windows",
                "C:\\Windows\\System32",
                "C:\\Windows\\System32\\Wbem",
                "C:\\Windows\\System32\\WindowsPowerShell\\v1.0",
                "C:\\Windows\\System32\\OpenSSH",
            ]
            filtered_paths = [p for p in system_path.split(";") if any(p.lower().startswith(kp.lower()) for kp in key_paths)]
            env["PATH"] = ";".join(filtered_paths) if filtered_paths else system_path
        
        token_pattern = re.compile(r"%([^%]+)%")

        original_path = env.get("PATH", "")
        original_plugin_path = env.get("MAYA_PLUG_IN_PATH", "")
        original_module_path = env.get("MAYA_MODULE_PATH", "")

        # 清除环境变量渲染（用户手动控制）
        if clean_env:
            # 清除 PyQt5 注入的 Qt 环境变量，避免与 Maya 的 Qt 冲突
            qt_env_keys = [
                "QT_QPA_PLATFORM", "QT_QPA_PLATFORM_PLUGIN_PATH", "QT_PLUGIN_PATH",
                "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_ENABLE_HIGHDPI_SCALING",
                "QT_FONT_DPI", "QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS",
                "QT_QUICK_BACKEND", "QT_OPENGL", "QT_XCB_GL_INTEGRATION",
                "QML2_IMPORT_PATH", "QML_IMPORT_PATH",
            ]
            for key in qt_env_keys:
                if key in env:
                    del env[key]
            
            # 强制设置 Qt 平台为 offscreen，避免 GUI 插件加载失败
            env["QT_QPA_PLATFORM"] = "offscreen"
            
            # 设置 Qt 插件路径，指向 Maya 的 Qt 插件目录（仅在目录存在时）
            maya_dir = os.path.dirname(os.path.dirname(maya_exe))
            qt_plugin_path = os.path.join(maya_dir, "bin", "platforms")
            if os.path.exists(qt_plugin_path):
                env["QT_QPA_PLATFORM_PLUGIN_PATH"] = qt_plugin_path
                env["QT_PLUGIN_PATH"] = os.path.join(maya_dir, "bin", "plugins")
            
            # 将 Maya bin 目录添加到 PATH 最前面（确保 Maya 的 Qt 库优先）
            maya_bin = os.path.join(maya_dir, "bin")
            if os.path.exists(maya_bin):
                env["PATH"] = maya_bin + ";" + env.get("PATH", "")

            # 禁用 Qt 高 DPI 缩放
            env["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"
            env["QT_ENABLE_HIGHDPI_SCALING"] = "0"

            # 进一步增强环境隔离，防止任何 GUI 弹窗
            env["QT_QPA_PLATFORM"] = "offscreen"
            env["QT_QPA_EGLFS_INTEGRATION"] = "none"
            env["QT_QPA_FONTDIR"] = ""
            env["QT_ACCESSIBILITY"] = "0"
            env["QT_NO_ACCESSIBILITY"] = "1"
            env["QT_QPA_GLIB"] = "0"
            env["QT_LOGGING_RULES"] = "*.debug=false"
            
            # 跳过用户设置脚本
            env["MAYA_SKIP_USERSETUPS"] = "1"
            env["MAYA_NO_INITIALIZE_USER_SETUP"] = "1"

        # 处理插件路径
        plugin_paths = []
        module_paths = []
        for plugin in plugins or []:
            plugin_lower = plugin.lower()
            if plugin_lower.endswith('.mod'):
                mod_dir = os.path.dirname(plugin)
                if mod_dir and mod_dir not in module_paths:
                    module_paths.append(mod_dir)
            elif plugin_lower.endswith('.mll') or os.path.isfile(plugin):
                plugin_dir = os.path.dirname(plugin)
                if plugin_dir and plugin_dir not in plugin_paths:
                    plugin_paths.append(plugin_dir)
            else:
                plugin_paths.append(plugin)

        # 应用用户配置的环境变量
        # Maya bin 目录不管有没有勾选清除环境变量都要参与 PATH 拼接
        maya_bin = os.path.join(os.path.dirname(os.path.dirname(maya_exe)), "bin")
        unresolved = []
        if env_vars:
            for env_entry in env_vars:
                key = env_entry['name']
                raw_value = env_entry['value']
                value = "" if raw_value is None else str(raw_value)

                # %VAR% 展开（固定深度 10，与非分布式默认一致）
                for _ in range(10):
                    expanded = token_pattern.sub(
                        lambda match: env.get(match.group(1), match.group(0)),
                        value,
                    )
                    if expanded == value:
                        break
                    value = expanded

                missing = [
                    name
                    for name in token_pattern.findall(value)
                    if name not in env and name != key
                ]
                if missing:
                    unresolved.append(f"{key}: {', '.join(sorted(set(missing)))}")

                if key == "PATH":
                    # 确保 Maya bin 目录始终在 PATH 最前面（用户 PATH 追加在后）
                    if os.path.exists(maya_bin) and not value.startswith(maya_bin):
                        env[key] = maya_bin + ";" + value + ";" + original_path
                    else:
                        env[key] = f"{value};{original_path}"
                elif key == "MAYA_PLUG_IN_PATH":
                    env[key] = f"{value};{original_plugin_path}"
                elif key == "MAYA_MODULE_PATH":
                    env[key] = f"{value};{original_module_path}"
                elif key in env:
                    original = env[key]
                    if original in value:
                        env[key] = value
                    else:
                        env[key] = f"{value};{original}"
                else:
                    env[key] = value

        if unresolved:
            self.main_window._log(
                "以下环境变量引用未解析，将按原值传递: " + "; ".join(unresolved),
                "WARNING",
            )

        # 设置 MAYA_PLUG_IN_PATH: 插件路径 + 用户/原有
        if plugin_paths:
            if original_plugin_path:
                env["MAYA_PLUG_IN_PATH"] = ";".join(plugin_paths) + ";" + original_plugin_path
            else:
                env["MAYA_PLUG_IN_PATH"] = ";".join(plugin_paths)

        if module_paths:
            if original_module_path:
                env["MAYA_MODULE_PATH"] = ";".join(module_paths) + ";" + original_module_path
            else:
                env["MAYA_MODULE_PATH"] = ";".join(module_paths)

        # 确保清除环境变量设置不被用户环境变量覆盖
        if clean_env:
            env["QT_QPA_PLATFORM"] = "offscreen"
            maya_dir = os.path.dirname(os.path.dirname(maya_exe))
            qt_plugin_path = os.path.join(maya_dir, "bin", "platforms")
            if os.path.exists(qt_plugin_path):
                env["QT_QPA_PLATFORM_PLUGIN_PATH"] = qt_plugin_path
                env["QT_PLUGIN_PATH"] = os.path.join(maya_dir, "bin", "plugins")
            env["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"
            env["QT_ENABLE_HIGHDPI_SCALING"] = "0"
            env["MAYA_SKIP_USERSETUPS"] = "1"
            env["MAYA_NO_INITIALIZE_USER_SETUP"] = "1"

        # 传统渲染层的场景：batch 默认以 Render Setup 模式启动，传统层会被整体
        # 忽略，渲染器直接报 "No render layers are marked as renderable" 中止。
        if resolve_layer_mode(render_layer_mode, file_path) == 'legacy':
            env["MAYA_ENABLE_LEGACY_RENDER_LAYERS"] = "1"

        return env

    def _build_render_command(self, maya_exe: str, file_path: str, layer: str, output_path: str,
                             renderer: str = '', output_format: str = 'png', name_format: str = '',
                             project_path: str = '', gpu_accel: bool = False, gpu_device: str = '',
                             thread_count: int = 0, plugins: list = None, env_vars: dict = None,
                             preset_path: str = '', clean_env: bool = False,
                             render_layer_mode: str = '') -> tuple:
        """构建渲染命令（兼容旧版本，使用默认帧范围），返回 (cmd, env_dict)"""
        if not maya_exe or not os.path.exists(maya_exe):
            return "", {}
        
        env_dict = self._build_dist_env(maya_exe, env_vars or [], plugins or [], clean_env,
                                        render_layer_mode, file_path)
        
        # 构建渲染器参数（与 render_task.py 行为一致：空/false/file_parser 不指定 -r，让 Maya 用场景设置）
        renderer_short = _renderer_short_name(renderer)
        renderer_flag = f"-r {renderer_short}" if renderer_short else ""
        
        # 构建输出格式参数
        format_flag = f" -of {output_format}" if output_format and output_format != 'png' else ""
        
        # 注意：-im 只接受简单前缀，不接受模板格式（如 <Scene>/<Layer>）
        # 文件名格式模板已存储在 Maya 场景文件中，无需通过命令行传递
        
        # 构建项目路径参数
        project_flag = f' -proj "{project_path}"' if project_path else ""
        
        # 构建 GPU 加速参数
        gpu_flag = ""
        if gpu_accel:
            gpu_flag = " -gpu 1"
            if gpu_device:
                gpu_flag += f" -gpuDevice {gpu_device}"
        
        # 构建线程数参数（用映射后的短名判断）
        thread_flag = ""
        if thread_count > 0 and thread_count != 1 and renderer_short:
            if renderer_short in ("sw", "software"):
                thread_flag = f" -n {thread_count}"
            elif renderer_short in ("vray", "v-ray"):
                thread_flag = f" -threads {thread_count}"
            elif renderer_short == "arnold":
                thread_flag = f" -ai:threads {thread_count}"
            elif renderer_short == "mr":
                thread_flag = f" -threads {thread_count}"
            elif renderer_short == "renderman":
                thread_flag = f' -setPref rfmBatchThreads {thread_count}'
        
        # 构建插件加载参数
        plugin_flag = ""
        if plugins:
            for plugin in plugins:
                if plugin:
                    plugin_flag += f' -loadPlugin "{plugin}"'
        
        # 构建渲染预设参数
        preset_flag = ""
        if preset_path and os.path.exists(preset_path):
            preset_flag = f' -pre "{preset_path}"'
        
        # 构建 Maya batch 渲染命令
        if renderer_flag:
            renderer_flag += " "
        
        layer_flag = f' -rl "{layer}"' if layer else ""
        rd_flag = f' -rd "{output_path}"' if output_path else ""
        cmd = f'"{maya_exe}" {renderer_flag}{rd_flag}{format_flag}{project_flag}{gpu_flag}{thread_flag}{plugin_flag}{preset_flag}{layer_flag} "{file_path}"'
        return cmd, env_dict
    
    def _build_render_command_with_frame(self, maya_exe: str, file_path: str, layer: str, 
                                         output_path: str, start_frame: int, end_frame: int,
                                         renderer: str = '', output_format: str = 'png', name_format: str = '',
                                         project_path: str = '', gpu_accel: bool = False, gpu_device: str = '',
                                         thread_count: int = 0, plugins: list = None, env_vars: dict = None,
                                         preset_path: str = '', by_frame: int = 1, clean_env: bool = False,
                                         override_resolution: bool = False, resolution_width: int = 1920, 
                                         resolution_height: int = 1080, override_format: bool = False,
                                         override_name: bool = False,
                                         render_layer_mode: str = '',
                                         seq_frames: list = None) -> tuple:
        """构建带帧范围的渲染命令，返回 (cmd, env_dict, cmd_list)
        
        参数说明：
        - override_resolution: 是否覆盖渲染尺寸
        - override_format: 是否覆盖输出格式
        - override_name: 是否覆盖名称格式（Redshift不支持）
        - seq_frames: 间断帧列表（仅 Arnold 用 -seq 传递）
        """
        if not maya_exe or not os.path.exists(maya_exe):
            return "", {}, []
        
        env_dict = self._build_dist_env(maya_exe, env_vars or [], plugins or [], clean_env,
                                        render_layer_mode, file_path)
        
        # 构建渲染器参数（与 render_task.py 行为一致）
        renderer_short = _renderer_short_name(renderer)
        renderer_flag = f"-r {renderer_short}" if renderer_short else ""
        
        # 构建输出格式参数（仅在启用覆盖时添加）
        format_flag = ""
        if override_format and output_format:
            format_flag = f" -of {output_format}"
        
        # 注意：-im 只接受简单前缀，不接受模板格式（如 <Scene>/<Layer>）
        # 文件名格式模板已存储在 Maya 场景文件中，无需通过命令行传递
        
        # 构建项目路径参数
        project_flag = f' -proj "{project_path}"' if project_path else ""
        
        # 构建 GPU 加速参数
        gpu_flag = ""
        if gpu_accel:
            gpu_flag = " -gpu 1"
            if gpu_device:
                gpu_flag += f" -gpuDevice {gpu_device}"
        
        # 构建线程数参数（用映射后的短名判断，否则 "Maya Software" 这类全名匹配不上）
        thread_flag = ""
        if thread_count > 0 and thread_count != 1 and renderer_short:
            if renderer_short in ("sw", "software"):
                thread_flag = f" -n {thread_count}"
            elif renderer_short in ("vray", "v-ray"):
                thread_flag = f" -threads {thread_count}"
            elif renderer_short == "arnold":
                thread_flag = f" -ai:threads {thread_count}"
            elif renderer_short == "mr":
                thread_flag = f" -threads {thread_count}"
            elif renderer_short == "renderman":
                thread_flag = f' -setPref rfmBatchThreads {thread_count}'
        
        # 构建插件加载参数
        plugin_flag = ""
        if plugins:
            for plugin in plugins:
                if plugin:
                    plugin_flag += f' -loadPlugin "{plugin}"'
        
        # 构建渲染预设参数
        preset_flag = ""
        if preset_path and os.path.exists(preset_path):
            preset_flag = f' -pre "{preset_path}"'
        
        # 构建 Maya batch 渲染命令，使用实际帧范围（无帧时不加 -s/-e/-b）
        cmd_list = [maya_exe]
        
        if renderer_flag:
            cmd_list.extend(renderer_flag.split())
        
        has_valid_frames = (start_frame is not None and end_frame is not None
                            and str(start_frame) != '' and str(end_frame) != '')
        if seq_frames:
            # Arnold 间断帧：只渲这些帧
            cmd_list.extend(['-seq', ' '.join(str(f) for f in seq_frames)])
        elif has_valid_frames:
            cmd_list.extend(['-s', str(start_frame), '-e', str(end_frame)])
            if by_frame and by_frame != 1:
                cmd_list.extend(['-b', str(by_frame)])
        if output_path:
            cmd_list.extend(['-rd', output_path])
        
        if format_flag:
            cmd_list.extend(format_flag.split())
        
        # 覆盖渲染尺寸
        if override_resolution:
            cmd_list.extend(['-x', str(resolution_width), '-y', str(resolution_height)])
        
        if project_flag:
            cmd_list.extend(['-proj', project_path])
        if gpu_flag:
            cmd_list.extend(gpu_flag.split())
        if thread_flag:
            cmd_list.extend(thread_flag.split())
        if plugin_flag:
            for plugin in plugins:
                if plugin:
                    cmd_list.extend(['-loadPlugin', plugin])
        if preset_flag:
            cmd_list.extend(['-pre', preset_path])
        
        # 覆盖名称格式（Redshift不支持）
        if override_name and name_format and renderer_short != "redshift":
            cmd_list.extend(['-fnc', name_format])
        
        if layer:
            cmd_list.extend(['-rl', layer])
        cmd_list.append(file_path)
        
        cmd_str = ' '.join(f'"{p}"' if ' ' in p else p for p in cmd_list)
        return cmd_str, env_dict, cmd_list
