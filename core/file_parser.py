# -*- coding: utf-8 -*-
import os
import re
import json
import time
import codecs
import threading
import subprocess
import tempfile
from collections import deque
from typing import List, Tuple, Dict, Any

from .original_env import clean_child_env

# 导入 maya-scenefile-parser 库
try:
    from maya_scenefile_parser import MayaAsciiParser, MayaBinaryParser
except ImportError:
    MayaAsciiParser = None
    MayaBinaryParser = None

# 默认 Maya 相机名称
DEFAULT_MAYA_CAMERAS = {'persp', 'top', 'front', 'side'}


def is_master_render_layer(name: str) -> bool:
    """是不是场景/引用文件的 master 层。

    Maya 只有一个真正的 master 层（defaultRenderLayer）；引用文件自带的
    master 层会被 Maya 加前缀改名，常见形式有：
        refA:defaultRenderLayer      带命名空间
        ref_scene2_defaultRenderLayer  无命名空间，用文件名加下划线
        _defaultRenderLayer          文件名以数字开头，命名空间退化成下划线
    这些都不是可挑选的渲染层，批渲染也不该单独渲染。defaultRenderLayer1/2
    这类重复 master 同理。
    """
    short = str(name or '').split('|')[-1]
    # 先去掉命名空间（冒号），再去掉引用前缀（下划线）
    tail = short.rsplit(':', 1)[-1].rsplit('_', 1)[-1]
    if tail == 'defaultRenderLayer':
        return True
    suffix = tail[len('defaultRenderLayer'):]
    return tail.startswith('defaultRenderLayer') and suffix.isdigit()

# Maya time unit -> 帧率。mayapy 扫描脚本与外部 .ma 解析共用同一张表
FPS_TABLE = {'film': 24.0, 'pal': 25.0, 'ntsc': 30.0, 'show': 48.0,
             'palf': 50.0, 'ntscf': 60.0, 'game': 15.0}

