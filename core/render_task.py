import os
import math
import re
import subprocess
import time
import ctypes
import locale
import threading
import queue
import json
import tempfile
import shutil

from PyQt5.QtCore import QThread, pyqtSignal
from .original_env import get_original_env
from .render_layers import resolve_layer_mode, validate_layer_frames, frame_number, sample_frames, build_frame_plan

# 读渲染子进程输出的编码。Maya 在 Windows 上按系统编码输出，中文机器是 GBK/cp936
# （实测「错误:」的原始字节是 \xb4\xed\xce\xf3），硬编码 utf-8 会让中文全变成问号。
#
# 注意不能用 locale.getpreferredencoding()：Python 开了 UTF-8 模式时它返回 utf-8，
# 等于没改。locale.getencoding() 返回真正的区域编码，不受 UTF-8 模式影响。
# 配 errors='replace' 兜底，个别解不出的字符不会中断读取。
try:
    CHILD_OUTPUT_ENCODING = locale.getencoding()
except AttributeError:  # Python < 3.11
    CHILD_OUTPUT_ENCODING = locale.getpreferredencoding(False) or "utf-8"


# Windows API 用于暂停/恢复进程
try:
    ntdll = ctypes.WinDLL('ntdll')
    NtSuspendProcess = ntdll.NtSuspendProcess
    NtResumeProcess = ntdll.NtResumeProcess
    NtSuspendProcess.argtypes = [ctypes.c_void_p]
    NtResumeProcess.argtypes = [ctypes.c_void_p]
except Exception:
    NtSuspendProcess = None
    NtResumeProcess = None


class RenderStatus:
    PENDING = "等待中"
    PARSING = "解析中"
    PENDING_CONFIRM = "待确认"
    RENDERING = "渲染中"
    COMPLETED = "完成"
    FAILED = "失败"
    STOPPED = "已停止"
    PAUSED = "暂停"
    TIMEOUT = "超时"
    SKIPPED = "跳过"
    PRIORITY_COMPLETED = "优先帧完成"


"""Maya渲染任务线程"""

class RenderTask(QThread):
    progress_updated = pyqtSignal(int)  # 进度(0-100)
    frame_progress_updated = pyqtSignal(int)  # 当前这一帧的渲染进度(0-100)
    log_updated = pyqtSignal(str, str)  # (日志信息, 级别)
    status_changed = pyqtSignal(str, str)  # (任务ID, 状态)
    finished = pyqtSignal(bool, str)  # (是否成功, 消息)
    layer_changed = pyqtSignal(str, int, int)
    layer_status_changed = pyqtSignal(str, str)  # (渲染层名, 状态)，每层渲完后打标记
    priority_frames_completed = pyqtSignal(str, list)  # (任务ID, 剩余帧列表)

    def __init__(
        self,
        task_id: str,
        maya_path: str,
        file_path: str,
        layer_frames: dict,
        output_path: str,
        output_template: str = "",
        output_template_enabled: bool = False,
        renderer: str = "file_parser",
        camera: str = "",
        timeout_per_frame: int = 0,
        shutdown_timeout: int = 0,
        env_vars: list = None,
        plugins: list = None,
        skip_existing_frames: bool = False,
        skip_compatible_mode: bool = False,
        skip_renderer: str = None,
        capture_output: bool = True,
        clean_env: bool = False,
        show_env_log: bool = True,
        env_expansion_depth: int = 2,
        project_path: str = None,
        remaining_frames_override: list = None,  # 重启后继续渲染剩余帧时使用
        gpu_accel: bool = False,  # GPU 加速渲染
        gpu_device: str = "",  # GPU 设备索引（Redshift专用）
        thread_count: int = 1,  # 渲染线程数
        override_resolution: bool = False,  # 是否覆盖渲染尺寸
        resolution_width: int = 1920,  # 渲染宽度
        resolution_height: int = 1080,  # 渲染高度
        override_format: bool = False,  # 是否覆盖输出格式
        output_format: str = "exr",  # 输出格式
        override_name: bool = False,  # 是否覆盖名称格式
        name_format: str = "name.#.ext",  # 名称格式
        persistent_layer_render: bool = False,  # 分层渲染持久（每层单独进程）
        persistent_process_render: bool = False,  # 持久进程渲染（一次加载场景，连续渲染多个批次）
        arnold_frame_progress: bool = False,  # Arnold 输出逐帧进度（需提高日志详细度）
        fps_override: str = "",  # 覆盖场景帧率（Maya time unit，如 film/pal/23.976fps）
        render_layer_mode: str = "",  # 场景层系统：legacy / renderSetup / 空（未知）
    ):
        super().__init__()
        self.task_id = task_id
        self.maya_path = maya_path
        self.file_path = file_path
        self.layer_frames = layer_frames
        self.output_path = output_path
        self.output_template = output_template
        self.output_template_enabled = output_template_enabled
        self.renderer = renderer
        self.camera = camera
        self.timeout_per_frame = timeout_per_frame
        self.shutdown_timeout = shutdown_timeout
        self.env_vars = env_vars if env_vars else []
        self.plugins = plugins if plugins else []
        self.skip_existing_frames = skip_existing_frames
        self.skip_compatible_mode = skip_compatible_mode
        self.skip_renderer = skip_renderer
        self.capture_output = capture_output
        self.clean_env = clean_env
        self.show_env_log = show_env_log
        self.env_expansion_depth = env_expansion_depth
        # 统一使用正斜杠
        self.project_path = project_path.replace('\\', '/') if project_path else None
        # 重启后继续渲染剩余帧时使用，会覆盖优先帧设置
        self.remaining_frames_override = remaining_frames_override
        # GPU 加速渲染
        self.gpu_accel = gpu_accel
        # GPU 设备索引（Redshift专用）
        self.gpu_device = gpu_device
        # 渲染线程数
        self.thread_count = thread_count
        # 输出设置
        self.override_resolution = override_resolution
        self.resolution_width = resolution_width
        self.resolution_height = resolution_height
        self.override_format = override_format
        self.output_format = output_format
        self.override_name = override_name
        self.name_format = name_format
        # 分层渲染持久（每层单独进程）
        self.persistent_layer_render = persistent_layer_render
        # 持久进程渲染（同一任务内复用 mayabatch 进程和已加载的场景）
        self.persistent_process_render = persistent_process_render
        self._temp_persist_dir = None
        self.arnold_frame_progress = arnold_frame_progress
        # 最近几帧的实测耗时；用中位数做估算，个别特别慢/特别快的帧不会带偏整体
        self._frame_time_samples = []
        self._typical_frame_time = None
        # 实测平均单层耗时（秒），用于按层推进度 + 层内估算
        self._ema_layer_time = None
        # 覆盖帧率：Maya 命令行没有 fps 参数，只能用 -preRender 执行 MEL 修改
        self.fps_override = fps_override
        # 场景层系统（传统渲染层 / Render Setup），未知时按文件内容探测
        self.render_layer_mode = render_layer_mode
        self._detected_layer_mode = None
        # Arnold 逐帧进度的计数（日志里没有帧号，只能靠"每帧一次"的信号来数）
        self._arnold_frames_done = 0
        self._arnold_frame_percent = 0
        # 渲染输出里 Maya 自己报的错误行，失败时优先展示（比按退出码猜原因有用）
        self._maya_error_lines = []

        self.is_paused = False
        self.is_stopped = False
        self.process = None
        self.total_frames = sum(int(lf["total_frames"]) for lf in layer_frames.values() if lf.get("total_frames") and str(lf["total_frames"]).isdigit()) if layer_frames else 1
        self.current_layer = None
        self.layers_completed = 0
        self._temp_mel_script = None
        self._poll_interval = 0.5
        self._priority_frames_done = False  # 标记优先帧已完成，阻止后续finished信号
        self._timed_out = False  # 标记是否因超时结束

        # 有内置 -skipExistingFrames 支持的渲染器，不需要 MEL 脚本方法
        self._skip_pre_render_renderers = ['redshift', 'arnold', 'vray', 'octane']

        self._renderer_skip_map = {
            "vray": "vraySettings",
            "arnold": "defaultRenderGlobals",
            "redshift": "redshiftOptions",
            "octane": "octaneSettings",
            "sw": "defaultRenderGlobals",
            "pencil4line": "defaultRenderGlobals",
            "hw": "defaultRenderGlobals",
            "hw2": "defaultRenderGlobals",
            "renderman": "renderManGlobals",
            "mr": "miDefaultOptions",
            "iray": "irayOptions",
            "fr": "finalRenderGlobals",
        }

    @staticmethod
    def _merge_path_values(first: str, second: str) -> str:
        """合并两个 ; 分隔的路径值并去重（first 排在前面）"""
        parts = []
        seen = set()
        for src in (first, second):
            if not src:
                continue
            for seg in str(src).split(";"):
                seg = seg.strip()
                if not seg or seg.lower() in seen:
                    continue
                seen.add(seg.lower())
                parts.append(seg)
        return ";".join(parts)

    def _resolve_render_layer_mode(self) -> str:
        """判断场景用的是传统渲染层还是 Render Setup，返回 legacy / renderSetup / 空。"""
        if self._detected_layer_mode is None:
            self._detected_layer_mode = resolve_layer_mode(self.render_layer_mode, self.file_path)
        return self._detected_layer_mode

    def _build_render_environment(self) -> dict:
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
        
        # 使用保存的原始环境变量作为基础，避免PyQt5修改的环境变量影响
        # 不管clean_env如何，都只传递必要的系统环境变量，过滤掉第三方软件的环境变量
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

        unresolved = []
        token_pattern = re.compile(r"%([^%]+)%")

        original_path = env.get("PATH", "")
        original_plugin_path = env.get("MAYA_PLUG_IN_PATH", "")
        original_module_path = env.get("MAYA_MODULE_PATH", "")

        # 清除环境变量渲染（用户手动控制）
        if self.clean_env:
            # 清除 PyQt5 注入的 Qt 环境变量，避免与 Maya 的 Qt 冲突
            # 脚本渲染正常就是因为不继承这些变量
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
            
            # 设置 Qt 插件路径，指向 Maya 的 Qt 插件目录
            maya_dir = os.path.dirname(os.path.dirname(self.maya_path))
            qt_plugin_path = os.path.join(maya_dir, "bin", "platforms")
            if os.path.exists(qt_plugin_path):
                env["QT_QPA_PLATFORM_PLUGIN_PATH"] = qt_plugin_path
                env["QT_PLUGIN_PATH"] = os.path.join(maya_dir, "bin", "plugins")
            
            # 将 Maya bin 目录添加到 PATH 最前面，确保 Qt 插件能被找到
            maya_bin = os.path.join(maya_dir, "bin")
            if os.path.exists(maya_bin):
                env["PATH"] = maya_bin + ";" + env.get("PATH", "")
            
            # 禁用 Qt 高 DPI 缩放，避免某些版本的 Qt 插件问题
            env["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"
            env["QT_ENABLE_HIGHDPI_SCALING"] = "0"
            
            # 跳过用户设置脚本，避免 Qt 插件加载冲突
            env["MAYA_SKIP_USERSETUPS"] = "1"
            env["MAYA_NO_INITIALIZE_USER_SETUP"] = "1"

        plugin_paths = []
        module_paths = []

        for plugin in self.plugins:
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

        if self.env_vars:
            for env_entry in self.env_vars:
                key = env_entry['name']
                raw_value = env_entry['value']
                value = "" if raw_value is None else str(raw_value)

                # 优化：减少扩展计算次数，使用配置的嵌套层数
                for _ in range(self.env_expansion_depth):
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
                    # 如果启用了清除环境变量，确保 Maya bin 始终在 PATH 最前面
                    if self.clean_env:
                        maya_dir = os.path.dirname(os.path.dirname(self.maya_path))
                        maya_bin = os.path.join(maya_dir, "bin")
                        if os.path.exists(maya_bin) and not value.startswith(maya_bin):
                            env[key] = maya_bin + ";" + value + ";" + original_path
                        else:
                            env[key] = f"{value};{original_path}"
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

        # 两套渲染器同时存在时，把被另一套覆盖过的 Maya 基础变量补回来：
        # Redshift 从 REDSHIFT_* 推导，Arnold 从 ARNOLD_PLUGIN_PATH / MTOA_* 反推根目录。
        # 当前渲染器的路径排在前面，另一套的路径也保留，避免只加载其中一套。
        prefer_arnold = self._get_renderer_short_name() == "arnold"

        def first_segment(value):
            return str(value or "").split(";")[0].strip().rstrip("\\/")

        rs_core = first_segment(env.get("REDSHIFT_COREDATAPATH"))
        rs_derived = {
            "PATH": os.path.join(rs_core, "bin") if rs_core else "",
            "MAYA_PLUG_IN_PATH": first_segment(env.get("REDSHIFT_PLUG_IN_PATH")),
            "MAYA_SCRIPT_PATH": first_segment(env.get("REDSHIFT_SCRIPT_PATH")),
            "XBMLANGPATH": first_segment(env.get("REDSHIFT_XBMLANGPATH")),
            "PYTHONPATH": first_segment(env.get("REDSHIFT_SCRIPT_PATH")),
            "MAYA_RENDER_DESC_PATH": first_segment(env.get("REDSHIFT_RENDER_DESC_PATH")),
            "MAYA_CUSTOM_TEMPLATE_PATH": first_segment(env.get("REDSHIFT_CUSTOM_TEMPLATE_PATH")),
        }

        arnold_root = ""
        arnold_shaders = first_segment(env.get("ARNOLD_PLUGIN_PATH"))
        if arnold_shaders:
            arnold_root = os.path.dirname(arnold_shaders)
        elif env.get("MTOA_EXTENSIONS_PATH"):
            arnold_root = os.path.dirname(first_segment(env.get("MTOA_EXTENSIONS_PATH")))
        arnold_derived = {
            "PATH": os.path.join(arnold_root, "bin") if arnold_root else "",
            "MAYA_PLUG_IN_PATH": os.path.join(arnold_root, "plug-ins") if arnold_root else "",
            "MAYA_SCRIPT_PATH": os.path.join(arnold_root, "scripts") if arnold_root else "",
            "XBMLANGPATH": os.path.join(arnold_root, "icons") if arnold_root else "",
            "PYTHONPATH": os.path.join(arnold_root, "scripts") if arnold_root else "",
            "MAYA_RENDER_DESC_PATH": arnold_root,
        }

        for target in ("PATH", "MAYA_PLUG_IN_PATH", "MAYA_SCRIPT_PATH", "XBMLANGPATH",
                       "PYTHONPATH", "MAYA_RENDER_DESC_PATH", "MAYA_CUSTOM_TEMPLATE_PATH"):
            existing = env.get(target, "")
            rs_value = rs_derived.get(target, "")
            arnold_value = arnold_derived.get(target, "")
            pieces = [arnold_value, existing, rs_value] if prefer_arnold \
                else [rs_value, existing, arnold_value]
            merged = ""
            for piece in pieces:
                if piece:
                    merged = self._merge_path_values(merged, piece)
            if merged:
                env[target] = merged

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

        # Pencil+ 4 Line 渲染器：自动补上 PSOFT 模块目录，避免每个文件都要手填
        # MAYA_MODULE_PATH。用户已配置的模块路径优先保留。
        if self._get_renderer_short_name() == "pencil4line":
            pencil_modules = ""
            pencil_candidates = []
            for base in (
                env.get("PROGRAMFILES", ""),
                original_env.get("ProgramFiles(x86)", ""),
                r"C:\Program Files",
            ):
                if base:
                    pencil_candidates.append(
                        os.path.join(base, "PSOFT", "Pencil+ 4 for Maya", "modules")
                    )
            # 卸载后手动拷贝到磁盘根目录（例如 A:\PSOFT\...）的情况
            for drive in ("A:", "C:", "D:", "E:", "F:"):
                pencil_candidates.append(
                    os.path.join(drive + os.sep, "PSOFT", "Pencil+ 4 for Maya", "modules")
                )
            for candidate in pencil_candidates:
                if candidate and os.path.isdir(candidate):
                    pencil_modules = candidate
                    break
            if pencil_modules:
                current_modules = env.get("MAYA_MODULE_PATH", "")
                normalized_modules = current_modules.lower().replace("/", "\\")
                if "pencil+ 4 for maya\\modules" not in normalized_modules:
                    env["MAYA_MODULE_PATH"] = (
                        current_modules + ";" + pencil_modules if current_modules else pencil_modules
                    )

        # 确保清除环境变量设置不被用户环境变量覆盖
        if self.clean_env:
            env["QT_QPA_PLATFORM"] = "offscreen"
            maya_dir = os.path.dirname(os.path.dirname(self.maya_path))
            qt_plugin_path = os.path.join(maya_dir, "bin", "platforms")
            if os.path.exists(qt_plugin_path):
                env["QT_QPA_PLATFORM_PLUGIN_PATH"] = qt_plugin_path
                env["QT_PLUGIN_PATH"] = os.path.join(maya_dir, "bin", "plugins")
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
            
            env["MAYA_SKIP_USERSETUPS"] = "1"
            env["MAYA_NO_INITIALIZE_USER_SETUP"] = "1"

        # GPU 加速渲染设置
        if self.gpu_accel:
            renderer_short = self._get_renderer_short_name().lower()
            if renderer_short == "redshift":
                env["REDSHIFT_ENABLE_GPU_RENDERING"] = "1"
            elif renderer_short == "arnold":
                env["ARNOLD_USE_GPU"] = "1"
            elif renderer_short == "vray":
                env["VRAY_USE_GPU"] = "1"
            elif renderer_short == "octane":
                env["OCTANE_USE_GPU"] = "1"
            # 通用 GPU 加速环境变量
            env["MAYA_GPU_RENDERING"] = "1"

        # 传统渲染层的场景：batch 默认以 Render Setup 模式启动，传统层会被整体
        # 忽略，渲染器直接报 "No render layers are marked as renderable" 中止。
        # 这个变量让 Maya 以传统渲染层模式启动（等价于首选项切「传统渲染层」）。
        layer_mode = self._resolve_render_layer_mode()
        if layer_mode == 'legacy':
            env["MAYA_ENABLE_LEGACY_RENDER_LAYERS"] = "1"
            self.log_updated.emit("场景使用传统渲染层，已启用 MAYA_ENABLE_LEGACY_RENDER_LAYERS", "DEBUG")

        if unresolved:
            self.log_updated.emit(
                "以下环境变量引用未解析，将按原值传递: " + "; ".join(unresolved),
                "WARNING",
            )

        return env

    def run(self):
        try:
            self.status_changed.emit(self.task_id, RenderStatus.RENDERING)
            self.log_updated.emit(
                f"开始渲染任务 {self.task_id}，共 {len(self.layer_frames)} 个渲染层",
                "INFO",
            )

            if self.show_env_log:
                if self.env_vars:
                    self.log_updated.emit(
                        f"加载自定义环境变量 {self.env_vars}",
                        "INFO",
                    )
                if self.plugins:
                    self.log_updated.emit(
                        f"加载自定义插件 {self.plugins}",
                        "INFO",
                    )

            success = self._render_all_layers()

            # 如果优先帧已完成，不发射finished信号（由主界面处理）
            if self._priority_frames_done:
                return

            if self.is_stopped:
                self.status_changed.emit(self.task_id, RenderStatus.STOPPED)
                self.finished.emit(False, f"任务 {self.task_id} 已停止")
            elif success:
                self.status_changed.emit(self.task_id, RenderStatus.COMPLETED)
                self.finished.emit(True, f"任务 {self.task_id} 渲染完成")
            elif self._timed_out:
                # 超时状态已在超时检测处发出，这里只发finished
                self.finished.emit(False, f"任务 {self.task_id} 渲染超时")
            else:
                self.status_changed.emit(self.task_id, RenderStatus.FAILED)
                self.finished.emit(False, f"任务 {self.task_id} 渲染失败")

        except Exception as exc:
            self.status_changed.emit(self.task_id, RenderStatus.FAILED)
            self.log_updated.emit(f"任务执行异常: {exc}", "ERROR")
            self.finished.emit(False, f"任务 {self.task_id} 执行异常: {exc}")
        finally:
            if self._temp_mel_script and os.path.exists(self._temp_mel_script):
                try:
                    os.unlink(self._temp_mel_script)
                except Exception:
                    pass
            if self._temp_persist_dir and os.path.isdir(self._temp_persist_dir):
                try:
                    shutil.rmtree(self._temp_persist_dir, ignore_errors=True)
                except Exception:
                    pass

    def _get_skip_existing_mel(self) -> str:
        """根据跳过渲染器设置获取跳过已存在帧的 MEL 命令"""
        renderer_short = self._get_renderer_short_name()
        
        if self.skip_renderer:
            full_to_short = {
                "V-Ray": "vray",
                "Arnold": "arnold",
                "Octane": "octane",
                "Maya Software": "sw",
                "Pencil+ 4 Line": "pencil4line",
                "Maya Hardware": "hw",
                "Maya Hardware 2.0": "hw2",
                "Redshift": "redshift",
                "RenderMan": "renderman",
                "Mental Ray": "mr",
                "IRay": "iray",
                "FinalRender": "fr",
            }
            renderer_short = full_to_short.get(self.skip_renderer, self.skip_renderer)
        
        node_name = self._renderer_skip_map.get(renderer_short, "defaultRenderGlobals")
        return f"setAttr {node_name}.skipExistingFrames 1"

    def _normalize_path(self, path: str) -> str:
        """统一路径斜杠方向为正斜杠"""
        return path.replace('\\', '/')

    def _resolve_output_template(self, output_path: str, file_path: str) -> str:
        """解析输出路径模板
        
        支持的占位符:
        - {dir}: 场景文件所在目录
        - {parent}: 上一级目录
        - {parent2}: 上上级目录
        - {parent3}: 上上上级目录
        - {name}: 文件名（不含扩展名）
        """
        if not self.output_template or not self.output_template_enabled:
            return output_path
        
        # 获取文件信息
        file_dir = os.path.dirname(file_path)
        file_name = os.path.splitext(os.path.basename(file_path))[0]
        
        # 计算各级父目录
        parent = os.path.dirname(file_dir)
        parent2 = os.path.dirname(parent)
        parent3 = os.path.dirname(parent2)
        
        # 替换占位符
        template = self.output_template
        template = template.replace('{dir}', file_dir)
        template = template.replace('{parent}', parent)
        template = template.replace('{parent2}', parent2)
        template = template.replace('{parent3}', parent3)
        template = template.replace('{name}', file_name)
        
        # 组合最终路径
        if output_path:
            result = os.path.join(output_path, template)
        else:
            result = template
        return self._normalize_path(result)

    def _render_all_layers(self) -> bool:
        for data in self.layer_frames.values():
            validate_layer_frames(data)
        if self.remaining_frames_override is not None:
            self.remaining_frames_override = [frame_number(f) for f in self.remaining_frames_override]
        total_layers = len(self.layer_frames)

        render_exe = self._normalize_path(os.path.join(os.path.dirname(self.maya_path), "Render.exe"))
        if not os.path.exists(render_exe):
            render_exe = self._normalize_path(self.maya_path)

        file_path = self._normalize_path(self.file_path)
        output_path = self._normalize_path(self.output_path) if self.output_path else None
        
        # 处理输出路径模板
        if self.output_template and self.output_template_enabled:
            output_path = self._resolve_output_template(output_path, file_path)
            self.log_updated.emit(f"解析后的输出路径: {output_path}", "DEBUG")

        self.log_updated.emit(f"Render.exe 路径: {render_exe}", "DEBUG")
        self.log_updated.emit(f"文件路径: {file_path}", "DEBUG")
        if self.renderer and self.renderer != "file_parser":
            self.log_updated.emit(f"渲染器: {self.renderer} ({self._get_renderer_short_name()})", "DEBUG")
        else:
            self.log_updated.emit("渲染器: 使用场景文件设置", "DEBUG")

        # 持久进程渲染：同一任务用 mayabatch.exe 加载场景一次，再连续执行所有渲染批次
        requires_integer_staging = any(
            data.get('renumber_frames') or any(
                isinstance(item['sample'], float) and not item['sample'].is_integer()
                for item in build_frame_plan(data)
            )
            for data in self.layer_frames.values()
        )
        if requires_integer_staging and (self.persistent_process_render or self.persistent_layer_render):
            self.log_updated.emit(
                "小数采样需要逐帧映射为整数输出编号，本任务自动使用安全的逐帧渲染模式",
                "WARNING",
            )
            self.persistent_process_render = False
            self.persistent_layer_render = False

        if self.persistent_process_render:
            mayabatch_exe = self._normalize_path(
                os.path.join(os.path.dirname(render_exe), "mayabatch.exe")
            )
            if os.path.exists(mayabatch_exe):
                return self._render_all_layers_persistent(
                    render_exe, mayabatch_exe, file_path, output_path
                )
            self.log_updated.emit(
                "未找到 mayabatch.exe，持久进程渲染回退为普通渲染模式",
                "WARNING",
            )
        
        # 如果不是分层渲染持久模式，先构建一次环境变量
        if not self.persistent_layer_render:
            env = self._build_render_environment()
            self.log_updated.emit(f"环境变量数量: {len(env)}", "DEBUG")
            self.log_updated.emit(f"QT_QPA_PLATFORM: {env.get('QT_QPA_PLATFORM', '未设置')}", "DEBUG")

        # 如果没有渲染层，使用默认渲染命令
        if not self.layer_frames:
            self.log_updated.emit("使用默认渲染命令（无渲染层设置）", "DEBUG")
            
            # 如果没有渲染层但启用了分层渲染持久，也要重新构建环境变量
            if self.persistent_layer_render:
                env = self._build_render_environment()
                self.log_updated.emit(f"环境变量数量: {len(env)}", "DEBUG")
                self.log_updated.emit(f"QT_QPA_PLATFORM: {env.get('QT_QPA_PLATFORM', '未设置')}", "DEBUG")
            
            cmd = [
                render_exe,
            ]

            # 只有设置了渲染器才添加 -r 参数
            if self.renderer and self.renderer != "file_parser":
                cmd.extend(["-r", self._get_renderer_short_name()])
                # Arnold 默认 verbosity 只出 WARNING，日志里一条逐帧进度都没有；
                # 提到 Info(2) 才会输出 "rendering image at" 和 "N% done"。
                # 参数名在本机 Arnold 6.2.1.1 的 Render --help 里确有，7.x 待验证，
                # 所以做成开关默认关闭，验证通过再打开
                if self.arnold_frame_progress and self._get_renderer_short_name() == "arnold":
                    cmd.extend(["-ai:lve", "2"])

            # 渲染线程数 - 紧跟渲染器后面
            renderer_short = self._get_renderer_short_name() if self.renderer and self.renderer != "file_parser" else ""
            self._append_thread_args(cmd, renderer_short)
            
            # Redshift GPU 设备选择 - 紧跟渲染器后面（MEL 数组格式）
            if self.gpu_accel and renderer_short == "redshift" and self.gpu_device:
                cmd.extend(["-gpu", f"{{{self.gpu_device}}}"])

            if output_path:
                cmd.extend(["-rd", output_path])

            # 项目路径（-proj）
            if self.project_path:
                cmd.extend(["-proj", self.project_path])

            # 跳过已存在帧 / 覆盖帧率：合并成一条 -preRender
            if self.skip_existing_frames and not self.skip_compatible_mode:
                # 不勾选兼容模式：使用 Maya 内置的 -skipExistingFrames（Maya 2018+ 支持）
                cmd.extend(["-skipExistingFrames", "1"])
            self._add_pre_render(cmd, renderer_short)

            if self.camera:
                cmd.extend(["-cam", self.camera])

            # 覆盖渲染尺寸
            if self.override_resolution:
                cmd.extend(["-x", str(self.resolution_width), "-y", str(self.resolution_height)])

            # 覆盖输出格式
            if self.override_format:
                cmd.extend(["-of", self.output_format])

            # 覆盖名称格式
            if self.override_name:
                if renderer_short != "redshift":
                    cmd.extend(["-fnc", self.name_format])

            cmd.append(file_path)

            self.log_updated.emit(f"执行命令: {' '.join(cmd)}", "DEBUG")

            if self.capture_output:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    universal_newlines=True,
                    encoding=CHILD_OUTPUT_ENCODING,
                    errors='replace',
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    env=env,
                )
                # 使用线程读取输出，避免阻塞主线程
                output_queue = queue.Queue()
                reader_stop_flag = threading.Event()
                
                def reader_thread():
                    try:
                        for line in self.process.stdout:
                            if reader_stop_flag.is_set():
                                break
                            output_queue.put(line)
                    except Exception:
                        pass
                    finally:
                        output_queue.put(None)  # 表示读取结束
                
                reader = threading.Thread(target=reader_thread, daemon=True)
                reader.start()
            else:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    env=env,
                )

            # 等待渲染完成
            task_start_time = time.time()
            frame_start_time = time.time()
            last_progress_emit_time = time.time()
            estimated_frame_time = None
            frames_completed = 0
            fallback_progress_interval = 5.0
            
            # 计算总帧数用于进度估算
            no_layer_total_frames = self.total_frames if self.total_frames > 0 else 1
            
            while self.process.poll() is None:
                if self.is_stopped:
                    if self.capture_output:
                        reader_stop_flag.set()
                    self.process.terminate()
                    return False
                if self.is_paused:
                    time.sleep(0.5)
                    continue

                # 超时检测（仅在超时可配置时启用）
                if self.timeout_per_frame > 0:
                    if self.capture_output:
                        # 捕获输出时，使用单帧超时（有帧输出时重置计时器）
                        if time.time() - frame_start_time > self.timeout_per_frame:
                            reader_stop_flag.set()
                            self.process.terminate()
                            self.process.wait(5)
                            self._timed_out = True
                            self.status_changed.emit(self.task_id, RenderStatus.TIMEOUT)
                            self.log_updated.emit("渲染超时", "ERROR")
                            return False
                    else:
                        # 不捕获输出时，使用任务总超时（基于进程启动时间）
                        if time.time() - task_start_time > self.timeout_per_frame:
                            self.process.terminate()
                            self.process.wait(5)
                            self._timed_out = True
                            self.status_changed.emit(self.task_id, RenderStatus.TIMEOUT)
                            self.log_updated.emit("渲染超时", "ERROR")
                            return False

                if self.capture_output:
                    # 非阻塞地从队列获取输出
                    try:
                        while True:
                            output = output_queue.get_nowait()
                            if output is None:
                                break
                            output = output.strip()
                            # 顺手收集 Maya 报的错，失败时用来定位真因
                            self._capture_error_line(output)
                            # 过滤掉无用的渲染器启动日志
                            should_emit = True
                            if "uses Arnold" in output or ".dll:" in output or output.startswith("#"):
                                should_emit = False  # 插件加载信息或 Python traceback
                            elif ((output.startswith("00:00:") or output.startswith("00:01:"))
                                  and not self._ARNOLD_FRAME_RE.search(output)
                                  and not self._ARNOLD_PERCENT_RE.search(output)):
                                # Arnold 的时间戳行：启动信息丢掉，但逐帧进度行要留下
                                should_emit = False
                            elif output == "" or output == "|":
                                should_emit = False  # 空行或分隔符
                            elif self._is_arnold_noise(output):
                                should_emit = False  # Arnold 详细度打开后的统计噪声
                            
                            if should_emit:
                                self.log_updated.emit(output, "INFO")
                            
                            # 当前帧的渲染百分比，和整体帧数进度分开显示
                            frame_percent = self._parse_frame_percent(output)
                            if frame_percent is not None:
                                self.frame_progress_updated.emit(frame_percent)
                            elif self._FRAME_DONE_RE.search(output):
                                self.frame_progress_updated.emit(100)

                            # Arnold 的日志里没有帧号，走独立计数
                            arnold_kind, arnold_value = self._parse_arnold_progress(output)
                            if arnold_kind == "frame":
                                self._arnold_frames_done += 1
                                self._arnold_frame_percent = 0
                                frame_start_time = time.time()
                                self.frame_progress_updated.emit(0)
                                done = max(self._arnold_frames_done - 1, 0)
                                progress = min(int((done / no_layer_total_frames) * 99), 99)
                                self.progress_updated.emit(max(progress, 1))
                                last_progress_emit_time = time.time()
                            elif arnold_kind == "percent":
                                self._arnold_frame_percent = arnold_value
                                done = max(self._arnold_frames_done - 1, 0) + arnold_value / 100.0
                                progress = min(int((done / no_layer_total_frames) * 99), 99)
                                self.progress_updated.emit(max(progress, 1))
                                last_progress_emit_time = time.time()

                            # 尝试解析帧号。Arnold 行已单独处理，这里要绕开，
                            # 否则它的 "5% done" 会被下面的 % done 模式误当成帧号 5
                            frame_match = None if arnold_kind else self._parse_frame_from_output(output)
                            if frame_match:
                                frame_start_time = time.time()
                                self.frame_progress_updated.emit(0)
                                current_frame = int(frame_match)
                                frames_completed += 1
                                elapsed = time.time() - task_start_time
                                if frames_completed > 0:
                                    estimated_frame_time = elapsed / frames_completed
                                progress = min(int((current_frame / no_layer_total_frames) * 99), 99)
                                self.progress_updated.emit(max(progress, 1))
                                last_progress_emit_time = time.time()
                            else:
                                # 没有匹配到帧号时，使用基于时间的估算进度
                                now = time.time()
                                if estimated_frame_time and estimated_frame_time > 0:
                                    elapsed_since_last = now - last_progress_emit_time
                                    if elapsed_since_last >= fallback_progress_interval:
                                        total_elapsed = now - task_start_time
                                        estimated_frames_done = min(total_elapsed / estimated_frame_time, no_layer_total_frames)
                                        progress = int((estimated_frames_done / no_layer_total_frames) * 99)
                                        self.progress_updated.emit(max(progress, 1))
                                        last_progress_emit_time = now
                                elif no_layer_total_frames == 1:
                                    # 单帧渲染，使用简单的线性估算（假设最多30秒）
                                    now = time.time()
                                    elapsed_since_last = now - last_progress_emit_time
                                    if elapsed_since_last >= fallback_progress_interval:
                                        total_elapsed = now - task_start_time
                                        progress = min(int((total_elapsed / 30.0) * 99), 99)
                                        self.progress_updated.emit(max(progress, 1))
                                        last_progress_emit_time = now
                    except queue.Empty:
                        pass

                time.sleep(self._poll_interval)

            # 等待读取线程结束并处理剩余输出
            if self.capture_output:
                reader_stop_flag.set()
                reader.join(timeout=2)
                try:
                    while True:
                        output = output_queue.get_nowait()
                        if output is None:
                            break
                        output = output.strip()
                        # 顺手收集 Maya 报的错，失败时用来定位真因
                        self._capture_error_line(output)
                        should_emit = True
                        if "uses Arnold" in output or ".dll:" in output or output.startswith("#"):
                            should_emit = False
                        elif ((output.startswith("00:00:") or output.startswith("00:01:"))
                              and not self._ARNOLD_FRAME_RE.search(output)
                              and not self._ARNOLD_PERCENT_RE.search(output)):
                            # Arnold 的时间戳行：启动信息丢掉，但逐帧进度行要留下
                            should_emit = False
                        elif output == "" or output == "|":
                            should_emit = False
                        if should_emit:
                            self.log_updated.emit(output, "INFO")
                except queue.Empty:
                    pass

            if self.process.returncode != 0:
                self.log_updated.emit(
                    f"渲染命令退出码: {self.process.returncode}",
                    "ERROR",
                )
                
                if self.process.returncode == 2:
                    self._emit_failure_diagnosis()
                
                elif abs(self.process.returncode) == 211:
                    self._emit_failure_diagnosis()
                
                return False

            return True

        # 按帧参数分组渲染层，或者启用分层渲染持久时每个层单独分组
        layer_groups = {}
        for layer_name, layer_info in self.layer_frames.items():
            if self.persistent_layer_render:
                # 分层渲染持久模式：每个层单独一组，使用层名和帧参数共同作为唯一键
                frame_key = (
                    layer_name,  # 添加层名作为键的一部分，确保每个层单独一组
                    layer_info.get('start_frame'),
                    layer_info.get('end_frame'),
                    layer_info.get('by_frame'),
                    tuple(layer_info.get('seq_frames', [])) if layer_info.get('seq_frames') else None,
                    tuple(layer_info.get('priority_frames', [])) if layer_info.get('priority_frames') else None,
                )
            else:
                # 正常模式：按帧参数分组
                frame_key = (
                    layer_info.get('start_frame'),
                    layer_info.get('end_frame'),
                    layer_info.get('by_frame'),
                    tuple(layer_info.get('seq_frames', [])) if layer_info.get('seq_frames') else None,
                    tuple(layer_info.get('priority_frames', [])) if layer_info.get('priority_frames') else None,
                )
            if frame_key not in layer_groups:
                layer_groups[frame_key] = []
            layer_groups[frame_key].append(layer_name)

        # 计算总组数（考虑优先级帧会被分成两次渲染）
        total_groups = 0
        for frame_key, layer_names in layer_groups.items():
            # 根据是否启用分层渲染持久来解包 frame_key
            if self.persistent_layer_render:
                # 分层渲染持久模式：frame_key 格式是 (layer_name, start_frame, end_frame, by_frame, seq_frames, priority_frames)
                layer_name, start_frame, end_frame, by_frame, seq_frames, priority_frames = frame_key
            else:
                # 正常模式：frame_key 格式是 (start_frame, end_frame, by_frame, seq_frames, priority_frames)
                start_frame, end_frame, by_frame, seq_frames, priority_frames = frame_key
            if priority_frames and not seq_frames:
                # 有优先级帧时，会分成优先帧和剩余帧两组
                total_groups += 2
            else:
                total_groups += 1
        
        group_index = 0
        priority_pending = set()

        for frame_key, layer_names in layer_groups.items():
            if self.is_stopped:
                return False

            while self.is_paused and not self.is_stopped:
                time.sleep(0.5)

            if self.is_stopped:
                return False

            # 分层渲染持久模式：每个分组都重新构建环境变量
            if self.persistent_layer_render:
                env = self._build_render_environment()
                self.log_updated.emit(f"环境变量数量: {len(env)}", "DEBUG")
                self.log_updated.emit(f"QT_QPA_PLATFORM: {env.get('QT_QPA_PLATFORM', '未设置')}", "DEBUG")
            
            # 根据是否启用分层渲染持久来解包 frame_key
            if self.persistent_layer_render:
                # 分层渲染持久模式：frame_key 格式是 (layer_name, start_frame, end_frame, by_frame, seq_frames, priority_frames)
                layer_name, start_frame, end_frame, by_frame, seq_frames, priority_frames = frame_key
            else:
                # 正常模式：frame_key 格式是 (start_frame, end_frame, by_frame, seq_frames, priority_frames)
                start_frame, end_frame, by_frame, seq_frames, priority_frames = frame_key
            layer_names_str = ','.join(layer_names)
            
            # 获取项目路径（优先级：任务属性 > 渲染层设置）
            project_path = self.project_path
            if not project_path:
                first_layer_name = layer_names[0]
                first_layer_info = self.layer_frames.get(first_layer_name, {})
                layer_proj = first_layer_info.get('project_path')
                project_path = layer_proj.replace('\\', '/') if layer_proj else None

            # 优先帧处理：先渲染优先帧，再渲染剩余帧
            if priority_frames and not seq_frames:
                remaining_frames = self._group_remaining_frames(start_frame, end_frame, by_frame, priority_frames)
                if self.remaining_frames_override is not None:
                    if not remaining_frames:
                        continue
                    self.log_updated.emit(f"继续渲染剩余帧: {remaining_frames}", "INFO")
                    if not self._render_frame_batch(layer_names_str, remaining_frames, output_path, render_exe, env, file_path, group_index, total_groups, project_path, is_remaining_frames=True):
                        return False
                    # 剩余帧渲完，这一层才算真正完成
                    self._emit_layer_status(layer_names, RenderStatus.COMPLETED)
                    group_index += 1
                    progress = int((group_index / total_groups) * 100)
                    self.progress_updated.emit(min(progress, 100))
                else:
                    # 正常流程：先渲染优先帧
                    if priority_frames:
                        priority_list = list(priority_frames)
                        priority_str = " ".join(str(f) for f in priority_list)
                        self.log_updated.emit(
                            f"正在渲染层 {layer_names_str} (优先帧: {priority_str})",
                            "INFO",
                        )
                        
                        # 优先帧渲染不需要添加跳过已存在帧的命令
                        if not self._render_frame_batch(layer_names_str, priority_list, output_path, render_exe, env, file_path, group_index, total_groups, project_path, is_remaining_frames=False):
                            return False
                        
                        # 只有优先帧时层还没渲完；没有剩余帧才算完成
                        if remaining_frames:
                            self._emit_layer_status(layer_names, RenderStatus.PRIORITY_COMPLETED)
                        else:
                            self._emit_layer_status(layer_names, RenderStatus.COMPLETED)
                        
                        group_index += 1
                        progress = int((group_index / total_groups) * 100)
                        self.progress_updated.emit(min(progress, 100))
                    
                    priority_pending.update(remaining_frames)
                continue

            if self.remaining_frames_override is not None:
                continue

            self.current_layer = layer_names_str
            self.layer_changed.emit(layer_names_str, group_index, total_groups)
            
            if seq_frames:
                self.log_updated.emit(
                    f"正在渲染层 {layer_names_str} (间断帧: {seq_frames})",
                    "INFO",
                )
            else:
                self.log_updated.emit(
                    f"正在渲染层 {layer_names_str} (帧 {start_frame} - {end_frame}, 步长: {by_frame})",
                    "INFO",
                )

            first_info = self.layer_frames.get(layer_names[0], {}) if layer_names else {}
            normal_plan = build_frame_plan(first_info) if first_info else []
            requires_staged_numbering = bool(first_info.get('renumber_frames')) or any(
                isinstance(p['sample'], float) and not p['sample'].is_integer()
                for p in normal_plan
            )
            if requires_staged_numbering:
                output_map = {str(p['sample']): p['output'] for p in normal_plan}
                sample_list = [p['sample'] for p in normal_plan]
                if not self._render_decimal_frames_staged(
                        sample_list, layer_names_str, output_path, render_exe, env,
                        file_path, project_path, output_map):
                    return False
                self._emit_layer_status(layer_names, RenderStatus.COMPLETED)
                group_index += 1
                self.progress_updated.emit(min(int((group_index / max(1, total_groups)) * 100), 100))
                continue

            cmd = [
                render_exe,
            ]

            # 只有设置了渲染器才添加 -r 参数
            if self.renderer and self.renderer != "file_parser":
                cmd.extend(["-r", self._get_renderer_short_name()])
                # Arnold 默认 verbosity 只出 WARNING，日志里一条逐帧进度都没有；
                # 提到 Info(2) 才会输出 "rendering image at" 和 "N% done"。
                # 参数名在本机 Arnold 6.2.1.1 的 Render --help 里确有，7.x 待验证，
                # 所以做成开关默认关闭，验证通过再打开
                if self.arnold_frame_progress and self._get_renderer_short_name() == "arnold":
                    cmd.extend(["-ai:lve", "2"])

            # 渲染线程数 - 紧跟渲染器后面
            renderer_short = self._get_renderer_short_name() if self.renderer and self.renderer != "file_parser" else ""
            self._append_thread_args(cmd, renderer_short)
            
            # Redshift GPU 设备选择 - 紧跟渲染器后面（MEL 数组格式）
            if self.gpu_accel and renderer_short == "redshift" and self.gpu_device:
                cmd.extend(["-gpu", f"{{{self.gpu_device}}}"])

            if output_path:
                cmd.extend(["-rd", output_path])
            
            if layer_names_str:
                cmd.extend([
                    "-rl",
                    layer_names_str,
                ])
            
            # 项目路径（-proj）（优先级：任务属性 > 渲染层设置）
            effective_project_path = self.project_path
            if not effective_project_path:
                # 从当前渲染组的第一个层获取项目路径
                first_layer_name = layer_names[0]
                first_layer_info = self.layer_frames.get(first_layer_name, {})
                layer_proj = first_layer_info.get('project_path')
                effective_project_path = layer_proj.replace('\\', '/') if layer_proj else None
            if effective_project_path:
                cmd.extend(["-proj", effective_project_path])
            
            # 间断帧优先（Arnold -seq 参数）
            if seq_frames and self.renderer and self._get_renderer_short_name() == "arnold":
                seq_str = " ".join(str(f) for f in seq_frames)
                cmd.extend(["-seq", seq_str])
            # 只有设置了帧参数才添加 -s -e -b
            elif start_frame is not None and end_frame is not None and by_frame is not None:
                if str(start_frame) != "" and str(end_frame) != "" and str(by_frame) != "":
                    cmd.extend([
                        "-s", str(start_frame),
                        "-e", str(end_frame),
                        "-b", str(by_frame),
                    ])
                    has_decimal_sample = any(
                        isinstance(v, float) and not v.is_integer()
                        for v in (start_frame, end_frame, by_frame)
                    )
                    if has_decimal_sample and renderer_short in ("redshift", "sw", "software"):
                        first_info = self.layer_frames.get(layer_names[0], {}) if layer_names else {}
                        plan = build_frame_plan(first_info) if first_info else []
                        first_output = plan[0]['output'] if plan else 1
                        output_step = frame_number(first_info.get('output_by_frame', 1)) if first_info else 1
                        cmd.extend(["-rfs", str(first_output), "-rfb", str(output_step)])

            # 跳过已存在帧 / 覆盖帧率：合并成一条 -preRender
            if self.skip_existing_frames and not self.skip_compatible_mode:
                # 不勾选兼容模式：使用 Maya 内置的 -skipExistingFrames
                cmd.extend(["-skipExistingFrames", "1"])
            self._add_pre_render(cmd, renderer_short)

            if self.camera:
                cmd.extend(["-cam", self.camera])

            # 覆盖渲染尺寸
            if self.override_resolution:
                cmd.extend(["-x", str(self.resolution_width), "-y", str(self.resolution_height)])

            # 覆盖输出格式
            if self.override_format:
                cmd.extend(["-of", self.output_format])

            # 覆盖名称格式
            if self.override_name:
                if renderer_short != "redshift":
                    cmd.extend(["-fnc", self.name_format])

            cmd.append(file_path)

            self.log_updated.emit(f"执行命令: {' '.join(cmd)}", "DEBUG")
            
            if self.capture_output:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    universal_newlines=True,
                    encoding=CHILD_OUTPUT_ENCODING,
                    errors='replace',
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    env=env,
                )
                # 使用线程读取输出，避免阻塞主线程
                self._output_queue = queue.Queue()
                self._reader_stop_flag = threading.Event()
                
                def reader_thread():
                    try:
                        for line in self.process.stdout:
                            if self._reader_stop_flag.is_set():
                                break
                            self._output_queue.put(line)
                    except Exception:
                        pass
                    finally:
                        self._output_queue.put(None)
                
                self._reader_thread = threading.Thread(target=reader_thread, daemon=True)
                self._reader_thread.start()
            else:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    env=env,
                )

            if self.capture_output:
                start_time = time.time()
                # 等待进程启动，最多 10 秒
                while time.time() - start_time < 10:
                    if self.is_stopped:
                        self._reader_stop_flag.set()
                        self.process.terminate()
                        return False
                    if self.process.poll() is not None:
                        break
                    # 非阻塞地从队列获取输出
                    try:
                        while True:
                            line = self._output_queue.get_nowait()
                            if line is None:
                                break
                            line_stripped = line.strip()
                            # 顺手收集 Maya 报的错，失败时用来定位真因
                            self._capture_error_line(line_stripped)
                            should_emit = True
                            if "uses Arnold" in line_stripped or ".dll:" in line_stripped or line_stripped.startswith("#"):
                                should_emit = False
                            elif line_stripped.startswith("00:00:") or line_stripped.startswith("00:01:"):
                                should_emit = False
                            elif line_stripped == "" or line_stripped == "|":
                                should_emit = False
                            if should_emit:
                                self.log_updated.emit(line_stripped, "INFO")
                    except queue.Empty:
                        pass
                    time.sleep(self._poll_interval)

                if self.process.poll() is not None:
                    # 进程提前退出，处理剩余输出
                    self._reader_stop_flag.set()
                    self._reader_thread.join(timeout=2)
                    try:
                        while True:
                            line = self._output_queue.get_nowait()
                            if line is None:
                                break
                            line_stripped = line.strip()
                            # 顺手收集 Maya 报的错，失败时用来定位真因
                            self._capture_error_line(line_stripped)
                            should_emit = True
                            if "uses Arnold" in line_stripped or ".dll:" in line_stripped or line_stripped.startswith("#"):
                                should_emit = False
                            elif line_stripped.startswith("00:00:") or line_stripped.startswith("00:01:"):
                                should_emit = False
                            elif line_stripped == "" or line_stripped == "|":
                                should_emit = False
                            if should_emit:
                                self.log_updated.emit(line_stripped, "INFO")
                    except queue.Empty:
                        pass

                    if self.process.returncode == 0:
                        self.log_updated.emit("渲染完成", "SUCCESS")
                    else:
                        if abs(self.process.returncode) == 211:
                            self.log_updated.emit("进程提前退出，退出码: {}".format(self.process.returncode), "ERROR")
                            self._emit_failure_diagnosis()
                        return False
                    # 这一组在启动窗口内就渲完了，要继续下一组。
                    # 原来这里直接 return True，多组场景下后面的层会被整个跳过
                    self._emit_layer_status(layer_names, RenderStatus.COMPLETED)
                    group_index += 1
                    self.progress_updated.emit(min(int((group_index / total_groups) * 100), 100))
                    continue
            else:
                # 不捕获输出时，简单等待进程启动
                time.sleep(2)
                if self.process.poll() is not None:
                    if self.process.returncode == 0:
                        self.log_updated.emit("渲染完成", "SUCCESS")
                    else:
                        self.log_updated.emit(f"进程提前退出，退出码: {self.process.returncode}", "ERROR")
                        return False
                    self._emit_layer_status(layer_names, RenderStatus.COMPLETED)
                    group_index += 1
                    self.progress_updated.emit(min(int((group_index / total_groups) * 100), 100))
                    continue

            # 计算总帧数（只有当帧参数有效时才计算）
            try:
                if seq_frames:
                    calc_total = len(seq_frames)
                elif priority_frames:
                    calc_total = len(priority_frames)
                else:
                    sf = int(start_frame) if start_frame is not None and str(start_frame) != "" else None
                    ef = int(end_frame) if end_frame is not None and str(end_frame) != "" else None
                    bf = float(by_frame) if by_frame is not None and str(by_frame) != "" else None
                    if sf is not None and ef is not None and bf is not None and bf > 0:
                        calc_total = int((ef - sf) / bf) + 1
                    else:
                        calc_total = 1
            except (ValueError, TypeError, ZeroDivisionError):
                calc_total = 1

            success = self._monitor_single_layer(
                {'start_frame': start_frame, 'end_frame': end_frame, 'by_frame': by_frame, 'seq_frames': seq_frames, 'total_frames': calc_total, 'layers': len(layer_names)},
                group_index,
                total_groups,
            )
            if not success:
                return False

            # 这一组的层全部渲完，逐层打完成标记
            self._emit_layer_status(layer_names, RenderStatus.COMPLETED)
            group_index += 1
            progress = int((group_index / total_groups) * 100)
            self.progress_updated.emit(min(progress, 100))

        if priority_pending:
            self._priority_frames_done = True
            self.priority_frames_completed.emit(self.task_id, sorted(priority_pending))
        return True

    def _group_remaining_frames(self, start, end, step, priority):
        # 持久化列表为各组并集，续渲时按本组范围、步长和优先帧还原。
        frames = self._persistent_frames_from_range(start, end, step)
        excluded = set(priority)
        pending = self.remaining_frames_override
        allowed = set(pending) if pending is not None else None
        return [f for f in frames if f not in excluded and (allowed is None or f in allowed)]

    def _render_decimal_frames_staged(
            self, frames, layer_names_str, output_path, render_exe, env,
            file_path, project_path, frame_output_map=None):
        """逐采样帧渲染到暂存目录，再移动为连续整数输出编号。"""
        from .dist_render import _stage_rendered_frame, _find_frame_files
        if not frames:
            return True
        frame_output_map = frame_output_map or {}
        renderer_short = self._get_renderer_short_name() if self.renderer and self.renderer != "file_parser" else ""
        for sample in frames:
            if self.is_stopped:
                return False
            while self.is_paused and not self.is_stopped:
                time.sleep(0.5)
            output_frame = frame_output_map.get(str(sample), frame_output_map.get(sample))
            if output_frame is None:
                output_frame = sample if float(sample).is_integer() else int(round(float(sample)))
            if self.skip_existing_frames and _find_frame_files(
                    output_path, os.path.basename(file_path),
                    layer_names_str.split(',')[0] if layer_names_str else '', output_frame):
                self.log_updated.emit(f"跳过已存在整数编号帧: {output_frame}", "INFO")
                continue
            if output_path:
                os.makedirs(output_path, exist_ok=True)
            stage_dir = tempfile.mkdtemp(prefix='maya_local_frame_stage_', dir=output_path or None)
            try:
                cmd = [render_exe]
                if renderer_short:
                    cmd.extend(["-r", renderer_short])
                self._append_thread_args(cmd, renderer_short)
                if self.gpu_accel and renderer_short == "redshift" and self.gpu_device:
                    cmd.extend(["-gpu", "{" + self.gpu_device + "}"])
                cmd.extend(["-rd", stage_dir])
                if layer_names_str:
                    cmd.extend(["-rl", layer_names_str])
                if project_path:
                    cmd.extend(["-proj", project_path])
                cmd.extend(["-s", str(sample), "-e", str(sample), "-b", "1"])
                if self.camera:
                    cmd.extend(["-cam", self.camera])
                if self.override_resolution:
                    cmd.extend(["-x", str(self.resolution_width), "-y", str(self.resolution_height)])
                if self.override_format:
                    cmd.extend(["-of", self.output_format])
                if self.override_name and renderer_short != "redshift":
                    cmd.extend(["-fnc", self.name_format])
                cmd.append(file_path)
                self.log_updated.emit(f"小数采样 {sample} -> 输出编号 {output_frame}", "INFO")
                self.process = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                    env=env)
                while self.process.poll() is None:
                    if self.is_stopped:
                        self.process.kill()
                        self.process.wait()
                        return False
                    time.sleep(0.5)
                if self.process.returncode != 0:
                    self.log_updated.emit(f"小数采样帧 {sample} 渲染失败，退出码 {self.process.returncode}", "ERROR")
                    return False
                target = _stage_rendered_frame(stage_dir, output_path, output_frame)
                self.log_updated.emit(f"已输出整数编号文件: {target}", "SUCCESS")
            finally:
                shutil.rmtree(stage_dir, ignore_errors=True)
        return True

    # ===================== 持久进程渲染 =====================
    @staticmethod
    def _persistent_frames_from_range(start_frame, end_frame, by_frame):
        frames = []
        try:
            if start_frame is None or end_frame is None or by_frame is None:
                return frames
            if str(start_frame) == "" or str(end_frame) == "" or str(by_frame) == "":
                return frames
            return sample_frames(start_frame, end_frame, by_frame)
        except (ValueError, TypeError, ZeroDivisionError):
            return []
        return frames

    def _persistent_make_command(
        self,
        render_exe,
        renderer_short,
        output_path,
        layer_names_str,
        project_path,
        frame_args,
        file_path,
        skip_existing=False,
        force_skip=False,
    ):
        """按现有 Render.exe 命令行规则构造一条渲染命令。"""
        cmd = [render_exe]
        if self.renderer and self.renderer != "file_parser":
            cmd.extend(["-r", renderer_short])
            if self.arnold_frame_progress and renderer_short == "arnold":
                cmd.extend(["-ai:lve", "2"])
        self._append_thread_args(cmd, renderer_short)
        if self.gpu_accel and renderer_short == "redshift" and self.gpu_device:
            cmd.extend(["-gpu", "{" + self.gpu_device + "}"])
        if output_path:
            cmd.extend(["-rd", output_path])
        if layer_names_str:
            cmd.extend(["-rl", layer_names_str])
        if project_path:
            cmd.extend(["-proj", project_path])
        if frame_args:
            cmd.extend(frame_args)
        # 剩余帧（如整段范围内的优先帧已渲过）必须带跳帧，否则会把已渲过的帧重渲一遍；
        # 与普通渲染路径保持一致：非兼容模式用内置参数，兼容模式走 -preRender 的 MEL
        if (skip_existing or force_skip) and not self.skip_compatible_mode:
            cmd.extend(["-skipExistingFrames", "1"])
        self._add_pre_render(cmd, renderer_short, force_skip=force_skip)
        if self.camera:
            cmd.extend(["-cam", self.camera])
        if self.override_resolution:
            cmd.extend(["-x", str(self.resolution_width), "-y", str(self.resolution_height)])
        if self.override_format:
            cmd.extend(["-of", self.output_format])
        if self.override_name and renderer_short != "redshift":
            cmd.extend(["-fnc", self.name_format])
        cmd.append(file_path)
        return cmd

    def _persistent_add_batch_specs(
        self,
        specs,
        render_exe,
        renderer_short,
        output_path,
        layer_names,
        layer_str,
        project_path,
        file_path,
        frames,
        kind,
        group_index,
        total_groups,
        layer_status=None,
        priority_remaining=None,
        normal_frame_args=None,
    ):
        """把一个渲染批次（可能拆成多条 Render 命令）追加到 specs。"""
        frames_sorted = sorted(set(int(f) for f in frames))
        if not frames_sorted:
            return
        batch = []
        if kind == "priority":
            if renderer_short == "arnold":
                cmd = self._persistent_make_command(
                    render_exe,
                    renderer_short,
                    output_path,
                    layer_str,
                    project_path,
                    ["-seq", " ".join(str(f) for f in frames_sorted)],
                    file_path,
                    skip_existing=self.skip_existing_frames,
                )
                batch.append({"cmd": cmd, "frames": frames_sorted})
            else:
                for f in frames_sorted:
                    cmd = self._persistent_make_command(
                        render_exe,
                        renderer_short,
                        output_path,
                        layer_str,
                        project_path,
                        ["-s", str(f), "-e", str(f), "-b", "1"],
                        file_path,
                        skip_existing=self.skip_existing_frames,
                    )
                    batch.append({"cmd": cmd, "frames": [f]})
        elif kind == "remaining":
            if renderer_short == "arnold":
                cmd = self._persistent_make_command(
                    render_exe,
                    renderer_short,
                    output_path,
                    layer_str,
                    project_path,
                    ["-seq", " ".join(str(f) for f in frames_sorted)],
                    file_path,
                    skip_existing=self.skip_existing_frames,
                )
                batch.append({"cmd": cmd, "frames": frames_sorted})
            else:
                sf = frames_sorted[0]
                ef = frames_sorted[-1]
                by = 1
                if len(frames_sorted) > 1:
                    diffs = {
                        frames_sorted[i + 1] - frames_sorted[i]
                        for i in range(len(frames_sorted) - 1)
                    }
                    if len(diffs) == 1:
                        by = next(iter(diffs))
                cmd = self._persistent_make_command(
                    render_exe,
                    renderer_short,
                    output_path,
                    layer_str,
                    project_path,
                    ["-s", str(sf), "-e", str(ef), "-b", str(by)],
                    file_path,
                    skip_existing=False,
                    force_skip=True,
                )
                batch.append({"cmd": cmd, "frames": frames_sorted})
        else:
            frame_args = list(normal_frame_args) if normal_frame_args else []
            cmd = self._persistent_make_command(
                render_exe,
                renderer_short,
                output_path,
                layer_str,
                project_path,
                frame_args,
                file_path,
                skip_existing=self.skip_existing_frames,
            )
            batch.append({"cmd": cmd, "frames": frames_sorted})
        for i, item in enumerate(batch):
            is_last = (i == len(batch) - 1)
            specs.append(
                {
                    "cmd": item["cmd"],
                    "frames": item["frames"],
                    "layer_names": list(layer_names),
                    "layer_str": layer_str,
                    "kind": kind,
                    "group_index": group_index,
                    "total_groups": total_groups,
                    "layer_status": layer_status if is_last else None,
                    "priority_remaining": priority_remaining if is_last else None,
                }
            )

    @staticmethod
    def _persistent_extract_body(output):
        """从 Render.exe -test 输出里提取 proc renderIt 的 MEL 主体。"""
        try:
            match = re.search(r"proc\s+renderIt\s*\([^)]*\)\s*\{", output)
            if not match:
                return ""
            start = match.end()
            main_pos = output.find("// Main part", start)
            if main_pos < 0:
                main_pos = len(output)
            end = output.rfind("}", start, main_pos)
            if end < 0:
                return ""
            body = output[start:end]
            # 不同渲染器的渲染入口不同：
            # Maya Software / Arnold 等为 mayaBatchRenderProcedure；
            # Redshift 为 redshiftBatchRender；其它插件渲染器也可能有自己的 *BatchRender。
            body_lower = (body or "").lower()
            if not body.strip() or (
                "batchrender" not in body_lower and "renderwindow" not in body_lower
            ):
                return ""
            return body.strip()
        except Exception:
            return ""

    def _persistent_write_files(self, tmpdir, file_path, project_path, bodies):
        """写持久渲染的 payload、wrapper 脚本和启动 MEL。"""
        payload_path = os.path.join(tmpdir, "payload.json")
        wrapper_path = os.path.join(tmpdir, "wrapper.py")
        bootstrap_path = os.path.join(tmpdir, "run.mel")
        payload = {
            "file": file_path,
            "project": project_path or "",
            "bodies": bodies,
        }
        with open(payload_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        wrapper_template = r'''# -*- coding: utf-8 -*-
from __future__ import print_function
import io, json, os, re, sys, traceback

PAYLOAD_PATH = __PAYLOAD_PATH__

def _pout(msg):
    sys.stdout.write(str(msg) + "\n")
    sys.stdout.flush()

def _ps(s):
    if sys.version_info[0] < 3 and isinstance(s, unicode):
        return s.encode("utf-8")
    return s

try:
    import maya.cmds as _cmds
    import maya.mel as _mel
    with io.open(PAYLOAD_PATH, encoding="utf-8") as _f:
        _data = json.load(_f)
    _pout("[PERSIST_LOAD_BEGIN]")
    _proj = _ps(_data.get("project") or "")
    if _proj:
        _cmds.workspace(_proj, openWorkspace=True)
    # Preload plugins referenced by renderer MEL (e.g. Arnold, Pencil4) before
    # opening the scene; persistent mayabatch starts with -noAutoloadPlugins.
    # Render.exe -test may put loadPlugin on a shared line with other commands
    # (e.g. string $opt=""; ...; loadPlugin -quiet mtoa;;), so search the whole body.
    for _pre_body in _data.get("bodies", []):
        for _pre_cmd in re.findall(r'loadPlugin\b[^;\r\n]*', _pre_body or ''):
            try:
                _mel.eval(_ps(_pre_cmd))
            except Exception:
                pass
    # Alembic references need AbcImport loaded before the scene opens; under
    # -noAutoloadPlugins they would fail with "Invalid file type specified: Alembic".
    # NOTE: keep this wrapper ASCII-only -- Maya reads it with the locale codec.
    for _abc_plugin in ("AbcImport", "AbcExport"):
        try:
            _cmds.loadPlugin(_abc_plugin, quiet=True)
        except Exception:
            pass

    def _force_arnold_render_type():
        # Scenes saved with Arnold renderType = Export ASS (1) or Export ASS + kick (2)
        # only export .ass files and never write images; batch render must force Render(0).
        try:
            if not _cmds.objExists("defaultArnoldRenderOptions"):
                return
            if int(_cmds.getAttr("defaultArnoldRenderOptions.renderType")) == 0:
                return
            _cmds.setAttr("defaultArnoldRenderOptions.renderType", 0)
            _pout("Arnold renderType forced to Render(0) for batch render")
        except Exception:
            pass
    _cmds.file(_ps(_data["file"]), open=True, force=True)
    _pout("[PERSIST_LOAD_END]")
    for _i, _body in enumerate(_data.get("bodies", [])):
        _force_arnold_render_type()
        _pout("[PERSIST_BATCH_BEGIN:%d]" % _i)
        try:
            _mel.eval(_ps(_body))
            _pout("[PERSIST_BATCH_END:%d:0]" % _i)
        except Exception:
            traceback.print_exc()
            sys.stdout.flush()
            _pout("[PERSIST_EXCEPTION] " + traceback.format_exc().encode("ascii", "backslashreplace").decode("ascii"))
            _pout("[PERSIST_BATCH_END:%d:1]" % _i)
            raise
    _pout("[PERSIST_ALL_DONE]")
    _mel.eval("quit -abort -force -exitCode 0")
except Exception:
    traceback.print_exc()
    sys.stdout.flush()
    _pout("[PERSIST_EXCEPTION] " + traceback.format_exc().encode("ascii", "backslashreplace").decode("ascii"))
    _pout("[PERSIST_FATAL]")
    try:
        import maya.mel as _mel2
        _mel2.eval("quit -abort -force -exitCode 1")
    except Exception:
        pass
'''
        payload_literal = repr(payload_path.replace("\\", "/"))
        with open(wrapper_path, "w", encoding="utf-8") as f:
            f.write(wrapper_template.replace("__PAYLOAD_PATH__", payload_literal))
        wp = wrapper_path.replace("\\", "/")
        # wrapper.py 是 UTF-8 写的，Maya 内建 open() 会用系统本地编码（中文机是 gbk）读，
        # 只要文件里有一个非 ASCII 字符就抛 UnicodeDecodeError。用 io.open 显式指定编码。
        bootstrap = (
            'python("exec(compile(__import__(\'io\').open(r\'%s\', encoding=\'utf-8\').read(),'
            ' r\'%s\', \'exec\'))");'
            % (wp, wp)
        )
        with open(bootstrap_path, "w", encoding="utf-8") as f:
            f.write(bootstrap)
        return bootstrap_path

    _IMAGE_EXT_RE = re.compile(
        r'\.(?:exr|png|jpe?g|tiff?|iff|tga|bmp|hdr|dpx|sgi|rgb|pic|psd|rla|cin|webp)$',
        re.I,
    )

    def _dump_output_dir(self, output_path, limit=10):
        """出图校验失败时列出输出目录的真实内容。

        用来区分两种情况：目录里什么都没有（真的没出图），还是目录里有图但
        文件名/子目录和预期不一致（校验规则误判）。
        """
        if not output_path:
            return
        if not os.path.isdir(output_path):
            self.log_updated.emit("诊断: 输出目录不存在 -> %s" % output_path, "WARNING")
            return
        found = []
        for root, _, files in os.walk(output_path):
            for name in files:
                if self._IMAGE_EXT_RE.search(name):
                    found.append(os.path.join(root, name))
                    if len(found) >= limit:
                        break
            if len(found) >= limit:
                break
        if not found:
            self.log_updated.emit(
                "诊断: 输出目录里没有任何图片文件 -> %s" % output_path, "WARNING")
        else:
            self.log_updated.emit(
                "诊断: 输出目录里已有的图片（前 %d 个）: %s"
                % (len(found), "; ".join(found)), "WARNING")

    def _persistent_missing_outputs(self, spec, output_path):
        """返回单个批次规格的 (缺失帧列表, 期望帧总数)。"""
        if not output_path:
            return [], 0
        frames = sorted(set(int(f) for f in (spec.get("frames") or [])))
        if not frames:
            return [], 0
        layers = [n for n in (spec.get("layer_names") or []) if n]
        if not layers:
            layers = [n.strip() for n in (spec.get("layer_str") or "").split(",") if n.strip()]
        if not layers:
            return [], 0
        from .dist_render import _find_frame_files
        file_name = os.path.basename(self.file_path)
        # 遇到认不出的命名规则时，单层任务可以退回按帧号匹配，但必须确认文件名
        # 跟这个场景或这个层有关：输出目录里往往还躺着其他层的图（如 BG.Beauty.0101.exr），
        # 只按帧号匹配会把别的层当成自己渲出来的，反而掩盖真正的缺帧。
        single_layer = len(self.layer_frames or {}) <= 1
        scene_base = os.path.splitext(file_name)[0].casefold()
        name_tokens = []
        for layer_name in layers:
            name_tokens.append(layer_name.casefold())
            stripped = re.sub(r'^rs_', '', layer_name, flags=re.I)
            if stripped and stripped.casefold() != layer_name.casefold():
                name_tokens.append(stripped.casefold())
        expected = 0
        missing = []
        fallback_hits = []
        for layer_name in layers:
            for frame in frames:
                expected += 1
                hits = _find_frame_files(output_path, file_name, layer_name, frame)
                if not hits and single_layer:
                    for candidate in _find_frame_files(output_path, file_name, "", frame):
                        base = os.path.basename(candidate).casefold()
                        if scene_base in base or any(t in base for t in name_tokens):
                            hits = [candidate]
                            break
                    if hits:
                        fallback_hits.append(hits[0])
                if not hits:
                    missing.append((layer_name, frame))
        if fallback_hits:
            self.log_updated.emit(
                "出图校验: 文件名里不含渲染层名，已按帧号匹配到 %d 个文件（例: %s）"
                % (len(fallback_hits), os.path.basename(fallback_hits[0])),
                "WARNING",
            )
        return missing, expected

    def _persistent_verify_outputs(self, specs, output_path):
        """校验持久进程渲染出的每一帧图片是否真的存在。

        渲染器插件未在打开场景前加载、渲染设置损坏等情况可能让 Maya 只打印
        "Exporting ..." 就返回成功，MEL 不抛异常但没有任何图片。这里做实际文件校验，
        避免把没有出图的任务误报为完成、渲染耗时也显示成假的很短时间。
        """
        if not output_path:
            return True
        expected = 0
        missing = []
        for spec in specs:
            spec_missing, spec_expected = self._persistent_missing_outputs(spec, output_path)
            expected += spec_expected
            missing.extend(spec_missing)
        if expected and missing:
            sample = ", ".join("%s:%s" % (layer_name or "-", frame)
                               for layer_name, frame in missing[:12])
            self.log_updated.emit(
                "持久进程: 渲染结束但缺少输出文件 %d/%d（%s）。"
                "常见原因是渲染器插件未在打开场景前加载或场景渲染设置无效"
                % (len(missing), expected, sample),
                "ERROR",
            )
            self._dump_output_dir(output_path)
            return False
        return True

    def _render_all_layers_persistent(self, render_exe, mayabatch_exe, file_path, output_path):
        """持久进程渲染：构建批次清单，用 mayabatch 加载一次场景后连续执行。"""
        renderer_short = (
            self._get_renderer_short_name()
            if self.renderer and self.renderer != "file_parser"
            else ""
        )
        specs = []
        if not self.layer_frames:
            total_groups = 1
            cmd = self._persistent_make_command(
                render_exe,
                renderer_short,
                output_path,
                "",
                self.project_path,
                [],
                file_path,
                skip_existing=self.skip_existing_frames,
            )
            specs.append(
                {
                    "cmd": cmd,
                    "frames": [],
                    "layer_names": [],
                    "layer_str": "",
                    "kind": "simple",
                    "group_index": 1,
                    "total_groups": 1,
                    "layer_status": None,
                    "priority_remaining": None,
                }
            )
        else:
            layer_groups = {}
            for layer_name, layer_info in self.layer_frames.items():
                if self.persistent_layer_render:
                    frame_key = (
                        layer_name,
                        layer_info.get("start_frame"),
                        layer_info.get("end_frame"),
                        layer_info.get("by_frame"),
                        tuple(layer_info.get("seq_frames", []))
                        if layer_info.get("seq_frames")
                        else None,
                        tuple(layer_info.get("priority_frames", []))
                        if layer_info.get("priority_frames")
                        else None,
                    )
                else:
                    frame_key = (
                        layer_info.get("start_frame"),
                        layer_info.get("end_frame"),
                        layer_info.get("by_frame"),
                        tuple(layer_info.get("seq_frames", []))
                        if layer_info.get("seq_frames")
                        else None,
                        tuple(layer_info.get("priority_frames", []))
                        if layer_info.get("priority_frames")
                        else None,
                    )
                layer_groups.setdefault(frame_key, []).append(layer_name)

            total_groups = 0
            for frame_key in layer_groups:
                if self.persistent_layer_render:
                    _, _, _, _, seq_frames, priority_frames = frame_key
                else:
                    _, _, _, seq_frames, priority_frames = frame_key
                total_groups += 2 if (priority_frames and not seq_frames) else 1

            group_index = 0
            for frame_key, layer_names in layer_groups.items():
                if self.is_stopped:
                    return False
                if self.persistent_layer_render:
                    layer_name, start_frame, end_frame, by_frame, seq_frames, priority_frames = frame_key
                    layer_names = [layer_name]
                else:
                    start_frame, end_frame, by_frame, seq_frames, priority_frames = frame_key
                layer_str = ",".join(layer_names)
                project_path = self.project_path
                if not project_path:
                    first_info = self.layer_frames.get(layer_names[0], {})
                    layer_proj = first_info.get("project_path")
                    project_path = layer_proj.replace("\\", "/") if layer_proj else None

                if priority_frames and not seq_frames:
                    remaining_frames = self._group_remaining_frames(start_frame, end_frame, by_frame, priority_frames)
                    if self.remaining_frames_override is not None:
                        if not remaining_frames:
                            continue
                        group_index += 1
                        self._persistent_add_batch_specs(
                            specs,
                            render_exe,
                            renderer_short,
                            output_path,
                            layer_names,
                            layer_str,
                            project_path,
                            file_path,
                            remaining_frames,
                            "remaining",
                            group_index,
                            total_groups,
                            layer_status=RenderStatus.COMPLETED,
                        )
                    else:
                        group_index += 1
                        layer_status = (
                            RenderStatus.PRIORITY_COMPLETED
                            if remaining_frames
                            else RenderStatus.COMPLETED
                        )
                        self._persistent_add_batch_specs(
                            specs,
                            render_exe,
                            renderer_short,
                            output_path,
                            layer_names,
                            layer_str,
                            project_path,
                            file_path,
                            list(priority_frames),
                            "priority",
                            group_index,
                            total_groups,
                            layer_status=layer_status,
                            priority_remaining=(list(remaining_frames) if remaining_frames else None),
                        )
                    continue

                if self.remaining_frames_override is not None:
                    continue
                group_index += 1
                normal_frame_args = []
                if seq_frames:
                    batch_frames = [int(f) for f in seq_frames]
                else:
                    batch_frames = self._persistent_frames_from_range(start_frame, end_frame, by_frame)
                batch_kind = "normal_frames"
                layer_done_status = RenderStatus.COMPLETED if layer_names else None

                # 把这一组要渲的帧拆成若干条 Render 命令（unit）：(frame_args, frames)
                units = []
                if seq_frames and renderer_short == "arnold":
                    normal_frame_args = ["-seq", " ".join(str(f) for f in seq_frames)]
                    units.append((normal_frame_args, batch_frames))
                elif seq_frames:
                    # 非 Arnold 渲染器不支持 -seq：按帧逐个渲染，只渲选中的帧。
                    # 直接用 -s/-e/-b 会把 min..max 之间的所有帧都渲出来（甚至退化成渲整段场景）。
                    for f in batch_frames:
                        units.append((["-s", str(f), "-e", str(f), "-b", "1"], [f]))
                elif (
                    start_frame is not None
                    and end_frame is not None
                    and by_frame is not None
                    and str(start_frame) != ""
                    and str(end_frame) != ""
                    and str(by_frame) != ""
                ):
                    normal_frame_args = [
                        "-s", str(start_frame),
                        "-e", str(end_frame),
                        "-b", str(by_frame),
                    ]
                    units.append((normal_frame_args, batch_frames))
                elif batch_frames:
                    # 只有离散帧、没有连续范围参数
                    for f in batch_frames:
                        units.append((["-s", str(f), "-e", str(f), "-b", "1"], [f]))

                if units:
                    for idx, (frame_args, frames) in enumerate(units):
                        self._persistent_add_batch_specs(
                            specs,
                            render_exe,
                            renderer_short,
                            output_path,
                            layer_names,
                            layer_str,
                            project_path,
                            file_path,
                            frames,
                            batch_kind,
                            group_index,
                            total_groups,
                            layer_status=(layer_done_status if idx == len(units) - 1 else None),
                            normal_frame_args=frame_args,
                        )
                else:
                    cmd = self._persistent_make_command(
                        render_exe,
                        renderer_short,
                        output_path,
                        layer_str,
                        project_path,
                        [],
                        file_path,
                        skip_existing=self.skip_existing_frames,
                    )
                    specs.append(
                        {
                            "cmd": cmd,
                            "frames": [],
                            "layer_names": list(layer_names),
                            "layer_str": layer_str,
                            "kind": "normal_frames",
                            "group_index": group_index,
                            "total_groups": total_groups,
                            "layer_status": RenderStatus.COMPLETED,
                            "priority_remaining": None,
                        }
                    )

        if not specs:
            return True
        if self.is_stopped:
            return False

        # 生成 -test 命令时也必须使用与真正渲染相同的环境变量：
        # Render.exe 会按环境变量查找渲染器描述文件（如 arnoldRenderer.xml、
        # pencil4lineRenderer.xml），继承启动器环境会导致退出码 208。
        env = self._build_render_environment()

        # 把每条 Render.exe 命令翻译成 -test 的 MEL 主体；普通命令逻辑完全沿用现有实现
        bodies = []
        for i, spec in enumerate(specs):
            if self.is_stopped:
                return False
            if i == 0 or (i % 10) == 0:
                self.log_updated.emit(
                    "持久进程: 准备渲染批次 %d/%d" % (i + 1, len(specs)),
                    "INFO",
                )
            test_cmd = [render_exe, "-test"] + spec["cmd"][1:]
            try:
                proc = subprocess.run(
                    test_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    encoding=CHILD_OUTPUT_ENCODING,
                    errors="replace",
                    env=env,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    timeout=120,
                )
            except Exception as exc:
                self.log_updated.emit("持久进程: 生成渲染命令失败: %s" % exc, "ERROR")
                return False
            if proc.returncode != 0:
                self.log_updated.emit(
                    "持久进程: Render.exe -test 失败，退出码: %s" % proc.returncode,
                    "ERROR",
                )
                self.log_updated.emit(
                    "持久进程: -test 命令: %s" % subprocess.list2cmdline(test_cmd),
                    "DEBUG",
                )
                test_output = (proc.stdout or "").strip()
                if test_output:
                    self.log_updated.emit(
                        "持久进程: Render.exe -test 输出:\n%s" % test_output[-3000:],
                        "ERROR",
                    )
                return False
            body = self._persistent_extract_body(proc.stdout or "")
            if not body:
                self.log_updated.emit(
                    "持久进程: 无法从 Render.exe -test 输出解析渲染命令",
                    "ERROR",
                )
                test_output = (proc.stdout or "").strip()
                if test_output:
                    self.log_updated.emit(
                        "持久进程: Render.exe -test 输出:\n%s" % test_output[-3000:],
                        "ERROR",
                    )
                return False
            bodies.append(body)

        tmpdir = tempfile.mkdtemp(prefix="maya_persist_")
        self._temp_persist_dir = tmpdir
        try:
            bootstrap_path = self._persistent_write_files(
                tmpdir,
                file_path,
                self.project_path,
                bodies,
            )
            # Maya 2020 + Redshift 2026 在加载插件/场景阶段偶发在 altus-api 中崩溃
            # （此时还没有开始任何渲染批次）。这类启动阶段失败自动重试，避免整个任务直接失败。
            max_attempts = 5
            for attempt in range(1, max_attempts + 1):
                if self.is_stopped:
                    return False
                self.log_updated.emit(
                    "持久进程: 启动 mayabatch.exe（一次加载场景，共 %d 个渲染批次%s）"
                    % (
                        len(specs),
                        "" if attempt == 1 else "，第 %d 次重试" % (attempt - 1),
                    ),
                    "INFO",
                )
                self._persistent_retryable = False
                self.process = subprocess.Popen(
                    # -noAutoloadPlugins: 禁止 Maya 启动时自动加载全部插件，减少不必要的
                    # 启动开销；场景依赖的插件和渲染插件仍会在打开场景/执行渲染时按需加载。
                    [mayabatch_exe, "-batch", "-noAutoloadPlugins", "-script", bootstrap_path],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    universal_newlines=True,
                    encoding=CHILD_OUTPUT_ENCODING,
                    errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    env=env,
                )
                if self._persistent_monitor_process(specs, output_path):
                    if not self._persistent_verify_outputs(specs, output_path):
                        return False
                    return True
                if self.is_stopped or self._timed_out:
                    return False
                if not getattr(self, "_persistent_retryable", False) or attempt >= max_attempts:
                    return False
                self.log_updated.emit(
                    "持久进程: Maya/Redshift 在开始渲染前异常退出，自动重试（%d/%d）"
                    % (attempt, max_attempts - 1),
                    "WARNING",
                )
                time.sleep(1.0)
            return False
        except Exception as exc:
            self.log_updated.emit("持久进程: 启动失败: %s" % exc, "ERROR")
            return False

    def _persistent_monitor_process(self, specs, output_path=None):
        """读取 mayabatch 输出、解析标记并更新进度；返回是否全部渲染成功。"""
        total_progress_frames = 0
        for spec in specs:
            total_progress_frames += max(len(spec.get("frames") or []), 1)
        total_progress_frames = max(total_progress_frames, 1)
        completed_frames = 0
        output_queue = queue.Queue()
        stop_flag = threading.Event()

        def reader():
            try:
                for line in self.process.stdout:
                    if stop_flag.is_set():
                        break
                    output_queue.put(line)
            except Exception:
                pass
            finally:
                output_queue.put(None)

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()

        eof = False
        current_spec = None
        batch_done = 0
        batch_total = 1
        last_frame_key = None
        arnold_seen_frame = False
        arnold_cur_percent = 0
        batch_started_at = time.time()
        last_activity = time.time()
        last_layer_key = None
        priority_pending = set()
        all_done = False
        fatal = False
        failed_batch = False
        started_render = False

        def emit_progress(batch_fraction_done):
            overall = completed_frames + min(batch_total, batch_fraction_done)
            pct = int((overall / total_progress_frames) * 100)
            self.progress_updated.emit(min(max(pct, 1), 99))

        while True:
            if self.is_stopped:
                stop_flag.set()
                try:
                    self.process.terminate()
                except Exception:
                    pass
                return False
            if self.is_paused:
                last_activity = time.time()
                time.sleep(0.2)
                continue
            line = None
            try:
                line = output_queue.get(timeout=0.1)
                if line is None:
                    eof = True
                else:
                    last_activity = time.time()
            except queue.Empty:
                pass

            if line is not None:
                stripped = line.strip()
                if "[PERSIST_" in stripped:
                    token = stripped[stripped.find("[PERSIST_"):]
                    if token.startswith("[PERSIST_LOAD_BEGIN]"):
                        self.log_updated.emit("持久进程: 正在加载场景...", "INFO")
                    elif token.startswith("[PERSIST_LOAD_END]"):
                        self.log_updated.emit("持久进程: 场景加载完成，开始渲染", "INFO")
                    elif token.startswith("[PERSIST_BATCH_BEGIN:"):
                        started_render = True
                        try:
                            idx = int(token[len("[PERSIST_BATCH_BEGIN:"):-1])
                        except Exception:
                            idx = -1
                        if 0 <= idx < len(specs):
                            current_spec = specs[idx]
                            self.current_layer = current_spec["layer_str"]
                            layer_key = (current_spec["group_index"], current_spec["layer_str"])
                            if last_layer_key != layer_key:
                                self.layer_changed.emit(
                                    current_spec["layer_str"],
                                    current_spec["group_index"] - 1,
                                    current_spec["total_groups"],
                                )
                                last_layer_key = layer_key
                            frames_desc = (
                                ",".join(str(f) for f in current_spec["frames"])
                                if current_spec["frames"]
                                else "场景默认帧范围"
                            )
                            self.log_updated.emit(
                                "正在渲染 %s（%s）[持久进程]"
                                % (current_spec["layer_str"] or "场景", frames_desc),
                                "INFO",
                            )
                            batch_total = max(len(current_spec["frames"]), 1)
                            batch_done = 0
                            last_frame_key = None
                            arnold_seen_frame = False
                            arnold_cur_percent = 0
                            batch_started_at = time.time()
                            last_activity = time.time()
                            self.frame_progress_updated.emit(0)
                    elif token.startswith("[PERSIST_BATCH_END:"):
                        try:
                            info = token[len("[PERSIST_BATCH_END:"):-1]
                            idx_s, status_s = info.split(":")
                            ok = (status_s == "0")
                        except Exception:
                            ok = False
                        if current_spec is not None and ok:
                            # 先校验本批次图片是否真的写出，避免只打印 Exporting 就误判成功并打勾
                            missing_outputs, expected_outputs = self._persistent_missing_outputs(
                                current_spec, output_path)
                            if missing_outputs:
                                ok = False
                                sample_missing = ", ".join(
                                    "%s:%s" % (layer_name or "-", frame)
                                    for layer_name, frame in missing_outputs[:12])
                                self.log_updated.emit(
                                    "持久进程: 渲染结束但缺少输出文件 %d/%d（%s）。"
                                    "常见原因是渲染器插件未在打开场景前加载或场景渲染设置无效"
                                    % (len(missing_outputs), expected_outputs, sample_missing),
                                    "ERROR",
                                )
                                self._dump_output_dir(output_path)
                        if not ok:
                            failed_batch = True
                            self.log_updated.emit("持久进程: 本批次渲染失败", "ERROR")
                        if current_spec is not None and ok:
                            batch_done = batch_total
                            completed_frames += batch_total
                            self.frame_progress_updated.emit(100)
                            if current_spec.get("layer_status") and current_spec.get("layer_names"):
                                self._emit_layer_status(
                                    current_spec["layer_names"],
                                    current_spec["layer_status"],
                                )
                            if current_spec.get("priority_remaining") is not None:
                                priority_pending.update(current_spec["priority_remaining"])
                            emit_progress(0)
                    elif token.startswith("[PERSIST_ALL_DONE]"):
                        all_done = True
                        self.log_updated.emit("持久进程: 全部渲染批次完成", "INFO")
                    elif token.startswith("[PERSIST_FATAL]"):
                        fatal = True
                        self.log_updated.emit("持久进程: 渲染失败", "ERROR")
                    continue

                if stripped:
                    self._capture_error_line(stripped)
                    low = stripped.lower()
                    if not (
                        "uses arnold" in low
                        or ".dll:" in low
                        or stripped.startswith("#")
                        or "result: success" in low
                        or "00:00:" in stripped
                    ):
                        self.log_updated.emit(stripped, "INFO")

                if current_spec is not None:
                    frame_pct = self._parse_frame_percent(stripped)
                    if frame_pct is not None:
                        self.frame_progress_updated.emit(frame_pct)
                    arnold_kind, arnold_val = self._parse_arnold_progress(stripped)
                    if arnold_kind == "frame":
                        if arnold_seen_frame:
                            batch_done = min(batch_total, batch_done + 1)
                            self._record_frame_time(time.time() - batch_started_at)
                        else:
                            arnold_seen_frame = True
                        arnold_cur_percent = 0
                        batch_started_at = time.time()
                        self.frame_progress_updated.emit(0)
                        emit_progress(batch_done)
                    elif arnold_kind == "percent":
                        arnold_cur_percent = int(arnold_val or 0)
                        self.frame_progress_updated.emit(arnold_cur_percent)
                        emit_progress(min(batch_total, batch_done + arnold_cur_percent / 100.0))
                    else:
                        fnum = self._parse_frame_from_output(stripped)
                        if fnum is not None and str(fnum) != last_frame_key:
                            if last_frame_key is not None:
                                batch_done = min(batch_total, batch_done + 1)
                                self._record_frame_time(time.time() - batch_started_at)
                            last_frame_key = str(fnum)
                            batch_started_at = time.time()
                            self.frame_progress_updated.emit(0)
                            emit_progress(batch_done)
                        elif self._FRAME_DONE_RE.search(stripped):
                            self.frame_progress_updated.emit(100)

            if (
                current_spec is not None
                and self.timeout_per_frame
                and self.timeout_per_frame > 0
                and (time.time() - last_activity) > self.timeout_per_frame
            ):
                self._timed_out = True
                self.status_changed.emit(self.task_id, RenderStatus.TIMEOUT)
                self.log_updated.emit(
                    "渲染超时（%s 秒内没有新的渲染输出）" % self.timeout_per_frame,
                    "ERROR",
                )
                stop_flag.set()
                try:
                    self.process.terminate()
                except Exception:
                    pass
                return False

            if eof and self.process.poll() is not None:
                break
            if self.process.poll() is not None and not eof:
                # 等待 reader 线程把剩余输出和 EOF 标记送完
                time.sleep(0.05)

        try:
            self.process.wait(timeout=10)
        except Exception:
            try:
                self.process.terminate()
            except Exception:
                pass
        stop_flag.set()

        # Maya 2020 在退出阶段偶发崩溃（如 Arnold/altus-api 访问冲突），
        # 只要所有批次都返回成功并输出了结束标记，就按完成处理，避免丢弃已渲染结果。
        success = all_done and not fatal and not failed_batch
        if success:
            if self.process.returncode not in (0, None):
                self.log_updated.emit(
                    "持久进程: 所有批次已完成，Maya 退出时返回异常退出码 %s（不影响渲染结果）"
                    % self.process.returncode,
                    "WARNING",
                )
        else:
            self._persistent_retryable = (
                not started_render
                and not fatal
                and not failed_batch
                and not self.is_stopped
                and self.process.returncode not in (0, None)
            )
            self.log_updated.emit(
                "持久进程渲染失败，退出码: %s" % self.process.returncode,
                "ERROR",
            )
            self._emit_failure_diagnosis()
            return False
        if priority_pending:
            emit_progress(0)
            self._priority_frames_done = True
            self.priority_frames_completed.emit(self.task_id, sorted(priority_pending))
            return True
        self.progress_updated.emit(100)
        return True

    def _render_frame_batch(self, layer_names_str, frames, output_path, render_exe, env, file_path, group_index, total_groups, project_path=None, is_remaining_frames=False) -> bool:
        """渲染一批帧（优先帧或剩余帧）
        
        Args:
            is_remaining_frames: 是否为剩余帧渲染（剩余帧需要添加跳过已存在帧的命令）
        """
        if self.is_stopped:
            return False
        
        while self.is_paused and not self.is_stopped:
            time.sleep(0.5)
        
        if self.is_stopped:
            return False
        
        self.current_layer = layer_names_str
        self.layer_changed.emit(layer_names_str, group_index, total_groups)

        # 本组包含的层数量：用于按层推进度（Redshift 会逐层输出开始/完成）
        group_layer_count = len([n for n in (layer_names_str or "").split(",") if n.strip()]) or 1
        
        renderer_short = self._get_renderer_short_name() if self.renderer and self.renderer != "file_parser" else ""

        first_layer = (layer_names_str or "").split(",")[0].strip()
        layer_info = self.layer_frames.get(first_layer, {}) if first_layer else {}
        frame_plan = build_frame_plan(layer_info) if layer_info else []
        decimal_sampling = any(
            isinstance(p['sample'], float) and not p['sample'].is_integer() for p in frame_plan)
        if decimal_sampling or layer_info.get('renumber_frames'):
            output_map = {str(p['sample']): p['output'] for p in frame_plan}
            return self._render_decimal_frames_staged(
                frames, layer_names_str, output_path, render_exe, env,
                file_path, project_path, output_map)

        # Arnold 渲染器使用 -seq 参数
        if renderer_short == "arnold":
            seq_str = " ".join(str(f) for f in frames)
            cmd = [render_exe]
            if self.renderer and self.renderer != "file_parser":
                cmd.extend(["-r", renderer_short])
            
            # 渲染线程数 - 紧跟渲染器后面
            self._append_thread_args(cmd, renderer_short)
            
            # Redshift GPU 设备选择 - 紧跟渲染器后面（MEL 数组格式）
            if self.gpu_accel and renderer_short == "redshift" and self.gpu_device:
                cmd.extend(["-gpu", f"{{{self.gpu_device}}}"])
                
            if output_path:
                cmd.extend(["-rd", output_path])
            if layer_names_str:
                cmd.extend(["-rl", layer_names_str])
            if project_path:
                cmd.extend(["-proj", project_path])
            cmd.extend(["-seq", seq_str])
            # 跳过已存在帧 / 覆盖帧率：合并成一条 -preRender
            if self.skip_existing_frames and not self.skip_compatible_mode:
                # 不勾选兼容模式：使用 Maya 内置的 -skipExistingFrames
                cmd.extend(["-skipExistingFrames", "1"])
            self._add_pre_render(cmd, renderer_short)
            if self.camera:
                cmd.extend(["-cam", self.camera])
            cmd.append(file_path)
            
            self.log_updated.emit(f"执行命令: {' '.join(cmd)}", "DEBUG")
            
            if self.capture_output:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    universal_newlines=True,
                    encoding=CHILD_OUTPUT_ENCODING,
                    errors='replace',
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    env=env,
                )
                # 使用线程读取输出，避免阻塞主线程
                self._output_queue = queue.Queue()
                self._reader_stop_flag = threading.Event()
                
                def reader_thread():
                    try:
                        for line in self.process.stdout:
                            if self._reader_stop_flag.is_set():
                                break
                            self._output_queue.put(line)
                    except Exception:
                        pass
                    finally:
                        self._output_queue.put(None)
                
                self._reader_thread = threading.Thread(target=reader_thread, daemon=True)
                self._reader_thread.start()
            else:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    env=env,
                )
            
            if self.capture_output:
                start_time = time.time()
                while time.time() - start_time < 10:
                    if self.is_stopped:
                        self._reader_stop_flag.set()
                        self.process.terminate()
                        return False
                    if self.process.poll() is not None:
                        break
                    # 非阻塞地从队列获取输出
                    try:
                        while True:
                            line = self._output_queue.get_nowait()
                            if line is None:
                                break
                            line_stripped = line.strip()
                            # 顺手收集 Maya 报的错，失败时用来定位真因
                            self._capture_error_line(line_stripped)
                            should_emit = True
                            if "uses Arnold" in line_stripped or ".dll:" in line_stripped or line_stripped.startswith("#"):
                                should_emit = False
                            elif line_stripped.startswith("00:00:") or line_stripped.startswith("00:01:"):
                                should_emit = False
                            elif line_stripped == "" or line_stripped == "|":
                                should_emit = False
                            if should_emit:
                                self.log_updated.emit(line_stripped, "INFO")
                    except queue.Empty:
                        pass
                    time.sleep(self._poll_interval)
                
                if self.process.poll() is not None:
                    # 处理剩余输出
                    self._reader_stop_flag.set()
                    self._reader_thread.join(timeout=2)
                    try:
                        while True:
                            line = self._output_queue.get_nowait()
                            if line is None:
                                break
                            line_stripped = line.strip()
                            # 顺手收集 Maya 报的错，失败时用来定位真因
                            self._capture_error_line(line_stripped)
                            should_emit = True
                            if "uses Arnold" in line_stripped or ".dll:" in line_stripped or line_stripped.startswith("#"):
                                should_emit = False
                            elif line_stripped.startswith("00:00:") or line_stripped.startswith("00:01:"):
                                should_emit = False
                            elif line_stripped == "" or line_stripped == "|":
                                should_emit = False
                            if should_emit:
                                self.log_updated.emit(line_stripped, "INFO")
                    except queue.Empty:
                        pass
                    if self.process.returncode != 0:
                        self.log_updated.emit(f"进程退出，退出码: {self.process.returncode}", "ERROR")
                        return False
            else:
                time.sleep(2)
                if self.process.poll() is not None:
                    if self.process.returncode != 0:
                        self.log_updated.emit(f"进程退出，退出码: {self.process.returncode}", "ERROR")
                        return False
            
            # 监控渲染进度
            success = self._monitor_single_layer(
                {'start_frame': None, 'end_frame': None, 'by_frame': None, 'seq_frames': list(frames), 'total_frames': len(frames), 'layers': group_layer_count},
                group_index,
                total_groups,
            )
            return success
        else:
            # 非 Arnold 渲染器（如 Redshift）
            frames_sorted = sorted(set(frames))  # 去重并排序
            
            if not frames_sorted:
                self.log_updated.emit("没有需要渲染的帧", "WARNING")
                return True
            
            # 优先帧：逐帧渲染（每帧一个命令）
            # 剩余帧：使用帧范围 + 跳帧命令
            if not is_remaining_frames:
                # 逐帧渲染
                self.log_updated.emit(f"渲染帧: {' '.join(str(f) for f in frames_sorted)}", "INFO")
                
                for i, frame in enumerate(frames_sorted):
                    if self.is_stopped:
                        return False
                    while self.is_paused and not self.is_stopped:
                        time.sleep(0.5)
                    
                    if self.is_stopped:
                        return False
                    
                    # 构建单帧渲染命令
                    cmd = [render_exe]
                    if self.renderer and self.renderer != "file_parser":
                        cmd.extend(["-r", renderer_short])
                    # Redshift GPU 设备选择 - 紧跟渲染器后面
                    if self.gpu_accel and renderer_short == "redshift" and self.gpu_device:
                        cmd.extend(["-gpu", f"{{{self.gpu_device}}}"])
                    if output_path:
                        cmd.extend(["-rd", output_path])
                    if layer_names_str:
                        cmd.extend(["-rl", layer_names_str])
                    if project_path:
                        cmd.extend(["-proj", project_path])
                    cmd.extend(["-s", str(frame), "-e", str(frame), "-b", "1"])

                    # 跳过已存在帧：剩余帧（优先帧已渲过）必带；普通逐帧渲染按开关走
                    if is_remaining_frames:
                        if self.skip_compatible_mode:
                            self._add_pre_render(cmd, renderer_short, force_skip=True)
                        else:
                            cmd.extend(["-skipExistingFrames", "1"])
                            self._add_pre_render(cmd, renderer_short)
                    else:
                        if self.skip_existing_frames and not self.skip_compatible_mode:
                            cmd.extend(["-skipExistingFrames", "1"])
                        self._add_pre_render(cmd, renderer_short)

                    if self.camera:
                        cmd.extend(["-cam", self.camera])

                    # 覆盖渲染尺寸/格式/命名（与普通渲染保持一致）
                    if self.override_resolution:
                        cmd.extend(["-x", str(self.resolution_width), "-y", str(self.resolution_height)])
                    if self.override_format:
                        cmd.extend(["-of", self.output_format])
                    if self.override_name and renderer_short != "redshift":
                        cmd.extend(["-fnc", self.name_format])

                    # 渲染线程数
                    self._append_thread_args(cmd, renderer_short)
                    cmd.append(file_path)
                    
                    self.log_updated.emit(f"渲染帧 {frame} ({i+1}/{len(frames_sorted)})", "INFO")
                    self.log_updated.emit(f"执行命令: {' '.join(cmd)}", "DEBUG")
                    # 逐帧模式下每帧的百分比就是 0% -> 100%，和 Deadline 的单帧任务一致
                    self.frame_progress_updated.emit(0)
                    
                    if self.capture_output:
                        self.process = subprocess.Popen(
                            cmd,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            universal_newlines=True,
                            encoding=CHILD_OUTPUT_ENCODING,
                            errors='replace',
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            env=env,
                        )
                        # 创建读者线程读取管道，防止管道缓冲区满导致 Maya 阻塞
                        _q = queue.Queue()
                        _stop = threading.Event()
                        def _rd():
                            try:
                                for _l in self.process.stdout:
                                    if _stop.is_set():
                                        break
                                    _q.put(_l)
                            except Exception:
                                pass
                            finally:
                                _q.put(None)
                        _reader = threading.Thread(target=_rd, daemon=True)
                        _reader.start()
                        
                        while True:
                            if self.is_stopped:
                                _stop.set()
                                self.process.terminate()
                                return False
                            if self.process.poll() is not None:
                                break
                            try:
                                while True:
                                    _output = _q.get_nowait()
                                    if _output is None:
                                        break
                                    _s = _output.strip()
                                    # 顺手收集 Maya 报的错，失败时用来定位真因
                                    self._capture_error_line(_s)
                                    if _s and not _s.startswith("#") and "uses Arnold" not in _s and ".dll:" not in _s:
                                        self.log_updated.emit(_s, "INFO")
                            except queue.Empty:
                                pass
                            time.sleep(self._poll_interval)
                        
                        _stop.set()
                        _reader.join(timeout=2)
                        try:
                            while True:
                                _output = _q.get_nowait()
                                if _output is None:
                                    break
                                _s = _output.strip()
                                # 顺手收集 Maya 报的错，失败时用来定位真因
                                self._capture_error_line(_s)
                                if _s and not _s.startswith("#") and "uses Arnold" not in _s and ".dll:" not in _s:
                                    self.log_updated.emit(_s, "INFO")
                        except queue.Empty:
                            pass
                            
                        if self.process.returncode != 0:
                            self.log_updated.emit(f"帧 {frame} 渲染失败，退出码: {self.process.returncode}", "ERROR")
                            return False
                    else:
                        self.process = subprocess.Popen(
                            cmd,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.STDOUT,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            env=env,
                        )
                        while self.process.poll() is None:
                            if self.is_stopped:
                                self.process.terminate()
                                return False
                            while self.is_paused and not self.is_stopped:
                                time.sleep(0.5)
                            time.sleep(self._poll_interval)
                        if self.process.returncode != 0:
                            self.log_updated.emit(f"帧 {frame} 渲染失败，退出码: {self.process.returncode}", "ERROR")
                            return False
                    
                    self.frame_progress_updated.emit(100)
                    frame_progress = int(((i + 1) / len(frames_sorted)) * 100)
                    layer_progress = int((group_index / total_groups) * 100 + (frame_progress / total_groups))
                    self.progress_updated.emit(min(layer_progress, 100))
                
                success = self._monitor_single_layer(
                    {'start_frame': None, 'end_frame': None, 'by_frame': None, 'seq_frames': frames_sorted, 'total_frames': len(frames_sorted), 'layers': group_layer_count},
                    group_index,
                    total_groups,
                )
                return success
            else:
                # 剩余帧：使用帧范围 + 跳帧命令
                self.log_updated.emit(f"渲染帧: {' '.join(str(f) for f in frames_sorted)}", "INFO")
                
                cmd = [render_exe]
                if self.renderer and self.renderer != "file_parser":
                    cmd.extend(["-r", renderer_short])
                if output_path:
                    cmd.extend(["-rd", output_path])
                if layer_names_str:
                    cmd.extend(["-rl", layer_names_str])
                if project_path:
                    cmd.extend(["-proj", project_path])
                
                start_frame = frames_sorted[0]
                end_frame = frames_sorted[-1]
                cmd.extend(["-s", str(start_frame), "-e", str(end_frame)])
                
                if len(frames_sorted) > 1:
                    frame_diffs = [frames_sorted[i+1] - frames_sorted[i] for i in range(len(frames_sorted)-1)]
                    if len(set(frame_diffs)) == 1:
                        by_frame = frame_diffs[0]
                    else:
                        by_frame = 1
                else:
                    by_frame = 1
                
                cmd.extend(["-b", str(by_frame)])
                
                # 剩余帧渲染时始终添加跳过已存在帧的命令（优先帧已渲染过）
                if self.skip_compatible_mode:
                    self._add_pre_render(cmd, renderer_short, force_skip=True)
                else:
                    cmd.extend(["-skipExistingFrames", "1"])
                    self._add_pre_render(cmd, renderer_short)
                
                if self.camera:
                    cmd.extend(["-cam", self.camera])
                # 渲染线程数
                self._append_thread_args(cmd, renderer_short)
                cmd.append(file_path)
                
                self.log_updated.emit(f"执行命令: {' '.join(cmd)}", "DEBUG")
                
                if self.capture_output:
                    self.process = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        universal_newlines=True,
                        encoding=CHILD_OUTPUT_ENCODING,
                        errors='replace',
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        env=env,
                    )
                    # 创建读者线程读取管道，防止管道缓冲区满导致 Maya 阻塞
                    self._output_queue = queue.Queue()
                    self._reader_stop_flag = threading.Event()
                    
                    def reader_thread():
                        try:
                            for line in self.process.stdout:
                                if self._reader_stop_flag.is_set():
                                    break
                                self._output_queue.put(line)
                        except Exception:
                            pass
                        finally:
                            self._output_queue.put(None)
                    
                    self._reader_thread = threading.Thread(target=reader_thread, daemon=True)
                    self._reader_thread.start()
                else:
                    self.process = subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        env=env,
                    )
                
                success = self._monitor_single_layer(
                    {'start_frame': start_frame, 'end_frame': end_frame, 'by_frame': by_frame, 'seq_frames': frames_sorted, 'total_frames': len(frames_sorted), 'layers': group_layer_count},
                    group_index,
                    total_groups,
                )
                return success
            
            return success

    def _record_frame_time(self, duration: float):
        """记录一帧的实测耗时，用最近 5 帧的中位数作为后续帧的估算基准

        有的帧快、有的帧慢（几何/灯光/采样差异）时，用平均值会被最慢的帧带偏，
        中位数更接近"典型帧"，估算出来的进度也就更稳。
        """
        self._frame_time_samples.append(max(duration, 0.001))
        if len(self._frame_time_samples) > 5:
            self._frame_time_samples.pop(0)
        ordered = sorted(self._frame_time_samples)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            self._typical_frame_time = ordered[mid]
        else:
            self._typical_frame_time = (ordered[mid - 1] + ordered[mid]) / 2.0

    @staticmethod
    def _estimate_frame_ratio(elapsed: float, estimated_total) -> float:
        """估算当前这一帧完成了多少（0-1）

        没有历史耗时不猜，直接返回 0。
        实际耗时比预估短：按比例线性增长，最多到 95%。
        实际耗时比预估长：继续缓慢爬向 99%，不会卡在 99% 一动不动，
        这样个别慢帧也不会让进度条"看起来坏了"。
        """
        if not estimated_total or estimated_total <= 0:
            return 0.0
        if elapsed <= estimated_total:
            return 0.95 * (elapsed / estimated_total)
        over = elapsed - estimated_total
        return 0.95 + 0.04 * (1.0 - math.exp(-over / (0.5 * estimated_total)))

    def _monitor_single_layer(self, layer_info, layer_idx, total_layers) -> bool:
        task_start_time = time.time()
        frame_start_time = time.time()
        total_frames = layer_info.get("total_frames", 0) or 0
        if total_frames <= 0:
            total_frames = 1  # 防止除零

        # 帧范围在解析结果里可能是字符串（"101"），这里统一转成数字再参与计算
        def _to_int(value):
            try:
                if value is None or str(value) == "":
                    return None
                return int(float(value))
            except (TypeError, ValueError):
                return None

        start_frame_num = _to_int(layer_info.get("start_frame"))
        end_frame_num = _to_int(layer_info.get("end_frame"))
        seq_frames = layer_info.get("seq_frames")
        
        # 用于基于时间的进度估算
        last_progress_emit_time = time.time()
        # 首帧没有历史耗时可用，从 0 开始；之后的帧沿用最近几帧的中位耗时
        estimated_frame_time = self._typical_frame_time
        frame_percent_seen = False
        last_frame_pct_emit_time = 0.0
        frames_completed = 0
        fallback_progress_interval = 5.0  # 每5秒更新一次估算进度

        # ---- 多图层组：按层推进度（Redshift 会打印每层开始/结束）----
        total_layers_in_group = max(int(layer_info.get("layers", 1) or 1), 1)
        multi_layer = total_layers_in_group > 1
        layer_progress_active = False  # 一旦看到 Rendering layer 行就改用按层进度
        completed_layers = 0  # 当前这一帧已渲完的层数
        # 一条命令里可能是「多个层 × 多帧」。不同 Maya 版本/层系统的循环顺序不一致
        # （层外层内都可能），所以整体进度按「层-次」总数推进，避免顺序假设出错。
        total_layer_steps = total_layers_in_group * max(total_frames, 1)
        layer_steps_done = 0
        layer_start_time = None
        layer_estimated_time = self._ema_layer_time
        last_layer_pct_emit_time = 0.0

        # ---- Redshift 自带帧序号 ----
        # Redshift 按「层外层内」的顺序渲染：先渲完一个层的整个帧区间，再渲下一个层。
        # 每渲一帧都会打印 "Rendering layer 'X', frame 101 (1/2)"，括号里是
        # 「该层的第几帧 / 该层总帧数」；3.5.24 起帧完成时还会打印
        # "Frame done - total time for layer 'X', frame 101 (1/2)"。
        # 因此整条命令的工作量 = 层数 × 每层帧数，进度直接按 Redshift 的序号推进。
        rs_active = False        # 是否已看到 Redshift 的层/帧输出
        rs_frame_total = None    # (i/total) 里的 total（该层帧数）
        rs_frame_index = 0       # 当前层里正在渲第几帧（从 1 开始）
        rs_layers_done = 0       # 本命令里已完全渲完的层数
        rs_layer_name = ""       # 当前层名，用于识别换层

        while self.process.poll() is None:
            if self.is_stopped:
                if self.capture_output and hasattr(self, '_reader_stop_flag'):
                    self._reader_stop_flag.set()
                self.process.terminate()
                self.process.wait(5)
                return False

            if self.is_paused:
                time.sleep(self._poll_interval)
                continue

            if self.capture_output and hasattr(self, '_output_queue'):
                # 非阻塞地从队列获取输出
                try:
                    while True:
                        output = self._output_queue.get_nowait()
                        if output is None:
                            break
                        output = output.strip()
                        # 顺手收集 Maya 报的错，失败时用来定位真因
                        self._capture_error_line(output)
                        should_emit = True
                        if "uses Arnold" in output or ".dll:" in output or output.startswith("#"):
                            should_emit = False
                        elif ((output.startswith("00:00:") or output.startswith("00:01:"))
                              and not self._ARNOLD_FRAME_RE.search(output)
                              and not self._ARNOLD_PERCENT_RE.search(output)):
                            # Arnold 的时间戳行：启动信息丢掉，但逐帧进度行要留下
                            should_emit = False
                        elif output == "" or output == "|":
                            should_emit = False
                        elif self._is_arnold_noise(output):
                            should_emit = False  # Arnold 详细度打开后的统计噪声
                        
                        if should_emit:
                            self.log_updated.emit(output, "INFO")

                        # 当前帧的渲染百分比，和整体帧数进度分开显示
                        frame_percent = self._parse_frame_percent(output)
                        if frame_percent is not None:
                            frame_percent_seen = True
                            self.frame_progress_updated.emit(frame_percent)
                        elif self._FRAME_DONE_RE.search(output) and not layer_progress_active:
                            self.frame_progress_updated.emit(100)

                        # Arnold 的日志里没有帧号，走独立计数
                        arnold_kind, arnold_value = self._parse_arnold_progress(output)
                        if arnold_kind == "frame":
                            self._arnold_frames_done += 1
                            self._arnold_frame_percent = 0
                            frame_start_time = time.time()
                            self.frame_progress_updated.emit(0)
                            layer_progress = max(self._arnold_frames_done - 1, 0) / total_frames
                            total_progress = (layer_idx + layer_progress) / total_layers
                            self.progress_updated.emit(min(int(total_progress * 100), 99))
                            last_progress_emit_time = time.time()
                        elif arnold_kind == "percent":
                            self._arnold_frame_percent = arnold_value
                            done = max(self._arnold_frames_done - 1, 0) + arnold_value / 100.0
                            layer_progress = done / total_frames
                            total_progress = (layer_idx + layer_progress) / total_layers
                            self.progress_updated.emit(min(int(total_progress * 100), 99))
                            last_progress_emit_time = time.time()

                        # ---- Redshift：用它自带的 (第几帧/总帧数) 推进帧进度 ----
                        # 整条命令的工作量 = 层数 × 每层帧数；已完成的"层-帧"单元 =
                        # 已完成层数 × 每层帧数 + 当前层已完成的帧数。
                        rs_start_match = self._RS_LAYER_FRAME_RE.search(output)
                        rs_done_match = self._RS_FRAME_DONE_RE.search(output)
                        rs_layer_done_match = self._LAYER_DONE_RE.search(output)
                        if rs_start_match or rs_done_match:
                            rs_active = True

                        if rs_start_match:
                            now = time.time()
                            layer_name = rs_start_match.group(1)
                            frame_idx = int(rs_start_match.group(3))
                            frame_total = max(int(rs_start_match.group(4)), 1)
                            rs_frame_total = frame_total
                            is_new_frame = (frame_idx != rs_frame_index or layer_name != rs_layer_name)
                            rs_layer_name = layer_name
                            rs_frame_index = frame_idx
                            if is_new_frame:
                                # 上一帧还没收到 "Frame done" 就开始了下一帧（Redshift 3.0.x
                                # 没有这行输出），说明它其实已经渲完，这里补一次 100%。
                                if layer_start_time is not None:
                                    duration = max(now - frame_start_time, 0.001)
                                    self._record_frame_time(duration)
                                    estimated_frame_time = self._typical_frame_time
                                    self.frame_progress_updated.emit(100)
                                completed_layers = 0
                                frame_start_time = now
                                frame_percent_seen = False
                                last_frame_pct_emit_time = 0.0
                                self.frame_progress_updated.emit(0)
                                done_units = rs_layers_done * frame_total + (frame_idx - 1)
                                total_units = max(total_layers_in_group * frame_total, 1)
                                group_frac = done_units / total_units
                                self.progress_updated.emit(
                                    min(int(((layer_idx + group_frac) / total_layers) * 100), 99)
                                )
                            layer_estimated_time = self._ema_layer_time
                            layer_start_time = now
                            last_layer_pct_emit_time = now
                            last_progress_emit_time = now

                        if rs_done_match:
                            now = time.time()
                            rs_active = True
                            frame_idx = int(rs_done_match.group(3))
                            frame_total = max(int(rs_done_match.group(4)), 1)
                            rs_frame_total = frame_total
                            rs_frame_index = max(rs_frame_index, frame_idx)
                            layer_start_time = None
                            completed_layers = total_layers_in_group
                            duration = max(now - frame_start_time, 0.001)
                            self._record_frame_time(duration)
                            estimated_frame_time = self._typical_frame_time
                            self.frame_progress_updated.emit(100)
                            done_units = rs_layers_done * frame_total + frame_idx
                            total_units = max(total_layers_in_group * frame_total, 1)
                            group_frac = min(done_units / total_units, 1.0)
                            self.progress_updated.emit(
                                min(int(((layer_idx + group_frac) / total_layers) * 100), 99)
                            )
                            last_progress_emit_time = now

                        # 一个层整体渲完（"Rendering layer 'X' done - total time for N frames"）
                        if rs_layer_done_match and rs_active:
                            rs_layers_done = max(rs_layers_done, 0) + 1
                            frame_total = max(rs_frame_total or total_frames, 1)
                            total_units = max(total_layers_in_group * frame_total, 1)
                            group_frac = min(rs_layers_done * frame_total / total_units, 1.0)
                            self.progress_updated.emit(
                                min(int(((layer_idx + group_frac) / total_layers) * 100), 99)
                            )
                            last_progress_emit_time = time.time()

                        # ---- 其它渲染器：只打印层开始/结束、没有帧序号时按层推进 ----
                        layer_start_match = self._LAYER_START_RE.search(output) if (multi_layer and not rs_active) else None
                        layer_done_match = rs_layer_done_match if (multi_layer and not rs_active) else None
                        if layer_start_match:
                            now = time.time()
                            if layer_start_time is not None:
                                duration = max(now - layer_start_time, 0.001)
                                self._ema_layer_time = (
                                    duration if self._ema_layer_time is None
                                    else self._ema_layer_time * 0.7 + duration * 0.3
                                )
                            # 上一层全都渲完后又出现层开始，说明进入了下一帧
                            if completed_layers >= total_layers_in_group:
                                completed_layers = 0
                            layer_progress_active = True
                            layer_estimated_time = self._ema_layer_time
                            layer_start_time = now
                            last_layer_pct_emit_time = now
                            frac = completed_layers / total_layers_in_group
                            self.frame_progress_updated.emit(min(int(frac * 100), 99))
                            group_frac = layer_steps_done / total_layer_steps if total_layer_steps else 0
                            self.progress_updated.emit(min(int(((layer_idx + group_frac) / total_layers) * 100), 99))
                            last_progress_emit_time = now
                        elif layer_done_match:
                            now = time.time()
                            if layer_start_time is not None:
                                duration = max(now - layer_start_time, 0.001)
                                self._ema_layer_time = (
                                    duration if self._ema_layer_time is None
                                    else self._ema_layer_time * 0.7 + duration * 0.3
                                )
                            layer_progress_active = True
                            layer_estimated_time = self._ema_layer_time
                            layer_start_time = None
                            completed_layers = min(completed_layers + 1, total_layers_in_group)
                            layer_steps_done = min(layer_steps_done + 1, total_layer_steps)
                            frame_done = completed_layers >= total_layers_in_group
                            self.frame_progress_updated.emit(
                                100 if frame_done else min(int(completed_layers / total_layers_in_group * 100), 99)
                            )
                            group_frac = layer_steps_done / total_layer_steps if total_layer_steps else 0
                            self.progress_updated.emit(min(int(((layer_idx + group_frac) / total_layers) * 100), 99))
                            last_progress_emit_time = now

                        # Arnold 行已单独处理；Redshift 有自己的帧序号，按层模式下也由层推进，
                        # 这些情况都不能再解析通用帧号——否则 "Rendering frame N..." 会被
                        # 误当成"这一帧已完成"，导致刚开渲就跳到接近 100%。
                        frame_match = None if (arnold_kind or layer_progress_active or rs_active) else self._parse_frame_from_output(output)
                        if frame_match:
                            current_frame = int(frame_match)
                            # 此时 frame_start_time 仍是上一帧的开始时间，用它算上一帧实测耗时
                            if frames_completed > 0:
                                duration = max(time.time() - frame_start_time, 0.001)
                                self._record_frame_time(duration)
                                estimated_frame_time = self._typical_frame_time
                            frame_start_time = time.time()
                            frame_percent_seen = False
                            last_frame_pct_emit_time = 0.0
                            self.frame_progress_updated.emit(0)
                            frames_completed += 1
                            
                            elapsed = time.time() - task_start_time
                            if frames_completed > 0 and estimated_frame_time is None:
                                estimated_frame_time = elapsed / frames_completed
                            
                            if seq_frames and current_frame in seq_frames:
                                layer_progress = frames_completed / total_frames
                            elif start_frame_num is not None and end_frame_num is not None:
                                layer_progress = (
                                    current_frame - start_frame_num + 1
                                ) / total_frames
                            else:
                                layer_progress = frames_completed / total_frames
                            total_progress = (layer_idx + layer_progress) / total_layers
                            progress = int(total_progress * 100)
                            self.progress_updated.emit(min(progress, 99))
                            last_progress_emit_time = time.time()
                except queue.Empty:
                    pass

                # 按时间的进度估算放在"每轮轮询"而不是"每条日志"里：
                # Redshift 渲一帧要好几分钟，期间可能一行日志都不输出，
                # 只有靠计时才能让进度条持续走动。
                now = time.time()
                if rs_active:
                    # Redshift：已完成的"层-帧"单元由它自己的序号给出，
                    # 当前这一帧内部用平均帧耗时估算，避免整帧卡在 0%。
                    if layer_start_time is not None and now - last_layer_pct_emit_time >= 0.5:
                        intra = self._estimate_frame_ratio(now - frame_start_time, estimated_frame_time)
                        self.frame_progress_updated.emit(int(intra * 100))
                        frame_total = max(rs_frame_total or total_frames, 1)
                        total_units = max(total_layers_in_group * frame_total, 1)
                        done_units = rs_layers_done * frame_total + (rs_frame_index - 1) + intra
                        group_frac = min(done_units / total_units, 0.99)
                        self.progress_updated.emit(
                            min(int(((layer_idx + group_frac) / total_layers) * 100), 99)
                        )
                        last_layer_pct_emit_time = now
                        last_progress_emit_time = now
                elif layer_progress_active:
                    # 层内估算：按已渲完层的平均耗时，推算当前层完成了多少
                    if (layer_estimated_time and layer_estimated_time > 0
                            and layer_start_time is not None
                            and layer_steps_done < total_layer_steps):
                        if now - last_layer_pct_emit_time >= 0.5:
                            intra = min((now - layer_start_time) / layer_estimated_time, 0.99)
                            frame_frac = min((completed_layers + intra) / total_layers_in_group, 0.99)
                            self.frame_progress_updated.emit(int(frame_frac * 100))
                            group_frac = min((layer_steps_done + intra) / total_layer_steps, 0.99)
                            self.progress_updated.emit(min(int(((layer_idx + group_frac) / total_layers) * 100), 99))
                            last_layer_pct_emit_time = now
                            last_progress_emit_time = now
                else:
                    # 不输出帧内百分比的渲染器：用历史耗时估算，
                    # 让"当前帧"在帧内也能动；真实百分比一旦出现就不再估算。
                    if not frame_percent_seen:
                        if now - last_frame_pct_emit_time >= 0.5:
                            ratio = self._estimate_frame_ratio(now - frame_start_time, estimated_frame_time)
                            self.frame_progress_updated.emit(max(0, min(99, int(ratio * 100))))
                            last_frame_pct_emit_time = now
                    if estimated_frame_time and estimated_frame_time > 0:
                        elapsed_since_last = now - last_progress_emit_time
                        if elapsed_since_last >= fallback_progress_interval:
                            total_elapsed = now - task_start_time
                            estimated_frames_done = min(total_elapsed / estimated_frame_time, total_frames)
                            layer_progress = estimated_frames_done / total_frames
                            total_progress = (layer_idx + layer_progress) / total_layers
                            progress = int(total_progress * 99)
                            self.progress_updated.emit(max(progress, 1))
                            last_progress_emit_time = now

            # 超时检测（仅在超时配置有效时启用）
            if self.timeout_per_frame > 0:
                if self.capture_output:
                    # 捕获输出时，使用单帧超时（有帧输出时重置计时器）
                    if time.time() - frame_start_time > self.timeout_per_frame:
                        if self.capture_output and hasattr(self, '_reader_stop_flag'):
                            self._reader_stop_flag.set()
                        self.process.terminate()
                        self.process.wait(5)
                        self._timed_out = True
                        self.status_changed.emit(self.task_id, RenderStatus.TIMEOUT)
                        self.log_updated.emit("渲染超时", "ERROR")
                        return False
                else:
                    # 不捕获输出时，使用任务总超时（基于进程启动时间）
                    if time.time() - task_start_time > self.timeout_per_frame:
                        self.process.terminate()
                        self.process.wait(5)
                        self._timed_out = True
                        self.status_changed.emit(self.task_id, RenderStatus.TIMEOUT)
                        self.log_updated.emit("渲染超时", "ERROR")
                        return False

            time.sleep(self._poll_interval)

        # 处理剩余输出
        if self.capture_output and hasattr(self, '_reader_stop_flag'):
            self._reader_stop_flag.set()
        if self.capture_output and hasattr(self, '_reader_thread'):
            self._reader_thread.join(timeout=2)
        if self.capture_output and hasattr(self, '_output_queue'):
            try:
                while True:
                    output = self._output_queue.get_nowait()
                    if output is None:
                        break
                    output = output.strip()
                    # 顺手收集 Maya 报的错，失败时用来定位真因
                    self._capture_error_line(output)
                    should_emit = True
                    if "uses Arnold" in output or ".dll:" in output or output.startswith("#"):
                        should_emit = False
                    elif ((output.startswith("00:00:") or output.startswith("00:01:"))
                          and not self._ARNOLD_FRAME_RE.search(output)
                          and not self._ARNOLD_PERCENT_RE.search(output)):
                        # Arnold 的时间戳行：启动信息丢掉，但逐帧进度行要留下
                        should_emit = False
                    elif output == "" or output == "|":
                        should_emit = False
                    if should_emit:
                        self.log_updated.emit(output, "INFO")
            except queue.Empty:
                pass

        if self.process.returncode != 0:
            self.log_updated.emit(
                f"渲染命令退出码: {self.process.returncode}",
                "ERROR",
            )
            
            if self.process.returncode == 2:
                self._emit_failure_diagnosis()
            
            elif abs(self.process.returncode) == 211:
                self._emit_failure_diagnosis()
            
            return False

        # 进程正常退出时，最后一行完成标记可能还在管道里没被主循环读到，
        # 这里补发一次，保证"当前帧"在结束时一定回到 100%。
        self.frame_progress_updated.emit(100)

        return True

    def _parse_frame_from_output(self, output: str) -> str:
        patterns = [
            r"Rendering frame (\d+)",
            r"Frame (\d+) of",
            r"frame (\d+):",
            r"Rendering \[([^]]+)\] frame (\d+)",
            r"frame: (\d+)",
            r"Frame: (\d+)",
            r"Rendering (\d+)",
            r"rendered frame (\d+)",
            r"rendering frame #(\d+)",
            r"rendering frame (\d+)",
            r"frame (\d+) rendered",
            r"Frame (\d+) rendered",
            r"frame (\d+) /",
            r"Frame (\d+) /",
            r"(\d+)% of image",
            r"(\d+)% complete",
            r"(\d+)% done",
        ]
        for pattern in patterns:
            match = re.search(pattern, output, re.IGNORECASE)
            if match:
                # "Rendering [layer] frame N" 有2个捕获组，取最后一个（帧号）
                return match.group(match.lastindex)
        return None

    # Arnold 的日志里没有帧号：每渲一帧开头会打一次 "rendering image at ..."，
    # 期间打一串 "N% done"。本工具每个渲染进程只渲一个层的连续帧，所以按出现
    # 次序就能数出当前是第几帧（实测 2 层 x 2 帧 -> "rendering image at" 出现 4 次）
    _ARNOLD_FRAME_RE = re.compile(r"rendering image at", re.IGNORECASE)
    _ARNOLD_PERCENT_RE = re.compile(r"(\d+)%\s+done", re.IGNORECASE)

    def _parse_arnold_progress(self, output: str):
        """识别 Arnold 的逐帧信号：('frame', None) / ('percent', 0-100) / (None, None)"""
        if self._ARNOLD_FRAME_RE.search(output):
            return "frame", None
        match = self._ARNOLD_PERCENT_RE.search(output)
        if match:
            return "percent", int(match.group(1))
        return None, None

    # 当前这一帧的渲染百分比。各渲染器命令行里报进度的官方格式：
    #   Arnold      "5% done"                          （需 -ai:lve 2 提高日志详细度）
    #   V-Ray       "V-Ray: 50%" / "50 % completed"    （System > Progress increment 控制打印间隔）
    #   Mental Ray  "progr: 50.0% rendered"
    #   Maya        "[PROGRESS] Percentage of rendering done: 50"
    #   Octane      "Octane: Refreshed image, 500 samples per pixel of 1000"
    # Redshift 的命令行输出里没有逐帧百分比，只能按帧数算，这里不猜。
    _FRAME_PERCENT_RES = [
        re.compile(r"(\d{1,3})%\s+done", re.IGNORECASE),
        re.compile(r"V-Ray:\s*(\d{1,3})\s*%", re.IGNORECASE),
        re.compile(r"(\d{1,3})\s*%\s*completed", re.IGNORECASE),
        re.compile(r"progr:\s*([0-9.]+)%\s+rendered", re.IGNORECASE),
        re.compile(r"Percentage of rendering done:\s*([0-9.]+)", re.IGNORECASE),
        re.compile(r"\[PROGRESS\]\s*([0-9.]+)\s*percent", re.IGNORECASE),
    ]
    _OCTANE_PERCENT_RE = re.compile(
        r"Refreshed image,\s*(\d+)\s*samples per pixel of\s*(\d+)", re.IGNORECASE
    )
    _FRAME_DONE_RE = re.compile(r"\|\s*render done", re.IGNORECASE)
    # Redshift 的按层输出：开始 / 完成（一条命令里渲多个层时用于按层推进度）
    _LAYER_START_RE = re.compile(r"Rendering layer '([^']+)', frame (\d+)")
    _LAYER_DONE_RE = re.compile(r"Rendering layer '([^']+)' done - total time for (\d+) frames")
    # Redshift 自带的帧序号："Rendering layer 'X', frame 101 (1/2)" 里的 (1/2)
    # 是「该层第几帧 / 该层总帧数」，每渲一帧都会打印一次，是最可靠的帧进度来源。
    _RS_LAYER_FRAME_RE = re.compile(
        r"Rendering layer '([^']+)', frame (\d+) \((\d+)/(\d+)\)"
    )
    # Redshift 3.5.24 起帧完成时会多打印一行，同样带 (i/total)
    _RS_FRAME_DONE_RE = re.compile(
        r"Frame done - total time for layer '([^']+)', frame (\d+) \((\d+)/(\d+)\)"
    )

    def _parse_frame_percent(self, output: str):
        """从渲染输出里读出当前这一帧的渲染百分比，读不到返回 None"""
        match = self._OCTANE_PERCENT_RE.search(output)
        if match:
            done = int(match.group(1))
            total = int(match.group(2))
            if total > 0:
                return max(0, min(100, int(done * 100.0 / total)))
            return None
        for pattern in self._FRAME_PERCENT_RES:
            match = pattern.search(output)
            if match:
                try:
                    value = float(match.group(1))
                except ValueError:
                    continue
                return max(0, min(100, int(value)))
        return None

    def _is_arnold_noise(self, output: str) -> bool:
        """开了 Arnold 逐帧进度后日志会翻十几倍（统计行），这些不进日志面板。

        只保留：逐帧信号、WARNING/ERROR、以及非 Arnold 日志格式的行。
        """
        if not self.arnold_frame_progress:
            return False
        if not re.match(r"^\d\d:\d\d:\d\d\s+\d+MB", output):
            return False  # 不是 Arnold 的日志格式，照常显示
        if self._ARNOLD_FRAME_RE.search(output) or self._ARNOLD_PERCENT_RE.search(output):
            return False
        return "WARNING" not in output and "ERROR" not in output

    # Maya 自己报的错。失败时把这行原样亮出来，比按退出码猜四条原因有用得多。
    # 不能只认英文 "Error:"：中文 Windows 上 Maya 打的是「错误:」，而工具按 UTF-8
    # 读子进程输出，中文前缀会变成乱码（如 "????:"），前缀就匹配不上了。
    # 所以同时认这些语言无关的消息片段。
    _MAYA_ERROR_RE = re.compile(
        r"^Error:|^错误:|Maya exited with status|Maya binary file parse error|"
        r"Cannot load scene|Unknown Maya file version|No object matches name|"
        r"failed to render|Error reading file|Errors have occurred|"
        r"No render layers are marked as renderable|"
        r"License error|internally aborted|Cannot open renderer description file|"
        r"Could not find renderer|Failed to load|Permission denied|"
        r"file: .* line \d+:",
        re.IGNORECASE,
    )

    def _capture_error_line(self, output: str):
        """收集渲染输出里 Maya 报的错误行，供失败时诊断用"""
        if not self._MAYA_ERROR_RE.search(output):
            return
        # 本机首选项注册表告警（filePathEditorRegistryPrefs.mel）每次启动都刷一遍，
        # 和渲染失败无关，收进来只会把真正的报错淹没掉
        low_for_noise = output.lower()
        if "filepatheditorregistryprefs" in low_for_noise:
            return
        if output in self._maya_error_lines or len(self._maya_error_lines) >= 20:
            return
        self._maya_error_lines.append(output)

    def _targeted_hint(self) -> str:
        """按 Maya 实际报的错给针对性建议，认不出来就返回空串"""
        lowered = "\n".join(self._maya_error_lines).lower()
        if "unknown maya file version" in lowered or "corrupted file structure" in lowered:
            return ("场景文件版本比当前 Maya 版本新，这个 Maya 打不开它。"
                    "请改用版本不低于场景的 Maya，或把场景降版另存后重试")
        if "cannot load scene" in lowered or "check the scene name" in lowered:
            return "场景文件加载失败：确认文件存在、路径无乱码权限正常，且版本与当前 Maya 匹配"
        if "license" in lowered or "authorization" in lowered:
            return "许可证问题：检查渲染器授权是否可用"
        if "no object matches name" in lowered:
            return "属性不存在：通常是 Maya 版本或渲染器插件版本与场景不匹配"
        if "renderer description file" in lowered or "could not find renderer" in lowered:
            return ("渲染器没找到：当前 Maya 版本没装/没加载这个渲染器插件，"
                    "检查渲染器环境变量（MAYA_RENDER_DESC_PATH / MAYA_MODULE_PATH / 插件路径）"
                    "或改用已安装对应插件的 Maya 版本")
        if "no render layers are marked as renderable" in lowered:
            return ("场景没有可渲染的层：常见于传统渲染层（Legacy）场景被 Maya 以 Render Setup 模式打开，"
                    "旧层被整体忽略。把解析方式改成「自动（按场景判定）」重新解析，或让美术把场景层转成 Render Setup")
        if "out of memory" in lowered or "memory" in lowered:
            return "内存/显存不足：降低分辨率或简化场景后重试"
        return ""

    def _emit_failure_diagnosis(self):
        """失败诊断：先亮 Maya 的真实报错，再给针对性建议，最后才兜底猜。

        原来这里只按退出码列四条通用原因（且固定提 Redshift），真因明明就在
        输出里却不提示，等于让人在猜测里翻。
        """
        if self._maya_error_lines:
            self.log_updated.emit("Maya 报出的错误（真正的原因在这里）：", "ERROR")
            for line in self._maya_error_lines:
                self.log_updated.emit("  " + line, "ERROR")
            hint = self._targeted_hint()
            if hint:
                self.log_updated.emit("诊断: " + hint, "ERROR")
            self._maya_error_lines = []
            return
        # 一条 Maya 错误行都没抓到（例如进程被强杀）才退回按退出码猜
        self.log_updated.emit("没有捕获到 Maya 的错误输出，按退出码推测可能原因：", "ERROR")
        self.log_updated.emit("- 渲染器许可证不可用", "ERROR")
        self.log_updated.emit("- 插件冲突或未正确加载", "ERROR")
        self.log_updated.emit("- 场景损坏、版本不匹配", "ERROR")
        self.log_updated.emit("- 显存/内存不足", "ERROR")

    def _get_renderer_short_name(self) -> str:
        renderer_map = {
            "V-Ray": "vray",
            "Arnold": "arnold",
            "Maya Software": "sw",
            "Pencil+ 4 Line": "pencil4line",
            "Maya Hardware": "hw",
            "Maya Hardware 2.0": "hw2",
            "Redshift": "redshift",
            "RenderMan": "renderman",
            "Mental Ray": "mr",
            "IRay": "iray",
            "FinalRender": "fr",
            "Octane": "octane",
        }
        return renderer_map.get(self.renderer, "sw")

    def _append_thread_args(self, cmd, renderer_short):
        """按渲染器追加 CPU 线程参数。

        各渲染器的命令行参数不同（参照 Deadline 的 MayaCmd 插件实现）：
            Maya Software/Hardware -> -n
            V-Ray                  -> -threads
            Mental Ray             -> -rt
            Arnold                 -> -ai:threads
            RenderMan              -> -setPref rfmBatchThreads
        Redshift/Octane 等 GPU 渲染器的线程在场景里设置，命令行不接受该参数。
        """
        if self.thread_count <= 1 or not renderer_short:
            return
        if renderer_short in ("sw", "hw", "hw2"):
            cmd.extend(["-n", str(self.thread_count)])
        elif renderer_short == "vray":
            cmd.extend(["-threads", str(self.thread_count)])
        elif renderer_short == "mr":
            cmd.extend(["-rt", str(self.thread_count)])
        elif renderer_short == "arnold":
            cmd.extend(["-ai:threads", str(self.thread_count)])
        elif renderer_short == "renderman":
            cmd.extend(["-setPref", f"rfmBatchThreads {self.thread_count}"])

    def _emit_layer_status(self, layer_names, status):
        """通知界面：这些渲染层已经渲完/优先帧渲完，用于逐层打标记"""
        for name in layer_names:
            self.layer_status_changed.emit(name, status)

    def _skip_existing_mel(self, renderer_short, force=False):
        """跳过已存在帧的 MEL（仅兼容模式）；没有可用的返回空串"""
        if not force and not self.skip_existing_frames:
            return ""
        if not self.skip_compatible_mode:
            return ""
        if renderer_short not in self._renderer_skip_map:
            return ""
        return self._get_skip_existing_mel()

    def _add_pre_render(self, cmd, renderer_short, force_skip=False):
        """把「覆盖帧率」和「跳过已存在帧」合并成一条 -preRender。

        Render.exe 没有 fps 参数，官方做法是用 -preRender 在渲染前执行 MEL：
        currentUnit -time "pal";（支持的 time unit 见 currentUnit 命令文档）
        """
        parts = []
        if self.fps_override:
            parts.append('currentUnit -time "{}";'.format(self.fps_override))
        skip_mel = self._skip_existing_mel(renderer_short, force=force_skip)
        if skip_mel:
            parts.append(skip_mel)
        if parts:
            cmd.extend(["-preRender", " ".join(parts)])

    def pause(self):
        self.is_paused = True
        if self.process and self.process.poll() is None and NtSuspendProcess:
            try:
                handle = ctypes.c_void_p(int(self.process._handle))
                NtSuspendProcess(handle)
            except Exception:
                pass

    def resume(self):
        self.is_paused = False
        if self.process and self.process.poll() is None and NtResumeProcess:
            try:
                handle = ctypes.c_void_p(int(self.process._handle))
                NtResumeProcess(handle)
            except Exception:
                pass

    def stop(self):
        self.is_stopped = True
        self.is_paused = False
        if self.process and self.process.poll() is None:
            self.process.terminate()