# mayapy 侧的场景扫描脚本。__SCENE_PATH__ 与 __FORCE_RS__ 由 FileParser 注入。
#
# 场景可能是 legacy 渲染层，也可能是 Render Setup（Maya 2017+），两套系统的
# 覆盖存放在完全不同的位置，必须分别读取：
#   legacy      -> 层自己的 adjustments 数组，时间类的值以秒存储，要乘帧率
#   Render Setup-> absUniqueOverride 节点，只能用 Autodesk 的 model API 读，
#                  因为它的 attrValue 是动态 time 属性，getAttr 同样只给秒
_MAYAPY_SCAN_SCRIPT = u'''# -*- coding: utf-8 -*-
import json
import sys

try:
    reload(sys)
    sys.setdefaultencoding('utf-8')
except Exception:
    pass

def _stage(name):
    """往 stderr 写一条阶段标记并立即刷新。

    写 stderr 是为了不污染 stdout 里的 JSON 结果；同时刷新 C 运行时缓冲区，
    否则 Maya 的 C++ 警告会攒在 4KB 缓冲里迟迟不吐给父进程，看着像没干活。
    """
    try:
        sys.stderr.write('###STAGE:' + str(name) + '###\\n')
        sys.stderr.flush()
    except Exception:
        pass
    try:
        import ctypes
        ctypes.CDLL(None).fflush(None)
    except Exception:
        pass


_stage('python_ready')
import maya.standalone
_stage('maya_init_start')
maya.standalone.initialize()
_stage('maya_init_done')
import maya.cmds as cmds

SCENE = __SCENE_PATH__
RENDER_LAYER_MODE = __RENDER_LAYER_MODE__

FPS_TABLE = {'film': 24.0, 'pal': 25.0, 'ntsc': 30.0, 'show': 48.0,
             'palf': 50.0, 'ntscf': 60.0, 'game': 15.0}
DEFAULT_CAMERAS = ('persp', 'top', 'front', 'side')
FRAME_PLUGS = {
    'defaultRenderGlobals.startFrame': 'start',
    'defaultRenderGlobals.endFrame': 'end',
    'defaultRenderGlobals.byFrameStep': 'step',
}


def safe(func, default=None):
    try:
        return func()
    except Exception:
        return default


def as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


# 场景里若有未加载渲染器的节点，Maya 打开 .ma 时 setAttr 会报「没有匹配的对象」，
# 整个脚本以非零码退出、解析就白做了，所以要先加载渲染器插件。
#
# 关键：只加载当前选定的那一个。以前这里是 mtoa/redshift4maya/vrayformaya
# 三个全加载，结果用 Arnold 解析也会把 Redshift 的 MEL override 和许可证检查
# 一起拉起来（实测这三个插件 autoload 都是关的，是我们主动加载的）。
# 插件名由外部按渲染器注入，None 表示不加载任何渲染器插件。
_PLUGIN = __PLUGIN_NAME__
if _PLUGIN:
    _stage('load_plugin:' + str(_PLUGIN))
    try:
        cmds.loadPlugin(_PLUGIN, quiet=True)
    except Exception:
        pass
_stage('plugin_ready')

# 场景打不开时要记下来：不同 Maya 版本能打开的文件版本不同（2020 打不开 2022
# 存的 .mb），打不开时场景还是空的，层列表自然为空。把这个错误带回主程序，
# 才能换一个版本的 mayapy 重试，而不是误报成「没有读到任何渲染层」
OPEN_ERROR = ''
_stage('open_scene')
try:
    # prompt=False：后台窗口隐藏时若弹出「文件版本过新」等确认框，Maya 会永远等点击
    cmds.file(SCENE, open=True, force=True, prompt=False)
except Exception as exc:
    OPEN_ERROR = str(exc)
_stage('scene_opened')


def scene_fps():
    unit = safe(lambda: cmds.currentUnit(query=True, time=True), 'film')
    fps = safe(lambda: float(cmds.playbackOptions(query=True, fps=True)), 0.0)
    if not fps or fps <= 0:
        fps = FPS_TABLE.get(unit, 24.0)
    return fps


FPS = scene_fps()


def render_layer_mode():
    # auto 按场景判定；legacy / renderSetup 是主界面里用户明确指定的解析方式。
    # 明确指定时必须严格只解析对应的层系统，不能回退到另一套系统。
    #
    # 只看本场景的节点：引用文件里的 renderSetup 会以「命名空间:renderSetup」
    # 的形式出现，把它算进来会让传统层场景被误判成 Render Setup，
    # 结果引用层一个都读不到。
    if RENDER_LAYER_MODE in ('legacy', 'renderSetup'):
        return RENDER_LAYER_MODE
    local_setups = [n for n in as_list(safe(lambda: cmds.ls(type='renderSetup'), []))
                    if ':' not in str(n).split('|')[-1]]
    return 'renderSetup' if local_setups else 'legacy'


def global_range():
    # 渲染帧范围看 defaultRenderGlobals，不是时间轴，两者互相独立
    start = safe(lambda: cmds.getAttr('defaultRenderGlobals.startFrame'), None)
    end = safe(lambda: cmds.getAttr('defaultRenderGlobals.endFrame'), None)
    step = safe(lambda: cmds.getAttr('defaultRenderGlobals.byFrameStep'), None)
    if step is None:
        step = safe(lambda: cmds.getAttr('defaultRenderGlobals.byFrame'), 1.0)
    animation = safe(lambda: cmds.getAttr('defaultRenderGlobals.animation'), True)
    if start is None:
        start = safe(lambda: cmds.playbackOptions(query=True, min=True), 1)
    if end is None:
        end = safe(lambda: cmds.playbackOptions(query=True, max=True), start)
    step = float(step) if step else 1.0
    if not animation:
        end = start
    return float(start), float(end), step


GLOBAL_START, GLOBAL_END, GLOBAL_STEP = global_range()


def legacy_overrides(layer):
    overrides = {}
    count = safe(lambda: cmds.getAttr(layer + '.adjustments', size=True), 0) or 0
    for index in range(count):
        base = layer + '.adjustments[' + str(index) + ']'
        plugs = as_list(safe(
            lambda: cmds.listConnections(base + '.plug', source=True, plugs=True), []))
        if not plugs:
            continue
        plug = plugs[0]
        value = safe(lambda: cmds.getAttr(base + '.value'), None)
        if value is not None and safe(lambda: cmds.getAttr(plug, type=True), '') == 'time':
            value = float(value) * FPS
        overrides[plug] = value
    return overrides


def internal_time_to_frames(value):
    """Render Setup 覆盖值里的 time 属性是 Maya 内部时间单位（6000/秒），
    不是秒；换回当前场景帧号要按帧率换算，不能直接乘 FPS。
    """
    try:
        return float(value) / 6000.0 * FPS
    except (TypeError, ValueError):
        return value


RENDER_SETUP_BASE_FRAMES = {}


def render_setup_overrides():
    try:
        from maya.app.renderSetup.model import renderSetup as rsmod
        layers = rsmod.instance().getRenderLayers()
    except Exception:
        return {}

    result = {}

    def walk(node, overrides):
        for child in as_list(safe(lambda: node.getChildren(), [])):
            for ovr in as_list(safe(lambda: child.getOverrides(), [])):
                attribute = safe(lambda: ovr.attributeName(), '')
                if not attribute:
                    continue
                if not safe(lambda: bool(ovr.isEnabled()), True):
                    continue
                target = safe(lambda: ovr.targetNodeName(), '') or 'defaultRenderGlobals'
                plug = target + '.' + attribute
                # 打开 Render Setup 场景时当前可见层的覆盖已生效，直接读
                # defaultRenderGlobals 会拿到覆盖后的值。applyOverride 节点的
                # original 保存的是覆盖前的基础值，用它恢复全局基础帧范围。
                frame_key = FRAME_PLUGS.get(plug)
                if frame_key and frame_key not in RENDER_SETUP_BASE_FRAMES:
                    for apply_node in as_list(safe(lambda o=ovr: o.getApplyOverrides(), [])):
                        original = safe(
                            lambda a=apply_node: float(a.getOriginalPlug().asDouble()),
                            None)
                        if original is not None:
                            RENDER_SETUP_BASE_FRAMES[frame_key] = original
                            break
                # startFrame/endFrame 是 time 属性；override API 返回 Maya 内部
                # 时间单位（6000/秒），必须换算成当前场景帧号。
                is_time = safe(lambda: cmds.getAttr(plug, type=True), '') == 'time'
                multiply = safe(lambda: ovr.getMultiply(), None)
                if multiply is None:
                    value = safe(lambda: ovr.getAttrValue(), None)
                    if is_time and value is not None:
                        value = internal_time_to_frames(value)
                    overrides[plug] = value
                else:
                    offset = safe(lambda: ovr.getOffset(), None) or 0.0
                    if is_time:
                        offset = internal_time_to_frames(offset)
                    overrides[plug] = ('rel', multiply, offset)
            walk(child, overrides)

    for layer in as_list(layers):
        name = safe(lambda: layer.name(), '')
        if not name:
            continue
        overrides = {}
        walk(layer, overrides)
        if overrides:
            result[name] = overrides
    return result


def setup_legacy_layers():
    # Render Setup 给每个 setup 层配一个内部 legacy 层，名字带 rs_ 前缀，
    # 这里把它映射回美术看到的层名
    mapping = {}
    for setup in as_list(safe(lambda: cmds.ls(type='renderSetupLayer'), [])):
        nodes = as_list(safe(
            lambda: cmds.listConnections(setup + '.legacyRenderLayer',
                                         source=True, destination=False), []))
        for node in nodes:
            if safe(lambda: cmds.objectType(node), '') == 'renderLayer':
                mapping[node] = setup
    return mapping


def is_render_setup_layer_node(node, setup_map):
    """该 renderLayer 节点是否属于 Render Setup 系统。

    Render Setup 的每一层对应一个内部传统层（普通节点名带 rs_ 前缀，
    引用文件里的节点带命名空间前缀）。拿不到 setup 映射时也按 rs_
    前缀识别，和 collect_layers 里的显示名回退规则保持一致。
    """
    if node in setup_map:
        return True
    short = str(node).split('|')[-1]
    base = short.rsplit(':', 1)[-1]
    return base.startswith('rs_')


def layer_frame_range(overrides):
    start, end, step = GLOBAL_START, GLOBAL_END, GLOBAL_STEP
    base = {'start': start, 'end': end, 'step': step}
    for plug, value in (overrides or {}).items():
        key = FRAME_PLUGS.get(plug)
        if not key:
            continue
        if isinstance(value, tuple):
            value = base[key] * value[1] + value[2]
        if value is None:
            continue
        if key == 'start':
            start = float(value)
        elif key == 'end':
            end = float(value)
        else:
            step = float(value)
    if step <= 0:
        step = 1.0
    if end < start:
        end = start
    return start, end, step


def is_master_render_layer(name):
    # 引用文件自带的 master 层会被 Maya 加前缀改名：
    # ns:defaultRenderLayer / ref_scene2_defaultRenderLayer / _defaultRenderLayer，
    # 以及 defaultRenderLayer1/2 这类重复 master，都不是可挑选的渲染层
    short = str(name).split('|')[-1]
    tail = short.rsplit(':', 1)[-1].rsplit('_', 1)[-1]
    if tail == 'defaultRenderLayer':
        return True
    suffix = tail[len('defaultRenderLayer'):]
    return tail.startswith('defaultRenderLayer') and suffix.isdigit()


def collect_layers():
    mode = render_layer_mode()
    requested_mode = RENDER_LAYER_MODE if RENDER_LAYER_MODE in ('legacy', 'renderSetup') else ''
    setup_map = setup_legacy_layers()          # 内部传统层 -> RS 层显示名
    overrides_by_layer = render_setup_overrides() if mode == 'renderSetup' else {}
    items = []
    layer_renderable = {}
    seen = set()
    for node in as_list(safe(lambda: cmds.ls(type='renderLayer'), [])):
        if is_master_render_layer(node):
            continue
        is_setup_layer = is_render_setup_layer_node(node, setup_map)
        # 手动选择解析方式时严格只取对应层系统的层；
        # auto 保持原有行为，按场景自动判断。
        if requested_mode == 'renderSetup' and not is_setup_layer:
            continue
        if requested_mode == 'legacy' and is_setup_layer:
            continue
        if node in setup_map:
            name = setup_map[node]
            overrides = overrides_by_layer.get(name)
        else:
            # 拿不到 setup 映射的 rs_ 层按显示名规则去掉前缀
            name = node
            short = str(node).split('|')[-1]
            if short.startswith('rs_'):
                name = short[3:]
            elif ':' in short:
                ns, _, base = short.rpartition(':')
                if base.startswith('rs_'):
                    name = ns + ':' + base[3:]
            overrides = legacy_overrides(node)
        if name in seen:
            continue
        seen.add(name)
        items.append((name, overrides))
        # Render Setup 的「可渲染」开关存在内部 rs_ 传统层上，
        # 官方实现就是读 getAttr(rs_xxx.renderable)
        layer_renderable[name] = safe(
            lambda n=node: bool(cmds.getAttr(n + '.renderable')), True)
    items.sort(key=lambda item: item[0].lower())
    return mode, items, layer_renderable


_stage('scan_layers')
MODE, LAYER_ITEMS, LAYER_RENDERABLE = collect_layers()
_stage('layers_done')

if MODE == 'renderSetup' and RENDER_SETUP_BASE_FRAMES:
    base = {'start': GLOBAL_START, 'end': GLOBAL_END, 'step': GLOBAL_STEP}
    for key in ('start', 'end', 'step'):
        if key in RENDER_SETUP_BASE_FRAMES:
            base[key] = float(RENDER_SETUP_BASE_FRAMES[key])
    GLOBAL_START, GLOBAL_END, GLOBAL_STEP = base['start'], base['end'], base['step']

layer_frames = {}
for layer_name, layer_overrides in LAYER_ITEMS:
    layer_start, layer_end, layer_step = layer_frame_range(layer_overrides)
    layer_frames[layer_name] = {
        'start_frame': layer_start,
        'end_frame': layer_end,
        'by_frame': layer_step,
        'total_frames': int(layer_end - layer_start + 1) if layer_end >= layer_start else 1,
    }

cameras = []
for shape in as_list(safe(lambda: cmds.ls(type='camera'), [])):
    if not safe(lambda: bool(cmds.getAttr(shape + '.renderable')), False):
        continue
    parents = as_list(safe(lambda: cmds.listRelatives(shape, parent=True), []))
    camera_name = parents[0] if parents else shape
    if camera_name and camera_name not in DEFAULT_CAMERAS:
        cameras.append(camera_name)
cameras = sorted(set(cameras))

current_camera = safe(lambda: cmds.getAttr('defaultRenderGlobals.camera'), '') or ''
if not current_camera and cameras:
    current_camera = cameras[0]

result = {
    'layers': [item[0] for item in LAYER_ITEMS],
    'settings': {
        'start_frame': GLOBAL_START,
        'end_frame': GLOBAL_END,
        'by_frame': GLOBAL_STEP,
        'fps': FPS,
        'total_frames': int(GLOBAL_END - GLOBAL_START + 1) if GLOBAL_END >= GLOBAL_START else 1,
        'renderer': safe(lambda: cmds.getAttr('defaultRenderGlobals.currentRenderer'), 'Maya Software'),
        'camera': current_camera,
        'cameras': cameras,
        'resolution': '%d x %d' % (
            safe(lambda: int(cmds.getAttr('defaultResolution.width')), 1920),
            safe(lambda: int(cmds.getAttr('defaultResolution.height')), 1080),
        ),
        'layer_frames': layer_frames,
        'layer_renderable': LAYER_RENDERABLE,
        'render_layer_mode': MODE,
        'open_error': OPEN_ERROR,
    },
}

_stage('emit_json')
print('###JSON_START###')
print(json.dumps(result))
print('###JSON_END###')
# 结果已经全部输出，强制立刻结束进程，不走 Maya 的退出清理流程：
# 装了 Redshift 等第三方插件的环境里，mayapy 在退出阶段可能卡死或崩溃
# （栈在 redshift-core-vc140.dll 里），进程不退就会让父进程一直等到超时。
try:
    sys.stdout.flush()
    sys.stderr.flush()
except Exception:
    pass
_stage('json_done')
try:
    import ctypes
    ctypes.windll.kernel32.TerminateProcess(
        ctypes.windll.kernel32.GetCurrentProcess(), 0)
except Exception:
    pass
'''


def whole_int(value):
    """整数值的帧号收敛成 int；真小数（如步长 0.5）原样保留"""
    if value is None or value == '':
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number == int(number) else value


def normalize_frame_numbers(settings: dict) -> dict:
    """把 settings 里的帧号从浮点收敛成整数（原地修改并返回）。

    mayapy 读出来的帧是浮点——Maya 的 currentTime / 渲染设置帧号本来就是 float，
    所以会得到 101.0 这种值。原样存下去有两处后果：界面上显示成 "101.0"，
    以及拼进渲染命令变成 `-s 101.0 -e 140.0`。整数值统一转 int。
    """
    keys = ('start_frame', 'end_frame', 'by_frame', 'total_frames')
    for key in keys:
        if key in settings:
            settings[key] = whole_int(settings[key])

    for frames in (settings.get('layer_frames') or {}).values():
        for key in keys:
            if key in frames:
                frames[key] = whole_int(frames[key])
        # 间断帧/优先帧是帧号列表，同样要收敛
        for key in ('seq_frames', 'priority_frames'):
            if frames.get(key):
                frames[key] = [whole_int(f) for f in frames[key]]
    return settings


# 渲染器 -> Maya 插件名。解析时只加载所选渲染器的插件，避免把其他渲染器的
# MEL override 和许可证检查一起拉起来
_RENDERER_PLUGINS = {
    "arnold": "mtoa",
    "redshift": "redshift4maya",
    "v-ray": "vrayformaya",
    "vray": "vrayformaya",
    "vrayformaya": "vrayformaya",
    "mtoa": "mtoa",
}


def renderer_plugin_name(renderer) -> str:
    """把渲染器名换成要加载的 Maya 插件名；认不出来返回 None（不加载渲染器插件）"""
    if not renderer:
        return None
    return _RENDERER_PLUGINS.get(str(renderer).strip().lower())


class ParseCancelled(Exception):
    """解析被用户取消（界面上的「取消解析」）。"""


class ParseCancelToken(object):
    """单个解析任务的取消令牌：界面线程 cancel()，解析线程 is_cancelled() 轮询。

    每个任务一个，互不影响；基于 Event，跨线程安全。
    """

    def __init__(self):
        self._event = threading.Event()

    def cancel(self):
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()


# ── mayapy 解析超时与监控策略 ──
# 停滞判死（秒）：CPU 时间与磁盘/管道 IO 连续这么久毫无增长才判死。
# 不能只看 stdout 沉默——Maya 在 C++ 内核里读大场景时可能几分钟不打印日志，
# 但 CPU 和磁盘读写一直在动，那属于正常工作，绝不能误杀。
MAYAPY_STALL_TIMEOUT = 300
# 所有候选 mayapy 版本共享的总墙钟预算（秒，15 分钟）：
# 防止「每个候选各等十几分钟、三个候选累加半小时」的失控等待。
MAYAPY_TOTAL_BUDGET = 900

_STAGE_LINE_RE = re.compile(r'^\s*###STAGE:([A-Za-z0-9_:.\-|]+)###\s*$')
_STAGE_LABELS = {
    'python_ready': 'Python 环境已就绪',
    'maya_init_start': '正在初始化 Maya 内核',
    'maya_init_done': 'Maya 内核初始化完成',
    'plugin_ready': '渲染器插件就绪',
    'open_scene': '正在打开场景文件（加载引用与缓存）',
    'scene_opened': '场景文件已打开',
    'scan_layers': '正在读取渲染层与帧覆盖',
    'layers_done': '渲染层读取完成',
    'emit_json': '正在生成解析结果',
    'json_done': '解析结果已输出',
}


def mayapy_stage_label(stage_key: str) -> str:
    """把扫描脚本里的英文阶段标记翻译成界面可直接显示的中文。"""
    stage_key = str(stage_key or '').strip()
    if stage_key.startswith('load_plugin:'):
        return '正在加载渲染器插件 ' + stage_key.split(':', 1)[1]
    return _STAGE_LABELS.get(stage_key, stage_key or '启动中')


def _read_process_vitals(proc):
    """读取子进程的 (累计 CPU 秒数, IO 字节数)，读不到返回 None。

    直接用 Windows 原生 API（GetProcessTimes / GetProcessIoCounters），
    不依赖第三方 psutil，打包后零额外依赖。
    """
    if os.name != 'nt':
        return None
    try:
        import ctypes
        from ctypes import wintypes

        handle = getattr(proc, '_handle', None)
        if not handle or proc.poll() is not None:
            return None
        h = wintypes.HANDLE(int(handle))
        k32 = ctypes.windll.kernel32

        class _FILETIME(ctypes.Structure):
            _fields_ = [('lo', wintypes.DWORD), ('hi', wintypes.DWORD)]

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [('read_ops', ctypes.c_ulonglong),
                        ('write_ops', ctypes.c_ulonglong),
                        ('other_ops', ctypes.c_ulonglong),
                        ('read_bytes', ctypes.c_ulonglong),
                        ('write_bytes', ctypes.c_ulonglong),
                        ('other_bytes', ctypes.c_ulonglong)]

        ct, et, kt, ut = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        cpu_sec = 0.0
        if k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et),
                               ctypes.byref(kt), ctypes.byref(ut)):
            kt_ticks = (kt.hi << 32) | kt.lo
            ut_ticks = (ut.hi << 32) | ut.lo
            cpu_sec = (kt_ticks + ut_ticks) / 10000000.0

        ioc = _IO_COUNTERS()
        io_bytes = 0
        if k32.GetProcessIoCounters(h, ctypes.byref(ioc)):
            io_bytes = int(ioc.read_bytes + ioc.write_bytes + ioc.other_bytes)
        return (cpu_sec, io_bytes)
    except Exception:
        return None


def _kill_process_tree(proc):
    """连子进程拉起的孙进程一起杀掉，不留孤儿进程拖慢下一次解析。"""
    if proc is None:
        return
    if os.name == 'nt' and proc.poll() is None:
        try:
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                timeout=10,
            )
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def _decode_pipe_line(raw) -> str:
    """管道里既有 Python 输出的 UTF-8，也有 Maya C++ 输出的本地编码（中文 Windows 是 GBK）。

    按行尝试 UTF-8，失败再退回 GBK，避免 Maya 的中文提示全变成乱码方块。
    """
    if isinstance(raw, str):
        return raw
    if not raw:
        return ''
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        try:
            return raw.decode('gbk', errors='replace')
        except Exception:
            return raw.decode('utf-8', errors='replace')


def _pump_pipe(pipe, parts, tail, is_stderr, lock, state):
    """持续抽空子进程的 stdout/stderr，避免管道写满把 Maya 憋死。

    同时把最后几百行正文留在 tail 里供超时/报错时展示现场；
    扫描脚本发来的阶段标记用来更新 state['stage']，不混进正文日志。
    """
    try:
        for raw_line in iter(pipe.readline, b''):
            if not raw_line:
                break
            line = _decode_pipe_line(raw_line)
            is_stage = False
            with lock:
                if is_stderr:
                    m = _STAGE_LINE_RE.search(line)
                    if m:
                        key = m.group(1).strip()
                        state['stage_key'] = key
                        state['stage'] = mayapy_stage_label(key)
                        state['stage_time'] = time.time()
                        is_stage = True
                parts.append(line)
                if not is_stage and line.strip():
                    tail.append(line.rstrip('\r\n'))
    except Exception:
        pass


def parse_scene(file_path: str, use_mayapy: bool = False,
                render_setup_enabled: bool = False, render_layer_mode: str = None,
                renderer: str = None, mayapy_path: str = None, cancel_token=None,
                progress_callback=None):
    """解析场景文件的统一入口，界面侧只调这一个。

    .mb 和勾选 mayapy 时由 FileParser 自己起 mayapy 子进程；.ma 文本解析
    交给 parse_process 的常驻子进程——正则扫描是纯 CPU 的 Python 代码，
    留在界面进程里即使放在线程中也会抢 GIL，大场景会让窗口卡顿。

    cancel_token 由界面传入，用户点「取消解析」时会被置位，解析随即中断
    并抛 ParseCancelled（mayapy 进程 / 文本解析进程会被杀掉）。
    progress_callback 仅在 mayapy 阶段切换时被调用：fn(stage_text, mayapy_name)。
    """
    if use_mayapy or file_path.lower().endswith('.mb'):
        return FileParser(
            file_path,
            use_mayapy=use_mayapy,
            render_setup_enabled=render_setup_enabled,
            render_layer_mode=render_layer_mode,
            renderer=renderer,
            mayapy_path=mayapy_path,
            cancel_token=cancel_token,
            progress_callback=progress_callback,
        ).parse()

    # 延迟导入：parse_process 依赖本模块的 FileParser，避免循环导入
    from .parse_process import parse_text_file
    return parse_text_file(
        file_path,
        render_setup_enabled=render_setup_enabled,
        render_layer_mode=render_layer_mode,
        renderer=renderer,
        mayapy_path=mayapy_path,
        cancel_token=cancel_token,
    )


class FileParser:
    @staticmethod
    def is_valid_file(file_path: str) -> bool:
        if not os.path.exists(file_path):
            return False
        ext = os.path.splitext(file_path)[1].lower()
        return ext in ['.ma', '.mb']

    def __init__(self, file_path: str, use_mayapy: bool = False,
                 render_setup_enabled: bool = False, render_layer_mode: str = None,
                 renderer: str = None, mayapy_path: str = None, cancel_token=None,
                 progress_callback=None):
        self.file_path = file_path
        self.use_mayapy = use_mayapy
        self.progress_callback = progress_callback
        # 当前渲染器：决定解析时加载哪个渲染器插件（只加载这一个）
        self.renderer = renderer
        # 指定用哪个 mayapy 解析（跟随渲染该文件的 Maya 版本）；为空时自动检测
        self.mayapy_path = mayapy_path
        # 取消令牌：界面点「取消解析」时置位，_parse_using_mayapy 轮询到就杀掉子进程
        self.cancel_token = cancel_token
        # render_layer_mode 优先（auto / legacy / renderSetup）；
        # 旧的 render_setup_enabled 保留兼容：True 等价于强制 Render Setup
        if not render_layer_mode:
            render_layer_mode = "renderSetup" if render_setup_enabled else "auto"
        self.render_layer_mode = render_layer_mode
        # .ma 文件默认直接解析，.mb 与勾选 mayapy 时交给 mayapy
        self.content = self._read_file() if (file_path.lower().endswith('.ma') and not use_mayapy) else None
        
    @staticmethod
    def _read_text_file(path: str) -> str:
        """分块读取 .ma 文本，并在块间让出 GIL。

        文本解析在工作线程里跑，但 Python 的 re 和 str 操作全程持有 GIL。
        大场景（几百 MB 到 1 GB）一次性 read()+decode 会把界面线程饿死几秒；
        这里按 8MB 分块增量解码（处理跨块的多字节字符），每块 sleep(0) 让出
        GIL，主界面才能保持响应。
        """
        decoder = codecs.getincrementaldecoder('utf-8')('ignore')
        parts = []
        with open(path, 'rb') as f:
            while True:
                data = f.read(8 * 1024 * 1024)
                if not data:
                    break
                parts.append(decoder.decode(data))
                time.sleep(0)
        parts.append(decoder.decode(b'', True))
        return ''.join(parts)

    def _read_file(self) -> str:
        """读取Maya .ma文件内容"""
        if not os.path.exists(self.file_path):
            raise FileNotFoundError(f"文件不存在: {self.file_path}")

        return self._read_text_file(self.file_path)
        
    def parse(self):
        """解析 Maya 文件关键信息。

        .mb 是二进制，正则解析不可靠，统一交给 mayapy；勾选「使用 mayapy
        解析文件」时 .ma 也走同一条路，其余 .ma 用正则快速解析。
        """
        if self.use_mayapy or self.file_path.lower().endswith('.mb'):
            return self._parse_using_mayapy()

        return self._parse_ma_file()
    
    def _parse_ma_file(self):
        """解析 .ma 文件"""
        # 1. 解析全局帧范围（多种方式）
        start_frame = self._parse_frame_range()
        time.sleep(0)
        end_frame = self._parse_frame_range('end')
        time.sleep(0)
        by_frame = self._parse_by_frame()
        time.sleep(0)
        
        # 验证帧范围合理性：结束帧不应小于起始帧
        if end_frame < start_frame:
            end_frame = start_frame + 99  # 默认100帧范围
        
        total_frames = end_frame - start_frame + 1 if end_frame >= start_frame else 1
        
        # 2. 解析渲染器（defaultRenderGlobals.currentRenderer）
        renderer = self._parse_renderer()
        time.sleep(0)
        
        # 3. 解析相机（defaultRenderGlobals.currentCamera）
        camera = self._parse_camera()
        time.sleep(0)
        
        # 4. 解析所有相机
        cameras = self._parse_all_cameras()
        time.sleep(0)
        
        # 5. 解析分辨率
        resolution = self._parse_resolution()
        time.sleep(0)
        
        # 5.1 解析场景帧率
        fps = self._parse_fps()
        time.sleep(0)
        
        # 6. 解析渲染层与每层的「可渲染」标记（关闭的层批渲染不会渲染）
        # 一次遍历同时拿到两者，避免把引用文件读两遍
        layers, layer_renderable = self._parse_layers()
        time.sleep(0)
        
        # 7. 解析每个层的帧范围覆盖
        layer_frames = self._parse_layer_frames(layers, start_frame, end_frame, by_frame)
        time.sleep(0)
        
        actual_mode = ('renderSetup' if re.search(r'createNode\s+renderSetup\b', self.content)
                       else 'legacy')
        if self.render_layer_mode in ('legacy', 'renderSetup'):
            detected_mode = self.render_layer_mode
        else:
            detected_mode = actual_mode
        settings = {
            'start_frame': start_frame,
            'end_frame': end_frame,
            'by_frame': by_frame,
            'total_frames': total_frames,
            'fps': fps,
            'renderer': renderer,
            'camera': camera,
            'cameras': cameras,
            'resolution': resolution,
            'layer_frames': layer_frames,
            'layer_renderable': layer_renderable,
            # 手动指定解析方式时报告指定的层系统；auto 才按 .ma 文本自动判定
            'render_layer_mode': detected_mode,
        }
        
        return layers, normalize_frame_numbers(settings)
    
    def _is_cancelled(self) -> bool:
        """用户是否点了「取消解析」。"""
        token = self.cancel_token
        return bool(token is not None and token.is_cancelled())

    def _raise_if_cancelled(self):
        if self._is_cancelled():
            raise ParseCancelled("解析已取消")

    def _report_progress(self, stage_text: str, mayapy_name: str = ''):
        """把阶段进度交给界面回调；回调出问题绝不能影响解析本身。"""
        cb = self.progress_callback
        if cb is None:
            return
        try:
            cb(stage_text, mayapy_name)
        except Exception:
            pass

    def _save_parse_log(self, sections):
        """把失败/取消现场的完整 Maya 原始输出写到临时目录，返回文件路径（写失败返回空串）。"""
        try:
            log_dir = os.path.join(tempfile.gettempdir(), 'MayaBatchRender_parse_logs')
            if not os.path.isdir(log_dir):
                os.makedirs(log_dir)
            stem = os.path.splitext(os.path.basename(self.file_path))[0]
            stem = re.sub(r'[^\w\-.]+', '_', stem)[:60] or 'scene'
            log_path = os.path.join(
                log_dir, 'parse_%s_%s.log' % (stem, time.strftime('%Y%m%d_%H%M%S')))
            content = (
                'Scene: %s\nTime: %s\n\n%s\n' % (
                    self.file_path,
                    time.strftime('%Y-%m-%d %H:%M:%S'),
                    '\n\n'.join(sections),
                )
            )
            with open(log_path, 'w', encoding='utf-8', errors='replace') as f:
                f.write(content)
            return log_path
        except Exception:
            return ''

    def _parse_using_mayapy(self):
        """使用 mayapy 解析 Maya 文件（带生命体征监控、智能超时与多版本轮换）。

        规则（与产品确认）：
          - 不依赖固定 120 秒一刀切：只要子进程的 CPU 或磁盘/管道 IO 还在增长，
            就允许它慢慢读完大场景。
          - 停滞判死 MAYAPY_STALL_TIMEOUT（默认 300 秒）：CPU 与 IO 同时完全停滞
            满这么久才判定卡死，杀掉当前进程树并尝试下一个候选版本。
          - 总预算 MAYAPY_TOTAL_BUDGET（默认 900 秒 / 15 分钟）：所有候选版本
            加起来不超过这个墙钟预算，超时强杀。
          - 用户取消或失败时保留 Maya 最后的输出与完整日志文件，报错里指明
            卡在了哪个阶段，不再只给一句光秃秃的「超时」。
        """
        candidates = self._mayapy_candidates()
        if not candidates:
            scene_version = self._scene_maya_version()
            if scene_version:
                raise RuntimeError(
                    "场景由 Maya %s 保存，本机未找到 Maya %s 或更高版本的 mayapy.exe，"
                    "无法解析。请安装对应 Maya 版本，或在界面选择匹配的 Maya 版本后重试。"
                    % (scene_version, scene_version)
                )
            raise RuntimeError(
                "未找到可用的 mayapy.exe，无法解析场景文件。"
                "请检查 Maya 安装，或在界面选择对应的 Maya 版本后重试。"
            )

        script_content = (
            _MAYAPY_SCAN_SCRIPT
            .replace('__SCENE_PATH__', repr(self.file_path))
            .replace('__RENDER_LAYER_MODE__', repr(self.render_layer_mode or 'auto'))
            .replace('__PLUGIN_NAME__', repr(renderer_plugin_name(self.renderer)))
        )

        # 脚本含中文，必须显式以 UTF-8 落盘：默认编码在中文 Windows 上是 GBK，
        # 而 Maya 按脚本首行的 coding 声明以 UTF-8 读取，会直接语法错误
        with tempfile.NamedTemporaryFile(
            suffix='.py', delete=False, mode='w', encoding='utf-8'
        ) as f:
            f.write(script_content)
            temp_script = f.name

        attempts = []
        raw_sections = []
        overall_deadline = time.time() + MAYAPY_TOTAL_BUDGET

        try:
            env = clean_child_env(os.environ.copy())
            env["QT_QPA_PLATFORM"] = "offscreen"
            # 让 Python 的 print 无缓冲输出，阶段信息和 JSON 能第一时间被读到
            env["PYTHONUNBUFFERED"] = "1"
            env["MAYA_DISABLE_CER"] = "1"
            env["MAYA_DISABLE_WER"] = "1"

            for index, maya_exe in enumerate(candidates):
                self._raise_if_cancelled()

                now = time.time()
                if now >= overall_deadline and index > 0:
                    attempts.append({
                        'exe': maya_exe,
                        'reason': '已达 %d 分钟总解析预算，不再启动后续候选版本' % (MAYAPY_TOTAL_BUDGET // 60),
                        'stage': '未启动',
                        'elapsed': 0.0,
                        'tail': [],
                    })
                    break

                maya_name = os.path.basename(maya_exe)
                self._report_progress('启动 %s（候选 %d/%d）' % (
                    maya_name, index + 1, len(candidates)), '')

                proc = None
                t_out = None
                t_err = None
                lock = threading.Lock()
                stdout_parts, stderr_parts = [], []
                tail = deque(maxlen=300)
                state = {'stage': '正在启动进程', 'stage_time': time.time()}
                kill_reason = None
                killed_for_cancel = False
                start_time = time.time()

                try:
                    # 二进制模式收管道，逐行按 UTF-8/GBK 自适应解码（见 _pump_pipe）
                    proc = subprocess.Popen(
                        [maya_exe, temp_script],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        bufsize=0,
                        env=env,
                        # 不指定的话 Windows 会给 mayapy 新开一个黑框控制台
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    )
                except Exception as exc:
                    attempts.append({
                        'exe': maya_exe,
                        'reason': '启动失败: %s' % exc,
                        'stage': '启动进程',
                        'elapsed': time.time() - start_time,
                        'tail': [],
                    })
                    continue

                t_out = threading.Thread(
                    target=_pump_pipe,
                    args=(proc.stdout, stdout_parts, tail, False, lock, state))
                t_err = threading.Thread(
                    target=_pump_pipe,
                    args=(proc.stderr, stderr_parts, tail, True, lock, state))
                t_out.daemon = True
                t_err.daemon = True
                t_out.start()
                t_err.start()

                try:
                    last_reported_stage = None
                    ref_cpu, ref_io = None, None
                    ref_time = time.time()

                    while proc.poll() is None:
                        time.sleep(0.5)
                        now = time.time()

                        if self._is_cancelled():
                            _kill_process_tree(proc)
                            killed_for_cancel = True
                            kill_reason = '用户取消了解析'
                            break

                        vitals = _read_process_vitals(proc)
                        if vitals is not None:
                            if ref_cpu is None:
                                ref_cpu, ref_io, ref_time = vitals[0], vitals[1], now
                            else:
                                # CPU 增长 0.2 秒以上或任何磁盘/管道 IO 增长，都视为还在干活
                                if (vitals[0] - ref_cpu) >= 0.2 or vitals[1] != ref_io:
                                    ref_cpu, ref_io, ref_time = vitals[0], vitals[1], now

                        with lock:
                            cur_stage = state['stage']
                        if cur_stage != last_reported_stage:
                            last_reported_stage = cur_stage
                            self._report_progress(cur_stage, maya_name)

                        idle_for = now - ref_time
                        if idle_for >= MAYAPY_STALL_TIMEOUT:
                            kill_reason = (
                                '在「%s」阶段连续 %d 秒无 CPU 和磁盘读写活动，判定卡死'
                                % (cur_stage, int(idle_for)))
                            _kill_process_tree(proc)
                            break

                        if now >= overall_deadline:
                            kill_reason = '超过 %d 分钟总解析时间预算（卡在「%s」）' % (
                                MAYAPY_TOTAL_BUDGET // 60, cur_stage)
                            _kill_process_tree(proc)
                            break
                finally:
                    # 任何路径（含异常）都必须确保子进程死透、管道关净、线程收完
                    if proc is not None and proc.poll() is None:
                        _kill_process_tree(proc)
                    for t in (t_out, t_err):
                        if t is not None:
                            t.join(10)
                    for pipe in ((proc.stdout, proc.stderr) if proc is not None else ()):
                        try:
                            pipe.close()
                        except Exception:
                            pass

                elapsed = time.time() - start_time
                with lock:
                    final_stage = state['stage']
                    tail_snapshot = list(tail)
                stdout_text = ''.join(stdout_parts)
                stderr_text = ''.join(stderr_parts)
                raw_sections.append(
                    '=== 候选 %d: %s ===\n耗时: %.2fs\n退出码: %s\n终止原因: %s\n'
                    '最后阶段: %s\n--- STDOUT ---\n%s\n--- STDERR ---\n%s\n' % (
                        index + 1, maya_exe, elapsed, proc.returncode,
                        kill_reason or '正常结束', final_stage,
                        stdout_text, stderr_text))

                if killed_for_cancel or self._is_cancelled():
                    log_path = self._save_parse_log(raw_sections)
                    if log_path:
                        self._report_progress('已取消（现场日志：%s）' % log_path, '')
                    raise ParseCancelled('解析已取消')

                if kill_reason is None and proc.returncode == 0:
                    json_match = re.search(
                        r'###JSON_START###\r?\n(.*?)\r?\n###JSON_END###',
                        stdout_text, re.DOTALL)
                    if json_match:
                        try:
                            data = json.loads(json_match.group(1))
                        except Exception as exc:
                            attempts.append({
                                'exe': maya_exe,
                                'reason': '返回的 JSON 解析异常: %s' % exc,
                                'stage': final_stage,
                                'elapsed': elapsed,
                                'tail': tail_snapshot,
                            })
                            continue
                        # 与改动前保持一致：Maya 返回码为 0 且给出 JSON 就采用其结果。
                        # 部分场景打开时会对某些引用/属性报警告但仍能读出层与帧信息，
                        # 不在这里额外拦截，避免原来能用的场景被判失败。
                        settings = normalize_frame_numbers(data['settings'])
                        settings['renderer'] = self._normalize_renderer_name(
                            settings.get('renderer', ''))
                        self._report_progress(
                            '解析完成（用时 %.1f 秒）' % elapsed, '')
                        return data['layers'], settings

                    attempts.append({
                        'exe': maya_exe,
                        'reason': '进程返回码为 0，但未找到 JSON 结果（结果前可能已崩溃）',
                        'stage': final_stage,
                        'elapsed': elapsed,
                        'tail': tail_snapshot,
                    })
                elif kill_reason is None:
                    attempts.append({
                        'exe': maya_exe,
                        'reason': 'mayapy 异常退出 (返回码: %s)' % proc.returncode,
                        'stage': final_stage,
                        'elapsed': elapsed,
                        'tail': tail_snapshot,
                    })
                else:
                    attempts.append({
                        'exe': maya_exe,
                        'reason': kill_reason,
                        'stage': final_stage,
                        'elapsed': elapsed,
                        'tail': tail_snapshot,
                    })

                # 非预算耗尽导致的失败：还有下一个候选就告知界面继续换版本
                next_exists = (index + 1) < len(candidates) and time.time() < overall_deadline
                if next_exists:
                    short_reason = attempts[-1]['reason'].split('\n')[0][:60]
                    self._report_progress(
                        '准备换用 %s 重试（上一个未成功：%s）' % (
                            os.path.basename(candidates[index + 1]), short_reason), '')

            # 全部候选都没成功：落盘完整日志，报错带阶段与现场摘要
            log_path = self._save_parse_log(raw_sections)
            lines = ['mayapy解析失败（共尝试 %d 个候选版本）:' % len(attempts)]
            for i, item in enumerate(attempts, 1):
                lines.append('[%d] %s' % (i, item['exe']))
                lines.append('    阶段：%s ｜ 用时：%.1fs' % (item['stage'], item['elapsed']))
                lines.append('    原因：%s' % item['reason'])
                meaningful = [ln for ln in item['tail'] if ln.strip()][-6:]
                if meaningful:
                    lines.append('    Maya 最后输出：')
                    for ln in meaningful:
                        lines.append('      ' + ln[:180])
            if log_path:
                lines.append('完整 Maya 原始日志: %s' % log_path)
            raise RuntimeError('\n'.join(lines))
        except ParseCancelled:
            raise
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(f"mayapy解析失败: {e}")
        finally:
            try:
                if os.path.exists(temp_script):
                    os.unlink(temp_script)
            except OSError:
                pass
    
    def _scene_maya_version(self) -> str:
        """读文件头里保存该场景的 Maya 版本（.ma 的 Maya ASCII 版本 / .mb 的 HEADVERS）"""
        try:
            if self.file_path.lower().endswith('.mb'):
                with open(self.file_path, 'rb') as f:
                    head = f.read(512)
                pos = head.find(b'HEADVERS')
                if pos >= 0:
                    match = re.search(rb'([0-9]{4})', head[pos:pos + 64])
                    if match:
                        return match.group(1).decode('ascii', 'ignore')
            else:
                with open(self.file_path, 'r', encoding='utf-8', errors='ignore') as f:
                    head = f.read(2048)
                match = (re.search(r'Maya ASCII (\d{4})', head)
                         or re.search(r'requires maya "(\d{4})"', head))
                if match:
                    return match.group(1)
        except OSError:
            pass
        return ''

    def _mayapy_candidates(self) -> list:
        """按优先级列出可尝试的 mayapy。

        顺序：文件保存版本 → 调用方指定（跟随渲染该文件的 Maya）→
        其它已装版本（高到低）。已知场景保存版本时只使用不低于该版本的
        mayapy（低版本打开高版本场景可能直接崩溃），最多试 3 个。
        """
        detected = self._detect_maya_paths()
        by_version = {}
        version_by_path = {}
        for item in detected:
            version = str(item.get('version') or '')
            by_version.setdefault(version, item['mayapy'])
            version_by_path[os.path.normcase(os.path.abspath(item['mayapy']))] = version

        ordered = []
        seen = set()
        scene_version = self._scene_maya_version()

        def add(path, version=''):
            if not path or not os.path.exists(path):
                return
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                return
            if not version:
                version = version_by_path.get(key, '')
            if (scene_version and version.isdigit()
                    and version < scene_version):
                return
            seen.add(key)
            ordered.append(path)

        if scene_version:
            add(by_version.get(scene_version), scene_version)
        add(self.mayapy_path)
        for item in detected:
            add(item['mayapy'])
        return ordered[:3]
    
    def _parse_by_frame(self) -> float:
        """解析步长（byFrame）"""
        if not self.content:
            return 1.0
        
        patterns = [
            re.compile(r'setAttr "defaultRenderGlobals\.byFrame" ([\d.]+);'),
            re.compile(r'defaultRenderGlobals\.byFrame = ([\d.]+);'),
        ]
        
        for pattern in patterns:
            match = pattern.search(self.content)
            if match:
                return float(match.group(1))
        
        return 1.0
    
    def _parse_frame_range(self, key: str = 'start') -> int:
        """解析帧范围（start/end）
        
        Maya 中渲染层帧范围的继承顺序：
        1. 层覆盖（renderLayer.defaultRenderGlobals.startFrame/endFrame）
        2. playbackOptions（播放范围）- 这是 Maya 的默认全局帧范围
        3. defaultRenderGlobals（渲染设置）- 仅作为兜底
        """
        if not self.content:
            return 1 if key == 'start' else 100
        
        # 1. 优先从 playbackOptions 获取（这是 Maya 的全局帧范围标准）
        playback_pattern1 = re.compile(r'playbackOptions\s+-min\s+(\d+)\s+-max\s+(\d+)')
        playback_pattern2 = re.compile(r'setAttr.*?"playbackOptions.*?-min\s+(\d+).*?-max\s+(\d+)')
        
        playback_match = playback_pattern1.search(self.content) or playback_pattern2.search(self.content)
        if playback_match:
            if key == 'start':
                val = int(playback_match.group(1))
                if val > 0:
                    return val
            else:
                val = int(playback_match.group(2))
                if val > 0:
                    return val
        
        # 2. 从 defaultRenderGlobals 获取（作为兜底）
        if key == 'start':
            render_patterns = [
                re.compile(r'setAttr "defaultRenderGlobals\.startFrame" (\d+);'),
                re.compile(r'defaultRenderGlobals\.startFrame = (\d+);'),
            ]
        else:
            render_patterns = [
                re.compile(r'setAttr "defaultRenderGlobals\.endFrame" (\d+);'),
                re.compile(r'defaultRenderGlobals\.endFrame = (\d+);'),
            ]
        
        for pattern in render_patterns:
            match = pattern.search(self.content)
            if match:
                val = int(match.group(1))
                if val > 0:
                    return val
        
        # 2.5 缩写格式：select -ne :defaultRenderGlobals; ... setAttr ".fs" 5;
        drg_block = re.search(r'select\s+-ne\s+:defaultRenderGlobals;(.*?)(?=select\s+-ne|\Z)', self.content, re.DOTALL)
        if drg_block:
            block = drg_block.group(1)
            if key == 'start':
                fs_match = re.search(r'setAttr\s+"\.fs"\s+([\d.]+);', block)
                if fs_match:
                    val = int(float(fs_match.group(1)))
                    if val > 0:
                        return val
            else:
                ef_match = re.search(r'setAttr\s+"\.ef"\s+([\d.]+);', block)
                if ef_match:
                    val = int(float(ef_match.group(1)))
                    if val > 0:
                        return val
        
        # 3. 从 time1 属性中查找
        if key == 'start':
            time_patterns = [
                re.compile(r'setAttr "time1\.minTime" (\d+);'),
                re.compile(r'setAttr "defaultRenderGlobals\.animationParameters\.minTime" (\d+);'),
            ]
        else:
            time_patterns = [
                re.compile(r'setAttr "time1\.maxTime" (\d+);'),
                re.compile(r'setAttr "defaultRenderGlobals\.animationParameters\.maxTime" (\d+);'),
            ]
        
        for pattern in time_patterns:
            match = pattern.search(self.content)
            if match:
                val = int(match.group(1))
                if val > 0:
                    return val
        
        return 1 if key == 'start' else 100
    
    def _normalize_renderer_name(self, renderer: str) -> str:
        """标准化 Maya 内部渲染器名称为界面显示名称"""
        if not renderer:
            return ""
        renderer_lower = renderer.lower()
        if 'redshift' in renderer_lower:
            return "Redshift"
        if 'arnold' in renderer_lower or 'mtoa' in renderer_lower:
            return "Arnold"
        if 'vray' in renderer_lower or 'v-ray' in renderer_lower:
            return "V-Ray"
        if renderer_lower in ('mayasoftware', 'maya software', 'sw'):
            return "Maya Software"
        if renderer_lower in ('pencil4line', 'pencil+ 4 line', 'pencil+4 line', 'pencil4 line'):
            return "Pencil+ 4 Line"
        if renderer_lower in ('mayahardware', 'maya hardware', 'hw'):
            return "Maya Hardware"
        if renderer_lower in ('mayahardware2', 'mayahardware2.0', 'maya hardware 2.0', 'hw2'):
            return "Maya Hardware 2.0"
        if 'renderman' in renderer_lower:
            return "RenderMan"
        if renderer_lower in ('mentalray', 'mental ray', 'mr'):
            return "Mental Ray"
        return renderer

    def _parse_renderer(self) -> str:
        """解析渲染器"""
        if not self.content:
            return "Maya Software"
        
        # 优先从 defaultRenderGlobals 获取渲染器（两种格式）
        # 格式1: setAttr "defaultRenderGlobals.currentRenderer" -type "string" "rendererName";
        # 格式2: setAttr ".ren" -type "string" "rendererName";（在 defaultRenderGlobals 块内）
        # Maya 会插入 -av / -cb on 之类的标志，所以 setAttr 与属性名之间要放宽，
        # 否则这类写法会匹配不到，渲染器被误判成默认的 Maya Software
        renderer_pattern = re.compile(
            r'setAttr[^\n"]*"[^"\n]*\.(?:currentRenderer|ren)"\s+-type\s+"string"\s+"([^"]+)";'
        )
        match = renderer_pattern.search(self.content)
        if match:
            return self._normalize_renderer_name(match.group(1))
        
        # 没有明确 currentRenderer 时，Maya 默认使用 Maya Software。
        # 不通过插件/节点猜测当前渲染器，避免场景里残留 Arnold/Redshift 节点时误判。
        return "Maya Software"
    
    def _parse_camera(self) -> str:
        """解析当前相机"""
        if not self.content:
            return "persp"
        
        # 首先尝试从 defaultRenderGlobals 获取当前相机
        camera_pattern = re.compile(
            r'setAttr[^\n"]*"defaultRenderGlobals\.currentCamera"\s+-type\s+"string"\s+"([^"]+)";'
        )
        match = camera_pattern.search(self.content)
        if match:
            return match.group(1)
        
        # 如果没有设置当前相机，尝试查找自定义相机（非默认相机）
        # 相机节点格式：createNode camera -s -n "perspShape" -p "persp";
        camera_pattern = re.compile(r'createNode camera[^;]*-p\s+"([^"]+)"')
        matches = camera_pattern.findall(self.content)
        
        # 过滤掉默认相机和形状节点
        DEFAULT_CAMERAS = {'persp', 'top', 'front', 'side'}
        custom_cameras = [cam for cam in matches if cam and cam not in DEFAULT_CAMERAS and not cam.endswith('Shape')]
        
        # 如果有自定义相机，优先选择第一个
        if custom_cameras:
            return sorted(set(custom_cameras))[0]
        
        return "persp"
    
    def _parse_all_cameras(self) -> list:
        """解析所有相机（过滤掉默认相机）"""
        if not self.content:
            return []
        
        # 相机节点格式：createNode camera -s -n "perspShape" -p "persp";
        # 我们需要提取父节点名称（-p 参数），而不是形状节点名称（-n 参数）
        camera_pattern = re.compile(r'createNode camera[^;]*-p\s+"([^"]+)"')
        matches = camera_pattern.findall(self.content)
        
        # 过滤掉默认相机和形状节点
        DEFAULT_CAMERAS = {'persp', 'top', 'front', 'side'}
        valid_cameras = []
        for cam in matches:
            # 排除形状节点（以 Shape 结尾的）和默认相机
            if not cam.endswith('Shape') and cam not in DEFAULT_CAMERAS:
                valid_cameras.append(cam)
        
        # 如果没有找到自定义相机，返回空列表
        return sorted(set(valid_cameras)) or []
    
    def _parse_resolution(self) -> str:
        """解析分辨率"""
        if not self.content:
            return "1920 x 1080"
        
        width_pattern = re.compile(r'setAttr "defaultResolution\.width" (\d+);')
        height_pattern = re.compile(r'setAttr "defaultResolution\.height" (\d+);')
        
        width = width_pattern.search(self.content)
        height = height_pattern.search(self.content)
        
        width_val = int(width.group(1)) if width else 1920
        height_val = int(height.group(1)) if height else 1080
        
        return f"{width_val} x {height_val}"

    def _parse_fps(self) -> float:
        """解析场景帧率。

        Maya 的 .ma 用 time unit 表示帧率（film=24 / pal=25 / ntsc=30 ...）；
        自定义帧率会另外写在 playbackOptions 里，优先取后者。
        """
        if not self.content:
            return 24.0

        match = re.search(r'playbackOptions[^;\n]*?-fps\s+([\d.]+)', self.content)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                pass

        match = re.search(r'currentUnit[^;]*?-t(?:ime)?\s+"?([A-Za-z]+)"?', self.content)
        if match:
            return FPS_TABLE.get(match.group(1).lower(), 24.0)
        return 24.0
    
    def _layer_names_in_content(self, content) -> list:
        """从一段 .ma 文本里取出渲染层节点名（排除 master 层）"""
        pattern1 = re.compile(r'createNode renderLayer -n "([^"]+)";')
        pattern2 = re.compile(r'rename -uid "[0-9a-f]+" "([^"]+)";.*renderLayer')
        names = []
        found1 = pattern1.findall(content)
        time.sleep(0)
        found2 = pattern2.findall(content)
        time.sleep(0)
        for layer in found1 + found2:
            if layer and layer not in names and not layer.startswith('|') \
                    and not is_master_render_layer(layer):
                names.append(layer)
        return names

    def _iter_referenced_files(self, content):
        """从 .ma 文本里找出引用的 .ma 文件及层名前缀。

        Maya 会把过长的 file 命令折行，路径写在下一行（缩进开头），
        直接按行匹配会整条漏掉。这里只截取每条 file 命令附近的一小段
        来拼接折行，不对整个场景文本做替换。命令都写在行首，用字符串
        查找定位，比在大文件上跑正则快得多。
        """
        pos = content.find('\nfile ')
        while pos != -1:
            start = pos + 1
            chunk = content[start + 5: start + 5 + 8000]
            flat = re.sub(r'\r?\n[ \t]+', ' ', chunk)
            line = flat.split('\n', 1)[0]
            match = re.match(r'([^\n]*?)\s*"([^"]+\.ma)"', line, re.IGNORECASE)
            if match:
                flags, path = match.group(1), match.group(2)
                yield path.replace('\\', '/'), self._reference_layer_prefix(flags, path)
            pos = content.find('\nfile ', start)

    def _reference_layer_prefix(self, flags, path) -> str:
        """引用文件里的节点在场景中的前缀（含分隔符）。

        Maya 打开场景时会给引用节点加前缀，层名也一样：
            -ns "refA"        -> "refA:"         显式命名空间，用冒号
            -rpr "ref_scene2" -> "ref_scene2_"   命名空间由文件名派生，用下划线
            -rpr ":"          -> "_"             根命名空间，仍然用下划线
        文件名不能直接当命名空间时（以数字开头），Maya 会去掉前导数字：
            026.ma  -> "_"        层变成 _defaultRenderLayer、_xxx
            2026_shot.ma -> "_shot_"
        文件名为中文等无法作为命名空间时，Maya 不加前缀而是直接改名，
        文本里无法还原，这里返回空串。
        """
        ns_match = re.search(r'-ns\s+"([^"]*)"', flags)
        if ns_match:
            # -ns ":" 表示根命名空间（Maya 里层名不带前缀），不能当成前缀拼上去
            namespace = ns_match.group(1).strip().rstrip(':')
            return (namespace + ':') if namespace else ''

        derived = ''
        rpr_match = re.search(r'-rpr\s+"([^"]*)"', flags)
        if rpr_match:
            # -rpr ":" 也是根命名空间，但 Maya 仍用下划线连接：_层名
            derived = rpr_match.group(1).strip().strip(':').strip()
        else:
            derived = os.path.splitext(os.path.basename(path))[0]
        derived = re.sub(r'^\d+', '', derived.strip()).replace(' ', '_')
        if derived and not re.match(r'^[A-Za-z_][0-9A-Za-z_]*$', derived):
            return ''
        return derived + '_' if derived else '_'

    def _layer_blocks(self, content) -> dict:
        """一次扫出每个 renderLayer 节点的文本块（到下一个 createNode 为止）。

        旧实现用 `createNode renderLayer ...(.*?)(?=\ncreateNode|\\Z)` 加 DOTALL
        做惰性匹配，每个块都要从 createNode 一直找到下一个 createNode，在几百 MB
        的场景上单这一条正则就要半秒。改成先定位节点声明，再用 find 截取到下一个
        createNode，整份文本只扫一遍。
        """
        blocks = {}
        node_re = re.compile(r'createNode\s+renderLayer\s+-n\s+"([^"]+)";')
        for match in node_re.finditer(content):
            end = content.find('\ncreateNode', match.end())
            if end == -1:
                end = len(content)
            blocks[match.group(1)] = content[match.end():end]
            time.sleep(0)
        return blocks

    def _layer_disabled_map(self, content, blocks=None) -> dict:
        """一次扫出每个渲染层是否关闭了 Renderable。

        .ma 里这个开关写在层的 createNode 块内，而且用的是短属性名：
            createNode renderLayer -n "ch";
                setAttr ".rndr" no;
        只有关闭时才写，不写就是默认开启。老文件/手改文件也可能写全名
            setAttr "ch.renderable" no;
        两种都要认。
        """
        result = {}
        if blocks is None:
            blocks = self._layer_blocks(content)
        disabled_re = re.compile(
            r'setAttr\s+"\.(?:rndr|renderable)"\s+(?:no|0|false)\s*;', re.IGNORECASE)
        for name, block in blocks.items():
            result[name] = bool(disabled_re.search(block))
        # 全名写法 setAttr "layer.renderable" no; 用锚定在属性名后缀上的匹配，
        # 再从同一行往前截 setAttr "：直接扫 setAttr 会在几百万个 setAttr 上花半秒
        full_re = re.compile(r'\.(?:rndr|renderable)"\s+(?:no|0|false)\s*;', re.IGNORECASE)
        for match in full_re.finditer(content):
            line_start = content.rfind('\n', 0, match.start()) + 1
            prefix = content[line_start:match.start()]
            attr = re.search(r'setAttr\s+"([^"\n]+)$', prefix)
            if attr:
                result[attr.group(1)] = True
        return result

    def _walk_scene_layers(self, content=None, prefix='', visited=None, depth=0):
        """遍历本文件与所有引用文件里的渲染层，产出 (显示名, 是否可渲染)。

        引用文件里的层在 Maya 里带命名空间前缀（prefix 已含分隔符），
        层本身是否关闭渲染，要在它自己的文件内容里查 renderable。
        """
        if content is None:
            content = self.content or ''
        if visited is None:
            visited = {os.path.normcase(os.path.abspath(self.file_path))}
        if not content or depth > 8:
            return
        requested_mode = (self.render_layer_mode
                          if self.render_layer_mode in ('legacy', 'renderSetup') else '')
        blocks = self._layer_blocks(content)
        disabled = self._layer_disabled_map(content, blocks)
        time.sleep(0)
        for layer in self._layer_names_in_content(content):
            # 手动选择解析方式时严格只取对应层系统的层：
            # Render Setup 内部层的节点名带 rs_ 前缀（引用层带命名空间前缀）
            if requested_mode:
                short = str(layer).split('|')[-1]
                base = short.rsplit(':', 1)[-1]
                layer_system = 'renderSetup' if base.startswith('rs_') else 'legacy'
                if layer_system != requested_mode:
                    continue
            name = (prefix + layer) if prefix else layer
            yield name, not disabled.get(layer, False)
        for path, ref_prefix in self._iter_referenced_files(content):
            try:
                real = os.path.normcase(os.path.abspath(path))
            except (OSError, ValueError):
                continue
            if real in visited or not os.path.isfile(path):
                continue
            visited.add(real)
            try:
                ref_content = self._read_text_file(path)
            except OSError:
                continue
            for item in self._walk_scene_layers(
                    ref_content, prefix + ref_prefix, visited, depth + 1):
                yield item

    def _parse_layers(self):
        """一次遍历拿到所有渲染层和每层的可渲染状态（含引用文件里的层）。

        官方行为：批渲染只渲染 renderable 为 true 的层。
        """
        layers = []
        layer_renderable = {}
        for name, renderable in self._walk_scene_layers():
            if name not in layer_renderable:
                layer_renderable[name] = renderable
            if name not in layers:
                layers.append(name)
        layers.sort()
        return layers, layer_renderable
    
    @staticmethod
    def _collect_layer_frame_overrides(content, layers):
        """一次扫出每个渲染层的 startFrame / endFrame 覆盖值。

        返回 {(层名, 'start'|'end'): 值}。同一层有多种写法时按原解析优先级取值：
        defaultRenderGlobals > overrides[n].defaultRenderGlobals > 层自身属性
        > renderLayerData > 短赋值形式。
        """
        layers = set(layers or [])
        # (层, key) -> (优先级, 值)；数字越小优先级越高
        best = {}
        # [^"] 不能跨行：setAttr 行都很短，若允许匹配跨多个引号区间会在
        # 85MB 的场景上退化成好几秒的回溯
        attr_re = re.compile(
            r'setAttr\s+"([^"\n]*?\.(?:startFrame|endFrame))"\s+([\d.]+);')
        for match in attr_re.finditer(content):
            attr = match.group(1)
            key = 'start' if attr.endswith('.startFrame') else 'end'
            head = attr[:attr.rfind('.')]
            prio = 3
            if head.endswith('.defaultRenderGlobals'):
                head = head[:-len('.defaultRenderGlobals')]
                ov = re.search(r'\.overrides\[\d+\]$', head)
                if ov:
                    head = head[:ov.start()]
                    prio = 2
                else:
                    prio = 1
            elif head.startswith('renderLayerData.'):
                head = head[len('renderLayerData.'):]
                prio = 4
            if head not in layers:
                continue
            item = (head, key)
            old = best.get(item)
            if old is None or prio < old[0]:
                best[item] = (prio, float(match.group(2)))
            time.sleep(0)
        # 短赋值：<layer>.startFrame = 5;
        # 同样锚定在 ".startFrame =" 这个字面量上，再回退到行首取层名：
        # 直接按字符类从每个位置尝试会在 85MB 文本上退化成 8 秒回溯
        assign_re = re.compile(r'\.(?:startFrame|endFrame)\s*=\s*([\d.]+);')
        assignments = []
        for match in assign_re.finditer(content):
            line_start = content.rfind('\n', 0, match.start()) + 1
            head_match = re.search(
                r'([A-Za-z0-9_:|.\-]+)$', content[line_start:match.start()])
            if not head_match:
                continue
            key = 'start' if match.group(0).startswith('.startFrame') else 'end'
            assignments.append((head_match.group(1), key, float(match.group(1))))
        for layer in layers:
            for head, key, value in assignments:
                if head == layer or head.endswith('.' + layer):
                    item = (layer, key)
                    old = best.get(item)
                    if old is None or 5 < old[0]:
                        best[item] = (5, value)
                    break
            time.sleep(0)
        return {item: value for item, (_prio, value) in best.items()}

    @staticmethod
    def _layer_connections(content):
        """扫出哪些渲染层帧范围连接到了 defaultRenderGlobals 的 fs/ef。"""
        fs_layers, ef_layers = set(), set()
        conn_re = re.compile(
            r'connectAttr\s+"?:?defaultRenderGlobals\.(fs|ef)"?\s+'
            r'"?([^"\s]+?)\.adjs\[\d+\]\.plg"?')
        for match in conn_re.finditer(content):
            (fs_layers if match.group(1) == 'fs' else ef_layers).add(match.group(2))
        return fs_layers, ef_layers

    def _default_render_globals_block(self, content):
        """取 select -ne :defaultRenderGlobals; 之后到下一个命令前的文本块（带缓存）。"""
        cache = getattr(self, '_drg_block_cache', None)
        if cache is not None and cache[0] is content:
            return cache[1]
        block = ''
        head = re.search(r'select\s+-ne\s+:defaultRenderGlobals;', content)
        if head:
            nxt = re.compile(r'select\s+-ne|connectAttr').search(content, head.end())
            end = nxt.start() if nxt else len(content)
            block = content[head.end():end]
        self._drg_block_cache = (content, block)
        return block

    def _parse_layer_frames(self, layers: list, default_start: int, default_end: int, default_by_frame: float = 1.0) -> dict:
        """解析每个渲染层的帧范围

        旧实现为每个层把十来条正则都在整份场景文本上各扫一遍（还有一条带 DOTALL
        的惰性匹配），几百 MB 的场景要几十次全文件扫描。现在层块、覆盖值、连接关系
        都各扫一次全局，之后按层查表。
        """
        if not self.content:
            return {}

        content = self.content
        blocks = self._layer_blocks(content)
        overrides = self._collect_layer_frame_overrides(content, layers)
        connected_fs, connected_ef = self._layer_connections(content)
        drg_block = None
        layer_frames = {}

        for layer in layers:
            layer_start = default_start
            layer_end = default_end

            escaped_layer = re.escape(layer)

            start_patterns = [
                re.compile(rf'setAttr\s+"{escaped_layer}\.defaultRenderGlobals\.startFrame"\s+([\d.]+);'),
                re.compile(rf'setAttr\s+"{escaped_layer}\.overrides\[\d+\]\.defaultRenderGlobals\.startFrame"\s+([\d.]+);'),
                re.compile(rf'setAttr\s+"{escaped_layer}\.startFrame"\s+([\d.]+);'),
                re.compile(rf'setAttr\s+"renderLayerData\.{escaped_layer}\.startFrame"\s+([\d.]+);'),
                re.compile(rf'{escaped_layer}\.startFrame\s*=\s*([\d.]+);'),
            ]

            end_patterns = [
                re.compile(rf'setAttr\s+"{escaped_layer}\.defaultRenderGlobals\.endFrame"\s+([\d.]+);'),
                re.compile(rf'setAttr\s+"{escaped_layer}\.overrides\[\d+\]\.defaultRenderGlobals\.endFrame"\s+([\d.]+);'),
                re.compile(rf'setAttr\s+"{escaped_layer}\.endFrame"\s+([\d.]+);'),
                re.compile(rf'setAttr\s+"renderLayerData\.{escaped_layer}\.endFrame"\s+([\d.]+);'),
                re.compile(rf'{escaped_layer}\.endFrame\s*=\s*([\d.]+);'),
            ]

            block = blocks.get(layer, '')
            if block:
                for pattern in start_patterns:
                    match = pattern.search(block)
                    if match:
                        layer_start = float(match.group(1))
                        break

                for pattern in end_patterns:
                    match = pattern.search(block)
                    if match:
                        layer_end = float(match.group(1))
                        break

            if layer_start == default_start:
                override_start = overrides.get((layer, 'start'))
                if override_start is not None:
                    layer_start = override_start

                # 检查是否有连接到 defaultRenderGlobals
                if layer_start == default_start and layer in connected_fs:
                    # 有连接，使用 defaultRenderGlobals 的帧范围
                    # 从 defaultRenderGlobals 块中提取帧范围
                    if drg_block is None:
                        drg_block = self._default_render_globals_block(content)
                    fs_match = re.search(r'setAttr\s+"\.fs"\s+([\d.]+);', drg_block)
                    if fs_match:
                        layer_start = float(fs_match.group(1))

            if layer_end == default_end:
                override_end = overrides.get((layer, 'end'))
                if override_end is not None:
                    layer_end = override_end

                # 检查是否有连接到 defaultRenderGlobals
                if layer_end == default_end and layer in connected_ef:
                    # 有连接，使用 defaultRenderGlobals 的帧范围
                    # 从 defaultRenderGlobals 块中提取帧范围
                    if drg_block is None:
                        drg_block = self._default_render_globals_block(content)
                    ef_match = re.search(r'setAttr\s+"\.ef"\s+([\d.]+);', drg_block)
                    if ef_match:
                        layer_end = float(ef_match.group(1))

            layer_frames[layer] = {
                'start_frame': int(layer_start) if layer_start == int(layer_start) else layer_start,
                'end_frame': int(layer_end) if layer_end == int(layer_end) else layer_end,
                'by_frame': default_by_frame,
                'total_frames': int(layer_end - layer_start + 1) if layer_end >= layer_start else 1
            }
            time.sleep(0)

        return layer_frames
    
    def _detect_maya_paths(self) -> list:
        """检测系统中安装的 Maya（含注册表、非默认盘、手动添加的路径）。

        先问 MayaScanner（它会查注册表和常见安装盘），再补一遍
        C:\\Program Files\\Autodesk 下的默认路径，保证老环境也能找到。
        """
        paths = []
        seen = set()

        def add(version, bin_dir):
            mayapy = os.path.join(bin_dir, 'mayapy.exe')
            key = mayapy.lower()
            if key in seen or not os.path.exists(mayapy):
                return
            seen.add(key)
            paths.append({'version': version, 'mayapy': mayapy, 'bin': bin_dir})

        try:
            from .maya_scanner import MayaScanner
            for maya in MayaScanner().scan_installed_versions():
                install_path = maya.get('install_path') or ''
                if install_path:
                    add(maya.get('version', ''), os.path.join(install_path, 'bin'))
        except Exception:
            pass

        for version in ['2025', '2024', '2023', '2022', '2021', '2020']:
            add(version, f"C:\\Program Files\\Autodesk\\Maya{version}\\bin")

        return sorted(paths, key=lambda x: x['version'], reverse=True)
