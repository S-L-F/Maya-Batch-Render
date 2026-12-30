import sys
import os
import json
import time
import socket
import re
import winsound
from core.render_layers import frame_integer, frame_number, sample_frames, validate_layer_frames
from typing import Dict, List, Optional

# 在导入PyQt5之前，先保存原始环境变量
from core.original_env import init_original_env, clean_child_env
init_original_env(dict(os.environ))

# 在导入PyQt5之前，清理当前进程的Qt环境变量，防止影响系统其他程序
qt_env_keys_to_clear = [
    "QT_QPA_PLATFORM", "QT_QPA_PLATFORM_PLUGIN_PATH", "QT_PLUGIN_PATH",
    "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_ENABLE_HIGHDPI_SCALING",
    "QT_FONT_DPI", "QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS",
    "QT_QUICK_BACKEND", "QT_OPENGL", "QT_XCB_GL_INTEGRATION",
    "QML2_IMPORT_PATH", "QML_IMPORT_PATH",
]
for key in qt_env_keys_to_clear:
    if key in os.environ:
        del os.environ[key]

from PyQt5.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QTableWidget,
    QTableWidgetItem, QPushButton, QLabel, QLineEdit, QComboBox,
    QFileDialog, QPlainTextEdit, QProgressBar, QSplitter, QHeaderView,
    QCheckBox, QMessageBox, QApplication, QAbstractItemView, QTreeWidget, QTreeWidgetItem,
    QInputDialog, QItemDelegate, QTabWidget, QListWidget, QListWidgetItem, QDialog, QTextEdit,
    QScrollArea, QGroupBox, QSpinBox, QSystemTrayIcon, QMenu, QGridLayout, QSizePolicy
)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QObject, QThread, QRect, QMimeData, QEvent
from PyQt5.QtGui import QColor, QDragEnterEvent, QDropEvent, QIcon, QPixmap

from core.maya_scanner import MayaScanner
from core.file_parser import (
    FileParser, normalize_frame_numbers, is_master_render_layer, parse_scene,
    ParseCancelled, ParseCancelToken,
)
from core.render_task import RenderTask, RenderStatus
from core.log_manager import LogManager
from core.config_manager import ConfigManager
from core.file_list_manager import FileListManager
from core.task_history_manager import TaskHistoryManager
from core import deadline_submitter as deadline_api
from ui_main import UIHelper


# ── 环境变量自动填充（参照 NukeEnvManager 的 MtoA / Redshift 模板）──

# Arnold(MtoA) 根目录下的子目录 → 环境变量
ARNOLD_ENV_SUBDIRS = [
    ("PATH", "bin"),
    ("MAYA_PLUG_IN_PATH", "plug-ins"),
    ("MAYA_SCRIPT_PATH", "scripts"),
    ("XBMLANGPATH", "icons"),
    ("PYTHONPATH", "scripts"),
    ("ARNOLD_PLUGIN_PATH", "shaders"),
    ("MTOA_EXTENSIONS_PATH", "extensions"),
    ("MTOA_PROCEDURAL_PATH", "procedurals"),
    ("MAYA_RENDER_DESC_PATH", ""),
]

# Redshift 根目录下的子目录 → 环境变量（{ver} 换成 Redshift 支持的 Maya 版本目录名）
REDSHIFT_ENV_SUBDIRS = [
    ("REDSHIFT_COREDATAPATH", ""),
    ("REDSHIFT_PLUG_IN_PATH", r"Plugins\Maya\{ver}\nt-x86-64"),
    ("REDSHIFT_SCRIPT_PATH", r"Plugins\Maya\Common\scripts"),
    ("REDSHIFT_XBMLANGPATH", r"Plugins\Maya\Common\icons"),
    ("REDSHIFT_RENDER_DESC_PATH", r"Plugins\Maya\Common\rendererDesc"),
    ("REDSHIFT_CUSTOM_TEMPLATE_PATH", r"Plugins\Maya\Common\scripts\NETemplates"),
    ("REDSHIFT_MAYAEXTENSIONSPATH", r"Plugins\Maya\{ver}\nt-x86-64\extensions"),
    ("REDSHIFT_PROCEDURALSPATH", "Procedurals"),
]


def maya_version_digits(text: str) -> str:
    """从「Maya 2024」这类文本里取版本号 2024"""
    match = re.search(r"20\d{2}", text or "")
    return match.group(0) if match else ""


def _parse_numeric_name(name: str):
    """目录名是纯数字版本（2024 / 2016.5）时返回数字，否则返回 None"""
    try:
        return float(name)
    except (TypeError, ValueError):
        return None


def build_arnold_env_vars(root: str):
    """按 MtoA 根目录生成 Arnold 那套环境变量"""
    root = (root or "").strip().rstrip("\\/")
    return [(name, os.path.join(root, sub) if sub else root) for name, sub in ARNOLD_ENV_SUBDIRS]


def join_path_values(values):
    """把多段 PATH 合并去重，保持先后顺序（前面的优先）。"""
    parts = []
    seen = set()
    for value in values:
        if not value:
            continue
        for part in str(value).split(os.pathsep):
            part = part.strip()
            key = part.lower()
            if part and key not in seen:
                seen.add(key)
                parts.append(part)
    return os.pathsep.join(parts)


def system_default_path():
    """Windows 标准目录。

    作业环境会覆盖 Worker 的 PATH，不能把提交机的私有路径带过去；
    这里只给所有机器都存在的系统目录，再加上渲染器自己的 bin。
    """
    if os.name != "nt":
        return os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"])
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.pathsep.join([
        os.path.join(root, "system32"),
        root,
        os.path.join(root, "System32", "Wbem"),
        os.path.join(root, "System32", "WindowsPowerShell", "v1.0"),
    ])


def resolve_redshift_root(root: str, maya_version: str) -> str:
    """允许填上一级目录，自动定位到真正带 Plugins\\Maya 的 Redshift 版本目录"""
    root = (root or "").strip().rstrip("\\/")
    if os.path.isdir(os.path.join(root, "Plugins", "Maya")):
        return root
    try:
        best = None
        best_exact = False
        best_ver = ()
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if not os.path.isdir(os.path.join(path, "Plugins", "Maya")):
                continue
            exact = bool(maya_version) and os.path.isdir(
                os.path.join(path, "Plugins", "Maya", maya_version))
            ver = tuple(int(part) for part in name.rsplit("_", 1)[-1].split(".")
                        if part.isdigit()) if name.rsplit("_", 1)[-1].replace(".", "").isdigit() else ()
            if best is None or (exact and not best_exact) or (exact == best_exact and ver > best_ver):
                best, best_exact, best_ver = path, exact, ver
        return best or root
    except OSError:
        return root


def resolve_redshift_maya_version(root: str, desired: str):
    """找 Redshift 实际可用的 Maya 版本目录：先精确匹配，否则取不高于它的最高版本"""
    plugin_dir = os.path.join(root, "Plugins", "Maya")
    try:
        if not os.path.isdir(plugin_dir):
            return desired, False
        names = [n for n in os.listdir(plugin_dir)
                 if os.path.isdir(os.path.join(plugin_dir, n))]
    except OSError:
        return desired, False

    if desired in names:
        return desired, True

    numeric = [(v, n) for n in names for v in [_parse_numeric_name(n)] if v is not None]
    want = _parse_numeric_name(desired)
    if want is not None:
        lower = [item for item in numeric if item[0] <= want]
        if lower:
            return max(lower)[1], False
    if numeric:
        return min(numeric)[1], False
    return desired, False


def build_redshift_env_vars(root: str, maya_version: str):
    """按 Redshift 根目录生成 REDSHIFT_* 环境变量"""
    real_root = resolve_redshift_root(root, maya_version)
    plugin_ver, exact = resolve_redshift_maya_version(real_root, maya_version)
    env_vars = []
    for name, sub in REDSHIFT_ENV_SUBDIRS:
        value = real_root if not sub else os.path.join(real_root, sub.replace("{ver}", plugin_ver))
        env_vars.append((name, value))
    return env_vars, real_root, plugin_ver, exact


def resolve_pencil_modules_dir(root: str) -> str:
    """定位 Pencil+ 4 for Maya 的模块目录（包含 .mod 的 modules 目录）。

    允许填 modules 目录本身、.mod 文件，或它的上一级安装目录。
    """
    root = (root or "").strip().strip('"').rstrip("\\/")
    if not root:
        return ""
    if os.path.isfile(root):
        return os.path.dirname(root) if root.lower().endswith(".mod") else ""
    if not os.path.isdir(root):
        return ""

    candidates = [
        root,
        os.path.join(root, "modules"),
        os.path.join(root, "PSOFT Pencil+ 4 for Maya", "modules"),
        os.path.join(root, "Pencil+ 4 for Maya", "modules"),
    ]
    seen = set()
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(candidate))
        if key in seen or not os.path.isdir(candidate):
            continue
        seen.add(key)
        try:
            if any(name.lower().endswith(".mod") for name in os.listdir(candidate)):
                return candidate
        except OSError:
            continue

    # 兼容用户只填了更上一级（例如 PSOFT 目录）的情况，限制搜索深度
    for dirpath, dirnames, filenames in os.walk(root):
        try:
            depth = os.path.relpath(dirpath, root).count(os.sep)
        except ValueError:
            depth = 0
        if depth >= 3:
            dirnames[:] = []
        if any(name.lower().endswith(".mod") for name in filenames):
            return dirpath
    return ""


def build_pencil_env_vars(root: str):
    """按 Pencil+ 4 for Maya 安装目录生成 MAYA_MODULE_PATH"""
    modules_dir = resolve_pencil_modules_dir(root)
    if not modules_dir:
        return [], ""
    return [("MAYA_MODULE_PATH", modules_dir)], modules_dir


def merge_env_text(text: str, env_vars):
    """把自动填充的变量合并到文本框：同名覆盖，新变量追加"""
    lines = [line.strip() for line in (text or "").split("\n") if line.strip()]
    index = {}
    for i, line in enumerate(lines):
        if "=" in line:
            index[line.split("=", 1)[0].strip().upper()] = i
    for name, value in env_vars:
        key = name.upper()
        if key in index:
            lines[index[key]] = "{}={}".format(name, value)
        else:
            index[key] = len(lines)
            lines.append("{}={}".format(name, value))
    return "\n".join(lines)


def filter_renderable_layers(layers, layer_renderable, override):
    """去掉场景里关闭了「可渲染(Renderable)」的层。

    这些层批渲染不会渲染，也就不用显示在列表里；只有用户手动勾选加入过的
    （记录在 layer_renderable_override 里）才保留，照常参与渲染。
    """
    flags = layer_renderable or {}
    keep = set(override or [])
    return [layer for layer in (layers or []) if flags.get(layer, True) or layer in keep]


class FrameColumnDelegate(QItemDelegate):
    """帧数列自定义编辑器委托，放大编辑器尺寸"""
    
    def createEditor(self, parent, option, index):
        """创建放大尺寸的编辑器"""
        col = index.column()
        if col in (3, 4, 5, 6):  # 帧数列
            editor = QLineEdit(parent)
            editor.setMinimumWidth(80)
            editor.setMinimumHeight(20)
            editor.setStyleSheet("QLineEdit { padding: 3px 6px; font-size: 13px; border: 2px solid #555; border-radius: 4px; background-color: #1a1a1a; color: white; }")
            return editor
        return super().createEditor(parent, option, index)

    def setModelData(self, editor, model, index):
        if index.column() in (3, 4, 5, 6) and editor.text().strip():
            try:
                if index.column() == 6:
                    value = frame_integer(editor.text())
                    if value <= 0:
                        raise ValueError('总帧数必须是正整数')
                else:
                    value = frame_number(editor.text())
                    if index.column() == 5 and value <= 0:
                        raise ValueError('采样步长必须大于 0')
            except ValueError as exc:
                QMessageBox.warning(editor.window(), '帧设置无效', str(exc))
                return
            editor.setText(str(value))
        super().setModelData(editor, model, index)


class FileTreeWidget(QTreeWidget):
    """自定义文件树控件，限制只能在顶级节点（文件）之间拖拽"""
    
    file_order_changed = pyqtSignal(list)  # 发出新的文件路径顺序
    item_double_clicked_custom = pyqtSignal(object, int)  # 自定义双击信号
    frame_column_double_clicked = pyqtSignal(str)  # 文件节点帧数列双击信号
    delete_requested = pyqtSignal()  # 删除选中项请求信号
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setEditTriggers(QAbstractItemView.DoubleClicked)
        self.setMouseTracking(True)
        # 设置自定义委托
        self.setItemDelegate(FrameColumnDelegate(self))
    
    def keyPressEvent(self, event):
        """处理键盘事件，支持 Delete 键删除选中项"""
        if event.key() == Qt.Key_Delete:
            self.delete_requested.emit()
            return
        super().keyPressEvent(event)
    
    def mouseMoveEvent(self, event):
        """鼠标移动时，在可双击的列上切换手型光标"""
        item = self.itemAt(event.pos())
        if item:
            col = self.columnAt(event.pos().x())
            if col in (2, 3, 4, 5, 6, 7, 8, 9):
                self.setCursor(Qt.PointingHandCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        super().mouseMoveEvent(event)
    
    def mouseDoubleClickEvent(self, event):
        """处理双击事件：文件帧数列弹出对话框，分层帧数列直接编辑，其他列发送自定义信号"""
        item = self.itemAt(event.pos())
        if not item:
            super().mouseDoubleClickEvent(event)
            return
        
        col = self.columnAt(event.pos().x())
        
        # 帧数列（3-6）
        if col in (3, 4, 5, 6):
            if item.parent() is not None:
                # 分层节点 - 临时启用编辑并打开编辑器
                try:
                    orig_flags = item.flags()
                    item.setFlags(orig_flags | Qt.ItemIsEditable)
                    self.editItem(item, col)
                    # 编辑完成后恢复标志
                    QTimer.singleShot(0, lambda f=orig_flags, i=item: i.setFlags(f))
                except Exception as e:
                    self.item_double_clicked_custom.emit(item, col)
            else:
                # 文件节点 - 弹出帧范围设置对话框（含获取帧数按钮）
                task_id = item.data(0, Qt.UserRole)
                self.frame_column_double_clicked.emit(task_id)
            return
        
        # 其他列发送自定义双击信号
        self.item_double_clicked_custom.emit(item, col)
    
    def dropEvent(self, event: QDropEvent):
        """重写拖拽放下事件，确保只能在顶级节点之间移动，不能作为子节点插入"""
        # 获取放下位置的项
        drop_item = self.itemAt(event.pos())
        
        # 获取被拖拽的项
        dragged_items = self.selectedItems()
        if not dragged_items:
            return
        
        # 拒绝任何涉及子节点的拖拽
        has_child_dragged = any(item.parent() is not None for item in dragged_items)
        is_drop_on_child = drop_item is not None and drop_item.parent() is not None
        
        if has_child_dragged or is_drop_on_child:
            event.ignore()
            return
        
        # 确保所有被拖拽的项都是顶级节点
        top_level_dragged = [item for item in dragged_items if item.parent() is None]
        if not top_level_dragged:
            event.ignore()
            return
        
        # 获取拖拽项的索引
        dragged_indices = sorted([self.indexOfTopLevelItem(item) for item in top_level_dragged])
        
        # 计算目标索引
        if drop_item and drop_item.parent() is None:
            drop_index = self.indexOfTopLevelItem(drop_item)
        else:
            # 拖到空白区域，放到末尾
            drop_index = self.topLevelItemCount()
        
        # 移除拖拽的项（从后往前）
        for idx in reversed(dragged_indices):
            self.takeTopLevelItem(idx)
        
        # 调整目标索引（因为移除了前面的项）
        for idx in dragged_indices:
            if idx < drop_index:
                drop_index -= 1
        
        # 插入到目标位置
        for item in top_level_dragged:
            self.insertTopLevelItem(drop_index, item)
        
        # 发出文件顺序变化信号
        new_order = [self.topLevelItem(i).data(0, Qt.UserRole) for i in range(self.topLevelItemCount())]
        self.file_order_changed.emit(new_order)
        
        event.accept()
        event.setDropAction(Qt.MoveAction)
    
    def dragMoveEvent(self, event: QDropEvent):
        """控制拖拽移动时的视觉反馈"""
        if event.source() == self:
            event.acceptProposedAction()
        else:
            event.ignore()


class Signals(QObject):
    log_updated = pyqtSignal(str, str)
    progress_updated = pyqtSignal(int)
    frame_progress_updated = pyqtSignal(int)  # 当前帧的渲染进度(0-100)
    status_updated = pyqtSignal(str, str)
    task_completed = pyqtSignal()
    layer_changed = pyqtSignal(str, int, int)
    layer_status_updated = pyqtSignal(str, str, str)  # (任务ID, 渲染层名, 状态)
    dist_all_tasks_done = pyqtSignal()
    dist_priority_completed = pyqtSignal(str)
    dist_task_fully_completed = pyqtSignal(str, int)  # 分布式任务全部完成（优先帧+剩余帧），带渲染耗时(秒)
    dist_task_failed = pyqtSignal(str, str)  # 分布式任务失败
    dist_task_stopped = pyqtSignal(str)  # 分布式任务被终止


class FileParseWorker(QThread):
    """异步文件解析工作器。

    原来是 QObject + moveToThread + 在 started 信号里跑解析；改成子类化
    QThread 把解析放进 run()，解析必然发生在工作线程，不受信号连接方式的
    影响（否则耗时的 mayapy 调用可能被带回主线程，界面就卡住了）。
    """
    parse_finished = pyqtSignal(str, str, str, list, dict)  # (file_path, task_id, file_name, layers, settings)
    parse_error = pyqtSignal(str, str, str)  # (task_id, file_name, error_message)
    parse_cancelled = pyqtSignal(str, str)  # (task_id, file_name) 用户主动取消
    parse_progress = pyqtSignal(str, str)  # (task_id, 阶段描述) mayapy 解析阶段推进

    def __init__(self, file_path, task_id, include_default, use_mayapy=False,
                 render_layer_mode="auto", renderer=None, parent=None, mayapy_path=None):
        super(FileParseWorker, self).__init__(parent)
        self._file_path = file_path
        self._task_id = task_id
        self._include_default = include_default
        self._use_mayapy = use_mayapy
        self._render_layer_mode = render_layer_mode
        self._renderer = renderer
        self._mayapy_path = mayapy_path
        # 用户点「取消解析」时由界面线程置位，解析线程轮询到就中断
        self._cancel_token = ParseCancelToken()

    @property
    def task_id(self):
        return self._task_id

    def cancel(self):
        """请求取消：解析线程会杀掉底层 mayapy / 解析子进程并退出。"""
        self._cancel_token.cancel()

    def _emit_parse_progress(self, stage_text, mayapy_name=''):
        """解析工作线程回调：转成 Qt 信号交给主线程打日志，线程安全。"""
        text = '{}（{}）'.format(stage_text, mayapy_name) if mayapy_name else stage_text
        self.parse_progress.emit(self._task_id, text)

    def run(self):
        """在工作线程中解析文件（获取渲染层和帧范围）"""
        file_path = self._file_path
        task_id = self._task_id
        include_default = self._include_default
        use_mayapy = self._use_mayapy
        render_layer_mode = self._render_layer_mode
        file_name = os.path.basename(file_path)
        try:
            layers, settings = parse_scene(
                file_path,
                use_mayapy=use_mayapy,
                render_layer_mode=render_layer_mode,
                renderer=self._renderer,
                mayapy_path=self._mayapy_path,
                cancel_token=self._cancel_token,
                progress_callback=self._emit_parse_progress,
            )

            if include_default and 'defaultRenderLayer' not in layers:
                layers.append('defaultRenderLayer')

            # Render Setup 的 masterLayer 是整个场景的主层（对应 defaultRenderLayer），
            # 不是可挑选的层。不勾"包含 defaultRenderLayer"时跳过，避免多渲一份主 Beauty；
            # 只有它一个层时保留，否则会变成没有层可渲。
            if not include_default and 'masterLayer' in layers and len(layers) > 1:
                layers = [layer for layer in layers if layer != 'masterLayer']

            start_frame = settings.get('start_frame', 1)
            end_frame = settings.get('end_frame', 100)
            by_frame = settings.get('by_frame', 1.0)
            
            # 验证帧范围合理性：结束帧不应小于起始帧
            if end_frame < start_frame:
                end_frame = start_frame + 99  # 默认100帧范围

            # 填充帧范围数据（优先使用 parser 返回的层帧数据）
            layer_frames = {}
            parser_layer_frames = settings.get('layer_frames', {})
            
            for layer in layers:
                # 优先使用 parser 返回的层帧数据，否则使用全局帧范围
                if layer in parser_layer_frames:
                    layer_frames[layer] = parser_layer_frames[layer].copy()
                else:
                    layer_frames[layer] = {
                        'start_frame': start_frame,
                        'end_frame': end_frame,
                        'total_frames': end_frame - start_frame + 1 if start_frame and end_frame else '',
                        'by_frame': by_frame
                    }

            self.parse_finished.emit(file_path, task_id, file_name, layers, {
                'layer_frames': layer_frames,
                'resolution': settings.get('resolution', ''),
                'camera': settings.get('camera', ''),
                'cameras': settings.get('cameras', []),
                'renderer': settings.get('renderer', None),
                'start_frame': start_frame,
                'end_frame': end_frame,
                'fps': settings.get('fps'),
                'render_layer_mode': settings.get('render_layer_mode'),
                'layer_renderable': settings.get('layer_renderable') or {},
            })
        except ParseCancelled:
            self.parse_cancelled.emit(task_id, file_name)
        except Exception as e:
            self.parse_error.emit(task_id, file_name, str(e))


class AsyncSceneParser(QThread):
    """后台解析单个 Maya 场景，避免解析期间界面卡死。

    勾选"mayapy 解析"后要启动一次 Maya 才能读场景，耗时几秒到几十秒；
    放在主线程里做会让整个界面无响应。这个线程只负责跑 FileParser，结果
    通过信号发回——Qt 会把信号排队到接收者所在线程，所以回调里可以安全
    地操作界面控件。
    """
    parsed = pyqtSignal(str, list, dict)   # (file_path, layers, settings)
    failed = pyqtSignal(str, str)          # (file_path, error)

    def __init__(self, file_path, use_mayapy=False, render_setup_enabled=False,
                 render_layer_mode="auto", parent=None, renderer=None, mayapy_path=None):
        super(AsyncSceneParser, self).__init__(parent)
        self._file_path = file_path
        self._use_mayapy = use_mayapy
        self._render_setup_enabled = render_setup_enabled
        self._render_layer_mode = render_layer_mode
        self._renderer = renderer
        self._mayapy_path = mayapy_path

    def run(self):
        try:
            layers, settings = parse_scene(
                self._file_path,
                use_mayapy=self._use_mayapy,
                render_setup_enabled=self._render_setup_enabled,
                render_layer_mode=self._render_layer_mode,
                renderer=self._renderer,
                mayapy_path=self._mayapy_path,
            )
        except Exception as exc:
            self.failed.emit(self._file_path, str(exc))
            return
        self.parsed.emit(self._file_path, layers, settings)


class DeadlineInfoWorker(QThread):
    """后台查询 Deadline 仓库、池和组。

    deadlinecommand 要访问网络仓库，在主线程里调用会让启动时的窗口卡住、
    光标一直转圈，所以放到工作线程里跑。
    """
    info_ready = pyqtSignal(str, list, list)  # (repository, pools, groups)
    info_failed = pyqtSignal(str)

    def __init__(self, repository: str = "", parent=None):
        super(DeadlineInfoWorker, self).__init__(parent)
        self._repository = repository

    def run(self):
        try:
            repository = self._repository
            if not repository:
                repository = deadline_api.get_repository_path()
            # GetPoolNames 同时会校验仓库地址，无效时会抛错
            pools = deadline_api.get_pool_names(repository) or ["none"]
            groups = deadline_api.get_group_names(repository) or ["none"]
        except Exception as exc:
            self.info_failed.emit(str(exc))
            return
        self.info_ready.emit(repository, pools, groups)


class DeadlineSubmitWorker(QThread):
    """后台提交 Deadline 作业。

    deadlinecommand 每次提交都要访问网络仓库，放在主线程里会让鼠标一直转圈；
    这里逐个提交，成功/失败通过信号回主线程写日志。
    """
    job_submitted = pyqtSignal(str, list)  # (作业名, JobID 列表)
    job_failed = pyqtSignal(str, str)      # (作业名, 错误信息)
    repo_failed = pyqtSignal(str)          # 仓库校验失败
    all_done = pyqtSignal(int, int)        # (成功数, 失败数)

    def __init__(self, jobs, repository: str = "", check_repository: bool = False, parent=None):
        super(DeadlineSubmitWorker, self).__init__(parent)
        self._jobs = jobs
        self._repository = repository
        self._check_repository = check_repository

    def run(self):
        repository = self._repository
        if repository and self._check_repository:
            try:
                repository = deadline_api.check_repository(repository)
            except Exception as exc:
                self.repo_failed.emit(str(exc))
                return

        success_count = 0
        failed_count = 0
        for job in self._jobs:
            try:
                _output, job_ids = deadline_api.submit_job(
                    job['job_info'], job['plugin_info'], job['name'], repository=repository)
                success_count += 1
                self.job_submitted.emit(job['name'], job_ids)
            except Exception as exc:
                failed_count += 1
                self.job_failed.emit(job['name'], str(exc))
        self.all_done.emit(success_count, failed_count)


class LayerPreviewDialog(QDialog):
    """渲染层预览对话框：显示解析结果，用户可勾选要渲染的层"""
    def __init__(self, file_name, layers, layer_frames, global_start, global_end, parent=None, fps=None,
                 layer_renderable=None):
        super().__init__(parent)
        self.layer_renderable = dict(layer_renderable or {})
        self.setWindowTitle(f"渲染层预览 - {file_name}")
        self.setModal(True)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.setMinimumWidth(520)
        self.setMinimumHeight(360)
        self.setStyleSheet("""
            QDialog { background-color: #2d2d2d; }
            QLabel { color: #e0e0e0; }
            QTableWidget {
                background-color: #1e1e1e; color: #e0e0e0;
                border: 1px solid #555; gridline-color: #444;
                font-size: 12px;
            }
            QTableWidget::item { padding: 4px; }
            QTableWidget::item:selected { background-color: #0e639c; }
            QHeaderView::section {
                background-color: #3c3c3c; color: #e0e0e0;
                padding: 6px; border: none; font-weight: bold;
            }
            QPushButton {
                background-color: #3c3c3c; color: #e0e0e0;
                border: 1px solid #555; padding: 6px 16px; min-width: 60px;
            }
            QPushButton:hover { background-color: #4a4a4a; }
            QPushButton#confirmBtn { background-color: #0e639c; border-color: #0e639c; }
            QPushButton#confirmBtn:hover { background-color: #1177bb; }
            QCheckBox { color: #e0e0e0; }
        """)
        # 默认只勾选场景里开启了 Renderable 的层（不可渲染层批渲染不会渲染）
        self.selected_layers = [layer for layer in layers if self.layer_renderable.get(layer, True)]

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # 标题
        title = QLabel(f"文件: {file_name}")
        title.setStyleSheet("font-size: 14px; font-weight: bold; color: #4fc3f7;")
        layout.addWidget(title)

        # 全局帧信息 + 场景帧率
        fps_text = ""
        try:
            fps_value = float(fps)
            if fps_value > 0:
                fps_text = "    帧率: %g" % fps_value
        except (TypeError, ValueError):
            pass
        info_label = QLabel("全局帧范围: {} - {}{}".format(global_start, global_end, fps_text))
        info_label.setStyleSheet("color: #aaa; font-size: 12px;")
        layout.addWidget(info_label)

        # 层列表表格
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["选择", "渲染层", "起始帧", "结束帧", "总帧数"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        layout.addWidget(self.table)

        # 填充数据
        self._spin_boxes = []  # 保存 (start_spin, end_spin) 用于 _on_confirm 读取
        # 场景的默认层（master 层）始终列出；引用文件自带的重复 master 层已被解析排除
        show_layers = list(layers)
        default_layer_added = 'defaultRenderLayer' not in show_layers
        if default_layer_added:
            show_layers.append('defaultRenderLayer')
        for row, layer in enumerate(show_layers):
            self.table.insertRow(row)
            lf = layer_frames.get(layer, {})
            sf = lf.get('start_frame', global_start)
            ef = lf.get('end_frame', global_end)
            tf = lf.get('total_frames', ef - sf + 1)
            is_renderable = self.layer_renderable.get(layer, True)

            # 选择列 - 复选框：场景里关闭了 Renderable 的层默认不勾选；
            # 自动补上的默认层也不勾选，避免多渲一份主 Beauty
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            checked = is_renderable and not (default_layer_added and layer == 'defaultRenderLayer')
            chk.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.table.setItem(row, 0, chk)

            layer_item = QTableWidgetItem(layer)
            layer_item.setData(Qt.UserRole, layer)
            # 关闭了 Renderable 的层默认灰显；勾选后由 _on_check_changed 恢复正常颜色
            if not is_renderable and not checked:
                layer_item.setForeground(QColor(130, 130, 130))
            self.table.setItem(row, 1, layer_item)

            # 起始帧 - 可编辑 SpinBox
            start_spin = QSpinBox()
            start_spin.setMinimum(-99999)
            start_spin.setMaximum(99999)
            start_spin.setValue(int(sf) if sf else 1)
            start_spin.setStyleSheet("QSpinBox { background-color: #1e1e1e; color: #e0e0e0; border: 1px solid #555; padding: 2px; }")
            self.table.setCellWidget(row, 2, start_spin)

            # 结束帧 - 可编辑 SpinBox
            end_spin = QSpinBox()
            end_spin.setMinimum(-99999)
            end_spin.setMaximum(99999)
            end_spin.setValue(int(ef) if ef else 1)
            end_spin.setStyleSheet("QSpinBox { background-color: #1e1e1e; color: #e0e0e0; border: 1px solid #555; padding: 2px; }")
            self.table.setCellWidget(row, 3, end_spin)

            # 总帧数 - 自动计算
            total_item = QTableWidgetItem(str(max(0, int(ef) - int(sf) + 1) if ef and sf else ''))
            total_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 4, total_item)

            self._spin_boxes.append((start_spin, end_spin, total_item))

            # 值变化时更新总帧数
            start_spin.valueChanged.connect(lambda v, r=row: self._update_total_frames(r))
            end_spin.valueChanged.connect(lambda v, r=row: self._update_total_frames(r))

        # 勾选/取消勾选时同步层的灰显状态（勾选后不再灰显）
        self.table.itemChanged.connect(self._on_check_changed)

        # 底部按钮
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        select_all_btn = QPushButton("全选")
        deselect_all_btn = QPushButton("全不选")
        cancel_btn = QPushButton("取消")
        confirm_btn = QPushButton("确认添加")
        confirm_btn.setObjectName("confirmBtn")

        select_all_btn.clicked.connect(self._select_all)
        deselect_all_btn.clicked.connect(self._deselect_all)
        cancel_btn.clicked.connect(self.reject)
        confirm_btn.clicked.connect(self._on_confirm)

        btn_layout.addWidget(select_all_btn)
        btn_layout.addWidget(deselect_all_btn)
        btn_layout.addSpacing(12)
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(confirm_btn)
        layout.addLayout(btn_layout)

    def _on_check_changed(self, item):
        """勾选状态变化时，关闭了 Renderable 的层在勾选后恢复正常颜色。"""
        if item.column() != 0:
            return
        name_item = self.table.item(item.row(), 1)
        if name_item is None:
            return
        layer = name_item.data(Qt.UserRole)
        if self.layer_renderable.get(layer, True):
            name_item.setForeground(QColor(224, 224, 224))
        elif item.checkState() == Qt.Checked:
            name_item.setForeground(QColor(224, 224, 224))
        else:
            name_item.setForeground(QColor(130, 130, 130))

    def _update_total_frames(self, row):
        """更新指定行的总帧数"""
        if row < len(self._spin_boxes):
            start_spin, end_spin, total_item = self._spin_boxes[row]
            sf = start_spin.value()
            ef = end_spin.value()
            total = max(0, ef - sf + 1) if ef >= sf else 0
            total_item.setText(str(total))

    def _select_all(self):
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setCheckState(Qt.Checked)

    def _deselect_all(self):
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setCheckState(Qt.Unchecked)

    def _on_confirm(self):
        self.selected_layers = []
        self.selected_layer_frames = {}
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).checkState() == Qt.Checked:
                layer_item = self.table.item(row, 1)
                layer_name = layer_item.data(Qt.UserRole) or layer_item.text()
                self.selected_layers.append(layer_name)
                # 从 SpinBox 读取帧数据
                if row < len(self._spin_boxes):
                    start_spin, end_spin, _ = self._spin_boxes[row]
                    sf = start_spin.value()
                    ef = end_spin.value()
                    self.selected_layer_frames[layer_name] = {
                        'start_frame': sf,
                        'end_frame': ef,
                        'by_frame': 1.0,
                        'total_frames': max(0, ef - sf + 1) if ef >= sf else 0
                    }
        self.accept()


class RenderManager(QMainWindow):
    COLUMN_HEADERS = ["状态", "文件名", "渲染层", "起始帧", "结束帧", "步长", "总帧数", "摄像机", "渲染器", "输出路径", "优先级", "帧率"]

    def __init__(self):
        super().__init__()
        self.signals = Signals()

        self._render_tasks: Dict[str, RenderTask] = {}
        self._current_task_id: Optional[str] = None
        self._file_info: Dict[str, dict] = {}
        self._task_queue: List[str] = []
        self._completed_tasks: List[str] = []
        self._updating_display = False
        self._current_task_index = 0
        self._is_rendering = False
        self._is_paused = False
        self._full_speed_mode = False
        self._priority_completed_tasks: List[str] = []  # 优先帧完成状态的任务列表
        self._session_tasks: set = set()  # 当前渲染会话中实际处理的任务
        self._parse_queue: List[tuple] = []
        self._is_parsing = False
        self._render_start_time: float = 0
        self._task_stop_reason: Dict[str, str] = {}  # 记录任务停止原因: None(正常完成) | 'pause'(全局暂停) | 'stop'(全局停止) | 'task_pause'(右键暂停)
        # 分帧渲染（单个镜头按每 N 帧拆成多个 RenderTask）
        self._split_unit_queue: list = []      # 待启动的分帧任务 spec
        self._split_units: Dict[str, str] = {}  # 分帧任务 key -> 父镜头 task_id
        self._split_unit_specs: Dict[str, dict] = {}  # 分帧任务 key -> spec
        self._split_parents: Dict[str, dict] = {}  # 父镜头 task_id -> 聚合状态
        self._split_stale_units: set = set()   # 暂停时已重新入队的旧任务 key
        self._split_key_seq: int = 0
        self._paused_normal_tasks: list = []   # 全局暂停时被中断的整段渲染任务

        self._maya_scanner = MayaScanner()
        self._maya_versions: List[Dict] = []
        
        # 获取程序运行目录（兼容打包后）
        if getattr(sys, "frozen", False):
            base_dir = os.path.dirname(sys.executable)
        else:
            base_dir = os.path.dirname(os.path.abspath(__file__))
        
        self._log_manager = LogManager(os.path.join(base_dir, "render.log"))
        
        # 配置管理器
        self._config_manager = ConfigManager()
        
        # 文件列表管理器
        self._file_list_manager = FileListManager()
        
        # 任务历史记录管理器（使用单独文件存储）
        self._task_history_manager = TaskHistoryManager()

        # 异步解析线程（解析本身在工作线程里跑，主线程只收结果）
        self._parse_worker: FileParseWorker = None
        # 右键「解析文件」触发的解析，完成后要自动展开这些文件
        self._expand_after_parse = set()
        # 解析出层后等待用户双击镜头确认的渲染层预览数据（task_id -> 数据）
        self._pending_layer_previews: Dict[str, dict] = {}
        # 按需发起的后台解析任务（保持引用，避免线程对象被提前回收）
        self._scene_parse_tasks: list = []
        # Deadline 仓库/池/组查询线程（保持引用，避免提前回收）
        self._deadline_info_worker: DeadlineInfoWorker = None
        # Deadline 作业提交线程（保持引用，避免提前回收）
        self._deadline_submit_worker: DeadlineSubmitWorker = None
        self._deadline_submit_problems = 0
        # 检测进行中又收到新请求时，等当前线程结束后再按最新仓库检测
        self._deadline_refresh_pending = False
        # 最近一次验证通过的仓库，提交时可跳过重复校验
        self._deadline_valid_repo: str = None
        # 场景层系统检测结果缓存：key=(路径, 修改时间)，value=True=传统层/False=Render Setup
        self._render_layer_mode_cache: dict = {}
        self._manual_temp_file = None  # 存储使用说明临时文件路径

        # 应用图标：exe 图标由打包时写入 PE 资源，这里给窗口和托盘复用同一个 .ico。
        # 打包后图标随 datas 解包到 sys._MEIPASS；源码运行时就在本目录
        icon_path = os.path.join(getattr(sys, "_MEIPASS", base_dir),
                                 "Maya_Batch_Render.ico")
        self._app_icon = QIcon(icon_path)

        # 窗口设置：最小化/点关闭时是收进托盘还是按常规处理（真正取值在 _load_settings_from_config）
        self._minimize_to_tray = False
        self._close_to_tray = False
        # 启动实例：只能开一个时，重复启动会直接切回已运行的窗口
        self._single_instance = True
        # 托盘菜单「退出应用」会置位，让 closeEvent 放行这次真正的退出
        self._really_exiting = False
        # 收进托盘的气泡只提示一次，避免反复弹
        self._tray_hint_shown = False
        # 最小化收托盘是延后执行的，这个标记防止重复排队
        self._hide_scheduled = False
        # 收进托盘前是否是最大化状态，唤起时要还原回去
        self._maximized_before_hide = False

        # 系统托盘通知：左键单击/双击唤起窗口，右键菜单可显示窗口或退出
        self._tray_menu = QMenu(self)
        self._tray_show_action = self._tray_menu.addAction("显示窗口")
        self._tray_show_action.triggered.connect(self._show_main_window)
        self._tray_menu.addSeparator()
        self._tray_quit_action = self._tray_menu.addAction("退出应用")
        self._tray_quit_action.triggered.connect(self._exit_app)

        self._tray_icon = QSystemTrayIcon(self)
        self._tray_icon.setIcon(self._app_icon)
        self._tray_icon.setToolTip("Maya Batch Render")
        self._tray_icon.setContextMenu(self._tray_menu)
        self._tray_icon.activated.connect(self._on_tray_activated)
        self._tray_icon.show()

        # 无论从窗口关闭还是别处调用 quit()，退出前都等 Deadline 检测线程结束，
        # 否则 QThread 运行中被销毁会直接崩掉进程
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._wait_deadline_workers)

        # 初始化期间禁止回写配置：加载设置会触发控件信号，把还没读到的项按默认值写盘
        self._initializing = True
        self._setup_ui()
        self._setup_connections()
        self._scan_maya_versions()
        self._load_settings_from_config()
        self._initializing = False

    def _setup_ui(self):
        self.setWindowTitle("Maya Batch_Render - By ShaoLF")
        self.setWindowIcon(self._app_icon)
        self.setGeometry(100, 100, 1440, 880)  # 设置窗口大小为 1550x950
        self.setMinimumSize(1360, 800)  # 增大最小窗口大小，确保内容不被压缩
        self.setStyleSheet(UIHelper.get_stylesheet())
        
        # 启用整个窗口的拖放功能
        self.setAcceptDrops(True)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        self._main_splitter = splitter

        left_widget = self._create_left_panel()
        left_widget.setMinimumWidth(600)
        right_widget = self._create_right_panel()

        splitter.addWidget(left_widget)
        splitter.addWidget(right_widget)
        splitter.setSizes([950, 400])

        main_layout.addWidget(splitter, 1)
        
        # 添加底部固定提示区域
        self._status_bar = QWidget()
        self._status_bar.setStyleSheet("""
            QWidget {
                background-color: #2a2a4a;
                border-top: 1px solid #3a3a5a;
                padding: 8px 12px;
            }
            QLabel {
                color: #a0a0a0;
                font-size: 12px;
            }
        """)
        status_layout = QHBoxLayout(self._status_bar)
        status_layout.setContentsMargins(0, 0, 0, 0)
        
        self._status_label = QLabel("提示：悬停在设置项上可查看详细说明")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignCenter)
        status_layout.addWidget(self._status_label, 1)
        
        main_layout.addWidget(self._status_bar)
        
        # 连接悬停事件到状态栏提示
        self._setup_hover_tips()

    def _setup_hover_tips(self):
        """设置控件悬停提示"""
        # 为设置区域的复选框添加悬停提示
        widgets_with_tips = [
            (self._skip_existing_check, "跳过已存在的帧: 勾选后，会自动跳过已渲染完成的帧，实现断点续渲"),
            (self._skip_compatible_check, "兼容模式: 勾选后使用 MEL 脚本方式跳过已存在帧（兼容旧版 Maya）"),
            (self._parse_file_check, "解析文件: 勾选后，添加文件时会自动解析 Maya 文件获取渲染层、帧范围等信息"),
            (self._mayapy_parse_check, "mayapy 解析: 勾选后使用 Maya 的 mayapy 解析所有文件（包括 .ma），适合 .ma 文件解析不准确时使用。需要系统已安装 Maya"),
            (self._parse_preview_check, "解析时预览渲染层设置: 勾选后，添加文件时弹出预览对话框，可直观查看并选择渲染层及帧数"),
            (self._capture_output_check, "实时捕获渲染日志: 勾选后，会实时捕获渲染日志用于进度显示和超时检测；禁用可提升渲染速度"),
            (self._arnold_progress_check, "Arnold 逐帧进度: 给渲染命令加 -ai:lve 2，输出每帧进度百分比；"
                                          "旧版本不支持会报错，请先验证"),
            (self._show_env_log_check, "显示环境变量加载日志: 勾选后，渲染日志中会显示自定义环境变量和插件的加载信息"),
            (self._auto_queue_new_files_check, "渲染中自动排队: 勾选后，开始渲染后再添加的文件会自动排到当前队列末尾继续渲染；不勾选则需等本批次结束后手动再次开始（分布式渲染不适用）"),
            (self._clean_env_check, "清除环境变量渲染: 勾选后，渲染时会清除PyQt5注入的Qt环境变量，避免与Maya的Qt冲突，推荐Maya2024及以下使用"),
            (self._renderer_global_check, "同步到文件: 勾选后，全局渲染器设置会同步到每个文件的渲染器列显示"),
            (self._fps_override_check, "覆盖帧率: 渲染前执行 MEL currentUnit 修改场景帧率（Render.exe 没有 fps 参数）；"
                                       "会改变动画时间，已设好的帧范围仍按帧号渲"),
            (self._output_template_edit, "输出路径模板: 可用 {dir}=场景目录  {parent}=上一级  "
                                         "{parent2}~{parent10}=多级父目录  {name}=文件名"),
            (self._render_layer_mode_combo, "解析方式: 自动按场景判断；手动选择传统渲染层或 Render Setup 时只解析对应的层系统。"
                                             "Render Setup 场景需同时勾选上面的 mayapy 解析以获取正确层名和帧范围"),
            (self._persistent_process_check, "持久进程渲染: 勾选后使用 mayabatch.exe 一次加载场景，同一任务内的多批次渲染复用该进程，避免每批重新打开场景；需要 Maya 安装"),
            (self._deadline_submit_btn, "Deadline 提交: 按渲染层拆分为多个 MayaBatch 作业；"
                                        "未解析帧范围的文件会跳过，请先右键「解析文件」"),
            (self._deadline_submit_all_btn, "Deadline 提交: 按渲染层拆分为多个 MayaBatch 作业；"
                                            "未解析帧范围的文件会跳过，请先右键「解析文件」"),
            (self._deadline_repo_edit, "Deadline 仓库根路径；填写后提交作业和查询池/组都会使用该仓库"),
            (self._deadline_repo_lock_check, "锁定仓库: 勾选后仓库地址只读，防止误改"),
            (self._deadline_job_settings_btn, "作业设置: Worker 同时渲染上限、允许/排除的 Worker 列表；"
                                               "列表支持从 txt 加载，也能保存成 txt"),
            (self._deadline_help_btn, "打开使用说明中的 Deadline 提交章节"),
            (self._deadline_prefix_edit, "作业名前缀: 实际名称为「前缀 - 场景名 - 渲染层」"),
            (self._deadline_comment_edit, "提交备注: 会写到 Deadline Monitor 的 Comment 列"),
            (self._deadline_suspend_check, "提交后暂停: 作业以挂起状态提交，需要到 Deadline Monitor 手动恢复"),
            (self._deadline_env_check, "传递环境变量: Redshift/Arnold 必须勾选，会把插件 bin 加进 PATH、"
                                       "补齐 MAYA_* 路径，并写入当前文件配置的环境变量"),
            (self._deadline_chunk_spin, "分块大小: 每个任务渲染的帧数；1 表示每帧一个任务，分发最快"),
            (self._deadline_skip_check, "跳过已存在帧: 让 MayaBatch 渲染时跳过磁盘上已存在的帧"),
            (self._deadline_layer_mode_combo, "解析方式: 与「属性配置」里的解析方式同步；"
                                              "手动选择时只解析对应层系统，修改后需重新解析"),
        ]
        
        self._hover_tip_timer = None
        for widget, tip in widgets_with_tips:
            if widget:
                original_enter = widget.enterEvent
                original_leave = widget.leaveEvent
                widget.enterEvent = lambda event, t=tip, orig=original_enter: (
                    orig(event) if orig else None,
                    self._on_widget_hover(t)
                )[-1]
                widget.leaveEvent = lambda event, orig=original_leave: (
                    orig(event) if orig else None,
                    self._on_widget_leave()
                )[-1]

    def _on_widget_hover(self, tip: str):
        """鼠标悬停时更新状态栏提示"""
        if self._status_label.text() == tip:
            return
        if self._hover_tip_timer:
            self._hover_tip_timer.stop()
            self._hover_tip_timer = None
        self._status_label.setText(tip)

    def _on_widget_leave(self):
        """鼠标离开时恢复默认提示"""
        if not self._hover_tip_timer:
            from PyQt5.QtCore import QTimer
            self._hover_tip_timer = QTimer.singleShot(50, lambda: self._status_label.setText("提示：悬停在设置项上可查看详细说明"))

    def _create_left_panel(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 5, 0)

        # 顶部按钮行：项目预设快速应用 + 配置按钮
        top_btn_layout = QHBoxLayout()
        top_btn_layout.setSpacing(12)
        
        preset_label = QLabel("项目预设:")
        preset_label.setStyleSheet("font-weight: bold;")
        top_btn_layout.addWidget(preset_label)
        
        self._quick_preset_combo = QComboBox()
        self._quick_preset_combo.setMinimumWidth(130)
        self._quick_preset_combo.setToolTip("选择项目预设，快速应用到文件")
        top_btn_layout.addWidget(self._quick_preset_combo)
        
        self._quick_preset_apply_btn = self._create_button("应用到选中文件", self._on_apply_preset_to_selected)
        self._quick_preset_apply_btn.setMinimumWidth(120)
        self._quick_preset_apply_btn.setToolTip("将选中的预设应用到当前选中的文件")
        top_btn_layout.addWidget(self._quick_preset_apply_btn)
        
        self._quick_preset_apply_all_btn = self._create_button("应用到全部", self._on_apply_preset_to_all)
        self._quick_preset_apply_all_btn.setMinimumWidth(100)
        self._quick_preset_apply_all_btn.setToolTip("将选中的预设应用到所有文件")
        top_btn_layout.addWidget(self._quick_preset_apply_all_btn)
        
        self._presets_btn = self._create_button("项目预设管理", self._on_open_preset_settings)
        self._presets_btn.setToolTip("打开项目预设管理窗口，创建/编辑/删除预设")
        top_btn_layout.addWidget(self._presets_btn)
        
        # 默认预设下拉框
        default_preset_label = QLabel("默认预设:")
        top_btn_layout.addWidget(default_preset_label)
        self._default_preset_combo = QComboBox()
        self._default_preset_combo.setMinimumWidth(130)
        self._default_preset_combo.setToolTip("设置默认预设，新添加的文件将自动应用")
        self._default_preset_combo.currentTextChanged.connect(self._on_default_preset_changed)
        top_btn_layout.addWidget(self._default_preset_combo)
        
        self._env_vars_btn = self._create_button("环境变量配置", self._on_open_env_settings)
        self._env_vars_btn.setToolTip("配置自定义环境变量和预设")
        top_btn_layout.addWidget(self._env_vars_btn)
        
        self._plugins_btn = self._create_button("插件加载配置", self._on_open_plugin_settings)
        self._plugins_btn.setToolTip("配置预加载的插件和模块")
        top_btn_layout.addWidget(self._plugins_btn)
        
        top_btn_layout.addStretch()
        layout.addLayout(top_btn_layout)

        # 初始化快速预设下拉框
        self._refresh_quick_preset_combo()

        # 使用自定义树形控件代替表格，限制只能在文件之间拖拽
        self._file_tree = FileTreeWidget()
        self._file_tree.setHeaderLabels(self.COLUMN_HEADERS)
        self._file_tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._file_tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._file_tree.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self._file_tree.setRootIsDecorated(True)
        self._file_tree.setIndentation(20)
        self._file_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._file_tree.setDragDropMode(QAbstractItemView.InternalMove)
        self._file_tree.setDefaultDropAction(Qt.MoveAction)
        self._file_tree.setDragEnabled(True)
        self._file_tree.file_order_changed.connect(self._on_file_order_changed)
        self._file_tree.setAcceptDrops(True)
        self._file_tree.setDropIndicatorShown(True)
        self._file_tree.customContextMenuRequested.connect(self._on_file_tree_context_menu)
        # 允许列自由拖动调整位置
        self._file_tree.header().setSectionsMovable(True)
        # 恢复保存的列顺序
        try:
            saved_order = self._config_manager.get_column_order()
            if saved_order:
                self._file_tree.header().restoreState(saved_order)
        except Exception as e:
            print(f"恢复列顺序失败: {e}")
        # 调整列宽，确保所有列都能正常显示
        self._file_tree.setColumnWidth(0, 80)    # 状态
        self._file_tree.setColumnWidth(1, 150)   # 文件名
        self._file_tree.setColumnWidth(2, 100)   # 渲染层
        self._file_tree.setColumnWidth(3, 100)   # 起始帧
        self._file_tree.setColumnWidth(4, 100)   # 结束帧
        self._file_tree.setColumnWidth(5, 80)    # 步长
        self._file_tree.setColumnWidth(6, 100)   # 总帧数
        self._file_tree.setColumnWidth(7, 100)   # 相机
        self._file_tree.setColumnWidth(8, 100)   # 渲染器
        self._file_tree.setColumnWidth(9, 150)   # 输出路径
        self._file_tree.setColumnWidth(10, 70)   # 优先级
        self._file_tree.setColumnWidth(11, 60)   # 帧率
        # 保存列顺序变化
        self._file_tree.header().sectionMoved.connect(self._on_column_moved)
        self._file_tree.setMinimumHeight(250)  # 设置最小高度，确保初始显示足够大
        layout.addWidget(self._file_tree, 1)  # 添加拉伸因子，让文件列表占据可用空间

        button_layout = QHBoxLayout()
        add_btn = self._create_button("添加文件", self._on_add_files)
        refresh_btn = self._create_button("刷新列表", self._on_refresh_list)
        remove_btn = self._create_button("选中移除", self._on_remove_selected)
        clear_completed_btn = self._create_button("清除已完成", self._on_clear_completed)
        clear_btn = self._create_button("清空列表", self._on_clear_all)
        batch_renderer_btn = self._create_button("添加层", self._on_add_layers)
        gen_script_btn = self._create_button("生成脚本", self._on_generate_script)
        button_layout.addWidget(add_btn)
        button_layout.addWidget(refresh_btn)
        button_layout.addWidget(remove_btn)
        button_layout.addWidget(clear_completed_btn)
        button_layout.addWidget(clear_btn)
        button_layout.addWidget(batch_renderer_btn)
        button_layout.addWidget(gen_script_btn)
        layout.addLayout(button_layout)

        settings_group = self._create_settings_group()
        layout.addWidget(settings_group)

        control_group = self._create_control_group()
        layout.addWidget(control_group)
        
        return widget

    def _create_right_panel(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(5, 0, 0, 0)

        self._log_label_widget = QLabel("渲染日志")
        self._log_label_widget.setStyleSheet("font-weight: bold; font-size: 14px;")
        
        log_title_layout = QHBoxLayout()
        log_title_layout.addWidget(self._log_label_widget)
        log_title_layout.addStretch()
        
        self._log_help_btn = self._create_button("?", self._show_preset_help)
        self._log_help_btn.setStyleSheet("background-color: #0078d4; color: white; font-weight: bold; font-size: 14px; min-width: 30px; max-width: 30px; padding: 0px;")
        self._log_help_btn.setToolTip("查看使用说明")
        log_title_layout.addWidget(self._log_help_btn)

        # 收起/展开：收起后只留一条窄边，窗口同步收窄，左侧文件列表大小不变
        self._log_collapsed = False
        self._log_saved_sizes = None
        self._log_saved_window_width = None
        self._log_saved_min_width = None
        self._log_toggle_btn = self._create_button("▶", self._toggle_log_panel)
        self._log_toggle_btn.setFixedWidth(28)
        self._log_toggle_btn.setToolTip("收起渲染日志")
        log_title_layout.addWidget(self._log_toggle_btn)
        
        layout.addLayout(log_title_layout)

        self._log_text = QPlainTextEdit()
        self._log_text.setReadOnly(True)
        # 移除最大行数限制，保留所有日志
        # self._log_text.setMaximumBlockCount(100)
        layout.addWidget(self._log_text, 1)

        # 控制按钮整行包成一个 widget，收起时可以和日志一起隐藏
        self._log_controls_widget = QWidget()
        log_control_layout = QHBoxLayout(self._log_controls_widget)
        log_control_layout.setContentsMargins(0, 0, 0, 0)
        self._log_enabled_check = QCheckBox("记录日志文件")
        self._log_enabled_check.setChecked(False)
        log_control_layout.addWidget(self._log_enabled_check)
        log_control_layout.addStretch()
        clear_log_btn = self._create_button("清空日志", self._on_clear_log)
        open_output_btn = self._create_button("打开输出目录", self._on_open_output)
        open_log_btn = self._create_button("打开日志文件", self._on_open_log_file)
        log_control_layout.addWidget(clear_log_btn)
        log_control_layout.addWidget(open_output_btn)
        log_control_layout.addWidget(open_log_btn)
        layout.addWidget(self._log_controls_widget)

        self._log_panel_layout = layout
        self._log_panel = widget
        return widget

    def _toggle_log_panel(self):
        """收起/展开渲染日志面板。收起后日志压成一条窄边，窗口同步收窄，
        这样左侧文件列表大小不变，中间也不会留下一块空白"""
        if self._log_collapsed:
            self._log_panel.setMaximumWidth(16777215)
            self._log_panel_layout.setContentsMargins(5, 0, 0, 0)
            self._log_toggle_btn.setStyleSheet("")
            self._log_toggle_btn.setFixedWidth(28)
            self._log_label_widget.show()
            self._log_help_btn.show()
            self._log_text.show()
            self._log_controls_widget.show()
            self._log_toggle_btn.setText("▶")
            self._log_toggle_btn.setToolTip("收起渲染日志")
            # 先恢复最小宽度和窗口宽度，再还原两块区域各自的宽度
            if self._log_saved_min_width is not None:
                self.setMinimumWidth(self._log_saved_min_width)
            if self._log_saved_window_width:
                self.resize(self._log_saved_window_width, self.height())
            if self._log_saved_sizes:
                QTimer.singleShot(0, lambda: self._main_splitter.setSizes(self._log_saved_sizes))
            self._log_collapsed = False
        else:
            sizes = self._main_splitter.sizes()
            self._log_saved_sizes = list(sizes) if len(sizes) == 2 else None
            self._log_label_widget.hide()
            self._log_help_btn.hide()
            self._log_text.hide()
            self._log_controls_widget.hide()
            # 收起到只剩一个箭头按钮的宽度：去掉边距、按钮去掉内边距
            self._log_panel_layout.setContentsMargins(0, 0, 0, 0)
            self._log_toggle_btn.setStyleSheet("padding: 0px; font-size: 10px;")
            self._log_toggle_btn.setFixedWidth(20)
            self._log_panel.setMaximumWidth(22)
            if self._log_saved_sizes:
                freed = max(0, self._log_saved_sizes[1] - 22)
                self._log_saved_window_width = self.width()
                self._log_saved_min_width = self.minimumWidth()
                # 窗口有 1360 的最小宽度，不临时放宽就缩不下去，空白会留在中间
                target_width = max(200, self.width() - freed)
                self.setMinimumWidth(min(self._log_saved_min_width, target_width))
                self.resize(target_width, self.height())
                left_width = self._log_saved_sizes[0]
                QTimer.singleShot(0, lambda: self._main_splitter.setSizes([left_width, 22]))
            self._log_toggle_btn.setText("◀")
            self._log_toggle_btn.setToolTip("展开渲染日志")
            self._log_collapsed = True

    def _create_settings_group(self) -> QWidget:
        # 创建可折叠的设置面板（互斥展开，类似页面切换）
        self._settings_expanded = True  # 默认展开渲染设置
        self._properties_expanded = False  # 默认收起属性配置
        self._more_expanded = False  # 默认收起更多设置
        self._deadline_expanded = False  # 默认收起 Deadline 提交
        
        # 主容器
        group = QWidget()
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(0, 0, 0, 0)
        group_layout.setSpacing(0)
        
        # ========== 统一的标题栏（包含两个面板的标题） ==========
        self._combined_header = QWidget()
        header_layout = QHBoxLayout(self._combined_header)
        header_layout.setContentsMargins(6, 4, 6, 4)
        header_layout.setSpacing(0)
        
        # 渲染设置标题区域（可点击）
        settings_clickable = QWidget()
        settings_click_layout = QHBoxLayout(settings_clickable)
        settings_click_layout.setContentsMargins(0, 0, 0, 0)
        settings_click_layout.setSpacing(8)
        
        self._settings_expand_icon = QLabel("▼")
        self._settings_expand_icon.setStyleSheet("color: #4fc3f7; font-size: 12px;")
        settings_click_layout.addWidget(self._settings_expand_icon)
        
        settings_label = QLabel("渲染设置")
        settings_label.setStyleSheet("font-weight: bold; color: #4fc3f7;")
        settings_click_layout.addWidget(settings_label)
        
        header_layout.addWidget(settings_clickable)
        settings_clickable.setCursor(Qt.PointingHandCursor)
        settings_clickable.installEventFilter(self)
        self._settings_clickable_area = settings_clickable
        
        # 分隔线
        separator = QLabel("|")
        separator.setStyleSheet("color: #555555; margin: 0 8px;")
        header_layout.addWidget(separator)
        
        # 属性配置标题区域（可点击）
        properties_clickable = QWidget()
        properties_click_layout = QHBoxLayout(properties_clickable)
        properties_click_layout.setContentsMargins(0, 0, 0, 0)
        properties_click_layout.setSpacing(8)
        
        self._properties_expand_icon = QLabel("▶")
        self._properties_expand_icon.setStyleSheet("color: #4fc3f7; font-size: 12px;")
        properties_click_layout.addWidget(self._properties_expand_icon)
        
        properties_label = QLabel("属性配置")
        properties_label.setStyleSheet("font-weight: bold; color: #4fc3f7;")
        properties_click_layout.addWidget(properties_label)
        
        header_layout.addWidget(properties_clickable)
        properties_clickable.setCursor(Qt.PointingHandCursor)
        properties_clickable.installEventFilter(self)
        self._properties_clickable_area = properties_clickable

        # 分隔线
        more_separator = QLabel("|")
        more_separator.setStyleSheet("color: #555555; margin: 0 8px;")
        header_layout.addWidget(more_separator)

        # 更多设置标题区域（可点击）
        more_clickable = QWidget()
        more_click_layout = QHBoxLayout(more_clickable)
        more_click_layout.setContentsMargins(0, 0, 0, 0)
        more_click_layout.setSpacing(8)

        self._more_expand_icon = QLabel("▶")
        self._more_expand_icon.setStyleSheet("color: #4fc3f7; font-size: 12px;")
        more_click_layout.addWidget(self._more_expand_icon)

        more_label = QLabel("更多设置")
        more_label.setStyleSheet("font-weight: bold; color: #4fc3f7;")
        more_click_layout.addWidget(more_label)

        header_layout.addWidget(more_clickable)
        more_clickable.setCursor(Qt.PointingHandCursor)
        more_clickable.installEventFilter(self)
        self._more_clickable_area = more_clickable

        # 分隔线
        deadline_separator = QLabel("|")
        deadline_separator.setStyleSheet("color: #555555; margin: 0 8px;")
        header_layout.addWidget(deadline_separator)

        # Deadline 提交标题区域（可点击）
        deadline_clickable = QWidget()
        deadline_click_layout = QHBoxLayout(deadline_clickable)
        deadline_click_layout.setContentsMargins(0, 0, 0, 0)
        deadline_click_layout.setSpacing(8)

        self._deadline_expand_icon = QLabel("▶")
        self._deadline_expand_icon.setStyleSheet("color: #4fc3f7; font-size: 12px;")
        deadline_click_layout.addWidget(self._deadline_expand_icon)

        deadline_label = QLabel("Deadline 提交")
        deadline_label.setStyleSheet("font-weight: bold; color: #4fc3f7;")
        deadline_click_layout.addWidget(deadline_label)

        header_layout.addWidget(deadline_clickable)
        deadline_clickable.setCursor(Qt.PointingHandCursor)
        deadline_clickable.installEventFilter(self)
        self._deadline_clickable_area = deadline_clickable

        header_layout.addStretch()
        group_layout.addWidget(self._combined_header)
        
        # 创建水平布局，将两个面板并排放置
        panels_container = QWidget()
        panels_layout = QHBoxLayout(panels_container)
        panels_layout.setContentsMargins(0, 0, 0, 0)
        panels_layout.setSpacing(10)  # 两个面板之间的间距
        
        # ========== 渲染设置面板内容 ==========
        self._settings_content = QWidget()
        layout = QVBoxLayout(self._settings_content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        
        maya_layout = QHBoxLayout()
        maya_layout.addWidget(QLabel("Maya 版本:"))
        self._maya_combo = QComboBox()
        self._maya_combo.setMinimumWidth(200)
        maya_layout.addWidget(self._maya_combo, 1)
        add_maya_btn = self._create_button("手动添加", self._on_add_maya_version)
        add_maya_btn.setMaximumWidth(80)
        maya_layout.addWidget(add_maya_btn)
        layout.addLayout(maya_layout)

        renderer_layout = QHBoxLayout()
        renderer_layout.addWidget(QLabel("渲染器:"))
        self._renderer_combo = QComboBox()
        self._renderer_combo.setMinimumWidth(200)
        self._renderer_combo.addItems([
            "file_parser",
            "Maya Software",
            "Pencil+ 4 Line",
            "Arnold",
            "Redshift",
            "V-Ray",
            "Octane",
            "Maya Hardware",
            "Maya Hardware 2.0",
            "RenderMan",
            "Mental Ray",
            "IRay",
            "FinalRender",
        ])
        self._renderer_combo.setCurrentText("file_parser")
        renderer_layout.addWidget(self._renderer_combo, 1)
        
        # 全局设置启动选项
        self._renderer_global_check = QCheckBox("同步到文件")
        self._renderer_global_check.setChecked(False)
        self._renderer_global_check.setToolTip("勾选后，切换渲染器会同步更新所有文件的渲染器设置")
        renderer_layout.addWidget(self._renderer_global_check)
        
        layout.addLayout(renderer_layout)

        timeout_layout = QHBoxLayout()
        timeout_layout.setSpacing(15)
        
        # 单任务超时
        task_timeout_layout = QHBoxLayout()
        task_timeout_layout.setSpacing(3)
        task_timeout_label = QLabel("单任务超时(分钟):")
        task_timeout_label.setFixedWidth(100)
        task_timeout_layout.addWidget(task_timeout_label)
        self._timeout_check = QCheckBox()
        self._timeout_check.setChecked(False)
        self._timeout_check.setToolTip("勾选后，启用单任务超时检测，超过设定时间未完成则终止该任务")
        task_timeout_layout.addWidget(self._timeout_check)
        self._timeout_edit = QLineEdit("1440")
        self._timeout_edit.setFixedWidth(60)
        self._timeout_edit.setToolTip("单任务超时时间（分钟），超过此时间未完成则终止该任务")
        task_timeout_layout.addWidget(self._timeout_edit)
        task_timeout_layout.addStretch()
        timeout_layout.addLayout(task_timeout_layout)
        
        # 关机电脑
        shutdown_layout = QHBoxLayout()
        shutdown_layout.setSpacing(3)
        shutdown_label = QLabel("关机电脑:")
        shutdown_label.setFixedWidth(60)
        shutdown_layout.addWidget(shutdown_label)
        self._shutdown_timeout_check = QCheckBox()
        self._shutdown_timeout_check.setChecked(False)
        self._shutdown_timeout_check.setToolTip("勾选后，所有任务完成后等待设定时间自动关机电脑")
        shutdown_layout.addWidget(self._shutdown_timeout_check)
        self._shutdown_timeout_edit = QLineEdit("60")
        self._shutdown_timeout_edit.setFixedWidth(60)
        self._shutdown_timeout_edit.setToolTip("所有任务完成后等待此时间（分钟）自动关机电脑")
        self._shutdown_timeout_edit.setEnabled(False)
        shutdown_layout.addWidget(self._shutdown_timeout_edit)
        shutdown_layout.addStretch()
        timeout_layout.addLayout(shutdown_layout)
        
        # 允许添加重复文件
        allow_duplicate_layout = QHBoxLayout()
        allow_duplicate_layout.setSpacing(3)
        self._allow_duplicate_check = QCheckBox("允许添加重复文件")
        self._allow_duplicate_check.setChecked(False)
        self._allow_duplicate_check.setToolTip("勾选后，添加文件时允许添加重复的文件到列表中")
        allow_duplicate_layout.addWidget(self._allow_duplicate_check)
        allow_duplicate_layout.addStretch()
        timeout_layout.addLayout(allow_duplicate_layout)
        
        timeout_layout.addSpacing(15)
        # 用最小宽度而不是最大宽度：按钮文字是中英混排（"启动 Maya"），
        # 卡上限会把英文挤掉，只显示成"启动 May"
        self._launch_maya_btn = self._create_button("启动 Maya", self._on_launch_maya)
        self._launch_maya_btn.setMinimumWidth(96)
        self._launch_maya_btn.setToolTip("按当前选择的 Maya 版本和环境变量配置启动 Maya")
        timeout_layout.addWidget(self._launch_maya_btn)
        self._manual_btn = self._create_button("使用说明", self._on_open_manual)
        self._manual_btn.setMinimumWidth(96)
        timeout_layout.addWidget(self._manual_btn)
        self._window_settings_btn = self._create_button("窗口设置", self._on_window_settings)
        self._window_settings_btn.setMinimumWidth(96)
        self._window_settings_btn.setToolTip("设置最小化窗口和点关闭时的行为")
        timeout_layout.addWidget(self._window_settings_btn)
        timeout_layout.addStretch()
        layout.addLayout(timeout_layout)
        
        self._timeout_check.toggled.connect(self._timeout_edit.setEnabled)
        self._shutdown_timeout_check.toggled.connect(self._shutdown_timeout_edit.setEnabled)

        output_layout = QHBoxLayout()
        output_layout.addWidget(QLabel("输出路径:"))
        self._output_edit = QLineEdit()
        self._output_edit.setPlaceholderText("选择输出目录...")
        output_layout.addWidget(self._output_edit, 1)
        browse_btn = self._create_button("浏览", self._on_browse_output)
        browse_btn.setMaximumWidth(80)
        output_layout.addWidget(browse_btn)
        layout.addLayout(output_layout)

        # 输出路径模板
        template_layout = QHBoxLayout()
        self._output_template_enabled_check = QCheckBox("开启")
        self._output_template_enabled_check.setChecked(False)
        self._output_template_enabled_check.setToolTip("勾选后，渲染输出路径将使用模板生成，而非固定路径")
        template_layout.addWidget(self._output_template_enabled_check)
        template_layout.addWidget(QLabel("输出路径模板:"))
        self._output_template_edit = QLineEdit()
        self._output_template_edit.setPlaceholderText("例如: {parent}/output")
        template_layout.addWidget(self._output_template_edit, 1)
        layout.addLayout(template_layout)

        # 渲染选项并排布局
        options_layout = QHBoxLayout()
        options_layout.setContentsMargins(0, 0, 0, 0)
        options_layout.setSpacing(30)

        self._skip_existing_check = QCheckBox("跳过已存在帧")
        self._skip_existing_check.setChecked(False)
        options_layout.addWidget(self._skip_existing_check)
        
        self._skip_compatible_check = QCheckBox("兼容模式")
        self._skip_compatible_check.setChecked(False)
        options_layout.addWidget(self._skip_compatible_check)

        self._parse_file_check = QCheckBox("解析文件")
        self._parse_file_check.setChecked(self._config_manager.get_parse_file_enabled())
        options_layout.addWidget(self._parse_file_check)
        self._parse_file_check.stateChanged.connect(self._on_parse_file_toggled)

        self._capture_output_check = QCheckBox("实时捕获日志")
        self._capture_output_check.setChecked(False)
        options_layout.addWidget(self._capture_output_check)

        # Arnold 默认不输出逐帧进度，勾选后按 Arnold 日志行数估算进度。
        # 需要给渲染命令追加 -ai:lve，该参数名只在 Arnold 6.2.1.1 上验证过，
        # 所以默认关闭，产线验证 7.x 可用后再打开
        self._arnold_progress_check = QCheckBox("Arnold 逐帧进度")
        self._arnold_progress_check.setChecked(False)
        options_layout.addWidget(self._arnold_progress_check)

        self._show_env_log_check = QCheckBox("显示日志")
        self._show_env_log_check.setChecked(False)
        options_layout.addWidget(self._show_env_log_check)


        self._clean_env_check = QCheckBox("清除环境变量渲染")
        self._clean_env_check.setChecked(True)
        options_layout.addWidget(self._clean_env_check)

        options_layout.addStretch()
        layout.addLayout(options_layout)

        # 存储环境变量和插件配置
        self._custom_env_vars = []
        self._custom_plugins = []

        # 创建渲染设置面板容器
        self._settings_panel = QWidget()
        settings_panel_layout = QVBoxLayout(self._settings_panel)
        settings_panel_layout.setContentsMargins(0, 0, 0, 0)
        settings_panel_layout.setSpacing(0)
        settings_panel_layout.addWidget(self._settings_content)
        
        panels_layout.addWidget(self._settings_panel)
        
        # ========== 属性配置面板 ==========
        self._properties_panel = self._create_properties_panel()
        self._properties_panel.setVisible(self._properties_expanded)  # 默认隐藏
        panels_layout.addWidget(self._properties_panel, 1)
        
        # ========== 更多设置面板 ==========
        self._more_panel = self._create_more_settings_panel()
        self._more_panel.setVisible(self._more_expanded)  # 默认隐藏
        panels_layout.addWidget(self._more_panel, 1)  # stretch=1，让属性配置面板占据更多空间

        # ========== Deadline 提交面板 ==========
        self._deadline_panel = self._create_deadline_panel()
        self._deadline_panel.setVisible(self._deadline_expanded)  # 默认隐藏
        panels_layout.addWidget(self._deadline_panel, 1)
        
        group_layout.addWidget(panels_container)
        
        return group
    
    def _create_properties_panel(self) -> QWidget:
        """创建属性配置面板（不带标题栏，标题在统一标题栏中）"""
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        
        self._properties_content = QWidget()
        content_layout = QVBoxLayout(self._properties_content)
        content_layout.setContentsMargins(12, 12, 12, 12)
        content_layout.setSpacing(16)
        
        # 上半部分：渲染优化和输出设置并排
        top_row = QHBoxLayout()
        top_row.setSpacing(16)
        
        # 渲染优化
        render_group = QGroupBox("渲染优化")
        render_layout = QVBoxLayout(render_group)
        render_layout.setContentsMargins(8, 8, 8, 8)
        render_layout.setSpacing(6)
        
        self._multi_thread_check = QCheckBox("启用多线程渲染")
        self._multi_thread_check.setChecked(False)
        self._multi_thread_check.stateChanged.connect(self._on_prop_multi_thread_changed)
        render_layout.addWidget(self._multi_thread_check)
        
        thread_row = QHBoxLayout()
        thread_row.addWidget(QLabel("线程数:"))
        self._thread_count_spin = QSpinBox()
        self._thread_count_spin.setRange(1, 32)
        self._thread_count_spin.setValue(4)
        self._thread_count_spin.valueChanged.connect(self._on_prop_thread_count_changed)
        thread_row.addWidget(self._thread_count_spin)
        thread_row.addStretch()
        render_layout.addLayout(thread_row)
        
        self._gpu_accel_check = QCheckBox("启用 GPU 加速渲染")
        self._gpu_accel_check.setChecked(False)
        self._gpu_accel_check.stateChanged.connect(self._on_prop_gpu_accel_changed)
        render_layout.addWidget(self._gpu_accel_check)
        
        gpu_row = QHBoxLayout()
        gpu_row.addWidget(QLabel("GPU 设备:"))
        self._gpu_device_edit = QLineEdit()
        self._gpu_device_edit.setPlaceholderText("0,1 或 all")
        self._gpu_device_edit.setEnabled(False)
        self._gpu_device_edit.textChanged.connect(self._on_prop_gpu_device_changed)
        gpu_row.addWidget(self._gpu_device_edit)
        gpu_row.addStretch()
        render_layout.addLayout(gpu_row)
        
        # 并行渲染设置
        self._parallel_render_check = QCheckBox("启用并行渲染")
        self._parallel_render_check.setChecked(False)
        self._parallel_render_check.stateChanged.connect(self._on_prop_parallel_render_changed)
        render_layout.addWidget(self._parallel_render_check)
        
        parallel_row = QHBoxLayout()
        parallel_row.addWidget(QLabel("任务数:"))
        self._parallel_count_spin = QSpinBox()
        self._parallel_count_spin.setRange(2, 16)
        self._parallel_count_spin.setValue(2)
        self._parallel_count_spin.setFixedWidth(60)
        self._parallel_count_spin.setEnabled(False)
        self._parallel_count_spin.valueChanged.connect(self._on_prop_parallel_count_changed)
        self._parallel_render_check.stateChanged.connect(lambda state: self._parallel_count_spin.setEnabled(state == 2))
        parallel_row.addWidget(self._parallel_count_spin)
        parallel_row.addStretch()
        render_layout.addLayout(parallel_row)
        
        self._persistent_layer_render_check = QCheckBox("分层渲染")
        self._persistent_layer_render_check.setChecked(False)
        self._persistent_layer_render_check.stateChanged.connect(self._on_prop_persistent_layer_render_changed)
        render_layout.addWidget(self._persistent_layer_render_check)
        
        # 覆盖帧率：Render.exe 没有 fps 参数，官方做法是用 -preRender
        # 执行 MEL "currentUnit -time ..." 在渲染前改场景帧率
        fps_row = QHBoxLayout()
        self._fps_override_check = QCheckBox("覆盖帧率")
        self._fps_override_check.setChecked(False)
        self._fps_override_check.stateChanged.connect(self._on_prop_fps_override_changed)
        fps_row.addWidget(self._fps_override_check)
        self._fps_override_combo = QComboBox()
        for _label, _unit in [
            ("24 fps (film)", "film"),
            ("25 fps (pal)", "pal"),
            ("30 fps (ntsc)", "ntsc"),
            ("48 fps (show)", "show"),
            ("50 fps (palf)", "palf"),
            ("60 fps (ntscf)", "ntscf"),
            ("23.976 fps", "23.976fps"),
            ("29.97 fps", "29.97fps"),
            ("59.94 fps", "59.94fps"),
        ]:
            self._fps_override_combo.addItem(_label, _unit)
        self._fps_override_combo.setEnabled(False)
        self._fps_override_combo.currentIndexChanged.connect(self._on_prop_fps_value_changed)
        fps_row.addWidget(self._fps_override_combo)
        fps_row.addStretch()
        render_layout.addLayout(fps_row)
        
        top_row.addWidget(render_group, 1)
        
        # 输出设置
        output_group = QGroupBox("输出设置")
        output_layout = QVBoxLayout(output_group)
        output_layout.setContentsMargins(8, 8, 8, 8)
        output_layout.setSpacing(6)
        
        self._override_resolution_check = QCheckBox("渲染尺寸")
        self._override_resolution_check.setChecked(False)
        self._override_resolution_check.stateChanged.connect(self._on_prop_override_resolution_changed)
        output_layout.addWidget(self._override_resolution_check)
        
        res_row = QHBoxLayout()
        res_row.addWidget(QLabel("宽度:"))
        self._resolution_width_spin = QSpinBox()
        self._resolution_width_spin.setRange(1, 8192)
        self._resolution_width_spin.setValue(1920)
        self._resolution_width_spin.setEnabled(False)
        self._resolution_width_spin.valueChanged.connect(self._on_prop_resolution_width_changed)
        res_row.addWidget(self._resolution_width_spin)
        res_row.addWidget(QLabel("高度:"))
        self._resolution_height_spin = QSpinBox()
        self._resolution_height_spin.setRange(1, 8192)
        self._resolution_height_spin.setValue(1080)
        self._resolution_height_spin.setEnabled(False)
        self._resolution_height_spin.valueChanged.connect(self._on_prop_resolution_height_changed)
        res_row.addWidget(self._resolution_height_spin)
        res_row.addStretch()
        output_layout.addLayout(res_row)
        
        self._override_format_check = QCheckBox("输出格式")
        self._override_format_check.setChecked(False)
        self._override_format_check.stateChanged.connect(self._on_prop_override_format_changed)
        output_layout.addWidget(self._override_format_check)
        
        fmt_row = QHBoxLayout()
        fmt_row.setContentsMargins(16, 0, 0, 0)
        fmt_row.setSpacing(8)
        fmt_row.addWidget(QLabel("格式:"))
        self._output_format_combo = QComboBox()
        self._output_format_combo.addItems(["exr", "png", "jpg", "tiff", "tga", "bmp", "gif"])
        self._output_format_combo.setCurrentText("exr")
        self._output_format_combo.setEnabled(False)
        self._output_format_combo.currentTextChanged.connect(self._on_prop_output_format_changed)
        fmt_row.addWidget(self._output_format_combo)
        fmt_row.addStretch()
        output_layout.addLayout(fmt_row)
        
        self._override_name_check = QCheckBox("名称格式")
        self._override_name_check.setChecked(False)
        self._override_name_check.stateChanged.connect(self._on_prop_override_name_changed)
        output_layout.addWidget(self._override_name_check)
        
        name_row = QHBoxLayout()
        name_row.setContentsMargins(16, 0, 0, 0)
        name_row.setSpacing(8)
        name_row.addWidget(QLabel("格式:"))
        self._name_format_combo = QComboBox()
        self._name_format_combo.setEditable(True)
        self._name_format_combo.addItems([
            "name.#.ext",
            "name_.#.ext",
            "name_#.ext",
            "name.ext",
            "<Scene>_<Layer>_#.ext",
            "<Scene>.<Layer>_#.ext",
            "render_#.ext",
            "frame_#.ext"
        ])
        self._name_format_combo.setCurrentText("name.#.ext")
        self._name_format_combo.setEnabled(False)
        self._name_format_combo.currentTextChanged.connect(self._on_prop_name_format_changed)
        name_row.addWidget(self._name_format_combo)
        name_row.addStretch()
        output_layout.addLayout(name_row)
        
        top_row.addWidget(output_group, 1)
        
        content_layout.addLayout(top_row)
        
        content_layout.addStretch()
        
        panel_layout.addWidget(self._properties_content)
        
        # 连接信号
        self._gpu_accel_check.stateChanged.connect(self._on_gpu_accel_check_changed)
        self._override_resolution_check.stateChanged.connect(self._on_resolution_check_changed)
        self._override_format_check.stateChanged.connect(self._on_format_check_changed)
        self._override_name_check.stateChanged.connect(self._on_name_check_changed)
        
        return panel

    def _create_more_settings_panel(self) -> QWidget:
        """创建更多设置面板"""
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)

        self._more_content = QWidget()
        content_layout = QVBoxLayout(self._more_content)
        content_layout.setContentsMargins(12, 12, 12, 12)
        content_layout.setSpacing(16)

        # 文件解析
        parse_group = QGroupBox("文件解析")
        parse_layout = QVBoxLayout(parse_group)
        parse_layout.setContentsMargins(8, 8, 8, 8)
        parse_layout.setSpacing(6)

        self._mayapy_parse_check = QCheckBox("使用 mayapy 解析文件")
        self._mayapy_parse_check.setChecked(self._config_manager.get_mayapy_parse_enabled())
        self._mayapy_parse_check.stateChanged.connect(self._on_mayapy_parse_toggled)
        parse_layout.addWidget(self._mayapy_parse_check)

        self._parse_preview_check = QCheckBox("解析时预览渲染层设置")
        self._parse_preview_check.setChecked(self._config_manager.get_parse_preview_enabled())
        self._parse_preview_check.stateChanged.connect(self._on_parse_preview_toggled)
        parse_layout.addWidget(self._parse_preview_check)

        # 解析方式：场景用的是传统渲染层还是 Render Setup，决定层覆盖从哪里读
        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(6)
        mode_row.addWidget(QLabel("解析方式:"))
        self._render_layer_mode_combo = QComboBox()
        self._render_layer_mode_combo.addItem("自动（按场景判定）", "auto")
        self._render_layer_mode_combo.addItem("传统渲染层", "legacy")
        self._render_layer_mode_combo.addItem("Render Setup", "renderSetup")
        saved_index = self._render_layer_mode_combo.findData(
            self._config_manager.get_render_layer_mode()
        )
        if saved_index >= 0:
            self._render_layer_mode_combo.setCurrentIndex(saved_index)
        self._render_layer_mode_combo.currentIndexChanged.connect(self._on_render_layer_mode_changed)
        mode_row.addWidget(self._render_layer_mode_combo, 1)
        parse_layout.addLayout(mode_row)

        # 持久进程渲染：同一个渲染任务里只启动一次 mayabatch，加载场景后连续执行所有批次
        self._persistent_process_check = QCheckBox("启用进程渲染")
        self._persistent_process_check.setChecked(
            self._config_manager.get('persistent_process_render', False)
        )
        self._persistent_process_check.stateChanged.connect(self._on_persistent_process_toggled)
        parse_layout.addWidget(self._persistent_process_check)

        parse_layout.addStretch()

        # 渲染完成通知
        notify_group = QGroupBox("渲染完成通知")
        notify_layout = QVBoxLayout(notify_group)
        notify_layout.setContentsMargins(8, 8, 8, 8)
        notify_layout.setSpacing(6)

        self._notify_sound_check = QCheckBox("完成后播放提示音")
        self._notify_sound_check.setChecked(self._config_manager.get_play_sound_on_complete())
        self._notify_sound_check.stateChanged.connect(self._on_notify_sound_toggled)
        notify_layout.addWidget(self._notify_sound_check)

        self._notify_alert_check = QCheckBox("完成后弹出通知")
        self._notify_alert_check.setChecked(self._config_manager.get_show_notification_on_complete())
        self._notify_alert_check.stateChanged.connect(self._on_notify_alert_toggled)
        notify_layout.addWidget(self._notify_alert_check)

        notify_layout.addStretch()

        # 分布式渲染
        dist_group = QGroupBox("分布式渲染")
        dist_layout = QVBoxLayout(dist_group)
        dist_layout.setContentsMargins(8, 8, 8, 8)
        dist_layout.setSpacing(6)

        self._dist_render_check = QCheckBox("启用局域网分布式渲染")
        self._dist_render_check.setChecked(self._config_manager.get_dist_render_enabled())
        self._dist_render_check.stateChanged.connect(self._on_dist_render_toggled)
        dist_layout.addWidget(self._dist_render_check)

        dist_mode_layout = QHBoxLayout()
        dist_mode_layout.addWidget(QLabel("模式:"))
        self._dist_mode_combo = QComboBox()
        self._dist_mode_combo.addItems(["Master (主控)", "Worker (工作节点)"])
        current_mode = self._config_manager.get_dist_render_mode()
        self._dist_mode_combo.setCurrentText(current_mode)
        self._dist_mode_combo.currentTextChanged.connect(self._on_dist_mode_changed)
        dist_mode_layout.addWidget(self._dist_mode_combo)
        dist_layout.addLayout(dist_mode_layout)

        dist_port_layout = QHBoxLayout()
        dist_port_layout.addWidget(QLabel("端口:"))
        self._dist_port_spin = QSpinBox()
        self._dist_port_spin.setRange(1024, 65535)
        self._dist_port_spin.setValue(self._config_manager.get_dist_render_port())
        self._dist_port_spin.setFixedWidth(80)
        self._dist_port_spin.valueChanged.connect(self._on_dist_port_changed)
        dist_port_layout.addWidget(self._dist_port_spin)
        dist_port_layout.addStretch()
        dist_layout.addLayout(dist_port_layout)

        # 一机多帧设置
        concurrent_layout = QHBoxLayout()
        concurrent_layout.addWidget(QLabel("一机多帧:"))
        self._dist_concurrent_spin = QSpinBox()
        self._dist_concurrent_spin.setRange(0, 999)
        self._dist_concurrent_spin.setValue(self._config_manager.get_dist_concurrent_frames())
        self._dist_concurrent_spin.setFixedWidth(60)
        self._dist_concurrent_spin.setToolTip("0=使用帧范围渲染，1=逐帧渲染，>1=一机多帧（同时渲染多帧）")
        self._dist_concurrent_spin.valueChanged.connect(self._on_dist_concurrent_changed)
        concurrent_layout.addWidget(self._dist_concurrent_spin)
        concurrent_layout.addWidget(QLabel("(0=帧范围，1=逐帧，>1=一机多帧)"))
        concurrent_layout.addStretch()
        dist_layout.addLayout(concurrent_layout)

        # Master 设置
        self._dist_master_widget = QWidget()
        dist_master_layout = QVBoxLayout(self._dist_master_widget)
        dist_master_layout.setContentsMargins(0, 0, 0, 0)
        dist_master_layout.setSpacing(4)

        master_info_layout = QHBoxLayout()
        master_info_layout.addWidget(QLabel("本机 IP:"))
        self._dist_local_ip_label = QLabel("加载中...")
        self._dist_local_ip_label.setStyleSheet("color: #4fc3f7;")
        master_info_layout.addWidget(self._dist_local_ip_label)
        master_info_layout.addStretch()
        dist_master_layout.addLayout(master_info_layout)

        dist_node_btn_layout = QHBoxLayout()
        self._dist_manage_nodes_btn = QPushButton("管理节点")
        self._dist_manage_nodes_btn.clicked.connect(self._on_manage_nodes)
        dist_node_btn_layout.addWidget(self._dist_manage_nodes_btn)
        
        dist_node_btn_layout.addStretch()
        dist_master_layout.addLayout(dist_node_btn_layout)

        # Master 本身也作为 Worker 参与渲染
        master_worker_layout = QHBoxLayout()
        self._dist_master_as_worker_check = QCheckBox("本机也参与渲染")
        self._dist_master_as_worker_check.setChecked(self._config_manager.get_dist_master_as_worker())
        self._dist_master_as_worker_check.stateChanged.connect(self._on_dist_master_as_worker_changed)
        self._dist_master_as_worker_check.setToolTip("Master 主机同时作为 Worker 参与渲染任务")
        master_worker_layout.addWidget(self._dist_master_as_worker_check)
        master_worker_layout.addStretch()
        dist_master_layout.addLayout(master_worker_layout)

        dist_master_layout.addStretch()
        dist_layout.addWidget(self._dist_master_widget)

        # Worker 设置
        self._dist_worker_widget = QWidget()
        dist_worker_layout = QVBoxLayout(self._dist_worker_widget)
        dist_worker_layout.setContentsMargins(0, 0, 0, 0)
        dist_worker_layout.setSpacing(4)

        worker_addr_layout = QHBoxLayout()
        worker_addr_layout.addWidget(QLabel("Master 地址:"))
        self._dist_master_addr_edit = QLineEdit()
        self._dist_master_addr_edit.setPlaceholderText("例如: 192.168.1.100")
        self._dist_master_addr_edit.setText(self._config_manager.get_dist_master_address())
        self._dist_master_addr_edit.textChanged.connect(self._on_dist_master_addr_changed)
        worker_addr_layout.addWidget(self._dist_master_addr_edit)
        dist_worker_layout.addLayout(worker_addr_layout)

        worker_status_layout = QHBoxLayout()
        worker_status_layout.addWidget(QLabel("状态:"))
        self._dist_worker_status_label = QLabel("未连接")
        self._dist_worker_status_label.setStyleSheet("color: #888;")
        worker_status_layout.addWidget(self._dist_worker_status_label)
        worker_status_layout.addStretch()
        dist_worker_layout.addLayout(worker_status_layout)

        dist_worker_layout.addStretch()
        dist_layout.addWidget(self._dist_worker_widget)

        # 根据模式显示/隐藏
        self._update_dist_render_ui()

        dist_layout.addStretch()

        # 渲染行为（悬停时说明显示在底部提示栏，不用浮动 tooltip 遮挡界面）
        behavior_group = QGroupBox("渲染行为")
        behavior_layout = QVBoxLayout(behavior_group)
        behavior_layout.setContentsMargins(8, 8, 8, 8)
        behavior_layout.setSpacing(6)

        self._auto_queue_new_files_check = QCheckBox("渲染中新增的文件自动排队渲染")
        self._auto_queue_new_files_check.setChecked(self._config_manager.get_auto_render_added_files())
        self._auto_queue_new_files_check.stateChanged.connect(self._on_auto_queue_new_files_toggled)
        behavior_layout.addWidget(self._auto_queue_new_files_check)

        behavior_layout.addStretch()

        # 渲染完成通知与渲染行为上下叠在中间一列
        notify_column = QVBoxLayout()
        notify_column.setContentsMargins(0, 0, 0, 0)
        notify_column.addWidget(notify_group)
        notify_column.addWidget(behavior_group)
        notify_column.addStretch()

        # 三个功能区并排
        row_layout = QHBoxLayout()
        row_layout.addWidget(parse_group, 1)
        row_layout.addLayout(notify_column, 1)
        row_layout.addWidget(dist_group, 1)
        content_layout.addLayout(row_layout)

        content_layout.addStretch()
        content_layout.addStretch()

        panel_layout.addWidget(self._more_content)

        return panel

    def _create_deadline_panel(self) -> QWidget:
        """Deadline 提交面板（标题在统一标题栏中）"""
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)

        self._deadline_content = QWidget()
        content_layout = QVBoxLayout(self._deadline_content)
        content_layout.setContentsMargins(12, 12, 12, 12)
        content_layout.setSpacing(8)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        # 第一行：仓库地址（可留空自动检测，也可手动填写）
        grid.addWidget(QLabel("仓库:"), 0, 0)
        self._deadline_repo_edit = QLineEdit(str(self._config_manager.get("deadline_repository", "") or ""))
        self._deadline_repo_edit.setPlaceholderText("留空自动检测，可手动填写，如 \\\\服务器\\DeadlineRepository10")
        grid.addWidget(self._deadline_repo_edit, 0, 1, 1, 3)

        self._deadline_repo_lock_check = QCheckBox("锁定")
        self._deadline_repo_lock_check.setChecked(
            bool(self._config_manager.get("deadline_repo_locked", False)))
        self._deadline_repo_lock_check.toggled.connect(self._on_deadline_repo_lock_toggled)
        grid.addWidget(self._deadline_repo_lock_check, 0, 4)
        # 初始状态：锁定时仓库地址只读
        self._deadline_repo_edit.setReadOnly(self._deadline_repo_lock_check.isChecked())

        # 第二行：任务名前缀 + 提交备注 + 暂停提交（并排，省一行高度）
        grid.addWidget(QLabel("任务名前缀:"), 1, 0)
        self._deadline_prefix_edit = QLineEdit(str(self._config_manager.get("deadline_job_prefix", "") or ""))
        self._deadline_prefix_edit.setPlaceholderText("留空则使用场景名")
        grid.addWidget(self._deadline_prefix_edit, 1, 1)

        grid.addWidget(QLabel("提交备注:"), 1, 2)
        self._deadline_comment_edit = QLineEdit(
            str(self._config_manager.get("deadline_comment", "Maya Batch_Render 提交") or ""))
        self._deadline_comment_edit.setPlaceholderText("显示在 Deadline Monitor 的 Comment 列")
        grid.addWidget(self._deadline_comment_edit, 1, 3)

        self._deadline_suspend_check = QCheckBox("提交后暂停")
        self._deadline_suspend_check.setChecked(bool(self._config_manager.get("deadline_suspend", False)))
        grid.addWidget(self._deadline_suspend_check, 1, 4)

        # 第三行：池 / 组 / 传递环境变量
        grid.addWidget(QLabel("池:"), 2, 0)
        self._deadline_pool_combo = QComboBox()
        self._deadline_pool_combo.setEditable(True)
        self._deadline_pool_combo.setMinimumWidth(120)
        self._deadline_pool_combo.addItem(str(self._config_manager.get("deadline_pool", "none") or "none"))
        grid.addWidget(self._deadline_pool_combo, 2, 1)

        grid.addWidget(QLabel("组:"), 2, 2)
        self._deadline_group_combo = QComboBox()
        self._deadline_group_combo.setEditable(True)
        self._deadline_group_combo.setMinimumWidth(120)
        self._deadline_group_combo.addItem(str(self._config_manager.get("deadline_group", "none") or "none"))
        grid.addWidget(self._deadline_group_combo, 2, 3)

        self._deadline_env_check = QCheckBox("传递环境变量")
        self._deadline_env_check.setChecked(bool(self._config_manager.get("deadline_pass_env", False)))
        grid.addWidget(self._deadline_env_check, 2, 4)

        # 第四行：优先级 / 分块 / 跳过已存在帧
        grid.addWidget(QLabel("优先级:"), 3, 0)
        self._deadline_priority_spin = QSpinBox()
        self._deadline_priority_spin.setRange(0, 100)
        self._deadline_priority_spin.setValue(int(self._config_manager.get("deadline_priority", 50) or 50))
        grid.addWidget(self._deadline_priority_spin, 3, 1)

        grid.addWidget(QLabel("分块大小:"), 3, 2)
        self._deadline_chunk_spin = QSpinBox()
        self._deadline_chunk_spin.setRange(1, 100000)
        self._deadline_chunk_spin.setValue(int(self._config_manager.get("deadline_chunk_size", 1) or 1))
        grid.addWidget(self._deadline_chunk_spin, 3, 3)

        self._deadline_skip_check = QCheckBox("跳过已存在帧")
        self._deadline_skip_check.setChecked(bool(self._config_manager.get("deadline_skip_existing", False)))
        grid.addWidget(self._deadline_skip_check, 3, 4)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        content_layout.addLayout(grid)

        # 选中统计 + Deadline 连接状态
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        self._deadline_sel_label = QLabel("已选 0 个文件")
        self._deadline_sel_label.setStyleSheet("color: #cccccc;")
        status_row.addWidget(self._deadline_sel_label)
        status_row.addStretch()
        self._deadline_conn_label = QLabel("Deadline: 未检测")
        self._deadline_conn_label.setStyleSheet("color: #888888;")
        status_row.addWidget(self._deadline_conn_label)
        content_layout.addLayout(status_row)

        # 操作按钮
        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(8)
        self._deadline_submit_btn = self._create_button("提交选中文件", lambda: self._on_deadline_submit(False))
        self._deadline_submit_btn.setObjectName("startButton")
        self._deadline_submit_btn.setMinimumWidth(110)
        self._deadline_submit_all_btn = self._create_button("提交全部文件", lambda: self._on_deadline_submit(True))
        self._deadline_submit_all_btn.setMinimumWidth(110)
        self._deadline_detect_btn = self._create_button("检测连接", lambda: self._refresh_deadline_connection(True))
        self._deadline_detect_btn.setMinimumWidth(90)
        self._deadline_job_settings_btn = self._create_button(
            "作业设置", self._on_open_deadline_job_settings)
        self._deadline_job_settings_btn.setMinimumWidth(90)
        self._deadline_help_btn = self._create_button(
            "Deadline 说明", lambda: self._on_open_manual("deadline-submit"))
        self._deadline_help_btn.setMinimumWidth(110)
        button_row.addWidget(self._deadline_submit_btn)
        button_row.addWidget(self._deadline_submit_all_btn)
        button_row.addWidget(self._deadline_detect_btn)
        button_row.addWidget(self._deadline_job_settings_btn)

        # 解析方式放在按钮这一排（Deadline 说明之前），和属性配置里的下拉双向同步
        button_row.addSpacing(12)
        button_row.addWidget(QLabel("解析方式:"))
        self._deadline_layer_mode_combo = QComboBox()
        self._deadline_layer_mode_combo.addItem("自动（按场景判定）", "auto")
        self._deadline_layer_mode_combo.addItem("传统渲染层", "legacy")
        self._deadline_layer_mode_combo.addItem("Render Setup", "renderSetup")
        deadline_mode_index = self._deadline_layer_mode_combo.findData(
            self._config_manager.get_render_layer_mode())
        if deadline_mode_index >= 0:
            self._deadline_layer_mode_combo.setCurrentIndex(deadline_mode_index)
        self._deadline_layer_mode_combo.currentIndexChanged.connect(
            self._on_deadline_layer_mode_changed)
        button_row.addWidget(self._deadline_layer_mode_combo)

        button_row.addSpacing(12)
        button_row.addWidget(self._deadline_help_btn)

        button_row.addStretch()
        content_layout.addLayout(button_row)

        content_layout.addStretch()
        panel_layout.addWidget(self._deadline_content)

        # 所有控件创建完再连信号，避免初始化时把默认值写回配置
        self._deadline_repo_edit.editingFinished.connect(self._save_deadline_settings)
        self._deadline_repo_edit.returnPressed.connect(lambda: self._refresh_deadline_connection(True))
        self._deadline_prefix_edit.editingFinished.connect(self._save_deadline_settings)
        self._deadline_comment_edit.editingFinished.connect(self._save_deadline_settings)
        self._deadline_pool_combo.currentTextChanged.connect(self._save_deadline_settings)
        self._deadline_group_combo.currentTextChanged.connect(self._save_deadline_settings)
        self._deadline_priority_spin.valueChanged.connect(self._save_deadline_settings)
        self._deadline_chunk_spin.valueChanged.connect(self._save_deadline_settings)
        self._deadline_suspend_check.stateChanged.connect(self._save_deadline_settings)
        self._deadline_skip_check.stateChanged.connect(self._save_deadline_settings)
        self._deadline_env_check.stateChanged.connect(self._save_deadline_settings)
        self._file_tree.itemSelectionChanged.connect(self._update_deadline_selection_label)

        # 启动后静默检测一次 Deadline 连接，不阻塞界面
        QTimer.singleShot(600, lambda: self._refresh_deadline_connection(False))

        return panel

    def _save_deadline_settings(self):
        """保存 Deadline 面板的常用参数"""
        if not hasattr(self, "_deadline_prefix_edit"):
            return
        self._config_manager.set("deadline_repository", self._deadline_repo_edit.text().strip())
        self._config_manager.set("deadline_repo_locked", self._deadline_repo_lock_check.isChecked())
        self._config_manager.set("deadline_job_prefix", self._deadline_prefix_edit.text().strip())
        self._config_manager.set("deadline_comment", self._deadline_comment_edit.text().strip())
        self._config_manager.set("deadline_pool", self._deadline_pool_combo.currentText().strip() or "none")
        self._config_manager.set("deadline_group", self._deadline_group_combo.currentText().strip() or "none")
        self._config_manager.set("deadline_priority", self._deadline_priority_spin.value())
        self._config_manager.set("deadline_chunk_size", self._deadline_chunk_spin.value())
        self._config_manager.set("deadline_suspend", self._deadline_suspend_check.isChecked())
        self._config_manager.set("deadline_skip_existing", self._deadline_skip_check.isChecked())
        self._config_manager.set("deadline_pass_env", self._deadline_env_check.isChecked())
        self._config_manager.save_config()

    def _on_deadline_repo_lock_toggled(self, checked):
        """仓库地址锁定后只读，防止误改"""
        self._deadline_repo_edit.setReadOnly(bool(checked))
        self._config_manager.set("deadline_repo_locked", bool(checked))
        self._config_manager.save_config()

    def _on_open_deadline_job_settings(self):
        """Deadline 作业设置：同时渲染上限、允许/排除的 Worker 列表"""
        from PyQt5.QtWidgets import QRadioButton, QPushButton

        dialog = QDialog(self)
        dialog.setWindowTitle("Deadline 作业设置")
        dialog.resize(560, 540)
        layout = QVBoxLayout(dialog)
        layout.setSpacing(10)

        limit_row = QHBoxLayout()
        limit_row.addWidget(QLabel("同时渲染 Worker 上限:"))
        limit_spin = QSpinBox()
        limit_spin.setRange(0, 9999)
        limit_spin.setValue(int(self._config_manager.get("deadline_machine_limit", 0) or 0))
        limit_row.addWidget(limit_spin)
        limit_row.addWidget(QLabel("0 = 不限制"))
        limit_row.addStretch()
        layout.addLayout(limit_row)

        list_group = QGroupBox("Worker 列表（对应 Allow List / Deny List）")
        list_layout = QVBoxLayout(list_group)
        allow_radio = QRadioButton("只允许列表中的 Worker（Allow List）")
        deny_radio = QRadioButton("排除列表中的 Worker（Deny List）")
        mode = str(self._config_manager.get("deadline_worker_list_mode", "allow") or "allow")
        (deny_radio if mode == "deny" else allow_radio).setChecked(True)
        list_layout.addWidget(allow_radio)
        list_layout.addWidget(deny_radio)
        worker_edit = QPlainTextEdit()
        worker_edit.setPlaceholderText("每行一个 Worker，也可用逗号分隔；留空表示不限制")
        worker_edit.setMinimumHeight(140)
        worker_names = [n for n in self._normalize_worker_list(
            str(self._config_manager.get("deadline_worker_list", "") or "")).split(",") if n]
        worker_edit.setPlainText("\n".join(worker_names))
        list_layout.addWidget(worker_edit)

        worker_row = QHBoxLayout()
        worker_row.addStretch()
        load_workers_btn = QPushButton("加载...")
        save_workers_btn = QPushButton("保存...")
        load_workers_btn.setFixedWidth(70)
        save_workers_btn.setFixedWidth(70)
        worker_row.addWidget(load_workers_btn)
        worker_row.addWidget(save_workers_btn)
        list_layout.addLayout(worker_row)
        hint = QLabel("对应 Deadline 作业属性 MachineLimit / Allow List / Deny List")
        hint.setStyleSheet("color: #888; font-size: 11px;")
        list_layout.addWidget(hint)

        # 输出文件名：Deadline Monitor 的 View Output 依赖它
        output_row = QHBoxLayout()
        output_row.addWidget(QLabel("输出文件名:"))
        output_name_edit = QLineEdit(
            str(self._config_manager.get("deadline_output_filename", "") or ""))
        output_name_edit.setPlaceholderText(
            "如 beauty.####.exr；支持 {scene} 和 {layer}，留空则只能 Explore Output")
        output_row.addWidget(output_name_edit, 1)
        list_layout.addLayout(output_row)

        layout.addWidget(list_group)
        layout.addStretch()

        btn_row = QHBoxLayout()
        ok_btn = QPushButton("确定")
        ok_btn.setObjectName("startButton")
        cancel_btn = QPushButton("取消")
        btn_row.addStretch()
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        def apply():
            self._config_manager.set("deadline_machine_limit", limit_spin.value())
            self._config_manager.set(
                "deadline_worker_list_mode", "deny" if deny_radio.isChecked() else "allow")
            self._config_manager.set("deadline_worker_list", self._normalize_worker_list(
                worker_edit.toPlainText()))
            self._config_manager.set("deadline_output_filename", output_name_edit.text().strip())
            self._config_manager.save_config()
            dialog.accept()

        def load_workers():
            path, _ = QFileDialog.getOpenFileName(
                dialog, "加载 Worker 列表", "", "文本文件 (*.txt);;所有文件 (*.*)")
            if not path:
                return
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as file:
                    text = file.read()
            except OSError as exc:
                QMessageBox.warning(dialog, "加载失败", str(exc))
                return
            names = [n for n in self._parse_worker_list_text(text).split(",") if n]
            worker_edit.setPlainText("\n".join(names))

        def save_workers():
            path, _ = QFileDialog.getSaveFileName(
                dialog, "保存 Worker 列表", "deadline_workers.txt",
                "文本文件 (*.txt);;所有文件 (*.*)")
            if not path:
                return
            names = [n for n in self._parse_worker_list_text(
                worker_edit.toPlainText()).split(",") if n]
            try:
                with open(path, "w", encoding="utf-8") as file:
                    file.write("\n".join(names))
            except OSError as exc:
                QMessageBox.warning(dialog, "保存失败", str(exc))

        load_workers_btn.clicked.connect(load_workers)
        save_workers_btn.clicked.connect(save_workers)
        ok_btn.clicked.connect(apply)
        cancel_btn.clicked.connect(dialog.reject)
        dialog.exec_()

    @staticmethod
    def _parse_worker_list_text(text):
        """把 txt 里的 Worker 列表读成逗号分隔（支持换行/逗号/分号混用）。"""
        names = []
        for part in re.split(r"[\s,;]+", text or ""):
            name = part.strip()
            if name and name not in names:
                names.append(name)
        return ",".join(names)

    @staticmethod
    def _normalize_worker_list(text):
        """统一 Worker 列表格式：去掉逗号两侧空格、去重，用英文逗号连接。

        Deadline 的 Whitelist/Blacklist 会按逗号拆分，名字前多一个空格会被当成
        另一台机器，导致 Allow/Deny 只匹配到第一个。
        """
        names = []
        for part in re.split(r"[,;\r\n]+", text or ""):
            name = part.strip()
            if name and name not in names:
                names.append(name)
        return ",".join(names)

    def _update_deadline_selection_label(self):
        if not hasattr(self, "_deadline_sel_label"):
            return
        count = len(self._get_deadline_selected_files())
        self._deadline_sel_label.setText("已选 %d 个文件" % count)

    def _get_deadline_selected_files(self):
        """选中的文件 task_id；选中渲染层子节点时取它所属的文件"""
        result = []
        for item in self._file_tree.selectedItems():
            file_item = item.parent() or item
            task_id = file_item.data(0, Qt.UserRole)
            if task_id in self._file_info and task_id not in result:
                result.append(task_id)
        return result

    def _refresh_deadline_connection(self, show_message=False):
        """异步检测 deadlinecommand / 仓库，并刷新池、组下拉框。

        查询要访问网络仓库，必须放到后台线程，否则启动时主界面会卡住转圈。
        """
        if not hasattr(self, "_deadline_conn_label"):
            return False

        if not deadline_api.is_available():
            self._deadline_conn_label.setText("Deadline: 未找到 deadlinecommand")
            self._deadline_conn_label.setStyleSheet("color: #d9534f;")
            self._deadline_submit_btn.setEnabled(False)
            self._deadline_submit_all_btn.setEnabled(False)
            if show_message:
                QMessageBox.warning(
                    self, "Deadline 不可用",
                    "未找到 deadlinecommand。\n请确认已安装 Deadline 客户端，或设置 DEADLINE_PATH 环境变量。")
            return False

        worker = self._deadline_info_worker
        if worker is not None and worker.isRunning():
            # 已有检测在跑，等它结束后按最新填写的仓库再检测一次
            self._deadline_refresh_pending = True
            return False

        repository = self._deadline_repo_edit.text().strip()
        self._deadline_conn_label.setText("Deadline: 检测中...")
        self._deadline_conn_label.setStyleSheet("color: #888888;")
        self._deadline_submit_btn.setEnabled(False)
        self._deadline_submit_all_btn.setEnabled(False)

        worker = DeadlineInfoWorker(repository, self)
        worker.info_ready.connect(self._on_deadline_info_ready)
        worker.info_failed.connect(lambda error: self._on_deadline_info_failed(error, show_message))
        worker.finished.connect(self._on_deadline_info_worker_finished)
        worker.finished.connect(worker.deleteLater)
        self._deadline_info_worker = worker
        worker.start()
        return True

    def _on_deadline_info_worker_finished(self):
        self._deadline_info_worker = None
        if self._deadline_refresh_pending:
            self._deadline_refresh_pending = False
            QTimer.singleShot(0, lambda: self._refresh_deadline_connection(False))

    def _wait_deadline_workers(self, timeout_ms: int = 3000):
        """退出前等待 Deadline 检测/提交线程结束。"""
        for worker in (self._deadline_info_worker, self._deadline_submit_worker):
            if worker is not None and worker.isRunning():
                worker.wait(timeout_ms)

    def _on_deadline_info_ready(self, repository, pools, groups):
        if not hasattr(self, "_deadline_conn_label"):
            return
        self._deadline_valid_repo = repository
        self._deadline_repo_edit.blockSignals(True)
        self._deadline_repo_edit.setText(repository)
        self._deadline_repo_edit.blockSignals(False)
        self._fill_deadline_combo(self._deadline_pool_combo, pools)
        self._fill_deadline_combo(self._deadline_group_combo, groups)
        self._deadline_conn_label.setText("Deadline: %s" % repository)
        self._deadline_conn_label.setStyleSheet("color: #4caf50;")
        self._deadline_submit_btn.setEnabled(True)
        self._deadline_submit_all_btn.setEnabled(True)

    def _on_deadline_info_failed(self, error, show_message=False):
        if not hasattr(self, "_deadline_conn_label"):
            return
        self._deadline_valid_repo = None
        self._deadline_conn_label.setText("Deadline: 连接失败")
        self._deadline_conn_label.setStyleSheet("color: #d9534f;")
        self._deadline_submit_btn.setEnabled(False)
        self._deadline_submit_all_btn.setEnabled(False)
        if show_message:
            QMessageBox.warning(self, "Deadline 连接失败", error)

    @staticmethod
    def _fill_deadline_combo(combo: QComboBox, values):
        """刷新下拉框但保留用户当前填写的值"""
        current = combo.currentText().strip() or "none"
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(values)
        if combo.findText(current) < 0:
            combo.addItem(current)
        combo.setCurrentText(current)
        combo.blockSignals(False)

    def _on_deadline_submit(self, all_files=False):
        """把选中的文件按渲染层拆成 MayaBatch 作业提交到 Deadline"""
        if not deadline_api.is_available():
            QMessageBox.warning(
                self, "Deadline 不可用",
                "未找到 deadlinecommand。\n请确认已安装 Deadline 客户端，或设置 DEADLINE_PATH 环境变量。")
            return

        task_ids = list(self._file_info.keys()) if all_files else self._get_deadline_selected_files()
        if not task_ids:
            QMessageBox.warning(self, "没有文件", "请先在文件列表中选中要提交的文件。")
            return

        options = {
            'prefix': self._deadline_prefix_edit.text().strip(),
            'comment': self._deadline_comment_edit.text().strip(),
            'pool': self._deadline_pool_combo.currentText().strip() or 'none',
            'group': self._deadline_group_combo.currentText().strip() or 'none',
            'priority': self._deadline_priority_spin.value(),
            'chunk_size': self._deadline_chunk_spin.value(),
            'suspended': self._deadline_suspend_check.isChecked(),
            'skip_existing': self._deadline_skip_check.isChecked(),
            'pass_env': self._deadline_env_check.isChecked(),
            'machine_limit': int(self._config_manager.get("deadline_machine_limit", 0) or 0),
            'worker_list_mode': str(self._config_manager.get("deadline_worker_list_mode", "allow") or "allow"),
            'worker_list': self._normalize_worker_list(
                str(self._config_manager.get("deadline_worker_list", "") or "")),
            'output_filename': str(self._config_manager.get("deadline_output_filename", "") or "").strip(),
        }

        # 准备作业信息（场景文件扫描只做一次，不再弹等待光标）
        self._status_label.setText("正在准备 Deadline 作业...")
        try:
            jobs, problems = self._build_deadline_jobs(task_ids, options)
        finally:
            self._status_label.setText("提示：悬停在设置项上可查看详细说明")
        for message in problems:
            self._log(message, "WARNING")

        if not jobs:
            detail = "\n".join(problems[:10]) if problems else "没有可提交的渲染层"
            QMessageBox.warning(self, "无法提交", "没有生成任何 Deadline 作业：\n\n" + detail)
            return

        repository = self._deadline_repo_edit.text().strip()
        answer = QMessageBox.question(
            self, "提交到 Deadline",
            "将提交 %d 个作业到 Deadline。\n\n池: %s    组: %s    优先级: %d\n\n是否继续？" % (
                len(jobs), options['pool'], options['group'], options['priority']),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if answer != QMessageBox.Yes:
            return

        self._save_deadline_settings()
        self._deadline_submit_problems = len(problems)

        # 提交放到后台线程：主界面不卡、鼠标不转圈
        check_repository = bool(repository and repository != self._deadline_valid_repo)
        worker = DeadlineSubmitWorker(jobs, repository, check_repository, self)
        worker.job_submitted.connect(self._on_deadline_job_submitted)
        worker.job_failed.connect(self._on_deadline_job_failed)
        worker.repo_failed.connect(self._on_deadline_repo_failed)
        worker.all_done.connect(self._on_deadline_submit_done)
        worker.finished.connect(worker.deleteLater)
        self._deadline_submit_worker = worker
        self._deadline_submit_btn.setEnabled(False)
        self._deadline_submit_all_btn.setEnabled(False)
        self._status_label.setText("正在提交 %d 个作业到 Deadline..." % len(jobs))
        worker.start()

    def _on_deadline_job_submitted(self, job_name, job_ids):
        id_text = ", ".join(job_ids) if job_ids else "(未解析到 JobID)"
        self._log("Deadline 作业已提交: %s -> %s" % (job_name, id_text), "SUCCESS")

    def _on_deadline_job_failed(self, job_name, error):
        self._log("Deadline 提交失败: %s -> %s" % (job_name, error), "ERROR")

    def _on_deadline_repo_failed(self, error):
        self._deadline_submit_worker = None
        self._deadline_valid_repo = None
        self._deadline_conn_label.setText("Deadline: 连接失败")
        self._deadline_conn_label.setStyleSheet("color: #d9534f;")
        self._status_label.setText("提示：悬停在设置项上可查看详细说明")
        QMessageBox.warning(self, "Deadline 仓库不可用", error)

    def _on_deadline_submit_done(self, success_count, failed_count):
        self._deadline_submit_worker = None
        self._deadline_submit_btn.setEnabled(True)
        self._deadline_submit_all_btn.setEnabled(True)
        self._status_label.setText("提示：悬停在设置项上可查看详细说明")
        summary = "提交完成：成功 %d 个，失败 %d 个。" % (success_count, failed_count)
        if self._deadline_submit_problems:
            summary += "\n有 %d 条提示，详情见渲染日志。" % self._deadline_submit_problems
        self._deadline_submit_problems = 0
        if failed_count:
            QMessageBox.warning(self, "Deadline 提交", summary + "\n\n失败详情见渲染日志。")
        else:
            QMessageBox.information(self, "Deadline 提交", summary)

    @staticmethod
    def _is_layer_renderable(info, layer_name):
        """这一层是否会参与渲染。

        场景里关闭了 Renderable 的层默认跳过；但用户在选层对话框里明确勾选
        并添加后，以用户选择为准（记录在 layer_renderable_override 里）。
        """
        if (info.get('layer_renderable') or {}).get(layer_name, True):
            return True
        return layer_name in (info.get('layer_renderable_override') or [])

    @staticmethod
    def _sync_renderable_override(info, selected_layers):
        """把用户明确勾选的非可渲染层记入 override，之后照常参与渲染。"""
        flags = info.get('layer_renderable') or {}
        info['layer_renderable_override'] = [
            layer for layer in (selected_layers or []) if flags.get(layer) is False]

    def _renderable_layer_frames(self, info):
        """只保留开启了 Renderable 的层，和 Maya 官方批渲染行为一致。"""
        frames = info.get('layer_frames') or {}
        if not info.get('layer_renderable'):
            return frames
        return {name: data for name, data in frames.items()
                if self._is_layer_renderable(info, name)}

    def _remaining_layer_frames(self, info):
        """本次实际要渲染的层：跳过已打勾完成并记录过的层。"""
        frames = self._renderable_layer_frames(info)
        completed = set(info.get('completed_layers') or [])
        if not completed:
            return frames
        return {name: data for name, data in frames.items()
                if name not in completed}

    def _build_deadline_jobs(self, task_ids, options):
        """为每个文件的每个渲染层生成 jobInfo / pluginInfo。

        返回 (jobs, problems)；problems 是会跳过的文件及原因。
        """
        jobs = []
        problems = []
        global_maya_text = self._maya_combo.currentText() if hasattr(self, '_maya_combo') else ""
        multi_thread = self._multi_thread_check.isChecked() if hasattr(self, '_multi_thread_check') else False
        thread_count = self._thread_count_spin.value() if hasattr(self, '_thread_count_spin') else 0
        max_processors = thread_count if (multi_thread and thread_count > 1) else 0

        for task_id in task_ids:
            info = self._file_info.get(task_id)
            if not info:
                continue

            scene_file = info.get('file_path', '')
            file_name = os.path.basename(scene_file)
            if info.get('disabled'):
                problems.append("%s：文件已禁用，跳过" % file_name)
                continue
            if not scene_file or not os.path.isfile(scene_file):
                problems.append("%s：文件不存在，跳过" % file_name)
                continue

            layer_frames = info.get('layer_frames') or {}
            if not layer_frames:
                problems.append("%s：未解析帧范围，请先右键「解析文件」" % file_name)
                continue

            renderer = self._deadline_renderer_for_file(task_id, info)
            if not renderer:
                problems.append("%s：未设置渲染器，跳过" % file_name)
                continue

            preset_name = self._config_manager.get_file_preset(task_id)
            preset = self._config_manager.get_preset(preset_name) if preset_name else None
            preset = preset or {}

            version = maya_version_digits(str(preset.get('maya_version') or global_maya_text))
            if not version:
                problems.append("%s：未找到 Maya 版本，跳过" % file_name)
                continue

            project_path = info.get('project_path') or preset.get('project_path') or ""
            if not project_path and layer_frames:
                first_layer = next(iter(layer_frames.values()), {})
                project_path = first_layer.get('project_path') or ""
            project_path = str(project_path or "").strip()

            output_path = self._get_file_output_path(task_id) or ""
            output_path = str(output_path).strip()
            # 模板没解析干净时不要把占位符写进作业，留空让 Maya 用场景自己的输出设置
            if output_path and re.search(r"\{[^{}]*\}", output_path):
                problems.append(
                    "%s：输出路径还有未解析的占位符（%s），本次留空改用场景输出设置"
                    % (file_name, output_path))
                output_path = ""

            layer_mode = info.get('render_layer_mode') or self._config_manager.get_render_layer_mode()
            if layer_mode == 'legacy':
                legacy_layers = True
            elif layer_mode == 'renderSetup':
                legacy_layers = False
            else:
                # 解析设置可能是旧版本存下的空值，提交前按场景文件兜底判断
                detected = self._detect_legacy_render_layers_from_file(scene_file)
                if detected is None:
                    legacy_layers = version.isdigit() and int(version) < 2017
                else:
                    legacy_layers = detected

            env_vars = self._deadline_env_vars(task_id, info, renderer, version) if options['pass_env'] else []

            stem = os.path.splitext(file_name)[0]
            base_name = ("%s - %s" % (options['prefix'], stem)) if options['prefix'] else stem

            for layer_name, layer_info in layer_frames.items():
                # 官方行为：批渲染只渲染开启 Renderable 的层
                if not self._is_layer_renderable(info, layer_name):
                    problems.append("%s [%s]：场景中已关闭可渲染，跳过" % (file_name, layer_name or '场景'))
                    continue
                frames = deadline_api.build_frame_string(
                    layer_info.get('start_frame'),
                    layer_info.get('end_frame'),
                    layer_info.get('by_frame', 1))
                if not frames:
                    problems.append("%s [%s]：帧范围无效，跳过" % (file_name, layer_name or '场景'))
                    continue

                layer_name = layer_name or ""
                job_name = base_name + (" - " + layer_name if layer_name else "")

                # Deadline Monitor 的 Explore/View Output 依赖作业级输出路径/文件名
                output_dirs = [output_path] if output_path else []
                output_files = []
                output_name = str(options.get('output_filename', '') or '').strip()
                if output_path and output_name:
                    filename = (output_name.replace('{scene}', stem)
                                .replace('{layer}', layer_name))
                    output_files.append(os.path.join(output_path, filename))

                job_info = deadline_api.build_job_info(
                    name=job_name,
                    batch_name=base_name,
                    frames=frames,
                    pool=options['pool'],
                    group=options['group'],
                    priority=options['priority'],
                    chunk_size=options['chunk_size'],
                    suspended=options['suspended'],
                    comment=options.get('comment', ''),
                    env_vars=env_vars,
                    machine_limit=options.get('machine_limit', 0),
                    worker_list_mode=options.get('worker_list_mode', 'allow'),
                    worker_list=options.get('worker_list', ''),
                    output_dirs=output_dirs,
                    output_files=output_files)
                plugin_info = deadline_api.build_plugin_info(
                    scene_file=scene_file,
                    version=version,
                    project_path=project_path,
                    output_path=output_path,
                    renderer=renderer,
                    render_layer=layer_name,
                    using_render_layers=bool(layer_name),
                    legacy_layers=legacy_layers,
                    camera=info.get('camera') or "",
                    skip_existing=options['skip_existing'],
                    max_processors=max_processors)
                jobs.append({
                    'name': job_name,
                    'job_info': job_info,
                    'plugin_info': plugin_info,
                })

        return jobs, problems

    def _detect_legacy_render_layers_from_file(self, file_path: str):
        """扫描场景文件判断层系统：True=传统渲染层，False=Render Setup，None=读不到。

        解析结果可能是旧版本留下的空值，提交前按文件内容兜底判断一次。
        .ma 看 createNode renderSetup；.mb 直接找类型名 renderSetup。
        """
        if not file_path or not os.path.isfile(file_path):
            return None
        try:
            key = (os.path.normcase(os.path.abspath(file_path)), os.path.getmtime(file_path))
        except OSError:
            return None
        if key in self._render_layer_mode_cache:
            return self._render_layer_mode_cache[key]

        is_ma = file_path.lower().endswith('.ma')
        result = None
        try:
            with open(file_path, 'rb') as file:
                tail = b''
                while True:
                    chunk = file.read(1024 * 1024)
                    if not chunk:
                        result = True
                        break
                    data = tail + chunk
                    if is_ma:
                        found = re.search(rb'createNode\s+renderSetup\b', data) is not None
                    else:
                        found = b'renderSetup' in data
                    if found:
                        result = False
                        break
                    tail = data[-64:]
        except OSError:
            return None

        if result is not None:
            self._render_layer_mode_cache[key] = result
        return result

    def _deadline_renderer_for_file(self, task_id, info):
        """按 文件设置 > 文件预设 > 全局 的优先级取渲染器，并转换成 Deadline 名称"""
        renderer = info.get('renderer')
        if not renderer or renderer == 'file_parser':
            preset_name = self._config_manager.get_file_preset(task_id)
            preset = self._config_manager.get_preset(preset_name) if preset_name else None
            preset_renderer = (preset or {}).get('renderer')
            if preset_renderer and preset_renderer != 'file_parser':
                renderer = preset_renderer
        if (not renderer or renderer == 'file_parser') and hasattr(self, '_renderer_combo'):
            combo_renderer = self._renderer_combo.currentText()
            if combo_renderer and combo_renderer != 'file_parser':
                renderer = combo_renderer
        return deadline_api.RENDERER_TO_DEADLINE.get(renderer)

    def _deadline_env_vars(self, task_id, info, renderer="", maya_version=""):
        """把文件的环境变量和插件路径转成作业环境变量。

        不能只带预设里的 REDSHIFT_*/ARNOLD_*：Deadline 仓库没有 JobPreLoad.py 时，
        Worker 上没人把渲染器 bin 加进 PATH，Redshift/Arnold 插件会加载失败。
        这里按根目录自己推导 PATH 和 MAYA_* 路径，保证作业在任何 Worker 上都能起。
        """
        _preset_name, env_vars, plugins = self._get_effective_settings(task_id, info)
        names = {}
        values = {}

        def expand_job_value(raw):
            """展开 %VAR% 引用：Deadline 作业环境不会像 CMD 那样自动展开。"""
            text = "" if raw is None else str(raw)
            for _ in range(10):
                expanded = re.sub(
                    r"%([^%]+)%",
                    lambda m: values.get(m.group(1).upper(), m.group(0)),
                    text)
                if expanded == text:
                    break
                text = expanded
            return text

        for name, value in env_vars:
            key = str(name).upper()
            names.setdefault(key, str(name))
            values[key] = expand_job_value(value)

        # 渲染器必需的路径（PATH / MAYA_* / ARNOLD_*）。
        # 提交机不一定挂载了 Worker 上的盘符，所以这里不能按本机路径是否存在来裁剪。
        self._merge_renderer_env(values, renderer, maya_version, verify_paths=False)
        # 与本地渲染脚本保持一致：预设里同时存在 Redshift 和 Arnold 变量时，
        # 两套插件路径都合并进 MAYA_PLUG_IN_PATH / MAYA_SCRIPT_PATH / PATH 等基础变量。
        self._apply_dual_renderer_env(values, renderer, append_system_path=False)

        plugin_dirs = []
        module_dirs = []
        for plugin in plugins:
            lower = str(plugin).lower()
            if lower.endswith('.mod'):
                module_dir = os.path.dirname(plugin)
                if module_dir and module_dir not in module_dirs:
                    module_dirs.append(module_dir)
            elif lower.endswith('.mll') or os.path.isfile(plugin):
                plugin_dir = os.path.dirname(plugin)
                if plugin_dir and plugin_dir not in plugin_dirs:
                    plugin_dirs.append(plugin_dir)
            else:
                plugin_dirs.append(plugin)

        if plugin_dirs:
            values["MAYA_PLUG_IN_PATH"] = join_path_values(
                [";".join(plugin_dirs), values.get("MAYA_PLUG_IN_PATH", "")])
        if module_dirs:
            values["MAYA_MODULE_PATH"] = join_path_values(
                [";".join(module_dirs), values.get("MAYA_MODULE_PATH", "")])

        return [(names.get(key, key), value) for key, value in values.items() if value]

    @staticmethod
    def _merge_renderer_env(values, renderer, maya_version, verify_paths=True):
        """按渲染器根目录补齐 PATH 和 MAYA_*，与本地渲染脚本的环境保持一致。"""
        renderer = (renderer or "").lower()

        rs_root = values.get("REDSHIFT_COREDATAPATH", "").strip()
        if renderer == "redshift" and rs_root:
            real_root = resolve_redshift_root(rs_root, maya_version)
            plugin_ver, _exact = resolve_redshift_maya_version(real_root, maya_version)
            plugin_dir = os.path.join(real_root, "Plugins", "Maya")
            common_dir = os.path.join(plugin_dir, "Common")
            derived = {
                "REDSHIFT_COREDATAPATH": real_root,
                "REDSHIFT_PLUG_IN_PATH": os.path.join(plugin_dir, plugin_ver, "nt-x86-64"),
                "REDSHIFT_SCRIPT_PATH": os.path.join(common_dir, "scripts"),
                "REDSHIFT_XBMLANGPATH": os.path.join(common_dir, "icons"),
                "REDSHIFT_RENDER_DESC_PATH": os.path.join(common_dir, "rendererDesc"),
                "REDSHIFT_CUSTOM_TEMPLATE_PATH": os.path.join(common_dir, "scripts", "NETemplates"),
                "REDSHIFT_MAYAEXTENSIONSPATH": os.path.join(plugin_dir, plugin_ver, "nt-x86-64", "extensions"),
                "REDSHIFT_PROCEDURALSPATH": os.path.join(real_root, "Procedurals"),
            }
            for key, value in derived.items():
                if key == "REDSHIFT_COREDATAPATH":
                    values[key] = value
                elif verify_paths:
                    if os.path.exists(value):
                        values[key] = value
                elif not values.get(key):
                    values[key] = value

            plugin_path = values.get("REDSHIFT_PLUG_IN_PATH") or derived["REDSHIFT_PLUG_IN_PATH"]
            script_path = values.get("REDSHIFT_SCRIPT_PATH") or derived["REDSHIFT_SCRIPT_PATH"]
            icon_path = values.get("REDSHIFT_XBMLANGPATH") or derived["REDSHIFT_XBMLANGPATH"]
            desc_path = values.get("REDSHIFT_RENDER_DESC_PATH") or derived["REDSHIFT_RENDER_DESC_PATH"]
            template_path = values.get("REDSHIFT_CUSTOM_TEMPLATE_PATH") or derived["REDSHIFT_CUSTOM_TEMPLATE_PATH"]

            # Redshift 的 DLL 在 bin 下，必须进 PATH，否则插件加载时报找不到模块
            values["PATH"] = join_path_values([
                os.path.join(real_root, "bin"),
                values.get("PATH", ""),
                system_default_path(),
            ])
            values["MAYA_PLUG_IN_PATH"] = join_path_values([
                plugin_path, values.get("MAYA_PLUG_IN_PATH", "")])
            values["MAYA_SCRIPT_PATH"] = join_path_values([
                script_path, values.get("MAYA_SCRIPT_PATH", "")])
            values["PYTHONPATH"] = join_path_values([
                script_path, values.get("PYTHONPATH", "")])
            values["XBMLANGPATH"] = join_path_values([
                icon_path, values.get("XBMLANGPATH", "")])
            values["MAYA_RENDER_DESC_PATH"] = join_path_values([
                desc_path, values.get("MAYA_RENDER_DESC_PATH", "")])
            values["MAYA_CUSTOM_TEMPLATE_PATH"] = join_path_values([
                template_path, values.get("MAYA_CUSTOM_TEMPLATE_PATH", "")])
            return

        if renderer in ("arnold", "arnoldexport"):
            root = ""
            arnold_path = values.get("ARNOLD_PLUGIN_PATH", "")
            extensions = values.get("MTOA_EXTENSIONS_PATH", "")
            if arnold_path:
                root = os.path.dirname(arnold_path.split(os.pathsep)[0].strip())
            elif extensions:
                root = os.path.dirname(extensions.split(os.pathsep)[0].strip())
            if root and (not verify_paths or os.path.isdir(root)):
                values["PATH"] = join_path_values([
                    os.path.join(root, "bin"),
                    values.get("PATH", ""),
                    system_default_path(),
                ])
                values["MAYA_PLUG_IN_PATH"] = join_path_values([
                    os.path.join(root, "plug-ins"), values.get("MAYA_PLUG_IN_PATH", "")])
                values["MAYA_SCRIPT_PATH"] = join_path_values([
                    os.path.join(root, "scripts"), values.get("MAYA_SCRIPT_PATH", "")])
                values["PYTHONPATH"] = join_path_values([
                    os.path.join(root, "scripts"), values.get("PYTHONPATH", "")])
                values["XBMLANGPATH"] = join_path_values([
                    os.path.join(root, "icons"), values.get("XBMLANGPATH", "")])
                values["MAYA_RENDER_DESC_PATH"] = join_path_values([
                    root, values.get("MAYA_RENDER_DESC_PATH", "")])
                values["ARNOLD_PLUGIN_PATH"] = join_path_values([
                    os.path.join(root, "shaders"),
                    os.path.join(root, "procedurals"),
                    values.get("ARNOLD_PLUGIN_PATH", ""),
                ])
                values["MTOA_EXTENSIONS_PATH"] = join_path_values([
                    os.path.join(root, "extensions"),
                    values.get("MTOA_EXTENSIONS_PATH", ""),
                ])
            return

        # 其它渲染器：预设里自带 PATH 时补上系统标准目录，避免覆盖 Worker 环境
        if values.get("PATH"):
            values["PATH"] = join_path_values([values["PATH"], system_default_path()])

    def _toggle_settings_expand(self):
        """切换设置面板的展开/收起状态（与属性配置、更多设置互斥）"""
        if self._settings_expanded:
            self._settings_expanded = False
            self._settings_panel.setVisible(False)
            self._settings_content.setVisible(False)
            self._settings_expand_icon.setText("▶")
        else:
            self._settings_expanded = True
            self._properties_expanded = False
            self._more_expanded = False
            self._settings_panel.setVisible(True)
            self._settings_content.setVisible(True)
            self._properties_panel.setVisible(False)
            self._properties_content.setVisible(False)
            self._more_panel.setVisible(False)
            self._more_content.setVisible(False)
            self._deadline_expanded = False
            self._deadline_panel.setVisible(False)
            self._deadline_content.setVisible(False)
            self._settings_expand_icon.setText("▼")
            self._properties_expand_icon.setText("▶")
            self._more_expand_icon.setText("▶")
            self._deadline_expand_icon.setText("▶")
    
    def _on_gpu_accel_check_changed(self, state):
        """处理 GPU 加速勾选状态变化"""
        enabled = (state == Qt.Checked)
        self._gpu_device_edit.setEnabled(enabled)
    
    def _on_resolution_check_changed(self, state):
        """处理尺寸覆盖勾选状态变化"""
        enabled = (state == Qt.Checked)
        self._resolution_width_spin.setEnabled(enabled)
        self._resolution_height_spin.setEnabled(enabled)
    
    def _on_format_check_changed(self, state):
        """处理输出格式覆盖勾选状态变化"""
        enabled = (state == Qt.Checked)
        self._output_format_combo.setEnabled(enabled)
    
    def _on_name_check_changed(self, state):
        """处理名称格式覆盖勾选状态变化"""
        enabled = (state == Qt.Checked)
        self._name_format_combo.setEnabled(enabled)
    
    def _toggle_properties_expand(self):
        """切换属性配置面板的展开/收起状态（与渲染设置、更多设置互斥）"""
        if self._properties_expanded:
            self._properties_expanded = False
            self._properties_panel.setVisible(False)
            self._properties_content.setVisible(False)
            self._properties_expand_icon.setText("▶")
        else:
            self._properties_expanded = True
            self._settings_expanded = False
            self._more_expanded = False
            self._properties_panel.setVisible(True)
            self._properties_content.setVisible(True)
            self._settings_panel.setVisible(False)
            self._settings_content.setVisible(False)
            self._more_panel.setVisible(False)
            self._more_content.setVisible(False)
            self._deadline_expanded = False
            self._deadline_panel.setVisible(False)
            self._deadline_content.setVisible(False)
            self._properties_expand_icon.setText("▼")
            self._settings_expand_icon.setText("▶")
            self._more_expand_icon.setText("▶")
            self._deadline_expand_icon.setText("▶")
    
    def _toggle_more_expand(self):
        """切换更多设置面板的展开/收起状态（与渲染设置、属性配置互斥）"""
        if self._more_expanded:
            self._more_expanded = False
            self._more_panel.setVisible(False)
            self._more_content.setVisible(False)
            self._more_expand_icon.setText("▶")
        else:
            self._more_expanded = True
            self._settings_expanded = False
            self._properties_expanded = False
            self._more_panel.setVisible(True)
            self._more_content.setVisible(True)
            self._settings_panel.setVisible(False)
            self._settings_content.setVisible(False)
            self._properties_panel.setVisible(False)
            self._properties_content.setVisible(False)
            self._deadline_expanded = False
            self._deadline_panel.setVisible(False)
            self._deadline_content.setVisible(False)
            self._more_expand_icon.setText("▼")
            self._settings_expand_icon.setText("▶")
            self._properties_expand_icon.setText("▶")
            self._deadline_expand_icon.setText("▶")

    def _toggle_deadline_expand(self):
        """切换 Deadline 提交面板（与渲染设置、属性配置、更多设置互斥）"""
        if self._deadline_expanded:
            self._deadline_expanded = False
            self._deadline_panel.setVisible(False)
            self._deadline_content.setVisible(False)
            self._deadline_expand_icon.setText("▶")
        else:
            self._deadline_expanded = True
            self._settings_expanded = False
            self._properties_expanded = False
            self._more_expanded = False
            self._deadline_panel.setVisible(True)
            self._deadline_content.setVisible(True)
            self._settings_panel.setVisible(False)
            self._settings_content.setVisible(False)
            self._properties_panel.setVisible(False)
            self._properties_content.setVisible(False)
            self._more_panel.setVisible(False)
            self._more_content.setVisible(False)
            self._deadline_expand_icon.setText("▼")
            self._settings_expand_icon.setText("▶")
            self._properties_expand_icon.setText("▶")
            self._more_expand_icon.setText("▶")
            self._update_deadline_selection_label()
    
    def eventFilter(self, obj, event):
        """事件过滤器：处理设置面板标题栏的点击事件"""
        if event.type() == QEvent.MouseButtonRelease:
            if hasattr(self, '_settings_clickable_area') and obj == self._settings_clickable_area:
                self._toggle_settings_expand()
                return True
            if hasattr(self, '_properties_clickable_area') and obj == self._properties_clickable_area:
                self._toggle_properties_expand()
                return True
            if hasattr(self, '_more_clickable_area') and obj == self._more_clickable_area:
                self._toggle_more_expand()
                return True
            if hasattr(self, '_deadline_clickable_area') and obj == self._deadline_clickable_area:
                self._toggle_deadline_expand()
                return True
        return super().eventFilter(obj, event)

    def _create_control_group(self) -> QWidget:
        group = QWidget()
        layout = QVBoxLayout(group)

        progress_label = QLabel("渲染进度")
        progress_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(progress_label)

        info_layout = QHBoxLayout()
        self._current_file_label = QLabel("当前文件: 无")
        # 当前这一帧的渲染百分比（渲染器输出里读出来的，和整体帧数进度区分开）
        self._frame_progress_label = QLabel("当前帧: --")
        self._frame_progress_label.setToolTip(
            "Redshift 不提供帧内真实百分比：它每渲一帧会打印「第几帧/总帧数」，"
            "总进度据此按「层数 × 帧数」推进；当前帧进度用最近几帧的中位耗时估算，"
            "实际比预估慢时会继续缓慢逼近 99%，渲完时直接跳到 100%。估算值仅供参考"
        )
        self._frame_progress_label.setStyleSheet("color: #a0a0a0;")
        self._progress_label = QLabel("0%")
        info_layout.addWidget(self._current_file_label, 1)
        info_layout.addWidget(self._frame_progress_label)
        info_layout.addWidget(self._progress_label)
        layout.addLayout(info_layout)

        self._progress_bar = QProgressBar()
        self._progress_bar.setValue(0)
        layout.addWidget(self._progress_bar)

        button_layout = QHBoxLayout()
        self._start_btn = self._create_button("开始渲染", self._on_start_render)
        self._start_btn.setObjectName("startButton")
        self._pause_btn = self._create_button("暂停", self._on_pause_render)
        self._pause_btn.setObjectName("pauseButton")
        self._pause_btn.setEnabled(False)
        self._stop_btn = self._create_button("停止", self._on_stop_render)
        self._stop_btn.setObjectName("stopButton")
        self._stop_btn.setEnabled(False)
        self._full_speed_btn = self._create_button("全速渲染剩余帧", self._on_full_speed_render)
        self._full_speed_btn.setObjectName("fullSpeedButton")
        self._full_speed_btn.setEnabled(False)
        self._history_btn = self._create_button("任务历史", self._on_show_task_history)

        button_layout.addWidget(self._start_btn)
        button_layout.addWidget(self._pause_btn)
        button_layout.addWidget(self._stop_btn)
        button_layout.addWidget(self._full_speed_btn)
        button_layout.addWidget(self._history_btn)
        layout.addLayout(button_layout)

        return group

    def _create_button(self, text: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.clicked.connect(slot)
        return btn

    def _setup_connections(self):
        self.signals.log_updated.connect(self._append_log)
        self.signals.progress_updated.connect(self._update_progress)
        self.signals.frame_progress_updated.connect(self._update_frame_progress)
        self.signals.status_updated.connect(self._update_task_status)
        self.signals.task_completed.connect(self._on_task_completed)
        self.signals.layer_changed.connect(self._on_layer_changed)
        self.signals.layer_status_updated.connect(self._on_layer_status_changed)
        self.signals.dist_all_tasks_done.connect(self._on_dist_all_tasks_done)
        self.signals.dist_priority_completed.connect(self._on_dist_priority_completed)
        self.signals.dist_task_fully_completed.connect(self._on_dist_task_fully_completed)
        self.signals.dist_task_failed.connect(self._on_dist_task_failed)
        self.signals.dist_task_stopped.connect(self._on_dist_task_stopped)

        self._file_tree.item_double_clicked_custom.connect(self._on_item_double_clicked)
        self._file_tree.itemChanged.connect(self._on_layer_frame_changed)
        self._file_tree.itemDelegate().closeEditor.connect(self._on_editor_closed)
        self._file_tree.frame_column_double_clicked.connect(self._on_frame_column_double_clicked)
        self._file_tree.delete_requested.connect(self._on_delete_selected_files)
        self._renderer_combo.currentTextChanged.connect(self._on_renderer_changed)
        self._log_enabled_check.stateChanged.connect(self._on_log_enabled_changed)
        self._file_tree.itemExpanded.connect(self._on_item_expanded)
        self._file_tree.itemCollapsed.connect(self._on_item_collapsed)

    def dragEnterEvent(self, event):
        """处理拖入事件"""
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            for url in urls:
                file_path = url.toLocalFile()
                if FileParser.is_valid_file(file_path):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event):
        """处理放下事件"""
        for url in event.mimeData().urls():
            file_path = url.toLocalFile()
            if FileParser.is_valid_file(file_path):
                self._add_file_to_table(file_path)
        event.acceptProposedAction()

    def _scan_maya_versions(self):
        self._maya_versions = self._maya_scanner.scan_installed_versions()

        self._maya_combo.clear()
        if self._maya_versions:
            for maya in self._maya_versions:
                self._maya_combo.addItem(maya['display_name'], maya['render_exe'])
        else:
            self._maya_combo.addItem("未检测到 Maya", "")
            self._log("未检测到本地安装的 Maya，请手动添加路径", "WARNING")

    def _on_add_maya_version(self):
        """手动添加 Maya 版本"""
        render_exe, _ = QFileDialog.getOpenFileName(
            self,
            "选择 Render.exe",
            "",
            "Executable Files (Render.exe);;All Files (*.*)"
        )

        if not render_exe:
            return

        if not render_exe.endswith("Render.exe"):
            QMessageBox.warning(self, "错误", "请选择 Render.exe 文件")
            return

        if not os.path.exists(render_exe):
            QMessageBox.warning(self, "错误", "文件不存在")
            return

        # 提取 Maya 版本
        bin_dir = os.path.dirname(render_exe)
        maya_dir = os.path.dirname(bin_dir)
        dir_name = os.path.basename(maya_dir)

        import re
        match = re.search(r'Maya(\d{4})', dir_name)
        if match:
            version = match.group(1)
            display_name = f"Maya {version} (手动添加)"
        else:
            display_name = f"{dir_name} (手动添加)"

        # 检查是否已存在
        for i in range(self._maya_combo.count()):
            if self._maya_combo.itemData(i) == render_exe:
                QMessageBox.information(self, "提示", "该 Maya 版本已存在")
                return

        self._maya_combo.addItem(display_name, render_exe)
        self._maya_combo.setCurrentText(display_name)

        # 添加到扫描列表
        self._maya_versions.append({
            'version': dir_name,
            'display_name': display_name,
            'install_path': maya_dir,
            'render_exe': render_exe
        })

        self._log(f"已添加 Maya 版本: {display_name}", "SUCCESS")

    def _load_settings_from_config(self):
        """从配置文件加载设置"""
        # 加载环境变量
        self._custom_env_vars = self._config_manager.get_env_vars()
        
        # 加载插件配置
        self._custom_plugins = self._config_manager.get_plugins()
        
        # 加载输出路径
        output_path = self._config_manager.get_output_path()
        if output_path:
            self._output_edit.setText(output_path)
        
        # 加载输出路径模板
        output_template = self._config_manager.get_output_template()
        if output_template:
            self._output_template_edit.setText(output_template)
        
        # 加载输出路径模板启用状态
        template_enabled = self._config_manager.get_output_template_enabled()
        self._output_template_enabled_check.setChecked(template_enabled)
        
        # 加载超时设置
        timeout_enabled = self._config_manager.get_timeout_enabled()
        self._timeout_check.setChecked(timeout_enabled)
        timeout = self._config_manager.get_timeout()
        self._timeout_edit.setText(str(timeout))
        self._timeout_edit.setEnabled(timeout_enabled)
        
        # 加载关机超时设置
        shutdown_timeout_enabled = self._config_manager.get_shutdown_timeout_enabled()
        self._shutdown_timeout_check.setChecked(shutdown_timeout_enabled)
        shutdown_timeout = self._config_manager.get_shutdown_timeout()
        self._shutdown_timeout_edit.setText(str(shutdown_timeout))
        
        # 加载跳过已存在帧设置
        skip_existing = self._config_manager.get_skip_existing_frames()
        self._skip_existing_check.setChecked(skip_existing)
        
        # 加载跳过已存在帧兼容模式设置
        skip_compatible = self._config_manager.get_skip_compatible_mode()
        self._skip_compatible_check.setChecked(skip_compatible)
        
        # 加载跳过渲染器设置
        skip_renderer = self._config_manager.get_skip_renderer()
        
        # 加载日志文件记录设置
        log_enabled = self._config_manager.get_log_enabled()
        self._log_manager.set_file_logging_enabled(log_enabled)
        # 确保在最后设置 UI 状态，防止被其他代码覆盖
        self._log_enabled_check.setChecked(log_enabled)
        
        # 加载日志捕获设置
        capture_output = self._config_manager.get('capture_output', False)
        self._capture_output_check.setChecked(capture_output)
        self._arnold_progress_check.setChecked(
            self._config_manager.get('arnold_frame_progress', False))
        
        # 加载清除环境变量设置
        clean_env = self._config_manager.get('clean_env_render', True)
        self._clean_env_check.setChecked(clean_env)
        
        # 加载允许添加重复文件设置
        allow_duplicate = self._config_manager.get('allow_duplicate_files', False)
        self._allow_duplicate_check.setChecked(allow_duplicate)
        
        # 加载显示日志设置
        show_env_log = self._config_manager.get('show_env_log', False)
        self._show_env_log_check.setChecked(show_env_log)
        
        # 加载Maya版本设置
        maya_version = self._config_manager.get_maya_version()
        if maya_version:
            index = self._maya_combo.findText(maya_version)
            if index >= 0:
                self._maya_combo.setCurrentIndex(index)
        
        # 加载渲染器设置
        saved_renderer = self._config_manager.get_renderer()
        if saved_renderer:
            index = self._renderer_combo.findText(saved_renderer)
            if index >= 0:
                self._renderer_combo.setCurrentIndex(index)
        
        # 加载渲染器全局设置启动状态
        renderer_global_enabled = self._config_manager.get_renderer_global_enabled()
        self._renderer_global_check.setChecked(renderer_global_enabled)
        
        # 加载 mayapy 解析设置
        mayapy_parse = self._config_manager.get_mayapy_parse_enabled()
        self._mayapy_parse_check.setChecked(mayapy_parse)
        
        # 加载窗口设置：最小化/点关闭时是否收进托盘
        self._minimize_to_tray = self._config_manager.get('minimize_to_tray', False)
        self._close_to_tray = self._config_manager.get('close_to_tray', False)
        # 启动实例限制，只在下次启动时生效
        self._single_instance = self._config_manager.get('single_instance', True)
        
        # 临时禁用文件解析，避免覆盖加载的设置
        parse_enabled = self._parse_file_check.isChecked()
        self._parse_file_check.setChecked(False)
        
        # 先加载文件列表中的设置，再添加文件
        file_list = self._file_list_manager.get_file_list()
        
        # 第一步：先加载所有文件的设置（使用 task_id 作为 key）
        temp_settings = {}
        for entry in file_list:
            file_path = entry.get('file_path', '')
            task_id = entry.get('id', '')
            if task_id and os.path.exists(file_path):
                settings = self._file_list_manager.get_all_file_settings(task_id)
                if settings:
                    # 早期版本 mayapy 存下的是浮点帧号（101.0），读回来时收敛成整数，
                    # 否则界面显示 101.0、渲染命令也会拼成 -s 101.0
                    temp_settings[task_id] = normalize_frame_numbers(settings)
        
        # 第二步：添加文件到表格，并应用预加载的设置
        for entry in file_list:
            file_path = entry.get('file_path', '')
            task_id = entry.get('id', '')
            
            if not task_id:
                # 如果没有 task_id，生成一个新的
                task_id = self._generate_unique_task_id(os.path.basename(file_path))
            
            if os.path.exists(file_path) and FileParser.is_valid_file(file_path):
                file_name = os.path.basename(file_path)
                
                # 检查文件是否已存在
                exists = False
                for existing_id, info in self._file_info.items():
                    if info['file_path'] == file_path and existing_id == task_id:
                        exists = True
                        break
                
                if exists:
                    continue
                
                # 应用预加载的设置
                saved_settings = temp_settings.get(task_id, {})
                
                self._file_info[task_id] = {
                    'file_path': file_path,
                    'layers': filter_renderable_layers(
                        [l for l in saved_settings.get('layers', [])
                         if l == 'defaultRenderLayer' or not is_master_render_layer(l)],
                        saved_settings.get('layer_renderable', {}),
                        saved_settings.get('layer_renderable_override', [])),
                    'layer_frames': {k: v for k, v in saved_settings.get('layer_frames', {}).items()
                                     if k == 'defaultRenderLayer' or not is_master_render_layer(k)},
                    'layer_renderable': saved_settings.get('layer_renderable', {}),
                    'layer_renderable_override': saved_settings.get('layer_renderable_override', []),
                    'resolution': '',
                    'camera': saved_settings.get('camera', ''),
                    'cameras': saved_settings.get('cameras', []),
                    'renderer': saved_settings.get('renderer', None),
                    'status': RenderStatus.PENDING,
                    'disabled': False,
                    'skip_existing_frames': None,
                    'skip_compatible_mode': None,
                    'skip_renderer': None,
                    'fps': saved_settings.get('fps', ''),
                    'render_layer_mode': saved_settings.get('render_layer_mode', ''),
                    'frame_split_enabled': bool(saved_settings.get('frame_split_enabled', False)),
                    'frame_split_size': max(1, int(saved_settings.get('frame_split_size', 1) or 1)),
                    'completed_layers': list(saved_settings.get('completed_layers') or [])
                }
                
                self._add_file_row(task_id, file_name)
        
        # 恢复解析设置
        self._parse_file_check.setChecked(parse_enabled)
        
        # 勾选了解析文件时，已有缓存的文件直接用缓存；
        # 没有缓存的保持未解析状态，等用户右键「解析文件」手动触发，
        # 不在加载列表时自动启动 Maya 解析（启动 Maya 很慢，何时解析交给用户）
        
        # 加载文件禁用状态（使用 task_id）
        for task_id, info in self._file_info.items():
            is_disabled = self._file_list_manager.is_file_disabled(task_id)
            info['disabled'] = is_disabled
            if is_disabled:
                info['status'] = RenderStatus.SKIPPED
                for i in range(self._file_tree.topLevelItemCount()):
                    file_item = self._file_tree.topLevelItem(i)
                    item_task_id = file_item.data(0, Qt.UserRole)
                    if item_task_id == task_id:
                        self._file_tree.blockSignals(True)
                        file_item.setForeground(0, QColor(150, 150, 150))
                        file_item.setForeground(1, QColor(150, 150, 150))
                        for j in range(2, 10):
                            file_item.setForeground(j, QColor(150, 150, 150))
                        self._file_tree.blockSignals(False)
                        break

        # 恢复优先帧完成状态（使用 task_id）
        has_priority_completed = False
        for task_id, info in self._file_info.items():
            priority_status = self._file_list_manager.get_priority_frames_completed(task_id)
            if priority_status.get('completed', False):
                remaining = priority_status.get('remaining_frames', [])
                info['status'] = RenderStatus.PRIORITY_COMPLETED
                info['remaining_frames'] = remaining
                # 更新UI显示
                for i in range(self._file_tree.topLevelItemCount()):
                    file_item = self._file_tree.topLevelItem(i)
                    item_task_id = file_item.data(0, Qt.UserRole)
                    if item_task_id == task_id:
                        file_item.setText(0, RenderStatus.PRIORITY_COMPLETED)
                        file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PRIORITY_COMPLETED))
                        break
                has_priority_completed = True

        # 如果有优先帧完成状态，启用全速渲染按钮
        if has_priority_completed:
            self._full_speed_btn.setEnabled(True)
        
        # 加载文件自定义设置和预设（使用 task_id）
        for task_id, info in self._file_info.items():
            settings = self._file_list_manager.get_all_file_settings(task_id)
            if settings:
                if 'custom_output_path' in settings:
                    info['use_custom_output'] = True
                    info['custom_output_path'] = settings['custom_output_path']
                if 'skip_existing_frames' in settings:
                    info['skip_existing_frames'] = settings['skip_existing_frames']
                if 'skip_renderer' in settings:
                    info['skip_renderer'] = settings['skip_renderer']
                if 'skip_compatible_mode' in settings:
                    info['skip_compatible_mode'] = settings['skip_compatible_mode']
                if 'project_path' in settings:
                    info['project_path'] = settings['project_path']
                if 'layers' in settings and settings['layers']:
                    info['layers'] = settings['layers']
                if 'layer_frames' in settings and settings['layer_frames']:
                    info['layer_frames'] = settings['layer_frames']
                if 'layer_renderable' in settings and settings['layer_renderable']:
                    info['layer_renderable'] = settings['layer_renderable']
                if 'layer_renderable_override' in settings:
                    info['layer_renderable_override'] = settings['layer_renderable_override'] or []
                # 旧缓存里可能还留着关闭了可渲染的层，这里再过滤一次
                info['layers'] = filter_renderable_layers(
                    info.get('layers'), info.get('layer_renderable'),
                    info.get('layer_renderable_override'))
                # 加载摄像机
                if 'camera' in settings:
                    info['camera'] = settings['camera']
                # 加载摄像机列表
                if 'cameras' in settings:
                    info['cameras'] = settings['cameras']
                # 加载渲染器
                if 'renderer' in settings:
                    if settings['renderer'] == '':
                        info['renderer'] = None
                    else:
                        info['renderer'] = settings['renderer']
                # 加载自定义环境变量
                if 'custom_env_vars' in settings:
                    info['use_custom_env_vars'] = True
                    info['custom_env_vars'] = settings['custom_env_vars']
                # 加载自定义插件
                if 'custom_plugins' in settings:
                    info['use_custom_plugins'] = True
                    info['custom_plugins'] = settings['custom_plugins']
                # 加载自定义输出路径模板
                if 'custom_output_template' in settings:
                    info['use_custom_template'] = True
                    info['custom_output_template'] = settings['custom_output_template']
                    info['custom_template_enabled'] = settings.get('custom_template_enabled', False)
            
            # 应用预设中的设置（如果有预设且用户没有单独设置）
            file_preset_name = self._config_manager.get_file_preset(task_id)
            if file_preset_name:
                file_preset = self._config_manager.get_preset(file_preset_name)
                if file_preset:
                    # 只在用户没有单独设置时应用预设
                    if not settings or 'renderer' not in settings or not settings['renderer']:
                        if file_preset.get('renderer') and file_preset['renderer'] != 'file_parser':
                            info['renderer'] = file_preset['renderer']
                    if not settings or 'skip_existing_frames' not in settings:
                        if 'skip_existing_frames' in file_preset:
                            info['skip_existing_frames'] = file_preset['skip_existing_frames']
                    if not settings or 'skip_renderer' not in settings:
                        if 'skip_renderer' in file_preset:
                            info['skip_renderer'] = file_preset['skip_renderer']
        
        # 更新所有列显示 - 使用 _update_file_row 函数来完整更新（包括子项）
        # 必须阻塞信号，否则 itemChanged 会触发 _on_layer_frame_changed，
        # 把显示文本（如"优先:1,5"）解析为 None，覆盖正确的帧数据
        self._file_tree.blockSignals(True)
        for task_id, info in self._file_info.items():
            # 从 _file_info 中提取文件名（最后一个反斜杠或斜杠之后的部分）
            file_name = info['file_path']
            if '\\' in file_name:
                file_name = file_name.split('\\')[-1]
            elif '/' in file_name:
                file_name = file_name.split('/')[-1]
            # 调用 _update_file_row 来完整更新（包括子项）
            self._update_file_row(task_id, file_name)
        self._file_tree.blockSignals(False)
        
        # 加载渲染历史记录并恢复状态
        for task_id, info in self._file_info.items():
            render_status = self._file_list_manager.get_render_status(task_id)
            if render_status and 'status' in render_status:
                status = render_status['status']
                if status in ['完成', '失败', '已停止', '暂停']:
                    info['status'] = status
                    # 更新树形列表中的状态显示
                    for i in range(self._file_tree.topLevelItemCount()):
                        file_item = self._file_tree.topLevelItem(i)
                        item_task_id = file_item.data(0, Qt.UserRole)
                        if item_task_id == task_id:
                            file_item.setText(0, status)
                            file_item.setForeground(0, UIHelper.get_status_color(status))
                            break
                    # 上次整体渲染完成的，各层也补上完成标记
                    if status == RenderStatus.COMPLETED:
                        self._mark_all_layers_completed(task_id)
                    self._task_history_manager.add_history(task_id, render_status['status'], 
                                                          render_status.get('timestamp', ''), 
                                                          render_status.get('message', ''),
                                                          self._get_file_output_path(task_id),
                                                          self._file_info.get(task_id, {}).get('file_path', ''),
                                                          render_status.get('render_duration', ''))
                    self._completed_tasks.append(task_id) if status == '完成' else None
        
        # 对没有预设的文件应用默认预设（单独设置的优先级高于项目预设）
        # 检查无预设标记，如果文件被明确清除过预设，则不应用默认预设
        try:
            default_preset = self._config_manager.get_default_preset()
            if default_preset:
                preset_data = self._config_manager.get_preset(default_preset)
                if preset_data:
                    for task_id, info in self._file_info.items():
                        # 检查是否有无预设标记（使用 task_id）
                        file_settings = self._file_list_manager.get_all_file_settings(task_id)
                        if file_settings.get('_no_preset', False):
                            continue
                        existing_preset = self._config_manager.get_file_preset(task_id)
                        if not existing_preset:
                            has_individual_settings = (
                                info.get('layers') or
                                info.get('layer_frames') or
                                info.get('camera') or
                                info.get('renderer')
                            )
                            if not has_individual_settings:
                                if preset_data.get('renderer') and preset_data['renderer'] != 'file_parser':
                                    info['renderer'] = preset_data['renderer']
                                if preset_data.get('project_path'):
                                    info['project_path'] = preset_data['project_path']
                                self._config_manager.set_file_preset(task_id, default_preset)
                                self._update_file_row(task_id, task_id)
        except Exception as e:
            self._log(f"加载默认预设时出错: {e}", "WARNING")
        
        # 加载属性配置面板设置
        try:
            self._multi_thread_check.setChecked(self._config_manager.get('prop_multi_thread', False))
            self._thread_count_spin.setValue(self._config_manager.get('prop_thread_count', 4))
            self._gpu_accel_check.setChecked(self._config_manager.get('prop_gpu_accel', False))
            self._gpu_device_edit.setText(self._config_manager.get('prop_gpu_device', ''))
            self._gpu_device_edit.setEnabled(self._gpu_accel_check.isChecked())
            self._override_resolution_check.setChecked(self._config_manager.get('prop_override_resolution', False))
            self._resolution_width_spin.setValue(self._config_manager.get('prop_res_width', 1920))
            self._resolution_width_spin.setEnabled(self._override_resolution_check.isChecked())
            self._resolution_height_spin.setValue(self._config_manager.get('prop_res_height', 1080))
            self._resolution_height_spin.setEnabled(self._override_resolution_check.isChecked())
            self._override_format_check.setChecked(self._config_manager.get('prop_override_format', False))
            self._output_format_combo.setCurrentText(self._config_manager.get('prop_output_format', 'exr'))
            self._output_format_combo.setEnabled(self._override_format_check.isChecked())
            self._override_name_check.setChecked(self._config_manager.get('prop_override_name', False))
            self._name_format_combo.setCurrentText(self._config_manager.get('prop_name_format', 'name.#.ext'))
            # 并行渲染设置
            self._parallel_render_check.setChecked(self._config_manager.get('parallel_render', False))
            self._parallel_count_spin.setValue(self._config_manager.get('parallel_count', 2))
            self._parallel_count_spin.setEnabled(self._parallel_render_check.isChecked())
            self._persistent_layer_render_check.setChecked(self._config_manager.get('persistent_layer_render', False))
            if hasattr(self, '_persistent_process_check'):
                self._persistent_process_check.setChecked(
                    self._config_manager.get('persistent_process_render', False)
                )
            # 覆盖帧率
            self._fps_override_check.setChecked(self._config_manager.get('prop_fps_override', False))
            _fps_unit = self._config_manager.get('prop_fps_value', 'film')
            _fps_index = self._fps_override_combo.findData(_fps_unit)
            if _fps_index >= 0:
                self._fps_override_combo.setCurrentIndex(_fps_index)
            self._fps_override_combo.setEnabled(self._fps_override_check.isChecked())
            self._name_format_combo.setEnabled(self._override_name_check.isChecked())
        except Exception:
            pass
        
        self._log("配置已加载", "INFO")
        
        # 如果分布式渲染已启用，自动启动服务
        if self._config_manager.get_dist_render_enabled():
            self._start_dist_render_service()

    def _save_settings_to_config(self):
        """保存设置到配置文件"""
        # 加载设置的过程本身会触发控件信号（例如 setChecked 引发的 stateChanged），
        # 此时后面的项还没读到，一旦回写就会把它们按默认值覆盖掉，所以直接不放行
        if self._initializing:
            return
        
        # 保存环境变量
        self._config_manager.set_env_vars(self._custom_env_vars)
        
        # 保存插件配置
        self._config_manager.set_plugins(self._custom_plugins)
        
        # 保存输出路径
        self._config_manager.set_output_path(self._output_edit.text())
        
        # 保存输出路径模板
        self._config_manager.set_output_template(self._output_template_edit.text())
        
        # 保存输出路径模板启用状态
        self._config_manager.set_output_template_enabled(self._output_template_enabled_check.isChecked())
        
        # 保存超时设置
        self._config_manager.set_timeout_enabled(self._timeout_check.isChecked())
        try:
            self._config_manager.set_timeout(int(self._timeout_edit.text()))
        except ValueError:
            pass
        
        # 保存关机超时设置
        self._config_manager.set_shutdown_timeout_enabled(self._shutdown_timeout_check.isChecked())
        try:
            self._config_manager.set_shutdown_timeout(int(self._shutdown_timeout_edit.text()))
        except ValueError:
            pass
        
        # 保存跳过已存在帧设置
        self._config_manager.set_skip_existing_frames(self._skip_existing_check.isChecked())
        
        # 保存跳过已存在帧兼容模式设置
        self._config_manager.set_skip_compatible_mode(self._skip_compatible_check.isChecked())
        
        # 保存跳过渲染器设置
        skip_renderer = None
        for task_id, info in self._file_info.items():
            if info.get('skip_renderer'):
                skip_renderer = info['skip_renderer']
                break
        if skip_renderer:
            self._config_manager.set_skip_renderer(skip_renderer)
        
        # 保存日志文件记录设置
        self._config_manager.set_log_enabled(self._log_enabled_check.isChecked())
        
        # 保存日志捕获设置
        self._config_manager.set('capture_output', self._capture_output_check.isChecked())
        self._config_manager.set('arnold_frame_progress', self._arnold_progress_check.isChecked())
        
        # 保存清除环境变量设置
        self._config_manager.set('clean_env_render', self._clean_env_check.isChecked())
        
        # 保存允许添加重复文件设置
        self._config_manager.set('allow_duplicate_files', self._allow_duplicate_check.isChecked())
        
        # 保存显示日志设置
        self._config_manager.set('show_env_log', self._show_env_log_check.isChecked())
        
        # 保存Maya版本设置
        self._config_manager.set_maya_version(self._maya_combo.currentText())
        
        # 保存渲染器设置
        self._config_manager.set_renderer(self._renderer_combo.currentText())
        
        # 保存渲染器全局设置启动状态
        self._config_manager.set_renderer_global_enabled(self._renderer_global_check.isChecked())
        
        # 保存 mayapy 解析设置
        self._config_manager.set_mayapy_parse_enabled(self._mayapy_parse_check.isChecked())
        
        # 保存窗口设置：最小化/点关闭时是否收进托盘
        self._config_manager.set('minimize_to_tray', self._minimize_to_tray)
        self._config_manager.set('close_to_tray', self._close_to_tray)
        self._config_manager.set('single_instance', self._single_instance)
        
        # 保存文件列表到独立JSON（包含 task_id）
        file_list = [{'id': task_id, 'file_path': info['file_path']} for task_id, info in self._file_info.items()]
        self._file_list_manager.set_file_list(file_list)
        
        # 保存每个文件的详细设置（使用 task_id），空值不写入，避免刷新/重启后恢复未勾选的解析信息
        for task_id, info in self._file_info.items():
            optional_settings = {
                'layers': info.get('layers'),
                'layer_frames': info.get('layer_frames'),
                'layer_renderable': info.get('layer_renderable'),
                'layer_renderable_override': info.get('layer_renderable_override'),
                'camera': info.get('camera'),
                'cameras': info.get('cameras'),
                'renderer': info.get('renderer'),
                'skip_existing_frames': info.get('skip_existing_frames'),
                'skip_renderer': info.get('skip_renderer'),
                'skip_compatible_mode': info.get('skip_compatible_mode'),
                'fps': info.get('fps'),
                'render_layer_mode': info.get('render_layer_mode'),
                'project_path': info.get('project_path'),
                'priority': info.get('priority', 0),
            }
            for key, value in optional_settings.items():
                if value not in (None, '', [], {}):
                    self._file_list_manager.set_file_setting(task_id, key, value)
                else:
                    self._file_list_manager.clear_file_setting(task_id, key)
        
        # 保存属性配置面板设置
        try:
            self._config_manager.set('prop_multi_thread', self._multi_thread_check.isChecked())
            self._config_manager.set('prop_thread_count', self._thread_count_spin.value())
            self._config_manager.set('prop_gpu_accel', self._gpu_accel_check.isChecked())
            self._config_manager.set('prop_gpu_device', self._gpu_device_edit.text())
            self._config_manager.set('prop_override_resolution', self._override_resolution_check.isChecked())
            self._config_manager.set('prop_res_width', self._resolution_width_spin.value())
            self._config_manager.set('prop_res_height', self._resolution_height_spin.value())
            self._config_manager.set('prop_override_format', self._override_format_check.isChecked())
            self._config_manager.set('prop_output_format', self._output_format_combo.currentText())
            self._config_manager.set('prop_override_name', self._override_name_check.isChecked())
            self._config_manager.set('prop_name_format', self._name_format_combo.currentText())
            # 并行渲染设置
            self._config_manager.set('parallel_render', self._parallel_render_check.isChecked())
            self._config_manager.set('parallel_count', self._parallel_count_spin.value())
            self._config_manager.set('persistent_layer_render', self._persistent_layer_render_check.isChecked())
            if hasattr(self, '_persistent_process_check'):
                self._config_manager.set(
                    'persistent_process_render',
                    self._persistent_process_check.isChecked()
                )
            # 覆盖帧率
            self._config_manager.set('prop_fps_override', self._fps_override_check.isChecked())
            self._config_manager.set('prop_fps_value', self._fps_override_combo.currentData())
        except Exception:
            pass
        
        # 保存文件列表到独立JSON
        self._file_list_manager.save()
        if self._config_manager.save_config():
            self._log("配置已保存", "SUCCESS")

    def _on_log_enabled_changed(self, state):
        """处理日志文件记录开关变化"""
        enabled = state == 2  # Qt.Checked
        self._log_manager.set_file_logging_enabled(enabled)
        self._config_manager.set_log_enabled(enabled)
        self._config_manager.save_config()
        if enabled:
            self._log("已启用日志文件记录", "INFO")
        else:
            self._log("已关闭日志文件记录", "INFO")

    def _on_item_expanded(self, item):
        """处理节点展开事件，保存展开状态（使用 task_id）"""
        task_id = item.data(0, Qt.UserRole)
        if task_id and task_id in self._file_info:
            self._file_list_manager.set_file_setting(task_id, 'expanded', True)

    def _on_item_collapsed(self, item):
        """处理节点收起事件，保存收起状态（使用 task_id）"""
        task_id = item.data(0, Qt.UserRole)
        if task_id and task_id in self._file_info:
            self._file_list_manager.set_file_setting(task_id, 'expanded', False)

    def _show_preset_help(self):
        """显示完整使用说明"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton, QTextEdit
        from PyQt5.QtCore import Qt
        
        dialog = QDialog(self)
        dialog.setWindowTitle("使用说明")
        dialog.setWindowFlags(dialog.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        dialog.resize(550, 550)
        dialog.setStyleSheet("""
            QDialog { background-color: #1e1e1e; }
            QLabel { color: #e0e0e0; font-size: 14px; font-weight: bold; }
            QTextEdit { color: #d0d0d0; font-size: 13px; background-color: #2a2a2a; border: none; }
        """)
        
        layout = QVBoxLayout(dialog)
        
        title = QLabel("Maya Batch Render 使用说明")
        layout.addWidget(title)
        
        help_text = QTextEdit()
        help_text.setReadOnly(True)
        help_text.setHtml("""
        <h3 style="color: #4fc3f7;">一、项目预设快速应用</h3>
        <p>文件列表上方有一排预设操作按钮：</p>
        <p>1. 在文件列表中选择要设置的文件（可按住 Ctrl 多选）</p>
        <p>2. 从「项目预设」下拉框选择要应用的预设</p>
        <p>3. 点击「应用到选中文件」或「应用到全部」</p>
        <p>4. 应用后文件名会显示预设名称，如: test.ma [Arnold 2024]</p>
        
        <h3 style="color: #4fc3f7;">二、默认预设</h3>
        <p>在「默认预设」下拉框中选择一个预设，新添加的文件将自动应用该预设。</p>
        <p>• 设置默认预设后，拖入或添加新文件时会自动应用预设中的渲染器、输出路径等设置</p>
        <p>• 可以随时切换默认预设，不影响已添加的文件</p>
        
        <h3 style="color: #4fc3f7;">三、配置按钮</h3>
        <p>• 项目预设管理: 打开预设管理窗口，创建/编辑/删除预设</p>
        <p>• 环境变量配置: 设置自定义环境变量</p>
        <p>• 插件加载配置: 配置预加载的插件和模块</p>
        <p>• ? 帮助按钮: 位于渲染日志栏右上角，查看本使用说明</p>
        
        <h3 style="color: #4fc3f7;">四、属性配置面板</h3>
        <p>右侧面板提供渲染属性配置，勾选后生效：</p>
        <p>• <b>启用多线程渲染</b>：控制 CPU 线程数，各渲染器参数不同：</p>
        <p style="margin-left: 16px;">  - Maya 软件 (-n)、V-Ray (-threads)、Arnold (-ai:threads)</p>
        <p style="margin-left: 16px;">  - Redshift 走 GPU，无需设置线程数</p>
        <p style="margin-left: 16px;">  - 建议：总线程数减 2 留给系统（如 24 线程设 22），Arnold 可全开</p>
        <p>• <b>启用 GPU 加速</b>：配合 GPU 设备索引使用（Redshift 用 -gpu 参数）</p>
        <p>• <b>启用并行渲染</b>：允许同时渲染多个文件，提升总体渲染效率</p>
        <p style="margin-left: 16px;">  - 任务数: 最大并行任务数（2-16）</p>
        <p style="margin-left: 16px;">  - 注意：需确保硬件资源充足（CPU/GPU/内存）</p>
        <p>• <b>输出设置</b>：渲染尺寸（-x/-y）、输出格式（-of）、名称格式（-fnc）</p>
        <p>• 所有属性配置勾选状态和值会保存到配置文件，重启后自动恢复</p>
        
        <h3 style="color: #4fc3f7;">五、文件添加</h3>
        <p>• 点击「添加文件」按钮选择 .ma/.mb 文件</p>
        <p>• 拖放文件到窗口任意位置</p>
        <p>• 拖拽文件列表中的文件可调整渲染顺序</p>
        
        <h3 style="color: #4fc3f7;">六、渲染设置</h3>
        <p>• Maya 版本: 选择已安装的 Maya 版本</p>
        <p>• 渲染器: file_parser(自动解析)/Arnold/V-Ray/Redshift/Octane 等</p>
        <p>• 超时设置: 单任务超时、完成后关机电脑</p>
        <p>• 输出路径: 设置全局输出目录</p>
        <p>• 输出路径模板: 启用后可使用 {dir}/{parent}/{name} 等变量</p>
        
        <h3 style="color: #4fc3f7;">七、帧范围设置</h3>
        <p>双击文件列表中的帧数列，弹出帧范围设置对话框：</p>
        <p>• 起始帧/结束帧/步长: 设置普通帧范围</p>
        <p>• 间断帧: 支持空格分隔（1 5 10）或范围格式（1-10,35-40,50-101），仅 Arnold 支持</p>
        <p>• 优先帧: 设置优先渲染的帧，先渲染优先帧再渲染剩余帧</p>
        <p>• 项目路径: 设置 Maya 项目路径（-proj 参数），用于指定贴图、缓存等资源路径</p>
        
        <h3 style="color: #4fc3f7;">八、高级选项</h3>
        <p>• 跳过已存在的帧: 断点续渲功能</p>
        <p>• 兼容模式: 勾选后使用 MEL 脚本方式跳过已存在帧（兼容旧版 Maya）</p>
        <p>• 全速渲染剩余帧: 优先帧完成后批量渲染剩余帧，选中文件时仅渲染选中任务</p>
        <p>• <b>解析文件</b>: 自动获取渲染层、帧范围等信息</p>
        <p>• <b>mayapy 解析</b>: 使用 mayapy 解析所有文件，适合 .ma 直接解析不准确时使用</p>
        <p>• <b>实时捕获渲染日志</b>: 总闸，关闭后不读取渲染进程输出，可提升速度</p>
        <p>• <b>显示日志</b>: 控制 DEBUG 级别、环境变量加载等调试信息是否显示</p>
        <p>• 清除环境变量渲染: 避免 Maya 2024 及以下 Qt 冲突</p>
        
        <h3 style="color: #4fc3f7;">九、右键菜单</h3>
        <p>• 打开输出目录/输出路径: 快速查看渲染输出位置</p>
        <p>• 设置渲染器: 为选中文件设置渲染器</p>
        <p>• 设置预设: 为文件指定预设配置</p>
        <p>• 移除文件: 从列表中删除选中文件</p>
        <p>• 暂停任务: 暂停正在渲染的任务（仅渲染中任务可用）</p>
        <p>• 禁用任务: 跳过该任务，标记为已跳过状态</p>
        <p>• 跳过已存在的帧: 配置断点续渲功能</p>

        <h3 style="color: #4fc3f7;">十、配置文件</h3>
        <p>所有 JSON 配置文件存储在 <code>config/</code> 子目录中：</p>
        <p>• config/config.json - 主配置（预设、环境变量、属性面板设置等）</p>
        <p>• config/file_list.json - 文件列表及各文件独立设置</p>
        <p>• config/task_history.json - 任务渲染历史记录</p>
        <p>• render.log - 渲染日志（根目录）</p>
        <h3 style="color: #4fc3f7;">十一、联系作者</h3>
        <p>• Author: ShaoLF | Email: 2957666320@qq.com</p>
        """)
        layout.addWidget(help_text)
        
        ok_btn = QPushButton("知道了")
        ok_btn.clicked.connect(dialog.accept)
        layout.addWidget(ok_btn)
        
        dialog.exec_()
        
        # 刷新主界面的预设下拉框
        self._refresh_quick_preset_combo()
        self._refresh_default_preset_combo()

    def _on_renderer_changed(self, renderer_name):
        """处理渲染器切换事件"""
        if not self._renderer_global_check.isChecked():
            return
        
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            task_id = file_item.data(0, Qt.UserRole)
            
            if task_id in self._file_info:
                info = self._file_info[task_id]
                info['renderer'] = renderer_name
                file_item.setText(8, renderer_name)
                # 同步保存到 file_list.json
                self._file_list_manager.set_file_setting(task_id, 'renderer', renderer_name)
        self._file_list_manager.save()

    def _update_files_with_preset(self, old_preset_name: str, new_preset_name: str, preset_data: dict):
        """更新所有应用预设的文件的相关设置（使用 task_id）"""
        skip_compatible_mode = preset_data.get('skip_compatible_mode', False)
        skip_existing_frames = preset_data.get('skip_existing_frames', False)
        skip_renderer = preset_data.get('skip_renderer', None) if skip_existing_frames else None
        
        updated_count = 0
        for task_id, info in self._file_info.items():
            # 检查文件是否应用了该预设
            file_preset = self._config_manager.get_file_preset(task_id)
            if file_preset == old_preset_name or file_preset == new_preset_name:
                # 更新文件设置
                info['skip_compatible_mode'] = skip_compatible_mode
                info['skip_existing_frames'] = skip_existing_frames
                info['skip_renderer'] = skip_renderer
                
                # 保存到 file_list.json（使用 task_id）
                self._file_list_manager.set_file_setting(task_id, 'skip_existing_frames', skip_existing_frames)
                if skip_renderer:
                    self._file_list_manager.set_file_setting(task_id, 'skip_renderer', skip_renderer)
                else:
                    self._file_list_manager.clear_file_setting(task_id, 'skip_renderer')
                self._file_list_manager.set_file_setting(task_id, 'skip_compatible_mode', skip_compatible_mode)
                
                updated_count += 1
        
        # 保存 file_list.json
        if updated_count > 0:
            self._file_list_manager.save()

    def _refresh_quick_preset_combo(self):
        """刷新快速预设下拉框"""
        if not hasattr(self, '_quick_preset_combo'):
            return
        current = self._quick_preset_combo.currentText()
        self._quick_preset_combo.clear()
        self._quick_preset_combo.addItem("-- 不设置预设 --")
        presets = self._config_manager.get_presets()
        for name in sorted(presets.keys()):
            self._quick_preset_combo.addItem(name)
        if current in presets:
            self._quick_preset_combo.setCurrentText(current)
        
        # 刷新默认预设下拉框
        self._refresh_default_preset_combo()

    def _refresh_default_preset_combo(self):
        """刷新默认预设下拉框"""
        if not hasattr(self, '_default_preset_combo'):
            return
        current_default = self._config_manager.get_default_preset()
        self._default_preset_combo.blockSignals(True)
        self._default_preset_combo.clear()
        self._default_preset_combo.addItem("-- 不设置默认预设 --")
        presets = self._config_manager.get_presets()
        for name in sorted(presets.keys()):
            self._default_preset_combo.addItem(name)
        if current_default:
            index = self._default_preset_combo.findText(current_default)
            if index >= 0:
                self._default_preset_combo.setCurrentIndex(index)
            else:
                self._default_preset_combo.setCurrentIndex(0)
        else:
            self._default_preset_combo.setCurrentIndex(0)
        self._default_preset_combo.blockSignals(False)

    def _on_default_preset_changed(self, text):
        """默认预设下拉框变化时保存设置"""
        if text == "-- 不设置默认预设 --":
            self._config_manager.set_default_preset(None)
            self._log("已清除默认预设设置", "INFO")
        else:
            self._config_manager.set_default_preset(text)
            self._log(f"已设置默认预设: {text}", "INFO")
        self._config_manager.save_config()

    def _on_apply_preset_to_selected(self):
        """将选中的预设应用到选中文件"""
        preset_name = self._quick_preset_combo.currentText()
        if preset_name == "-- 不设置预设 --":
            self._clear_preset_for_selected()
            return
        
        preset = self._config_manager.get_preset(preset_name)
        if not preset:
            self._log(f"预设 '{preset_name}' 不存在", "ERROR")
            return
        
        selected_files = self._get_selected_file_names()
        if not selected_files:
            self._log("请先选中要应用预设的文件", "WARNING")
            return
        
        for file_name in selected_files:
            self._apply_preset_to_file(file_name, preset_name, preset)
        
        self._log(f"已为 {len(selected_files)} 个文件应用预设: {preset_name}", "INFO")

    def _on_apply_preset_to_all(self):
        """将选中的预设应用到全部文件"""
        preset_name = self._quick_preset_combo.currentText()
        if preset_name == "-- 不设置预设 --":
            self._clear_preset_for_all()
            return
        
        preset = self._config_manager.get_preset(preset_name)
        if not preset:
            self._log(f"预设 '{preset_name}' 不存在", "ERROR")
            return
        
        count = 0
        for file_name in list(self._file_info.keys()):
            self._apply_preset_to_file(file_name, preset_name, preset)
            count += 1
        
        self._log(f"已为全部 {count} 个文件应用预设: {preset_name}", "INFO")

    def _get_selected_file_names(self):
        """获取当前选中文件的 task_id 列表（使用唯一 task_id 避免重复文件名问题）"""
        items = self._file_tree.selectedItems()
        result = []
        for item in items:
            if item.parent() is None:
                task_id = item.data(0, Qt.UserRole)
                if task_id in self._file_info:
                    result.append(task_id)
        return result

    def _apply_preset_to_file(self, task_id, preset_name, preset):
        """为单个文件应用预设（使用 task_id）"""
        if task_id not in self._file_info:
            return
        
        info = self._file_info[task_id]
        
        # 清除无预设标记（使用 task_id）
        self._file_list_manager.clear_no_preset_flag(task_id)
        
        self._config_manager.set_file_preset(task_id, preset_name)
        
        if preset.get('renderer') and preset['renderer'] != 'file_parser':
            info['renderer'] = preset['renderer']
        
        if 'skip_existing_frames' in preset:
            info['skip_existing_frames'] = preset['skip_existing_frames']
            self._file_list_manager.set_file_setting(task_id, 'skip_existing_frames', preset['skip_existing_frames'])
        if 'skip_renderer' in preset:
            info['skip_renderer'] = preset['skip_renderer']
            self._file_list_manager.set_file_setting(task_id, 'skip_renderer', preset['skip_renderer'])
        if 'skip_compatible_mode' in preset:
            info['skip_compatible_mode'] = preset['skip_compatible_mode']
            self._file_list_manager.set_file_setting(task_id, 'skip_compatible_mode', preset['skip_compatible_mode'])
        
        # 应用预设中的项目路径
        if preset.get('project_path'):
            info['project_path'] = preset['project_path']
            self._file_list_manager.set_file_setting(task_id, 'project_path', preset['project_path'])
        
        self._file_list_manager.save()
        self._config_manager.save_config()
        self._refresh_file_tree_item(task_id)

    def _refresh_file_tree_item(self, task_id):
        """刷新单个文件在树形控件中的显示（使用唯一 task_id）"""
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id == task_id:
                info = self._file_info.get(task_id)
                if not info:
                    break
                file_name = os.path.basename(info['file_path'])
                preset_name = self._config_manager.get_file_preset(task_id)
                if preset_name:
                    file_item.setText(1, f"{file_name} [{preset_name}]")
                else:
                    file_item.setText(1, file_name)
                if info:
                    # 渲染器显示逻辑与命令生成保持一致（手动设置 > 预设 > 全局）
                    if info.get('renderer'):
                        renderer = info['renderer']
                    else:
                        preset_name = self._config_manager.get_file_preset(task_id)
                        preset = self._config_manager.get_preset(preset_name) if preset_name else None
                        if preset and preset.get('renderer') and preset['renderer'] != 'file_parser':
                            renderer = preset['renderer']
                        else:
                            global_renderer = self._renderer_combo.currentText()
                            renderer = global_renderer if global_renderer != 'file_parser' else 'file_parser'
                    file_item.setText(8, renderer)
                break

    def _clear_preset_for_selected(self):
        """清除选中文件的预设（使用 task_id）"""
        selected_files = self._get_selected_file_names()
        for task_id in selected_files:
            if task_id in self._file_info:
                self._config_manager.clear_file_preset(task_id)
                self._file_list_manager.set_no_preset_flag(task_id)
                self._file_info[task_id]['preset_name'] = None
                self._refresh_file_tree_item(task_id)
        self._log(f"已清除 {len(selected_files)} 个文件的预设", "INFO")

    def _clear_preset_for_all(self):
        """清除全部文件的预设（使用 task_id）"""
        count = 0
        for task_id in list(self._file_info.keys()):
            self._config_manager.clear_file_preset(task_id)
            self._file_list_manager.set_no_preset_flag(task_id)
            self._file_info[task_id]['preset_name'] = None
            self._refresh_file_tree_item(task_id)
            count += 1
        self._log(f"已清除全部 {count} 个文件的预设", "INFO")

    def _on_file_tree_context_menu(self, position):
        """处理文件树右键菜单"""
        from PyQt5.QtWidgets import QMenu, QAction
        
        items = self._file_tree.selectedItems()
        if not items:
            item = self._file_tree.itemAt(position)
            if item and item.parent() is None:
                items = [item]
            else:
                return
        
        selected_files = []
        for item in items:
            if item.parent() is None:
                # 使用唯一的 task_id（避免重复文件名问题）
                task_id = item.data(0, Qt.UserRole)
                if task_id in self._file_info:
                    selected_files.append(task_id)
        
        if not selected_files:
            return
        
        is_single = len(selected_files) == 1
        file_name = selected_files[0]
        
        menu = QMenu(self)
        
        # 重新解析：解析完成后自动展开该文件的渲染层
        parse_action = QAction("解析文件", self)
        parse_action.triggered.connect(lambda: self._reparse_files(selected_files))
        menu.addAction(parse_action)

        # 取消解析：只对正在解析 / 仍在排队的文件可用
        cancel_parse_action = QAction("取消解析", self)
        cancel_parse_action.setEnabled(self._has_active_parse(selected_files))
        cancel_parse_action.triggered.connect(lambda: self._cancel_parse(selected_files))
        menu.addAction(cancel_parse_action)
        menu.addSeparator()
        
        if is_single:
            # 状态设置
            status_menu = menu.addMenu("设置状态")
            
            mark_completed_action = QAction("标记为完成", self)
            mark_completed_action.triggered.connect(lambda: self._mark_file_status(file_name, "完成"))
            status_menu.addAction(mark_completed_action)
            
            mark_failed_action = QAction("标记为失败", self)
            mark_failed_action.triggered.connect(lambda: self._mark_file_status(file_name, "失败"))
            status_menu.addAction(mark_failed_action)
            
            mark_priority_action = QAction("标记为优先帧完成", self)
            mark_priority_action.triggered.connect(lambda: self._mark_priority_frames_completed(file_name))
            status_menu.addAction(mark_priority_action)
            
            reset_status_action = QAction("重置状态", self)
            reset_status_action.triggered.connect(lambda: self._reset_file_status(file_name))
            status_menu.addAction(reset_status_action)
            
            menu.addSeparator()
            
            # 顺序调整
            order_menu = menu.addMenu("调整顺序")
            
            move_up_action = QAction("上移", self)
            move_up_action.triggered.connect(lambda: self._move_file_up(file_name))
            order_menu.addAction(move_up_action)
            
            move_down_action = QAction("下移", self)
            move_down_action.triggered.connect(lambda: self._move_file_down(file_name))
            order_menu.addAction(move_down_action)
            
            menu.addSeparator()
            
            # 优先级设置
            priority_menu = menu.addMenu("设置优先级")
            
            current_priority = self._file_info.get(file_name, {}).get('priority', 0)
            
            priority_high = QAction("高", self)
            if current_priority == 1:
                priority_high.setCheckable(True)
                priority_high.setChecked(True)
            priority_high.triggered.connect(lambda: self._set_file_priority(file_name, 1))
            priority_menu.addAction(priority_high)
            
            priority_medium = QAction("中", self)
            if current_priority == 0:
                priority_medium.setCheckable(True)
                priority_medium.setChecked(True)
            priority_medium.triggered.connect(lambda: self._set_file_priority(file_name, 0))
            priority_menu.addAction(priority_medium)
            
            priority_low = QAction("低", self)
            if current_priority == -1:
                priority_low.setCheckable(True)
                priority_low.setChecked(True)
            priority_low.triggered.connect(lambda: self._set_file_priority(file_name, -1))
            priority_menu.addAction(priority_low)
            
            menu.addSeparator()
            
            # 文件设置整合
            settings_menu = menu.addMenu("文件设置")

            set_renderer_action = QAction("设置渲染器", self)
            set_renderer_action.triggered.connect(lambda: self._show_renderer_settings(file_name))
            settings_menu.addAction(set_renderer_action)

            clear_renderer_action = QAction("清除渲染器", self)
            clear_renderer_action.triggered.connect(lambda: self._clear_file_renderer(file_name))
            settings_menu.addAction(clear_renderer_action)

            settings_menu.addSeparator()

            set_camera_action = QAction("设置摄像机", self)
            set_camera_action.triggered.connect(lambda: self._show_camera_settings(file_name))
            settings_menu.addAction(set_camera_action)

            clear_camera_action = QAction("清除摄像机", self)
            clear_camera_action.triggered.connect(lambda: self._clear_file_camera(file_name))
            settings_menu.addAction(clear_camera_action)

            settings_menu.addSeparator()

            set_output_path_action = QAction("设置输出路径", self)
            set_output_path_action.triggered.connect(lambda: self._show_output_path_settings(file_name))
            settings_menu.addAction(set_output_path_action)

            settings_menu.addSeparator()

            set_frame_range_action = QAction("设置帧数", self)
            set_frame_range_action.triggered.connect(lambda: self._show_frame_range_settings(file_name))
            settings_menu.addAction(set_frame_range_action)

            settings_menu.addSeparator()

            clear_layers_action = QAction("清除渲染层", self)
            clear_layers_action.triggered.connect(lambda: self._clear_file_layers(file_name))
            settings_menu.addAction(clear_layers_action)

            manual_layer_action = QAction("手动添加层", self)
            manual_layer_action.triggered.connect(lambda: self._show_manual_layer_dialog(file_name))
            settings_menu.addAction(manual_layer_action)

            clear_frames_action = QAction("清除帧数", self)
            clear_frames_action.triggered.connect(lambda: self._clear_file_frames(file_name))
            settings_menu.addAction(clear_frames_action)

            settings_menu.addSeparator()

            set_env_vars_action = QAction("设置环境变量", self)
            set_env_vars_action.triggered.connect(lambda: self._show_file_env_vars_settings(file_name))
            settings_menu.addAction(set_env_vars_action)

            set_plugins_action = QAction("设置插件", self)
            set_plugins_action.triggered.connect(lambda: self._show_file_plugins_settings(file_name))
            settings_menu.addAction(set_plugins_action)

            set_template_action = QAction("设置输出路径模板", self)
            set_template_action.triggered.connect(lambda: self._show_file_template_settings(file_name))
            settings_menu.addAction(set_template_action)

            settings_menu.addSeparator()

            clear_all_action = QAction("清除所有设置", self)
            clear_all_action.triggered.connect(lambda: self._clear_file_all_settings(file_name))
            settings_menu.addAction(clear_all_action)

            menu.addSeparator()

            # 设置预设（与文件设置同级）
            preset_menu = menu.addMenu("设置预设")
            presets = self._config_manager.get_presets()

            current_preset = self._config_manager.get_file_preset(file_name)

            clear_preset_action = QAction("无预设", self)
            if not current_preset:
                clear_preset_action.setCheckable(True)
                clear_preset_action.setChecked(True)
            clear_preset_action.triggered.connect(lambda: self._set_file_preset(file_name, None))
            preset_menu.addAction(clear_preset_action)

            preset_menu.addSeparator()

            for preset_name in presets.keys():
                preset_action = QAction(preset_name, self)
                if current_preset == preset_name:
                    preset_action.setCheckable(True)
                    preset_action.setChecked(True)
                preset_action.triggered.connect(lambda checked, name=preset_name: self._set_file_preset(file_name, name))
                preset_menu.addAction(preset_action)

            if not presets:
                no_preset_action = QAction("(暂无预设)", self)
                no_preset_action.setEnabled(False)
                preset_menu.addAction(no_preset_action)

            # 跳过已存在的帧（与文件设置同级）
            skip_menu = menu.addMenu("跳过已存在的帧")
            
            renderer_skip_map = {
                "V-Ray": "vraySettings",
                "Arnold": "defaultRenderGlobals",
                "Octane": "octaneSettings",
                "Maya Software": "defaultRenderGlobals",
                "Pencil+ 4 Line": "defaultRenderGlobals",
                "Maya Hardware": "defaultRenderGlobals",
                "Maya Hardware 2.0": "defaultRenderGlobals",
                "Redshift": "redshiftOptions",
                "RenderMan": "renderManGlobals",
                "Mental Ray": "miDefaultOptions",
                "IRay": "irayOptions",
                "FinalRender": "finalRenderGlobals",
            }
            
            current_skip_renderer = self._file_info[file_name].get('skip_renderer', None)
            skip_enabled = self._file_info[file_name].get('skip_existing_frames', False)
            
            skip_off_action = QAction("关闭", self)
            if not skip_enabled:
                skip_off_action.setCheckable(True)
                skip_off_action.setChecked(True)
            skip_off_action.triggered.connect(lambda: self._set_skip_existing(file_name, False, None))
            skip_menu.addAction(skip_off_action)
            
            skip_menu.addSeparator()
            
            for rname, rnode in renderer_skip_map.items():
                skip_mel = f"setAttr {rnode}.skipExistingFrames 1"
                action = QAction(f"{rname}", self)
                action.setToolTip(skip_mel)
                if skip_enabled and current_skip_renderer == rname:
                    action.setCheckable(True)
                    action.setChecked(True)
                action.triggered.connect(lambda checked, rn=rname: self._set_skip_existing(file_name, True, rn))
                skip_menu.addAction(action)
            
            menu.addSeparator()
            
            # 打开路径
            path_menu = menu.addMenu("打开路径")
            
            open_render_path_action = QAction("打开输出路径", self)
            open_render_path_action.triggered.connect(lambda: self._open_file_render_path(file_name))
            path_menu.addAction(open_render_path_action)
            
            open_file_location_action = QAction("打开文件所在路径", self)
            open_file_location_action.triggered.connect(lambda: self._open_file_location(file_name))
            path_menu.addAction(open_file_location_action)
        else:
            # 任务状态子菜单
            status_menu = menu.addMenu("任务状态")
            mark_completed_action = QAction("标记为完成", self)
            mark_completed_action.triggered.connect(lambda: self._batch_mark_status(selected_files, "完成"))
            status_menu.addAction(mark_completed_action)
            mark_failed_action = QAction("标记为失败", self)
            mark_failed_action.triggered.connect(lambda: self._batch_mark_status(selected_files, "失败"))
            status_menu.addAction(mark_failed_action)
            mark_priority_action = QAction("标记为优先帧完成", self)
            mark_priority_action.triggered.connect(lambda: self._batch_mark_priority_frames_completed(selected_files))
            status_menu.addAction(mark_priority_action)
            reset_status_action = QAction("重置状态", self)
            reset_status_action.triggered.connect(lambda: self._batch_reset_status(selected_files))
            status_menu.addAction(reset_status_action)
            
            menu.addSeparator()
            
            # 文件设置子菜单
            settings_menu = menu.addMenu("文件设置")

            renderer_submenu = settings_menu.addMenu("渲染器")
            set_renderer_action = QAction("设置渲染器", self)
            set_renderer_action.triggered.connect(lambda: self._batch_set_renderer(selected_files))
            renderer_submenu.addAction(set_renderer_action)
            clear_renderer_action = QAction("清除渲染器", self)
            clear_renderer_action.triggered.connect(lambda: self._batch_clear_renderer(selected_files))
            renderer_submenu.addAction(clear_renderer_action)

            # 摄像机：单个文件显示设置和清除，多个文件只显示清除
            if is_single:
                camera_submenu = settings_menu.addMenu("摄像机")
                set_camera_action = QAction("设置摄像机", self)
                set_camera_action.triggered.connect(lambda: self._show_camera_settings(file_name))
                camera_submenu.addAction(set_camera_action)
                clear_camera_action = QAction("清除摄像机", self)
                clear_camera_action.triggered.connect(lambda: self._clear_file_camera(file_name))
                camera_submenu.addAction(clear_camera_action)
            else:
                # 多个文件时只显示批量清除摄像机
                clear_camera_action = QAction("清除摄像机", self)
                clear_camera_action.triggered.connect(lambda: self._batch_clear_camera(selected_files))
                settings_menu.addAction(clear_camera_action)

            output_path_action = QAction("设置输出路径", self)
            output_path_action.triggered.connect(lambda: self._batch_set_output_path(selected_files))
            settings_menu.addAction(output_path_action)

            set_env_vars_action = QAction("设置环境变量", self)
            set_env_vars_action.triggered.connect(lambda: self._batch_set_env_vars(selected_files))
            settings_menu.addAction(set_env_vars_action)

            set_plugins_action = QAction("设置插件", self)
            set_plugins_action.triggered.connect(lambda: self._batch_set_plugins(selected_files))
            settings_menu.addAction(set_plugins_action)

            set_template_action = QAction("设置输出路径模板", self)
            set_template_action.triggered.connect(lambda: self._batch_set_template(selected_files))
            settings_menu.addAction(set_template_action)

            clear_layers_action = QAction("清除渲染层", self)
            clear_layers_action.triggered.connect(lambda: self._batch_clear_layers(selected_files))
            settings_menu.addAction(clear_layers_action)

            clear_frames_action = QAction("清除帧数", self)
            clear_frames_action.triggered.connect(lambda: self._batch_clear_frames(selected_files))
            settings_menu.addAction(clear_frames_action)

            clear_all_action = QAction("清除所有设置", self)
            clear_all_action.triggered.connect(lambda: self._batch_clear_all_settings(selected_files))
            settings_menu.addAction(clear_all_action)

            menu.addSeparator()

            # 设置预设（与文件设置同级）
            preset_action = QAction("设置预设", self)
            preset_action.triggered.connect(lambda: self._batch_set_preset(selected_files))
            menu.addAction(preset_action)

            # 跳过已存在的帧（与文件设置同级）
            skip_frames_action = QAction("跳过已存在的帧", self)
            skip_frames_action.triggered.connect(lambda: self._batch_set_skip_frames(selected_files))
            menu.addAction(skip_frames_action)

            menu.addSeparator()

            # 顺序调整
            order_menu = menu.addMenu("调整顺序")
            
            move_up_action = QAction("上移", self)
            move_up_action.triggered.connect(lambda: self._move_file_up_multiple(selected_files))
            order_menu.addAction(move_up_action)
            
            move_down_action = QAction("下移", self)
            move_down_action.triggered.connect(lambda: self._move_file_down_multiple(selected_files))
            order_menu.addAction(move_down_action)
            
            menu.addSeparator()
            
            # 优先级设置
            priority_menu = menu.addMenu("设置优先级")
            
            priority_high = QAction("高", self)
            priority_high.triggered.connect(lambda: self._batch_set_priority(selected_files, 1))
            priority_menu.addAction(priority_high)
            
            priority_medium = QAction("中", self)
            priority_medium.triggered.connect(lambda: self._batch_set_priority(selected_files, 0))
            priority_menu.addAction(priority_medium)
            
            priority_low = QAction("低", self)
            priority_low.triggered.connect(lambda: self._batch_set_priority(selected_files, -1))
            priority_menu.addAction(priority_low)
        
        menu.addSeparator()
        
        delete_action = QAction("删除", self)
        delete_action.triggered.connect(lambda: self._delete_files(selected_files))
        menu.addAction(delete_action)
        
        menu.addSeparator()
        
        all_disabled = all(self._file_info[f].get('disabled', False) for f in selected_files)
        all_enabled = all(not self._file_info[f].get('disabled', False) for f in selected_files)
        
        if all_disabled:
            enable_action = QAction("启用", self)
            enable_action.triggered.connect(lambda: self._batch_toggle_disabled(selected_files, False))
            menu.addAction(enable_action)
        elif all_enabled:
            disable_action = QAction("禁用", self)
            disable_action.triggered.connect(lambda: self._batch_toggle_disabled(selected_files, True))
            menu.addAction(disable_action)
        else:
            disable_action = QAction("禁用选中", self)
            disable_action.triggered.connect(lambda: self._batch_toggle_disabled(selected_files, True))
            menu.addAction(disable_action)
            
            enable_action = QAction("启用选中", self)
            enable_action.triggered.connect(lambda: self._batch_toggle_disabled(selected_files, False))
            menu.addAction(enable_action)
        
        start_render_action = QAction("开始渲染", self)
        start_render_action.triggered.connect(lambda: self._on_start_render_selected(selected_files))
        menu.addAction(start_render_action)
        
        menu.addSeparator()
        
        pause_action = QAction("暂停渲染", self)
        pause_action.triggered.connect(lambda: self._pause_selected_files(selected_files))
        menu.addAction(pause_action)
        
        menu.addSeparator()
        
        generate_script_action = QAction("生成脚本", self)
        generate_script_action.triggered.connect(lambda: self._on_generate_script_selected(selected_files))
        menu.addAction(generate_script_action)
        
        menu.exec_(self._file_tree.viewport().mapToGlobal(position))

    def _set_skip_existing(self, task_id: str, enabled: bool, renderer: str):
        """设置文件的跳过已存在帧及渲染器（使用唯一 task_id）"""
        if task_id in self._file_info:
            info = self._file_info[task_id]
            info['skip_existing_frames'] = enabled
            info['skip_renderer'] = renderer
            
            if enabled and renderer:
                self._file_list_manager.set_file_setting(task_id, 'skip_existing_frames', True)
                self._file_list_manager.set_file_setting(task_id, 'skip_renderer', renderer)
            else:
                info['skip_compatible_mode'] = None
                self._file_list_manager.clear_file_setting(task_id, 'skip_existing_frames')
                self._file_list_manager.clear_file_setting(task_id, 'skip_renderer')
                self._file_list_manager.clear_file_setting(task_id, 'skip_compatible_mode')
            # 立即保存到文件
            self._file_list_manager.save()

    def _toggle_file_disabled(self, file_name: str):
        """切换文件的禁用/启用状态"""
        if file_name in self._file_info:
            is_disabled = self._file_info[file_name].get('disabled', False)
            new_disabled = not is_disabled
            self._file_info[file_name]['disabled'] = new_disabled
            
            self._file_list_manager.set_file_disabled(file_name, new_disabled)
            
            if new_disabled:
                self._file_info[file_name]['status'] = RenderStatus.SKIPPED
            else:
                self._file_info[file_name]['status'] = RenderStatus.PENDING
            
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == file_name:
                    self._file_tree.blockSignals(True)
                    if new_disabled:
                        file_item.setForeground(0, QColor(150, 150, 150))
                        file_item.setForeground(1, QColor(150, 150, 150))
                        for j in range(2, 10):
                            file_item.setForeground(j, QColor(150, 150, 150))
                    else:
                        file_item.setForeground(0, QColor(0, 0, 0))
                        file_item.setForeground(1, QColor(0, 0, 0))
                        for j in range(2, 10):
                            file_item.setForeground(j, QColor(0, 0, 0))
                    self._file_tree.blockSignals(False)
                    break

    def _save_file_order(self):
        """保存当前文件列表顺序"""
        ordered_task_ids = []
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            task_id = file_item.data(0, Qt.UserRole)
            if task_id:
                ordered_task_ids.append(task_id)
        self._on_file_order_changed(ordered_task_ids)

    def _move_file_up(self, file_name: str):
        """将文件上移一位"""
        current_index = -1
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            task_id = file_item.data(0, Qt.UserRole)
            if task_id == file_name:
                current_index = i
                break
        
        if current_index > 0:
            # 取出当前项
            item = self._file_tree.takeTopLevelItem(current_index)
            # 插入到上一个位置
            self._file_tree.insertTopLevelItem(current_index - 1, item)
            # 保存新顺序
            self._save_file_order()

    def _move_file_up_multiple(self, file_names: list):
        """将多个文件上移一位"""
        self._file_tree.blockSignals(True)
        # 获取所有选中项的索引并排序
        indices = []
        for file_name in file_names:
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                task_id = file_item.data(0, Qt.UserRole)
                if task_id == file_name:
                    indices.append(i)
                    break
        
        indices.sort()
        
        # 从上到下移动每个文件
        for idx in indices:
            if idx > 0:
                item = self._file_tree.takeTopLevelItem(idx)
                self._file_tree.insertTopLevelItem(idx - 1, item)
        
        self._file_tree.blockSignals(False)
        self._save_file_order()

    def _move_file_down(self, file_name: str):
        """将文件下移一位"""
        current_index = -1
        total_items = self._file_tree.topLevelItemCount()
        for i in range(total_items):
            file_item = self._file_tree.topLevelItem(i)
            task_id = file_item.data(0, Qt.UserRole)
            if task_id == file_name:
                current_index = i
                break
        
        if current_index >= 0 and current_index < total_items - 1:
            # 取出当前项
            item = self._file_tree.takeTopLevelItem(current_index)
            # 插入到下一个位置
            self._file_tree.insertTopLevelItem(current_index + 1, item)
            # 保存新顺序
            self._save_file_order()

    def _move_file_down_multiple(self, file_names: list):
        """将多个文件下移一位"""
        self._file_tree.blockSignals(True)
        # 获取所有选中项的索引并排序
        indices = []
        for file_name in file_names:
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                task_id = file_item.data(0, Qt.UserRole)
                if task_id == file_name:
                    indices.append(i)
                    break
        
        indices.sort(reverse=True)
        
        # 从下到上移动每个文件
        for idx in indices:
            total_items = self._file_tree.topLevelItemCount()
            if idx < total_items - 1:
                item = self._file_tree.takeTopLevelItem(idx)
                self._file_tree.insertTopLevelItem(idx + 1, item)
        
        self._file_tree.blockSignals(False)
        self._save_file_order()

    def _delete_file(self, task_id: str):
        """删除指定文件（使用唯一 task_id）"""
        if task_id in self._file_info:
            # 直接调用批量删除函数，保持代码一致
            self._delete_files_no_confirm([task_id])

    def _delete_files_no_confirm(self, task_ids: list):
        """删除多个文件（不显示确认对话框，使用 task_id）"""
        if not task_ids:
            return
        
        # 停止渲染任务
        for task_id in task_ids:
            # 分帧镜头：先停止它的所有帧任务并清理聚合状态
            if task_id in self._split_parents:
                self._split_parents.pop(task_id, None)
                self._drop_pending_split_units(task_id)
                for key, pid in list(self._split_units.items()):
                    if pid != task_id:
                        continue
                    self._split_units.pop(key, None)
                    self._split_unit_specs.pop(key, None)
                    unit_task = self._render_tasks.get(key)
                    if unit_task is not None:
                        try:
                            if unit_task.isRunning():
                                unit_task.stop()
                                unit_task.wait()
                        except Exception:
                            pass
                        if self._render_tasks.get(key) is unit_task:
                            del self._render_tasks[key]
                    self._task_stop_reason[key] = 'stop'
                    self._split_stale_units.add(key)
            if task_id in self._paused_normal_tasks:
                self._paused_normal_tasks.remove(task_id)
            if task_id in self._render_tasks:
                task = self._render_tasks[task_id]
                if task.isRunning():
                    task.stop()
                    task.wait()
                del self._render_tasks[task_id]
            
            # 从任务队列中移除
            if task_id in self._task_queue:
                self._task_queue.remove(task_id)
        
        # 如果删除了当前正在渲染的任务，重置渲染状态
        if self._current_task_id in task_ids:
            self._is_rendering = False
            self._is_paused = False
            self._current_task_id = None
            self._current_task_index = 0
            self._update_ui_after_stop()
            self._log("当前渲染任务已被删除，渲染状态已重置", "WARNING")
        
        # 清理数据和配置（使用 task_id）
        for task_id in task_ids:
            self._pending_layer_previews.pop(task_id, None)
            self._expand_after_parse.discard(task_id)
            if task_id in self._file_info:
                # 从 file_list_manager 中清理数据，但不保存
                self._file_list_manager.remove_file_by_id(task_id, auto_save=False)
                self._config_manager.clear_all_file_data(task_id)
                del self._file_info[task_id]
        
        # 从树中移除节点（从后往前删除，避免索引变化）
        for i in range(self._file_tree.topLevelItemCount() - 1, -1, -1):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id in task_ids:
                self._file_tree.takeTopLevelItem(i)
        
        # 保存文件列表和设置
        self._save_file_order()
        # 分帧任务被停止后补一次调度，继续剩余队列或触发完成
        if self._is_rendering and not self._is_paused:
            self._start_next_task()

    def _delete_files(self, task_ids: list):
        """删除多个文件（使用 task_id）"""
        if not task_ids:
            return
        
        # 获取显示名称用于确认对话框
        display_names = []
        for task_id in task_ids:
            if task_id in self._file_info:
                file_name = os.path.basename(self._file_info[task_id].get('file_path', ''))
                display_names.append(file_name)
        
        # 确认删除
        if len(task_ids) == 1:
            reply = QMessageBox.question(
                self,
                "确认删除",
                f"确定要删除文件 '{display_names[0]}' 吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No
            )
        else:
            reply = QMessageBox.question(
                self,
                "确认删除",
                f"确定要删除选中的 {len(task_ids)} 个文件吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No
            )
        
        if reply != QMessageBox.Yes:
            return
        
        # 调用无确认版本执行删除
        self._delete_files_no_confirm(task_ids)

    def _batch_set_renderer(self, file_names: list):
        """批量设置渲染器"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QComboBox, QPushButton, QLabel
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置渲染器")
        dialog.resize(300, 150)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"为 {len(file_names)} 个文件设置渲染器:"))
        
        combo = QComboBox()
        combo.addItems(["Arnold", "Redshift", "V-Ray", "RenderMan", "Maya Software", "Pencil+ 4 Line", "Maya Hardware", "Maya Hardware 2.0", "Mental Ray", "IRay", "FinalRender"])
        layout.addWidget(combo)
        btn = QPushButton("确定")
        layout.addWidget(btn)
        def apply():
            renderer = combo.currentText()
            for fn in file_names:
                if fn in self._file_info:
                    self._file_info[fn]['renderer'] = renderer
                    for i in range(self._file_tree.topLevelItemCount()):
                        item = self._file_tree.topLevelItem(i)
                        if item.data(0, Qt.UserRole) == fn:
                            item.setText(8, renderer)
                            break
            dialog.accept()
        btn.clicked.connect(apply)
        dialog.exec_()

    def _batch_set_camera(self, file_names: list, _pending=None, _cameras=None):
        """批量设置摄像机（缺摄像机信息的文件在后台线程逐个补齐）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QComboBox
        
        remaining = list(file_names) if _pending is None else list(_pending)
        all_cameras = list(_cameras) if _cameras else []
        
        # 逐个文件收集摄像机；遇到还没解析过的文件就先丢到后台解析，完成后再继续
        while remaining:
            fn = remaining.pop(0)
            info = self._file_info.get(fn)
            if info is None:
                continue
            cameras = info.get('cameras', [])
            if not cameras:
                self._log("正在解析文件以获取摄像机: {}".format(fn), "INFO")

                def on_parsed(_path, layers, settings, _fn=fn, _rest=list(remaining), _cams=list(all_cameras)):
                    target = self._file_info.get(_fn)
                    if target is not None:
                        target.update({
                            'layers': layers,
                            'layer_frames': settings.get('layer_frames', {}),
                            'resolution': settings.get('resolution', ''),
                            'camera': settings.get('camera', ''),
                            'cameras': settings.get('cameras', []),
                            'renderer': settings.get('renderer', None),
                        })
                        self._update_file_row(_fn, _fn)
                        for cam in target.get('cameras', []):
                            if cam not in _cams:
                                _cams.append(cam)
                    self._batch_set_camera(file_names, _rest, _cams)

                def on_failed(_path, error, _fn=fn, _rest=list(remaining), _cams=list(all_cameras)):
                    self._log("解析文件失败 {}: {}".format(_fn, error), "ERROR")
                    self._batch_set_camera(file_names, _rest, _cams)

                self._run_scene_parse(info['file_path'], on_parsed, on_failed)
                return

            for cam in cameras:
                if cam not in all_cameras:
                    all_cameras.append(cam)
        
        if not all_cameras:
            self._log("未能获取到任何摄像机", "ERROR")
            return
        
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置摄像机")
        dialog.resize(350, 150)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"为 {len(file_names)} 个文件设置摄像机:"))
        camera_layout = QHBoxLayout()
        camera_layout.addWidget(QLabel("摄像机:"))
        camera_combo = QComboBox()
        camera_combo.addItems(all_cameras)
        camera_layout.addWidget(camera_combo, 1)
        layout.addLayout(camera_layout)
        btn = QPushButton("确定")
        layout.addWidget(btn)
        def apply():
            camera = camera_combo.currentText()
            for fn in file_names:
                if fn in self._file_info:
                    self._file_info[fn]['camera'] = camera
                    for i in range(self._file_tree.topLevelItemCount()):
                        item = self._file_tree.topLevelItem(i)
                        if item.data(0, Qt.UserRole) == fn:
                            item.setText(7, camera)
                            break
            dialog.accept()
        btn.clicked.connect(apply)
        dialog.exec_()

    def _batch_set_output_path(self, file_names: list):
        """批量设置输出路径"""
        from PyQt5.QtWidgets import QFileDialog
        path = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if path:
            for fn in file_names:
                if fn in self._file_info:
                    self._file_info[fn]['use_custom_output'] = True
                    self._file_info[fn]['custom_output_path'] = path
                    self._file_list_manager.set_file_setting(fn, 'custom_output_path', path)
                    for i in range(self._file_tree.topLevelItemCount()):
                        file_item = self._file_tree.topLevelItem(i)
                        item_task_id = file_item.data(0, Qt.UserRole)
                        if item_task_id == fn:
                            file_item.setText(9, path)
                            break

    def _on_file_order_changed(self, ordered_task_ids: list):
        """处理文件拖拽排序变化，保存到 file_list.json"""
        # 根据 task_id 顺序重新排序 _file_info
        new_file_info = {}
        for task_id in ordered_task_ids:
            if task_id in self._file_info:
                new_file_info[task_id] = self._file_info[task_id]
        self._file_info = new_file_info
        
        # 保存到 file_list.json（使用新格式）
        file_list = [{'id': task_id, 'file_path': info['file_path']} for task_id, info in self._file_info.items()]
        self._file_list_manager.set_file_list(file_list)

    def _on_column_moved(self, logical_index, old_visual_index, new_visual_index):
        """处理列拖动变化，保存列顺序"""
        self._config_manager.set_column_order(self._file_tree.header().saveState())
        self._config_manager.save_config()

    def _batch_set_preset(self, file_names: list):
        """批量设置预设"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QComboBox, QPushButton, QLabel
        presets = self._config_manager.get_presets()
        if not presets:
            self._log("暂无预设，请先创建预设", "WARNING")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置预设")
        dialog.resize(300, 150)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"为 {len(file_names)} 个文件应用预设:"))
        
        combo = QComboBox()
        combo.addItem("无预设")
        combo.addItems(list(presets.keys()))
        layout.addWidget(combo)
        btn = QPushButton("确定")
        layout.addWidget(btn)
        def apply():
            preset = combo.currentText()
            target = None if preset == "无预设" else preset
            for fn in file_names:
                self._set_file_preset(fn, target)
            dialog.accept()
        btn.clicked.connect(apply)
        dialog.exec_()

    def _batch_set_skip_frames(self, file_names: list):
        """批量设置跳过已存在的帧"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QComboBox, QPushButton, QLabel
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置跳过已存在的帧")
        dialog.resize(350, 150)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"为 {len(file_names)} 个文件设置跳过已存在的帧:"))
        
        combo = QComboBox()
        combo.addItems(["关闭", "V-Ray", "Arnold", "Maya Software", "Pencil+ 4 Line", "Maya Hardware", "Maya Hardware 2.0", "Redshift", "RenderMan", "Mental Ray", "IRay", "FinalRender"])
        layout.addWidget(combo)
        btn = QPushButton("确定")
        layout.addWidget(btn)
        def apply():
            choice = combo.currentText()
            if choice == "关闭":
                enabled, renderer = False, None
            else:
                enabled, renderer = True, choice
            for fn in file_names:
                self._set_skip_existing(fn, enabled, renderer)
            dialog.accept()
        btn.clicked.connect(apply)
        dialog.exec_()

    def _batch_set_env_vars(self, file_names: list):
        """批量设置环境变量"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QTableWidget, QTableWidgetItem, QHeaderView
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置环境变量")
        dialog.resize(600, 400)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"为 {len(file_names)} 个文件设置环境变量:"))
        
        table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels(["变量名", "变量值"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        layout.addWidget(table)
        input_layout = QHBoxLayout()
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("变量名")
        input_layout.addWidget(name_edit)
        value_edit = QLineEdit()
        value_edit.setPlaceholderText("变量值")
        input_layout.addWidget(value_edit)
        add_btn = QPushButton("添加")
        input_layout.addWidget(add_btn)
        layout.addLayout(input_layout)
        btn_layout = QHBoxLayout()
        remove_btn = QPushButton("删除选中")
        clear_btn = QPushButton("清空")
        btn_layout.addWidget(remove_btn)
        btn_layout.addWidget(clear_btn)
        btn_layout.addStretch()
        cancel_btn = QPushButton("取消")
        apply_btn = QPushButton("应用")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        def add_env():
            name = name_edit.text().strip()
            value = value_edit.text().strip()
            if name:
                row = table.rowCount()
                table.insertRow(row)
                table.setItem(row, 0, QTableWidgetItem(name))
                table.setItem(row, 1, QTableWidgetItem(value))
                name_edit.clear()
                value_edit.clear()
        def remove_env():
            for item in reversed(table.selectedItems()):
                table.removeRow(item.row())
        def clear_env():
            table.setRowCount(0)
        def on_apply():
            env_vars = []
            for row in range(table.rowCount()):
                name_item = table.item(row, 0)
                value_item = table.item(row, 1)
                if name_item:
                    env_vars.append({'name': name_item.text(), 'value': value_item.text() if value_item else ''})
            for fn in file_names:
                if fn in self._file_info:
                    self._file_info[fn]['use_custom_env_vars'] = True
                    self._file_info[fn]['custom_env_vars'] = list(env_vars)
                    if env_vars:
                        self._file_list_manager.set_file_setting(fn, 'custom_env_vars', env_vars)
                    else:
                        self._file_list_manager.clear_file_setting(fn, 'custom_env_vars')
            self._log(f"已为 {len(file_names)} 个文件设置环境变量 ({len(env_vars)} 个)", "SUCCESS")
            dialog.accept()
        add_btn.clicked.connect(add_env)
        remove_btn.clicked.connect(remove_env)
        clear_btn.clicked.connect(clear_env)
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        dialog.exec_()

    def _batch_set_plugins(self, file_names: list):
        """批量设置插件"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QListWidget, QListWidgetItem, QFileDialog
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置插件")
        dialog.resize(500, 400)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"为 {len(file_names)} 个文件设置插件:"))
        
        plugin_list = QListWidget()
        layout.addWidget(plugin_list)
        input_layout = QHBoxLayout()
        plugin_edit = QLineEdit()
        plugin_edit.setPlaceholderText("输入插件路径、模块文件或名称...")
        input_layout.addWidget(plugin_edit)
        add_btn = QPushButton("添加")
        input_layout.addWidget(add_btn)
        layout.addLayout(input_layout)
        btn_layout = QHBoxLayout()
        remove_btn = QPushButton("删除选中")
        clear_btn = QPushButton("清空")
        import_btn = QPushButton("从文件导入")
        btn_layout.addWidget(remove_btn)
        btn_layout.addWidget(clear_btn)
        btn_layout.addWidget(import_btn)
        btn_layout.addStretch()
        cancel_btn = QPushButton("取消")
        apply_btn = QPushButton("应用")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        def add_plugin():
            plugin = plugin_edit.text().strip()
            if plugin:
                existing = [plugin_list.item(i).text() for i in range(plugin_list.count())]
                if plugin not in existing:
                    QListWidgetItem(plugin, plugin_list)
                    plugin_edit.clear()
        def remove_plugin():
            for item in reversed(plugin_list.selectedItems()):
                plugin_list.takeItem(plugin_list.row(item))
        def clear_plugins():
            plugin_list.clear()
        def import_plugins():
            files, _ = QFileDialog.getOpenFileNames(
                dialog, "选择插件文件", "", "插件文件 (*.mll *.mod);;所有文件 (*.*)"
            )
            for file in files:
                existing = [plugin_list.item(i).text() for i in range(plugin_list.count())]
                if file not in existing:
                    QListWidgetItem(file, plugin_list)
        def on_apply():
            plugins = []
            for i in range(plugin_list.count()):
                plugins.append(plugin_list.item(i).text())
            for fn in file_names:
                if fn in self._file_info:
                    self._file_info[fn]['use_custom_plugins'] = True
                    self._file_info[fn]['custom_plugins'] = list(plugins)
                    if plugins:
                        self._file_list_manager.set_file_setting(fn, 'custom_plugins', plugins)
                    else:
                        self._file_list_manager.clear_file_setting(fn, 'custom_plugins')
            self._log(f"已为 {len(file_names)} 个文件设置插件 ({len(plugins)} 个)", "SUCCESS")
            dialog.accept()
        add_btn.clicked.connect(add_plugin)
        remove_btn.clicked.connect(remove_plugin)
        clear_btn.clicked.connect(clear_plugins)
        import_btn.clicked.connect(import_plugins)
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        dialog.exec_()

    def _batch_set_template(self, file_names: list):
        """批量设置输出路径模板"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QLineEdit, QCheckBox
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置输出路径模板")
        dialog.resize(500, 180)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"为 {len(file_names)} 个文件设置输出路径模板:"))
        
        template_layout = QHBoxLayout()
        template_layout.addWidget(QLabel("模板:"))
        template_edit = QLineEdit()
        template_edit.setPlaceholderText("例如: {parent}/output")
        template_layout.addWidget(template_edit, 1)
        layout.addLayout(template_layout)
        enabled_check = QCheckBox("启用模板")
        layout.addWidget(enabled_check)
        tip_label = QLabel("💡 可用变量: {dir} 目录名, {parent} 父目录名, {name} 文件名(不含扩展名)")
        tip_label.setStyleSheet("color: gray; font-size: 11px;")
        layout.addWidget(tip_label)
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        cancel_btn = QPushButton("取消")
        apply_btn = QPushButton("应用")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        def on_apply():
            template = template_edit.text().strip()
            enabled = enabled_check.isChecked()
            for fn in file_names:
                if fn in self._file_info:
                    self._file_info[fn]['use_custom_template'] = True
                    self._file_info[fn]['custom_output_template'] = template
                    self._file_info[fn]['custom_template_enabled'] = enabled
                    if template:
                        self._file_list_manager.set_file_setting(fn, 'custom_output_template', template)
                        self._file_list_manager.set_file_setting(fn, 'custom_template_enabled', enabled)
                    else:
                        self._file_list_manager.clear_file_setting(fn, 'custom_output_template')
                        self._file_list_manager.clear_file_setting(fn, 'custom_template_enabled')
            self._log(f"已为 {len(file_names)} 个文件设置输出路径模板", "SUCCESS")
            dialog.accept()
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        dialog.exec_()

    def _batch_toggle_disabled(self, task_ids: list, disabled: bool):
        """批量设置禁用/启用（使用唯一 task_id）"""
        for task_id in task_ids:
            if task_id in self._file_info:
                self._file_info[task_id]['disabled'] = disabled
                self._file_list_manager.set_file_disabled(task_id, disabled)
                if disabled:
                    self._file_info[task_id]['status'] = RenderStatus.SKIPPED
                    # 如果正在渲染，先停止任务
                    if task_id in self._render_tasks:
                        task = self._render_tasks[task_id]
                        if self._file_info[task_id].get('status') == RenderStatus.RENDERING:
                            task.stop()
                            info = self._file_info[task_id]
                            file_name = os.path.basename(info['file_path'])
                            self._log(f"已停止渲染中的任务: {file_name}", "INFO")
                else:
                    self._file_info[task_id]['status'] = RenderStatus.PENDING
                for i in range(self._file_tree.topLevelItemCount()):
                    item = self._file_tree.topLevelItem(i)
                    item_task_id = item.data(0, Qt.UserRole)
                    if item_task_id == task_id:
                        self._file_tree.blockSignals(True)
                        if disabled:
                            for j in range(10):
                                item.setForeground(j, QColor(150, 150, 150))
                        else:
                            for j in range(10):
                                item.setForeground(j, QColor(0, 0, 0))
                        self._file_tree.blockSignals(False)
                        break

    def _pause_selected_files(self, file_names: list):
        """暂停选中的文件"""
        paused_count = 0
        for fn in file_names:
            info = self._file_info.get(fn)
            current_status = info.get('status') if info else None
            split_state = self._split_parents.get(fn)
            if split_state is not None:
                if current_status == RenderStatus.RENDERING:
                    # 分帧镜头暂停：丢弃未启动帧任务，停止正在运行的帧任务
                    split_state['paused'] = True
                    self._drop_pending_split_units(fn)
                    running_keys = list(split_state.get('running', {}).keys())
                    for unit_key in running_keys:
                        self._task_stop_reason[unit_key] = 'task_pause'
                        unit_task = self._render_tasks.get(unit_key)
                        if unit_task is not None:
                            unit_task.stop()
                    if not running_keys:
                        self._cleanup_split_parent(fn)
                    self._update_task_status(fn, RenderStatus.PAUSED)
                    if info is not None:
                        self._file_list_manager.set_render_status(fn, RenderStatus.PAUSED, "已暂停", self._get_current_time(), "")
                    self._log("已暂停分帧渲染: {}".format(
                        os.path.basename(info.get('file_path', fn)) if info else fn), "INFO")
                    paused_count += 1
                elif current_status == RenderStatus.PAUSED:
                    self._log(f"{fn} 已经是暂停状态", "INFO")
                elif current_status == RenderStatus.COMPLETED:
                    self._log(f"{fn} 已完成，无法暂停", "INFO")
                elif current_status == RenderStatus.PENDING:
                    self._log(f"{fn} 在队列中未开始，无需暂停", "INFO")
                else:
                    self._log(f"{fn} 当前状态为 {current_status}，无法暂停", "INFO")
                continue
            if fn in self._render_tasks:
                task = self._render_tasks[fn]
                # 只有正在渲染的任务才能暂停
                if current_status == RenderStatus.RENDERING:
                    # 标记停止原因为右键单个任务暂停
                    self._task_stop_reason[fn] = 'task_pause'
                    self._update_task_status(fn, RenderStatus.PAUSED)
                    task.stop()
                    # 持久化暂停状态，避免刷新后显示"失败"
                    if fn in self._file_info:
                        self._file_list_manager.set_render_status(fn, RenderStatus.PAUSED, "已暂停", self._get_current_time(), "")
                    paused_count += 1
                elif current_status == RenderStatus.PAUSED:
                    self._log(f"{fn} 已经是暂停状态", "INFO")
                elif current_status == RenderStatus.COMPLETED:
                    self._log(f"{fn} 已完成，无法暂停", "INFO")
                elif current_status == RenderStatus.PENDING:
                    self._log(f"{fn} 在队列中未开始，无需暂停", "INFO")
                else:
                    self._log(f"{fn} 当前状态为 {current_status}，无法暂停", "INFO")
            else:
                self._log(f"{fn} 不在渲染队列中", "INFO")

    def _on_start_render_selected(self, file_names: list):
        """只渲染选中的文件"""
        self._completed_tasks.clear()
        
        # 清除选中文件的优先帧完成状态，让它们从头开始渲染所有帧
        for file_name in file_names:
            if file_name in self._file_info:
                info = self._file_info[file_name]
                if info.get('status') == RenderStatus.PRIORITY_COMPLETED:
                    info['status'] = RenderStatus.PENDING
                    info['remaining_frames'] = None
                    info['remaining_frames_override'] = None
                    # 更新树形控件显示
                    for i in range(self._file_tree.topLevelItemCount()):
                        item = self._file_tree.topLevelItem(i)
                        if item.data(0, Qt.UserRole) == file_name:
                            item.setText(0, RenderStatus.PENDING)
                            item.setForeground(0, UIHelper.get_status_color(RenderStatus.PENDING))
                            break
        
        self._start_render_tasks(skip_completed=False, selected_files=file_names)

    def _toggle_skip_existing(self, task_id: str, checked: bool):
        """切换文件的跳过已存在帧设置（使用唯一 task_id）"""
        if task_id in self._file_info:
            self._file_info[task_id]['skip_existing_frames'] = checked
            if checked:
                self._file_list_manager.set_file_setting(task_id, 'skip_existing_frames', True)
            else:
                self._file_list_manager.clear_file_setting(task_id, 'skip_existing_frames')
                self._file_list_manager.clear_file_setting(task_id, 'skip_compatible_mode')
            # 立即保存到文件
            self._file_list_manager.save()

    def _set_file_preset(self, task_id: str, preset_name: str):
        """设置文件的预设（使用唯一 task_id）"""
        if preset_name:
            self._config_manager.set_file_preset(task_id, preset_name)
            # 清除无预设标记（使用 task_id）
            if task_id in self._file_info:
                self._file_list_manager.clear_no_preset_flag(task_id)
                # 应用预设中的渲染器
                preset_data = self._config_manager.get_preset(preset_name)
                if preset_data:
                    if preset_data.get('renderer') and preset_data['renderer'] != 'file_parser':
                        self._file_info[task_id]['renderer'] = preset_data['renderer']
                    if 'skip_existing_frames' in preset_data:
                        self._file_info[task_id]['skip_existing_frames'] = preset_data['skip_existing_frames']
                        self._file_list_manager.set_file_setting(task_id, 'skip_existing_frames', preset_data['skip_existing_frames'])
                    if 'skip_renderer' in preset_data:
                        self._file_info[task_id]['skip_renderer'] = preset_data['skip_renderer']
                        self._file_list_manager.set_file_setting(task_id, 'skip_renderer', preset_data['skip_renderer'])
                    if 'skip_compatible_mode' in preset_data:
                        self._file_info[task_id]['skip_compatible_mode'] = preset_data['skip_compatible_mode']
                        self._file_list_manager.set_file_setting(task_id, 'skip_compatible_mode', preset_data['skip_compatible_mode'])
                    # 应用预设中的项目路径
                    if preset_data.get('project_path'):
                        self._file_info[task_id]['project_path'] = preset_data['project_path']
                        self._file_list_manager.set_file_setting(task_id, 'project_path', preset_data['project_path'])
                    # 应用预设中的环境变量、插件、模板
                    if preset_data.get('env_vars'):
                        self._file_info[task_id]['use_custom_env_vars'] = True
                        self._file_info[task_id]['custom_env_vars'] = list(preset_data['env_vars'])
                    if preset_data.get('plugins'):
                        self._file_info[task_id]['use_custom_plugins'] = True
                        self._file_info[task_id]['custom_plugins'] = list(preset_data['plugins'])
                    if preset_data.get('output_template'):
                        self._file_info[task_id]['use_custom_template'] = True
                        self._file_info[task_id]['custom_output_template'] = preset_data['output_template']
                        self._file_info[task_id]['custom_template_enabled'] = preset_data.get('output_template_enabled', False)
            self._config_manager.set_file_preset(task_id, preset_name)
        else:
            self._config_manager.clear_file_preset(task_id)
            if task_id in self._file_info:
                # 清除预设时也要清除跳帧相关设置（使用 task_id）
                self._file_list_manager.clear_file_setting(task_id, 'skip_existing_frames')
                self._file_list_manager.clear_file_setting(task_id, 'skip_renderer')
                self._file_list_manager.clear_file_setting(task_id, 'skip_compatible_mode')
        self._file_list_manager.save()
        self._config_manager.save_config()
        
        # 更新树中显示（完整刷新文件行）
        self._file_tree.blockSignals(True)
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id == task_id:
                info = self._file_info[task_id]
                file_name = os.path.basename(info['file_path'])
                if preset_name:
                    file_item.setText(1, f"{file_name} [{preset_name}]")
                else:
                    file_item.setText(1, file_name)
                # 更新渲染器显示
                renderer = info.get('renderer')
                if renderer:
                    file_item.setText(8, renderer)
                # 刷新UI
                self._file_tree.update()
                self._file_tree.repaint()
                break
        self._file_tree.blockSignals(False)

    def _reset_file_status(self, task_id: str):
        """重置指定文件的渲染状态（使用唯一 task_id）"""
        if task_id in self._file_info:
            # 清除渲染历史记录（使用 task_id）
            self._file_list_manager.clear_render_status(task_id)
            
            # 清除优先帧完成状态（使用 task_id）
            self._file_list_manager.clear_priority_frames_completed(task_id)
            
            # 清除内存中的优先帧数据
            if 'remaining_frames' in self._file_info[task_id]:
                del self._file_info[task_id]['remaining_frames']
            
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(0, "等待中")
                    file_item.setForeground(0, UIHelper.get_status_color("等待中"))
                    break
            self._file_info[task_id]['status'] = RenderStatus.PENDING
            # 状态重置后层上的勾也要立刻撤掉，并清除层完成记录
            self._clear_layer_marks(task_id, clear_record=True)
            
            # 从已完成列表中移除
            if task_id in self._completed_tasks:
                self._completed_tasks.remove(task_id)
            
            # 从任务历史中移除
            self._task_history_manager.remove_history(task_id)
            
            self._progress_bar.setValue(0)
            self._progress_label.setText("0%")
            self._frame_progress_label.setText("当前帧: --")

    def _batch_mark_status(self, file_names: list, status: str):
        """批量标记多个文件的渲染状态"""
        for fn in file_names:
            self._mark_file_status(fn, status)

    def _mark_file_status(self, task_id: str, status: str):
        """手动标记文件的渲染状态（使用唯一 task_id）"""
        if task_id in self._file_info:
            timestamp = self._get_current_time()
            message = "手动标记"
            
            # 更新文件信息中的状态
            self._file_info[task_id]['status'] = status
            
            # 保存渲染状态到文件列表（使用 task_id）
            self._file_list_manager.set_render_status(task_id, status, message, timestamp)
            
            # 更新树形列表中的状态显示
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(0, status)
                    file_item.setForeground(0, UIHelper.get_status_color(status))
                    break
            
            # 手动改状态时，层上的勾同步变化并更新完成记录
            if status == RenderStatus.COMPLETED:
                self._mark_all_layers_completed(task_id)
            else:
                self._clear_layer_marks(task_id, clear_record=True)
            
            # 更新任务历史
            self._task_history_manager.add_history(task_id, status, timestamp, message, self._get_file_output_path(task_id), self._file_info[task_id].get('file_path', ''), "")
            
            # 更新已完成列表
            if status == "完成":
                if task_id not in self._completed_tasks:
                    self._completed_tasks.append(task_id)
                # 从任务队列中移除，跳过该任务
                if task_id in self._task_queue:
                    self._task_queue.remove(task_id)
                    self._log(f"任务 {task_id} 已标记为完成，将从渲染队列中跳过", "INFO")
                # 如果当前正在渲染该任务，停止并更新状态
                if task_id == self._current_task_id:
                    self._log(f"当前正在渲染的任务 {task_id} 已标记为完成，停止当前渲染", "INFO")
                    if task_id in self._render_tasks:
                        self._render_tasks[task_id].stop()
                    # 从任务队列中移除
                    if task_id in self._task_queue:
                        self._task_queue.remove(task_id)
                    # 重置渲染状态，等待用户手动操作
                    self._is_rendering = False
                    self._is_paused = False
                    self._current_task_id = None
                    self._current_task_index = 0
                    self._update_ui_after_stop()
            else:
                if task_id in self._completed_tasks:
                    self._completed_tasks.remove(task_id)

    def _mark_priority_frames_completed(self, task_id: str):
        """手动标记文件为优先帧完成状态（使用唯一 task_id）"""
        if task_id not in self._file_info:
            return
        
        info = self._file_info[task_id]
        file_path = info.get('file_path', '')
        layer_frames = self._renderable_layer_frames(info)
        all_frames = []
        priority_frames = []
        pending = set()

        for layer_name, layer_data in layer_frames.items():
            if isinstance(layer_data, dict):
                # 格式: {'start_frame': 1, 'end_frame': 100, 'by_frame': 1, 'seq_frames': [...], 'priority_frames': [...]}
                
                # 优先读取 priority_frames
                pf = layer_data.get('priority_frames')
                if isinstance(pf, list) and pf:
                    priority_frames.extend(pf)
                
                # 读取 seq_frames
                seq_frames = layer_data.get('seq_frames')
                if isinstance(seq_frames, list) and seq_frames:
                    all_frames.extend(seq_frames)
                else:
                    # 从 start/end/by 生成帧列表
                    sf = layer_data.get('start_frame')
                    ef = layer_data.get('end_frame')
                    bf = layer_data.get('by_frame', 1.0)
                    if sf is not None and ef is not None and sf != '' and ef != '':
                        try:
                            start = int(float(sf))
                            end = int(float(ef))
                            by = float(bf) if bf else 1.0
                            if by > 0:
                                frames = [int(start + i * by) for i in range(int((end - start) / by) + 1)]
                                all_frames.extend(frames)
                                if pf:
                                    pending.update(set(frames).difference(pf))
                        except (ValueError, TypeError):
                            pass
        
        # 去重并排序
        all_frames = sorted(set(all_frames))
        priority_frames = sorted(set(priority_frames))
        
        if not all_frames:
            QMessageBox.warning(self, "警告", "无法获取该文件的帧范围")
            return
        
        # 同一帧在不同层可分别属于优先帧和剩余帧。
        remaining_frames = sorted(pending)
        
        if not remaining_frames:
            QMessageBox.warning(self, "警告", "该文件没有剩余帧可以渲染")
            return
        
        # 更新文件信息
        info['status'] = RenderStatus.PRIORITY_COMPLETED
        info['remaining_frames'] = remaining_frames

        # 保存到 file_list.json（使用 task_id）
        self._file_list_manager.set_priority_frames_completed(task_id, remaining_frames)

        # 更新UI显示
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id == task_id:
                file_item.setText(0, RenderStatus.PRIORITY_COMPLETED)
                file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PRIORITY_COMPLETED))
                break

        # 添加任务历史记录
        timestamp = self._get_current_time()
        message = f"标记为优先帧完成，剩余帧: {remaining_frames}"
        self._task_history_manager.add_history(
            task_id,
            RenderStatus.PRIORITY_COMPLETED,
            timestamp,
            message,
            self._get_file_output_path(task_id),
            file_path,
            ""
        )

        # 启用全速渲染按钮
        self._full_speed_btn.setEnabled(True)

        self._log(f"已将 {task_id} 标记为优先帧完成，优先帧: {priority_frames}, 剩余帧: {remaining_frames}", "INFO")
        
        # 从已完成列表移除（如果存在）
        if task_id in self._completed_tasks:
            self._completed_tasks.remove(task_id)

    def _batch_reset_status(self, file_names: list):
        """批量重置多个文件的渲染状态"""
        for file_name in file_names:
            if file_name in self._file_info:
                # 清除 file_list.json 中的渲染状态记录（保留任务历史记录，使用 task_id）
                self._file_list_manager.clear_render_status(file_name)
                
                # 清除优先帧完成状态（使用 task_id）
                self._file_list_manager.clear_priority_frames_completed(file_name)
                
                # 清除内存中的优先帧数据
                if 'remaining_frames' in self._file_info[file_name]:
                    del self._file_info[file_name]['remaining_frames']
                
                for i in range(self._file_tree.topLevelItemCount()):
                    file_item = self._file_tree.topLevelItem(i)
                    item_task_id = file_item.data(0, Qt.UserRole)
                    if item_task_id == file_name:
                        file_item.setText(0, "等待中")
                        file_item.setForeground(0, UIHelper.get_status_color("等待中"))
                        break
                self._file_info[file_name]['status'] = RenderStatus.PENDING
                # 状态重置后层上的勾也要立刻撤掉，并清除层完成记录
                self._clear_layer_marks(file_name, clear_record=True)
                
                # 从已完成列表中移除
                if file_name in self._completed_tasks:
                    self._completed_tasks.remove(file_name)
        
        # 确保保存到文件
        self._file_list_manager.save()
        
        self._progress_bar.setValue(0)
        self._progress_label.setText("0%")
        self._frame_progress_label.setText("当前帧: --")

    def _batch_mark_priority_frames_completed(self, file_names: list):
        """批量标记多个文件为优先帧完成状态"""
        success_count = 0
        for file_name in file_names:
            if file_name in self._file_info:
                # 复用单个文件的逻辑
                self._mark_priority_frames_completed(file_name)
                success_count += 1
        
        if success_count > 0:
            self._log(f"已批量标记 {success_count} 个文件为优先帧完成", "INFO")

    def _set_file_priority(self, task_id: str, priority: int):
        """设置单个文件的渲染优先级（使用唯一 task_id）"""
        if task_id in self._file_info:
            self._file_info[task_id]['priority'] = priority
            
            self._file_list_manager.set_file_setting(task_id, 'priority', priority)
            
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    priority_text = {1: "高", 0: "中", -1: "低"}.get(priority, "中")
                    file_item.setText(10, priority_text)
                    break
            
            info = self._file_info[task_id]
            file_name = os.path.basename(info['file_path'])
            priority_name = {1: "高", 0: "中", -1: "低"}.get(priority, "中")
            self._log(f"已设置 {file_name} 优先级: {priority_name}", "INFO")

    def _batch_set_priority(self, file_names: list, priority: int):
        """批量设置多个文件的渲染优先级"""
        for file_name in file_names:
            self._set_file_priority(file_name, priority)

    def _pause_file(self, file_name: str):
        """暂停指定文件的渲染"""
        if file_name in self._render_tasks:
            task = self._render_tasks[file_name]
            if task.isRunning() and not task.is_stopped:
                task.pause()
            else:
                self._log(f"{file_name} 未在渲染中，无法暂停", "WARNING")
        else:
            self._log(f"{file_name} 未在渲染任务中", "WARNING")

    def _open_file_location(self, task_id: str):
        """打开文件所在目录（使用唯一 task_id）"""
        if task_id in self._file_info:
            file_path = self._file_info[task_id]['file_path']
            if os.path.exists(file_path):
                os.startfile(os.path.dirname(file_path))
            else:
                self._log(f"文件不存在: {file_path}", "ERROR")

    def _get_file_output_path(self, task_id: str) -> str:
        """获取文件的渲染输出路径（优先级：自定义路径 > 项目预设 > 全局）"""
        if task_id not in self._file_info:
            return ""
        
        info = self._file_info[task_id]
        file_path = info.get('file_path', '')
        
        # 获取输出路径：自定义路径 > 项目预设 > 全局
        file_preset_name = self._config_manager.get_file_preset(task_id)
        file_preset = None
        if file_preset_name:
            file_preset = self._config_manager.get_preset(file_preset_name)
        
        use_custom = info.get('use_custom_output', False) and info.get('custom_output_path')
        use_preset = file_preset and (file_preset.get('output_path') or file_preset.get('output_template'))
        
        if use_custom:
            output_path = info['custom_output_path']
        elif use_preset:
            output_path = file_preset.get('output_path', '')
        else:
            output_path = self._output_edit.text()
        
        # 获取模板：预设 > 全局
        template = None
        template_enabled = False
        
        if file_preset and file_preset.get('output_template'):
            template = file_preset['output_template']
            template_enabled = file_preset.get('output_template_enabled', False)
        else:
            template = self._output_template_edit.text()
            template_enabled = self._output_template_enabled_check.isChecked()
        
        # 只有当使用全局路径时，才应用全局模板；自定义路径和项目预设路径直接使用，不应用模板
        # 但如果是项目预设自己有模板，则还是应用项目预设的模板
        if (not use_custom and not use_preset) or (use_preset and file_preset and file_preset.get('output_template')):
            if template and template_enabled and file_path:
                output_path = self._resolve_output_template(output_path, file_path, template)
        
        return output_path

    def _open_file_render_path(self, task_id: str):
        """打开文件的渲染输出路径（使用唯一 task_id）"""
        if task_id in self._file_info:
            output_path = self._get_file_output_path(task_id)
            
            if output_path and os.path.exists(output_path):
                os.startfile(output_path)
            elif output_path:
                try:
                    os.makedirs(output_path, exist_ok=True)
                    os.startfile(output_path)
                except Exception as e:
                    self._log(f"无法打开输出目录: {str(e)}", "ERROR")
            else:
                info = self._file_info[task_id]
                file_name = os.path.basename(info['file_path'])
                self._log(f"{file_name} 未设置输出路径", "WARNING")
        else:
            self._log(f"找不到文件信息: {task_id}", "WARNING")

    def _show_output_path_settings(self, task_id: str):
        """显示输出路径设置对话框（使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QLineEdit, QRadioButton, QButtonGroup
        
        info = self._file_info[task_id]
        current_custom_path = info.get('custom_output_path', '')
        use_custom = info.get('use_custom_output', False)
        file_name = os.path.basename(info['file_path'])
        
        dialog = QDialog(self)
        dialog.setWindowTitle(f"设置输出路径 - {file_name}")
        dialog.resize(500, 180)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"设置输出路径 - {file_name}"))
        
        # 单选按钮组
        radio_layout = QHBoxLayout()
        self._output_radio_group = QButtonGroup(dialog)
        
        use_global_radio = QRadioButton("使用全局输出路径")
        use_global_radio.setChecked(not use_custom)
        self._output_radio_group.addButton(use_global_radio, 0)
        radio_layout.addWidget(use_global_radio)
        
        use_custom_radio = QRadioButton("使用自定义输出路径")
        use_custom_radio.setChecked(use_custom)
        self._output_radio_group.addButton(use_custom_radio, 1)
        radio_layout.addWidget(use_custom_radio)
        
        layout.addLayout(radio_layout)
        
        # 自定义路径输入
        path_layout = QHBoxLayout()
        path_layout.addWidget(QLabel("自定义路径:"))
        self._custom_path_edit = QLineEdit()
        self._custom_path_edit.setText(current_custom_path)
        self._custom_path_edit.setEnabled(use_custom)
        path_layout.addWidget(self._custom_path_edit, 1)
        
        browse_btn = QPushButton("浏览")
        path_layout.addWidget(browse_btn)
        layout.addLayout(path_layout)
        
        # 按钮
        btn_layout = QHBoxLayout()
        apply_btn = QPushButton("应用")
        cancel_btn = QPushButton("取消")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        
        # 连接信号
        use_custom_radio.toggled.connect(self._custom_path_edit.setEnabled)
        
        def on_browse():
            directory = QFileDialog.getExistingDirectory(
                self, "选择输出目录", self._custom_path_edit.text() or self._output_edit.text()
            )
            if directory:
                self._custom_path_edit.setText(directory)
        
        def on_apply():
            use_custom = self._output_radio_group.checkedId() == 1
            custom_path = self._custom_path_edit.text().strip()
            
            info['use_custom_output'] = use_custom
            info['custom_output_path'] = custom_path if use_custom else ''
            
            if use_custom and custom_path:
                self._file_list_manager.set_file_setting(task_id, 'custom_output_path', custom_path)
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_output_path')
            
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    # 更新输出路径列
                    if use_custom and custom_path:
                        file_item.setText(9, custom_path)
                    else:
                        file_item.setText(9, '全局')
                    break
            dialog.accept()
        
        browse_btn.clicked.connect(on_browse)
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _show_file_env_vars_settings(self, task_id: str):
        """显示文件级别的环境变量设置对话框（使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QTableWidget, QTableWidgetItem, QRadioButton, QButtonGroup, QHeaderView
        
        info = self._file_info[task_id]
        current_env_vars = info.get('custom_env_vars', [])
        use_custom = info.get('use_custom_env_vars', False)
        file_name = os.path.basename(info['file_path'])
        
        dialog = QDialog(self)
        dialog.setWindowTitle(f"设置环境变量 - {file_name}")
        dialog.resize(600, 400)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"设置环境变量 - {file_name}"))
        
        radio_layout = QHBoxLayout()
        self._env_radio_group = QButtonGroup(dialog)
        
        use_global_radio = QRadioButton("使用全局环境变量")
        use_global_radio.setChecked(not use_custom)
        self._env_radio_group.addButton(use_global_radio, 0)
        radio_layout.addWidget(use_global_radio)
        
        use_custom_radio = QRadioButton("使用自定义环境变量")
        use_custom_radio.setChecked(use_custom)
        self._env_radio_group.addButton(use_custom_radio, 1)
        radio_layout.addWidget(use_custom_radio)
        
        layout.addLayout(radio_layout)
        
        self._env_table = QTableWidget(0, 2)
        self._env_table.setHorizontalHeaderLabels(["变量名", "变量值"])
        self._env_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self._env_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self._env_table.setEnabled(use_custom)
        layout.addWidget(self._env_table)
        
        for env in current_env_vars:
            row = self._env_table.rowCount()
            self._env_table.insertRow(row)
            self._env_table.setItem(row, 0, QTableWidgetItem(env.get('name', '')))
            self._env_table.setItem(row, 1, QTableWidgetItem(env.get('value', '')))
        
        input_layout = QHBoxLayout()
        self._env_name_edit = QLineEdit()
        self._env_name_edit.setPlaceholderText("变量名")
        self._env_name_edit.setEnabled(use_custom)
        input_layout.addWidget(self._env_name_edit)
        
        self._env_value_edit = QLineEdit()
        self._env_value_edit.setPlaceholderText("变量值")
        self._env_value_edit.setEnabled(use_custom)
        input_layout.addWidget(self._env_value_edit)
        
        add_btn = QPushButton("添加")
        add_btn.setEnabled(use_custom)
        input_layout.addWidget(add_btn)
        layout.addLayout(input_layout)
        
        btn_layout = QHBoxLayout()
        remove_btn = QPushButton("删除选中")
        remove_btn.setEnabled(use_custom)
        clear_btn = QPushButton("清空")
        clear_btn.setEnabled(use_custom)
        btn_layout.addWidget(remove_btn)
        btn_layout.addWidget(clear_btn)
        btn_layout.addStretch()
        cancel_btn = QPushButton("取消")
        apply_btn = QPushButton("应用")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        
        def add_env():
            name = self._env_name_edit.text().strip()
            value = self._env_value_edit.text().strip()
            if name:
                row = self._env_table.rowCount()
                self._env_table.insertRow(row)
                self._env_table.setItem(row, 0, QTableWidgetItem(name))
                self._env_table.setItem(row, 1, QTableWidgetItem(value))
                self._env_name_edit.clear()
                self._env_value_edit.clear()
        
        def remove_env():
            for item in reversed(self._env_table.selectedItems()):
                self._env_table.removeRow(item.row())
        
        def clear_env():
            self._env_table.setRowCount(0)
        
        def on_apply():
            use_custom = self._env_radio_group.checkedId() == 1
            env_vars = []
            for row in range(self._env_table.rowCount()):
                name_item = self._env_table.item(row, 0)
                value_item = self._env_table.item(row, 1)
                if name_item:
                    env_vars.append({'name': name_item.text(), 'value': value_item.text() if value_item else ''})
            
            info['use_custom_env_vars'] = use_custom
            info['custom_env_vars'] = env_vars if use_custom else []
            
            if use_custom and env_vars:
                self._file_list_manager.set_file_setting(task_id, 'custom_env_vars', env_vars)
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_env_vars')
            
            self._log(f"已设置文件 {file_name} 的环境变量 ({len(env_vars)} 个)", "SUCCESS")
            dialog.accept()
        
        use_custom_radio.toggled.connect(self._env_table.setEnabled)
        use_custom_radio.toggled.connect(self._env_name_edit.setEnabled)
        use_custom_radio.toggled.connect(self._env_value_edit.setEnabled)
        use_custom_radio.toggled.connect(add_btn.setEnabled)
        use_custom_radio.toggled.connect(remove_btn.setEnabled)
        use_custom_radio.toggled.connect(clear_btn.setEnabled)
        
        add_btn.clicked.connect(add_env)
        remove_btn.clicked.connect(remove_env)
        clear_btn.clicked.connect(clear_env)
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _show_file_plugins_settings(self, task_id: str):
        """显示文件级别的插件设置对话框（使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QListWidget, QListWidgetItem, QRadioButton, QButtonGroup, QFileDialog
        
        info = self._file_info[task_id]
        current_plugins = info.get('custom_plugins', [])
        use_custom = info.get('use_custom_plugins', False)
        file_name = os.path.basename(info['file_path'])
        
        dialog = QDialog(self)
        dialog.setWindowTitle(f"设置插件 - {file_name}")
        dialog.resize(500, 400)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"设置插件 - {file_name}"))
        
        radio_layout = QHBoxLayout()
        self._plugin_radio_group = QButtonGroup(dialog)
        
        use_global_radio = QRadioButton("使用全局插件")
        use_global_radio.setChecked(not use_custom)
        self._plugin_radio_group.addButton(use_global_radio, 0)
        radio_layout.addWidget(use_global_radio)
        
        use_custom_radio = QRadioButton("使用自定义插件")
        use_custom_radio.setChecked(use_custom)
        self._plugin_radio_group.addButton(use_custom_radio, 1)
        radio_layout.addWidget(use_custom_radio)
        
        layout.addLayout(radio_layout)
        
        self._plugin_list = QListWidget()
        for plugin in current_plugins:
            QListWidgetItem(plugin, self._plugin_list)
        self._plugin_list.setEnabled(use_custom)
        layout.addWidget(self._plugin_list)
        
        input_layout = QHBoxLayout()
        self._plugin_edit = QLineEdit()
        self._plugin_edit.setPlaceholderText("输入插件路径、模块文件或名称...")
        self._plugin_edit.setEnabled(use_custom)
        input_layout.addWidget(self._plugin_edit)
        
        add_btn = QPushButton("添加")
        add_btn.setEnabled(use_custom)
        input_layout.addWidget(add_btn)
        layout.addLayout(input_layout)
        
        btn_layout = QHBoxLayout()
        remove_btn = QPushButton("删除选中")
        remove_btn.setEnabled(use_custom)
        clear_btn = QPushButton("清空")
        clear_btn.setEnabled(use_custom)
        import_btn = QPushButton("从文件导入")
        import_btn.setEnabled(use_custom)
        btn_layout.addWidget(remove_btn)
        btn_layout.addWidget(clear_btn)
        btn_layout.addWidget(import_btn)
        btn_layout.addStretch()
        cancel_btn = QPushButton("取消")
        apply_btn = QPushButton("应用")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        
        def add_plugin():
            plugin = self._plugin_edit.text().strip()
            if plugin:
                existing = [self._plugin_list.item(i).text() for i in range(self._plugin_list.count())]
                if plugin not in existing:
                    QListWidgetItem(plugin, self._plugin_list)
                    self._plugin_edit.clear()
        
        def remove_plugin():
            for item in reversed(self._plugin_list.selectedItems()):
                self._plugin_list.takeItem(self._plugin_list.row(item))
        
        def clear_plugins():
            self._plugin_list.clear()
        
        def import_plugins():
            files, _ = QFileDialog.getOpenFileNames(
                dialog, "选择插件文件", "", "插件文件 (*.mll *.mod);;所有文件 (*.*)"
            )
            for file in files:
                existing = [self._plugin_list.item(i).text() for i in range(self._plugin_list.count())]
                if file not in existing:
                    QListWidgetItem(file, self._plugin_list)
        
        def on_apply():
            use_custom = self._plugin_radio_group.checkedId() == 1
            plugins = []
            for i in range(self._plugin_list.count()):
                plugins.append(self._plugin_list.item(i).text())
            
            info['use_custom_plugins'] = use_custom
            info['custom_plugins'] = plugins if use_custom else []
            
            if use_custom and plugins:
                self._file_list_manager.set_file_setting(task_id, 'custom_plugins', plugins)
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_plugins')
            
            self._log(f"已设置文件 {file_name} 的插件 ({len(plugins)} 个)", "SUCCESS")
            dialog.accept()
        
        use_custom_radio.toggled.connect(self._plugin_list.setEnabled)
        use_custom_radio.toggled.connect(self._plugin_edit.setEnabled)
        use_custom_radio.toggled.connect(add_btn.setEnabled)
        use_custom_radio.toggled.connect(remove_btn.setEnabled)
        use_custom_radio.toggled.connect(clear_btn.setEnabled)
        use_custom_radio.toggled.connect(import_btn.setEnabled)
        
        add_btn.clicked.connect(add_plugin)
        remove_btn.clicked.connect(remove_plugin)
        clear_btn.clicked.connect(clear_plugins)
        import_btn.clicked.connect(import_plugins)
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _show_file_template_settings(self, task_id: str):
        """显示文件级别的输出路径模板设置对话框（使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QLineEdit, QRadioButton, QButtonGroup, QCheckBox
        
        info = self._file_info[task_id]
        current_template = info.get('custom_output_template', '')
        current_enabled = info.get('custom_template_enabled', False)
        use_custom = info.get('use_custom_template', False)
        file_name = os.path.basename(info['file_path'])
        
        dialog = QDialog(self)
        dialog.setWindowTitle(f"设置输出路径模板 - {file_name}")
        dialog.resize(500, 200)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"设置输出路径模板 - {file_name}"))
        
        radio_layout = QHBoxLayout()
        self._template_radio_group = QButtonGroup(dialog)
        
        use_global_radio = QRadioButton("使用全局模板")
        use_global_radio.setChecked(not use_custom)
        self._template_radio_group.addButton(use_global_radio, 0)
        radio_layout.addWidget(use_global_radio)
        
        use_custom_radio = QRadioButton("使用自定义模板")
        use_custom_radio.setChecked(use_custom)
        self._template_radio_group.addButton(use_custom_radio, 1)
        radio_layout.addWidget(use_custom_radio)
        
        layout.addLayout(radio_layout)
        
        template_layout = QHBoxLayout()
        template_layout.addWidget(QLabel("模板:"))
        self._template_edit = QLineEdit()
        self._template_edit.setText(current_template)
        self._template_edit.setPlaceholderText("例如: {parent}/output")
        self._template_edit.setEnabled(use_custom)
        template_layout.addWidget(self._template_edit, 1)
        layout.addLayout(template_layout)
        
        self._template_enabled_check = QCheckBox("启用模板")
        self._template_enabled_check.setChecked(current_enabled)
        self._template_enabled_check.setEnabled(use_custom)
        layout.addWidget(self._template_enabled_check)
        
        tip_label = QLabel("💡 可用变量: {dir} 目录名, {parent} 父目录名, {name} 文件名(不含扩展名)")
        tip_label.setStyleSheet("color: gray; font-size: 11px;")
        layout.addWidget(tip_label)
        
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        cancel_btn = QPushButton("取消")
        apply_btn = QPushButton("应用")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        
        def on_apply():
            use_custom = self._template_radio_group.checkedId() == 1
            template = self._template_edit.text().strip()
            enabled = self._template_enabled_check.isChecked()
            
            info['use_custom_template'] = use_custom
            info['custom_output_template'] = template if use_custom else ''
            info['custom_template_enabled'] = enabled if use_custom else False
            
            if use_custom and template:
                self._file_list_manager.set_file_setting(task_id, 'custom_output_template', template)
                self._file_list_manager.set_file_setting(task_id, 'custom_template_enabled', enabled)
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_output_template')
                self._file_list_manager.clear_file_setting(task_id, 'custom_template_enabled')
            
            self._log(f"已设置文件 {file_name} 的输出路径模板", "SUCCESS")
            dialog.accept()
        
        use_custom_radio.toggled.connect(self._template_edit.setEnabled)
        use_custom_radio.toggled.connect(self._template_enabled_check.setEnabled)
        
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _on_delete_selected_files(self):
        """处理 Delete 键删除选中的文件"""
        try:
            selected_items = self._file_tree.selectedItems()
            if not selected_items:
                return
            
            # 只处理顶级节点（文件节点），忽略子节点（渲染层节点）
            file_items = [item for item in selected_items if item.parent() is None]
            if not file_items:
                return
            
            # 渲染中时禁止删除
            if self._is_rendering:
                return
            
            # 获取要删除的 task_id 列表
            task_ids = []
            for item in file_items:
                task_id = item.data(0, Qt.UserRole)
                if task_id in self._file_info:
                    task_ids.append(task_id)
            
            if not task_ids:
                return
            
            # 获取显示名称用于确认对话框
            display_names = []
            for task_id in task_ids:
                if task_id in self._file_info:
                    file_name = os.path.basename(self._file_info[task_id].get('file_path', ''))
                    display_names.append(file_name)
            
            # 确认删除
            if len(task_ids) == 1:
                reply = QMessageBox.question(
                    self,
                    "确认删除",
                    f"确定要删除文件 '{display_names[0]}' 吗？",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No
                )
            else:
                reply = QMessageBox.question(
                    self,
                    "确认删除",
                    f"确定要删除选中的 {len(task_ids)} 个文件吗？",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No
                )
            
            if reply != QMessageBox.Yes:
                return
            
            # 调用无确认版本执行删除
            self._delete_files_no_confirm(task_ids)
            
            self._log(f"已删除 {len(task_ids)} 个文件", "INFO")
        except Exception as e:
            self._log(f"删除文件时出错: {str(e)}", "ERROR")

    def _on_item_double_clicked(self, item, column):
        """处理双击事件，打开设置对话框"""
        if item.parent() is None:
            task_id = item.data(0, Qt.UserRole)
            if task_id in self._pending_layer_previews:
                self._open_pending_layer_preview(task_id)
                return
        parent = item.parent()
        
        if parent is not None:
            # 渲染层节点 - 双击层名称列打开设置
            if column == 2:
                layer_name = item.data(2, Qt.UserRole) or item.text(2).strip()
                if layer_name:
                    # 从父节点获取唯一的 task_id
                    task_id = parent.data(0, Qt.UserRole)
                    if task_id and task_id in self._file_info:
                        self._show_render_layer_settings(task_id)
            return
        else:
            # 文件节点
            if column == 1:
                # 双击文件名：如果有子节点（渲染层），切换展开/收起
                if item.childCount() > 0:
                    item.setExpanded(not item.isExpanded())
                    return
            elif column == 2:
                # 点击了"渲染层"列（使用 task_id）
                task_id = item.data(0, Qt.UserRole)
                if task_id and task_id in self._file_info:
                    self._show_render_layer_settings(task_id)
            elif column == 7:
                # 点击了"摄像机"列（使用 task_id）
                task_id = item.data(0, Qt.UserRole)
                if task_id and task_id in self._file_info:
                    self._show_camera_settings(task_id)
            elif column == 8:
                # 点击了"渲染器"列（使用 task_id）
                task_id = item.data(0, Qt.UserRole)
                if task_id and task_id in self._file_info:
                    self._show_renderer_settings(task_id)
            elif column == 9:
                # 点击了"输出路径"列（使用 task_id）
                task_id = item.data(0, Qt.UserRole)
                if task_id and task_id in self._file_info:
                    self._show_output_path_settings(task_id)
            # 列 3-6 (起始帧/结束帧/步长/总帧数) 由 mouseDoubleClickEvent 直接编辑

    def _on_frame_column_double_clicked(self, task_id: str):
        """双击帧数列：待确认的镜头先打开渲染层预览确认框"""
        if task_id in self._pending_layer_previews:
            self._open_pending_layer_preview(task_id)
            return
        self._show_frame_range_settings(task_id)

    def _show_frame_range_settings(self, task_id: str):
        """显示帧范围设置对话框（双击帧数列时弹出，使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QLineEdit, QCheckBox, QSpinBox
        
        info = self._file_info.get(task_id)
        if not info:
            return
        
        file_name = os.path.basename(info['file_path'])
        
        default_start = ''
        default_end = ''
        default_by = 1
        default_seq = ''
        
        dialog = QDialog(self)
        dialog.setWindowTitle(f"设置帧范围 - {file_name}")
        dialog.resize(420, 380)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"设置帧范围 - {file_name}"))
        
        # 获取帧数按钮
        fetch_btn = QPushButton(" 从场景文件获取帧数范围")
        fetch_btn.setStyleSheet("QPushButton { background-color: #4CAF50; color: white; padding: 8px; font-weight: bold; }")
        layout.addWidget(fetch_btn)
        
        # 起始帧
        start_layout = QHBoxLayout()
        start_layout.addWidget(QLabel("起始帧:"))
        start_edit = QLineEdit(str(default_start))
        start_layout.addWidget(start_edit, 1)
        layout.addLayout(start_layout)
        
        # 结束帧
        end_layout = QHBoxLayout()
        end_layout.addWidget(QLabel("结束帧:"))
        end_edit = QLineEdit(str(default_end))
        end_layout.addWidget(end_edit, 1)
        layout.addLayout(end_layout)
        
        # 步长
        by_layout = QHBoxLayout()
        by_layout.addWidget(QLabel("步长:"))
        by_edit = QLineEdit(str(default_by))
        by_layout.addWidget(by_edit, 1)
        layout.addLayout(by_layout)
        
        # 间断帧（Arnold -seq）
        seq_layout = QHBoxLayout()
        seq_layout.addWidget(QLabel("间断帧:"))
        seq_edit = QLineEdit(str(default_seq))
        seq_edit.setPlaceholderText("例如: 1 2 3 4 或 1-10,35-40,50-101（仅 Arnold 支持）")
        seq_layout.addWidget(seq_edit, 1)
        layout.addLayout(seq_layout)
        
        # 优先帧
        priority_frames_layout = QHBoxLayout()
        priority_frames_layout.addWidget(QLabel("优先帧:"))
        priority_frames_edit = QLineEdit("")
        priority_frames_edit.setPlaceholderText("例如: 1 5 10 15（空格分隔，这些帧会优先渲染）")
        priority_frames_layout.addWidget(priority_frames_edit, 1)
        layout.addLayout(priority_frames_layout)

        # 分帧渲染（按镜头设置）：按帧拆分为独立任务，配合并行渲染提速
        split_layout = QHBoxLayout()
        frame_split_check = QCheckBox("分帧渲染（按帧拆分为独立任务）")
        frame_split_check.setChecked(bool(info.get('frame_split_enabled', False)))
        split_layout.addWidget(frame_split_check)
        split_layout.addWidget(QLabel("每任务帧数:"))
        frame_split_spin = QSpinBox()
        frame_split_spin.setRange(1, 99999)
        frame_split_spin.setValue(max(1, int(info.get('frame_split_size', 1) or 1)))
        frame_split_spin.setEnabled(frame_split_check.isChecked())
        frame_split_spin.setFixedWidth(60)
        frame_split_check.stateChanged.connect(
            lambda state: frame_split_spin.setEnabled(state == 2))
        split_layout.addWidget(frame_split_spin)
        split_layout.addStretch(1)
        layout.addLayout(split_layout)

        split_tip_label = QLabel("💡 启用后每个镜头按帧拆成多个任务并行渲染，镜头行内显示聚合进度（需开启并行渲染）")
        split_tip_label.setStyleSheet("QLabel { color: #888; font-size: 11px; }")
        split_tip_label.setWordWrap(True)
        layout.addWidget(split_tip_label)

        # 项目路径（-proj）
        proj_layout = QHBoxLayout()
        proj_layout.addWidget(QLabel("项目路径:"))
        proj_edit = QLineEdit("")
        proj_edit.setPlaceholderText("例如: D:/projects/shot01（Maya 项目路径）")
        proj_layout.addWidget(proj_edit, 1)
        layout.addLayout(proj_layout)
        
        # 提示
        tip_label = QLabel("💡 使用间断帧时，起始帧/结束帧/步长将被忽略；步长可填 0.5 等小数，输出会按官网场渲染流程从 1 连续整数编号")
        tip_label.setStyleSheet("QLabel { color: #888; font-size: 11px; }")
        layout.addWidget(tip_label)
        
        priority_tip_label = QLabel("💡 优先帧会先渲染，然后再渲染剩余帧")
        priority_tip_label.setStyleSheet("QLabel { color: #888; font-size: 11px; }")
        layout.addWidget(priority_tip_label)
        
        proj_tip_label = QLabel("💡 项目路径用于指定 Maya 项目，渲染器会使用该路径下的资源")
        proj_tip_label.setStyleSheet("QLabel { color: #888; font-size: 11px; }")
        layout.addWidget(proj_tip_label)
        
        # 按钮
        btn_layout = QHBoxLayout()
        apply_btn = QPushButton("应用")
        cancel_btn = QPushButton("取消")
        btn_layout.addWidget(apply_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)
        
        # 获取帧数功能（后台解析，避免 mayapy 启动期间对话框卡死）
        def fetch_frames():
            fetch_btn.setEnabled(False)
            self._log("正在解析帧范围: {}".format(file_name), "INFO")

            def on_parsed(_path, _layers, settings):
                fetch_btn.setEnabled(True)

                # 解析出来的帧是浮点数（101.0），直接 str 会填成 "101.0"，
                # 应用时按整数解析会失败；整数值统一按整数显示
                def frame_text(value):
                    if value is None or value == '':
                        return ''
                    try:
                        number = float(value)
                    except (TypeError, ValueError):
                        return str(value)
                    return str(int(number)) if number == int(number) else str(number)

                start_edit.setText(frame_text(settings.get('start_frame')))
                end_edit.setText(frame_text(settings.get('end_frame')))

            def on_failed(_path, error):
                fetch_btn.setEnabled(True)
                self._log(f"获取帧数失败 {file_name}: {error}", "ERROR")
                QMessageBox.warning(dialog, "错误", f"获取帧数失败:\n{error}")

            self._run_scene_parse(info['file_path'], on_parsed, on_failed)
        
        fetch_btn.clicked.connect(fetch_frames)
        
        def on_apply():
            try:
                start_text = start_edit.text().strip()
                end_text = end_edit.text().strip()
                by_text = by_edit.text().strip()
                seq_text = seq_edit.text().strip()
                priority_text = priority_frames_edit.text().strip()
                proj_text = proj_edit.text().strip()
                frame_split_enabled = frame_split_check.isChecked()
                frame_split_size = int(frame_split_spin.value())
                
                # 解析间断帧（支持高级帧段格式）
                seq_frames = None
                if seq_text:
                    try:
                        seq_frames = self._parse_frame_ranges(seq_text)
                        if not seq_frames:
                            seq_frames = None
                    except ValueError as e:
                        QMessageBox.warning(dialog, "错误", f"间断帧格式无效: {str(e)}")
                        return
                
                # 解析优先帧
                priority_frames = None
                if priority_text:
                    try:
                        priority_frames = [frame_number(f.strip()) for f in priority_text.split() if f.strip()]
                        if not priority_frames:
                            priority_frames = None
                    except ValueError:
                        QMessageBox.warning(dialog, "错误", "优先帧格式无效，请输入空格分隔的帧号")
                        return

                start_frame = frame_number(start_text) if start_text else None
                end_frame = frame_number(end_text) if end_text else None
                by_frame = frame_number(by_text or 1)
                if by_frame <= 0:
                    QMessageBox.warning(dialog, "错误", "采样步长必须大于 0")
                    return

                if start_frame is not None and end_frame is not None and start_frame > end_frame:
                    QMessageBox.warning(dialog, "错误", "起始帧不能大于结束帧")
                    return
                
                if seq_frames:
                    total_frames = len(seq_frames)
                elif start_frame is None or end_frame is None:
                    total_frames = None
                else:
                    total_frames = len(sample_frames(start_frame, end_frame, by_frame)) if by_frame > 0 else None
                
                self._log(f"on_apply: layers={info['layers']}", "DEBUG")
                
                # 清除所有渲染层的旧优先帧设置，避免旧设置残留
                for layer_name in list(info['layer_frames'].keys()):
                    info['layer_frames'][layer_name]['priority_frames'] = None
                
                # 更新所有渲染层的帧范围
                # 只有当用户明确输入了有效的起止帧时才更新，避免空输入清空已有帧数据
                has_frame_input = start_frame is not None and end_frame is not None
                
                if info['layers']:
                    for layer_name in info['layers']:
                        if not has_frame_input:
                            current = info['layer_frames'].setdefault(layer_name, {})
                            if seq_frames:
                                current['total_frames'] = len(seq_frames)
                            current['priority_frames'] = priority_frames
                            current['seq_frames'] = seq_frames
                            if proj_text:
                                current['project_path'] = proj_text
                            continue
                        info['layer_frames'][layer_name] = {
                            'start_frame': start_frame,
                            'end_frame': end_frame,
                            'by_frame': by_frame,
                            'seq_frames': seq_frames,
                            'priority_frames': priority_frames,
                            'project_path': proj_text if proj_text else None,
                            'total_frames': total_frames
                        }
                else:
                    # 没有层列表时，使用空字符串作为键存储帧范围
                    if has_frame_input:
                        info['layer_frames'][''] = {
                            'start_frame': start_frame,
                            'end_frame': end_frame,
                            'by_frame': by_frame,
                            'seq_frames': seq_frames,
                            'priority_frames': priority_frames,
                            'project_path': proj_text if proj_text else None,
                            'total_frames': total_frames
                        }
                    elif seq_frames or priority_frames:
                        # 即使没有起止帧，也保存间断帧和优先帧
                        info['layer_frames'][''] = {
                            'start_frame': '',
                            'end_frame': '',
                            'by_frame': by_frame,
                            'seq_frames': seq_frames,
                            'priority_frames': priority_frames,
                            'project_path': proj_text if proj_text else None,
                            'total_frames': total_frames
                        }
                
                # 帧范围已改变，撤销该任务之前记录的层完成勾选
                self._invalidate_completed_layers(task_id)
                # 更新显示
                self._update_file_display(task_id)
                # 强制刷新树控件显示
                self._file_tree.viewport().update()
                
                # 保存到 file_list.json（使用 task_id）
                self._file_list_manager.set_file_setting(task_id, 'layer_frames', info['layer_frames'])
                self._file_list_manager.set_file_setting(task_id, 'layers', info['layers'])
                info['frame_split_enabled'] = frame_split_enabled
                info['frame_split_size'] = frame_split_size
                self._file_list_manager.set_file_setting(task_id, 'frame_split_enabled', frame_split_enabled)
                self._file_list_manager.set_file_setting(task_id, 'frame_split_size', frame_split_size)
                self._file_list_manager.save()
                
                dialog.accept()
            except (ValueError, TypeError) as e:
                QMessageBox.warning(
                    dialog, "错误",
                    "输入无效：起始帧、结束帧、步长都需要是数字\n（{}）".format(str(e))
                )
        
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _parse_frame_ranges(self, text: str) -> list:
        """解析高级帧段格式，支持：
        - 空格分隔的单个帧号：1 5 10 15
        - 范围格式：1-10,35-40,50-101
        - 混合格式：1 5 10-20,30-40
        返回排序后的帧号列表
        """
        frames = set()
        
        # 单独的连字符可带空格，紧贴数字的前置负号属于帧号。
        text = re.sub(r'(?<=\d)\s*-\s+(?=-?\d)', '-', text)
        for part in re.split(r'[,\s]+', text.strip()):
            if not part:
                continue
            match = re.fullmatch(r'([+-]?\d+(?:\.\d+)?)(?:-([+-]?\d+(?:\.\d+)?))?', part)
            if not match:
                raise ValueError(f"帧段格式无效: {part}")
            start = frame_number(match[1])
            end = frame_number(match[2]) if match[2] else start
            if start > end:
                raise ValueError(f"范围起始帧 {start} 不能大于结束帧 {end}")
            frames.update(sample_frames(start, end, 1))
        return sorted(frames)

    @staticmethod
    def _format_fps(value) -> str:
        """帧率显示：24 / 25 / 23.976，空值不显示"""
        try:
            fps = float(value)
        except (TypeError, ValueError):
            return ''
        if fps <= 0:
            return ''
        return '%g' % fps

    def _get_frame_display_text(self, layer_frames: dict) -> tuple:
        """获取帧显示文本：(起始帧列, 结束帧列, 步长列, 总帧数列)"""
        seq_frames = layer_frames.get('seq_frames')
        priority_frames = layer_frames.get('priority_frames')
        
        if seq_frames:
            # 间断帧模式：起始帧列显示间断帧，其他列为空
            seq_text = ', '.join(str(f) for f in seq_frames)
            return (seq_text, '-', '-', str(len(seq_frames)))
        elif priority_frames:
            # 优先帧模式：起始帧列显示优先帧
            priority_text = ', '.join(str(f) for f in priority_frames)
            
            # 如果有完整的帧范围（start_frame 和 end_frame），就优先用完整帧范围的总帧数
            # 只有在没有完整帧范围时，才用优先帧数量作为总帧数
            sf = layer_frames.get('start_frame', None)
            ef = layer_frames.get('end_frame', None)
            tf = layer_frames.get('total_frames', None)
            bf = layer_frames.get('by_frame', 1.0)
            
            # 先尝试用 total_frames
            tf_value = None
            if tf is not None and tf != '' and tf != 'None':
                try:
                    tf_value = int(tf)
                except (ValueError, TypeError):
                    tf_value = None
            
            # 如果 total_frames 无效，但有 start 和 end，就计算
            if (tf_value is None or tf_value <= 0) and sf is not None and sf != '' and ef is not None and ef != '':
                try:
                    sf_v = float(sf)
                    ef_v = float(ef)
                    bf_v = 1.0
                    if bf is not None and bf != '':
                        bf_v = float(bf)
                    if ef_v >= sf_v and bf_v > 0:
                        tf_value = int((ef_v - sf_v) / bf_v) + 1
                except (ValueError, TypeError):
                    pass
            
            # 如果还是没有，才用优先帧数量
            if tf_value is None or tf_value <= 0:
                tf_value = len(priority_frames)
            
            # 优先帧模式：结束帧和步长为空，总帧数显示正确的完整帧数量（或优先帧数量）
            return (f"优先:{priority_text}", '-', '-', str(tf_value))
        else:
            # 普通帧模式
            sf = layer_frames.get('start_frame', '')
            ef = layer_frames.get('end_frame', '')
            bf = layer_frames.get('by_frame', '')
            tf = layer_frames.get('total_frames', '')
            # 只做显示转换，不做验证清空（验证在保存时处理）
            return (str(sf) if sf not in (None, '') else '',
                    str(ef) if ef not in (None, '') else '',
                    str(bf) if bf not in (None, '') else '',
                    str(tf) if tf not in (None, '') else '')

    def _update_file_display(self, file_name: str):
        """更新单个文件在树控件中的显示"""
        if file_name not in self._file_info:
            self._log(f"_update_file_display: {file_name} not in _file_info", "DEBUG")
            return
        
        self._file_tree.blockSignals(True)
        info = self._file_info[file_name]
        
        found = False
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id == file_name:
                found = True
                # 更新渲染层、帧范围等信息
                if info['layers']:
                    file_item.setText(2, ', '.join(info['layers']))
                    # 计算所有渲染层的总帧数总和
                    total_frames_sum = 0
                    has_valid_frame = False
                    for layer in info['layers']:
                        layer_frames = info['layer_frames'].get(layer, {})
                        sf = layer_frames.get('start_frame')
                        ef = layer_frames.get('end_frame')
                        tf = layer_frames.get('total_frames', 0)
                        sf_v, ef_v = None, None
                        try:
                            sf_v = float(sf) if sf not in (None, '') else None
                            ef_v = float(ef) if ef not in (None, '') else None
                        except (ValueError, TypeError):
                            pass
                        if sf_v is not None and ef_v is not None and ef_v >= sf_v:
                            has_valid_frame = True
                            if tf:
                                try:
                                    total_frames_sum += int(tf)
                                except (ValueError, TypeError):
                                    pass
                    # 显示第一个层的帧范围，但总帧数显示所有层的总和
                    first_layer = info['layers'][0]
                    first_frames = info['layer_frames'].get(first_layer, {})
                    self._log(f"Updating file {file_name}: layers={info['layers']}, first_frames={first_frames}", "DEBUG")
                    sf, ef, bf, _ = self._get_frame_display_text(first_frames)
                    file_item.setText(3, sf)
                    file_item.setText(4, ef)
                    file_item.setText(5, bf)
                    file_item.setText(6, str(total_frames_sum) if has_valid_frame else '')
                elif info['layer_frames']:
                    # 如果没有层但有帧数据，显示第一层的帧范围
                    if info['layer_frames']:
                        first_layer_key = next(iter(info['layer_frames'].keys()), None)
                        if first_layer_key is not None:
                            first_frames = info['layer_frames'][first_layer_key]
                            sf, ef, bf, tf = self._get_frame_display_text(first_frames)
                            file_item.setText(3, sf)
                            file_item.setText(4, ef)
                            file_item.setText(5, bf)
                            file_item.setText(6, tf)
                else:
                    file_item.setText(2, '')
                    file_item.setText(3, '')
                    file_item.setText(4, '')
                    file_item.setText(5, '')
                    file_item.setText(6, '')
                # 摄像机和渲染器
                file_item.setText(7, info['camera'])
                file_item.setText(8, info['renderer'] or '')
                # 更新输出路径
                if info.get('use_custom_output', False) and info.get('custom_output_path'):
                    file_item.setText(9, info['custom_output_path'])
                else:
                    file_item.setText(9, '全局')
                
                # 更新子节点（渲染层）的帧数据
                for j in range(file_item.childCount()):
                    child = file_item.child(j)
                    layer_name = child.data(2, Qt.UserRole) or child.text(2).strip()
                    if layer_name in info['layer_frames']:
                        lf = info['layer_frames'][layer_name]
                        sf, ef, bf, tf = self._get_frame_display_text(lf)
                        child.setText(3, sf)
                        child.setText(4, ef)
                        child.setText(5, bf)
                        child.setText(6, tf)
                break
        
        if not found:
            self._log(f"_update_file_display: {file_name} NOT FOUND in tree. item_count={self._file_tree.topLevelItemCount()}", "DEBUG")
            for i in range(self._file_tree.topLevelItemCount()):
                item = self._file_tree.topLevelItem(i)
                self._log(f"  Item {i}: task_id={item.data(0, Qt.UserRole)}, text={item.text(1)}", "DEBUG")
        
        self._file_tree.blockSignals(False)
        
        # 保存到 file_list.json（使用 task_id）
        self._file_list_manager.set_file_setting(file_name, 'layer_frames', info['layer_frames'])
        self._file_list_manager.save()
    
    def _show_renderer_settings(self, task_id: str):
        """显示渲染器设置对话框（使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QComboBox
        
        info = self._file_info[task_id]
        file_name = os.path.basename(info['file_path'])
        current_renderer = info['renderer']
        
        dialog = QDialog(self)
        dialog.setWindowTitle(f"设置渲染器 - {file_name}")
        dialog.resize(300, 120)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"设置渲染器 - {file_name}"))
        
        # 渲染器选择
        renderer_layout = QHBoxLayout()
        renderer_layout.addWidget(QLabel("渲染器:"))
        renderer_combo = QComboBox()
        renderer_combo.addItems([
            "Maya Software",
            "Pencil+ 4 Line",
            "Arnold",
            "Redshift",
            "V-Ray",
            "Octane",
            "Maya Hardware",
            "Maya Hardware 2.0",
            "RenderMan",
            "Mental Ray",
            "IRay",
            "FinalRender",
        ])
        if current_renderer and current_renderer != "file_parser":
            idx = renderer_combo.findText(current_renderer)
            if idx >= 0:
                renderer_combo.setCurrentIndex(idx)
        renderer_layout.addWidget(renderer_combo, 1)
        layout.addLayout(renderer_layout)
        
        # 按钮
        btn_layout = QHBoxLayout()
        apply_btn = QPushButton("应用")
        cancel_btn = QPushButton("取消")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        
        def on_apply():
            selected_renderer = renderer_combo.currentText()
            info['renderer'] = selected_renderer
            
            # 更新UI显示
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(8, selected_renderer)
                    break
            
            dialog.accept()
        
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _clear_file_renderer(self, task_id: str):
        """清除文件的渲染器设置，恢复为按文件解析（使用唯一 task_id）"""
        if task_id in self._file_info:
            self._file_info[task_id]['renderer'] = None
            
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(8, '')
                    break

    def _batch_clear_renderer(self, file_names: list):
        """批量清除多个文件的渲染器设置"""
        for fn in file_names:
            self._clear_file_renderer(fn)

    def _clear_file_all_settings(self, task_id: str):
        """清除文件的所有自定义设置，恢复为默认状态（使用唯一 task_id）"""
        if task_id in self._file_info:
            info = self._file_info[task_id]
            file_name = os.path.basename(info['file_path'])
            
            # 清除渲染层和帧范围
            info['layers'] = []
            info['layer_frames'] = {}
            info['completed_layers'] = []
            
            # 清除摄像机
            info['camera'] = ''

            # 清除渲染器
            info['renderer'] = None

            # 清除自定义输出路径
            info['use_custom_output'] = False
            info['custom_output_path'] = ''
            
            # 清除自定义环境变量
            info['use_custom_env_vars'] = False
            info['custom_env_vars'] = []
            
            # 清除自定义插件
            info['use_custom_plugins'] = False
            info['custom_plugins'] = []
            
            # 清除自定义输出路径模板
            info['use_custom_template'] = False
            info['custom_output_template'] = ''
            info['custom_template_enabled'] = False
            
            # 清除跳过已存在帧设置
            info['skip_existing_frames'] = False
            info['skip_renderer'] = None
            info['skip_compatible_mode'] = None
            
            # 清除项目预设设置，恢复为无预设
            self._set_file_preset(task_id, None)
            # 设置无预设标记，保存到 file_list.json（使用 task_id）
            self._file_list_manager.set_no_preset_flag(task_id)
            
            # 更新UI显示
            self._file_tree.blockSignals(True)
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    # 清空所有列
                    file_item.setText(2, '')
                    file_item.setText(3, '')
                    file_item.setText(4, '')
                    file_item.setText(5, '')
                    file_item.setText(6, '')
                    file_item.setText(7, '')
                    file_item.setText(8, '')
                    file_item.setText(9, '全局')
                    # 移除渲染层子节点
                    while file_item.childCount() > 0:
                        file_item.takeChild(0)
                    break
            self._file_tree.blockSignals(False)
            
            # 保存到配置（使用 task_id）
            self._file_list_manager.clear_file_setting(task_id, 'layers')
            self._file_list_manager.clear_file_setting(task_id, 'layer_frames')
            self._file_list_manager.clear_file_setting(task_id, 'completed_layers')
            self._file_list_manager.clear_file_setting(task_id, 'camera')
            self._file_list_manager.clear_file_setting(task_id, 'cameras')
            self._file_list_manager.clear_file_setting(task_id, 'renderer')
            self._file_list_manager.clear_file_setting(task_id, 'custom_output_path')
            self._file_list_manager.clear_file_setting(task_id, 'custom_env_vars')
            self._file_list_manager.clear_file_setting(task_id, 'custom_plugins')
            self._file_list_manager.clear_file_setting(task_id, 'custom_output_template')
            self._file_list_manager.clear_file_setting(task_id, 'custom_template_enabled')
            self._file_list_manager.clear_file_setting(task_id, 'skip_existing_frames')
            self._file_list_manager.clear_file_setting(task_id, 'skip_renderer')
            self._file_list_manager.clear_file_setting(task_id, 'skip_compatible_mode')
            # 立即保存到文件
            self._file_list_manager.save()

    def _batch_clear_all_settings(self, file_names: list):
        """批量清除多个文件的所有设置"""
        for fn in file_names:
            self._clear_file_all_settings(fn)

    def _show_camera_settings(self, task_id: str, _parsed: bool = False):
        """显示摄像机设置对话框（使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QComboBox
        
        info = self._file_info[task_id]
        file_name = os.path.basename(info['file_path'])
        current_camera = info.get('camera', '')
        cameras = info.get('cameras', [])
        
        # 如果未解析文件，先在后台解析（同步会卡死界面）
        if not cameras and not _parsed:
            self._log("正在解析文件以获取摄像机: {}".format(file_name), "INFO")

            def on_parsed(_path, _layers, settings):
                # 只更新摄像机相关信息，不影响其他设置
                info['cameras'] = settings.get('cameras', [])
                self._log("已解析摄像机: {}, 摄像机列表: {}".format(
                    file_name, ', '.join(info['cameras'])), "SUCCESS")
                # 结果已写入 info，带标志重新进入本方法弹对话框
                self._show_camera_settings(task_id, True)

            def on_failed(_path, error):
                self._log("解析文件失败 {}: {}".format(file_name, error), "ERROR")

            self._run_scene_parse(info['file_path'], on_parsed, on_failed)
            return
        
        # 创建对话框
        dialog = QDialog(self)
        dialog.setWindowTitle(f"选择摄像机 - {file_name}")
        dialog.resize(350, 120)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel(f"选择摄像机 - {file_name}"))
        
        camera_layout = QHBoxLayout()
        camera_layout.addWidget(QLabel("摄像机:"))
        camera_combo = QComboBox()
        camera_combo.setEditable(True)
        camera_combo.addItems(cameras)
        
        # 设置当前选中的摄像机
        if current_camera:
            idx = camera_combo.findText(current_camera)
            if idx >= 0:
                camera_combo.setCurrentIndex(idx)
        
        camera_layout.addWidget(camera_combo, 1)
        layout.addLayout(camera_layout)
        
        btn_layout = QHBoxLayout()
        apply_btn = QPushButton("应用")
        cancel_btn = QPushButton("取消")
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(apply_btn)
        layout.addLayout(btn_layout)
        
        def on_apply():
            selected_camera = camera_combo.currentText()
            info['camera'] = selected_camera
            
            # 立即保存相机设置（使用 task_id）
            self._file_list_manager.set_file_setting(task_id, 'camera', selected_camera)
            
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(7, selected_camera)
                    break
            
            dialog.accept()
        
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _clear_file_camera(self, task_id: str):
        """清除文件的摄像机设置，恢复为默认（使用唯一 task_id）"""
        if task_id in self._file_info:
            self._file_info[task_id]['camera'] = ''
            
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(7, '')
                    break

    def _batch_clear_camera(self, file_names: list):
        """批量清除多个文件的摄像机设置"""
        for fn in file_names:
            self._clear_file_camera(fn)

    def _clear_file_layers(self, task_id: str):
        """清除文件的渲染层设置，恢复为默认状态（使用唯一 task_id）"""
        if task_id in self._file_info:
            info = self._file_info[task_id]
            file_name = os.path.basename(info['file_path'])
            
            # 清除渲染层和帧范围
            info['layers'] = []
            info['layer_frames'] = {}
            info['completed_layers'] = []
            
            # 更新UI显示
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    # 清空渲染层和帧相关列
                    file_item.setText(2, '')
                    file_item.setText(3, '')
                    file_item.setText(4, '')
                    file_item.setText(5, '')
                    file_item.setText(6, '')
                    # 移除渲染层子节点
                    while file_item.childCount() > 0:
                        file_item.takeChild(0)
                    break
            
            # 保存到配置（使用 task_id）
            self._file_list_manager.clear_file_setting(task_id, 'layers')
            self._file_list_manager.clear_file_setting(task_id, 'layer_frames')
            self._file_list_manager.clear_file_setting(task_id, 'completed_layers')
            self._file_list_manager.save()
            if task_id in self._pending_layer_previews:
                self._pending_layer_previews.pop(task_id, None)
                self._expand_after_parse.discard(task_id)
                if info.get('status') == RenderStatus.PENDING_CONFIRM:
                    self._update_task_status(task_id, RenderStatus.PENDING)
            
            self._log(f"已清除文件 {file_name} 的渲染层设置", "INFO")

    def _batch_clear_layers(self, file_names: list):
        """批量清除多个文件的渲染层设置"""
        for fn in file_names:
            self._clear_file_layers(fn)

    def _clear_file_frames(self, task_id: str):
        """清除文件的帧数设置，保留渲染层名称（使用唯一 task_id）"""
        if task_id in self._file_info:
            info = self._file_info[task_id]
            file_name = os.path.basename(info['file_path'])
            
            # 完全清除帧数据，保留渲染层名称
            info['layer_frames'] = {}
            
            # 更新UI显示
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    # 清空帧相关列
                    file_item.setText(3, '')
                    file_item.setText(4, '')
                    file_item.setText(5, '')
                    file_item.setText(6, '')
                    # 更新子节点帧数据
                    for j in range(file_item.childCount()):
                        child = file_item.child(j)
                        child.setText(3, '')
                        child.setText(4, '')
                        child.setText(5, '')
                        child.setText(6, '')
                    break
            
            # 保存到配置（使用 task_id）
            self._file_list_manager.clear_file_setting(task_id, 'layer_frames')
            self._file_list_manager.save()
            # 帧设置已改变，之前的层完成勾选不再可信
            self._invalidate_completed_layers(task_id)
            if task_id in self._pending_layer_previews:
                self._pending_layer_previews.pop(task_id, None)
                self._expand_after_parse.discard(task_id)
                if info.get('status') == RenderStatus.PENDING_CONFIRM:
                    self._update_task_status(task_id, RenderStatus.PENDING)
            
            self._log(f"已清除文件 {file_name} 的帧数设置", "INFO")

    def _batch_clear_frames(self, file_names: list):
        """批量清除多个文件的帧数设置"""
        for fn in file_names:
            self._clear_file_frames(fn)

    def _on_layer_frame_changed(self, item, column):
        """处理单元格编辑完成事件（通过 itemChanged 信号触发）"""
        if self._updating_display:
            return
        # 只处理帧数列（3-6），其他列的变化不触发帧数据更新
        if column not in (3, 4, 5, 6):
            return
        # 检查是否是用户手动编辑触发的（非程序设置触发的）
        # 如果起始帧列包含非数字文本（如"优先:1,5"或"1,3,5"），
        # 说明是程序设置的显示文本，不是用户编辑的，跳过
        start_text = item.text(3).strip()
        if start_text and not re.fullmatch(r'-?\d+(?:\.\d+)?', start_text):
            # 非数字文本（如"优先:1,5"、"1,3,5"等），跳过
            return
        # 检查结束帧列和步长列是否是程序设置的占位符（如"-"）
        end_text = item.text(4).strip()
        if end_text == '-':
            return
        self._apply_frame_edit(item, column)

    def _on_editor_closed(self, editor, hint):
        """编辑器关闭时强制保存当前编辑的帧数据"""
        from PyQt5.QtWidgets import QAbstractItemDelegate
        if hint == QAbstractItemDelegate.NoHint:
            return
        item = self._file_tree.currentItem()
        if item is not None:
            column = self._file_tree.currentColumn()
            if column in (3, 4, 5, 6):
                self._apply_frame_edit(item, column)

    def _apply_frame_edit(self, item, column):
        """应用帧编辑并保存"""
        
        # 只处理帧数列（3-6）
        if column not in (3, 4, 5, 6):
            return
        
        parent = item.parent()
        if item.text(column).strip():
            try:
                if column == 6:
                    value = frame_integer(item.text(column))
                    if value <= 0:
                        raise ValueError('总帧数必须是正整数')
                else:
                    value = frame_number(item.text(column))
                    if column == 5 and value <= 0:
                        raise ValueError('采样步长必须大于 0')
            except ValueError as exc:
                task_id = (parent if parent is not None else item).data(0, Qt.UserRole)
                self._update_file_display(task_id)
                QMessageBox.warning(self, "错误", str(exc))
                return

        # 编辑完成，重新计算并同步
        if parent is not None:
            # 分层节点
            self._update_layer_frame_from_edit(item, column)
        else:
            # 文件节点
            self._update_file_frame_from_edit(item, column)
    
    def _update_layer_frame_from_edit(self, item, column):
        """更新分层节点的帧范围"""
        parent = item.parent()
        if parent is None:
            return

        layer_name = item.data(2, Qt.UserRole) or item.text(2).strip()
        if not layer_name:
            return

        # 从父节点获取唯一的 task_id（避免重复文件名问题）
        task_id = parent.data(0, Qt.UserRole)
        if task_id not in self._file_info:
            return

        info = self._file_info[task_id]
        # 如果 layer_name 不在 layer_frames 中，先创建条目
        if layer_name not in info['layer_frames']:
            info['layer_frames'][layer_name] = {'start_frame': '', 'end_frame': '', 'by_frame': '', 'total_frames': ''}

        layer_frames = info['layer_frames'][layer_name]

        # 检查显示文本是否是程序设置的非数字文本（如"优先:1,5"或"-"），
        # 如果是则跳过，防止覆盖正确的帧数据
        start_text = item.text(3).strip()
        end_text = item.text(4).strip()
        if start_text and not re.fullmatch(r'-?\d+(?:\.\d+)?', start_text):
            # 非数字文本（如"优先:1,5"、"1,3,5"等），跳过不更新
            return
        if end_text == '-':
            # 程序设置的占位符，跳过不更新
            return

        # 读取当前所有值（保留空字符串，不转换为默认值）
        def to_int_or_none(val):
            try:
                return int(val)
            except (ValueError, TypeError):
                return None

        def to_float_or_none(val):
            try:
                return float(val)
            except (ValueError, TypeError):
                return None

        sf = to_float_or_none(item.text(3))
        ef = to_float_or_none(item.text(4))
        bf = to_float_or_none(item.text(5))
        tf = to_int_or_none(item.text(6))
        
        # 更新数据（保留空值）
        layer_frames['start_frame'] = sf
        layer_frames['end_frame'] = ef
        layer_frames['by_frame'] = bf if bf is not None else ''
        layer_frames['total_frames'] = tf
        
        # 如果起始帧或结束帧被清空，也清空步长和总帧数
        if sf is None or ef is None:
            layer_frames['by_frame'] = ''
            layer_frames['total_frames'] = None
        else:
            # 如果步长为空，设置默认值1.0
            if bf is None:
                layer_frames['by_frame'] = 1.0
            
            # 自动计算缺失值（步长为空时默认使用1.0）
            calc_bf = layer_frames['by_frame'] if layer_frames['by_frame'] not in (None, '', 0) else 1.0
            if column in (3, 4, 5):  # 改了起始帧、结束帧或步长
                calculated_tf = len(sample_frames(sf, ef, calc_bf))
                layer_frames['total_frames'] = calculated_tf
            elif column == 6:  # 改了总帧数
                if tf is not None and tf > 0:
                    calculated_ef = sf + (tf - 1) * calc_bf
                    layer_frames['end_frame'] = calculated_ef
        
        # 更新显示（加标志防止递归触发 itemChanged）
        self._updating_display = True
        sf, ef, bf, tf = self._get_frame_display_text(layer_frames)
        item.setText(3, sf)
        item.setText(4, ef)
        item.setText(5, bf)
        item.setText(6, tf)
        self._updating_display = False
        
        # 更新主节点显示
        self._update_file_display(task_id)
        self._file_list_manager.set_file_setting(task_id, 'layer_frames', info['layer_frames'])
        self._file_list_manager.save()
        # 该层帧范围已修改，撤销它的完成勾选，下次继续渲染会重新渲染这一层
        self._invalidate_completed_layers(task_id, [layer_name])
        self._log(f"已保存层 {layer_name} 帧数据: start={sf}, end={ef}, by={bf}, total={tf}", "DEBUG")

    def _update_file_frame_from_edit(self, item, column):
        """更新文件节点的帧范围（批量更新所有层，使用唯一 task_id）"""
        task_id = item.data(0, Qt.UserRole)
        if task_id not in self._file_info:
            return

        info = self._file_info[task_id]

        # 检查显示文本是否是程序设置的非数字文本（如"优先:1,5"或"-"），
        # 如果是则跳过，防止覆盖正确的帧数据
        start_text = item.text(3).strip()
        end_text = item.text(4).strip()
        if start_text and not start_text.lstrip('-').isdigit():
            return
        if end_text == '-':
            return

        # 如果没有渲染层，使用空字符串作为键存储帧数据
        if not info['layers']:
            # 读取当前值
            def to_int_or_none(val):
                try:
                    return int(val)
                except (ValueError, TypeError):
                    return None

            def to_float_or_none(val):
                try:
                    return float(val)
                except (ValueError, TypeError):
                    return None

            sf = to_int_or_none(item.text(3))
            ef = to_int_or_none(item.text(4))
            bf = to_float_or_none(item.text(5))
            tf = to_int_or_none(item.text(6))

            # 如果起始帧或结束帧被清空，也清空步长和总帧数
            if sf is None or ef is None:
                bf = None
                tf = None

            # 更新默认层的帧数据（使用空字符串作为键）
            if '' not in info['layer_frames']:
                info['layer_frames'][''] = {'start_frame': '', 'end_frame': '', 'by_frame': '', 'total_frames': ''}
            
            lf = info['layer_frames']['']
            lf['start_frame'] = sf
            lf['end_frame'] = ef
            lf['by_frame'] = bf if bf is not None else ''
            lf['total_frames'] = tf

            # 如果起始帧和结束帧都有效，才进行自动计算
            if sf is not None and ef is not None:
                if bf is None:
                    lf['by_frame'] = 1.0
                
                calc_bf = lf['by_frame'] if lf['by_frame'] not in (None, '', 0) else 1.0
                if column in (3, 4, 5):
                    if sf <= ef:
                        tf = int((ef - sf) / calc_bf) + 1
                        lf['total_frames'] = tf
                elif column == 6:
                    if tf is not None and tf > 0:
                        ef = sf + (tf - 1) * calc_bf
                        lf['end_frame'] = ef

            # 更新显示
            self._updating_display = True
            sf, ef, bf, tf = self._get_frame_display_text(lf)
            item.setText(3, sf)
            item.setText(4, ef)
            item.setText(5, bf)
            item.setText(6, tf)
            self._updating_display = False

            # 保存设置
            self._file_list_manager.set_file_setting(task_id, 'layer_frames', info['layer_frames'])
            self._file_list_manager.save()
            return
        
        # 读取当前值
        def to_int(val, default=0):
            try:
                return int(val)
            except (ValueError, TypeError):
                return default
        
        def to_float(val, default=1.0):
            try:
                return float(val)
            except (ValueError, TypeError):
                return default
        
        # 读取当前所有值（保留空字符串，不转换为默认值）
        def to_int_or_none(val):
            try:
                return int(val)
            except (ValueError, TypeError):
                return None
        
        def to_float_or_none(val):
            try:
                return float(val)
            except (ValueError, TypeError):
                return None
        
        sf = to_float_or_none(item.text(3))
        ef = to_float_or_none(item.text(4))
        bf = to_float_or_none(item.text(5))
        tf = to_int_or_none(item.text(6))
        
        # 更新所有层
        for layer_name in info['layers']:
            # 如果 layer_name 不在 layer_frames 中，先创建条目
            if layer_name not in info['layer_frames']:
                info['layer_frames'][layer_name] = {'start_frame': '', 'end_frame': '', 'by_frame': '', 'total_frames': ''}
            
            lf = info['layer_frames'][layer_name]
            
            # 如果起始帧或结束帧被清空，也清空步长和总帧数
            if sf is None or ef is None:
                bf = None
                tf = None
            
            # 更新数据（保留空值）
            lf['start_frame'] = sf
            lf['end_frame'] = ef
            lf['by_frame'] = bf if bf is not None else ''
            lf['total_frames'] = tf
            
            # 如果起始帧和结束帧都有效，才进行自动计算
            if sf is not None and ef is not None:
                # 如果步长为空，设置默认值1.0
                if bf is None:
                    lf['by_frame'] = 1.0
                
                # 自动计算缺失值（步长为空时默认使用1.0）
                calc_bf = lf['by_frame'] if lf['by_frame'] not in (None, '', 0) else 1.0
                if column in (3, 4, 5):  # 改了起始帧、结束帧或步长
                    if sf <= ef:
                        tf = int((ef - sf) / calc_bf) + 1
                        lf['total_frames'] = tf
                elif column == 6:  # 改了总帧数
                    if tf is not None and tf > 0:
                        ef = sf + (tf - 1) * calc_bf
                        lf['end_frame'] = ef
        
        # 更新子节点显示
        self._updating_display = True
        for i in range(item.childCount()):
            child = item.child(i)
            layer_name = child.data(2, Qt.UserRole) or child.text(2).strip()
            if layer_name in info['layer_frames']:
                lf = info['layer_frames'][layer_name]
                sf, ef, bf, tf = self._get_frame_display_text(lf)
                child.setText(3, sf)
                child.setText(4, ef)
                child.setText(5, bf)
                child.setText(6, tf)
        self._updating_display = False
        
        # 更新主节点显示
        self._update_file_display(task_id)
        self._file_list_manager.set_file_setting(task_id, 'layer_frames', info['layer_frames'])
        self._file_list_manager.save()
        # 批量改了该任务所有层的帧范围，撤销全部层的完成勾选
        self._invalidate_completed_layers(task_id)

    def _show_render_layer_settings(self, file_name, _parsed: bool = False, _layers=None):
        """显示渲染层设置对话框"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QCheckBox, QPushButton, QHBoxLayout, QLabel
        
        info = self._file_info[file_name]
        current_layers = info['layers']
        
        def refetch_layers():
            """启动 Maya 重新解析，取场景里的全部层。这一步很慢，所以只能手动触发"""
            self._log("正在解析文件以获取渲染层: {}".format(file_name), "INFO")

            def on_parsed(_path, layers, _settings):
                info['layer_renderable'] = dict(_settings.get('layer_renderable') or {})
                self._show_render_layer_settings(file_name, True, layers)

            def on_failed(_path, error):
                self._log("解析文件失败 {}: {}".format(file_name, error), "ERROR")
                QMessageBox.warning(self, "错误", "解析文件失败: {}".format(error))

            self._run_scene_parse(info['file_path'], on_parsed, on_failed)

        if not _parsed:
            if current_layers:
                # 已经有层了就直接用，不再启动 Maya。以前这里是"始终解析"，
                # 双击一次「渲染层」列就要重新解析几十秒
                layers_to_show = list(current_layers)
                # 场景里关闭了可渲染的层不会出现在列表里，这里仍要能手动勾选加入
                for layer in (info.get('layer_renderable') or {}):
                    if layer in layers_to_show or is_master_render_layer(layer):
                        continue
                    layers_to_show.append(layer)
            else:
                # 还没解析出任何层，只能解析一次
                refetch_layers()
                return
        else:
            layers_to_show = _layers or []
        
        # 创建对话框
        dialog = QDialog(self)
        dialog.setWindowTitle("选择渲染层")
        dialog.resize(300, 250)
        
        layout = QVBoxLayout(dialog)
        
        # 添加渲染层复选框
        checkboxes = []
        layer_flags = info.get('layer_renderable') or {}
        for layer in layers_to_show:
            is_renderable = layer_flags.get(layer, True)
            overridden = layer in (info.get('layer_renderable_override') or [])
            checkbox = QCheckBox(layer)
            checked = (is_renderable or overridden) and layer in current_layers
            checkbox.setChecked(checked)
            if not is_renderable:
                # 关闭了可渲染的层默认灰显；勾选后恢复正常颜色
                checkbox.setStyleSheet("" if checked else "color: #888888;")
                checkbox.toggled.connect(
                    lambda on, cb=checkbox: cb.setStyleSheet("" if on else "color: #888888;"))
            checkboxes.append((layer, checkbox))
            layout.addWidget(checkbox)
        
        # 添加defaultRenderLayer选项（如果不在layers_to_show中才添加）
        if 'defaultRenderLayer' not in layers_to_show:
            default_checkbox = QCheckBox("defaultRenderLayer")
            default_checkbox.setChecked("defaultRenderLayer" in current_layers)
            checkboxes.append(("defaultRenderLayer", default_checkbox))
            layout.addWidget(default_checkbox)
        
        # 全选/全不选按钮
        select_layout = QHBoxLayout()
        select_all_btn = QPushButton("全选")
        deselect_all_btn = QPushButton("全不选")
        select_layout.addWidget(select_all_btn)
        select_layout.addWidget(deselect_all_btn)
        layout.addLayout(select_layout)

        # 只想改已有层的勾选时不用点这个；要看场景里还有哪些层才需要
        refetch_btn = QPushButton("重新获取场景中的层（会启动 Maya）")
        refetch_btn.clicked.connect(lambda: (dialog.accept(), refetch_layers()))
        layout.addWidget(refetch_btn)
        
        # 确认/取消按钮
        button_layout = QHBoxLayout()
        cancel_btn = QPushButton("取消")
        confirm_btn = QPushButton("确认选择")
        button_layout.addWidget(cancel_btn)
        button_layout.addWidget(confirm_btn)
        layout.addLayout(button_layout)
        
        # 按钮事件
        def select_all():
            for _, checkbox in checkboxes:
                checkbox.setChecked(True)
        
        def deselect_all():
            for _, checkbox in checkboxes:
                checkbox.setChecked(False)
        
        def confirm():
            selected_layers = [layer for layer, checkbox in checkboxes if checkbox.isChecked()]
            
            # 更新渲染层列表（即使没有选择任何层也要更新）
            info['layers'] = selected_layers
            
            # 只为新增的层初始化空帧数据（不覆盖已有层的帧设置）
            if 'layer_frames' not in info:
                info['layer_frames'] = {}
            for layer in selected_layers:
                if layer not in info['layer_frames']:
                    info['layer_frames'][layer] = {'start_frame': '', 'end_frame': '', 'total_frames': '', 'by_frame': ''}
            # 清理已去掉层的帧数据
            for layer in list(info['layer_frames'].keys()):
                if layer not in selected_layers:
                    del info['layer_frames'][layer]
            
            # 用户明确勾选的非可渲染层：以用户选择为准，照常参与渲染
            self._sync_renderable_override(info, selected_layers)

            # 保存配置（使用 task_id）
            self._file_list_manager.set_file_setting(file_name, 'layers', selected_layers)
            self._file_list_manager.set_file_setting(file_name, 'layer_frames', info['layer_frames'])
            self._file_list_manager.set_file_setting(
                file_name, 'layer_renderable_override', info.get('layer_renderable_override') or [])
            self._file_list_manager.save()
            # 使用统一的 _update_file_row 重建显示（保留渲染器、输出路径等所有字段）
            self._file_tree.blockSignals(True)
            self._update_file_row(file_name, file_name)
            self._file_tree.blockSignals(False)
            
            dialog.accept()
        
        select_all_btn.clicked.connect(select_all)
        deselect_all_btn.clicked.connect(deselect_all)
        confirm_btn.clicked.connect(confirm)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _show_manual_layer_dialog(self, task_id):
        """显示手动添加渲染层对话框（使用唯一 task_id）"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QTextEdit
        
        info = self._file_info.get(task_id)
        if not info:
            return
        
        file_name = os.path.basename(info['file_path'])
        
        dialog = QDialog(self)
        dialog.setWindowTitle(f"手动添加渲染层 - {file_name}")
        dialog.resize(400, 300)
        layout = QVBoxLayout(dialog)
        
        layout.addWidget(QLabel("请输入渲染层名称（每行一个层名，或逗号分隔）："))
        
        text_edit = QTextEdit()
        text_edit.setPlaceholderText("例如：\nlayer1\nlayer2\nlayer3")
        if info.get('layers'):
            text_edit.setPlainText('\n'.join(info['layers']))
        layout.addWidget(text_edit, 1)
        
        button_layout = QHBoxLayout()
        cancel_btn = QPushButton("取消")
        confirm_btn = QPushButton("确认")
        button_layout.addStretch()
        button_layout.addWidget(cancel_btn)
        button_layout.addWidget(confirm_btn)
        layout.addLayout(button_layout)
        
        def confirm():
            text = text_edit.toPlainText().strip()
            if not text:
                dialog.accept()
                return
            
            layers = []
            for line in text.split('\n'):
                line = line.strip()
                if not line:
                    continue
                for part in line.split(','):
                    part = part.strip()
                    if part and part not in layers:
                        layers.append(part)
            
            if not layers:
                dialog.accept()
                return
            
            # 更新渲染层列表
            info['layers'] = layers
            
            # 只为新增的层初始化空帧数据（不覆盖已有层的帧设置）
            if 'layer_frames' not in info:
                info['layer_frames'] = {}
            for layer in layers:
                if layer not in info['layer_frames']:
                    info['layer_frames'][layer] = {'start_frame': '', 'end_frame': '', 'total_frames': '', 'by_frame': ''}
            # 清理已去掉层的帧数据
            for layer in list(info['layer_frames'].keys()):
                if layer not in layers:
                    del info['layer_frames'][layer]
            
            # 保存配置并刷新显示（使用 _update_file_row 保留渲染器、输出路径等所有字段，使用 task_id）
            self._file_list_manager.set_file_setting(task_id, 'layers', layers)
            self._file_list_manager.set_file_setting(task_id, 'layer_frames', info['layer_frames'])
            self._file_list_manager.save()
            self._file_tree.blockSignals(True)
            self._update_file_row(task_id, task_id)
            self._file_tree.blockSignals(False)
            
            self._log(f"已手动设置 {len(layers)} 个渲染层: {', '.join(layers)}", "SUCCESS")
            dialog.accept()
        
        confirm_btn.clicked.connect(confirm)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _on_drop(self, event):
        for url in event.mimeData().urls():
            file_path = url.toLocalFile()
            if FileParser.is_valid_file(file_path):
                self._add_file_to_table(file_path)

    def _on_add_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择 Maya 文件", "",
            "Maya 文件 (*.ma *.mb);;所有文件 (*.*)"
        )
        for file_path in files:
            self._add_file_to_table(file_path)

    def _on_refresh_list(self):
        """刷新文件列表，重新加载所有文件"""
        if self._is_rendering:
            QMessageBox.warning(self, "警告", "正在渲染中，无法刷新列表")
            return
        
        # 获取当前文件列表
        current_files = list(self._file_info.keys())
        
        if not current_files:
            self._log("文件列表为空，无需刷新", "INFO")
            return
        
        # 第一步：先将所有文件的设置同步到文件列表管理器（使用 task_id），空值不写入
        if self._pending_layer_previews:
            self._log(
                f"刷新文件列表将清除 {len(self._pending_layer_previews)} 个待确认的渲染层解析结果",
                "WARNING")
            self._pending_layer_previews.clear()
            self._expand_after_parse.clear()
        for task_id, info in self._file_info.items():
            optional_settings = {
                'layers': info.get('layers'),
                'layer_frames': info.get('layer_frames'),
                'layer_renderable': info.get('layer_renderable'),
                'layer_renderable_override': info.get('layer_renderable_override'),
                'camera': info.get('camera'),
                'cameras': info.get('cameras'),
                'renderer': info.get('renderer'),
                'skip_existing_frames': info.get('skip_existing_frames'),
                'skip_renderer': info.get('skip_renderer'),
                'skip_compatible_mode': info.get('skip_compatible_mode'),
                'fps': info.get('fps'),
                'render_layer_mode': info.get('render_layer_mode'),
                'project_path': info.get('project_path'),
                'priority': info.get('priority', 0),
            }
            for key, value in optional_settings.items():
                if value not in (None, '', [], {}):
                    self._file_list_manager.set_file_setting(task_id, key, value)
                else:
                    self._file_list_manager.clear_file_setting(task_id, key)
            # 保存输出路径设置
            if info.get('use_custom_output', False) and info.get('custom_output_path'):
                self._file_list_manager.set_file_setting(task_id, 'custom_output_path', info['custom_output_path'])
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_output_path')
            # 保存文件级别的模板、环境变量、插件和分帧设置
            if info.get('use_custom_template', False) and info.get('custom_output_template'):
                self._file_list_manager.set_file_setting(task_id, 'custom_output_template', info['custom_output_template'])
                self._file_list_manager.set_file_setting(task_id, 'custom_template_enabled', bool(info.get('custom_template_enabled', False)))
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_output_template')
                self._file_list_manager.clear_file_setting(task_id, 'custom_template_enabled')
            if info.get('use_custom_env_vars', False) and info.get('custom_env_vars'):
                self._file_list_manager.set_file_setting(task_id, 'custom_env_vars', info['custom_env_vars'])
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_env_vars')
            if info.get('use_custom_plugins', False) and info.get('custom_plugins'):
                self._file_list_manager.set_file_setting(task_id, 'custom_plugins', info['custom_plugins'])
            else:
                self._file_list_manager.clear_file_setting(task_id, 'custom_plugins')
            self._file_list_manager.set_file_setting(task_id, 'frame_split_enabled', bool(info.get('frame_split_enabled', False)))
            self._file_list_manager.set_file_setting(task_id, 'frame_split_size', max(1, int(info.get('frame_split_size', 1) or 1)))
            # 保存渲染状态（完成/失败，使用 task_id）
            status = info.get('status', '')
            if status in ['完成', '失败']:
                # 获取已有的渲染状态，保留原始 timestamp 和 render_duration
                existing_status = self._file_list_manager.get_render_status(task_id)
                if existing_status and existing_status.get('timestamp'):
                    # 保留原有的 timestamp、message 和 render_duration
                    self._file_list_manager.set_render_status(
                        task_id, 
                        status, 
                        existing_status.get('message', ''), 
                        existing_status.get('timestamp', ''),
                        existing_status.get('render_duration', '')
                    )
                else:
                    # 没有历史记录时才设置新的 timestamp
                    from datetime import datetime
                    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    self._file_list_manager.set_render_status(task_id, status, "刷新前保存", timestamp, "")
        
        # 第二步：保存当前状态到文件
        self._file_list_manager.save()
        self._config_manager.save_config()
        
        # 第三步：清空列表
        self._file_tree.clear()
        self._file_info.clear()
        self._completed_tasks.clear()
        # 任务历史记录不需要在刷新时清除，保持独立存储
        
        # 重新加载文件列表（复制初始化时的加载逻辑）
        # 临时禁用文件解析，避免覆盖加载的设置
        parse_enabled = self._parse_file_check.isChecked()
        self._parse_file_check.setChecked(False)
        
        # 先加载文件列表中的设置，再添加文件
        file_list = self._file_list_manager.get_file_list()
        
        # 第一步：先加载所有文件的设置（使用新格式）
        temp_settings = {}
        for entry in file_list:
            file_path = entry.get('file_path', '')
            task_id = entry.get('id', '')
            if task_id and os.path.exists(file_path):
                settings = self._file_list_manager.get_all_file_settings(task_id)
                if settings:
                    # 早期版本 mayapy 存下的是浮点帧号（101.0），读回来时收敛成整数，
                    # 否则界面显示 101.0、渲染命令也会拼成 -s 101.0
                    temp_settings[task_id] = normalize_frame_numbers(settings)
        
        # 第二步：添加文件到表格，并应用预加载的设置
        for entry in file_list:
            file_path = entry.get('file_path', '')
            task_id = entry.get('id', '')
            
            if not task_id:
                task_id = self._generate_unique_task_id(os.path.basename(file_path))
            
            if os.path.exists(file_path) and FileParser.is_valid_file(file_path):
                file_name = os.path.basename(file_path)
                
                # 检查文件是否已存在
                exists = False
                for existing_id, info in self._file_info.items():
                    if info['file_path'] == file_path and existing_id == task_id:
                        exists = True
                        break
                
                if exists:
                    continue
                
                # 应用预加载的设置
                saved_settings = temp_settings.get(task_id, {})
                
                self._file_info[task_id] = {
                    'file_path': file_path,
                    'layers': filter_renderable_layers(
                        [l for l in saved_settings.get('layers', [])
                         if l == 'defaultRenderLayer' or not is_master_render_layer(l)],
                        saved_settings.get('layer_renderable', {}),
                        saved_settings.get('layer_renderable_override', [])),
                    'layer_frames': {k: v for k, v in saved_settings.get('layer_frames', {}).items()
                                     if k == 'defaultRenderLayer' or not is_master_render_layer(k)},
                    'layer_renderable': saved_settings.get('layer_renderable', {}),
                    'layer_renderable_override': saved_settings.get('layer_renderable_override', []),
                    'resolution': '',
                    'camera': saved_settings.get('camera', ''),
                    'cameras': saved_settings.get('cameras', []),
                    'renderer': saved_settings.get('renderer', None),
                    'status': RenderStatus.PENDING,
                    'disabled': False,
                    'skip_existing_frames': saved_settings.get('skip_existing_frames', None),
                    'skip_renderer': saved_settings.get('skip_renderer', None),
                    'skip_compatible_mode': saved_settings.get('skip_compatible_mode', False),
                    'priority': saved_settings.get('priority', 0),
                    'fps': saved_settings.get('fps', ''),
                    'render_layer_mode': saved_settings.get('render_layer_mode', ''),
                    'frame_split_enabled': bool(saved_settings.get('frame_split_enabled', False)),
                    'frame_split_size': max(1, int(saved_settings.get('frame_split_size', 1) or 1)),
                    'completed_layers': list(saved_settings.get('completed_layers') or []),
                    'use_custom_output': 'custom_output_path' in saved_settings and bool(saved_settings.get('custom_output_path')),
                    'custom_output_path': saved_settings.get('custom_output_path', ''),
                    'use_custom_template': 'custom_output_template' in saved_settings and bool(saved_settings.get('custom_output_template')),
                    'custom_output_template': saved_settings.get('custom_output_template', ''),
                    'custom_template_enabled': bool(saved_settings.get('custom_template_enabled', False)),
                    'use_custom_env_vars': 'custom_env_vars' in saved_settings,
                    'custom_env_vars': saved_settings.get('custom_env_vars', []),
                    'use_custom_plugins': 'custom_plugins' in saved_settings,
                    'custom_plugins': saved_settings.get('custom_plugins', []),
                    'project_path': saved_settings.get('project_path', '')
                }
                
                self._add_file_row(task_id, file_name)
        
        # 恢复解析设置
        self._parse_file_check.setChecked(parse_enabled)
        
        # 加载列表时不再自动解析：已有缓存的文件直接用缓存，
        # 其余的保持未解析状态，由用户右键「解析文件」手动触发
        
        # 加载文件禁用状态（使用 task_id）
        self._file_tree.blockSignals(True)
        for task_id, info in self._file_info.items():
            is_disabled = self._file_list_manager.is_file_disabled(task_id)
            info['disabled'] = is_disabled
            if is_disabled:
                info['status'] = RenderStatus.SKIPPED
                for i in range(self._file_tree.topLevelItemCount()):
                    file_item = self._file_tree.topLevelItem(i)
                    item_task_id = file_item.data(0, Qt.UserRole)
                    if item_task_id == task_id:
                        file_item.setForeground(0, QColor(150, 150, 150))
                        file_item.setForeground(1, QColor(150, 150, 150))
                        for j in range(2, 10):
                            file_item.setForeground(j, QColor(150, 150, 150))
        self._file_tree.blockSignals(False)
        
        # 加载文件自定义设置（缺失的部分，使用 task_id）
        for task_id, info in self._file_info.items():
            settings = self._file_list_manager.get_all_file_settings(task_id)
            if settings:
                if 'custom_output_path' in settings:
                    info['use_custom_output'] = True
                    info['custom_output_path'] = settings['custom_output_path']
                if 'skip_existing_frames' in settings:
                    info['skip_existing_frames'] = settings['skip_existing_frames']
                if 'skip_renderer' in settings:
                    info['skip_renderer'] = settings['skip_renderer']
                if 'skip_compatible_mode' in settings:
                    info['skip_compatible_mode'] = settings['skip_compatible_mode']
                if 'priority' in settings:
                    info['priority'] = settings['priority']
        
        # 更新优先级显示
        for task_id, info in self._file_info.items():
            priority = info.get('priority', 0)
            priority_text = {1: "高", 0: "中", -1: "低"}.get(priority, "中")
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(10, priority_text)
                    break

        # 恢复自定义输出路径列的显示（刷新重建文件行时默认显示“全局”）
        for task_id, info in self._file_info.items():
            if info.get('use_custom_output', False) and info.get('custom_output_path'):
                path_text = info['custom_output_path']
            else:
                path_text = '全局'
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(9, path_text)
                    break
        
        # 加载渲染历史记录并恢复状态
        for task_id, info in self._file_info.items():
            render_status = self._file_list_manager.get_render_status(task_id)
            if render_status and 'status' in render_status:
                status = render_status['status']
                if status in ['完成', '失败', '已停止', '暂停']:
                    info['status'] = status
                    # 更新树形列表中的状态显示
                    for i in range(self._file_tree.topLevelItemCount()):
                        file_item = self._file_tree.topLevelItem(i)
                        item_task_id = file_item.data(0, Qt.UserRole)
                        if item_task_id == task_id:
                            file_item.setText(0, status)
                            file_item.setForeground(0, UIHelper.get_status_color(status))
                            break
                    # 上次整体渲染完成的，各层也补上完成标记
                    if status == RenderStatus.COMPLETED:
                        self._mark_all_layers_completed(task_id)
                    self._task_history_manager.add_history(task_id, render_status['status'], 
                                                          render_status.get('timestamp', ''), 
                                                          render_status.get('message', ''),
                                                          self._get_file_output_path(task_id),
                                                          self._file_info.get(task_id, {}).get('file_path', ''),
                                                          render_status.get('render_duration', ''))
                    self._completed_tasks.append(task_id) if status == '完成' else None

        # 恢复优先帧完成状态（使用 task_id）
        has_priority_completed = False
        for task_id, info in self._file_info.items():
            priority_status = self._file_list_manager.get_priority_frames_completed(task_id)
            if priority_status.get('completed', False):
                remaining = priority_status.get('remaining_frames', [])
                info['status'] = RenderStatus.PRIORITY_COMPLETED
                info['remaining_frames'] = remaining
                # 更新UI显示
                for i in range(self._file_tree.topLevelItemCount()):
                    file_item = self._file_tree.topLevelItem(i)
                    item_task_id = file_item.data(0, Qt.UserRole)
                    if item_task_id == task_id:
                        file_item.setText(0, RenderStatus.PRIORITY_COMPLETED)
                        file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PRIORITY_COMPLETED))
                        break
                has_priority_completed = True

        # 如果有优先帧完成状态，启用全速渲染按钮
        if has_priority_completed:
            self._full_speed_btn.setEnabled(True)
        
        self._log(f"已刷新文件列表，共 {len(self._file_info)} 个文件", "INFO")

    def _generate_unique_task_id(self, file_name: str) -> str:
        """生成唯一的任务ID，处理重复文件情况"""
        if file_name not in self._file_info:
            return file_name
        
        # 如果文件名已存在，添加数字后缀
        base_name, ext = os.path.splitext(file_name)
        counter = 1
        while True:
            new_task_id = f"{base_name}_{counter}{ext}"
            if new_task_id not in self._file_info:
                return new_task_id
            counter += 1
            if counter > 999:
                break
        return file_name

    def _add_file_to_table(self, file_path: str, save_to_file_list: bool = True):
        file_name = os.path.basename(file_path)

        # 检查是否允许添加重复文件
        if not getattr(self, '_allow_duplicate_check', None) or not self._allow_duplicate_check.isChecked():
            for task_id, info in self._file_info.items():
                if info['file_path'] == file_path:
                    self._log("文件已存在: {}".format(file_name), "WARNING")
                    return

        # 生成唯一的 task_id（处理重复文件）
        task_id = self._generate_unique_task_id(file_name)

        # 检查是否需要解析文件（勾选"解析文件" 或 勾选了"mayapy+预览"组合）
        need_parse = self._parse_file_check.isChecked() or (
            getattr(self, '_parse_preview_check', None) and self._parse_preview_check.isChecked()
            and getattr(self, '_mayapy_parse_check', None) and self._mayapy_parse_check.isChecked()
        )

        if need_parse:
            # 先添加一个占位行，显示"解析中..."
            self._file_info[task_id] = {
                'file_path': file_path,
                'layers': [],
                'layer_frames': {},
                'resolution': '解析中...',
                'camera': '',
                'cameras': [],
                'renderer': None,
                'status': RenderStatus.PARSING,
                'disabled': False,
                'skip_existing_frames': None,
                'skip_compatible_mode': None,
                'skip_renderer': None,
                'priority': 0
            }
            self._add_file_row(task_id, file_name)
            # _add_file_row 默认写「等待中」，这里显式覆盖成解析中
            self._update_task_status(task_id, RenderStatus.PARSING)
            self._log("正在解析文件: {}".format(file_name), "INFO")

            # 启动异步解析
            self._start_async_parse(file_path, task_id)
        else:
            # 不解析文件，只添加文件路径
            self._file_info[task_id] = {
                'file_path': file_path,
                'layers': [],
                'layer_frames': {},
                'resolution': '',
                'camera': '',
                'cameras': [],
                'renderer': None,
                'status': RenderStatus.PENDING,
                'disabled': False,
                'skip_existing_frames': None,
                'skip_compatible_mode': None,
                'skip_renderer': None,
                'priority': 0,
                'fps': ''
            }

            self._add_file_row(task_id, file_name)
            self._log("已添加: {}".format(file_name), "INFO")

        # 应用默认预设（检查无预设标记和已有设置）
        try:
            default_preset = self._config_manager.get_default_preset()
            if default_preset:
                # 检查是否有无预设标记（使用 task_id）
                file_settings = self._file_list_manager.get_all_file_settings(task_id)
                if not file_settings.get('_no_preset', False):
                    existing_preset = self._config_manager.get_file_preset(task_id)
                    if not existing_preset:
                        has_individual_settings = (
                            self._file_info[task_id].get('layers') or
                            self._file_info[task_id].get('layer_frames') or
                            self._file_info[task_id].get('camera') or
                            self._file_info[task_id].get('renderer')
                        )
                        if not has_individual_settings:
                            preset_data = self._config_manager.get_preset(default_preset)
                            if preset_data:
                                self._config_manager.set_file_preset(task_id, default_preset)
                                
                                if preset_data.get('renderer') and preset_data['renderer'] != 'file_parser':
                                    self._file_info[task_id]['renderer'] = preset_data['renderer']
                                if 'skip_existing_frames' in preset_data:
                                    self._file_info[task_id]['skip_existing_frames'] = preset_data['skip_existing_frames']
                                    self._file_list_manager.set_file_setting(task_id, 'skip_existing_frames', preset_data['skip_existing_frames'])
                                if 'skip_renderer' in preset_data:
                                    self._file_info[task_id]['skip_renderer'] = preset_data['skip_renderer']
                                    self._file_list_manager.set_file_setting(task_id, 'skip_renderer', preset_data['skip_renderer'])
                                if 'skip_compatible_mode' in preset_data:
                                    self._file_info[task_id]['skip_compatible_mode'] = preset_data['skip_compatible_mode']
                                    self._file_list_manager.set_file_setting(task_id, 'skip_compatible_mode', preset_data['skip_compatible_mode'])
                                # 应用预设中的项目路径
                                if preset_data.get('project_path'):
                                    self._file_info[task_id]['project_path'] = preset_data['project_path']
                                    self._file_list_manager.set_file_setting(task_id, 'project_path', preset_data['project_path'])
                                
                                if preset_data.get('env_vars'):
                                    self._file_info[task_id]['use_custom_env_vars'] = True
                                    self._file_info[task_id]['custom_env_vars'] = list(preset_data['env_vars'])
                                if preset_data.get('plugins'):
                                    self._file_info[task_id]['use_custom_plugins'] = True
                                    self._file_info[task_id]['custom_plugins'] = list(preset_data['plugins'])
                                if preset_data.get('output_template'):
                                    self._file_info[task_id]['use_custom_template'] = True
                                    self._file_info[task_id]['custom_output_template'] = preset_data['output_template']
                                    self._file_info[task_id]['custom_template_enabled'] = preset_data.get('output_template_enabled', False)
                                
                                self._log(f"已为 {file_name} 应用默认预设: {default_preset}", "INFO")
                                # 更新文件名显示，添加预设名后缀
                                self._file_tree.blockSignals(True)
                                for i in range(self._file_tree.topLevelItemCount()):
                                    item = self._file_tree.topLevelItem(i)
                                    if item.data(0, Qt.UserRole) == task_id:
                                        base_name = os.path.basename(file_path)
                                        item.setText(1, f"{base_name} [{default_preset}]")
                                        break
                                self._file_tree.blockSignals(False)
                                self._update_file_row(task_id, file_name)
        except Exception as e:
            self._log(f"应用默认预设时出错: {e}", "WARNING")

        if save_to_file_list:
            self._file_list_manager.add_file(file_path, task_id)

        # 检查是否有优先帧完成状态需要恢复（使用 task_id）
        priority_status = self._file_list_manager.get_priority_frames_completed(task_id)
        if priority_status.get('completed', False):
            remaining = priority_status.get('remaining_frames', [])
            if task_id in self._file_info:
                self._file_info[task_id]['status'] = RenderStatus.PRIORITY_COMPLETED
                self._file_info[task_id]['remaining_frames'] = remaining
                # 更新UI显示
                for i in range(self._file_tree.topLevelItemCount()):
                    file_item = self._file_tree.topLevelItem(i)
                    item_task_id = file_item.data(0, Qt.UserRole)
                    if item_task_id == task_id:
                        file_item.setText(0, RenderStatus.PRIORITY_COMPLETED)
                        file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PRIORITY_COMPLETED))
                        break
            # 启用全速渲染按钮
            self._full_speed_btn.setEnabled(True)

        # 渲染中新添加的文件：勾选「自动排队」时立即加入当前任务队列
        self._auto_queue_new_file(task_id)

    def _on_mayapy_parse_toggled(self, checked: bool):
        """mayapy 解析开关只保存配置，不自动触发解析。

        解析要启动 Maya，耗时较长，改完开关后由用户决定何时解析：
        右键「解析文件」，或重新添加文件。改动需要重新解析才生效。
        """
        self._config_manager.set_mayapy_parse_enabled(checked)
        self._config_manager.save_config()

    def _on_parse_preview_toggled(self, state):
        """解析预览开关切换时保存配置"""
        self._config_manager.set_parse_preview_enabled(state == 2)
        self._config_manager.save_config()

    def _on_persistent_process_toggled(self, state):
        """持久进程渲染开关切换时保存配置"""
        self._config_manager.set('persistent_process_render', state == 2)
        self._config_manager.save_config()

    def _current_render_layer_mode(self) -> str:
        """主界面当前选定的解析方式（auto / legacy / renderSetup）。"""
        combo = getattr(self, '_render_layer_mode_combo', None)
        if combo is None:
            return "auto"
        return combo.currentData() or "auto"

    def _parse_renderer_for(self, key: str):
        """解析时该加载哪个渲染器的插件：优先该文件已设的，其次主界面的全局渲染器。

        只加载这一个——扫描脚本以前是把 Arnold/Redshift/V-Ray 三个插件全加载，
        结果用 Arnold 解析也会把 Redshift 的 MEL override 和许可证检查一起拉起来。
        参数可以是 task_id，也可以是场景路径（会退回用文件名找）。
        """
        info = self._file_info.get(key)
        if info is None:
            info = self._file_info.get(os.path.basename(key or '')) or {}
        renderer = info.get('renderer')
        if renderer:
            return renderer
        combo = getattr(self, '_renderer_combo', None)
        if combo is None:
            return None
        # 全局渲染器开关没勾时，下拉里的值不生效
        global_check = getattr(self, '_renderer_global_check', None)
        if global_check is not None and not global_check.isChecked():
            return None
        return combo.currentText() or None

    def _mayapy_for(self, key: str):
        """解析该文件时用哪个 mayapy：优先文件预设/界面所选的 Maya 版本。

        mayapy 版本要和真正渲染该文件的 Maya 一致——新旧版本对 Render Setup、
        引用文件里的渲染层解析结果可能不同。所选版本没有 mayapy.exe 时，
        回退到扫描到的最高版本（含注册表、非默认盘、手动添加）。
        参数可以是 task_id，也可以是场景路径。
        """
        combo = getattr(self, '_maya_combo', None)
        render_exe = None

        preset_name = self._config_manager.get_file_preset(key)
        if not preset_name:
            preset_name = self._config_manager.get_file_preset(os.path.basename(key or ''))
        preset = self._config_manager.get_preset(preset_name) if preset_name else None
        if preset and preset.get('maya_version') and combo is not None:
            for i in range(combo.count()):
                if combo.itemText(i) == preset['maya_version']:
                    render_exe = combo.itemData(i)
                    break
        if not render_exe and combo is not None:
            render_exe = combo.currentData()

        if render_exe:
            mayapy = os.path.join(os.path.dirname(render_exe), 'mayapy.exe')
            if os.path.exists(mayapy):
                return mayapy

        for maya in getattr(self, '_maya_versions', []) or []:
            install_path = maya.get('install_path') or os.path.dirname(maya.get('render_exe') or '')
            if not install_path:
                continue
            mayapy = os.path.join(install_path, 'bin', 'mayapy.exe')
            if os.path.exists(mayapy):
                return mayapy
        return None

    def _on_render_layer_mode_changed(self, index: int):
        """解析方式切换只保存配置，不自动触发解析。

        解析要启动 Maya，耗时较长，什么时候解析交给用户决定
        （右键「解析文件」，或重新添加文件）。改动需要重新解析才生效。
        """
        mode = self._current_render_layer_mode()
        # Deadline 面板里的解析方式保持同步
        deadline_combo = getattr(self, '_deadline_layer_mode_combo', None)
        if deadline_combo is not None:
            deadline_index = deadline_combo.findData(mode)
            if deadline_index >= 0:
                deadline_combo.blockSignals(True)
                deadline_combo.setCurrentIndex(deadline_index)
                deadline_combo.blockSignals(False)
        self._config_manager.set_render_layer_mode(mode)
        self._config_manager.save_config()

    def _on_deadline_layer_mode_changed(self, index: int):
        """Deadline 面板里的解析方式：与「属性配置」同步并保存。"""
        combo = getattr(self, '_deadline_layer_mode_combo', None)
        mode = (combo.currentData() if combo is not None else None) or "auto"

        main_combo = getattr(self, '_render_layer_mode_combo', None)
        if main_combo is not None:
            main_index = main_combo.findData(mode)
            if main_index >= 0:
                main_combo.blockSignals(True)
                main_combo.setCurrentIndex(main_index)
                main_combo.blockSignals(False)

        self._config_manager.set_render_layer_mode(mode)
        self._config_manager.save_config()

    def _on_notify_sound_toggled(self, state):
        """播放提示音开关切换时保存配置"""
        self._config_manager.set_play_sound_on_complete(state == 2)
        self._config_manager.save_config()

    def _on_notify_alert_toggled(self, state):
        """弹出通知开关切换时保存配置"""
        self._config_manager.set_show_notification_on_complete(state == 2)
        self._config_manager.save_config()

    # ==================== 分布式渲染设置方法 ====================

    def _on_dist_render_toggled(self, state):
        """分布式渲染开关切换时保存配置"""
        enabled = (state == 2)
        self._config_manager.set_dist_render_enabled(enabled)
        self._config_manager.save_config()
        self._update_dist_render_ui()
        if enabled:
            self._start_dist_render_service()
        else:
            self._stop_dist_render_service()

    def _on_dist_mode_changed(self, mode):
        """分布式渲染模式切换时保存配置"""
        self._config_manager.set_dist_render_mode(mode)
        self._config_manager.save_config()
        self._update_dist_render_ui()
        if self._config_manager.get_dist_render_enabled():
            self._stop_dist_render_service()
            self._start_dist_render_service()

    def _on_dist_port_changed(self, port):
        """分布式渲染端口切换时保存配置"""
        self._config_manager.set_dist_render_port(port)
        self._config_manager.save_config()

    def _on_dist_master_addr_changed(self, addr):
        """Worker 的 Master 地址切换时保存配置"""
        self._config_manager.set_dist_master_address(addr)
        self._config_manager.save_config()

    def _on_dist_concurrent_changed(self, value):
        """并发帧数切换时保存配置"""
        self._config_manager.set_dist_concurrent_frames(value)
        self._config_manager.save_config()

    def _on_dist_preset_changed(self, text):
        """渲染预设路径变化时保存配置"""
        self._config_manager.set_dist_preset_path(text)
        self._config_manager.save_config()

    def _on_dist_master_as_worker_changed(self, state):
        """Master参与渲染切换时保存配置并动态管理本地Worker"""
        enabled = (state == Qt.Checked)
        self._config_manager.set_dist_master_as_worker(enabled)
        self._config_manager.save_config()
        # 动态启动/停止本地Worker（如果Master已在运行）
        if not self._config_manager.get_dist_render_enabled():
            return
        mode = self._dist_mode_combo.currentText()
        if mode == "Master (主控)":
            if enabled:
                self._start_local_worker(self._dist_port_spin.value())
            else:
                self._stop_local_worker()

    def _on_browse_preset(self):
        """浏览选择渲染预设文件"""
        from PyQt5.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(
            self, "选择渲染预设文件", "",
            "预设文件 (*.preset);;所有文件 (*.*)"
        )
        if path:
            self._dist_preset_edit.setText(path)

    def _update_dist_render_ui(self):
        """更新分布式渲染 UI 显示"""
        enabled = self._dist_render_check.isChecked()
        # 模式选择始终可用，不受 checkbox 控制
        self._dist_port_spin.setEnabled(enabled)

        mode = self._dist_mode_combo.currentText()
        is_master = (mode == "Master (主控)")

        self._dist_master_widget.setVisible(enabled and is_master)
        self._dist_worker_widget.setVisible(enabled and not is_master)

        if enabled and is_master:
            self._dist_local_ip_label.setText(self._get_local_ip())

    def _get_local_ip(self):
        """获取本机局域网 IP"""
        import socket
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    def _on_manage_nodes(self):
        """打开节点管理对话框"""
        self._show_node_manager()

    def _on_scan_workers(self):
        """打开扫描 Worker 对话框"""
        self._show_scan_workers_dialog()

    def _start_dist_render_service(self):
        """启动分布式渲染服务"""
        mode = self._dist_mode_combo.currentText()
        port = self._dist_port_spin.value()

        if mode == "Master (主控)":
            self._start_master_service(port)
        else:
            self._start_worker_service(port)

    def _stop_dist_render_service(self):
        """停止分布式渲染服务"""
        # 停止 Master 服务和发现监听
        if hasattr(self, '_dist_server') and self._dist_server:
            try:
                self._dist_server.stop()
            except Exception:
                pass
            self._dist_server = None
        
        if hasattr(self, '_dist_discovery_listener') and self._dist_discovery_listener:
            try:
                self._dist_discovery_listener.stop()
            except Exception:
                pass
            self._dist_discovery_listener = None

        # 停止 Worker 服务和广播
        if hasattr(self, '_dist_client') and self._dist_client:
            try:
                self._dist_client.stop()
            except Exception:
                pass
            self._dist_client = None
        
        # 停止本机 Worker（Master 参与渲染时启动的本地 Worker）
        if hasattr(self, '_dist_local_worker') and self._dist_local_worker:
            try:
                self._dist_local_worker.stop()
            except Exception:
                pass
            self._dist_local_worker = None
        
        if hasattr(self, '_dist_discovery_broadcaster') and self._dist_discovery_broadcaster:
            try:
                self._dist_discovery_broadcaster.stop()
            except Exception:
                pass
            self._dist_discovery_broadcaster = None

    def _on_dist_priority_completed(self, task_id: str):
        """分布式优先帧完成回调（与非分布式行为一致：暂停，等待用户手动触发剩余帧）"""
        # 获取剩余帧信息
        if hasattr(self, '_dist_server') and self._dist_server:
            remaining = self._dist_server._pending_normal_frames.get(task_id, [])
        else:
            remaining = []
        if not remaining:
            return
        
        # remaining 是 (frame_list, ref_task) tuple
        remaining_frames = list(remaining[0]) if isinstance(remaining, tuple) else list(remaining)
        
        # 更新 UI 状态
        if task_id in self._file_info:
            info = self._file_info[task_id]
            info['status'] = RenderStatus.PRIORITY_COMPLETED
            info['remaining_frames'] = remaining_frames
            
            # 保存到 file_list.json（使用 task_id）
            self._file_list_manager.set_priority_frames_completed(task_id, remaining_frames)
            
            # 更新树形列表显示
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id or file_item.text(1) == task_id or file_item.text(1).startswith(task_id + ' ['):
                    file_item.setText(0, RenderStatus.PRIORITY_COMPLETED)
                    file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PRIORITY_COMPLETED))
                    break
            
            # 标记为优先帧完成，不视为最终完成
            if task_id in self._completed_tasks:
                self._completed_tasks.remove(task_id)
        
        # 启用全速渲染按钮
        self._full_speed_btn.setEnabled(True)
        self._log(f"分布式任务 {task_id} 优先帧已完成，剩余 {len(remaining_frames)} 帧等待手动触发", "SUCCESS")

    def _on_dist_task_fully_completed(self, task_id: str, render_duration_seconds: int = 0):
        """分布式任务全部完成（优先帧+剩余帧），立即更新状态"""
        if task_id in self._file_info:
            info = self._file_info[task_id]
            file_path = info.get('file_path', '')
            info['status'] = RenderStatus.COMPLETED
            timestamp = self._get_current_time()
            message = "分布式 Worker 渲染完成"
            # 使用 Worker 传回的实际渲染耗时，如果没有则使用本地计算
            if render_duration_seconds > 0:
                hours = int(render_duration_seconds // 3600)
                minutes = int((render_duration_seconds % 3600) // 60)
                seconds = int(render_duration_seconds % 60)
                if hours > 0:
                    render_duration = f"{hours}小时{minutes}分{seconds}秒"
                elif minutes > 0:
                    render_duration = f"{minutes}分{seconds}秒"
                else:
                    render_duration = f"{seconds}秒"
            else:
                # 降级到本地计算（使用分发时的开始时间）
                render_duration = ""
                start_times = getattr(self, '_dist_render_start_times', {})
                start_time = start_times.get(task_id, 0)
                if start_time > 0:
                    elapsed = time.time() - start_time
                    hours = int(elapsed // 3600)
                    minutes = int((elapsed % 3600) // 60)
                    seconds = int(elapsed % 60)
                    if hours > 0:
                        render_duration = f"{hours}小时{minutes}分{seconds}秒"
                    elif minutes > 0:
                        render_duration = f"{minutes}分{seconds}秒"
                    else:
                        render_duration = f"{seconds}秒"
            # 保存到 file_list.json（使用 task_id）
            self._file_list_manager.set_render_status(task_id, RenderStatus.COMPLETED, message, timestamp, render_duration)
            self._file_list_manager.clear_priority_frames_completed(task_id)
            # 立即写入任务历史，确保 Worker 完成后无需刷新即可记录
            self._task_history_manager.add_history(
                task_id,
                RenderStatus.COMPLETED,
                timestamp,
                message,
                self._get_file_output_path(task_id),
                file_path,
                render_duration
            )
            # 更新 UI
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id or file_item.text(1) == task_id or file_item.text(1).startswith(task_id + ' ['):
                    file_item.setText(0, '完成')
                    file_item.setForeground(0, UIHelper.get_status_color('完成'))
                    break
            # 加入已完成列表
            if task_id not in self._completed_tasks:
                self._completed_tasks.append(task_id)
            info.pop('remaining_frames', None)
            # 整个任务完成时所有渲染层都补上勾并记录完成
            self._mark_all_layers_completed(task_id)
            self._log(f"分布式任务 {task_id} 全部渲染完成", "SUCCESS")
            
            # 检查是否所有任务都已完成
            pending_ids = getattr(self, '_dist_pending_task_ids', set())
            pending_ids.discard(task_id)
            self._dist_pending_task_ids = pending_ids
            
            # 只有当所有任务都完成时才更新渲染状态和按钮
            if not pending_ids:
                self._is_rendering = False
                self._start_btn.setEnabled(True)
                self._full_speed_btn.setEnabled(False)
                
                # 分布式渲染完成通知
                if self._notify_sound_check.isChecked() or self._notify_alert_check.isChecked():
                    completed = sum(1 for task_id in getattr(self, '_dist_pending_task_ids_original', []) if self._file_info.get(task_id, {}).get('status') == RenderStatus.COMPLETED)
                    failed = sum(1 for task_id in getattr(self, '_dist_pending_task_ids_original', []) if self._file_info.get(task_id, {}).get('status') == RenderStatus.FAILED)
                    
                    if self._notify_sound_check.isChecked():
                        try:
                            winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)
                        except Exception:
                            winsound.Beep(800, 300)
                    
                    if self._notify_alert_check.isChecked():
                        try:
                            msg_title = "分布式渲染完成"
                            msg_body = f"所有分布式渲染任务已完成！\n成功: {completed} 个  |  失败: {failed} 个"
                            self._tray_icon.showMessage(
                                msg_title,
                                msg_body,
                                QSystemTrayIcon.Information,
                                5000
                            )
                        except Exception:
                            try:
                                import subprocess
                                ps_script = f'''
                                [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
                                $template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
                                $textNodes = $template.GetElementsByTagName("text")
                                $textNodes.Item(0).AppendChild($template.CreateTextNode("{msg_title}")) > $null
                                $textNodes.Item(1).AppendChild($template.CreateTextNode("{msg_body}")) > $null
                                $toast = [Windows.UI.Notifications.ToastNotification]::new($template)
                                [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Maya批量渲染").Show($toast)
                                '''
                                # 不加 CREATE_NO_WINDOW 的话，每发一次通知都会闪一个 powershell 黑框
                                subprocess.run(["powershell", "-Command", ps_script], capture_output=True,
                                               timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
                            except Exception:
                                pass

    def _on_dist_task_failed(self, task_id: str, message: str):
        """分布式任务失败，立即记录状态和历史"""
        if task_id in self._file_info:
            info = self._file_info[task_id]
            file_path = info.get('file_path', '')
            info['status'] = RenderStatus.FAILED
            timestamp = self._get_current_time()
            message = message or "分布式 Worker 渲染失败"
            # 计算渲染耗时
            render_duration = ""
            start_times = getattr(self, '_dist_render_start_times', {})
            start_time = start_times.get(task_id, 0)
            if start_time > 0:
                elapsed = time.time() - start_time
                hours = int(elapsed // 3600)
                minutes = int((elapsed % 3600) // 60)
                seconds = int(elapsed % 60)
                if hours > 0:
                    render_duration = f"{hours}小时{minutes}分{seconds}秒"
                elif minutes > 0:
                    render_duration = f"{minutes}分{seconds}秒"
                else:
                    render_duration = f"{seconds}秒"
            self._file_list_manager.set_render_status(task_id, RenderStatus.FAILED, message, timestamp, render_duration)
            self._file_list_manager.clear_priority_frames_completed(task_id)
            self._task_history_manager.add_history(
                task_id,
                RenderStatus.FAILED,
                timestamp,
                message,
                self._get_file_output_path(task_id),
                file_path,
                render_duration
            )
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id or file_item.text(1) == task_id or file_item.text(1).startswith(task_id + ' ['):
                    file_item.setText(0, RenderStatus.FAILED)
                    file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.FAILED))
                    break
            self._log(f"分布式任务 {task_id} 渲染失败: {message}", "ERROR")
            pending_ids = getattr(self, '_dist_pending_task_ids', set())
            pending_ids.discard(task_id)
            self._dist_pending_task_ids = pending_ids

    def _on_dist_task_stopped(self, task_id: str):
        """分布式任务被终止，更新状态为等待中"""
        if task_id in self._file_info:
            info = self._file_info[task_id]
            info['status'] = RenderStatus.PENDING
            # 保存到 file_list.json（使用 task_id）
            self._file_list_manager.set_render_status(task_id, RenderStatus.PENDING, '', self._get_current_time(), '')
            self._file_list_manager.clear_priority_frames_completed(task_id)
            # 更新 UI
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id or file_item.text(1) == task_id or file_item.text(1).startswith(task_id + ' ['):
                    file_item.setText(0, RenderStatus.PENDING)
                    file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PENDING))
                    break
            self._log(f"分布式任务 {task_id} 已终止", "INFO")
            
            # 从待完成列表中移除
            pending_ids = getattr(self, '_dist_pending_task_ids', set())
            pending_ids.discard(task_id)
            self._dist_pending_task_ids = pending_ids

    def _on_dist_all_tasks_done(self):
        """分布式渲染全部任务完成回调"""
        # 检查是否有待处理的优先帧完成状态
        if hasattr(self, '_dist_server') and self._dist_server:
            with self._dist_server.lock:
                if self._dist_server._pending_normal_frames:
                    # 还有暂存的普通帧未分发，不触发全部完成
                    pending_ids = list(self._dist_server._pending_normal_frames.keys())
                    self._log(f"优先帧已完成，等待手动触发剩余帧: {pending_ids}", "INFO")
                    # 标记为非渲染状态，避免关闭时弹窗"渲染任务正在运行"
                    self._is_rendering = False
                    return
        
        self._is_rendering = False
        self._start_btn.setEnabled(True)
        self._pause_btn.setEnabled(False)
        self._stop_btn.setEnabled(False)

        pending_ids = getattr(self, '_dist_pending_task_ids', set())
        # 只收尾"优先帧完成、剩余帧也已渲完"的任务。
        # 其余还在 pending 里的任务（丢帧、计数不一致等）不能直接标完成，否则会掩盖问题。
        to_complete = []
        for task_id in list(pending_ids):
            info = self._file_info.get(task_id, {})
            if info.get('status') == RenderStatus.PRIORITY_COMPLETED and not info.get('remaining_frames'):
                to_complete.append(task_id)
        unfinished = [t for t in pending_ids if t not in to_complete]
        if unfinished:
            self._log(f"以下任务还有帧未渲染完成，未标记为完成: {unfinished}", "WARNING")
        for task_id in to_complete:
            if task_id in self._file_info:
                file_name = self._file_info[task_id].get('file_name', '')
                # 计算渲染耗时
                render_duration = ""
                start_times = getattr(self, '_dist_render_start_times', {})
                start_time = start_times.get(task_id, 0)
                if start_time > 0:
                    elapsed = time.time() - start_time
                    hours = int(elapsed // 3600)
                    minutes = int((elapsed % 3600) // 60)
                    seconds = int(elapsed % 60)
                    if hours > 0:
                        render_duration = f"{hours}小时{minutes}分{seconds}秒"
                    elif minutes > 0:
                        render_duration = f"{minutes}分{seconds}秒"
                    else:
                        render_duration = f"{seconds}秒"
                self._file_list_manager.set_render_status(task_id, RenderStatus.COMPLETED, '', self._get_current_time(), render_duration)
                self._file_info[task_id]['status'] = RenderStatus.COMPLETED
                
                # 更新树形列表中的状态显示
                for i in range(self._file_tree.topLevelItemCount()):
                    file_item = self._file_tree.topLevelItem(i)
                    item_task_id = file_item.data(0, Qt.UserRole)
                    if item_task_id == task_id:
                        file_item.setText(0, RenderStatus.COMPLETED)
                        file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.COMPLETED))
                        break
                
                # 添加到已完成列表，防止重复渲染
                if task_id not in self._completed_tasks:
                    self._completed_tasks.append(task_id)
                self._mark_all_layers_completed(task_id)
            self._task_history_manager.add_history(
                task_id, RenderStatus.COMPLETED, self._get_current_time(), '',
                self._get_file_output_path(task_id),
                self._file_info.get(task_id, {}).get('file_path', ''), render_duration
            )
            self._log(f"任务 {task_id} 渲染完成", "SUCCESS")

        self._dist_pending_task_ids = set()

        # 处理关机倒计时
        if self._shutdown_timeout_check.isChecked():
            self._start_shutdown_timer()

    def _start_master_service(self, port):
        """启动 Master 服务"""
        try:
            from core.dist_render import DistMaster, DiscoveryListener
            self._dist_server = DistMaster(port, self)
            self._dist_server.start()
            
            # 启动 UDP 广播监听
            self._dist_discovery_listener = DiscoveryListener(self)
            self._dist_discovery_listener.start(callback=self._on_worker_discovered)
            
            self._log(f"分布式 Master 服务已启动，端口: {port}", "SUCCESS")
            
            # 如果勾选了"本机也参与渲染"，启动本地 Worker
            if self._config_manager.get_dist_master_as_worker():
                self._start_local_worker(port)
        except Exception as e:
            self._log(f"启动 Master 服务失败: {e}", "ERROR")
    
    def _start_local_worker(self, port):
        """在 Master 本机启动一个本地 Worker 参与渲染"""
        try:
            from core.dist_render import DistWorker
            self._dist_local_worker = DistWorker("127.0.0.1", port, self)
            self._dist_local_worker.start()
            self._log("本机 Worker 已启动，参与渲染任务", "SUCCESS")
        except Exception as e:
            self._log(f"启动本机 Worker 失败: {e}", "WARNING")
    
    def _stop_local_worker(self):
        """停止本机本地 Worker"""
        try:
            if hasattr(self, '_dist_local_worker') and self._dist_local_worker:
                self._dist_local_worker.stop()
                self._dist_local_worker = None
                self._log("本机 Worker 已停止", "INFO")
        except Exception as e:
            self._log(f"停止本机 Worker 失败: {e}", "WARNING")
    
    def _on_worker_discovered(self, ip: str, port: int, name: str):
        """发现 Worker 时的回调"""
        # 更新扫描对话框（如果打开且有效）
        try:
            if hasattr(self, '_scan_dialog') and self._scan_dialog and self._scan_dialog.isVisible():
                self._scan_dialog.update_worker(ip, port, name)
        except Exception:
            pass

    def _start_worker_service(self, port):
        """启动 Worker 服务并连接 Master"""
        master_addr = self._dist_master_addr_edit.text().strip()
        if not master_addr:
            self._log("Worker 模式: 请先设置 Master 地址", "WARNING")
            return

        try:
            from core.dist_render import DistWorker, DiscoveryBroadcaster
            self._dist_client = DistWorker(master_addr, port, self)
            self._dist_client.start()
            
            # 启动 UDP 广播，让 Master 能发现这个 Worker
            hostname = socket.gethostname()
            self._dist_discovery_broadcaster = DiscoveryBroadcaster(port, hostname)
            self._dist_discovery_broadcaster.start()
            
            self._dist_worker_status_label.setText("已连接")
            self._dist_worker_status_label.setStyleSheet("color: #4caf50;")
            self._log(f"Worker 已连接到 Master: {master_addr}:{port}", "SUCCESS")
            self._log(f"Worker 广播已启动: {hostname} ({port})", "INFO")
        except Exception as e:
            self._dist_worker_status_label.setText("连接失败")
            self._dist_worker_status_label.setStyleSheet("color: #f44336;")
            self._log(f"Worker 连接 Master 失败: {e}", "ERROR")

    def _show_node_manager(self):
        """显示节点管理对话框"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QTableWidget, QTableWidgetItem, QHeaderView

        dialog = QDialog(self)
        dialog.setWindowTitle("管理渲染节点")
        dialog.resize(750, 450)
        dialog.setStyleSheet("""
            QDialog { background-color: #2d2d2d; }
            QLabel { color: #e0e0e0; }
            QTableWidget {
                background-color: #1e1e1e; color: #e0e0e0;
                border: 1px solid #555; gridline-color: #444;
            }
            QTableWidget::item { padding: 6px; }
            QHeaderView::section {
                background-color: #3c3c3c; color: #e0e0e0;
                padding: 6px; border: none;
            }
            QPushButton {
                background-color: #3c3c3c; color: #e0e0e0;
                border: 1px solid #555; padding: 6px 16px;
            }
            QPushButton:hover { background-color: #4a4a4a; }
        """)

        layout = QVBoxLayout(dialog)

        # 节点列表
        node_table = QTableWidget()
        node_table.setColumnCount(6)
        node_table.setHorizontalHeaderLabels(["节点 IP", "状态", "当前任务", "当前层", "帧进度", "完成数"])
        node_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        node_table.verticalHeader().setVisible(False)
        layout.addWidget(node_table)

        # 提示
        hint_label = QLabel("提示：任务会在点击'开始渲染'时自动分配到空闲节点")
        hint_label.setStyleSheet("color: #4fc3f7; font-size: 12px; padding: 4px;")
        layout.addWidget(hint_label)

        # 刷新按钮
        btn_layout = QHBoxLayout()
        refresh_btn = QPushButton("刷新")
        close_btn = QPushButton("关闭")
        btn_layout.addStretch()
        btn_layout.addWidget(refresh_btn)
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)

        def refresh_nodes():
            node_table.setRowCount(0)
            if hasattr(self, '_dist_server') and self._dist_server:
                nodes = self._dist_server.get_nodes()
                for worker_id, info in nodes.items():
                    row = node_table.rowCount()
                    node_table.insertRow(row)
                    node_table.setItem(row, 0, QTableWidgetItem(worker_id))
                    node_table.setItem(row, 1, QTableWidgetItem(info.get('status', '空闲')))
                    node_table.setItem(row, 2, QTableWidgetItem(info.get('current_task', '-')))
                    
                    # 帧进度信息
                    current_layer = info.get('current_layer', '-')
                    current_frame = info.get('current_frame', '-')
                    total_frames = info.get('total_frames', '-')
                    
                    if current_layer != '-' and current_frame != '-':
                        node_table.setItem(row, 3, QTableWidgetItem(current_layer))
                        node_table.setItem(row, 4, QTableWidgetItem(f"{current_frame}/{total_frames}"))
                    else:
                        node_table.setItem(row, 3, QTableWidgetItem('-'))
                        node_table.setItem(row, 4, QTableWidgetItem('-'))
                    
                    node_table.setItem(row, 5, QTableWidgetItem(str(info.get('completed', 0))))

        refresh_btn.clicked.connect(refresh_nodes)
        close_btn.clicked.connect(dialog.accept)

        refresh_nodes()
        dialog.exec_()

    def _show_scan_workers_dialog(self):
        """显示扫描 Worker 对话框"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QTableWidget, QTableWidgetItem, QHeaderView
        from core.dist_render import DISCOVERY_PORT

        self._scan_dialog = QDialog(self)
        self._scan_dialog.setWindowTitle("扫描局域网 Worker")
        self._scan_dialog.resize(600, 400)
        self._scan_dialog.setStyleSheet("""
            QDialog { background-color: #2d2d2d; }
            QLabel { color: #e0e0e0; }
            QTableWidget {
                background-color: #1e1e1e; color: #e0e0e0;
                border: 1px solid #555; gridline-color: #444;
            }
            QTableWidget::item { padding: 6px; }
            QHeaderView::section {
                background-color: #3c3c3c; color: #e0e0e0;
                padding: 6px; border: none;
            }
            QPushButton {
                background-color: #3c3c3c; color: #e0e0e0;
                border: 1px solid #555; padding: 6px 16px;
            }
            QPushButton:hover { background-color: #4a4a4a; }
        """)

        layout = QVBoxLayout(self._scan_dialog)

        # 手动添加 Worker
        manual_layout = QHBoxLayout()
        manual_layout.addWidget(QLabel("手动添加:"))
        manual_ip_edit = QLineEdit()
        manual_ip_edit.setPlaceholderText("IP 地址，如 192.168.1.100")
        manual_ip_edit.setStyleSheet("background-color: #1e1e1e; color: #e0e0e0; border: 1px solid #555; padding: 4px;")
        manual_port_edit = QLineEdit()
        manual_port_edit.setPlaceholderText("端口")
        manual_port_edit.setText(str(DISCOVERY_PORT))
        manual_port_edit.setFixedWidth(70)
        manual_port_edit.setStyleSheet("background-color: #1e1e1e; color: #e0e0e0; border: 1px solid #555; padding: 4px;")
        manual_add_btn = QPushButton("添加")
        manual_add_btn.setStyleSheet("background-color: #4caf50; color: white; border: none; padding: 4px 12px;")
        manual_layout.addWidget(manual_ip_edit)
        manual_layout.addWidget(manual_port_edit)
        manual_layout.addWidget(manual_add_btn)
        layout.addLayout(manual_layout)

        # 提示标签
        hint_label = QLabel("正在扫描局域网内已开启 Worker 模式的电脑...")
        hint_label.setStyleSheet("color: #4fc3f7; font-size: 12px;")
        layout.addWidget(hint_label)

        # Worker 列表
        worker_table = QTableWidget()
        worker_table.setColumnCount(4)
        worker_table.setHorizontalHeaderLabels(["电脑名称", "IP 地址", "端口", "操作"])
        worker_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        worker_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        worker_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        worker_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        worker_table.verticalHeader().setVisible(False)
        layout.addWidget(worker_table)

        # 按钮
        btn_layout = QHBoxLayout()
        refresh_btn = QPushButton("刷新")
        close_btn = QPushButton("关闭")
        btn_layout.addStretch()
        btn_layout.addWidget(refresh_btn)
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)

        def refresh_workers():
            worker_table.setRowCount(0)
            if hasattr(self, '_dist_discovery_listener') and self._dist_discovery_listener:
                workers = self._dist_discovery_listener.get_discovered_workers()
                if workers:
                    hint_label.setText(f"发现 {len(workers)} 个 Worker 节点")
                    hint_label.setStyleSheet("color: #4caf50; font-size: 12px;")
                else:
                    hint_label.setText("正在扫描局域网内已开启 Worker 模式的电脑...")
                    hint_label.setStyleSheet("color: #4fc3f7; font-size: 12px;")
                for key, info in workers.items():
                    row = worker_table.rowCount()
                    worker_table.insertRow(row)
                    # 发现列表按 ip:port 记录（一机多 Worker 不会互相覆盖）
                    ip = info.get('ip') or key.split(':')[0]
                    worker_table.setItem(row, 0, QTableWidgetItem(info.get('name', '未知')))
                    worker_table.setItem(row, 1, QTableWidgetItem(ip))
                    worker_table.setItem(row, 2, QTableWidgetItem(str(info.get('port', 0))))
                    
                    # 连接按钮
                    connect_btn = QPushButton("连接")
                    connect_btn.setStyleSheet("background-color: #4caf50; color: white; border: none; padding: 4px 12px;")
                    connect_btn.clicked.connect(lambda checked, addr=ip, port=info.get('port', 0): self._connect_to_discovered_worker(addr, port))
                    worker_table.setCellWidget(row, 3, connect_btn)

        def update_worker(ip, port, name):
            """更新 Worker 信息（由回调调用）"""
            refresh_workers()

        # 将 update_worker 方法绑定到对话框
        self._scan_dialog.update_worker = update_worker

        refresh_btn.clicked.connect(refresh_workers)
        close_btn.clicked.connect(self._scan_dialog.accept)
        
        def manual_add_worker():
            """手动添加 Worker"""
            ip = manual_ip_edit.text().strip()
            port_text = manual_port_edit.text().strip()
            if not ip:
                return
            try:
                port = int(port_text) if port_text else DISCOVERY_PORT
            except ValueError:
                port = DISCOVERY_PORT
            self._connect_to_discovered_worker(ip, port)
            self._scan_dialog.accept()
        
        manual_add_btn.clicked.connect(manual_add_worker)
        manual_ip_edit.returnPressed.connect(manual_add_worker)

        # 自动刷新定时器
        auto_refresh_timer = QTimer()
        auto_refresh_timer.timeout.connect(refresh_workers)
        auto_refresh_timer.start(2000)  # 每 2 秒刷新一次

        refresh_workers()
        self._scan_dialog.exec_()
        auto_refresh_timer.stop()
        self._scan_dialog = None

    def _connect_to_discovered_worker(self, ip: str, port: int):
        """连接到发现的 Worker"""
        if port == 0:
            port = self._dist_port_spin.value()
        
        # 更新 Master 地址输入框
        self._dist_master_addr_edit.setText(ip)
        self._dist_port_spin.setValue(port)
        
        self._log(f"已选择 Worker: {ip}:{port}，请点击'开始渲染'连接", "INFO")
        
        # 关闭扫描对话框
        if hasattr(self, '_scan_dialog') and self._scan_dialog:
            self._scan_dialog.accept()

    def _finalize_dist_all_layers_completed(self, task_id: str, info: dict):
        """分布式任务的所有渲染层都已有完成记录时，直接按完成收尾，不再分发"""
        timestamp = self._get_current_time()
        self._file_list_manager.set_render_status(
            task_id, RenderStatus.COMPLETED, "所有渲染层已完成", timestamp, "")
        if task_id not in self._completed_tasks:
            self._completed_tasks.append(task_id)
        self._update_task_status(task_id, RenderStatus.COMPLETED)
        try:
            self._task_history_manager.add_history(
                task_id, RenderStatus.COMPLETED, timestamp, "所有渲染层已完成",
                self._get_file_output_path(task_id), info.get('file_path', ''), "")
        except Exception:
            pass
        self._log(f"任务 {task_id} 的所有渲染层已完成，跳过重复渲染", "INFO")

    def _start_dist_render_tasks(self, skip_completed: bool, selected_files: list, skip_priority_completed: bool, restart_all: bool):
        """分布式渲染：Master 模式分发任务"""
        print(f"[DEBUG] _start_dist_render_tasks called, _dist_server={getattr(self, '_dist_server', 'NOT_SET')}")
        if not hasattr(self, '_dist_server') or not self._dist_server:
            self._log("分布式渲染: Master 服务未启动", "ERROR")
            return

        if getattr(self, '_persistent_process_check', None) and self._persistent_process_check.isChecked():
            self._log(
                "提示: 分布式渲染时 Worker 按帧任务各自启动 Render.exe，"
                "「启用进程渲染」不生效（仅单机渲染使用）",
                "WARNING",
            )

        maya_exe = self._maya_combo.currentData()
        print(f"[DEBUG] maya_exe={maya_exe}, exists={os.path.exists(maya_exe) if maya_exe else False}")
        if not maya_exe or not os.path.exists(maya_exe):
            self._log("错误: Maya 渲染器路径无效", "ERROR")
            return

        output_path = self._output_edit.text()
        output_template_enabled = self._output_template_enabled_check.isChecked()
        output_template = self._output_template_edit.text()

        try:
            if self._timeout_check.isChecked():
                timeout_minutes = int(self._timeout_edit.text())
                timeout_seconds = timeout_minutes * 60
            else:
                timeout_seconds = 0
        except ValueError:
            timeout_seconds = 0

        # 收集需要渲染的任务
        task_list = []
        pending_confirm_count = 0
        for task_id, info in self._file_info.items():
            print(f"[DEBUG] Checking task_id={task_id}, disabled={info.get('disabled', False)}, layers={info.get('layers', [])}, status={info.get('status', 'N/A')}")
            if info.get('disabled', False):
                print(f"[DEBUG]   -> skipped: disabled")
                continue
            if selected_files and task_id not in selected_files:
                print(f"[DEBUG]   -> skipped: not in selected_files")
                continue
            if skip_completed and task_id in self._completed_tasks:
                print(f"[DEBUG]   -> skipped: completed")
                continue
            if task_id in self._pending_layer_previews or info.get('status') == RenderStatus.PENDING_CONFIRM:
                pending_confirm_count += 1
                continue

            layers = info.get('layers', [])
            if not layers:
                layer_frames = info.get('layer_frames', {})
                layers = [k for k in layer_frames.keys() if k]

            # 官方行为：批渲染只渲染开启 Renderable 的层，关闭的层不分发
            declared_layers = len(layers)
            layers = [l for l in layers if self._is_layer_renderable(info, l)]
            if declared_layers and not layers:
                self._log("{}：所有渲染层都已关闭可渲染，跳过分发".format(os.path.basename(info.get('file_path', ''))), "INFO")
                continue

            # 已经渲染完成并打勾记录的层不再重复分发
            completed_layers = set(info.get('completed_layers') or [])
            if layers and completed_layers:
                skipped_layers = [l for l in layers if l in completed_layers]
                if skipped_layers:
                    self._log(f"任务 {task_id} 跳过已完成的渲染层: {', '.join(str(l) for l in skipped_layers)}", "INFO")
                layers = [l for l in layers if l not in completed_layers]
                if not layers:
                    self._finalize_dist_all_layers_completed(task_id, info)
                    continue

            # 获取文件预设（用于模板解析）
            file_preset_name = self._config_manager.get_file_preset(task_id)
            file_preset = None
            if file_preset_name:
                file_preset = self._config_manager.get_preset(file_preset_name)
                self._log(f"文件 {task_id} 使用预设: {file_preset_name}, 渲染器: {file_preset.get('renderer', 'N/A') if file_preset else 'N/A'}", "DEBUG")

            # 获取该文件的输出路径（优先级：自定义 > 预设 > 全局）
            file_output = output_path
            file_template = ""
            file_template_enabled = False

            if info.get('use_custom_output', False) and info.get('custom_output_path'):
                file_output = info['custom_output_path']
            elif info.get('custom_output_template'):
                file_template = info['custom_output_template']
                file_template_enabled = info.get('custom_template_enabled', False)
            elif file_preset:
                # 预设输出路径
                if file_preset.get('output_path'):
                    file_output = file_preset['output_path']
                # 预设输出模板（仅在预设输出路径未设置时）
                if file_preset.get('output_template'):
                    file_template = file_preset['output_template']
                    file_template_enabled = file_preset.get('output_template_enabled', False)
            elif output_template:
                file_template = output_template
                file_template_enabled = output_template_enabled

            # 如果启用了模板，解析模板生成输出路径
            if file_template and file_template_enabled:
                file_output = self._resolve_output_template(file_output, info['file_path'], file_template)
            # 如果没有输出路径，使用文件所在目录（与非分布式一致）
            if not file_output:
                file_output = os.path.dirname(info['file_path'])

            # 构建每层的帧范围数据
            layer_frame_data = []
            layer_frames = info.get('layer_frames', {})
            def _get_valid_frame_range(frame_info):
                """允许从零帧或负帧开始，未指定范围时沿用场景设置。"""
                try:
                    sf = frame_info.get('start_frame')
                    ef = frame_info.get('end_frame')
                    bf = frame_info.get('by_frame', 1)
                    if sf in (None, '') or ef in (None, ''):
                        return None
                    sf, ef, bf = map(frame_number, (sf, ef, bf))
                    if ef >= sf and bf > 0:
                        return (sf, ef, bf)
                    return None
                except (ValueError, TypeError):
                    return None
            # 按文件保存的层列表顺序构建帧数据
            if layers:
                for layer in layers:
                    frame_info = layer_frames.get(layer, {})
                    frame_range = _get_valid_frame_range(frame_info)
                    entry = {
                        'layer_name': layer,
                        'start_frame': frame_range[0] if frame_range else '',
                        'end_frame': frame_range[1] if frame_range else '',
                        'by_frame': frame_range[2] if frame_range else '',
                    }
                    # 传递优先帧和序列帧（与非分布式一致）
                    if frame_info.get('priority_frames'):
                        entry['priority_frames'] = list(frame_info['priority_frames'])
                    if frame_info.get('seq_frames'):
                        entry['seq_frames'] = list(frame_info['seq_frames'])
                    layer_frame_data.append(entry)
            else:
                # 没有显式层列表时，从 layer_frames 的 key 中获取
                for k, v in layer_frames.items():
                    # 跳过 masterLayer（Maya 默认层，不应参与渲染）和已完成记录的层
                    if k == 'masterLayer' or k in completed_layers:
                        continue
                    frame_range = _get_valid_frame_range(v)
                    entry = {
                        'layer_name': k,
                        'start_frame': frame_range[0] if frame_range else '',
                        'end_frame': frame_range[1] if frame_range else '',
                        'by_frame': frame_range[2] if frame_range else '',
                    }
                    if v.get('priority_frames'):
                        entry['priority_frames'] = list(v['priority_frames'])
                    if v.get('seq_frames'):
                        entry['seq_frames'] = list(v['seq_frames'])
                    layer_frame_data.append(entry)
            self._log(f"layer_frame_data: {layer_frame_data}", "DEBUG")

            # 如果没有任何层帧数据，按"无层模式"创建空帧条目
            if not layer_frame_data:
                self._log(f"文件 {task_id} 无渲染层，使用无层模式", "INFO")
                layer_frame_data.append({
                    'layer_name': '',
                    'start_frame': '',
                    'end_frame': '',
                    'by_frame': '',
                })

            # 获取渲染器：手动设置 > 文件预设 > 全局设置
            has_explicit_renderer = 'renderer' in info and info['renderer'] and info['renderer'] != 'file_parser'
            if has_explicit_renderer:
                renderer = info['renderer']
                self._log(f"文件 {task_id} 渲染器来源: 自定义 = {renderer}", "DEBUG")
            elif file_preset and file_preset.get('renderer') and file_preset['renderer'] != 'file_parser':
                renderer = file_preset['renderer']
                self._log(f"文件 {task_id} 渲染器来源: 预设 = {renderer}", "DEBUG")
            else:
                selected_renderer = self._renderer_combo.currentText()
                if selected_renderer == "file_parser":
                    renderer = ""
                else:
                    renderer = selected_renderer
                self._log(f"文件 {task_id} 渲染器来源: 全局 = {renderer}", "DEBUG")

            # 获取 Maya 路径：自定义 > 预设 > 全局设置
            task_maya_exe = maya_exe
            if file_preset and file_preset.get('maya_version'):
                for i in range(self._maya_combo.count()):
                    if self._maya_combo.itemText(i) == file_preset['maya_version']:
                        task_maya_exe = self._maya_combo.itemData(i)
                        break

            # 获取跳过已存在帧设置
            if info.get('skip_existing_frames') is not None:
                task_skip_existing = info['skip_existing_frames']
                task_skip_renderer = info.get('skip_renderer', None)
                task_skip_compatible = info.get('skip_compatible_mode') if info.get('skip_compatible_mode') is not None else False
            elif file_preset and 'skip_existing_frames' in file_preset:
                task_skip_existing = file_preset['skip_existing_frames']
                task_skip_renderer = file_preset.get('skip_renderer', None)
                task_skip_compatible = file_preset.get('skip_compatible_mode', False)
            else:
                task_skip_existing = self._skip_existing_check.isChecked() if hasattr(self, '_skip_existing_check') else False
                task_skip_renderer = None
                task_skip_compatible = self._skip_compatible_check.isChecked() if hasattr(self, '_skip_compatible_check') else False

            # 获取超时设置：自定义 > 文件预设 > 全局设置
            task_timeout_text = None
            task_timeout_enabled = None
            # 文件自定义超时
            if info.get('timeout'):
                task_timeout_text = info['timeout']
                task_timeout_enabled = True
            if info.get('timeout_enabled') is not None:
                task_timeout_enabled = info['timeout_enabled']
            # 预设超时（自定义未设置时）
            if task_timeout_text is None and file_preset and file_preset.get('timeout'):
                task_timeout_text = file_preset['timeout']
            if task_timeout_enabled is None and file_preset and 'timeout_enabled' in file_preset:
                task_timeout_enabled = file_preset['timeout_enabled']
            # 全局超时（兜底）
            if task_timeout_text is None:
                task_timeout_text = self._timeout_edit.text() if hasattr(self, '_timeout_edit') else ''
            if task_timeout_enabled is None:
                task_timeout_enabled = self._timeout_check.isChecked() if hasattr(self, '_timeout_check') else False
            try:
                if task_timeout_enabled and task_timeout_text:
                    task_timeout_seconds = int(task_timeout_text) * 60
                else:
                    task_timeout_seconds = 0
            except ValueError:
                task_timeout_seconds = 0

            # 获取项目路径（优先级：文件自身 > 层帧数据 > 文件预设中的路径）
            task_project_path = None
            if info.get('project_path'):
                task_project_path = info['project_path']
            elif file_preset and file_preset.get('project_path'):
                task_project_path = file_preset['project_path']
            if not task_project_path:
                # 从第一层的帧数据中获取 project_path（与非分布式一致）
                first_layer = layers[0] if layers else (list(layer_frames.keys())[0] if layer_frames else None)
                if first_layer:
                    first_layer_info = layer_frames.get(first_layer, {})
                    layer_proj = first_layer_info.get('project_path')
                    if layer_proj:
                        task_project_path = layer_proj.replace('\\', '/')

            # 获取 GPU 加速设置：自定义 > 文件预设 > 全局设置
            task_gpu_accel = None
            task_gpu_device = ''
            # 自定义
            if info.get('use_custom_gpu'):
                task_gpu_accel = info.get('gpu_accel', False)
                task_gpu_device = info.get('gpu_device', '')
            # 预设
            if task_gpu_accel is None and file_preset:
                if file_preset.get('gpu_accel') is not None:
                    task_gpu_accel = file_preset['gpu_accel']
                    task_gpu_device = file_preset.get('gpu_device', '')
            # 全局
            if task_gpu_accel is None:
                task_gpu_accel = self._gpu_accel_check.isChecked() if hasattr(self, '_gpu_accel_check') else False
                if task_gpu_accel and hasattr(self, '_gpu_device_edit'):
                    task_gpu_device = self._gpu_device_edit.text().strip()

            # 获取渲染线程数设置：自定义 > 文件预设 > 全局设置
            task_multi_thread = None
            task_thread_count = None
            # 自定义
            if info.get('use_custom_threads'):
                task_multi_thread = info.get('multi_thread', False)
                task_thread_count = info.get('thread_count', 0)
            # 预设
            if task_multi_thread is None and file_preset:
                if file_preset.get('multi_thread') is not None:
                    task_multi_thread = file_preset['multi_thread']
                    task_thread_count = file_preset.get('thread_count', 0)
            # 全局
            if task_multi_thread is None:
                task_multi_thread = self._multi_thread_check.isChecked() if hasattr(self, '_multi_thread_check') else False
                task_thread_count = self._thread_count_spin.value() if (task_multi_thread and hasattr(self, '_thread_count_spin')) else 0

            # 获取输出格式设置（仅全局设置）
            task_override_format = self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False
            task_output_format = self._output_format_combo.currentText() if (task_override_format and hasattr(self, '_output_format_combo')) else None
            
            # 获取名称格式设置（仅全局设置）
            task_override_name = self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False
            task_name_format = self._name_format_combo.currentText() if (task_override_name and hasattr(self, '_name_format_combo')) else None
            
            # 获取渲染尺寸设置（仅全局设置）
            task_override_resolution = self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False
            task_resolution_width = self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920
            task_resolution_height = self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080

            # 获取环境变量
            task_env_vars = self._custom_env_vars
            if info.get('use_custom_env_vars', False) and info.get('custom_env_vars'):
                task_env_vars = info['custom_env_vars']
            elif file_preset and file_preset.get('env_vars'):
                task_env_vars = file_preset['env_vars']

            # 获取插件设置
            task_plugins = self._custom_plugins
            if info.get('use_custom_plugins', False) and info.get('custom_plugins'):
                task_plugins = info['custom_plugins']
            elif file_preset and file_preset.get('plugins'):
                task_plugins = file_preset['plugins']

            task_data = {
                'task_id': task_id,
                'file_name': task_id,
                'file_path': info['file_path'],
                'maya_exe': task_maya_exe,
                'renderer': renderer,
                'layers': layers,
                'layer_frame_data': layer_frame_data,
                'output_path': file_output,
                'override_resolution': task_override_resolution,
                'resolution_width': task_resolution_width,
                'resolution_height': task_resolution_height,
                'override_format': task_override_format,
                'output_format': task_output_format,
                'override_name': task_override_name,
                'name_format': task_name_format,
                'timeout': task_timeout_seconds,
                'skip_existing_frames': task_skip_existing,
                'skip_renderer': task_skip_renderer,
                'skip_compatible_mode': task_skip_compatible,
                'concurrent_frames': self._config_manager.get_dist_concurrent_frames(),
                'project_path': task_project_path,
                'gpu_accel': task_gpu_accel,
                'gpu_device': task_gpu_device,
                'thread_count': task_thread_count,
                'env_vars': task_env_vars,
                'plugins': task_plugins,
                'render_layer_mode': info.get('render_layer_mode', ''),
                'preset_path': self._config_manager.get_dist_preset_path(),
                'clean_env': self._clean_env_check.isChecked(),
                'show_env_log': self._show_env_log_check.isChecked() if hasattr(self, '_show_env_log_check') else False,
            }
            task_list.append(task_data)

        if pending_confirm_count > 0:
            self._log(
                f"跳过 {pending_confirm_count} 个待确认渲染层的镜头，请双击镜头确认后再渲染",
                "WARNING")
        if not task_list:
            self._log("分布式渲染: 没有需要分发的任务", "INFO")
            print(f"[DEBUG] task_list is empty! _completed_tasks={self._completed_tasks}, skip_completed={skip_completed}")
            return

        # 显示输出路径信息
        for task in task_list:
            self._log(f"任务 {task['task_id']} 输出路径: {task['output_path']}", "INFO")

        print(f"[DEBUG] task_list has {len(task_list)} tasks, proceeding to set rendering state")

        # 立即设置渲染状态，避免暂停按钮点击无效
        self._is_rendering = True
        self._start_btn.setEnabled(False)
        self._pause_btn.setEnabled(True)
        self._stop_btn.setEnabled(True)

        # 记录本次分发的任务ID，用于全部完成后标记状态
        self._dist_pending_task_ids = set(task['task_id'] for task in task_list)
        self._dist_pending_task_ids_original = list(task['task_id'] for task in task_list)
        # 记录每个任务的渲染开始时间，用于计算渲染耗时
        start_time = time.time()
        start_time_text = self._get_current_time()
        if not hasattr(self, '_dist_render_start_times'):
            self._dist_render_start_times = {}
        for task in task_list:
            self._dist_render_start_times[task['task_id']] = start_time
            # 历史记录里的开始时间
            self._task_history_manager.set_start_time(task['task_id'], start_time_text)

        # 在后台线程中分发任务，避免阻塞 UI
        def _dispatch_in_thread():
            dispatched = 0
            for task in task_list:
                task_id = task.get('task_id', '')
                try:
                    self._dist_server.assign_task(task)
                    dispatched += 1
                except Exception as e:
                    # 单个任务分发失败不能静默吞掉，否则 UI 会一直停在渲染中
                    self._log(f"任务 {task_id} 分发失败: {e}", "ERROR")
                    pending_ids = getattr(self, '_dist_pending_task_ids', set())
                    pending_ids.discard(task_id)
                    self._dist_pending_task_ids = pending_ids
                    if hasattr(self, 'signals') and hasattr(self.signals, 'dist_task_failed'):
                        self.signals.dist_task_failed.emit(task_id, f"分发失败: {e}")
            
            # 回到主线程更新 UI（状态已在上面设置）
            def _on_done():
                self._log(f"已分发 {dispatched} 个任务到分布式渲染队列", "SUCCESS")
                if dispatched == 0:
                    # 没有任何任务进入队列，恢复 UI 状态
                    self._is_rendering = False
                    self._start_btn.setEnabled(True)
                    self._pause_btn.setEnabled(False)
                    self._stop_btn.setEnabled(False)

            from PyQt5.QtCore import QTimer
            QTimer.singleShot(0, _on_done)

        import threading
        t = threading.Thread(target=_dispatch_in_thread, daemon=True)
        t.start()

    # ==================== 属性配置面板实时保存方法 ====================
    
    def _on_prop_multi_thread_changed(self, state):
        """多线程渲染设置改变时实时保存"""
        self._config_manager.set('prop_multi_thread', state == 2)
        self._config_manager.save_config()

    def _on_prop_thread_count_changed(self, value):
        """线程数设置改变时实时保存"""
        self._config_manager.set('prop_thread_count', value)
        self._config_manager.save_config()

    def _on_prop_gpu_accel_changed(self, state):
        """GPU加速设置改变时实时保存"""
        self._config_manager.set('prop_gpu_accel', state == 2)
        self._config_manager.save_config()

    def _on_prop_gpu_device_changed(self, text):
        """GPU设备设置改变时实时保存"""
        self._config_manager.set('prop_gpu_device', text)
        self._config_manager.save_config()

    def _on_prop_parallel_render_changed(self, state):
        """并行渲染设置改变时实时保存"""
        self._config_manager.set('parallel_render', state == 2)
        self._config_manager.save_config()

    def _on_prop_parallel_count_changed(self, value):
        """并行任务数设置改变时实时保存"""
        self._config_manager.set('parallel_count', value)
        self._config_manager.save_config()

    def _on_prop_persistent_layer_render_changed(self, state):
        """分层渲染设置改变时实时保存"""
        self._config_manager.set('persistent_layer_render', state == 2)
        self._config_manager.save_config()

    def _on_prop_fps_override_changed(self, state):
        """覆盖帧率开关改变时实时保存"""
        enabled = state == 2
        self._fps_override_combo.setEnabled(enabled)
        self._config_manager.set('prop_fps_override', enabled)
        self._config_manager.save_config()

    def _on_prop_fps_value_changed(self, index):
        """覆盖帧率取值改变时实时保存"""
        self._config_manager.set('prop_fps_value', self._fps_override_combo.itemData(index))
        self._config_manager.save_config()

    def _on_prop_override_resolution_changed(self, state):
        """渲染尺寸覆盖设置改变时实时保存"""
        self._config_manager.set('prop_override_resolution', state == 2)
        self._config_manager.save_config()

    def _on_prop_resolution_width_changed(self, value):
        """分辨率宽度设置改变时实时保存"""
        self._config_manager.set('prop_res_width', value)
        self._config_manager.save_config()

    def _on_prop_resolution_height_changed(self, value):
        """分辨率高度设置改变时实时保存"""
        self._config_manager.set('prop_res_height', value)
        self._config_manager.save_config()

    def _on_prop_override_format_changed(self, state):
        """输出格式覆盖设置改变时实时保存"""
        self._config_manager.set('prop_override_format', state == 2)
        self._config_manager.save_config()

    def _on_prop_output_format_changed(self, text):
        """输出格式设置改变时实时保存"""
        self._config_manager.set('prop_output_format', text)
        self._config_manager.save_config()

    def _on_prop_override_name_changed(self, state):
        """名称格式覆盖设置改变时实时保存"""
        self._config_manager.set('prop_override_name', state == 2)
        self._config_manager.save_config()

    def _on_prop_name_format_changed(self, text):
        """名称格式设置改变时实时保存"""
        self._config_manager.set('prop_name_format', text)
        self._config_manager.save_config()
    def _on_parse_file_toggled(self, state):
        """解析文件开关切换时保存配置"""
        self._config_manager.set_parse_file_enabled(state == 2)
        self._config_manager.save_config()

    def _on_parse_preview_toggled(self, state):
        """解析预览开关切换时保存配置"""
        self._config_manager.set_parse_preview_enabled(state == 2)
        self._config_manager.save_config()

    def _on_play_sound_toggled(self, state):
        """播放提示音开关切换时保存配置"""
        self._config_manager.set_play_sound_on_complete(state == 2)
        self._config_manager.save_config()

    def _on_auto_queue_new_files_toggled(self, state):
        """渲染中自动排队开关切换时保存配置"""
        self._config_manager.set_auto_render_added_files(state == 2)
        self._config_manager.save_config()

    def _on_notification_toggled(self, state):
        """弹出通知开关切换时保存配置"""
        self._config_manager.set_show_notification_on_complete(state == 2)
        self._config_manager.save_config()

    def _start_async_parse(self, file_path: str, file_name: str):
        """启动异步文件解析（队列模式，避免阻塞主线程）"""
        # 重新解析时丢弃该镜头之前待确认的预览结果
        self._pending_layer_previews.pop(file_name, None)
        # 加入解析队列
        self._parse_queue.append((file_path, file_name))
        
        # 如果当前没有解析任务，启动第一个
        if not self._is_parsing:
            self._process_parse_queue()

    def _reparse_files(self, task_ids):
        """右键「解析文件」：重新解析，解析完成后自动展开层列表。"""
        targets = [t for t in task_ids if t in self._file_info]
        if not targets:
            return

        # 记下这些文件，解析完成后自动展开
        self._expand_after_parse.update(targets)
        self._log("开始解析 {} 个文件...".format(len(targets)), "INFO")

        for task_id in targets:
            info = self._file_info[task_id]
            file_path = info.get('file_path', '')
            if file_path and os.path.exists(file_path):
                self._start_async_parse(file_path, task_id)

    def _process_parse_queue(self):
        """处理解析队列"""
        if not self._parse_queue:
            self._is_parsing = False
            return
        
        self._is_parsing = True
        file_path, file_name = self._parse_queue.pop(0)
        
        # 轮到某个文件解析时，状态标记为「解析中」
        self._update_task_status(file_name, RenderStatus.PARSING)
        
        # 解析本身在工作线程里跑，这里不再等待——等它结束会阻塞界面
        worker = FileParseWorker(
            file_path,
            file_name,
            False,
            use_mayapy=self._mayapy_parse_check.isChecked(),
            render_layer_mode=self._current_render_layer_mode(),
            renderer=self._parse_renderer_for(file_name),
            mayapy_path=self._mayapy_for(file_name),
            parent=self,
        )
        self._parse_worker = worker
        worker.parse_finished.connect(self._on_parse_finished)
        worker.parse_error.connect(self._on_parse_error)
        worker.parse_cancelled.connect(self._on_parse_cancelled)
        worker.parse_progress.connect(self._on_parse_progress)
        # 结束后自行释放，避免线程对象被提前回收
        worker.finished.connect(lambda w=worker: self._release_parse_worker(w))
        worker.start()

    def _release_parse_worker(self, worker):
        """解析线程结束后释放引用。"""
        if self._parse_worker is worker:
            self._parse_worker = None
        worker.deleteLater()

    def _on_parse_finished(self, file_path: str, task_id: str, file_name: str, layers: list, settings: dict):
        """解析完成后的处理"""
        if task_id not in self._file_info:
            return

        # 记录场景用的是传统渲染层还是 Render Setup：渲染时要据此决定是否
        # 让 Maya 以传统渲染层模式启动，否则老场景会被当成"没有可渲染层"
        parsed_mode = settings.get('render_layer_mode')
        if parsed_mode in ('legacy', 'renderSetup'):
            self._file_info[task_id]['render_layer_mode'] = parsed_mode
            self._file_list_manager.set_file_setting(task_id, 'render_layer_mode', parsed_mode)

        # 解析结束，状态回到等待中
        self._update_task_status(task_id, RenderStatus.PENDING)

        self._log(f"Parse finished for {file_name}: start_frame={settings['start_frame']}, end_frame={settings['end_frame']}, by_frame={settings.get('by_frame', 1.0)}", "DEBUG")

        # 一个渲染层都没读到：最常见的原因是「解析方式」和场景实际用的层系统对不上
        # （例如对传统渲染层的场景强制按 Render Setup 解析）。这种必须报出来，
        # 否则会掉进下面的「所有渲染层已存在」分支，被一条 INFO 掩盖成"解析成功"
        if not layers:
            mode = self._current_render_layer_mode()
            mode_label = {
                'auto': '自动（按场景判定）',
                'legacy': '传统渲染层',
                'renderSetup': 'Render Setup',
            }.get(mode, mode)
            self._log("解析未读到任何渲染层 {}，当前解析方式: {}".format(file_name, mode_label), "WARNING")
            self._notify_parse_problem(task_id, file_name, (
                "没有读到任何渲染层。\n\n"
                "当前解析方式：{}\n\n"
                "建议改用「自动（按场景判定）」重新解析；".format(mode_label)))
            self._process_parse_queue()
            return

        # 更新文件信息
        info = self._file_info[task_id]

        # 记录每个层的「可渲染(Renderable)」状态：UI 标注用，渲染/提交时跳过关闭的层
        info['layer_renderable'] = dict(settings.get('layer_renderable') or {})

        # 引用文件自带的 master 层（defaultRenderLayer1/2…）不是可渲染层，
        # 旧缓存里可能还留着，解析时顺手清掉
        info['layers'] = [l for l in (info.get('layers') or [])
                          if l == 'defaultRenderLayer' or not is_master_render_layer(l)]
        for stale in [l for l in (info.get('layer_frames') or {})
                      if l != 'defaultRenderLayer' and is_master_render_layer(l)]:
            info['layer_frames'].pop(stale, None)

        # 场景里关闭了「可渲染(Renderable)」的层不显示、也不渲染；
        # 用户手动勾选加入过的（override）保留
        info['layers'] = filter_renderable_layers(
            info.get('layers'), info['layer_renderable'],
            info.get('layer_renderable_override'))
        
        # 保存用户手动设置的配置（刷新时保留）
        saved_camera = info.get('camera')
        saved_renderer = info.get('renderer')
        saved_custom_output = info.get('custom_output_path')
        saved_use_custom_output = info.get('use_custom_output', False)
        saved_skip_existing = info.get('skip_existing_frames', False)
        saved_skip_renderer = info.get('skip_renderer')
        
        # 检查是否已有保存的帧数据（加载时预加载的数据）
        has_saved_frames = bool(info.get('layer_frames'))
        
        # 如果勾选了预览且 mayapy 解析已开启，弹出预览对话框
        if (getattr(self, '_parse_preview_check', None) and self._parse_preview_check.isChecked()
                and getattr(self, '_mayapy_parse_check', None) and self._mayapy_parse_check.isChecked()
                and not has_saved_frames):
            global_start = settings['start_frame']
            global_end = settings['end_frame']
            # 先保存用户已设置的帧数据
            saved_layer_frames = info.get('layer_frames', {})
            # 先设置 layer_frames 供预览对话框使用
            # 使用 parser 返回的 layer_frames 数据，如果层没有覆盖则使用全局帧范围，最后保留用户已设置的数据
            info['layer_frames'] = {}
            parser_layer_frames = settings.get('layer_frames', {})
            for layer in layers:
                # 优先使用用户已保存的帧数据
                if layer in saved_layer_frames:
                    info['layer_frames'][layer] = saved_layer_frames[layer].copy()
                # 其次使用 parser 返回的层帧数据
                elif layer in parser_layer_frames:
                    info['layer_frames'][layer] = parser_layer_frames[layer].copy()
                # 最后使用全局帧范围
                else:
                    info['layer_frames'][layer] = {
                        'start_frame': global_start,
                        'end_frame': global_end,
                        'by_frame': settings.get('by_frame', 1.0),
                        'total_frames': global_end - global_start + 1 if global_end >= global_start else 1
                    }
            # 弹出预览对话框（只显示新层，已存在的层不重复显示）
            existing_layers_set = set(info.get('layers', []))
            new_only_layers = [l for l in layers if l not in existing_layers_set]
            # 构建只包含新层的 layer_frames
            new_layer_frames = {l: info['layer_frames'][l] for l in new_only_layers if l in info['layer_frames']}
            if not new_only_layers:
                # 所有层都已存在，跳过预览，直接使用已有层数据
                info['resolution'] = settings['resolution']
                info['cameras'] = settings['cameras']
                info['renderer'] = settings['renderer']
                # 保存（使用 task_id）
                self._file_list_manager.set_file_setting(task_id, 'layers', info['layers'])
                self._file_list_manager.set_file_setting(task_id, 'layer_frames', info['layer_frames'])
                self._file_list_manager.save()
                self._log(f"所有渲染层已存在，跳过添加: {file_name}", "INFO")
                self._auto_queue_new_file(task_id)
                self._process_parse_queue()
                return
            # 暂不弹窗阻塞解析队列：把解析结果暂存为「待确认」，
            # 用户双击该镜头时再弹出渲染层预览确认框。
            candidate_frames = {
                l: info['layer_frames'][l].copy()
                for l in layers if l in info['layer_frames']
            }
            # 未确认前不写入 info 的层与帧数据，保留镜头原有设置
            info['layer_frames'] = saved_layer_frames
            info['resolution'] = settings['resolution']
            info['cameras'] = settings['cameras']
            if settings.get('fps') is not None:
                info['fps'] = settings['fps']
                self._file_list_manager.set_file_setting(task_id, 'fps', info['fps'])
            if not saved_renderer and settings.get('renderer'):
                info['renderer'] = settings['renderer']
            self._pending_layer_previews[task_id] = {
                'file_name': file_name,
                'layers': list(layers),
                'layer_frames': candidate_frames,
                'global_start': global_start,
                'global_end': global_end,
                'fps': settings.get('fps'),
                'layer_renderable': dict(settings.get('layer_renderable') or {}),
            }
            self._update_file_row(task_id, file_name)
            self._update_task_status(task_id, RenderStatus.PENDING_CONFIRM)
            self._log(
                f"解析完成，等待确认渲染层（双击镜头打开设置）: {file_name}",
                "INFO")
            self._process_parse_queue()
            return
        else:
            # 关闭了可渲染的层直接不加入列表（手动勾选过的才保留）
            info['layers'] = filter_renderable_layers(
                layers, info['layer_renderable'],
                info.get('layer_renderable_override'))
            layers = info['layers']
            
            # 右键「解析文件」是用户明确的手动操作，理应拿到帧范围，
            # 不受"解析文件"复选框的影响
            manual_reparse = task_id in self._expand_after_parse

            if has_saved_frames and not manual_reparse:
                self._log(f"保留已保存的帧数据，跳过解析覆盖: {file_name}", "DEBUG")
                # 保留已保存的帧数据，但确保新层有默认帧数据
                for layer in layers:
                    if layer not in info['layer_frames']:
                        info['layer_frames'][layer] = {'start_frame': '', 'end_frame': '', 'total_frames': '', 'by_frame': ''}
            elif self._parse_file_check.isChecked() or manual_reparse:
                # 勾选「解析文件」，或右键「解析文件」。两条路都优先用每层自己的
                # 帧范围，没有覆盖的层才用全局范围
                global_start = settings['start_frame']
                global_end = settings['end_frame']
                global_by = settings.get('by_frame', 1.0)
                
                # 验证帧范围的有效性
                if global_start is not None and global_end is not None and global_start <= global_end:
                    self._log(f"Checkbox parse: applying global frames {global_start}-{global_end}", "DEBUG")
                    self._log(f"Before set: info['layer_frames'] = {info['layer_frames']}", "DEBUG")
                    
                    info['layer_frames'] = {}
                    # 层自己有帧范围覆盖时要用层自己的。以前这里一律套用全局范围，
                    # 结果每层都变成同一个范围（例如都显示 101-108），把场景里设的
                    # 逐层帧范围丢了；解析预览那条路走的是 parser 返回值，所以预览
                    # 是对的、这条路是错的
                    parser_layer_frames = settings.get('layer_frames') or {}
                    for layer in layers:
                        if layer in parser_layer_frames:
                            info['layer_frames'][layer] = parser_layer_frames[layer].copy()
                        else:
                            info['layer_frames'][layer] = {
                                'start_frame': global_start,
                                'end_frame': global_end,
                                'by_frame': global_by,
                                'total_frames': max(1, int(global_end - global_start + 1))
                            }
                    
                    self._log(f"After set: info['layer_frames'] = {info['layer_frames']}", "DEBUG")
                else:
                    self._log(f"无效的帧范围，保留原有设置: {file_name}", "DEBUG")
                    # 只更新层名，帧范围保持为空或已有设置
                    for layer in layers:
                        if layer not in info['layer_frames']:
                            info['layer_frames'][layer] = {'start_frame': '', 'end_frame': '', 'total_frames': '', 'by_frame': ''}
            else:
                # 未勾选解析文件，只更新层名，帧范围保持为空
                for layer in layers:
                    if layer not in info['layer_frames']:
                        info['layer_frames'][layer] = {'start_frame': '', 'end_frame': '', 'total_frames': '', 'by_frame': ''}
        
        info['resolution'] = settings['resolution']
        info['cameras'] = settings['cameras']
        # 场景帧率：解析结果里有就更新，没有就保留原值
        if settings.get('fps') is not None:
            info['fps'] = settings['fps']
            self._file_list_manager.set_file_setting(task_id, 'fps', info['fps'])
        
        # 恢复用户手动设置的配置（刷新时保留）
        if saved_camera is not None:
            info['camera'] = saved_camera
        if saved_renderer is not None:
            info['renderer'] = saved_renderer
        if saved_use_custom_output:
            info['use_custom_output'] = True
            info['custom_output_path'] = saved_custom_output
        info['skip_existing_frames'] = saved_skip_existing
        info['skip_renderer'] = saved_skip_renderer

        # 更新UI显示（阻塞信号防止数据被覆盖）
        self._file_tree.blockSignals(True)
        self._update_file_row(task_id, file_name)
        
        # 使用解析到的渲染器自动设置文件的渲染器（不覆盖用户手动设置的渲染器）
        if not saved_renderer:
            parsed_renderer = settings.get('renderer', '')
            if parsed_renderer and task_id in self._file_info:
                self._file_info[task_id]['renderer'] = parsed_renderer
                # 更新文件树中的渲染器列
                for i in range(self._file_tree.topLevelItemCount()):
                    item = self._file_tree.topLevelItem(i)
                    if item.data(0, Qt.UserRole) == task_id:
                        item.setText(8, parsed_renderer)
                        break
        
        self._file_tree.blockSignals(False)

        # 右键「解析文件」触发的解析，完成后自动展开该文件的层列表
        if task_id in self._expand_after_parse:
            self._expand_after_parse.discard(task_id)
            for i in range(self._file_tree.topLevelItemCount()):
                item = self._file_tree.topLevelItem(i)
                if item.data(0, Qt.UserRole) == task_id:
                    item.setExpanded(True)
                    break

        # 解析完成、层数据就绪后，渲染中新添加的文件才入队
        self._auto_queue_new_file(task_id)

        # 处理队列中的下一个文件
        self._process_parse_queue()

    def _run_scene_parse(self, file_path, on_parsed, on_failed=None, render_layer_mode=None):
        """在后台线程解析场景，回调在主线程执行。

        解析（尤其勾选 mayapy 时）要启动 Maya，耗时几秒到几十秒，放在主线程
        会让界面无响应。线程对象必须一直持有引用，否则可能被回收导致崩溃。
        未指定 render_layer_mode 时沿用主界面「解析方式」的选择。
        """
        task = AsyncSceneParser(
            file_path,
            use_mayapy=self._mayapy_parse_check.isChecked(),
            render_layer_mode=render_layer_mode or self._current_render_layer_mode(),
            renderer=self._parse_renderer_for(file_path),
            mayapy_path=self._mayapy_for(file_path),
            parent=self,
        )
        self._scene_parse_tasks.append(task)
        task.parsed.connect(on_parsed)
        if on_failed is not None:
            task.failed.connect(on_failed)
        task.finished.connect(lambda t=task: self._release_scene_parse(t))
        task.start()
        return task

    def _release_scene_parse(self, task):
        """解析线程结束后释放引用。"""
        try:
            self._scene_parse_tasks.remove(task)
        except ValueError:
            pass
        task.deleteLater()

    def _on_parse_error(self, task_id: str, file_name: str, error_msg: str):
        """解析失败后的处理"""
        self._pending_layer_previews.pop(task_id, None)
        # 解析结束，状态回到等待中
        self._update_task_status(task_id, RenderStatus.PENDING)

        self._log("解析文件失败 {}: {}".format(file_name, error_msg), "ERROR")
        self._notify_parse_problem(task_id, file_name, error_msg)

        # 处理队列中的下一个文件
        self._process_parse_queue()

    def _on_parse_cancelled(self, task_id: str, file_name: str):
        """解析被用户取消：状态退回等待中，继续处理队列。"""
        self._pending_layer_previews.pop(task_id, None)
        self._expand_after_parse.discard(task_id)
        self._update_task_status(task_id, RenderStatus.PENDING)
        self._log("已取消解析: {}".format(file_name), "INFO")
        self._process_parse_queue()

    def _on_parse_progress(self, task_id: str, message: str):
        """mayapy 阶段推进：写一条简短日志，并在文件状态格悬浮提示当前阶段。

        信号只在阶段切换时发出（整个过程十来条），不会把 Maya 的几千行警告
        刷进界面日志框导致界面卡顿。
        """
        if task_id not in self._file_info:
            return
        self._log("[解析] {} -> {}".format(task_id, message), "INFO")
        for i in range(self._file_tree.topLevelItemCount()):
            item = self._file_tree.topLevelItem(i)
            if item.data(0, Qt.UserRole) == task_id:
                item.setToolTip(0, message)
                break

    def _has_active_parse(self, task_ids) -> bool:
        """这些文件里是否有正在解析或排队等待解析的。"""
        targets = set(task_ids)
        worker = self._parse_worker
        if worker is not None and worker.task_id in targets:
            return True
        return any(name in targets for _path, name in self._parse_queue)

    def _cancel_parse(self, task_ids):
        """右键「取消解析」：排队中的移出队列，正在解析的终止底层进程。

        正在解析的那个只置取消标志——解析线程负责杀掉 mayapy / 文本解析子进程，
        状态回收和队列推进交给 parse_cancelled 回调，避免两处同时改状态。
        """
        targets = set(task_ids)
        if not targets:
            return

        removed = [name for _path, name in self._parse_queue if name in targets]
        if removed:
            self._parse_queue = [item for item in self._parse_queue
                                 if item[1] not in targets]
            for name in removed:
                self._expand_after_parse.discard(name)
                self._update_task_status(name, RenderStatus.PENDING)
            self._log("已取消 {} 个排队中的解析".format(len(removed)), "INFO")

        worker = self._parse_worker
        if worker is not None and worker.task_id in targets:
            self._log("正在中断解析: {}".format(worker.task_id), "INFO")
            worker.cancel()

    def _notify_parse_problem(self, task_id: str, file_name: str, message: str):
        """解析没拿到结果时告知用户。

        右键「解析文件」是用户主动发起的，弹窗提示；批量添加触发的自动解析只
        在文件上标记「解析失败」，不弹窗——否则一次添加几十个文件会连弹几十个
        对话框，反而什么都看不清。
        """
        if task_id in self._file_info:
            self._file_info[task_id]['resolution'] = '解析失败'
            self._update_file_row(task_id, file_name)
        if task_id in self._expand_after_parse:
            self._expand_after_parse.discard(task_id)
            QMessageBox.warning(self, "解析失败", "文件：{}\n\n{}".format(file_name, message))

    def _finish_pending_layer_preview(self, task_id: str, file_name: str):
        """待确认的渲染层处理完成：恢复等待中状态并按需自动入队。"""
        self._pending_layer_previews.pop(task_id, None)
        if task_id not in self._file_info:
            return
        self._update_file_row(task_id, file_name)
        self._update_task_status(task_id, RenderStatus.PENDING)
        if task_id in self._expand_after_parse:
            self._expand_after_parse.discard(task_id)
            for i in range(self._file_tree.topLevelItemCount()):
                item = self._file_tree.topLevelItem(i)
                if item.data(0, Qt.UserRole) == task_id:
                    item.setExpanded(True)
                    break
        self._auto_queue_new_file(task_id)

    def _open_pending_layer_preview(self, task_id: str):
        """双击「待确认」镜头时，弹出渲染层预览确认框。"""
        pending = self._pending_layer_previews.get(task_id)
        info = self._file_info.get(task_id)
        if not pending or not info:
            return
        file_name = pending.get('file_name') or os.path.basename(info.get('file_path', ''))

        # 只显示尚未加入文件的层；已存在的层不重复确认
        existing_layers_set = set(info.get('layers', []))
        new_only_layers = [
            l for l in pending.get('layers', []) if l not in existing_layers_set]
        if not new_only_layers:
            self._log(f"所有渲染层已存在，跳过确认: {file_name}", "INFO")
            self._finish_pending_layer_preview(task_id, file_name)
            return

        all_frames = pending.get('layer_frames', {})
        new_layer_frames = {
            l: all_frames[l].copy()
            for l in new_only_layers if l in all_frames
        }
        dlg = LayerPreviewDialog(
            file_name, new_only_layers, new_layer_frames,
            pending.get('global_start'), pending.get('global_end'), self,
            fps=pending.get('fps'),
            layer_renderable=pending.get('layer_renderable'))
        if dlg.exec_() != QDialog.Accepted:
            self._log(f"已取消确认，镜头保持待确认状态: {file_name}", "INFO")
            return

        selected = dlg.selected_layers
        if not selected:
            # 全不选时只表示不加入这次解析到的新层；镜头原有层/帧保持不变
            self._log(f"已确认文件（未加入新渲染层）: {file_name}", "INFO")
            self._finish_pending_layer_preview(task_id, file_name)
            return

        # 将新选层合并到已有层
        for layer in selected:
            if layer not in info['layers']:
                info['layers'].append(layer)
            if layer in dlg.selected_layer_frames:
                info['layer_frames'][layer] = dlg.selected_layer_frames[layer]
        # 用户明确勾选的非可渲染层：以用户选择为准，照常参与渲染
        self._sync_renderable_override(info, selected)
        self._file_list_manager.set_file_setting(task_id, 'layers', info['layers'])
        self._file_list_manager.set_file_setting(
            task_id, 'layer_frames', info['layer_frames'])
        self._file_list_manager.set_file_setting(
            task_id, 'layer_renderable_override',
            info.get('layer_renderable_override', []))
        self._file_list_manager.save()
        self._log(f"已确认渲染层: {file_name}（{len(selected)} 层）", "INFO")
        self._finish_pending_layer_preview(task_id, file_name)

    def _update_file_row(self, task_id: str, file_name: str):
        """更新已存在的文件行"""
        info = self._file_info[task_id]
        
        # 阻塞信号，防止 itemChanged 触发 _on_layer_frame_changed
        # 把显示文本（如"优先:1,5"）解析为 None，覆盖正确的帧数据
        was_blocked = self._file_tree.signalsBlocked()
        if not was_blocked:
            self._file_tree.blockSignals(True)
        
        # 查找对应的文件节点
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id == task_id:
                # 保存展开状态
                was_expanded = file_item.isExpanded()
                
                # 移除现有子节点
                while file_item.childCount() > 0:
                    file_item.takeChild(0)
                
                # 更新文件节点数据
                if info['layers']:
                    # 计算所有渲染层的总帧数总和
                    total_frames_sum = 0
                    start_frames = []
                    end_frames = []
                    has_valid_frame = False
                    for layer in info['layers']:
                        lf = info['layer_frames'].get(layer, {})
                        sf = lf.get('start_frame')
                        ef = lf.get('end_frame')
                        tf = lf.get('total_frames', 0)
                        priority_frames = lf.get('priority_frames')
                        seq_frames = lf.get('seq_frames')
                        sf_v, ef_v = None, None
                        try:
                            sf_v = float(sf) if sf not in (None, '') else None
                            ef_v = float(ef) if ef not in (None, '') else None
                        except (ValueError, TypeError):
                            pass
                        # 如果有优先帧或间断帧，或者有正常的帧范围，都认为有有效帧
                        if (priority_frames and len(priority_frames) > 0) or (seq_frames and len(seq_frames) > 0) or (sf_v is not None and ef_v is not None and ef_v >= sf_v):
                            has_valid_frame = True
                            # 计算这一层的总帧数
                            layer_total = 0
                            
                            # 1. 先尝试用 total_frames
                            tf_value = None
                            if tf is not None and tf != '' and tf != 'None':
                                try:
                                    tf_value = int(tf)
                                except (ValueError, TypeError):
                                    tf_value = None
                            
                            # 2. 如果 total_frames 无效，但有 start 和 end，就计算
                            if (tf_value is None or tf_value <= 0) and sf_v is not None and ef_v is not None and ef_v >= sf_v:
                                bf_v = 1.0
                                bf = lf.get('by_frame', 1.0)
                                if bf is not None and bf != '':
                                    try:
                                        bf_v = float(bf)
                                    except (ValueError, TypeError):
                                        pass
                                if bf_v > 0:
                                    tf_value = int((ef_v - sf_v) / bf_v) + 1
                            
                            # 3. 如果还是没有，用优先帧或间断帧数量
                            if tf_value is None or tf_value <= 0:
                                if priority_frames and len(priority_frames) > 0:
                                    tf_value = len(priority_frames)
                                elif seq_frames and len(seq_frames) > 0:
                                    tf_value = len(seq_frames)
                            
                            if tf_value and tf_value > 0:
                                total_frames_sum += tf_value
                            if sf_v is not None:
                                start_frames.append(sf_v)
                            if ef_v is not None:
                                end_frames.append(ef_v)
                    
                    # 获取第一层的帧数据，使用 _get_frame_display_text 来正确处理优先帧和间断帧
                    first_layer = info['layers'][0]
                    first_frames = info['layer_frames'].get(first_layer, {})
                    sf, ef, bf, _ = self._get_frame_display_text(first_frames)
                    
                    file_item.setText(2, ', '.join(info['layers']))
                    file_item.setText(3, sf)
                    file_item.setText(4, ef)
                    file_item.setText(5, bf)
                    file_item.setText(6, str(total_frames_sum) if has_valid_frame else '')
                    file_item.setText(7, info['camera'])
                    renderer = info.get('renderer')
                    if renderer:
                        file_item.setText(8, renderer)
                    else:
                        file_item.setText(8, self._renderer_combo.currentText())
                    # 输出路径：如果单独设置了就显示，否则显示"全局"
                    if info.get('use_custom_output', False) and info.get('custom_output_path'):
                        file_item.setText(9, info['custom_output_path'])
                    else:
                        file_item.setText(9, '全局')
                elif info.get('layer_frames'):
                    # 如果没有渲染层但有帧数据（空字符串key的情况），显示帧数据
                    first_frames = info['layer_frames'].get('', {})
                    file_item.setText(2, '')
                    sf, ef, bf, tf = self._get_frame_display_text(first_frames)
                    file_item.setText(3, sf)
                    file_item.setText(4, ef)
                    file_item.setText(5, bf)
                    file_item.setText(6, tf)
                    file_item.setText(7, info['camera'])
                    renderer = info.get('renderer')
                    if renderer:
                        file_item.setText(8, renderer)
                    else:
                        file_item.setText(8, self._renderer_combo.currentText())
                    if info.get('use_custom_output', False) and info.get('custom_output_path'):
                        file_item.setText(9, info['custom_output_path'])
                    else:
                        file_item.setText(9, '全局')
                else:
                    file_item.setText(2, '')
                    file_item.setText(3, '')
                    file_item.setText(4, '')
                    file_item.setText(5, '')
                    file_item.setText(6, '')
                    file_item.setText(7, '')
                    renderer = info.get('renderer')
                    if renderer:
                        file_item.setText(8, renderer)
                    else:
                        file_item.setText(8, self._renderer_combo.currentText())
                    file_item.setText(9, '')
                
                # 创建渲染层子节点
                for layer in info['layers']:
                    layer_frames = info['layer_frames'].get(layer, {})
                    layer_item = QTreeWidgetItem(file_item)
                    # 渲染层符号显示在第一列
                    layer_item.setText(0, f"▸")
                    # 渲染层名称显示在渲染层列
                    layer_item.setData(2, Qt.UserRole, layer)
                    layer_item.setText(2, layer)
                    sf, ef, bf, tf = self._get_frame_display_text(layer_frames)
                    layer_item.setText(3, sf)
                    layer_item.setText(4, ef)
                    layer_item.setText(5, bf)
                    layer_item.setText(6, tf)
                    for j in range(7, 12):
                        layer_item.setText(j, "")
                    layer_item.setData(0, Qt.UserRole, f"{task_id}_{layer}")
                
                # 文件行显示场景帧率
                file_item.setText(11, self._format_fps(info.get('fps')))

                # 上次已渲染完成：各层直接显示完成标记；部分完成的层按记录恢复勾选
                if info.get('status') == RenderStatus.COMPLETED:
                    self._mark_all_layers_completed(task_id)
                else:
                    self._sync_layer_marks(task_id)

                # 恢复展开状态
                file_item.setExpanded(was_expanded)
                
                # 刷新UI
                self._file_tree.update()
                self._file_tree.repaint()
                break
        
        # 恢复信号状态
        if not was_blocked:
            self._file_tree.blockSignals(False)

    def _add_file_row(self, task_id: str, file_name: str):
        info = self._file_info[task_id]
        
        # 阻塞信号，防止创建UI时触发 itemChanged 覆盖数据
        self._file_tree.blockSignals(True)
        
        # 创建文件节点
        file_item = QTreeWidgetItem(self._file_tree)
        file_item.setData(0, Qt.UserRole, task_id)  # 存储任务ID
        
        # 设置文件节点数据
        file_item.setText(0, RenderStatus.PENDING)
        file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PENDING))
        
        # 检查是否有预设，显示预设后缀
        display_name = file_name
        preset_name = self._config_manager.get_file_preset(task_id)
        if preset_name:
            display_name = f"{file_name} [{preset_name}]"
        file_item.setText(1, display_name)
        
        # 如果有渲染层，显示渲染层信息
        if info['layers']:
            # 计算所有渲染层的总帧数总和和合并帧范围
            total_frames_sum = 0
            has_valid_frame = False
            start_frames = []
            end_frames = []
            for layer in info['layers']:
                lf = info['layer_frames'].get(layer, {})
                sf = lf.get('start_frame')
                ef = lf.get('end_frame')
                tf = lf.get('total_frames', 0)
                priority_frames = lf.get('priority_frames')
                seq_frames = lf.get('seq_frames')
                sf_v, ef_v = None, None
                try:
                    sf_v = float(sf) if sf not in (None, '') else None
                    ef_v = float(ef) if ef not in (None, '') else None
                except (ValueError, TypeError):
                    pass
                
                # 如果有优先帧或间断帧，或者有正常的帧范围，都认为有有效帧
                if (priority_frames and len(priority_frames) > 0) or (seq_frames and len(seq_frames) > 0) or (sf_v is not None and ef_v is not None and ef_v >= sf_v):
                    has_valid_frame = True
                    # 计算这一层的总帧数
                    layer_total = 0
                    
                    # 1. 先尝试用 total_frames
                    tf_value = None
                    if tf is not None and tf != '' and tf != 'None':
                        try:
                            tf_value = int(tf)
                        except (ValueError, TypeError):
                            tf_value = None
                    
                    # 2. 如果 total_frames 无效，但有 start 和 end，就计算
                    if (tf_value is None or tf_value <= 0) and sf_v is not None and ef_v is not None and ef_v >= sf_v:
                        bf_v = 1.0
                        bf = lf.get('by_frame', 1.0)
                        if bf is not None and bf != '':
                            try:
                                bf_v = float(bf)
                            except (ValueError, TypeError):
                                pass
                        if bf_v > 0:
                            tf_value = int((ef_v - sf_v) / bf_v) + 1
                    
                    # 3. 如果还是没有，用优先帧或间断帧数量
                    if tf_value is None or tf_value <= 0:
                        if priority_frames and len(priority_frames) > 0:
                            tf_value = len(priority_frames)
                        elif seq_frames and len(seq_frames) > 0:
                            tf_value = len(seq_frames)
                    
                    if tf_value and tf_value > 0:
                        total_frames_sum += tf_value
                    if sf_v is not None:
                        start_frames.append(sf_v)
                    if ef_v is not None:
                        end_frames.append(ef_v)
            
            # 获取第一层的帧数据，使用 _get_frame_display_text 来正确处理优先帧和间断帧
            first_layer = info['layers'][0]
            first_frames = info['layer_frames'].get(first_layer, {})
            sf, ef, bf, _ = self._get_frame_display_text(first_frames)
            
            file_item.setText(2, ', '.join(info['layers']))
            file_item.setText(3, sf)
            file_item.setText(4, ef)
            file_item.setText(5, bf)
            file_item.setText(6, str(total_frames_sum) if has_valid_frame else '')
            file_item.setText(7, info['camera'])
            renderer = info.get('renderer')
            if renderer:
                file_item.setText(8, renderer)
            else:
                file_item.setText(8, self._renderer_combo.currentText())
            # 输出路径：如果单独设置了就显示，否则显示"全局"
            if info.get('use_custom_output', False) and info.get('custom_output_path'):
                file_item.setText(9, info['custom_output_path'])
            else:
                file_item.setText(9, '全局')
            
            # 优先级
            priority = info.get('priority', 0)
            priority_text = {1: "高", 0: "中", -1: "低"}.get(priority, "中")
            file_item.setText(10, priority_text)
        elif info.get('layer_frames'):
            # 如果没有渲染层但有帧数据（空字符串key的情况），显示帧数据
            first_frames = info['layer_frames'].get('', {})
            file_item.setText(2, '')
            sf, ef, bf, tf = self._get_frame_display_text(first_frames)
            file_item.setText(3, sf)
            file_item.setText(4, ef)
            file_item.setText(5, bf)
            file_item.setText(6, tf)
            file_item.setText(7, info['camera'])
            renderer = info.get('renderer')
            if renderer:
                file_item.setText(8, renderer)
            else:
                file_item.setText(8, self._renderer_combo.currentText())
            if info.get('use_custom_output', False) and info.get('custom_output_path'):
                file_item.setText(9, info['custom_output_path'])
            else:
                file_item.setText(9, '全局')
            
            # 优先级
            priority = info.get('priority', 0)
            priority_text = {1: "高", 0: "中", -1: "低"}.get(priority, "中")
            file_item.setText(10, priority_text)
        else:
            # 没有渲染层时，显示保存的设置
            file_item.setText(2, '')
            file_item.setText(3, '')
            file_item.setText(4, '')
            file_item.setText(5, '')
            file_item.setText(6, '')
            # 显示摄像机
            file_item.setText(7, info.get('camera', ''))
            # 显示渲染器（如果有设置），否则显示全局渲染器
            if info.get('renderer'):
                file_item.setText(8, info['renderer'])
            else:
                file_item.setText(8, self._renderer_combo.currentText())
            # 显示输出路径
            if info.get('use_custom_output', False) and info.get('custom_output_path'):
                file_item.setText(9, info['custom_output_path'])
            else:
                file_item.setText(9, '全局')
            
            # 优先级
            priority = info.get('priority', 0)
            priority_text = {1: "高", 0: "中", -1: "低"}.get(priority, "中")
            file_item.setText(10, priority_text)
        
        # 创建渲染层子节点（显示层名和帧数据）
        for layer in info['layers']:
            if layer not in info['layer_frames']:
                # 如果层没有帧数据，初始化为空值
                info['layer_frames'][layer] = {'start_frame': '', 'end_frame': '', 'total_frames': '', 'by_frame': ''}
            layer_frames = info['layer_frames'][layer]
            layer_item = QTreeWidgetItem(file_item)
            # 渲染层符号显示在第一列
            layer_item.setText(0, f"▸")
            # 渲染层名称显示在渲染层列
            layer_item.setData(2, Qt.UserRole, layer)
            layer_item.setText(2, layer)
            # 显示帧数据
            sf, ef, bf, tf = self._get_frame_display_text(layer_frames)
            layer_item.setText(3, sf)
            layer_item.setText(4, ef)
            layer_item.setText(5, bf)
            layer_item.setText(6, tf)
            # 填充其他列，确保列数与父节点匹配
            for i in range(7, 12):
                layer_item.setText(i, "")
            layer_item.setData(0, Qt.UserRole, f"{task_id}_{layer}")  # 存储任务ID+层名
        
        # 文件行显示场景帧率
        file_item.setText(11, self._format_fps(info.get('fps')))
        
        # 上次已渲染完成：各层直接显示完成标记；部分完成的层按记录恢复勾选
        if info.get('status') == RenderStatus.COMPLETED:
            self._mark_all_layers_completed(task_id)
        else:
            self._sync_layer_marks(task_id)
        
        # 默认展开文件节点（恢复保存的展开状态，使用 task_id）
        expanded = self._file_list_manager.get_file_setting(task_id, 'expanded', True)
        file_item.setExpanded(expanded)
        
        # 强制UI刷新，确保子节点正确显示
        self._file_tree.update()
        self._file_tree.repaint()
        
        # 恢复信号（在所有UI操作完成后）
        self._file_tree.blockSignals(False)

    def _on_remove_selected(self):
        """删除选中的文件（与右键删除功能相同）"""
        selected_items = self._file_tree.selectedItems()
        if not selected_items:
            self._log("请先选择要删除的文件", "WARNING")
            return
        
        # 收集要删除的 task_id
        task_ids = []
        for item in selected_items:
            if item.parent() is None:  # 只处理文件节点
                task_id = item.data(0, Qt.UserRole)
                if task_id and task_id not in task_ids:
                    task_ids.append(task_id)
        
        if not task_ids:
            self._log("未选择有效的文件", "WARNING")
            return
        
        # 直接删除，不需要确认
        self._delete_files_no_confirm(task_ids)

    def _on_clear_completed(self):
        """清除所有已完成的任务"""
        if not self._completed_tasks:
            return
        
        # 排除当前正在渲染的任务，避免删除正在处理中的文件
        files_to_clear = []
        for file_name in self._completed_tasks:
            if file_name == self._current_task_id:
                self._log(f"跳过当前正在渲染的任务: {file_name}", "WARNING")
            elif file_name in self._render_tasks:
                self._log(f"跳过正在渲染中的任务: {file_name}", "WARNING")
            else:
                files_to_clear.append(file_name)
        
        if not files_to_clear:
            self._log("没有可以清除的已完成任务", "INFO")
            return
        
        # 直接删除，不需要确认
        self._delete_files_no_confirm(files_to_clear)
        
        # 从已完成列表中移除已清除的文件
        for file_name in files_to_clear:
            if file_name in self._completed_tasks:
                self._completed_tasks.remove(file_name)
        
        # 如果渲染处于暂停状态，重置渲染状态让用户可以重新点击"开始渲染"
        if self._is_rendering and self._is_paused:
            self._is_rendering = False
            self._is_paused = False
            self._current_task_id = None
            self._task_queue.clear()
            self._current_task_index = 0
            
            # 将剩余文件状态重置为等待中
            for task_id, info in self._file_info.items():
                if info.get('status') in [RenderStatus.RENDERING, RenderStatus.STOPPED]:
                    info['status'] = RenderStatus.PENDING
                    self._update_task_status(task_id, RenderStatus.PENDING)
            
            self._update_ui_after_stop()
            self._log("已清除已完成任务，渲染状态已重置，可以重新点击'开始渲染'", "INFO")

    def _on_batch_set_frames(self):
        """批量设置帧范围"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QHeaderView, QComboBox
        
        if not self._file_info:
            self._log("请先添加文件", "WARNING")
            return
        
        dialog = QDialog(self)
        dialog.setWindowTitle("批量设置帧范围")
        dialog.resize(700, 500)
        
        main_layout = QVBoxLayout(dialog)
        
        main_layout.addWidget(QLabel("批量设置帧范围"))
        
        dialog.setStyleSheet("""
            QDialog {
                background-color: #1e1e1e;
                color: #e0e0e0;
            }
            QLabel {
                color: #e0e0e0;
                font-size: 14px;
            }
            QLineEdit {
                background-color: #2d2d2d;
                color: #e0e0e0;
                border: 1px solid #444444;
                padding: 8px;
                font-size: 14px;
            }
            QTableWidget {
                background-color: #1e1e1e;
                color: #e0e0e0;
                gridline-color: #333333;
                selection-background-color: #00bfff;
                selection-color: #000000;
                font-size: 14px;
            }
            QTableWidget::item {
                padding: 8px;
                border: none;
                color: #e0e0e0;
                font-size: 14px;
                height: 36px;
            }
            QTableWidget::item:selected {
                background-color: #00bfff !important;
                color: #000000 !important;
                font-weight: bold;
                font-size: 14px;
            }
            QPushButton {
                background-color: #00bfff;
                color: #000000;
                border: none;
                padding: 10px 20px;
                font-size: 14px;
                font-weight: bold;
                border-radius: 4px;
            }
            QPushButton:hover {
                background-color: #0099cc;
            }
            QPushButton:pressed {
                background-color: #0077aa;
            }
            QComboBox {
                background-color: #2d2d2d;
                color: #e0e0e0;
                border: 1px solid #444444;
                padding: 8px;
                font-size: 14px;
            }
            QComboBox::drop-down {
                border: none;
            }
            QComboBox QAbstractItemView {
                background-color: #2d2d2d;
                color: #e0e0e0;
                selection-background-color: #00bfff;
                selection-color: #000000;
            }
        """)
        
        # 顶部设置
        top_layout = QHBoxLayout()
        top_layout.addWidget(QLabel("应用范围:"))
        apply_combo = QComboBox()
        apply_combo.addItems(["所有文件", "仅选中文件"])
        top_layout.addWidget(apply_combo)
        
        top_layout.addWidget(QLabel("起始帧:"))
        start_edit = QLineEdit()
        start_edit.setText("101")
        top_layout.addWidget(start_edit)
        
        top_layout.addWidget(QLabel("结束帧:"))
        end_edit = QLineEdit()
        end_edit.setText("125")
        top_layout.addWidget(end_edit)
        
        top_layout.addWidget(QLabel("步长:"))
        by_frame_edit = QLineEdit()
        by_frame_edit.setText("1")
        top_layout.addWidget(by_frame_edit)
        
        top_layout.addWidget(QLabel("模式:"))
        mode_combo = QComboBox()
        mode_combo.addItems(["统一设置", "按层偏移"])
        top_layout.addWidget(mode_combo)
        main_layout.addLayout(top_layout)
        
        # 预览表格
        table = QTableWidget()
        table.setColumnCount(5)
        table.setHorizontalHeaderLabels(["文件", "渲染层", "起始帧", "结束帧", "步长"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        main_layout.addWidget(table)
        
        # 按钮
        btn_layout = QHBoxLayout()
        apply_btn = QPushButton("应用")
        cancel_btn = QPushButton("取消")
        btn_layout.addWidget(apply_btn)
        btn_layout.addWidget(cancel_btn)
        main_layout.addLayout(btn_layout)
        
        def update_preview():
            table.setRowCount(0)
            try:
                start = frame_number(start_edit.text())
                end = frame_number(end_edit.text())
                by_frame = frame_number(by_frame_edit.text())
            except ValueError:
                return
            
            files_to_process = []
            if apply_combo.currentText() == "所有文件":
                files_to_process = list(self._file_info.keys())
            else:
                selected = self._file_tree.selectedItems()
                for item in selected:
                    if item.parent() is None:
                        task_id = item.data(0, Qt.UserRole)
                        if task_id and task_id in self._file_info:
                            files_to_process.append(task_id)
            
            for file_name in files_to_process:
                info = self._file_info[file_name]
                for layer in info['layers']:
                    row = table.rowCount()
                    table.insertRow(row)
                    table.setItem(row, 0, QTableWidgetItem(file_name))
                    table.setItem(row, 1, QTableWidgetItem(layer))
                    table.setItem(row, 2, QTableWidgetItem(str(start)))
                    table.setItem(row, 3, QTableWidgetItem(str(end)))
                    table.setItem(row, 4, QTableWidgetItem(str(by_frame)))
        
        start_edit.textChanged.connect(update_preview)
        end_edit.textChanged.connect(update_preview)
        by_frame_edit.textChanged.connect(update_preview)
        apply_combo.currentTextChanged.connect(update_preview)
        
        update_preview()
        
        def on_apply():
            try:
                start = frame_number(start_edit.text())
                end = frame_number(end_edit.text())
                by_frame = frame_number(by_frame_edit.text())
            except ValueError:
                QMessageBox.warning(dialog, "错误", "请输入有效的帧数")
                return
            if by_frame <= 0 or start > end:
                QMessageBox.warning(dialog, "错误", "步长必须是正整数，起始帧不能大于结束帧")
                return

            files_to_process = []
            if apply_combo.currentText() == "所有文件":
                files_to_process = list(self._file_info.keys())
            else:
                selected = self._file_tree.selectedItems()
                for item in selected:
                    if item.parent() is None:
                        task_id = item.data(0, Qt.UserRole)
                        if task_id and task_id in self._file_info:
                            files_to_process.append(task_id)
            
            for file_name in files_to_process:
                info = self._file_info[file_name]
                for layer in info['layers']:
                    info['layer_frames'][layer] = {
                        'start_frame': start,
                        'end_frame': end,
                        'by_frame': by_frame,
                        'total_frames': int((end - start) / by_frame) + 1
                    }
                self._file_list_manager.set_file_setting(file_name, 'layer_frames', info['layer_frames'])
                # 帧范围已改变，撤销该任务之前记录的层完成勾选
                self._invalidate_completed_layers(file_name)

                self._update_file_display(file_name)
            self._file_list_manager.save()
            dialog.accept()
        
        apply_btn.clicked.connect(on_apply)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _on_add_layers(self):
        """为选中文件添加渲染层"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QComboBox, QLineEdit, QTabWidget, QWidget, QTableWidget, QTableWidgetItem, QHeaderView, QSpinBox
        
        if not self._file_info:
            QMessageBox.warning(self, "提示", "请先添加文件")
            return
        
        # 获取选中的文件
        selected = self._file_tree.selectedItems()
        files_to_process = []
        for item in selected:
            if item.parent() is None:
                task_id = item.data(0, Qt.UserRole)
                if task_id and task_id in self._file_info:
                    files_to_process.append(task_id)
        
        if not files_to_process:
            QMessageBox.warning(self, "提示", "请先选择要添加层的文件")
            return
        
        dialog = QDialog(self)
        dialog.setWindowTitle("添加渲染层")
        dialog.resize(550, 450)
        dialog.setStyleSheet("""
            QDialog { background-color: #2d2d2d; }
            QLabel { color: #e0e0e0; }
            QTabWidget::pane { border: 1px solid #555; background-color: #2d2d2d; }
            QTabBar::tab {
                background-color: #3c3c3c; color: #e0e0e0;
                padding: 6px 12px; border: 1px solid #555;
            }
            QTabBar::tab:selected { background-color: #0e639c; }
            QComboBox {
                background-color: #1e1e1e; color: #e0e0e0;
                border: 1px solid #555; padding: 4px;
            }
            QLineEdit {
                background-color: #1e1e1e; color: #e0e0e0;
                border: 1px solid #555; padding: 4px;
            }
            QSpinBox {
                background-color: #1e1e1e; color: #e0e0e0;
                border: 1px solid #555; padding: 2px;
            }
            QTableWidget {
                background-color: #1e1e1e; color: #e0e0e0;
                border: 1px solid #555; gridline-color: #444;
            }
            QTableWidget::item { padding: 4px; }
            QHeaderView::section {
                background-color: #3c3c3c; color: #e0e0e0;
                padding: 4px; border: none;
            }
            QPushButton {
                background-color: #3c3c3c; color: #e0e0e0;
                border: 1px solid #555; padding: 6px 16px;
            }
            QPushButton:hover { background-color: #4a4a4a; }
        """)
        
        layout = QVBoxLayout(dialog)
        layout.setSpacing(12)
        
        layout.addWidget(QLabel(f"为 {len(files_to_process)} 个文件添加渲染层"))
        
        # Tab 切换
        tabs = QTabWidget()
        tabs.setMinimumHeight(300)
        
        # === Tab 1: 从文件解析 ===
        parse_tab = QWidget()
        parse_layout = QVBoxLayout(parse_tab)
        
        parse_option_layout = QHBoxLayout()
        parse_option_layout.addWidget(QLabel("解析方式:"))
        parse_combo = QComboBox()
        parse_combo.addItems(["传统渲染层", "Render Setup"])
        parse_option_layout.addWidget(parse_combo)
        parse_option_layout.addStretch()
        parse_layout.addLayout(parse_option_layout)
        
        parse_btn = QPushButton("从文件解析")
        parse_btn.clicked.connect(lambda: self._parse_layers_for_add(files_to_process, parse_combo.currentText() == "Render Setup", dialog))
        parse_layout.addWidget(parse_btn)

        # 已经解析到的层直接列出来。以前这里是一片空白，用户为了看一眼已有层
        # 就得再点一次解析、重新启动 Maya，白等几十秒
        cached_label = QLabel("还没有解析结果，点上面的按钮获取：")
        parse_layout.addWidget(cached_label)

        cached_table = QTableWidget()
        cached_table.setColumnCount(4)
        cached_table.setHorizontalHeaderLabels(["文件", "渲染层", "帧范围", "帧率"])
        cached_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        cached_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        cached_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        cached_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        cached_table.verticalHeader().setVisible(False)
        # 帧范围列允许双击直接改：格式「起始帧-结束帧」，留空表示不设帧范围
        cached_table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        cached_table.setSelectionBehavior(QAbstractItemView.SelectItems)
        cached_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        parse_layout.addWidget(cached_table)

        # 删除已添加的层（从文件的层列表里移除，不只是清掉显示）
        delete_cached_btn = QPushButton("删除选中层")
        parse_layout.addWidget(delete_cached_btn)

        def refresh_cached_layers():
            """列出已解析到的层，让重新打开对话框时不必再启动 Maya"""
            cached_table.blockSignals(True)
            cached_table.setRowCount(0)
            for _fn in files_to_process:
                _info = self._file_info.get(_fn) or {}
                for _layer in _info.get('layers', []):
                    _frames = (_info.get('layer_frames') or {}).get(_layer) or {}
                    _sf, _ef = _frames.get('start_frame', ''), _frames.get('end_frame', '')
                    _rng = "{}-{}".format(_sf, _ef) if _sf != '' and _ef != '' else ''
                    _row = cached_table.rowCount()
                    cached_table.insertRow(_row)
                    file_cell = QTableWidgetItem(_fn)
                    file_cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    layer_cell = QTableWidgetItem(_layer)
                    layer_cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    rng_cell = QTableWidgetItem(_rng)
                    rng_cell.setData(Qt.UserRole, _rng)  # 原值，编辑非法时回滚
                    fps_cell = QTableWidgetItem(self._format_fps(_info.get('fps')))
                    fps_cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    cached_table.setItem(_row, 0, file_cell)
                    cached_table.setItem(_row, 1, layer_cell)
                    cached_table.setItem(_row, 2, rng_cell)
                    cached_table.setItem(_row, 3, fps_cell)
            cached_table.blockSignals(False)
            has_cached = cached_table.rowCount() > 0
            cached_label.setText("已解析到的层（无需重新解析）：" if has_cached
                                 else "还没有解析结果，点上面的按钮获取：")
            parse_btn.setText("重新解析（会启动 Maya）" if has_cached else "从文件解析")

        refresh_cached_layers()
        # 解析链跑完后由 _parse_layers_for_add 再刷一次
        self._refresh_add_layer_cache = refresh_cached_layers

        def delete_cached_layers():
            """删除选中的渲染层（同时从文件的层列表和帧设置里移除）"""
            rows = sorted({index.row() for index in cached_table.selectedIndexes()})
            if not rows:
                QMessageBox.information(dialog, "提示", "请先选中要删除的渲染层")
                return

            # 先按文件归组，避免删到一半行号变化
            targets = {}
            for row in rows:
                file_item = cached_table.item(row, 0)
                layer_item = cached_table.item(row, 1)
                if file_item and layer_item:
                    targets.setdefault(file_item.text(), []).append(layer_item.text())

            removed = 0
            for file_name, layer_names in targets.items():
                info = self._file_info.get(file_name)
                if not info:
                    continue
                info['layers'] = [l for l in info.get('layers', []) if l not in layer_names]
                for layer_name in layer_names:
                    info.get('layer_frames', {}).pop(layer_name, None)
                    removed += 1
                self._file_list_manager.set_file_setting(file_name, 'layers', info['layers'])
                self._file_list_manager.set_file_setting(file_name, 'layer_frames', info.get('layer_frames', {}))
                # 同步主界面的层子节点
                self._file_tree.blockSignals(True)
                self._update_file_row(file_name, file_name)
                self._file_tree.blockSignals(False)

            self._file_list_manager.save()
            refresh_cached_layers()
            self._log("已删除 {} 个渲染层".format(removed), "INFO")

        delete_cached_btn.clicked.connect(delete_cached_layers)

        def on_cached_item_changed(item):
            """帧范围列可直接编辑：格式「起始帧-结束帧」，留空表示不设帧范围"""
            if item.column() != 2:
                return
            row = item.row()
            file_item = cached_table.item(row, 0)
            layer_item = cached_table.item(row, 1)
            if not file_item or not layer_item:
                return
            file_name = file_item.text()
            layer_name = layer_item.text()
            text = item.text().strip().replace('—', '')

            if text:
                match = re.match(r'^(-?\d+)\s*-\s*(-?\d+)$', text)
                if not match or int(match.group(2)) < int(match.group(1)):
                    QMessageBox.warning(
                        dialog, "提示",
                        "帧范围格式应为「起始帧-结束帧」，且结束帧不能小于起始帧")
                    cached_table.blockSignals(True)
                    item.setText(str(item.data(Qt.UserRole) or ''))
                    cached_table.blockSignals(False)
                    return
                start, end = int(match.group(1)), int(match.group(2))
                frames = {'start_frame': start, 'end_frame': end,
                          'by_frame': 1.0, 'total_frames': end - start + 1}
            else:
                frames = {'start_frame': '', 'end_frame': '', 'by_frame': '', 'total_frames': ''}

            item.setData(Qt.UserRole, item.text().strip())
            info = self._file_info.get(file_name)
            if info is None:
                return
            info.setdefault('layer_frames', {})[layer_name] = frames
            self._file_list_manager.set_file_setting(file_name, 'layer_frames', info['layer_frames'])
            # 同步主界面的层子节点
            self._file_tree.blockSignals(True)
            self._update_file_row(file_name, file_name)
            self._file_tree.blockSignals(False)
            self._log("已修改层 {} 的帧范围: {}".format(layer_name, text or "未设置"), "INFO")

        cached_table.itemChanged.connect(on_cached_item_changed)

        parse_layout.addStretch()
        tabs.addTab(parse_tab, "从文件解析")
        
        # === Tab 2: 手动添加 ===
        manual_tab = QWidget()
        manual_layout = QVBoxLayout(manual_tab)
        
        # 层名输入
        name_layout = QHBoxLayout()
        name_layout.addWidget(QLabel("层名称:"))
        layer_name_edit = QLineEdit()
        layer_name_edit.setPlaceholderText("输入渲染层名称")
        name_layout.addWidget(layer_name_edit)
        manual_layout.addLayout(name_layout)
        
        # 帧范围
        frame_layout = QHBoxLayout()
        frame_layout.addWidget(QLabel("起始帧:"))
        start_spin = QSpinBox()
        start_spin.setMinimum(-99999)
        start_spin.setMaximum(99999)
        start_spin.setValue(1)
        frame_layout.addWidget(start_spin)
        
        frame_layout.addWidget(QLabel("结束帧:"))
        end_spin = QSpinBox()
        end_spin.setMinimum(-99999)
        end_spin.setMaximum(99999)
        end_spin.setValue(100)
        frame_layout.addWidget(end_spin)
        manual_layout.addLayout(frame_layout)

        # 帧范围可以不设：不写 -s/-e/-b，直接按场景里的渲染设置渲
        no_frame_check = QCheckBox("不设置帧范围（使用场景渲染设置）")
        no_frame_check.setToolTip("勾选后该层不写入帧范围，渲染时沿用场景自身的渲染帧设置")
        no_frame_check.stateChanged.connect(
            lambda state: (start_spin.setEnabled(state != 2), end_spin.setEnabled(state != 2)))
        manual_layout.addWidget(no_frame_check)
        
        # 添加到列表按钮
        add_to_list_btn = QPushButton("添加到列表")
        manual_layout.addWidget(add_to_list_btn)
        
        # 层列表
        manual_table = QTableWidget()
        manual_table.setColumnCount(4)
        manual_table.setHorizontalHeaderLabels(["层名称", "起始帧", "结束帧", "操作"])
        manual_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        manual_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        manual_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        manual_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Fixed)
        manual_table.setColumnWidth(3, 60)
        manual_table.verticalHeader().setDefaultSectionSize(34)
        manual_table.verticalHeader().setVisible(False)
        manual_layout.addWidget(manual_table)
        
        manual_layers = []  # 存储手动添加的层 [(name, start, end)]
        
        def on_add_to_list():
            name = layer_name_edit.text().strip()
            if not name:
                QMessageBox.warning(dialog, "提示", "请输入层名称")
                return
            
            if no_frame_check.isChecked():
                # 不设帧范围：保留空值，渲染时用场景里的设置
                sf = ef = None
            else:
                sf = start_spin.value()
                ef = end_spin.value()
                if ef < sf:
                    QMessageBox.warning(dialog, "提示", "结束帧不能小于起始帧")
                    return
            
            manual_layers.append((name, sf, ef))
            
            row = manual_table.rowCount()
            manual_table.insertRow(row)
            manual_table.setItem(row, 0, QTableWidgetItem(name))
            manual_table.setItem(row, 1, QTableWidgetItem("—" if sf is None else str(sf)))
            manual_table.setItem(row, 2, QTableWidgetItem("—" if ef is None else str(ef)))
            
            # 删除按钮：做成单元格里的小图标，不撑满、不裁切
            del_btn = QPushButton("✕")
            del_btn.setObjectName("deleteLayerBtn")
            del_btn.setFixedSize(24, 24)
            del_btn.setCursor(Qt.PointingHandCursor)
            del_btn.setToolTip("删除该层")
            del_btn.setStyleSheet(
                "QPushButton#deleteLayerBtn { background: transparent; border: none;"
                " color: #d0d0d0; padding: 0px; min-width: 0px; font-size: 14px; }"
                "QPushButton#deleteLayerBtn:hover { color: #ff6b6b; }")
            del_btn.clicked.connect(lambda checked=False, r=row: delete_row(r))
            del_cell = QWidget()
            del_cell_layout = QHBoxLayout(del_cell)
            del_cell_layout.setContentsMargins(0, 0, 0, 0)
            del_cell_layout.setAlignment(Qt.AlignCenter)
            del_cell_layout.addWidget(del_btn)
            manual_table.setCellWidget(row, 3, del_cell)
            
            layer_name_edit.clear()
        
        def delete_row(row):
            if 0 <= row < len(manual_layers):
                manual_layers.pop(row)
                manual_table.removeRow(row)
                # 重新连接删除按钮（按钮现在包在居中的容器里）
                for r in range(manual_table.rowCount()):
                    cell = manual_table.cellWidget(r, 3)
                    btn = cell.findChild(QPushButton) if cell else None
                    if btn:
                        btn.clicked.disconnect()
                        btn.clicked.connect(lambda checked=False, r=r: delete_row(r))
        
        add_to_list_btn.clicked.connect(on_add_to_list)
        
        tabs.addTab(manual_tab, "手动添加")
        
        layout.addWidget(tabs)
        
        # 底部按钮
        btn_layout = QHBoxLayout()
        confirm_btn = QPushButton("确认添加")
        cancel_btn = QPushButton("取消")
        btn_layout.addStretch()
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(confirm_btn)
        layout.addLayout(btn_layout)
        
        def on_confirm():
            # 获取当前 Tab
            current_tab = tabs.currentIndex()
            
            if current_tab == 0:
                # 解析流程会先弹预览对话框，选中的层在那一步就已经加进去了。
                # 所以这里有解析结果时直接关闭即可；一层都没有才提示先去解析
                if cached_table.rowCount() > 0:
                    dialog.accept()
                else:
                    QMessageBox.information(dialog, "提示", "请先点击「从文件解析」按钮")
                return
            else:
                # 手动添加 Tab
                if not manual_layers:
                    QMessageBox.warning(dialog, "提示", "请先添加层到列表")
                    return
                
                for file_name in files_to_process:
                    info = self._file_info[file_name]
                    
                    existing_layers = set(info.get('layers', []))
                    new_layers = []
                    
                    for name, sf, ef in manual_layers:
                        if name not in existing_layers:
                            new_layers.append(name)
                        if sf is None or ef is None:
                            # 没有帧范围：留空，渲染时用场景自身的渲染设置
                            info['layer_frames'][name] = {
                                'start_frame': '',
                                'end_frame': '',
                                'by_frame': '',
                                'total_frames': ''
                            }
                        else:
                            info['layer_frames'][name] = {
                                'start_frame': sf,
                                'end_frame': ef,
                                'by_frame': 1.0,
                                'total_frames': ef - sf + 1 if ef >= sf else 0
                            }
                    
                    if new_layers:
                        info['layers'] = info.get('layers', []) + new_layers
                    
                    # 保存文件设置（使用 task_id）
                    self._file_list_manager.set_file_setting(file_name, 'layers', info.get('layers', []))
                    self._file_list_manager.set_file_setting(file_name, 'layer_frames', info.get('layer_frames', {}))
                    self._file_list_manager.save()
                    
                    # 更新UI
                    self._file_tree.blockSignals(True)
                    self._update_file_row(file_name, file_name)
                    self._file_tree.blockSignals(False)
                    
                    self._log(f"已为 {file_name} 手动添加 {len(new_layers)} 个渲染层", "SUCCESS")
                
                dialog.accept()
        
        confirm_btn.clicked.connect(on_confirm)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()
        # 对话框已关闭，回调引用的控件可能被销毁，必须解引用避免踩空
        self._refresh_add_layer_cache = None
    
    def _parse_layers_for_add(self, files_to_process, use_render_setup, dialog, _remaining=None):
        """从文件解析渲染层（解析放后台线程，避免 mayapy 启动期间界面卡死）"""
        remaining = list(files_to_process) if _remaining is None else list(_remaining)
        if not remaining:
            # 整个解析链跑完，刷新「已解析到的层」列表
            refresh = getattr(self, '_refresh_add_layer_cache', None)
            if refresh and dialog.isVisible():
                refresh()
            return
        while remaining:
            file_name = remaining.pop(0)
            info = self._file_info.get(file_name)
            if info is None:
                continue

            self._log(f"正在解析文件以获取渲染层: {file_name}", "INFO")

            def on_parsed(_path, layers, settings, _fn=file_name, _rest=list(remaining)):
                try:
                    self._apply_parsed_layers(dialog, _fn, layers, settings)
                except Exception as e:
                    self._log(f"解析文件失败 {_fn}: {str(e)}", "ERROR")
                self._parse_layers_for_add(files_to_process, use_render_setup, dialog, _rest)

            def on_failed(_path, error, _fn=file_name, _rest=list(remaining)):
                self._log(f"解析文件失败 {_fn}: {error}", "ERROR")
                self._parse_layers_for_add(files_to_process, use_render_setup, dialog, _rest)

            # 对话框里明确选了「新层系统」时以它为准，否则用主界面的解析方式
            mode = "renderSetup" if use_render_setup else self._current_render_layer_mode()
            self._run_scene_parse(info['file_path'], on_parsed, on_failed,
                                  render_layer_mode=mode)
            return

    def _apply_parsed_layers(self, dialog, file_name, layers, settings):
        """解析完成后构建层数据、弹出预览对话框，并把选中的层合并到文件。"""
        info = self._file_info[file_name]

        # 场景帧率随解析结果一起更新
        if settings.get('fps') is not None:
            info['fps'] = settings['fps']

        # 场景层系统，渲染时据此决定是否启用传统渲染层模式
        if settings.get('render_layer_mode') in ('legacy', 'renderSetup'):
            info['render_layer_mode'] = settings['render_layer_mode']

        # 每个层的「可渲染(Renderable)」状态
        info['layer_renderable'] = dict(settings.get('layer_renderable') or {})

        # 引用文件自带的 master 层（defaultRenderLayer1/2…）不是可渲染层
        info['layers'] = [l for l in (info.get('layers') or [])
                          if l == 'defaultRenderLayer' or not is_master_render_layer(l)]
        for stale in [l for l in (info.get('layer_frames') or {})
                      if l != 'defaultRenderLayer' and is_master_render_layer(l)]:
            info['layer_frames'].pop(stale, None)

        if not layers:
            self._log(f"文件 {file_name} 没有找到渲染层", "WARNING")
            return

        # 获取全局帧范围
        global_start = settings.get('start_frame', 1)
        global_end = settings.get('end_frame', 100)
        layer_frames_data = settings.get('layer_frames', {})

        # 构建 layer_frames
        layer_frames = {}
        for layer in layers:
            if layer in layer_frames_data:
                layer_frames[layer] = layer_frames_data[layer].copy()
            else:
                layer_frames[layer] = {
                    'start_frame': global_start,
                    'end_frame': global_end,
                    'by_frame': settings.get('by_frame', 1.0),
                    'total_frames': max(1, int(global_end - global_start + 1))
                }

        # 弹出预览对话框（过滤掉已存在于文件中的层，防止重复添加）
        existing_layers_set = set(info.get('layers', []))
        new_only_layers = [l for l in layers if l not in existing_layers_set]
        if not new_only_layers:
            QMessageBox.information(dialog, "提示", f"文件 {file_name} 的所有渲染层都已存在，无需重复添加")
            self._log(f"所有层已存在，跳过: {file_name}", "INFO")
            return
        # 构建只包含新层的 layer_frames
        new_layer_frames = {l: layer_frames[l] for l in new_only_layers if l in layer_frames}
        dlg = LayerPreviewDialog(file_name, new_only_layers, new_layer_frames, global_start, global_end,
                                 self, fps=settings.get('fps'),
                                 layer_renderable=settings.get('layer_renderable'))
        if dlg.exec_() == QDialog.Accepted:
            selected_layers = dlg.selected_layers
            selected_layer_frames = getattr(dlg, 'selected_layer_frames', {})

            if not selected_layers:
                self._log(f"文件 {file_name} 未选择任何渲染层", "INFO")
                return

            # 再次去重，确保不添加已存在的层
            existing_layers = set(info.get('layers', []))
            new_layers = []
            for layer in selected_layers:
                if layer not in existing_layers:
                    new_layers.append(layer)
                    # 只为新层设置帧数据
                    if layer in selected_layer_frames:
                        info['layer_frames'][layer] = selected_layer_frames[layer]

            # 添加新层
            if new_layers:
                info['layers'] = info.get('layers', []) + new_layers

            # 用户明确勾选的非可渲染层：以用户选择为准，照常参与渲染
            self._sync_renderable_override(info, selected_layers)

            if not new_layers:
                QMessageBox.information(dialog, "提示", "所选层均已存在，未添加新层")
                return

            # 保存文件设置（使用 task_id）
            self._file_list_manager.set_file_setting(file_name, 'layers', info.get('layers', []))
            self._file_list_manager.set_file_setting(file_name, 'layer_frames', info.get('layer_frames', {}))
            self._file_list_manager.set_file_setting(
                file_name, 'layer_renderable_override', info.get('layer_renderable_override') or [])
            self._file_list_manager.set_file_setting(file_name, 'fps', info.get('fps'))
            self._file_list_manager.save()

            # 更新UI
            self._file_tree.blockSignals(True)
            self._update_file_row(file_name, file_name)
            self._file_tree.blockSignals(False)

            self._log(f"已为 {file_name} 添加 {len(new_layers)} 个渲染层", "SUCCESS")

    def _on_clear_all(self):
        if self._file_tree.topLevelItemCount() > 0:
            reply = QMessageBox.question(
                self, "确认清空",
                "确定要清空所有文件吗？",
                QMessageBox.Yes | QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                # 停止所有渲染任务
                for task in self._render_tasks.values():
                    task.stop()
                    task.wait()
                
                # 取消已计划的关机
                try:
                    import subprocess
                    subprocess.Popen(
                        'shutdown /a',
                        shell=True,
                        creationflags=subprocess.CREATE_NO_WINDOW
                    )
                except Exception:
                    pass
                
                # 先清除所有文件的预设
                for file_name in list(self._file_info.keys()):
                    self._config_manager.clear_all_file_data(file_name)
                
                # 清空数据
                self._file_info.clear()
                self._pending_layer_previews.clear()
                self._expand_after_parse.clear()
                self._render_tasks.clear()
                self._task_queue.clear()
                self._completed_tasks.clear()
                # 任务历史记录不需要在清空列表时清除，保持独立存储
                self._current_task_id = None
                self._current_task_index = 0
                self._is_rendering = False
                self._is_paused = False
                
                # 清空文件列表
                self._file_list_manager.clear()
                
                # 清空界面
                self._file_tree.clear()
                self._progress_bar.setValue(0)
                self._progress_label.setText("0%")
                self._frame_progress_label.setText("当前帧: --")
                self._current_file_label.setText("当前文件: 无")
                
                # 重置按钮状态
                self._start_btn.setEnabled(True)
                self._pause_btn.setEnabled(False)
                self._pause_btn.setText("暂停")
                self._stop_btn.setEnabled(False)
                
                # 保存配置
                self._save_settings_to_config()

    def _on_browse_output(self):
        directory = QFileDialog.getExistingDirectory(
            self, "选择输出目录", self._output_edit.text()
        )
        if directory:
            self._output_edit.setText(directory)

    def _on_open_env_settings(self):
        """打开环境变量配置对话框"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QTableWidget, QTableWidgetItem, QHeaderView, QLineEdit, QLabel, QComboBox, QSpinBox
        
        dialog = QDialog(self)
        dialog.setWindowTitle("环境变量配置")
        dialog.resize(760, 620)
        
        layout = QVBoxLayout(dialog)
        
        # 预设选择区域
        preset_layout = QHBoxLayout()
        preset_layout.addWidget(QLabel("环境变量预设:"))
        self._env_preset_combo = QComboBox()
        self._env_preset_combo.addItem("-- 当前设置 --")
        env_presets = self._config_manager.get_env_presets()
        for name in env_presets.keys():
            self._env_preset_combo.addItem(name)
        preset_layout.addWidget(self._env_preset_combo, 1)
        
        load_preset_btn = QPushButton("加载预设")
        save_preset_btn = QPushButton("保存为预设")
        delete_preset_btn = QPushButton("删除预设")
        preset_layout.addWidget(load_preset_btn)
        preset_layout.addWidget(save_preset_btn)
        preset_layout.addWidget(delete_preset_btn)
        layout.addLayout(preset_layout)
        
        # 从项目预设提取环境变量区域
        project_preset_layout = QHBoxLayout()
        project_preset_layout.addWidget(QLabel("从项目预设提取:"))
        self._project_preset_combo = QComboBox()
        self._project_preset_combo.addItem("-- 选择项目预设 --")
        project_presets = self._config_manager.get_presets()
        for name in project_presets.keys():
            self._project_preset_combo.addItem(name)
        project_preset_layout.addWidget(self._project_preset_combo, 1)
        
        extract_from_project_btn = QPushButton("提取环境变量")
        extract_from_project_btn.setToolTip("从选中的项目预设中提取环境变量到当前列表")
        project_preset_layout.addWidget(extract_from_project_btn)
        layout.addLayout(project_preset_layout)
        
        separator = QLabel("────────── 当前环境变量 ──────────")
        separator.setStyleSheet("color: gray;")
        layout.addWidget(separator)

        # 自动填充与粘贴区域可折叠，避免占用过多高度挤占下方变量表格
        adv_toggle_layout = QHBoxLayout()
        self._env_adv_toggle_btn = QPushButton("▶ 展开自动填充与粘贴区域")
        self._env_adv_toggle_btn.setCheckable(True)
        self._env_adv_toggle_btn.setChecked(False)
        self._env_adv_toggle_btn.setToolTip("展开或折叠 Maya 版本、MtoA / Redshift / Pencil+ 根目录自动填充和粘贴区域")
        adv_toggle_layout.addWidget(self._env_adv_toggle_btn)
        adv_toggle_layout.addStretch()
        layout.addLayout(adv_toggle_layout)

        self._env_adv_panel = QWidget(dialog)
        adv_layout = QVBoxLayout(self._env_adv_panel)
        adv_layout.setContentsMargins(0, 0, 0, 0)
        adv_layout.setSpacing(6)
        layout.addWidget(self._env_adv_panel)
        
        # 嵌套层数设置
        depth_layout = QHBoxLayout()
        depth_layout.addWidget(QLabel("变量嵌套层数:"))
        self._env_depth_spin = QSpinBox()
        self._env_depth_spin.setRange(1, 100)
        self._env_depth_spin.setValue(self._config_manager.get_env_expansion_depth())
        self._env_depth_spin.setToolTip("环境变量引用展开的最大嵌套层数")
        depth_layout.addWidget(self._env_depth_spin)
        depth_layout.addStretch()
        adv_layout.addLayout(depth_layout)

        # Maya 版本 + MtoA / Redshift / Pencil+ 根目录自动填充（与环境变量预设编辑一致）
        env_maya_layout = QHBoxLayout()
        env_maya_layout.addWidget(QLabel("Maya 版本:"))
        env_maya_combo = QComboBox()
        for i in range(self._maya_combo.count()):
            env_maya_combo.addItem(self._maya_combo.itemText(i), self._maya_combo.itemData(i))
        current_maya_text = self._maya_combo.currentText()
        if current_maya_text:
            current_maya_index = env_maya_combo.findText(current_maya_text)
            if current_maya_index >= 0:
                env_maya_combo.setCurrentIndex(current_maya_index)
        env_maya_combo.setToolTip("Redshift 填充变量会按这里选择的 Maya 版本匹配插件目录")
        env_maya_layout.addWidget(env_maya_combo, 1)
        adv_layout.addLayout(env_maya_layout)

        def apply_autofill_to_table(env_vars):
            """把自动生成的变量按变量名合并进表格：同名覆盖，新变量追加"""
            table = self._env_table
            row_index = {}
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item and item.text().strip():
                    row_index.setdefault(item.text().strip().upper(), []).append(row)
            for name, value in env_vars:
                key = name.strip().upper()
                if key in row_index:
                    for row in row_index[key]:
                        table.setItem(row, 1, QTableWidgetItem(value))
                else:
                    row = table.rowCount()
                    table.insertRow(row)
                    table.setItem(row, 0, QTableWidgetItem(name))
                    table.setItem(row, 1, QTableWidgetItem(value))
                    row_index[key] = [row]

        self._add_env_autofill_rows(
            adv_layout, dialog, None, lambda: env_maya_combo.currentText(),
            apply_env_vars=apply_autofill_to_table,
        )
        
        label = QLabel("添加或修改环境变量（渲染时会传递给 Maya 进程）")
        adv_layout.addWidget(label)
        
        paste_label = QLabel("粘贴区域（支持 KEY = VALUE 格式，每行一个变量）:")
        adv_layout.addWidget(paste_label)
        
        self._env_paste_edit = QTextEdit()
        self._env_paste_edit.setPlaceholderText("支持两种格式:\n1. KEY = VALUE\n   例如: MAYA_RENDER_DESC_PATH = M:\\Pipeline\\Maya\n\n2. set \"KEY=VALUE\" (批处理格式)\n   例如: set \"MAYA_RENDER_DESC_PATH=M:\\Pipeline\\Maya\"")
        self._env_paste_edit.setMaximumHeight(100)
        adv_layout.addWidget(self._env_paste_edit)
        
        paste_btn_layout = QHBoxLayout()
        import_paste_btn = QPushButton("从粘贴内容导入")
        export_paste_btn = QPushButton("导出到粘贴板")
        self._keep_set_prefix = QCheckBox("保留 set 前缀")
        self._keep_set_prefix.setChecked(self._config_manager.get('keep_set_prefix', True))
        self._use_set_quotes = QCheckBox("使用 set \"KEY=VALUE\" 格式")
        self._use_set_quotes.setChecked(self._config_manager.get('use_set_quotes', False))
        self._use_set_quotes.setToolTip("生成 set \"KEY=VALUE\" 格式，适合包含空格的路径")
        paste_btn_layout.addWidget(import_paste_btn)
        paste_btn_layout.addWidget(export_paste_btn)
        paste_btn_layout.addWidget(self._keep_set_prefix)
        paste_btn_layout.addWidget(self._use_set_quotes)
        paste_btn_layout.addStretch()
        adv_layout.addLayout(paste_btn_layout)

        self._env_adv_panel.setVisible(False)

        def toggle_adv_panel(checked):
            self._env_adv_panel.setVisible(checked)
            self._env_adv_toggle_btn.setText(
                "▼ 折叠自动填充与粘贴区域" if checked else "▶ 展开自动填充与粘贴区域"
            )
            dialog.resize(dialog.width(), 820 if checked else 620)

        self._env_adv_toggle_btn.toggled.connect(toggle_adv_panel)
        
        separator = QLabel("────────── 表格编辑 ──────────")
        separator.setStyleSheet("color: gray;")
        layout.addWidget(separator)
        
        self._env_table = QTableWidget()
        self._env_table.setColumnCount(2)
        self._env_table.setHorizontalHeaderLabels(["变量名", "变量值"])
        self._env_table.setMinimumHeight(180)
        self._env_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._env_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self._env_table.verticalHeader().setDefaultSectionSize(40)
        self._env_table.setWordWrap(False)
        self._env_table.setTextElideMode(Qt.ElideMiddle)
        # 设置表格样式，提高选中单元格可读性
        self._env_table.setStyleSheet("""
            QTableWidget {
                background-color: #1e1e1e;
                color: #e0e0e0;
                gridline-color: #333333;
                selection-background-color: #00bfff;
                selection-color: #000000;
                font-size: 14px;
            }
            QTableWidget::item {
                padding: 5px;
                border: none;
                color: #e0e0e0;
                font-size: 14px;
            }
            QTableWidget::item:selected {
                background-color: #00bfff !important;
                color: #000000 !important;
                font-weight: bold;
            }
            QTableWidget::item:selected:!active {
                background-color: #00a8e6 !important;
                color: #000000 !important;
                font-weight: bold;
            }
            QTableWidget::item:focus {
                background-color: #00bfff !important;
                color: #000000 !important;
                font-weight: bold;
                outline: none;
            }
            QTableWidget QLineEdit {
                background-color: #2a2a2a;
                color: #ffffff;
                border: 2px solid #00bfff;
                padding: 5px;
                font-size: 14px;
                min-height: 30px;
            }
            QTableWidget::horizontalHeader {
                background-color: #141414;
                color: #ffffff;
                font-weight: bold;
                font-size: 14px;
                min-height: 35px;
            }
            QTableWidget::verticalHeader {
                background-color: #141414;
                color: #ffffff;
                font-size: 14px;
                min-width: 40px;
            }
        """)
        
        # 自定义编辑器，双击时弹出大编辑框
        class LargeLineEditor(QItemDelegate):
            def createEditor(self, parent, option, index):
                editor = QLineEdit(parent)
                editor.setMinimumHeight(35)
                editor.setStyleSheet("""
                    QLineEdit {
                        background-color: #2a2a2a;
                        color: #ffffff;
                        border: 2px solid #00bfff;
                        padding: 5px;
                        font-size: 14px;
                    }
                """)
                return editor
            
            def setEditorData(self, editor, index):
                value = index.model().data(index, Qt.EditRole)
                editor.setText(str(value) if value else "")
                editor.selectAll()
            
            def updateEditorGeometry(self, editor, option, index):
                # 让编辑器比单元格更宽，以便显示更多内容
                rect = option.rect
                # 扩展编辑器的宽度，至少为单元格宽度的2倍或最小400px
                new_width = max(rect.width() * 2, 400)
                new_rect = QRect(rect.x(), rect.y(), new_width, max(rect.height(), 35))
                editor.setGeometry(new_rect)
        
        self._env_table.setItemDelegate(LargeLineEditor(self._env_table))
        
        self._env_table.setRowCount(len(self._custom_env_vars))
        for i, env in enumerate(self._custom_env_vars):
            self._env_table.setItem(i, 0, QTableWidgetItem(env['name']))
            self._env_table.setItem(i, 1, QTableWidgetItem(env['value']))
        
        layout.addWidget(self._env_table, 1)

        # 传统渲染层（旧层）开关：等价于在环境变量里加 MAYA_ENABLE_LEGACY_RENDER_LAYERS=1。
        # 变量是「存在即生效」，所以取消勾选 = 删掉该变量，回到新层系统。
        def legacy_env_rows():
            rows = []
            for row in range(self._env_table.rowCount()):
                item = self._env_table.item(row, 0)
                if item and item.text().strip().upper() == 'MAYA_ENABLE_LEGACY_RENDER_LAYERS':
                    rows.append(row)
            return rows

        def sync_legacy_env(checked):
            rows = legacy_env_rows()
            if checked:
                if rows:
                    self._env_table.setItem(rows[0], 1, QTableWidgetItem("1"))
                    for row in reversed(rows[1:]):
                        self._env_table.removeRow(row)
                else:
                    row = self._env_table.rowCount()
                    self._env_table.insertRow(row)
                    self._env_table.setItem(row, 0, QTableWidgetItem("MAYA_ENABLE_LEGACY_RENDER_LAYERS"))
                    self._env_table.setItem(row, 1, QTableWidgetItem("1"))
            else:
                for row in reversed(rows):
                    self._env_table.removeRow(row)

        legacy_check = QCheckBox("启用传统渲染层（旧层）")
        legacy_check.setToolTip(
            "等价于添加环境变量 MAYA_ENABLE_LEGACY_RENDER_LAYERS=1。\n"
            "该变量是「存在即生效」：勾选后 Maya 以传统渲染层模式启动；\n"
            "取消勾选会移除该变量，恢复新层系统 Render Setup。"
        )
        legacy_check.setChecked(bool(legacy_env_rows()))
        legacy_check.toggled.connect(sync_legacy_env)
        legacy_row = QHBoxLayout()
        legacy_row.addWidget(legacy_check)
        legacy_row.addStretch()
        layout.addLayout(legacy_row)

        button_layout = QHBoxLayout()
        add_btn = QPushButton("添加行")
        remove_btn = QPushButton("删除选中")
        clear_btn = QPushButton("清空")
        button_layout.addWidget(add_btn)
        button_layout.addWidget(remove_btn)
        button_layout.addWidget(clear_btn)
        layout.addLayout(button_layout)
        
        confirm_btn = QPushButton("确认")
        cancel_btn = QPushButton("取消")
        btn_layout = QHBoxLayout()
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(confirm_btn)
        layout.addLayout(btn_layout)
        
        def add_row():
            row = self._env_table.rowCount()
            self._env_table.insertRow(row)
            self._env_table.setItem(row, 0, QTableWidgetItem(""))
            self._env_table.setItem(row, 1, QTableWidgetItem(""))
        
        def remove_row():
            selected_rows = sorted([i.row() for i in self._env_table.selectedItems()], reverse=True)
            for row in selected_rows:
                self._env_table.removeRow(row)
            legacy_check.setChecked(bool(legacy_env_rows()))
        
        def clear_all():
            self._env_table.setRowCount(0)
            legacy_check.setChecked(False)
        
        def import_from_paste():
            paste_text = self._env_paste_edit.toPlainText().strip()
            if not paste_text:
                return
            
            lines = paste_text.split('\n')
            imported = 0
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                
                key = None
                value = None
                
                # 处理 set "KEY=VALUE" 格式 (批处理脚本格式)
                # 使用正则表达式更可靠地提取
                import re
                set_match = re.match(r'^\s*set\s*["\']([^="\']+)=(.*)["\']?\s*$', line, re.IGNORECASE)
                if set_match:
                    key = set_match.group(1).strip()
                    value = set_match.group(2).strip().strip('"\'')
                # 处理 KEY = VALUE 格式
                elif '=' in line:
                    parts = line.split('=', 1)
                    if len(parts) == 2:
                        key = parts[0].strip().strip('"\'')
                        value = parts[1].strip().strip('"\'')
                
                if key:
                    row = self._env_table.rowCount()
                    self._env_table.insertRow(row)
                    self._env_table.setItem(row, 0, QTableWidgetItem(key))
                    self._env_table.setItem(row, 1, QTableWidgetItem(value))
                    imported += 1
            
            self._env_paste_edit.clear()
            legacy_check.setChecked(bool(legacy_env_rows()))
            self._log(f"已导入 {imported} 个环境变量", "INFO")
        
        def export_to_paste():
            keep_set = self._keep_set_prefix.isChecked()
            use_quotes = self._use_set_quotes.isChecked()
            self._log(f"导出: 保留set前缀={keep_set}, 使用引号={use_quotes}", "INFO")
            export_lines = []
            for i in range(self._env_table.rowCount()):
                name_item = self._env_table.item(i, 0)
                value_item = self._env_table.item(i, 1)
                if name_item and value_item:
                    name = name_item.text().strip()
                    value = value_item.text().strip()
                    if name:
                        if keep_set:
                            if use_quotes:
                                export_lines.append(f'set "{name}={value}"')
                            else:
                                export_lines.append(f'set {name}={value}')
                        else:
                            export_lines.append(f"{name} = {value}")
            self._env_paste_edit.setPlainText('\n'.join(export_lines))
        
        def confirm():
            # 传统层开关勾选时统一写成 1：该变量只看是否存在，写 0 也会生效，容易误导
            if legacy_check.isChecked():
                for row in legacy_env_rows():
                    self._env_table.setItem(row, 1, QTableWidgetItem("1"))

            self._custom_env_vars.clear()
            for i in range(self._env_table.rowCount()):
                name = self._env_table.item(i, 0).text().strip()
                value = self._env_table.item(i, 1).text().strip()
                if name:
                    self._custom_env_vars.append({'name': name, 'value': value})
            self._config_manager.set('keep_set_prefix', self._keep_set_prefix.isChecked())
            self._config_manager.set('use_set_quotes', self._use_set_quotes.isChecked())
            self._config_manager.set_env_expansion_depth(self._env_depth_spin.value())
            dialog.accept()
        
        def load_env_preset():
            """加载环境变量预设"""
            preset_name = self._env_preset_combo.currentText()
            if preset_name == "-- 当前设置 --":
                return
            
            env_presets = self._config_manager.get_env_presets()
            if preset_name not in env_presets:
                return
            
            preset_data = env_presets[preset_name]
            env_vars = preset_data.get('env_vars', [])
            
            # 清空当前表格
            self._env_table.setRowCount(0)
            
            # 加载预设的环境变量
            for env in env_vars:
                row = self._env_table.rowCount()
                self._env_table.insertRow(row)
                self._env_table.setItem(row, 0, QTableWidgetItem(env.get('name', '')))
                self._env_table.setItem(row, 1, QTableWidgetItem(env.get('value', '')))
            
            legacy_check.setChecked(bool(legacy_env_rows()))
            self._log(f"已加载环境变量预设: {preset_name} ({len(env_vars)} 个变量)", "INFO")
        
        def save_env_preset():
            """保存当前环境变量为预设"""
            from PyQt5.QtWidgets import QInputDialog
            
            preset_name, ok = QInputDialog.getText(self, "保存预设", "请输入预设名称:")
            if not ok or not preset_name.strip():
                return
            
            preset_name = preset_name.strip()
            
            # 收集当前表格中的环境变量
            env_vars = []
            for i in range(self._env_table.rowCount()):
                name_item = self._env_table.item(i, 0)
                value_item = self._env_table.item(i, 1)
                if name_item and value_item:
                    name = name_item.text().strip()
                    value = value_item.text().strip()
                    if name:
                        env_vars.append({'name': name, 'value': value})
            
            # 保存预设
            self._config_manager.save_env_preset(preset_name, env_vars)
            self._config_manager.save_config()
            
            # 更新下拉框
            self._env_preset_combo.clear()
            self._env_preset_combo.addItem("-- 当前设置 --")
            env_presets = self._config_manager.get_env_presets()
            for name in env_presets.keys():
                self._env_preset_combo.addItem(name)
            
            self._log(f"已保存环境变量预设: {preset_name} ({len(env_vars)} 个变量)", "SUCCESS")
        
        def delete_env_preset():
            """删除环境变量预设"""
            preset_name = self._env_preset_combo.currentText()
            if preset_name == "-- 当前设置 --":
                QMessageBox.warning(self, "错误", "请选择要删除的预设")
                return
            
            reply = QMessageBox.question(
                self,
                "确认删除",
                f"确定要删除预设 '{preset_name}' 吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No
            )
            
            if reply != QMessageBox.Yes:
                return
            
            self._config_manager.delete_env_preset(preset_name)
            self._config_manager.save_config()
            
            # 更新下拉框
            self._env_preset_combo.clear()
            self._env_preset_combo.addItem("-- 当前设置 --")
            env_presets = self._config_manager.get_env_presets()
            for name in env_presets.keys():
                self._env_preset_combo.addItem(name)
        
        def extract_from_project_preset():
            """从项目预设提取环境变量"""
            preset_name = self._project_preset_combo.currentText()
            if preset_name == "-- 选择项目预设 --":
                QMessageBox.warning(dialog, "提示", "请先选择一个项目预设")
                return
            
            project_preset = self._config_manager.get_preset(preset_name)
            if not project_preset:
                QMessageBox.warning(dialog, "错误", "项目预设不存在")
                return
            
            env_vars = project_preset.get('env_vars', [])
            if not env_vars:
                QMessageBox.information(dialog, "提示", "该项目预设中没有环境变量")
                return
            
            # 将提取的环境变量添加到表格末尾
            for env in env_vars:
                row = self._env_table.rowCount()
                self._env_table.insertRow(row)
                self._env_table.setItem(row, 0, QTableWidgetItem(env.get('name', '')))
                self._env_table.setItem(row, 1, QTableWidgetItem(env.get('value', '')))
            
            self._log(f"已从项目预设 '{preset_name}' 提取 {len(env_vars)} 个环境变量", "INFO")
        
        add_btn.clicked.connect(add_row)
        remove_btn.clicked.connect(remove_row)
        clear_btn.clicked.connect(clear_all)
        import_paste_btn.clicked.connect(import_from_paste)
        export_paste_btn.clicked.connect(export_to_paste)
        extract_from_project_btn.clicked.connect(extract_from_project_preset)
        confirm_btn.clicked.connect(confirm)
        cancel_btn.clicked.connect(dialog.reject)
        load_preset_btn.clicked.connect(load_env_preset)
        save_preset_btn.clicked.connect(save_env_preset)
        delete_preset_btn.clicked.connect(delete_env_preset)
        
        dialog.exec_()

    def _on_open_plugin_settings(self):
        """打开插件加载配置对话框"""
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QListWidget, QListWidgetItem, QComboBox, QInputDialog
        
        dialog = QDialog(self)
        dialog.setWindowTitle("插件加载配置")
        dialog.resize(500, 400)
        
        layout = QVBoxLayout(dialog)
        
        # 预设选择区域
        preset_layout = QHBoxLayout()
        preset_layout.addWidget(QLabel("插件预设:"))
        plugin_preset_combo = QComboBox()
        plugin_preset_combo.addItem("-- 当前设置 --")
        plugin_presets = self._config_manager.get_plugin_presets()
        for name in plugin_presets.keys():
            plugin_preset_combo.addItem(name)
        preset_layout.addWidget(plugin_preset_combo, 1)
        
        load_preset_btn = QPushButton("加载预设")
        save_preset_btn = QPushButton("保存为预设")
        delete_preset_btn = QPushButton("删除预设")
        preset_layout.addWidget(load_preset_btn)
        preset_layout.addWidget(save_preset_btn)
        preset_layout.addWidget(delete_preset_btn)
        layout.addLayout(preset_layout)
        
        separator = QLabel("────────── 当前插件列表 ──────────")
        separator.setStyleSheet("color: gray;")
        layout.addWidget(separator)
        
        label = QLabel("添加要预加载的插件或模块（.mll 文件路径、.mod 模块文件或插件名称）")
        layout.addWidget(label)
        
        self._plugin_list = QListWidget()
        for plugin in self._custom_plugins:
            QListWidgetItem(plugin, self._plugin_list)
        layout.addWidget(self._plugin_list)
        
        input_layout = QHBoxLayout()
        self._plugin_edit = QLineEdit()
        self._plugin_edit.setPlaceholderText("输入插件路径、模块文件或名称...")
        input_layout.addWidget(self._plugin_edit)
        add_btn = QPushButton("添加")
        input_layout.addWidget(add_btn)
        layout.addLayout(input_layout)
        
        button_layout = QHBoxLayout()
        remove_btn = QPushButton("删除选中")
        clear_btn = QPushButton("清空")
        import_btn = QPushButton("从文件导入")
        button_layout.addWidget(remove_btn)
        button_layout.addWidget(clear_btn)
        button_layout.addWidget(import_btn)
        layout.addLayout(button_layout)
        
        confirm_btn = QPushButton("确认")
        cancel_btn = QPushButton("取消")
        btn_layout = QHBoxLayout()
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(confirm_btn)
        layout.addLayout(btn_layout)
        
        def add_plugin():
            plugin = self._plugin_edit.text().strip()
            if plugin and plugin not in self._custom_plugins:
                QListWidgetItem(plugin, self._plugin_list)
                self._plugin_edit.clear()
        
        def remove_plugin():
            for item in self._plugin_list.selectedItems():
                self._plugin_list.takeItem(self._plugin_list.row(item))
        
        def clear_all():
            self._plugin_list.clear()
        
        def import_plugins():
            files, _ = QFileDialog.getOpenFileNames(
                self, "选择插件或模块文件", "", "Maya 插件 (*.mll);;Maya 模块 (*.mod);;所有文件 (*.*)"
            )
            for file in files:
                if file not in self._custom_plugins:
                    QListWidgetItem(file, self._plugin_list)
        
        def load_plugin_preset():
            """加载插件预设"""
            preset_name = plugin_preset_combo.currentText()
            if preset_name == "-- 当前设置 --":
                return
            
            plugin_presets = self._config_manager.get_plugin_presets()
            if preset_name not in plugin_presets:
                return
            
            preset_data = plugin_presets[preset_name]
            plugins = preset_data.get('plugins', [])
            
            # 清空当前列表
            self._plugin_list.clear()
            
            # 加载预设的插件
            for plugin in plugins:
                QListWidgetItem(plugin, self._plugin_list)
            
            self._log(f"已加载插件预设: {preset_name} ({len(plugins)} 个插件)", "INFO")
        
        def save_plugin_preset():
            """保存当前插件为预设"""
            preset_name, ok = QInputDialog.getText(self, "保存预设", "请输入预设名称:")
            if not ok or not preset_name.strip():
                return
            
            preset_name = preset_name.strip()
            
            # 收集当前列表中的插件
            plugins = []
            for i in range(self._plugin_list.count()):
                plugin = self._plugin_list.item(i).text().strip()
                if plugin:
                    plugins.append(plugin)
            
            # 保存预设
            self._config_manager.save_plugin_preset(preset_name, plugins)
            self._config_manager.save_config()
            
            # 更新下拉框
            plugin_preset_combo.clear()
            plugin_preset_combo.addItem("-- 当前设置 --")
            plugin_presets = self._config_manager.get_plugin_presets()
            for name in plugin_presets.keys():
                plugin_preset_combo.addItem(name)
            
            self._log(f"已保存插件预设: {preset_name} ({len(plugins)} 个插件)", "SUCCESS")
        
        def delete_plugin_preset():
            """删除插件预设"""
            preset_name = plugin_preset_combo.currentText()
            if preset_name == "-- 当前设置 --":
                return
            
            from PyQt5.QtWidgets import QMessageBox
            reply = QMessageBox.question(self, "删除预设", f"确定要删除预设 '{preset_name}' 吗？")
            if reply == QMessageBox.Yes:
                self._config_manager.delete_plugin_preset(preset_name)
                self._config_manager.save_config()
                
                # 更新下拉框
                plugin_preset_combo.clear()
                plugin_preset_combo.addItem("-- 当前设置 --")
                plugin_presets = self._config_manager.get_plugin_presets()
                for name in plugin_presets.keys():
                    plugin_preset_combo.addItem(name)
                
                self._log(f"已删除插件预设: {preset_name}", "INFO")
        
        def confirm():
            self._custom_plugins = []
            for i in range(self._plugin_list.count()):
                plugin = self._plugin_list.item(i).text().strip()
                if plugin:
                    self._custom_plugins.append(plugin)
            self._config_manager.set_plugins(self._custom_plugins)
            dialog.accept()
        
        add_btn.clicked.connect(add_plugin)
        remove_btn.clicked.connect(remove_plugin)
        clear_btn.clicked.connect(clear_all)
        import_btn.clicked.connect(import_plugins)
        load_preset_btn.clicked.connect(load_plugin_preset)
        save_preset_btn.clicked.connect(save_plugin_preset)
        delete_preset_btn.clicked.connect(delete_plugin_preset)
        confirm_btn.clicked.connect(confirm)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _on_open_default_preset_settings(self):
        """打开默认预设设置对话框"""
        dialog = QDialog(self)
        dialog.setWindowTitle("默认预设设置")
        dialog.resize(400, 150)
        dialog.setStyleSheet("""
            QDialog {
                background-color: #1e1e1e;
                color: #e0e0e0;
            }
            QLabel {
                color: #e0e0e0;
                font-size: 13px;
            }
            QComboBox {
                background-color: #2d2d2d;
                color: #e0e0e0;
                border: 1px solid #555555;
                padding: 5px;
                font-size: 13px;
            }
            QPushButton {
                background-color: #3d3d3d;
                color: #e0e0e0;
                border: 1px solid #555555;
                padding: 5px 15px;
                font-size: 13px;
                min-width: 80px;
            }
            QPushButton:hover {
                background-color: #4d4d4d;
            }
            QPushButton:pressed {
                background-color: #2d2d2d;
            }
        """)
        
        layout = QVBoxLayout(dialog)
        
        info_label = QLabel("默认预设会在新添加文件时自动应用\n（如果文件没有单独设置预设）")
        info_label.setStyleSheet("color: #aaa; font-size: 12px; padding: 8px; background-color: #2a3a5a; border-radius: 5px;")
        layout.addWidget(info_label)
        
        combo_layout = QHBoxLayout()
        combo_layout.addWidget(QLabel("默认预设:"))
        combo = QComboBox()
        combo.addItem("-- 不设置默认预设 --")
        presets = self._config_manager.get_presets()
        combo.addItems(list(presets.keys()))
        current_default = self._config_manager.get_default_preset()
        if current_default:
            index = combo.findText(current_default)
            if index >= 0:
                combo.setCurrentIndex(index)
        combo_layout.addWidget(combo, 1)
        layout.addLayout(combo_layout)
        
        btn_layout = QHBoxLayout()
        save_btn = QPushButton("保存")
        save_btn.setStyleSheet("background-color: #0078d4; color: #ffffff; font-weight: bold;")
        btn_layout.addWidget(save_btn)
        cancel_btn = QPushButton("取消")
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)
        
        def save():
            selected = combo.currentText()
            if selected == "-- 不设置默认预设 --":
                self._config_manager.set_default_preset(None)
                self._log("已清除默认预设设置", "INFO")
            else:
                self._config_manager.set_default_preset(selected)
                self._log(f"已设置默认预设: {selected}", "INFO")
            self._config_manager.save_config()
            QMessageBox.information(self, "成功", f"默认预设已保存: {selected}")
            dialog.accept()
        
        save_btn.clicked.connect(save)
        cancel_btn.clicked.connect(dialog.reject)
        
        dialog.exec_()

    def _add_env_autofill_rows(self, layout, dialog, env_text, get_maya_version, apply_env_vars=None):
        """在环境变量编辑框上方加入 MtoA / Redshift / Pencil+ 根目录自动填充行（参照 NukeEnvManager）

        默认把生成的变量合并进 env_text；传入 apply_env_vars(env_vars) 时可合并到
        其他位置（例如环境变量配置窗口的表格）。
        """
        mtoa_layout = QHBoxLayout()
        mtoa_layout.addWidget(QLabel("MtoA 根目录:"))
        mtoa_root_edit = QLineEdit()
        mtoa_root_edit.setPlaceholderText("例如: M:\\Pipeline_Data\\...\\MtoA-5.3.2-2024")
        mtoa_root_edit.setToolTip("填 Arnold(MtoA) 安装根目录，点「填充变量」自动生成 PATH / MAYA_PLUG_IN_PATH 等 9 个变量")
        mtoa_layout.addWidget(mtoa_root_edit, 1)
        arnold_fill_btn = QPushButton("填充变量")
        mtoa_layout.addWidget(arnold_fill_btn)
        layout.addLayout(mtoa_layout)
        
        redshift_layout = QHBoxLayout()
        redshift_layout.addWidget(QLabel("Redshift 根目录:"))
        redshift_root_edit = QLineEdit()
        redshift_root_edit.setPlaceholderText("例如: M:\\Pipeline_Data\\...\\Redshift_3.0.45（可填上一级）")
        redshift_root_edit.setToolTip("填 Redshift 安装根目录，点「填充变量」自动生成 REDSHIFT_* 变量")
        redshift_layout.addWidget(redshift_root_edit, 1)
        redshift_fill_btn = QPushButton("填充变量")
        redshift_layout.addWidget(redshift_fill_btn)
        layout.addLayout(redshift_layout)

        pencil_layout = QHBoxLayout()
        pencil_layout.addWidget(QLabel("Pencil+ 根目录:"))
        pencil_root_edit = QLineEdit()
        pencil_root_edit.setPlaceholderText("例如: A:\\PSOFT\\Pencil+ 4 for Maya\\modules（可填上一级）")
        pencil_root_edit.setToolTip("填 Pencil+ 4 for Maya 安装目录（包含 .mod 的 modules 目录或上一级），点「填充变量」自动生成 MAYA_MODULE_PATH")
        pencil_layout.addWidget(pencil_root_edit, 1)
        pencil_fill_btn = QPushButton("填充变量")
        pencil_layout.addWidget(pencil_fill_btn)
        layout.addLayout(pencil_layout)

        def apply_vars(env_vars):
            if apply_env_vars is not None:
                apply_env_vars(env_vars)
            else:
                env_text.setPlainText(merge_env_text(env_text.toPlainText(), env_vars))
        
        def fill_arnold():
            root = mtoa_root_edit.text().strip()
            if not root:
                QMessageBox.warning(dialog, "提示", "请先填写 MtoA 根目录")
                return
            env_vars = build_arnold_env_vars(root)
            apply_vars(env_vars)
            self._log(f"已按 MtoA 根目录填充 {len(env_vars)} 个环境变量", "INFO")
        
        def fill_redshift():
            root = redshift_root_edit.text().strip()
            if not root:
                QMessageBox.warning(dialog, "提示", "请先填写 Redshift 根目录")
                return
            maya_version = maya_version_digits(get_maya_version())
            if not maya_version:
                QMessageBox.warning(dialog, "提示", "识别不到 Maya 版本号，无法生成 Redshift 插件路径")
                return
            env_vars, real_root, plugin_ver, exact = build_redshift_env_vars(root, maya_version)
            apply_vars(env_vars)
            self._log(f"已按 Redshift 根目录填充 {len(env_vars)} 个环境变量（Maya {plugin_ver}）", "INFO")
            if not exact:
                self._log(f"提示: {real_root} 的 Plugins\\Maya 里没有 {maya_version}，已改用 {plugin_ver}", "WARNING")
        
        def fill_pencil():
            root = pencil_root_edit.text().strip()
            if not root:
                QMessageBox.warning(dialog, "提示", "请先填写 Pencil+ 根目录")
                return
            env_vars, modules_dir = build_pencil_env_vars(root)
            if not env_vars:
                QMessageBox.warning(
                    dialog, "提示",
                    "未找到 Pencil+ 的 .mod 模块文件\n请填写包含 .mod 的 modules 目录或其上一级目录",
                )
                return
            apply_vars(env_vars)
            self._log(f"已按 Pencil+ 根目录填充 {len(env_vars)} 个环境变量（MAYA_MODULE_PATH={modules_dir}）", "INFO")

        arnold_fill_btn.clicked.connect(fill_arnold)
        redshift_fill_btn.clicked.connect(fill_redshift)
        pencil_fill_btn.clicked.connect(fill_pencil)

    def _on_open_preset_settings(self):
        """打开项目预设配置对话框"""
        dialog = QDialog(self)
        dialog.setWindowTitle("项目预设管理")
        dialog.resize(900, 700)
        dialog.setStyleSheet("""
            QDialog {
                background-color: #1e1e1e;
                color: #e0e0e0;
            }
            QLabel {
                color: #e0e0e0;
                font-size: 13px;
            }
            QLineEdit {
                background-color: #2d2d2d;
                color: #e0e0e0;
                border: 1px solid #555555;
                padding: 5px;
                font-size: 13px;
            }
            QPushButton {
                background-color: #3d3d3d;
                color: #e0e0e0;
                border: 1px solid #555555;
                padding: 5px 15px;
                font-size: 13px;
                min-width: 80px;
            }
            QPushButton:hover {
                background-color: #4d4d4d;
            }
            QPushButton:pressed {
                background-color: #2d2d2d;
            }
            QListWidget {
                background-color: #2d2d2d;
                color: #e0e0e0;
                border: 1px solid #555555;
                font-size: 13px;
            }
            QListWidget::item {
                padding: 5px;
            }
            QListWidget::item:selected {
                background-color: #0078d4;
                color: #ffffff;
            }
            QComboBox {
                background-color: #2d2d2d;
                color: #e0e0e0;
                border: 1px solid #555555;
                padding: 5px;
                font-size: 13px;
            }
            QComboBox::drop-down {
                border: none;
            }
            QTabWidget::pane {
                border: 1px solid #555555;
                background-color: #1e1e1e;
            }
            QTabBar::tab {
                background-color: #2d2d2d;
                color: #e0e0e0;
                padding: 8px 20px;
                border: 1px solid #555555;
                font-size: 13px;
            }
            QTabBar::tab:selected {
                background-color: #0078d4;
                color: #ffffff;
            }
            QTextEdit {
                background-color: #2d2d2d;
                color: #e0e0e0;
                border: 1px solid #555555;
                font-size: 12px;
            }
        """)
        
        layout = QVBoxLayout(dialog)
        
        tab_widget = QTabWidget()
        
        # 预设管理标签页
        preset_tab = QWidget()
        preset_layout = QVBoxLayout(preset_tab)
        
        # 预设说明
        info_label = QLabel("预设用于保存全局渲染设置（Maya版本、渲染器、输出路径、环境变量、插件等）\n"
                           "文件级别的设置（渲染层、帧范围、摄像机）由每个文件单独管理\n\n"
                           "快速使用预设：\n"
                           "  1. 在文件列表中选择文件\n"
                           "  2. 从顶部「项目预设」下拉框选择预设\n"
                           "  3. 点击「应用到选中文件」或「应用到全部」\n"
                           "  4. 也可通过右键菜单「设置预设」为文件指定预设\n\n"
                           "提示：应用预设后，文件名会显示预设名称，如 test.ma [Arnold 2024]")
        info_label.setStyleSheet("color: #aaa; font-size: 12px; padding: 8px; background-color: #2a3a5a; border-radius: 5px;")
        preset_layout.addWidget(info_label)
        
        # 左侧预设列表
        list_layout = QHBoxLayout()
        
        self._preset_list = QListWidget()
        self._preset_list.setMaximumWidth(200)
        presets = self._config_manager.get_presets()
        for name in presets.keys():
            QListWidgetItem(name, self._preset_list)
        list_layout.addWidget(self._preset_list)
        
        # 右侧预设详情
        detail_layout = QVBoxLayout()
        
        detail_layout.addWidget(QLabel("预设详情:"))
        
        self._preset_detail = QTextEdit()
        self._preset_detail.setReadOnly(True)
        detail_layout.addWidget(self._preset_detail)
        
        list_layout.addLayout(detail_layout)
        preset_layout.addLayout(list_layout)
        
        # 底部按钮
        preset_input_layout = QHBoxLayout()
        self._preset_name_edit = QLineEdit()
        self._preset_name_edit.setPlaceholderText("预设名称...")
        preset_input_layout.addWidget(self._preset_name_edit)
        create_preset_btn = QPushButton("创建预设")
        edit_preset_btn = QPushButton("编辑预设")
        save_preset_btn = QPushButton("保存当前设置为预设")
        delete_preset_btn = QPushButton("删除预设")
        preset_input_layout.addWidget(create_preset_btn)
        preset_input_layout.addWidget(edit_preset_btn)
        preset_input_layout.addWidget(save_preset_btn)
        preset_input_layout.addWidget(delete_preset_btn)
        create_from_file_btn = QPushButton("从选中文件创建预设")
        preset_input_layout.addWidget(create_from_file_btn)
        preset_layout.addLayout(preset_input_layout)
        
        # 默认预设设置
        default_preset_layout = QHBoxLayout()
        default_preset_layout.addWidget(QLabel("默认预设:"))
        dialog_default_preset_combo = QComboBox()
        dialog_default_preset_combo.addItem("-- 不设置默认预设 --")
        dialog_default_preset_combo.addItems(list(presets.keys()))
        current_default = self._config_manager.get_default_preset()
        if current_default:
            index = dialog_default_preset_combo.findText(current_default)
            if index >= 0:
                dialog_default_preset_combo.setCurrentIndex(index)
        default_preset_layout.addWidget(dialog_default_preset_combo, 1)
        save_default_btn = QPushButton("保存默认预设")
        default_preset_layout.addWidget(save_default_btn)
        preset_layout.addLayout(default_preset_layout)
        
        # 应用预设按钮
        apply_preset_layout = QHBoxLayout()
        apply_preset_btn = QPushButton("应用选中预设")
        apply_preset_btn.setStyleSheet("background-color: #0078d4; color: #ffffff; font-weight: bold;")
        apply_preset_layout.addWidget(apply_preset_btn)
        apply_preset_layout.addStretch()
        preset_layout.addLayout(apply_preset_layout)
        
        preset_layout.addSpacing(10)
        
        # 导入导出按钮
        io_layout = QHBoxLayout()
        export_preset_btn = QPushButton("导出选中预设")
        import_preset_btn = QPushButton("导入预设")
        io_layout.addWidget(export_preset_btn)
        io_layout.addWidget(import_preset_btn)
        io_layout.addStretch()
        preset_layout.addLayout(io_layout)
        
        tab_widget.addTab(preset_tab, "预设管理")
        
        # 文件预设标签页
        file_preset_tab = QWidget()
        file_preset_layout = QVBoxLayout(file_preset_tab)
        
        file_preset_info = QLabel("选择一个已配置好的文件作为模板，快速创建预设\n\n"
                                  "步骤：\n"
                                  "  1. 在下方列表中选择一个文件\n"
                                  "  2. 切换到「预设管理」标签页\n"
                                  "  3. 输入预设名称\n"
                                  "  4. 点击「从选中文件创建预设」按钮")
        file_preset_info.setStyleSheet("color: #aaa; font-size: 12px; padding: 8px; background-color: #2a3a5a; border-radius: 5px;")
        file_preset_layout.addWidget(file_preset_info)
        
        self._file_preset_list = QListWidget()
        self._file_preset_list.setMaximumWidth(300)
        for task_id in self._file_info.keys():
            QListWidgetItem(task_id, self._file_preset_list)
        file_preset_layout.addWidget(self._file_preset_list)
        
        tab_widget.addTab(file_preset_tab, "文件预设")
        
        layout.addWidget(tab_widget)
        
        close_btn = QPushButton("关闭")
        layout.addWidget(close_btn)
        
        def update_preset_detail():
            """更新预设详情显示"""
            current_item = self._preset_list.currentItem()
            if not current_item:
                self._preset_detail.setPlainText("请选择一个预设查看详细信息")
                return
            
            preset_name = current_item.text()
            preset_data = self._config_manager.get_preset(preset_name)
            if not preset_data:
                self._preset_detail.setPlainText("预设数据无效")
                return
            
            detail_text = f"预设名称: {preset_name}\n\n"
            detail_text += "=== 全局设置 ===\n"
            detail_text += f"Maya版本: {preset_data.get('maya_version', '未设置')}\n"
            detail_text += f"渲染器: {preset_data.get('renderer', '未设置')}\n"
            detail_text += f"输出路径: {preset_data.get('output_path', '未设置')}\n"
            detail_text += f"输出路径模板: {preset_data.get('output_template', '未设置')}\n"
            detail_text += f"输出路径模板启用: {'是' if preset_data.get('output_template_enabled', False) else '否'}\n"
            detail_text += f"项目路径(-proj): {preset_data.get('project_path', '未设置')}\n"
            detail_text += f"单任务超时: {'启用 (' if preset_data.get('timeout_enabled', True) else '禁用 ('}{preset_data.get('timeout', '未设置')} 分钟)\n"
            detail_text += f"跳过已存在帧: {'是' if preset_data.get('skip_existing_frames', False) else '否'}\n"
            detail_text += f"兼容模式: {'是' if preset_data.get('skip_compatible_mode', False) else '否'}\n"
            
            if preset_data.get('skip_renderer'):
                detail_text += f"跳过渲染器: {preset_data['skip_renderer']}\n"
            
            detail_text += f"\n=== 环境变量 ({len(preset_data.get('env_vars', []))} 个) ===\n"
            for env_var in preset_data.get('env_vars', []):
                detail_text += f"  {env_var.get('name', '')} = {env_var.get('value', '')}\n"
            
            detail_text += f"\n=== 插件 ({len(preset_data.get('plugins', []))} 个) ===\n"
            for plugin in preset_data.get('plugins', []):
                detail_text += f"  {plugin}\n"
            
            self._preset_detail.setPlainText(detail_text)
        
        def save_default_preset():
            selected = dialog_default_preset_combo.currentText()
            if selected == "-- 不设置默认预设 --":
                self._config_manager.set_default_preset(None)
                self._log("已清除默认预设设置", "INFO")
            else:
                self._config_manager.set_default_preset(selected)
            self._config_manager.save_config()
            self._refresh_default_preset_combo()
            QMessageBox.information(self, "成功", f"默认预设已保存: {selected}")
        
        def save_preset():
            preset_name = self._preset_name_edit.text().strip()
            if not preset_name:
                QMessageBox.warning(self, "错误", "请输入预设名称")
                return
            
            preset_data = {
                'maya_version': self._maya_combo.currentText(),
                'renderer': self._renderer_combo.currentText(),
                'output_path': self._output_edit.text(),
                'output_template': self._output_template_edit.text(),
                'output_template_enabled': self._output_template_enabled_check.isChecked(),
                'timeout': self._timeout_edit.text(),
                'env_vars': list(self._custom_env_vars),
                'plugins': list(self._custom_plugins),
                'skip_existing_frames': self._skip_existing_check.isChecked(),
                'skip_compatible_mode': self._skip_compatible_check.isChecked(),
                'skip_renderer': self._renderer_combo.currentText() if self._skip_existing_check.isChecked() else None,
            }
            
            self._config_manager.save_preset(preset_name, preset_data)
            self._config_manager.save_config()
            
            self._preset_list.clear()
            for name in self._config_manager.get_presets().keys():
                QListWidgetItem(name, self._preset_list)
            
            dialog_default_preset_combo.clear()
            dialog_default_preset_combo.addItem("-- 不设置默认预设 --")
            dialog_default_preset_combo.addItems(list(self._config_manager.get_presets().keys()))
            current_default = self._config_manager.get_default_preset()
            if current_default:
                index = dialog_default_preset_combo.findText(current_default)
                if index >= 0:
                    dialog_default_preset_combo.setCurrentIndex(index)
            
            # 刷新主界面的默认预设下拉框
            self._refresh_default_preset_combo()
            
            update_preset_detail()
            
            self._log(f"已保存预设: {preset_name}", "SUCCESS")
        
        def create_preset():
            """创建新预设（弹出编辑对话框）"""
            edit_dialog = QDialog(dialog)
            edit_dialog.setWindowTitle("创建预设")
            edit_dialog.resize(680, 800)
            edit_dialog.setStyleSheet(dialog.styleSheet())
            
            edit_layout = QVBoxLayout(edit_dialog)
            
            # 预设名称
            name_layout = QHBoxLayout()
            name_layout.addWidget(QLabel("预设名称:"))
            edit_name_edit = QLineEdit()
            edit_name_edit.setPlaceholderText("输入预设名称...")
            name_layout.addWidget(edit_name_edit, 1)
            edit_layout.addLayout(name_layout)
            
            # Maya 版本
            maya_layout = QHBoxLayout()
            maya_layout.addWidget(QLabel("Maya 版本:"))
            edit_maya_combo = QComboBox()
            for i in range(self._maya_combo.count()):
                edit_maya_combo.addItem(self._maya_combo.itemText(i), self._maya_combo.itemData(i))
            maya_layout.addWidget(edit_maya_combo, 1)
            edit_layout.addLayout(maya_layout)
            
            # 渲染器
            renderer_layout = QHBoxLayout()
            renderer_layout.addWidget(QLabel("渲染器:"))
            edit_renderer_combo = QComboBox()
            for i in range(self._renderer_combo.count()):
                edit_renderer_combo.addItem(self._renderer_combo.itemText(i))
            renderer_layout.addWidget(edit_renderer_combo, 1)
            edit_layout.addLayout(renderer_layout)
            
            # 输出路径
            output_layout = QHBoxLayout()
            output_layout.addWidget(QLabel("输出路径:"))
            edit_output_edit = QLineEdit()
            edit_output_edit.setPlaceholderText("绝对路径，例如: D:/render_output")
            edit_output_edit.setToolTip("设置渲染输出的绝对路径。如果模板解析为绝对路径，此设置将被忽略。")
            output_layout.addWidget(edit_output_edit, 1)
            edit_layout.addLayout(output_layout)
            
            # 输出路径模板
            template_layout = QHBoxLayout()
            template_layout.addWidget(QLabel("输出路径模板:"))
            edit_template_edit = QLineEdit()
            edit_template_edit.setPlaceholderText("例如: {parent}/output")
            edit_template_edit.setToolTip("使用占位符动态生成输出路径。模板为绝对路径时忽略输出路径设置。")
            template_layout.addWidget(edit_template_edit, 1)
            edit_layout.addLayout(template_layout)
            
            template_hint = QLabel("可用: {dir}=场景目录  {parent}=上一级  {parent2}~{parent10}=多级父目录  {name}=文件名")
            template_hint.setStyleSheet("color: #a0a0a0; font-size: 11px;")
            edit_layout.addWidget(template_hint)
            
            # 项目路径（-proj）
            project_layout = QHBoxLayout()
            project_layout.addWidget(QLabel("项目路径(-proj):"))
            edit_project_edit = QLineEdit()
            edit_project_edit.setPlaceholderText("Maya项目文件夹路径，如 D:/projects/shot01")
            edit_project_edit.setToolTip("设置Maya项目路径，让渲染器使用该项目路径下的资源（贴图、缓存、引用文件等）。\n如果不设置，渲染器会使用场景文件所在目录作为项目路径。")
            project_layout.addWidget(edit_project_edit, 1)
            edit_layout.addLayout(project_layout)
            
            # 超时设置
            timeout_layout = QHBoxLayout()
            timeout_layout.setSpacing(15)
            
            # 单任务超时
            task_timeout_layout = QHBoxLayout()
            task_timeout_layout.setSpacing(3)
            task_timeout_label = QLabel("单任务超时(分钟):")
            task_timeout_label.setFixedWidth(100)
            task_timeout_layout.addWidget(task_timeout_label)
            edit_timeout_check = QCheckBox()
            edit_timeout_check.setChecked(True)
            task_timeout_layout.addWidget(edit_timeout_check)
            edit_timeout_edit = QLineEdit("1440")
            edit_timeout_edit.setFixedWidth(60)
            task_timeout_layout.addWidget(edit_timeout_edit)
            task_timeout_layout.addStretch()
            timeout_layout.addLayout(task_timeout_layout)
            
            # 跳过已存在帧
            edit_skip_check = QCheckBox("跳过已存在帧")
            edit_skip_check.setChecked(False)
            edit_skip_check.setToolTip("勾选后，渲染时会跳过已存在的输出文件")
            timeout_layout.addWidget(edit_skip_check)
            
            # 兼容模式
            edit_skip_compatible_check = QCheckBox("兼容模式")
            edit_skip_compatible_check.setChecked(False)
            edit_skip_compatible_check.setToolTip("勾选后使用 MEL 脚本方式跳过已存在帧")
            timeout_layout.addWidget(edit_skip_compatible_check)
            
            edit_skip_renderer_label = QLabel("跳帧渲染器:")
            timeout_layout.addWidget(edit_skip_renderer_label)
            edit_skip_renderer_combo = QComboBox()
            for i in range(self._renderer_combo.count()):
                edit_skip_renderer_combo.addItem(self._renderer_combo.itemText(i))
            edit_skip_renderer_combo.setCurrentText(edit_renderer_combo.currentText())
            edit_skip_renderer_combo.setEnabled(False)
            timeout_layout.addWidget(edit_skip_renderer_combo)
            
            def on_skip_check_toggled(checked):
                edit_skip_compatible_check.setEnabled(checked)
                if not checked:
                    edit_skip_compatible_check.setChecked(False)
                on_skip_compatible_check_toggled(edit_skip_compatible_check.isChecked() and checked)
            
            def on_skip_compatible_check_toggled(checked):
                edit_skip_renderer_combo.setEnabled(checked)
                if checked and edit_skip_renderer_combo.currentText() == "file_parser":
                    edit_skip_renderer_combo.setCurrentText(edit_renderer_combo.currentText())
            
            edit_skip_check.toggled.connect(on_skip_check_toggled)
            edit_skip_compatible_check.toggled.connect(on_skip_compatible_check_toggled)
            
            timeout_layout.addStretch()
            edit_layout.addLayout(timeout_layout)
            
            edit_timeout_check.toggled.connect(edit_timeout_edit.setEnabled)
            
            # 环境变量
            env_header_layout = QHBoxLayout()
            env_header_layout.addWidget(QLabel("环境变量:"))
            env_header_layout.addStretch()
            env_header_layout.addWidget(QLabel("环境变量预设:"))
            env_preset_combo = QComboBox()
            env_preset_combo.addItem("-- 选择环境变量预设 --")
            for env_preset_name in self._config_manager.get_env_presets().keys():
                env_preset_combo.addItem(env_preset_name)
            env_header_layout.addWidget(env_preset_combo)
            import_env_preset_btn = QPushButton("导入到文本框")
            env_header_layout.addWidget(import_env_preset_btn)
            edit_layout.addLayout(env_header_layout)
            
            edit_env_text = QTextEdit()
            edit_env_text.setPlaceholderText("每行一个环境变量，格式: 名称=值\n例如:\nMaya_ui_language=en_US\nPATH=M:\\Pipeline_Data\\Maya\\bin")
            edit_env_text.setMinimumHeight(150)
            self._add_env_autofill_rows(edit_layout, edit_dialog, edit_env_text, lambda: edit_maya_combo.currentText())
            edit_layout.addWidget(edit_env_text, 1)
            
            # 粘贴区域（与环境变量配置一致：支持 KEY=VALUE 和 set "KEY=VALUE"）
            env_paste_label = QLabel("粘贴区域（支持 KEY = VALUE / set \"KEY=VALUE\" 格式，每行一个变量）:")
            edit_layout.addWidget(env_paste_label)
            
            edit_env_paste_edit = QTextEdit()
            edit_env_paste_edit.setPlaceholderText("支持两种格式:\n1. KEY = VALUE\n   例如: MAYA_RENDER_DESC_PATH = M:\\Pipeline\\Maya\n\n2. set \"KEY=VALUE\" (批处理格式)\n   例如: set \"MAYA_RENDER_DESC_PATH=M:\\Pipeline\\Maya\"")
            edit_env_paste_edit.setMaximumHeight(80)
            edit_layout.addWidget(edit_env_paste_edit)
            
            env_paste_btn_layout = QHBoxLayout()
            import_paste_btn = QPushButton("从粘贴内容导入")
            export_paste_btn = QPushButton("导出到粘贴板")
            keep_set_prefix_check = QCheckBox("保留 set 前缀")
            keep_set_prefix_check.setChecked(self._config_manager.get('keep_set_prefix', True))
            use_set_quotes_check = QCheckBox("使用 set \"KEY=VALUE\" 格式")
            use_set_quotes_check.setChecked(self._config_manager.get('use_set_quotes', False))
            use_set_quotes_check.setToolTip("生成 set \"KEY=VALUE\" 格式，适合包含空格的路径")
            env_paste_btn_layout.addWidget(import_paste_btn)
            env_paste_btn_layout.addWidget(export_paste_btn)
            env_paste_btn_layout.addWidget(keep_set_prefix_check)
            env_paste_btn_layout.addWidget(use_set_quotes_check)
            env_paste_btn_layout.addStretch()
            edit_layout.addLayout(env_paste_btn_layout)
            
            def import_env_from_paste():
                """把粘贴区域的内容追加到环境变量文本框"""
                paste_text = edit_env_paste_edit.toPlainText().strip()
                if not paste_text:
                    return
                
                lines = [line.strip() for line in edit_env_text.toPlainText().split('\n') if line.strip()]
                imported = 0
                for line in paste_text.split('\n'):
                    line = line.strip()
                    if not line:
                        continue
                    
                    key = None
                    value = None
                    set_match = re.match(r'^\s*set\s*["\']([^="\']+)=(.*)["\']?\s*$', line, re.IGNORECASE)
                    if set_match:
                        key = set_match.group(1).strip()
                        value = set_match.group(2).strip().strip('"\'')
                    elif '=' in line:
                        name, val = line.split('=', 1)
                        key = name.strip().strip('"\'')
                        value = val.strip().strip('"\'')
                    
                    if key:
                        lines.append(f"{key}={value}")
                        imported += 1
                
                edit_env_text.setPlainText('\n'.join(lines))
                edit_env_paste_edit.clear()
                self._log(f"已导入 {imported} 个环境变量", "INFO")
            
            def export_env_to_paste():
                """把环境变量文本框的内容导出到粘贴区域"""
                keep_set = keep_set_prefix_check.isChecked()
                use_quotes = use_set_quotes_check.isChecked()
                export_lines = []
                for line in edit_env_text.toPlainText().split('\n'):
                    line = line.strip()
                    if not line or '=' not in line:
                        continue
                    name, value = line.split('=', 1)
                    name = name.strip()
                    value = value.strip()
                    if not name:
                        continue
                    if keep_set:
                        if use_quotes:
                            export_lines.append(f'set "{name}={value}"')
                        else:
                            export_lines.append(f'set {name}={value}')
                    else:
                        export_lines.append(f"{name} = {value}")
                edit_env_paste_edit.setPlainText('\n'.join(export_lines))
            
            import_paste_btn.clicked.connect(import_env_from_paste)
            export_paste_btn.clicked.connect(export_env_to_paste)
            
            def import_env_preset():
                """把环境变量预设里的变量追加到文本框（同名变量按行全部导入）"""
                env_preset_name = env_preset_combo.currentText()
                if env_preset_name == "-- 选择环境变量预设 --":
                    QMessageBox.warning(edit_dialog, "提示", "请先选择一个环境变量预设")
                    return
                
                env_vars = self._config_manager.get_env_presets().get(env_preset_name, {}).get('env_vars', [])
                if not env_vars:
                    QMessageBox.information(edit_dialog, "提示", "该环境变量预设中没有变量")
                    return
                
                lines = [line.strip() for line in edit_env_text.toPlainText().split('\n') if line.strip()]
                existing_lines = set(lines)
                
                added = 0
                for env_var in env_vars:
                    name = env_var.get('name', '').strip()
                    if not name:
                        continue
                    # 同名变量在预设里可能有多行（例如 MAYA_SCRIPT_PATH 的追加段），
                    # 只跳过完全相同的一行，不要按变量名去重，否则会少导入一部分
                    line = "{}={}".format(name, env_var.get('value', ''))
                    if line in existing_lines:
                        continue
                    lines.append(line)
                    existing_lines.add(line)
                    added += 1
                
                edit_env_text.setPlainText('\n'.join(lines))
                self._log(f"已导入环境变量预设 '{env_preset_name}' 的 {added} 个变量", "INFO")
            
            import_env_preset_btn.clicked.connect(import_env_preset)
            
            # 按钮
            btn_layout = QHBoxLayout()
            btn_layout.addStretch()
            ok_btn = QPushButton("OK")
            ok_btn.setStyleSheet("background-color: #0078d4; color: #ffffff;")
            cancel_btn = QPushButton("Cancel")
            btn_layout.addWidget(ok_btn)
            btn_layout.addWidget(cancel_btn)
            edit_layout.addLayout(btn_layout)
            
            def on_ok():
                preset_name = edit_name_edit.text().strip()
                if not preset_name:
                    QMessageBox.warning(edit_dialog, "错误", "请输入预设名称")
                    return
                
                if preset_name in self._config_manager.get_presets():
                    QMessageBox.warning(edit_dialog, "错误", f"预设名称 '{preset_name}' 已存在")
                    return
                
                # 解析环境变量
                env_vars = []
                env_text = edit_env_text.toPlainText().strip()
                if env_text:
                    for line in env_text.split('\n'):
                        line = line.strip()
                        if '=' in line:
                            name, value = line.split('=', 1)
                            env_vars.append({'name': name.strip(), 'value': value.strip()})
                
                preset_data = {
                    'maya_version': edit_maya_combo.currentText(),
                    'renderer': edit_renderer_combo.currentText(),
                    'output_path': edit_output_edit.text(),
                    'output_template': edit_template_edit.text(),
                    'output_template_enabled': bool(edit_template_edit.text().strip()),
                    'project_path': edit_project_edit.text(),
                    'timeout_enabled': edit_timeout_check.isChecked(),
                    'timeout': edit_timeout_edit.text(),
                    'env_vars': env_vars,
                    'plugins': [],
                    'include_default_layer': False,
                    'skip_existing_frames': edit_skip_check.isChecked(),
                    'skip_compatible_mode': edit_skip_compatible_check.isChecked(),
                    'skip_renderer': edit_skip_renderer_combo.currentText() if edit_skip_check.isChecked() else None,
                }
                
                self._config_manager.set('keep_set_prefix', keep_set_prefix_check.isChecked())
                self._config_manager.set('use_set_quotes', use_set_quotes_check.isChecked())
                self._config_manager.save_preset(preset_name, preset_data)
                self._config_manager.save_config()
                
                # 更新预设列表
                self._preset_list.clear()
                for name in self._config_manager.get_presets().keys():
                    QListWidgetItem(name, self._preset_list)
                
                dialog_default_preset_combo.clear()
                dialog_default_preset_combo.addItem("-- 不设置默认预设 --")
                dialog_default_preset_combo.addItems(list(self._config_manager.get_presets().keys()))
                current_default = self._config_manager.get_default_preset()
                if current_default:
                    index = dialog_default_preset_combo.findText(current_default)
                    if index >= 0:
                        dialog_default_preset_combo.setCurrentIndex(index)
                
                # 立即刷新主界面的快速预设下拉框和默认预设下拉框
                self._refresh_quick_preset_combo()
                self._refresh_default_preset_combo()
                
                update_preset_detail()
                self._log(f"已创建预设: {preset_name}", "SUCCESS")
                edit_dialog.accept()
            
            ok_btn.clicked.connect(on_ok)
            cancel_btn.clicked.connect(edit_dialog.reject)
            
            edit_dialog.exec_()
        
        def edit_preset():
            """编辑选中的预设（弹出编辑对话框）"""
            current_item = self._preset_list.currentItem()
            if not current_item:
                QMessageBox.warning(self, "错误", "请选择要编辑的预设")
                return
            
            preset_name = current_item.text()
            preset_data = self._config_manager.get_preset(preset_name)
            if not preset_data:
                QMessageBox.warning(self, "错误", "预设数据无效")
                return
            
            edit_dialog = QDialog(dialog)
            edit_dialog.setWindowTitle("编辑预设")
            edit_dialog.resize(680, 800)
            edit_dialog.setStyleSheet(dialog.styleSheet())
            
            edit_layout = QVBoxLayout(edit_dialog)
            
            # 预设名称
            name_layout = QHBoxLayout()
            name_layout.addWidget(QLabel("预设名称:"))
            edit_name_edit = QLineEdit()
            edit_name_edit.setText(preset_name)
            name_layout.addWidget(edit_name_edit, 1)
            edit_layout.addLayout(name_layout)
            
            # Maya 版本
            maya_layout = QHBoxLayout()
            maya_layout.addWidget(QLabel("Maya 版本:"))
            edit_maya_combo = QComboBox()
            for i in range(self._maya_combo.count()):
                edit_maya_combo.addItem(self._maya_combo.itemText(i), self._maya_combo.itemData(i))
            
            preset_maya = preset_data.get('maya_version', '')
            if preset_maya:
                index = edit_maya_combo.findText(preset_maya)
                if index >= 0:
                    edit_maya_combo.setCurrentIndex(index)
            maya_layout.addWidget(edit_maya_combo, 1)
            edit_layout.addLayout(maya_layout)
            
            # 渲染器
            renderer_layout = QHBoxLayout()
            renderer_layout.addWidget(QLabel("渲染器:"))
            edit_renderer_combo = QComboBox()
            for i in range(self._renderer_combo.count()):
                edit_renderer_combo.addItem(self._renderer_combo.itemText(i))
            
            preset_renderer = preset_data.get('renderer', '')
            if preset_renderer:
                index = edit_renderer_combo.findText(preset_renderer)
                if index >= 0:
                    edit_renderer_combo.setCurrentIndex(index)
            renderer_layout.addWidget(edit_renderer_combo, 1)
            edit_layout.addLayout(renderer_layout)
            
            # 输出路径
            output_layout = QHBoxLayout()
            output_layout.addWidget(QLabel("输出路径:"))
            edit_output_edit = QLineEdit()
            edit_output_edit.setText(preset_data.get('output_path', ''))
            edit_output_edit.setPlaceholderText("绝对路径，例如: D:/render_output")
            edit_output_edit.setToolTip("设置渲染输出的绝对路径。如果模板解析为绝对路径，此设置将被忽略。")
            output_layout.addWidget(edit_output_edit, 1)
            edit_layout.addLayout(output_layout)
            
            # 输出路径模板
            template_layout = QHBoxLayout()
            template_layout.addWidget(QLabel("输出路径模板:"))
            edit_template_edit = QLineEdit()
            edit_template_edit.setText(preset_data.get('output_template', ''))
            edit_template_edit.setPlaceholderText("例如: {parent}/output")
            edit_template_edit.setToolTip("使用占位符动态生成输出路径。模板为绝对路径时忽略输出路径设置。")
            template_layout.addWidget(edit_template_edit, 1)
            edit_layout.addLayout(template_layout)
            
            template_hint = QLabel("可用: {dir}=场景目录  {parent}=上一级  {parent2}~{parent10}=多级父目录  {name}=文件名")
            template_hint.setStyleSheet("color: #a0a0a0; font-size: 11px;")
            edit_layout.addWidget(template_hint)
            
            # 项目路径（-proj）
            project_layout = QHBoxLayout()
            project_layout.addWidget(QLabel("项目路径(-proj):"))
            edit_project_edit = QLineEdit()
            edit_project_edit.setText(preset_data.get('project_path', ''))
            edit_project_edit.setPlaceholderText("Maya项目文件夹路径，如 D:/projects/shot01")
            edit_project_edit.setToolTip("设置Maya项目路径，让渲染器使用该项目路径下的资源（贴图、缓存、引用文件等）。\n如果不设置，渲染器会使用场景文件所在目录作为项目路径。")
            project_layout.addWidget(edit_project_edit, 1)
            edit_layout.addLayout(project_layout)
            
            # 超时设置
            timeout_layout = QHBoxLayout()
            timeout_layout.setSpacing(15)
            
            # 单任务超时
            task_timeout_layout = QHBoxLayout()
            task_timeout_layout.setSpacing(3)
            task_timeout_label = QLabel("单任务超时(分钟):")
            task_timeout_label.setFixedWidth(100)
            task_timeout_layout.addWidget(task_timeout_label)
            edit_timeout_check = QCheckBox()
            edit_timeout_check.setChecked(preset_data.get('timeout_enabled', True))
            task_timeout_layout.addWidget(edit_timeout_check)
            edit_timeout_edit = QLineEdit(preset_data.get('timeout', '1440'))
            edit_timeout_edit.setFixedWidth(60)
            edit_timeout_edit.setEnabled(preset_data.get('timeout_enabled', True))
            task_timeout_layout.addWidget(edit_timeout_edit)
            task_timeout_layout.addStretch()
            timeout_layout.addLayout(task_timeout_layout)
            
            # 跳过已存在帧
            edit_skip_check = QCheckBox("跳过已存在帧")
            edit_skip_check.setChecked(preset_data.get('skip_existing_frames', False))
            edit_skip_check.setToolTip("勾选后，渲染时会跳过已存在的输出文件")
            timeout_layout.addWidget(edit_skip_check)
            
            # 兼容模式
            edit_skip_compatible_check = QCheckBox("兼容模式")
            edit_skip_compatible_check.setChecked(preset_data.get('skip_compatible_mode', False))
            edit_skip_compatible_check.setToolTip("勾选后使用 MEL 脚本方式跳过已存在帧")
            timeout_layout.addWidget(edit_skip_compatible_check)
            
            edit_skip_renderer_label = QLabel("跳帧渲染器:")
            timeout_layout.addWidget(edit_skip_renderer_label)
            edit_skip_renderer_combo = QComboBox()
            for i in range(self._renderer_combo.count()):
                edit_skip_renderer_combo.addItem(self._renderer_combo.itemText(i))
            saved_skip_renderer = preset_data.get('skip_renderer', None)
            if saved_skip_renderer:
                idx = edit_skip_renderer_combo.findText(saved_skip_renderer)
                if idx >= 0:
                    edit_skip_renderer_combo.setCurrentIndex(idx)
            else:
                edit_skip_renderer_combo.setCurrentText(edit_renderer_combo.currentText())
            edit_skip_renderer_combo.setEnabled(preset_data.get('skip_compatible_mode', False))
            timeout_layout.addWidget(edit_skip_renderer_combo)
            
            def on_skip_check_toggled(checked):
                edit_skip_compatible_check.setEnabled(checked)
                if not checked:
                    edit_skip_compatible_check.setChecked(False)
                on_skip_compatible_check_toggled(edit_skip_compatible_check.isChecked() and checked)
            
            def on_skip_compatible_check_toggled(checked):
                edit_skip_renderer_combo.setEnabled(checked)
                if checked and edit_skip_renderer_combo.currentText() == "file_parser":
                    edit_skip_renderer_combo.setCurrentText(edit_renderer_combo.currentText())
            
            edit_skip_check.toggled.connect(on_skip_check_toggled)
            edit_skip_compatible_check.toggled.connect(on_skip_compatible_check_toggled)
            
            timeout_layout.addStretch()
            edit_layout.addLayout(timeout_layout)
            
            edit_timeout_check.toggled.connect(edit_timeout_edit.setEnabled)
            
            # 环境变量
            env_header_layout = QHBoxLayout()
            env_header_layout.addWidget(QLabel("环境变量:"))
            env_header_layout.addStretch()
            env_header_layout.addWidget(QLabel("环境变量预设:"))
            env_preset_combo = QComboBox()
            env_preset_combo.addItem("-- 选择环境变量预设 --")
            for env_preset_name in self._config_manager.get_env_presets().keys():
                env_preset_combo.addItem(env_preset_name)
            env_header_layout.addWidget(env_preset_combo)
            import_env_preset_btn = QPushButton("导入到文本框")
            env_header_layout.addWidget(import_env_preset_btn)
            edit_layout.addLayout(env_header_layout)
            
            edit_env_text = QTextEdit()
            
            env_text_lines = []
            for env_var in preset_data.get('env_vars', []):
                env_text_lines.append(f"{env_var.get('name', '')}={env_var.get('value', '')}")
            edit_env_text.setPlainText('\n'.join(env_text_lines))
            
            edit_env_text.setPlaceholderText("每行一个环境变量，格式: 名称=值\n例如:\nMaya_ui_language=en_US\nPATH=M:\\Pipeline_Data\\Maya\\bin")
            edit_env_text.setMinimumHeight(150)
            self._add_env_autofill_rows(edit_layout, edit_dialog, edit_env_text, lambda: edit_maya_combo.currentText())
            edit_layout.addWidget(edit_env_text, 1)
            
            # 粘贴区域（与环境变量配置一致：支持 KEY=VALUE 和 set "KEY=VALUE"）
            env_paste_label = QLabel("粘贴区域（支持 KEY = VALUE / set \"KEY=VALUE\" 格式，每行一个变量）:")
            edit_layout.addWidget(env_paste_label)
            
            edit_env_paste_edit = QTextEdit()
            edit_env_paste_edit.setPlaceholderText("支持两种格式:\n1. KEY = VALUE\n   例如: MAYA_RENDER_DESC_PATH = M:\\Pipeline\\Maya\n\n2. set \"KEY=VALUE\" (批处理格式)\n   例如: set \"MAYA_RENDER_DESC_PATH=M:\\Pipeline\\Maya\"")
            edit_env_paste_edit.setMaximumHeight(80)
            edit_layout.addWidget(edit_env_paste_edit)
            
            env_paste_btn_layout = QHBoxLayout()
            import_paste_btn = QPushButton("从粘贴内容导入")
            export_paste_btn = QPushButton("导出到粘贴板")
            keep_set_prefix_check = QCheckBox("保留 set 前缀")
            keep_set_prefix_check.setChecked(self._config_manager.get('keep_set_prefix', True))
            use_set_quotes_check = QCheckBox("使用 set \"KEY=VALUE\" 格式")
            use_set_quotes_check.setChecked(self._config_manager.get('use_set_quotes', False))
            use_set_quotes_check.setToolTip("生成 set \"KEY=VALUE\" 格式，适合包含空格的路径")
            env_paste_btn_layout.addWidget(import_paste_btn)
            env_paste_btn_layout.addWidget(export_paste_btn)
            env_paste_btn_layout.addWidget(keep_set_prefix_check)
            env_paste_btn_layout.addWidget(use_set_quotes_check)
            env_paste_btn_layout.addStretch()
            edit_layout.addLayout(env_paste_btn_layout)
            
            def import_env_from_paste():
                """把粘贴区域的内容追加到环境变量文本框"""
                paste_text = edit_env_paste_edit.toPlainText().strip()
                if not paste_text:
                    return
                
                lines = [line.strip() for line in edit_env_text.toPlainText().split('\n') if line.strip()]
                imported = 0
                for line in paste_text.split('\n'):
                    line = line.strip()
                    if not line:
                        continue
                    
                    key = None
                    value = None
                    set_match = re.match(r'^\s*set\s*["\']([^="\']+)=(.*)["\']?\s*$', line, re.IGNORECASE)
                    if set_match:
                        key = set_match.group(1).strip()
                        value = set_match.group(2).strip().strip('"\'')
                    elif '=' in line:
                        name, val = line.split('=', 1)
                        key = name.strip().strip('"\'')
                        value = val.strip().strip('"\'')
                    
                    if key:
                        lines.append(f"{key}={value}")
                        imported += 1
                
                edit_env_text.setPlainText('\n'.join(lines))
                edit_env_paste_edit.clear()
                self._log(f"已导入 {imported} 个环境变量", "INFO")
            
            def export_env_to_paste():
                """把环境变量文本框的内容导出到粘贴区域"""
                keep_set = keep_set_prefix_check.isChecked()
                use_quotes = use_set_quotes_check.isChecked()
                export_lines = []
                for line in edit_env_text.toPlainText().split('\n'):
                    line = line.strip()
                    if not line or '=' not in line:
                        continue
                    name, value = line.split('=', 1)
                    name = name.strip()
                    value = value.strip()
                    if not name:
                        continue
                    if keep_set:
                        if use_quotes:
                            export_lines.append(f'set "{name}={value}"')
                        else:
                            export_lines.append(f'set {name}={value}')
                    else:
                        export_lines.append(f"{name} = {value}")
                edit_env_paste_edit.setPlainText('\n'.join(export_lines))
            
            import_paste_btn.clicked.connect(import_env_from_paste)
            export_paste_btn.clicked.connect(export_env_to_paste)
            
            def import_env_preset():
                """把环境变量预设里的变量追加到文本框（同名变量按行全部导入）"""
                env_preset_name = env_preset_combo.currentText()
                if env_preset_name == "-- 选择环境变量预设 --":
                    QMessageBox.warning(edit_dialog, "提示", "请先选择一个环境变量预设")
                    return
                
                env_vars = self._config_manager.get_env_presets().get(env_preset_name, {}).get('env_vars', [])
                if not env_vars:
                    QMessageBox.information(edit_dialog, "提示", "该环境变量预设中没有变量")
                    return
                
                lines = [line.strip() for line in edit_env_text.toPlainText().split('\n') if line.strip()]
                existing_lines = set(lines)
                
                added = 0
                for env_var in env_vars:
                    name = env_var.get('name', '').strip()
                    if not name:
                        continue
                    # 同名变量在预设里可能有多行（例如 MAYA_SCRIPT_PATH 的追加段），
                    # 只跳过完全相同的一行，不要按变量名去重，否则会少导入一部分
                    line = "{}={}".format(name, env_var.get('value', ''))
                    if line in existing_lines:
                        continue
                    lines.append(line)
                    existing_lines.add(line)
                    added += 1
                
                edit_env_text.setPlainText('\n'.join(lines))
                self._log(f"已导入环境变量预设 '{env_preset_name}' 的 {added} 个变量", "INFO")
            
            import_env_preset_btn.clicked.connect(import_env_preset)
            
            # 按钮
            btn_layout = QHBoxLayout()
            btn_layout.addStretch()
            ok_btn = QPushButton("OK")
            ok_btn.setStyleSheet("background-color: #0078d4; color: #ffffff;")
            cancel_btn = QPushButton("Cancel")
            btn_layout.addWidget(ok_btn)
            btn_layout.addWidget(cancel_btn)
            edit_layout.addLayout(btn_layout)
            
            def on_ok():
                new_preset_name = edit_name_edit.text().strip()
                if not new_preset_name:
                    QMessageBox.warning(edit_dialog, "错误", "请输入预设名称")
                    return
                
                if new_preset_name != preset_name and new_preset_name in self._config_manager.get_presets():
                    QMessageBox.warning(edit_dialog, "错误", f"预设名称 '{new_preset_name}' 已存在")
                    return
                
                # 解析环境变量
                env_vars = []
                env_text = edit_env_text.toPlainText().strip()
                if env_text:
                    for line in env_text.split('\n'):
                        line = line.strip()
                        if '=' in line:
                            name, value = line.split('=', 1)
                            env_vars.append({'name': name.strip(), 'value': value.strip()})
                
                preset_data = {
                    'maya_version': edit_maya_combo.currentText(),
                    'renderer': edit_renderer_combo.currentText(),
                    'output_path': edit_output_edit.text(),
                    'output_template': edit_template_edit.text(),
                    'output_template_enabled': bool(edit_template_edit.text().strip()),
                    'project_path': edit_project_edit.text(),
                    'timeout_enabled': edit_timeout_check.isChecked(),
                    'timeout': edit_timeout_edit.text(),
                    'env_vars': env_vars,
                    'plugins': [],
                    'include_default_layer': False,
                    'skip_existing_frames': edit_skip_check.isChecked(),
                    'skip_compatible_mode': edit_skip_compatible_check.isChecked(),
                    'skip_renderer': edit_skip_renderer_combo.currentText() if edit_skip_check.isChecked() else None,
                }
                
                self._config_manager.set('keep_set_prefix', keep_set_prefix_check.isChecked())
                self._config_manager.set('use_set_quotes', use_set_quotes_check.isChecked())
                if new_preset_name != preset_name:
                    self._config_manager.delete_preset(preset_name)
                
                self._config_manager.save_preset(new_preset_name, preset_data)
                self._config_manager.save_config()
                
                # 更新所有应用该预设的文件的设置
                self._update_files_with_preset(preset_name, new_preset_name, preset_data)
                
                # 更新预设列表
                self._preset_list.clear()
                for name in self._config_manager.get_presets().keys():
                    QListWidgetItem(name, self._preset_list)
                
                dialog_default_preset_combo.clear()
                dialog_default_preset_combo.addItem("-- 不设置默认预设 --")
                dialog_default_preset_combo.addItems(list(self._config_manager.get_presets().keys()))
                current_default = self._config_manager.get_default_preset()
                if current_default:
                    index = dialog_default_preset_combo.findText(current_default)
                    if index >= 0:
                        dialog_default_preset_combo.setCurrentIndex(index)
                
                # 立即刷新主界面的快速预设下拉框和默认预设下拉框
                self._refresh_quick_preset_combo()
                self._refresh_default_preset_combo()
                
                update_preset_detail()
                edit_dialog.accept()
            
            ok_btn.clicked.connect(on_ok)
            cancel_btn.clicked.connect(edit_dialog.reject)
            
            edit_dialog.exec_()
        
        def delete_preset():
            current_item = self._preset_list.currentItem()
            if not current_item:
                QMessageBox.warning(self, "错误", "请选择要删除的预设")
                return
            
            preset_name = current_item.text()
            reply = QMessageBox.question(self, "确认", f"确定要删除预设 '{preset_name}' 吗？")
            if reply == QMessageBox.Yes:
                self._config_manager.delete_preset(preset_name)
                self._config_manager.save_config()
                
                self._preset_list.takeItem(self._preset_list.row(current_item))
                self._preset_detail.setPlainText("请选择一个预设查看详细信息")
                
                # 立即刷新主界面的快速预设下拉框
                self._refresh_quick_preset_combo()
                self._refresh_default_preset_combo()
        
        def create_preset_from_file():
            """从选中的文件创建预设"""
            current_item = self._file_preset_list.currentItem()
            if not current_item:
                QMessageBox.warning(self, "错误", "请在「文件预设」标签页中选择一个文件")
                return
            
            task_id = current_item.text()
            if task_id not in self._file_info:
                QMessageBox.warning(self, "错误", "文件信息无效")
                return
            
            file_info = self._file_info[task_id]
            
            # 弹出预设名称输入对话框
            name_dialog = QDialog(dialog)
            name_dialog.setWindowTitle("从文件创建预设")
            name_dialog.resize(400, 150)
            name_dialog.setStyleSheet(dialog.styleSheet())
            
            name_layout = QVBoxLayout(name_dialog)
            name_layout.addWidget(QLabel(f"从文件 '{task_id}' 创建预设\n\n请输入预设名称:"))
            name_edit = QLineEdit()
            name_edit.setPlaceholderText("输入预设名称...")
            name_layout.addWidget(name_edit)
            
            btn_layout = QHBoxLayout()
            btn_layout.addStretch()
            ok_btn = QPushButton("确定")
            ok_btn.setStyleSheet("background-color: #0078d4; color: #ffffff;")
            cancel_btn = QPushButton("取消")
            btn_layout.addWidget(ok_btn)
            btn_layout.addWidget(cancel_btn)
            name_layout.addLayout(btn_layout)
            
            def on_name_ok():
                preset_name = name_edit.text().strip()
                if not preset_name:
                    QMessageBox.warning(name_dialog, "错误", "请输入预设名称")
                    return
                
                if preset_name in self._config_manager.get_presets():
                    QMessageBox.warning(name_dialog, "错误", f"预设名称 '{preset_name}' 已存在")
                    return
                
                # 从文件信息中提取配置
                file_preset_data = {
                    'maya_version': self._maya_combo.currentText(),
                    'renderer': file_info.get('renderer', self._renderer_combo.currentText()),
                    'output_path': file_info.get('custom_output_path', self._output_edit.text()),
                    'output_template': self._output_template_edit.text(),
                    'output_template_enabled': self._output_template_enabled_check.isChecked(),
                    'project_path': file_info.get('project_path', ''),
                    'timeout_enabled': self._timeout_check.isChecked(),
                    'timeout': self._timeout_edit.text(),
                    'env_vars': list(self._custom_env_vars),
                    'plugins': list(self._custom_plugins),
                    'skip_existing_frames': self._skip_existing_check.isChecked(),
                    'skip_renderer': self._renderer_combo.currentText() if self._skip_existing_check.isChecked() else None,
                }
                
                self._config_manager.save_preset(preset_name, file_preset_data)
                self._config_manager.save_config()
                
                # 更新预设列表
                self._preset_list.clear()
                for name in self._config_manager.get_presets().keys():
                    QListWidgetItem(name, self._preset_list)
                
                dialog_default_preset_combo.clear()
                dialog_default_preset_combo.addItem("-- 不设置默认预设 --")
                dialog_default_preset_combo.addItems(list(self._config_manager.get_presets().keys()))
                current_default = self._config_manager.get_default_preset()
                if current_default:
                    index = dialog_default_preset_combo.findText(current_default)
                    if index >= 0:
                        dialog_default_preset_combo.setCurrentIndex(index)
                
                # 立即刷新主界面的快速预设下拉框和默认预设下拉框
                self._refresh_quick_preset_combo()
                self._refresh_default_preset_combo()
                
                update_preset_detail()
                self._log(f"已从文件 '{task_id}' 创建预设: {preset_name}", "SUCCESS")
                name_dialog.accept()
            
            ok_btn.clicked.connect(on_name_ok)
            cancel_btn.clicked.connect(name_dialog.reject)
            
            name_dialog.exec_()
        
        def export_preset():
            """导出选中的预设为JSON文件"""
            current_item = self._preset_list.currentItem()
            if not current_item:
                QMessageBox.warning(self, "错误", "请选择要导出的预设")
                return
            
            preset_name = current_item.text()
            preset_data = self._config_manager.get_preset(preset_name)
            if not preset_data:
                QMessageBox.warning(self, "错误", "预设数据无效")
                return
            
            # 默认导出到 config 文件夹
            config_dir = os.path.dirname(self._config_manager.config_path)
            file_path, _ = QFileDialog.getSaveFileName(
                self,
                "导出预设",
                os.path.join(config_dir, f"{preset_name}.json"),
                "JSON Files (*.json)"
            )
            
            if file_path:
                try:
                    with open(file_path, 'w', encoding='utf-8') as f:
                        json.dump({
                            'preset_name': preset_name,
                            'preset_data': preset_data
                        }, f, indent=4, ensure_ascii=False)
                    QMessageBox.information(self, "成功", f"预设已导出到:\n{file_path}")
                except Exception as e:
                    self._log(f"导出预设失败: {e}", "ERROR")
                    QMessageBox.critical(self, "错误", f"导出预设失败:\n{e}")
        
        def import_preset():
            """从JSON文件导入预设"""
            file_path, _ = QFileDialog.getOpenFileName(
                self,
                "导入预设",
                "",
                "JSON Files (*.json)"
            )
            
            if not file_path:
                return
            
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    import_data = json.load(f)
                
                preset_name = import_data.get('preset_name', '')
                preset_data = import_data.get('preset_data', {})
                
                if not preset_name or not preset_data:
                    QMessageBox.warning(self, "错误", "预设文件格式无效")
                    return
                
                # 检查是否已存在同名预设
                presets = self._config_manager.get_presets()
                if preset_name in presets:
                    reply = QMessageBox.question(
                        self,
                        "确认",
                        f"预设 '{preset_name}' 已存在，是否覆盖？"
                    )
                    if reply != QMessageBox.Yes:
                        return
                
                self._config_manager.save_preset(preset_name, preset_data)
                self._config_manager.save_config()
                
                self._preset_list.clear()
                for name in self._config_manager.get_presets().keys():
                    QListWidgetItem(name, self._preset_list)
                
                # 更新对话框默认预设下拉列表
                dialog_default_preset_combo.clear()
                dialog_default_preset_combo.addItem("-- 不设置默认预设 --")
                dialog_default_preset_combo.addItems(list(self._config_manager.get_presets().keys()))
                current_default = self._config_manager.get_default_preset()
                if current_default:
                    index = dialog_default_preset_combo.findText(current_default)
                    if index >= 0:
                        dialog_default_preset_combo.setCurrentIndex(index)
                
                # 刷新主界面的默认预设下拉框
                self._refresh_default_preset_combo()
                
                update_preset_detail()
                
            except Exception as e:
                self._log(f"导入预设失败: {e}", "ERROR")
                QMessageBox.critical(self, "错误", f"导入预设失败:\n{e}")
        
        def apply_preset():
            """应用选中的预设到当前设置"""
            current_item = self._preset_list.currentItem()
            if not current_item:
                QMessageBox.warning(self, "错误", "请选择要应用的预设")
                return
            
            preset_name = current_item.text()
            preset_data = self._config_manager.get_preset(preset_name)
            if not preset_data:
                QMessageBox.warning(self, "错误", "预设数据无效")
                return
            
            # 应用 Maya 版本
            if 'maya_version' in preset_data:
                index = self._maya_combo.findText(preset_data['maya_version'])
                if index >= 0:
                    self._maya_combo.setCurrentIndex(index)
            
            # 应用渲染器
            if 'renderer' in preset_data:
                index = self._renderer_combo.findText(preset_data['renderer'])
                if index >= 0:
                    self._renderer_combo.setCurrentIndex(index)
            
            # 应用输出路径
            if 'output_path' in preset_data:
                self._output_edit.setText(preset_data['output_path'])
            
            # 应用输出路径模板
            if 'output_template' in preset_data:
                self._output_template_edit.setText(preset_data['output_template'])
            
            # 应用输出路径模板启用状态
            if 'output_template_enabled' in preset_data:
                self._output_template_enabled_check.setChecked(preset_data['output_template_enabled'])
            
            # 应用超时时间
            if 'timeout_enabled' in preset_data:
                self._timeout_check.setChecked(preset_data['timeout_enabled'])
                self._timeout_edit.setEnabled(preset_data['timeout_enabled'])
            if 'timeout' in preset_data:
                self._timeout_edit.setText(str(preset_data['timeout']))
            
            # 应用关机电脑
            if 'shutdown_timeout_enabled' in preset_data:
                self._shutdown_timeout_check.setChecked(preset_data['shutdown_timeout_enabled'])
            if 'shutdown_timeout' in preset_data:
                self._shutdown_timeout_edit.setText(str(preset_data['shutdown_timeout']))
            
            # 应用跳过已存在帧
            if 'skip_existing_frames' in preset_data:
                self._skip_existing_check.setChecked(preset_data['skip_existing_frames'])
            
            # 应用跳过已存在帧兼容模式
            if 'skip_compatible_mode' in preset_data:
                self._skip_compatible_check.setChecked(preset_data['skip_compatible_mode'])
            
            # 应用环境变量
            if 'env_vars' in preset_data:
                self._custom_env_vars = list(preset_data['env_vars'])
            
            # 应用插件
            if 'plugins' in preset_data:
                self._custom_plugins = list(preset_data['plugins'])
            
            self._log(f"已应用预设: {preset_name}", "SUCCESS")
            QMessageBox.information(self, "成功", f"预设 '{preset_name}' 已应用到当前设置")
        
        create_preset_btn.clicked.connect(create_preset)
        edit_preset_btn.clicked.connect(edit_preset)
        save_preset_btn.clicked.connect(save_preset)
        delete_preset_btn.clicked.connect(delete_preset)
        create_from_file_btn.clicked.connect(create_preset_from_file)
        export_preset_btn.clicked.connect(export_preset)
        import_preset_btn.clicked.connect(import_preset)
        save_default_btn.clicked.connect(save_default_preset)
        apply_preset_btn.clicked.connect(apply_preset)
        self._preset_list.currentItemChanged.connect(lambda: update_preset_detail())
        close_btn.clicked.connect(dialog.accept)
        
        # 初始化显示
        if self._preset_list.count() > 0:
            self._preset_list.setCurrentRow(0)
            update_preset_detail()
        else:
            self._preset_detail.setPlainText("暂无预设，请先创建预设")
        
        dialog.exec_()
        
        # 刷新主界面的预设下拉框
        self._refresh_quick_preset_combo()
        self._refresh_default_preset_combo()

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

    def _apply_dual_renderer_env(self, env: dict, prefer_renderer: str = "",
                                 append_system_path: bool = True):
        """两套渲染器同时加载：把两套的 Maya 基础变量都补齐并合并。

        Redshift 只存 REDSHIFT_*，Arnold 只存 ARNOLD_PLUGIN_PATH / MTOA_*，
        这里从它们反推 PATH / MAYA_PLUG_IN_PATH 等基础变量。共用变量如果被后填的
        一套覆盖过（例如 MAYA_PLUG_IN_PATH 只剩 Redshift），也能把另一套补回来。
        当前渲染器的路径排在前面；最后保留系统 PATH。
        """
        prefer_arnold = str(prefer_renderer).lower() == "arnold"
        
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
        
        # 自定义 PATH 只追加系统 PATH，不覆盖，否则 Maya 里的工具找不到系统 DLL。
        # 这里必须用清理过的系统 PATH：打包后 os.environ 里带着 _MEI 解包目录，
        # 直接追加会把临时目录又塞回给 Maya，Maya 从里面加载 DLL 后关闭工具时
        # PyInstaller 就删不掉该目录。
        if append_system_path and env.get("PATH"):
            system_path = clean_child_env({"PATH": os.environ.get("PATH", "")}).get("PATH", "")
            if system_path and system_path.lower() not in env["PATH"].lower():
                env["PATH"] = env["PATH"].rstrip(";") + ";" + system_path

    def _on_launch_maya(self):
        """按当前配置启动 Maya（GUI）。

        Maya 版本取「渲染设置」里选中的那个（与渲染用同一版本），
        并注入「环境变量配置」中的自定义变量。启动前清掉 PyQt5 注入的
        Qt 变量，否则 Maya 自带的 Qt 可能与本程序的 Qt 冲突导致异常。
        """
        import subprocess

        render_exe = self._maya_combo.currentData()
        if not render_exe:
            QMessageBox.warning(self, "提示", "请先在「渲染设置」中选择 Maya 版本")
            return

        maya_exe = os.path.join(os.path.dirname(render_exe), "maya.exe")
        if not os.path.exists(maya_exe):
            QMessageBox.warning(self, "提示", "未找到 maya.exe：\n{}".format(maya_exe))
            return

        env = clean_child_env(os.environ.copy())
        for key in (
            "QT_QPA_PLATFORM", "QT_QPA_PLATFORM_PLUGIN_PATH", "QT_PLUGIN_PATH",
            "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_ENABLE_HIGHDPI_SCALING",
            "QT_FONT_DPI", "QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS",
            "QT_QUICK_BACKEND", "QT_OPENGL", "QT_XCB_GL_INTEGRATION",
            "QML2_IMPORT_PATH", "QML_IMPORT_PATH",
        ):
            env.pop(key, None)

        # 展开 %VAR% 引用后再注入。
        # 配置里普遍是 CMD 风格写法（MAYA_PLUG_IN_PATH=%REDSHIFT_PLUG_IN_PATH%），
        # 渲染时这些是写进 .bat 交给 CMD 展开的；这里直接塞进进程环境，
        # 必须自己展开，否则 Maya 拿到的是字面量 "%REDSHIFT_PLUG_IN_PATH%"。
        import re

        def expand(text):
            pattern = re.compile(r'%([^%]+)%')

            def lookup(var_name):
                if var_name in env:
                    return str(env[var_name])
                upper = var_name.upper()
                for key in env:
                    if key.upper() == upper:
                        return str(env[key])
                return None

            for _ in range(10):            # 逐层解析，限 10 层防循环引用
                def replace(match):
                    value = lookup(match.group(1))
                    return value if value is not None else match.group(0)

                replaced = pattern.sub(replace, text)
                if replaced == text:
                    break
                text = replaced
            return text

        applied = []
        for item in self._custom_env_vars or []:
            name = (item.get('name') or '').strip()
            if not name:
                continue
            # 按配置顺序注入并立即展开，后面的变量才能引用前面的
            env[name] = expand(str(item.get('value', '')))
            applied.append(name)
        
        # 两套渲染器同时加载时推导 Maya 基础变量，并保留系统 PATH
        # 当前选中的渲染器优先，避免另一套的 DLL 覆盖它
        _renderer_text = self._renderer_combo.currentText() if hasattr(self, '_renderer_combo') else ""
        _prefer_renderer = ""
        if "arnold" in _renderer_text.lower():
            _prefer_renderer = "arnold"
        elif "redshift" in _renderer_text.lower():
            _prefer_renderer = "redshift"
        self._apply_dual_renderer_env(env, _prefer_renderer)

        # 注入插件路径 —— 与渲染脚本同一套规则。不加这个的话，Maya 找不到
        # 装在非默认目录的渲染器插件（比如 Redshift），启动后等于裸 Maya。
        plugin_paths = []
        module_paths = []
        for plugin in self._custom_plugins or []:
            lower = str(plugin).lower()
            if lower.endswith('.mod'):
                mod_dir = os.path.dirname(plugin).replace('\\', '/')
                if mod_dir and mod_dir not in module_paths:
                    module_paths.append(mod_dir)
            elif lower.endswith('.mll') or os.path.isfile(plugin):
                plugin_dir = os.path.dirname(plugin).replace('\\', '/')
                if plugin_dir and plugin_dir not in plugin_paths:
                    plugin_paths.append(plugin_dir)
            else:
                plugin_paths.append(plugin)

        if plugin_paths:
            existing = env.get("MAYA_PLUG_IN_PATH", "")
            env["MAYA_PLUG_IN_PATH"] = ";".join(
                plugin_paths + ([existing] if existing else [])
            )
        if module_paths:
            existing = env.get("MAYA_MODULE_PATH", "")
            env["MAYA_MODULE_PATH"] = ";".join(
                module_paths + ([existing] if existing else [])
            )

        try:
            # 先经 cmd start 转一层再启动：直接 Popen 会让 Maya 继承本进程的句柄，
            # Maya 运行期间会一直占住打包解包的临时目录（_MEIxxxx），关闭工具时
            # PyInstaller 删不掉它，就会弹 “Failed to remove temporary directory”。
            # cmd 启动完立刻退出，句柄不会长期留在 Maya 那边。
            subprocess.Popen(
                ["cmd", "/c", "start", "", maya_exe],
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self._log("已启动 Maya: {}（注入 {} 个环境变量，{} 个插件路径）".format(
                maya_exe, len(applied), len(plugin_paths)), "SUCCESS")
        except Exception as e:
            self._log("启动 Maya 失败: {}".format(str(e)), "ERROR")
            QMessageBox.warning(self, "错误", "启动 Maya 失败:\n{}".format(str(e)))

    def _on_open_manual(self, anchor=None):
        """打开使用说明（系统浏览器，支持悬浮导航等现代CSS特性）"""
        import subprocess
        import tempfile
        import os
        from manual_html import MANUAL_HTML
        
        try:
            self._manual_temp_file = os.path.join(tempfile.gettempdir(), "render_r_manual.html")
            with open(self._manual_temp_file, 'w', encoding='utf-8') as f:
                f.write(MANUAL_HTML)

            if isinstance(anchor, str) and anchor:
                # 用 file:// URL 直接跳到指定章节
                import webbrowser
                from pathlib import Path
                webbrowser.open(Path(self._manual_temp_file).as_uri() + "#" + anchor)
            elif os.name == 'nt':
                os.startfile(self._manual_temp_file)
            elif os.name == 'posix':
                subprocess.Popen(['open', self._manual_temp_file] if sys.platform == 'darwin' else ['xdg-open', self._manual_temp_file])
            self._log("已打开使用说明", "INFO")
        except Exception as e:
            self._log("打开使用说明失败: {}".format(str(e)), "ERROR")
            QMessageBox.warning(self, "错误", "打开使用说明失败:\n{}".format(str(e)))

    def _on_start_render(self):
        print(f"[DEBUG] _on_start_render called, _is_rendering={self._is_rendering}")
        # 统计已完成和优先帧完成的任务数量
        completed_count = len(self._completed_tasks)
        priority_completed_count = sum(
            1 for info in self._file_info.values()
            if info.get('status') == RenderStatus.PRIORITY_COMPLETED and info.get('remaining_frames')
        )
        
        # 如果有已完成或优先帧完成的任务，显示选项对话框
        if completed_count > 0 or priority_completed_count > 0:
            from PyQt5.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton, QHBoxLayout, QWidget
            from PyQt5.QtCore import Qt
            
            class RenderConfirmDialog(QDialog):
                def __init__(self, completed, priority, parent=None):
                    super().__init__(parent)
                    self.setWindowTitle("开始渲染")
                    self.setModal(True)
                    self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
                    self.setStyleSheet("""
                        QDialog { background-color: #2d2d2d; }
                        QLabel { color: #e0e0e0; font-size: 13px; padding: 15px; }
                        QPushButton { 
                            background-color: #3c3c3c; color: #e0e0e0; 
                            border: 1px solid #555555; padding: 6px 16px; 
                            min-width: 60px; 
                        }
                        QPushButton:hover { background-color: #4a4a4a; }
                        QPushButton#yesBtn { background-color: #0e639c; border-color: #0e639c; }
                        QPushButton#yesBtn:hover { background-color: #1177bb; }
                    """)
                    self.skip_completed = True
                    
                    layout = QVBoxLayout()
                    layout.setSpacing(10)
                    
                    total = completed + priority
                    label = QLabel(
                        f"检测到 {total} 个已完成的任务。\n\n"
                        "是否跳过已完成的任务，只渲染未完成的？\n\n"
                        "点击'是'跳过已完成任务\n"
                        "点击'否'重新渲染所有任务"
                    )
                    label.setAlignment(Qt.AlignCenter)
                    layout.addWidget(label)
                    
                    btn_layout = QHBoxLayout()
                    btn_layout.setSpacing(8)
                    btn_layout.addStretch()
                    
                    yes_btn = QPushButton("是")
                    yes_btn.setObjectName("yesBtn")
                    no_btn = QPushButton("否")
                    
                    yes_btn.clicked.connect(self._on_yes)
                    no_btn.clicked.connect(self._on_no)
                    
                    btn_layout.addWidget(yes_btn)
                    btn_layout.addWidget(no_btn)
                    btn_layout.addStretch()
                    layout.addLayout(btn_layout)
                    
                    self.setLayout(layout)
                
                def _on_yes(self):
                    self.skip_completed = True
                    self.accept()
                
                def _on_no(self):
                    self.skip_completed = False
                    self.accept()
            
            dlg = RenderConfirmDialog(completed_count, priority_completed_count, self)
            if dlg.exec_() != QDialog.Accepted:
                return
            
            skip_completed = dlg.skip_completed
            
            if not skip_completed:
                for task_id, info in self._file_info.items():
                    # 重置优先帧完成状态的任务
                    if info.get('status') == RenderStatus.PRIORITY_COMPLETED:
                        self._file_list_manager.clear_priority_frames_completed(task_id)
                        info.pop('remaining_frames', None)
                        info['status'] = RenderStatus.PENDING
                        # 保存到 file_list.json
                        self._file_list_manager.set_render_status(task_id, RenderStatus.PENDING, '', '', '')
                    # 重置已完成状态的任务
                    elif info.get('status') == '完成':
                        info['status'] = RenderStatus.PENDING
                        # 保存到 file_list.json
                        self._file_list_manager.set_render_status(task_id, RenderStatus.PENDING, '', '', '')
                    
                    # 更新UI显示
                    if info.get('status') == RenderStatus.PENDING:
                        for i in range(self._file_tree.topLevelItemCount()):
                            file_item = self._file_tree.topLevelItem(i)
                            item_task_id = file_item.data(0, Qt.UserRole)
                            if item_task_id == task_id:
                                file_item.setText(0, "等待")
                                file_item.setForeground(0, QColor(100, 100, 100))
                                break
                
                # 选择了重新渲染所有任务：清掉所有层完成勾选记录，确保每层都重新渲染
                for task_id in list(self._file_info.keys()):
                    self._clear_layer_marks(task_id, clear_record=True)

                # 清空已完成任务列表
                self._completed_tasks.clear()
                
                self._start_render_tasks(skip_completed=False, skip_priority_completed=False, restart_all=True)
            else:
                self._start_render_tasks(skip_completed=True, skip_priority_completed=True)
        else:
            self._start_render_tasks()

    # ---------- 分帧渲染（单个镜头按每 N 帧拆成多个任务）----------

    def _make_split_unit_key(self, parent_id: str) -> str:
        self._split_key_seq += 1
        return "{}::split{}".format(parent_id, self._split_key_seq)

    def _enumerate_layer_frames(self, layer_info):
        """把单个渲染层的帧设置展开成有序去重帧号列表；无法确定时返回 None。"""
        if not isinstance(layer_info, dict):
            return None
        seq = layer_info.get('seq_frames')
        if seq:
            try:
                frames = sorted({int(float(f)) for f in seq})
                return frames or None
            except (TypeError, ValueError):
                return None
        start = layer_info.get('start_frame')
        end = layer_info.get('end_frame')
        if start in (None, '') or end in (None, ''):
            return None
        try:
            start = int(float(start))
            end = int(float(end))
            by = layer_info.get('by_frame')
            by = float(by) if by not in (None, '') else 1.0
        except (TypeError, ValueError):
            return None
        if by <= 0 or abs(by - round(by)) > 1e-6 or start > end:
            return None
        return list(range(start, end + 1, int(round(by))))

    def _build_split_render_units(self, layer_frames, chunk_size):
        """把镜头的帧范围按 chunk_size 拆成多个渲染单元；成功返回 (units, 总帧数)。"""
        try:
            chunk_size = int(chunk_size)
        except (TypeError, ValueError):
            chunk_size = 1
        if chunk_size < 1:
            chunk_size = 1
        if not layer_frames:
            return None

        layers = {}
        for layer_name, layer_info in layer_frames.items():
            frames = self._enumerate_layer_frames(layer_info)
            if not frames:
                return None
            layers[layer_name] = frames

        frames_sets = {name: set(frames) for name, frames in layers.items()}
        union_frames = sorted(set().union(*frames_sets.values()))
        priority_frames = set()
        for lf in layer_frames.values():
            pf = lf.get('priority_frames') if isinstance(lf, dict) else None
            if pf:
                for f in pf:
                    try:
                        priority_frames.add(int(float(f)))
                    except (TypeError, ValueError):
                        pass

        # 按帧号连续切块；若某一层在块内出现帧号间隔不一致，就在该帧前切开，
        # 保证每块内每层都能用 start/end/by 精确表示。
        chunks = []
        cur = []
        layer_prev = {}
        layer_step = {}

        def flush():
            nonlocal cur, layer_prev, layer_step
            if cur:
                chunks.append(cur)
            cur = []
            layer_prev = {}
            layer_step = {}

        for frame in union_frames:
            can_add = len(cur) < chunk_size
            if can_add and cur:
                for name, fset in frames_sets.items():
                    if frame in fset:
                        prev = layer_prev.get(name)
                        if prev is not None:
                            step = layer_step.get(name)
                            if step is not None and (frame - prev) != step:
                                can_add = False
                                break
            if cur and not can_add:
                flush()
            cur.append(frame)
            for name, fset in frames_sets.items():
                if frame in fset:
                    prev = layer_prev.get(name)
                    if prev is not None and name not in layer_step:
                        layer_step[name] = frame - prev
                    layer_prev[name] = frame
        flush()

        units = []
        for chunk in chunks:
            chunk_set = set(chunk)
            unit_layers = {}
            weight = 0
            unit_frames = []
            for layer_name, frames in layers.items():
                sub = [f for f in frames if f in chunk_set]
                if not sub:
                    continue
                if len(sub) == 1:
                    start = end = sub[0]
                    by = 1
                else:
                    start, end = sub[0], sub[-1]
                    by = sub[1] - sub[0]
                data = dict(layer_frames.get(layer_name) or {})
                data.update({
                    'start_frame': start,
                    'end_frame': end,
                    'by_frame': by,
                    'seq_frames': None,
                    'priority_frames': None,
                    'total_frames': (end - start) // by + 1,
                })
                unit_layers[layer_name] = data
                weight += len(sub)
                unit_frames.extend(sub)
            if not unit_layers:
                continue
            unit_set = set(unit_frames)
            units.append({
                'layer_frames': unit_layers,
                'weight': weight,
                'frame_count': len(unit_set),
                '_priority': bool(unit_set & priority_frames),
            })
        if not units:
            return None
        units.sort(key=lambda u: 0 if u.get('_priority') else 1)
        return units, len(union_frames)

    def _register_split_units(self, parent_id: str, units: list, total_frames: int):
        state = {
            'total_units': len(units),
            'total_weight': sum(u['weight'] for u in units),
            'total_frames': max(int(total_frames), 1),
            'finished_weight': 0,
            'finished_frames': 0,
            'failed': False,
            'error_message': '',
            'running': {},
            'progress': {},
            'started': False,
        }
        self._split_parents[parent_id] = state
        for u in units:
            key = self._make_split_unit_key(parent_id)
            spec = {
                'key': key,
                'parent_id': parent_id,
                'layer_frames': u['layer_frames'],
                'weight': u['weight'],
                'frame_count': u['frame_count'],
            }
            self._split_unit_specs[key] = spec
            self._split_units[key] = parent_id
            self._split_unit_queue.append(spec)

    def _requeue_split_spec(self, parent_id: str, spec: dict, state: dict, old_key: str):
        """暂停后把被中断的分帧任务换一个新 key 重新排队。"""
        new_key = self._make_split_unit_key(parent_id)
        new_spec = dict(spec)
        new_spec['key'] = new_key
        self._split_unit_specs[new_key] = new_spec
        self._split_units[new_key] = parent_id
        if old_key in state['running']:
            state['running'][new_key] = state['running'].pop(old_key)
        state['progress'].pop(old_key, None)
        self._split_unit_queue.insert(0, new_spec)
        return new_key

    def _drop_pending_split_units(self, parent_id: str):
        keep = []
        for spec in self._split_unit_queue:
            if spec.get('parent_id') == parent_id:
                key = spec.get('key')
                self._split_unit_specs.pop(key, None)
                self._split_units.pop(key, None)
            else:
                keep.append(spec)
        self._split_unit_queue = keep

    def _cleanup_split_parent(self, parent_id: str):
        """移除分帧镜头的聚合状态及剩余任务映射（不写最终状态）。"""
        self._drop_pending_split_units(parent_id)
        self._split_parents.pop(parent_id, None)
        for key in [k for k, v in list(self._split_units.items()) if v == parent_id]:
            self._split_units.pop(key, None)
            self._split_unit_specs.pop(key, None)

    def _split_parent_has_work(self, parent_id: str, state: dict) -> bool:
        if state.get('running'):
            return True
        for spec in self._split_unit_queue:
            if spec.get('parent_id') == parent_id:
                return True
        return False

    def _split_parent_percent(self, state: dict) -> int:
        total = state.get('total_weight') or 1
        done = state.get('finished_weight', 0)
        for key, run_info in state.get('running', {}).items():
            done += run_info.get('weight', 0) * (state.get('progress', {}).get(key, 0) / 100.0)
        return max(0, min(99, int(done / total * 100)))

    def _update_split_parent_row_text(self, parent_id: str, text: str, status: str):
        for i in range(self._file_tree.topLevelItemCount()):
            item = self._file_tree.topLevelItem(i)
            if item.data(0, Qt.UserRole) == parent_id:
                item.setText(0, text)
                item.setForeground(0, UIHelper.get_status_color(status))
                break

    def _refresh_split_parent_display(self, parent_id: str, emit_progress: bool = True):
        state = self._split_parents.get(parent_id)
        if not state:
            return
        if emit_progress:
            self.signals.progress_updated.emit(self._split_parent_percent(state))
        info = self._file_info.get(parent_id)
        if not info or info.get('status') != RenderStatus.RENDERING:
            return
        text = "{} {}/{}帧".format(RenderStatus.RENDERING, state.get('finished_frames', 0), state.get('total_frames', 0))
        self._update_split_parent_row_text(parent_id, text, RenderStatus.RENDERING)

    def _on_split_unit_progress(self, parent_id: str, unit_key: str, percent: int):
        state = self._split_parents.get(parent_id)
        if not state or unit_key not in state.get('running', {}):
            return
        try:
            percent = max(0, min(100, int(percent)))
        except (TypeError, ValueError):
            return
        state['progress'][unit_key] = percent
        self._refresh_split_parent_display(parent_id)

    def _on_split_unit_finished(self, parent_id: str, unit_key: str, success: bool, message: str, stop_reason):
        if stop_reason in ('pause', 'stop'):
            return
        state = self._split_parents.get(parent_id)
        if state is None:
            return
        run_info = state['running'].pop(unit_key, None)
        state['progress'].pop(unit_key, None)
        if run_info is None:
            return
        if success:
            state['finished_weight'] += run_info.get('weight', 0)
            state['finished_frames'] += run_info.get('frame_count', 0)
        else:
            state['failed'] = True
            if not state.get('error_message'):
                state['error_message'] = message or ''
            self._drop_pending_split_units(parent_id)
        if not self._split_parent_has_work(parent_id, state):
            self._finalize_split_parent(parent_id)
        else:
            self._refresh_split_parent_display(parent_id)
        if self._is_rendering and not self._is_paused:
            self._start_next_task()

    def _finalize_split_parent(self, parent_id: str):
        state = self._split_parents.pop(parent_id, None)
        if state is None:
            return
        self._drop_pending_split_units(parent_id)
        for key in [k for k, v in list(self._split_units.items()) if v == parent_id]:
            self._split_units.pop(key, None)
            self._split_unit_specs.pop(key, None)
        info = self._file_info.get(parent_id)
        if not info:
            return
        success = not state.get('failed')
        duration = ""
        if self._render_start_time > 0:
            elapsed = time.time() - self._render_start_time
            hours = int(elapsed // 3600)
            minutes = int((elapsed % 3600) // 60)
            seconds = int(elapsed % 60)
            if hours > 0:
                duration = f"{hours}小时{minutes}分{seconds}秒"
            elif minutes > 0:
                duration = f"{minutes}分{seconds}秒"
            else:
                duration = f"{seconds}秒"
        timestamp = self._get_current_time()
        status = RenderStatus.COMPLETED if success else RenderStatus.FAILED
        if success:
            message = "分帧渲染完成（{} 个帧任务）".format(state.get('total_units', 0))
        else:
            message = "分帧渲染失败: {}".format(state.get('error_message') or '未知错误')
        try:
            self._file_list_manager.set_render_status(parent_id, status, message, timestamp, duration)
        except Exception:
            pass
        if success:
            if parent_id not in self._completed_tasks:
                self._completed_tasks.append(parent_id)
            if info.get('remaining_frames'):
                try:
                    self._file_list_manager.clear_priority_frames_completed(parent_id)
                except Exception:
                    pass
                info.pop('remaining_frames', None)
            self._log("任务 {} 分帧渲染完成（{} 个帧任务）".format(parent_id, state.get('total_units', 0)), "SUCCESS")
        else:
            self._log("任务 {} 分帧渲染失败: {}".format(parent_id, state.get('error_message') or '未知错误'), "ERROR")
        try:
            self._task_history_manager.add_history(
                parent_id, status, timestamp, message,
                self._get_file_output_path(parent_id), info.get('file_path', ''), duration)
        except Exception:
            pass
        self._update_task_status(parent_id, status)

    def _start_render_tasks(self, skip_completed: bool = False, selected_files: list = None, skip_priority_completed: bool = True, restart_all: bool = False):
        print(f"[DEBUG] _start_render_tasks called, file_info_count={len(self._file_info)}, dist_enabled={self._config_manager.get_dist_render_enabled()}")
        if not self._file_info:
            self._log("错误: 没有文件需要渲染", "ERROR")
            return

        for task_id, info in self._file_info.items():
            if info.get('disabled') or (selected_files and task_id not in selected_files):
                continue
            if skip_completed and task_id in self._completed_tasks:
                continue
            for layer, data in self._renderable_layer_frames(info).items():
                try:
                    validate_layer_frames(data)
                except ValueError as exc:
                    QMessageBox.warning(self, '帧设置无效', f'{task_id} {layer}：{exc}')
                    return

        # 检查是否启用分布式渲染
        if self._config_manager.get_dist_render_enabled():
            mode = self._config_manager.get_dist_render_mode()
            if mode == "Master (主控)":
                # Master 模式：分发任务到 Worker
                self._start_dist_render_tasks(skip_completed, selected_files, skip_priority_completed, restart_all)
                return
            else:
                # Worker 模式：提示用户 Worker 不主动发起渲染
                self._log("Worker 模式: 等待 Master 分配任务", "INFO")
                return

        # 取消已计划的关机
        import subprocess
        subprocess.Popen(
            'shutdown /a',
            shell=True,
            creationflags=subprocess.CREATE_NO_WINDOW
        )

        maya_exe = self._maya_combo.currentData()
        if not maya_exe or not os.path.exists(maya_exe):
            self._log("错误: Maya 渲染器路径无效", "ERROR")
            QMessageBox.warning(self, "错误", "请选择有效的 Maya 版本或手动设置渲染器路径")
            return

        output_path = self._output_edit.text()
        output_template_enabled = self._output_template_enabled_check.isChecked()
        output_template = self._output_template_edit.text()
        
        # 检查是否有任何文件会使用预设中的项目路径或模板路径
        has_preset_path = False
        for task_id, info in self._file_info.items():
            if info.get('disabled', False):
                continue
            if selected_files and task_id not in selected_files:
                continue
            preset_name = self._config_manager.get_file_preset(task_id)
            if preset_name:
                preset = self._config_manager.get_preset(preset_name)
                if preset:
                    # 检查预设是否有项目路径或模板路径
                    if preset.get('project_path') or preset.get('output_template') or preset.get('output_path'):
                        has_preset_path = True
                        break
            # 检查文件自定义设置
            if info.get('project_path') or info.get('custom_output_path'):
                has_preset_path = True
                break
        
        if not output_path and not output_template_enabled and not has_preset_path:
            self._log("警告: 未设置输出路径，将使用默认路径", "WARNING")

        try:
            if self._timeout_check.isChecked():
                timeout_minutes = int(self._timeout_edit.text())
                timeout_seconds = timeout_minutes * 60
            else:
                timeout_seconds = 0
        except ValueError:
            timeout_seconds = 0
            if self._timeout_check.isChecked():
                self._log("超时设置无效，超时将不启用", "WARNING")

        self._task_queue = []
        self._priority_completed_tasks = []  # 优先帧完成状态的任务（需要继续渲染剩余帧）
        skipped_count = 0
        pending_confirm_count = 0
        for task_id, info in self._file_info.items():
            if info.get('disabled', False):
                skipped_count += 1
                continue
            if selected_files and task_id not in selected_files:
                skipped_count += 1
                continue
            if skip_completed and task_id in self._completed_tasks:
                skipped_count += 1
                continue
            if task_id in self._pending_layer_previews or info.get('status') == RenderStatus.PENDING_CONFIRM:
                pending_confirm_count += 1
                continue
            # 检查是否有优先帧完成状态（重启后恢复的任务）
            if info.get('status') == RenderStatus.PRIORITY_COMPLETED and info.get('remaining_frames'):
                if skip_priority_completed:
                    skipped_count += 1
                    continue
                self._priority_completed_tasks.append(task_id)
                continue
            self._task_queue.append(task_id)

        # 按优先级排序：高(1) > 中(0) > 低(-1)
        self._task_queue.sort(key=lambda task_id: self._file_info.get(task_id, {}).get('priority', 0), reverse=True)

        if pending_confirm_count > 0:
            self._log(
                f"跳过 {pending_confirm_count} 个待确认渲染层的镜头，请双击镜头确认后再渲染",
                "WARNING")
        if not self._task_queue and not self._priority_completed_tasks:
            self._log("没有未完成的任务需要渲染", "INFO")
            return

        disabled_count = sum(1 for info in self._file_info.values() if info.get('disabled', False))
        if disabled_count > 0:
            self._log(f"跳过 {disabled_count} 个已禁用的文件", "WARNING")
        if skipped_count > 0:
            if selected_files:
                self._log(f"渲染选中 {len(self._task_queue)} 个文件，跳过 {skipped_count} 个", "INFO")
            else:
                self._log(f"跳过 {skipped_count} 个任务", "INFO")

        self._current_task_index = 0
        self._is_rendering = True
        self._is_paused = False
        self._task_stop_reason.clear()
        self._split_unit_queue = []
        for key in list(self._split_units.keys()):
            task = self._render_tasks.get(key)
            if task is not None and task.isRunning():
                self._split_stale_units.add(key)
        self._split_units.clear()
        self._split_unit_specs.clear()
        self._split_parents.clear()
        self._paused_normal_tasks = []
        # 记录本次会话实际处理的任务（排除已跳过和已禁用的）
        self._session_tasks = set(self._task_queue) | set(self._priority_completed_tasks)

        self._start_btn.setEnabled(False)
        self._pause_btn.setEnabled(True)
        self._stop_btn.setEnabled(True)

        # 检查是否有优先帧完成状态的任务需要先处理
        if self._priority_completed_tasks:
            self._log(f"发现 {len(self._priority_completed_tasks)} 个优先帧完成状态的任务，将继续渲染剩余帧", "INFO")
            self._full_speed_mode = True
            self._continue_priority_completed_tasks()
        else:
            self._start_next_task()
    
    def _continue_priority_completed_tasks(self):
        """继续渲染优先帧完成状态的任务"""
        if not self._priority_completed_tasks:
            # 所有优先帧完成任务都已处理完，继续普通任务
            self._full_speed_mode = False
            self._start_next_task()
            return
        
        # 取出第一个优先帧完成任务
        task_id = self._priority_completed_tasks.pop(0)
        if task_id not in self._file_info:
            self._continue_priority_completed_tasks()
            return
        
        info = self._file_info[task_id]
        remaining_frames = info.get('remaining_frames', [])
        if not remaining_frames:
            self._continue_priority_completed_tasks()
            return
        
        self._log(f"继续渲染任务 {task_id} 的剩余帧: {remaining_frames}", "INFO")
        self._current_file_label.setText(f"继续渲染: {task_id}")
        
        # 调用 _start_single_task_with_remaining_frames 来渲染剩余帧
        self._start_single_task_with_remaining_frames(task_id, remaining_frames)

    def _start_parallel_tasks(self):
        """启动渲染任务（单文件顺序渲染）"""
        if self._is_paused or not self._is_rendering:
            return
        
        # 检查是否还有任务需要启动
        if self._current_task_index >= len(self._task_queue):
            self._on_all_rendering_completed()
            return
        
        # 单文件顺序渲染，直接启动下一个任务
        self._start_next_task()
    
    def _get_running_task_count(self) -> int:
        """获取当前正在运行的任务数量"""
        count = 0
        for fn, task in self._render_tasks.items():
            if task.isRunning():
                count += 1
        return count
    
    def _auto_queue_new_file(self, task_id: str):
        """渲染过程中新增的文件，按「渲染中自动排队」开关追加进当前队列。

        解析中的文件先不入队，等解析完成、层数据就绪后再由
        _on_parse_finished 调用一次；未勾选开关时保持原行为（只进列表，
        等本批次结束后手动再次开始渲染）。
        """
        if not self._is_rendering:
            return
        # 分布式渲染的队列由 Master 统一拆分和分发，不走本地 _task_queue
        if self._config_manager.get_dist_render_enabled():
            return
        check = getattr(self, '_auto_queue_new_files_check', None)
        if check is None or not check.isChecked():
            return
        info = self._file_info.get(task_id)
        if not info or info.get('disabled'):
            return
        if info.get('status') != RenderStatus.PENDING:
            return
        if task_id in self._task_queue or task_id in self._completed_tasks:
            return

        self._task_queue.append(task_id)
        self._session_tasks.add(task_id)
        self._log("渲染中新增文件已加入队列: {}".format(
            os.path.basename(info.get('file_path', task_id))), "INFO")

        # 队列此前已经耗尽且没有任务在跑时立即启动；暂停中则等恢复后再跑
        if not self._is_paused and self._get_running_task_count() == 0:
            self._start_next_task()

    def _refill_task_queue(self) -> bool:
        """队列取完后，若开启「渲染中自动排队」，把渲染中新加入的等待文件补进队列。

        用于兜底解析晚于队列耗尽的时序：文件行先出现、层数据后到，
        数据结构上不会在解析完成前被计入 PENDING。
        """
        check = getattr(self, '_auto_queue_new_files_check', None)
        if check is None or not check.isChecked():
            return False

        pending = []
        for task_id, info in self._file_info.items():
            if info.get('disabled') or info.get('status') != RenderStatus.PENDING:
                continue
            # 解析失败的文件不自动补进队列，避免用空的层信息渲染
            if info.get('resolution') == '解析失败':
                continue
            if task_id in self._completed_tasks or task_id in self._task_queue:
                continue
            pending.append(task_id)
        if not pending:
            return False

        # 只对尚未启动的部分排序，已启动的顺序保持不变
        pending.sort(key=lambda tid: int(self._file_info.get(tid, {}).get('priority') or 0),
                     reverse=True)
        self._task_queue.extend(pending)
        self._session_tasks.update(pending)
        self._log("渲染队列已耗尽，自动追加 {} 个新加入的文件".format(len(pending)), "INFO")
        return True

    def _start_next_task(self):
        """启动下一个渲染任务（或下一个分帧子任务）"""
        if self._is_paused or not self._is_rendering:
            return
        # 检查并行渲染设置
        parallel_enabled = self._parallel_render_check.isChecked() if hasattr(self, '_parallel_render_check') else False
        max_parallel = self._parallel_count_spin.value() if parallel_enabled else 1
        
        # 检查当前运行的任务数
        running_count = self._get_running_task_count()
        
        # 如果达到并行限制，等待其他任务完成
        if running_count >= max_parallel:
            return
        
        # 优先从分帧任务队列取任务；队列为空时先恢复暂停的整段任务，再选下一个镜头
        pending_normal_id = None
        from_paused_queue = False
        if not self._split_unit_queue:
            if not self._paused_normal_tasks:
                # 检查是否还有任务需要启动（开了自动排队时，先把渲染中新加入的文件补进队列）
                if self._current_task_index >= len(self._task_queue) and not self._refill_task_queue():
                    # 如果没有任务在运行，触发完成
                    if running_count == 0 and not self._split_units:
                        self._on_all_rendering_completed()
                    return
                if self._current_task_index >= len(self._task_queue):
                    return
            if self._paused_normal_tasks:
                pending_normal_id = self._paused_normal_tasks.pop(0)
                from_paused_queue = True
            else:
                candidate_id = self._task_queue[self._current_task_index]
                candidate_info = self._file_info.get(candidate_id)
                frame_split_enabled = bool(candidate_info.get('frame_split_enabled', False)) if candidate_info else False
                frame_split_size = max(1, int(candidate_info.get('frame_split_size', 1) or 1)) if candidate_info else 1
                if candidate_info and frame_split_enabled:
                    split_layer_frames = self._remaining_layer_frames(candidate_info)
                    split_result = (
                        self._build_split_render_units(split_layer_frames, frame_split_size)
                        if split_layer_frames else None)
                    if split_result:
                        self._register_split_units(candidate_id, split_result[0], split_result[1])
                        self._current_task_index += 1
                    elif split_layer_frames:
                        self._log("文件 {} 无法确定完整帧范围，分帧渲染回退为整段渲染".format(
                            os.path.basename(candidate_info.get('file_path', candidate_id))), "WARNING")
                        pending_normal_id = candidate_id
                    else:
                        pending_normal_id = candidate_id
                else:
                    pending_normal_id = candidate_id

        full_speed_mode = False  # 正常渲染路径不使用全速模式
        is_split_unit = False
        unit_spec = None
        if self._split_unit_queue:
            unit_spec = self._split_unit_queue.pop(0)
            is_split_unit = True
            task_id = unit_spec['parent_id']
            render_id = unit_spec['key']
        else:
            if pending_normal_id is None:
                if running_count == 0:
                    self._on_all_rendering_completed()
                return
            task_id = pending_normal_id
            render_id = task_id
        info = self._file_info.get(task_id)
        if info is None:
            if is_split_unit:
                self._split_units.pop(render_id, None)
                self._split_unit_specs.pop(render_id, None)
                self._start_next_task()
            return

        if is_split_unit:
            task_layer_frames = unit_spec['layer_frames']
        else:
            all_layer_frames = self._renderable_layer_frames(info)
            task_layer_frames = self._remaining_layer_frames(info)
            if all_layer_frames and not task_layer_frames:
                # 所有渲染层都有完成记录：直接按完成处理并继续调度下一个任务
                self._log(f"任务 {task_id} 的所有渲染层已完成，跳过重复渲染", "INFO")
                timestamp = self._get_current_time()
                self._file_list_manager.set_render_status(
                    task_id, RenderStatus.COMPLETED, "所有渲染层已完成", timestamp, "")
                if task_id not in self._completed_tasks:
                    self._completed_tasks.append(task_id)
                self._update_task_status(task_id, RenderStatus.COMPLETED)
                try:
                    self._task_history_manager.add_history(
                        task_id, RenderStatus.COMPLETED, timestamp, "所有渲染层已完成",
                        self._get_file_output_path(task_id), info.get('file_path', ''), "")
                except Exception:
                    pass
                if not from_paused_queue:
                    self._current_task_index += 1
                self._start_next_task()
                return
            skipped_layers = [name for name in all_layer_frames if name not in task_layer_frames]
            if skipped_layers:
                self._log(f"跳过已完成的渲染层: {', '.join(str(n) for n in skipped_layers)}", "INFO")

        # 检查文件是否有预设
        file_preset_name = self._config_manager.get_file_preset(task_id)
        file_preset = None
        if file_preset_name:
            file_preset = self._config_manager.get_preset(file_preset_name)
            if file_preset:
                self._log(f"文件 {task_id} 使用预设: {file_preset_name}", "INFO")

        # 获取 Maya 路径：预设优先
        if file_preset and file_preset.get('maya_version'):
            maya_text = file_preset['maya_version']
            maya_exe = None
            for i in range(self._maya_combo.count()):
                if self._maya_combo.itemText(i) == maya_text:
                    maya_exe = self._maya_combo.itemData(i)
                    break
            if not maya_exe:
                maya_exe = self._maya_combo.currentData()
        else:
            maya_exe = self._maya_combo.currentData()

        if not maya_exe or not os.path.exists(maya_exe):
            self._log("错误: Maya 渲染器路径无效", "ERROR")
            QMessageBox.warning(self, "错误", "请选择有效的 Maya 版本或手动设置渲染器路径")
            return

        # 获取输出路径：文件自定义 > 预设 > 全局
        if info.get('use_custom_output', False) and info.get('custom_output_path'):
            output_path = info['custom_output_path']
            output_template = ""
            output_template_enabled = False
        elif file_preset and (file_preset.get('output_path') or file_preset.get('output_template')):
            output_path = file_preset.get('output_path', '')
            output_template = file_preset.get('output_template', '')
            output_template_enabled = file_preset.get('output_template_enabled', False)
        else:
            output_path = self._output_edit.text() if self._output_edit.text() else None
            output_template = self._output_template_edit.text()
            output_template_enabled = self._output_template_enabled_check.isChecked()

        # 获取渲染器：手动设置 > 文件预设 > 全局设置
        # 注意：info['renderer'] 可能被显式设置为空字符串（表示使用文件自带渲染器）
        # 空字符串等同于未设置，应回退到预设或全局设置
        has_explicit_renderer = 'renderer' in info and info['renderer'] and info['renderer'] != 'file_parser'
        if has_explicit_renderer:
            # 有手动设置且不是 file_parser，使用手动设置
            renderer = info['renderer']
        elif file_preset and file_preset.get('renderer') and file_preset['renderer'] != 'file_parser':
            # 没有手动设置，使用文件预设
            renderer = file_preset['renderer']
        else:
            # 都没有，使用全局设置
            selected_renderer = self._renderer_combo.currentText()
            if selected_renderer == "file_parser":
                renderer = ""
            else:
                renderer = selected_renderer

        # 获取超时：预设优先
        # 检查是否启用单任务超时
        timeout_enabled = self._timeout_check.isChecked()
        if file_preset and 'timeout_enabled' in file_preset:
            timeout_enabled = file_preset['timeout_enabled']
        
        timeout_text = self._timeout_edit.text()
        if file_preset and file_preset.get('timeout'):
            timeout_text = file_preset['timeout']

        try:
            if timeout_enabled and timeout_text:
                timeout_seconds = int(timeout_text) * 60
            else:
                timeout_seconds = 0
        except ValueError:
            timeout_seconds = 0

        # 获取环境变量：文件自定义 > 预设 > 全局
        if info.get('use_custom_env_vars', False) and info.get('custom_env_vars'):
            env_vars = info['custom_env_vars']
        elif file_preset and file_preset.get('env_vars'):
            env_vars = file_preset['env_vars']
        else:
            env_vars = self._custom_env_vars

        # 获取插件：文件自定义 > 预设 > 全局
        if info.get('use_custom_plugins', False) and info.get('custom_plugins'):
            plugins = info['custom_plugins']
        elif file_preset and file_preset.get('plugins'):
            plugins = file_preset['plugins']
        else:
            plugins = self._custom_plugins

        # 获取跳过已存在帧设置
        if full_speed_mode:
            # 全速渲染剩余帧：非 Arnold 渲染器始终启用
            is_arnold = renderer and renderer.lower() == "arnold"
            if is_arnold:
                if info.get('skip_existing_frames') is not None:
                    skip_existing_frames = info['skip_existing_frames']
                    skip_renderer = info.get('skip_renderer', None)
                    skip_compatible_mode = info.get('skip_compatible_mode') if info.get('skip_compatible_mode') is not None else False
                elif file_preset and 'skip_existing_frames' in file_preset:
                    skip_existing_frames = file_preset['skip_existing_frames']
                    skip_renderer = file_preset.get('skip_renderer', None)
                    skip_compatible_mode = file_preset.get('skip_compatible_mode', False)
                else:
                    skip_existing_frames = self._skip_existing_check.isChecked()
                    skip_renderer = None
                    skip_compatible_mode = self._skip_compatible_check.isChecked()
            else:
                skip_existing_frames = True
                skip_renderer = None
                skip_compatible_mode = False
        else:
            # 继续渲染：遵循正常设置（文件自定义 > 预设 > 全局）
            if info.get('skip_existing_frames') is not None:
                skip_existing_frames = info['skip_existing_frames']
                skip_renderer = info.get('skip_renderer', None)
                skip_compatible_mode = info.get('skip_compatible_mode') if info.get('skip_compatible_mode') is not None else False
            elif file_preset and 'skip_existing_frames' in file_preset:
                skip_existing_frames = file_preset['skip_existing_frames']
                skip_renderer = file_preset.get('skip_renderer', None)
                skip_compatible_mode = file_preset.get('skip_compatible_mode', False)
            else:
                skip_existing_frames = self._skip_existing_check.isChecked()
                skip_renderer = None
                skip_compatible_mode = self._skip_compatible_check.isChecked()

        # 获取项目路径：文件自定义 > 预设
        project_path = None
        if info.get('project_path'):
            project_path = info['project_path']
        elif file_preset and file_preset.get('project_path'):
            project_path = file_preset['project_path']

        # 获取 GPU 加速设置
        gpu_accel_enabled = self._gpu_accel_check.isChecked() if hasattr(self, '_gpu_accel_check') else False
        gpu_device = self._gpu_device_edit.text().strip() if hasattr(self, '_gpu_device_edit') else ""

        # 获取渲染线程数设置：取消勾选时不传线程数
        multi_thread = self._multi_thread_check.isChecked() if hasattr(self, '_multi_thread_check') else False
        thread_count = self._thread_count_spin.value() if (multi_thread and hasattr(self, '_thread_count_spin')) else 0
        
        # 获取输出设置
        override_resolution = self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False
        resolution_width = self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920
        resolution_height = self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080
        
        override_format = self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False
        output_format = self._output_format_combo.currentText() if hasattr(self, '_output_format_combo') else "exr"
        
        override_name = self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False
        name_format = self._name_format_combo.currentText() if hasattr(self, '_name_format_combo') else "name.#.ext"

        persistent_layer_render = self._persistent_layer_render_check.isChecked() if hasattr(self, '_persistent_layer_render_check') else False
        persistent_process_render = self._persistent_process_check.isChecked() if hasattr(self, '_persistent_process_check') else False
        
        # 覆盖帧率（Maya time unit，如 film/pal/23.976fps）
        fps_override = ""
        if hasattr(self, '_fps_override_check') and self._fps_override_check.isChecked():
            fps_override = self._fps_override_combo.currentData() or ""
        
        task = RenderTask(
            task_id=render_id,
            maya_path=maya_exe,
            file_path=info['file_path'],
            layer_frames=task_layer_frames,
            output_path=output_path,
            output_template=output_template,
            output_template_enabled=output_template_enabled,
            renderer=renderer,
            camera=info['camera'],
            timeout_per_frame=timeout_seconds,
            env_vars=env_vars,
            plugins=plugins,
            skip_existing_frames=skip_existing_frames,
            skip_compatible_mode=skip_compatible_mode,
            project_path=project_path,
            skip_renderer=skip_renderer,
            capture_output=self._capture_output_check.isChecked(),
            arnold_frame_progress=self._arnold_progress_check.isChecked(),
            clean_env=self._clean_env_check.isChecked(),
            show_env_log=self._show_env_log_check.isChecked(),
            env_expansion_depth=self._config_manager.get_env_expansion_depth(),
            gpu_accel=gpu_accel_enabled,
            gpu_device=gpu_device,
            thread_count=thread_count,
            override_resolution=override_resolution,
            resolution_width=resolution_width,
            resolution_height=resolution_height,
            override_format=override_format,
            output_format=output_format,
            override_name=override_name,
            name_format=name_format,
            persistent_layer_render=persistent_layer_render,
            persistent_process_render=persistent_process_render,
            fps_override=fps_override,
            render_layer_mode=info.get('render_layer_mode', '')
        )

        # 过滤日志显示
        show_env_log = self._show_env_log_check.isChecked()  # 预先获取状态
        
        def filter_log(msg, level):
            # 过滤掉 Arnold 插件加载日志和 Python traceback 行
            if level == "INFO" and ("uses Arnold" in msg or ".dll:" in msg or msg.startswith("#")):
                return
            
            # DEBUG级别日志：只在勾选"显示环境变量日志"时显示
            if level == "DEBUG":
                if show_env_log:
                    self.signals.log_updated.emit(msg, level)
                return
            
            # WARNING, ERROR, SUCCESS级别日志始终显示
            if level != "INFO":
                # 环境变量未解析警告：只在勾选"显示环境变量日志"时显示
                if level == "WARNING" and "环境变量引用未解析" in msg:
                    if show_env_log:
                        self.signals.log_updated.emit(msg, level)
                    return
                self.signals.log_updated.emit(msg, level)
                return
            
            # INFO级别日志：保留"开始渲染任务"和"渲染完成"
            if msg.startswith("开始渲染任务") or (msg.startswith("任务 ") and "渲染完成" in msg):
                self.signals.log_updated.emit(msg, level)
                return
            
            # 其他INFO日志：只在勾选"显示环境变量日志"时显示
            if show_env_log:
                self.signals.log_updated.emit(msg, level)
        
        def should_log_to_file(msg, level):
            """判断日志是否应该写入文件（与 filter_log 逻辑一致）"""
            # 过滤掉 Arnold 插件加载日志和 Python traceback 行
            if level == "INFO" and ("uses Arnold" in msg or ".dll:" in msg or msg.startswith("#")):
                return False
            
            # DEBUG级别日志：只在勾选"显示环境变量日志"时写入文件
            if level == "DEBUG":
                return show_env_log
            
            # WARNING, ERROR, SUCCESS级别日志始终写入文件
            if level != "INFO":
                # 环境变量未解析警告：只在勾选"显示环境变量日志"时写入文件
                if level == "WARNING" and "环境变量引用未解析" in msg:
                    return show_env_log
                return True
            
            # INFO级别日志：只保留"开始渲染任务"和"渲染完成"
            if msg.startswith("开始渲染任务") or (msg.startswith("任务 ") and "渲染完成" in msg):
                return True
            
            # 其他INFO日志：只在勾选"显示环境变量日志"时写入文件
            return show_env_log
        
        task.log_updated.connect(filter_log)
        task.log_updated.connect(lambda msg, level: self._log_manager._emit(level, msg) if self._log_enabled_check.isChecked() and should_log_to_file(msg, level) else None)
        if is_split_unit:
            task.progress_updated.connect(lambda p, pid=task_id, k=render_id: self._on_split_unit_progress(pid, k, p))
        else:
            task.progress_updated.connect(lambda p: self.signals.progress_updated.emit(p))
        task.frame_progress_updated.connect(lambda p: self.signals.frame_progress_updated.emit(p))
        task.status_changed.connect(lambda tid, status: self.signals.status_updated.emit(tid, status))
        task.finished.connect(lambda success, msg, rid=render_id: self._on_single_task_finished(success, msg, rid))
        task.layer_changed.connect(lambda name, curr, tot: self.signals.layer_changed.emit(name, curr, tot))
        if not is_split_unit:
            task.layer_status_changed.connect(lambda layer, status, tid=task_id: self.signals.layer_status_updated.emit(tid, layer, status))
        task.priority_frames_completed.connect(self._on_priority_frames_completed)

        self._render_tasks[render_id] = task
        self._current_task_id = render_id
        self._render_start_time = time.time()

        # 更新索引和标签
        if not is_split_unit and not from_paused_queue:
            self._current_task_index += 1
        
        # 获取当前运行的任务数
        running_count = self._get_running_task_count()
        max_parallel = self._parallel_count_spin.value() if self._parallel_render_check.isChecked() else 1
        
        if parallel_enabled and running_count > 1:
            # 并行模式下显示正在运行的任务数
            self._current_file_label.setText("正在并行渲染 {} 个文件 (任务 {}/{})".format(
                running_count, self._current_task_index, len(self._task_queue)))
        else:
            # 单任务模式
            self._current_file_label.setText("当前文件: {} ({}/{})".format(
                task_id, self._current_task_index, len(self._task_queue)))

        if is_split_unit:
            state = self._split_parents.get(task_id)
            if state is not None:
                state['running'][render_id] = {
                    'weight': unit_spec.get('weight', 0),
                    'frame_count': unit_spec.get('frame_count', 0),
                }
                if not state.get('started'):
                    state['started'] = True
                    self._update_task_status(task_id, RenderStatus.RENDERING)
            self._refresh_split_parent_display(task_id)

        task.start()
        if not is_split_unit:
            self._update_task_status(task_id, RenderStatus.RENDERING)
        
        # 如果启用了并行渲染且还有容量，继续启动下一个任务
        if parallel_enabled:
            self._start_next_task()

    def _start_single_task_with_remaining_frames(self, task_id: str, remaining_frames: list, full_speed_mode: bool = False):
        """启动单个任务继续渲染剩余帧（用于重启后恢复）"""
        info = self._file_info.get(task_id)
        if not info:
            self._log(f"任务 {task_id} 不存在", "ERROR")
            self._continue_priority_completed_tasks()
            return

        # 跳过已经渲染完成并打勾记录的渲染层
        task_layer_frames = self._remaining_layer_frames(info)
        if self._renderable_layer_frames(info) and not task_layer_frames:
            self._log(f"任务 {task_id} 的所有渲染层已完成", "INFO")
            self._on_priority_remaining_finished(
                True, f"任务 {task_id} 所有渲染层已完成", task_id)
            return

        # 获取预设信息
        file_preset_name = self._config_manager.get_file_preset(task_id)
        file_preset = self._config_manager.get_preset(file_preset_name) if file_preset_name else None

        # 获取 Maya 路径
        if file_preset and file_preset.get('maya_version'):
            maya_text = file_preset['maya_version']
            maya_exe = None
            for i in range(self._maya_combo.count()):
                if self._maya_combo.itemText(i) == maya_text:
                    maya_exe = self._maya_combo.itemData(i)
                    break
            if not maya_exe:
                maya_exe = self._maya_combo.currentData()
        else:
            maya_exe = self._maya_combo.currentData()

        if not maya_exe or not os.path.exists(maya_exe):
            self._log("错误: Maya 渲染器路径无效", "ERROR")
            QMessageBox.warning(self, "错误", "请选择有效的 Maya 版本或手动设置渲染器路径")
            self._continue_priority_completed_tasks()
            return

        # 获取输出路径
        if info.get('use_custom_output', False) and info.get('custom_output_path'):
            output_path = info['custom_output_path']
            output_template = ""
            output_template_enabled = False
        elif file_preset and (file_preset.get('output_path') or file_preset.get('output_template')):
            output_path = file_preset.get('output_path', '')
            output_template = file_preset.get('output_template', '')
            output_template_enabled = file_preset.get('output_template_enabled', False)
        else:
            output_path = self._output_edit.text() if self._output_edit.text() else None
            output_template = self._output_template_edit.text()
            output_template_enabled = self._output_template_enabled_check.isChecked()

        # 获取渲染器
        # 空字符串等同于未设置，应回退到预设或全局设置
        has_explicit_renderer = 'renderer' in info and info['renderer'] and info['renderer'] != 'file_parser'
        if has_explicit_renderer:
            renderer = info['renderer']
        elif file_preset and file_preset.get('renderer') and file_preset['renderer'] != 'file_parser':
            renderer = file_preset['renderer']
        else:
            renderer = None

        # 获取超时（秒）：预设优先（与 _start_next_task 相同逻辑）
        timeout_enabled = self._timeout_check.isChecked()
        if file_preset and 'timeout_enabled' in file_preset:
            timeout_enabled = file_preset['timeout_enabled']
        timeout_text = self._timeout_edit.text()
        if file_preset and file_preset.get('timeout'):
            timeout_text = file_preset['timeout']
        try:
            if timeout_enabled and timeout_text:
                timeout_seconds = int(timeout_text) * 60
            else:
                timeout_seconds = 0
        except ValueError:
            timeout_seconds = 0

        # 获取插件
        if info.get('use_custom_plugins', False) and info.get('custom_plugins'):
            plugins = info['custom_plugins']
        elif file_preset and file_preset.get('plugins'):
            plugins = file_preset['plugins']
        else:
            plugins = self._custom_plugins

        # 获取跳过已存在帧设置：文件自定义 > 预设 > 全局
        if info.get('skip_existing_frames') is not None:
            skip_existing_frames = info['skip_existing_frames']
            skip_renderer = info.get('skip_renderer', None)
            skip_compatible_mode = info.get('skip_compatible_mode') if info.get('skip_compatible_mode') is not None else False
        elif file_preset and 'skip_existing_frames' in file_preset:
            skip_existing_frames = file_preset['skip_existing_frames']
            skip_renderer = file_preset.get('skip_renderer', None)
            skip_compatible_mode = file_preset.get('skip_compatible_mode', False)
        else:
            skip_existing_frames = self._skip_existing_check.isChecked()
            skip_renderer = None
            skip_compatible_mode = self._skip_compatible_check.isChecked()

        # 获取项目路径
        project_path = None
        if info.get('project_path'):
            project_path = info['project_path']
        elif file_preset and file_preset.get('project_path'):
            project_path = file_preset['project_path']

        # 获取环境变量（与 _start_next_task 相同的优先级逻辑）
        if info.get('use_custom_env_vars', False) and info.get('custom_env_vars'):
            env_vars = info['custom_env_vars']
        elif file_preset and file_preset.get('env_vars'):
            env_vars = file_preset['env_vars']
        else:
            env_vars = self._custom_env_vars

        # 获取 GPU 加速设置
        gpu_accel_enabled = self._gpu_accel_check.isChecked() if hasattr(self, '_gpu_accel_check') else False
        gpu_device = self._gpu_device_edit.text().strip() if hasattr(self, '_gpu_device_edit') else ""

        # 获取渲染线程数设置：取消勾选时不传线程数
        multi_thread = self._multi_thread_check.isChecked() if hasattr(self, '_multi_thread_check') else False
        thread_count = self._thread_count_spin.value() if (multi_thread and hasattr(self, '_thread_count_spin')) else 0
        
        # 获取输出设置
        override_resolution = self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False
        resolution_width = self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920
        resolution_height = self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080
        
        override_format = self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False
        output_format = self._output_format_combo.currentText() if hasattr(self, '_output_format_combo') else "exr"
        
        override_name = self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False
        name_format = self._name_format_combo.currentText() if hasattr(self, '_name_format_combo') else "name.#.ext"

        # 获取 GPU 设备设置（与第一个创建任务的地方保持一致）
        gpu_device = self._gpu_device_edit.text().strip() if hasattr(self, '_gpu_device_edit') else ""
        
        # 获取分层渲染设置
        persistent_layer_render = self._persistent_layer_render_check.isChecked() if hasattr(self, '_persistent_layer_render_check') else False
        persistent_process_render = self._persistent_process_check.isChecked() if hasattr(self, '_persistent_process_check') else False
        
        # 覆盖帧率（Maya time unit，如 film/pal/23.976fps）
        fps_override = ""
        if hasattr(self, '_fps_override_check') and self._fps_override_check.isChecked():
            fps_override = self._fps_override_combo.currentData() or ""
        
        # 创建任务，传递 remaining_frames_override 参数
        task = RenderTask(
            task_id=task_id,
            maya_path=maya_exe,
            file_path=info['file_path'],
            layer_frames=task_layer_frames,
            output_path=output_path,
            output_template=output_template,
            output_template_enabled=output_template_enabled,
            renderer=renderer,
            camera=info['camera'],
            timeout_per_frame=timeout_seconds,
            env_vars=env_vars,
            plugins=plugins,
            skip_existing_frames=skip_existing_frames,
            skip_compatible_mode=skip_compatible_mode,
            project_path=project_path,
            skip_renderer=skip_renderer,
            capture_output=self._capture_output_check.isChecked(),
            arnold_frame_progress=self._arnold_progress_check.isChecked(),
            clean_env=self._clean_env_check.isChecked(),
            show_env_log=self._show_env_log_check.isChecked(),
            env_expansion_depth=self._config_manager.get_env_expansion_depth(),
            remaining_frames_override=remaining_frames,  # 关键：传递剩余帧覆盖
            gpu_accel=gpu_accel_enabled,
            gpu_device=gpu_device,  # 添加缺失的参数
            thread_count=thread_count,
            override_resolution=override_resolution,
            resolution_width=resolution_width,
            resolution_height=resolution_height,
            override_format=override_format,
            output_format=output_format,
            override_name=override_name,
            name_format=name_format,
            persistent_layer_render=persistent_layer_render,
            persistent_process_render=persistent_process_render,
            fps_override=fps_override,
            render_layer_mode=info.get('render_layer_mode', '')
        )

        # 过滤日志显示（与 _start_next_task 相同的逻辑）
        show_env_log = self._show_env_log_check.isChecked()
        
        def filter_log(msg, level):
            # 过滤掉 Arnold 插件加载日志和 Python traceback 行
            if level == "INFO" and ("uses Arnold" in msg or ".dll:" in msg or msg.startswith("#")):
                return
            
            # DEBUG级别日志：只在勾选"显示环境变量日志"时显示
            if level == "DEBUG":
                if show_env_log:
                    self.signals.log_updated.emit(msg, level)
                return
            
            # WARNING, ERROR, SUCCESS级别日志始终显示
            if level != "INFO":
                # 环境变量未解析警告：只在勾选"显示环境变量日志"时显示
                if level == "WARNING" and "环境变量引用未解析" in msg:
                    if show_env_log:
                        self.signals.log_updated.emit(msg, level)
                    return
                self.signals.log_updated.emit(msg, level)
                return
            
            # INFO级别日志：保留"开始渲染任务"和"渲染完成"
            if msg.startswith("开始渲染任务") or (msg.startswith("任务 ") and "渲染完成" in msg):
                self.signals.log_updated.emit(msg, level)
                return
            
            # 其他INFO日志：只在勾选"显示环境变量日志"时显示
            if show_env_log:
                self.signals.log_updated.emit(msg, level)
        
        def should_log_to_file(msg, level):
            """判断日志是否应该写入文件（与 filter_log 逻辑一致）"""
            # 过滤掉 Arnold 插件加载日志和 Python traceback 行
            if level == "INFO" and ("uses Arnold" in msg or ".dll:" in msg or msg.startswith("#")):
                return False
            
            # DEBUG级别日志：只在勾选"显示环境变量日志"时写入文件
            if level == "DEBUG":
                return show_env_log
            
            # WARNING, ERROR, SUCCESS级别日志始终写入文件
            if level != "INFO":
                # 环境变量未解析警告：只在勾选"显示环境变量日志"时写入文件
                if level == "WARNING" and "环境变量引用未解析" in msg:
                    return show_env_log
                return True
            
            # INFO级别日志：只保留"开始渲染任务"和"渲染完成"
            if msg.startswith("开始渲染任务") or (msg.startswith("任务 ") and "渲染完成" in msg):
                return True
            
            # 其他INFO日志：只在勾选"显示环境变量日志"时写入文件
            return show_env_log

        # 连接信号
        task.log_updated.connect(filter_log)
        task.log_updated.connect(lambda msg, level: self._log_manager._emit(level, msg) if self._log_enabled_check.isChecked() and should_log_to_file(msg, level) else None)
        task.progress_updated.connect(lambda p: self.signals.progress_updated.emit(p))
        task.frame_progress_updated.connect(lambda p: self.signals.frame_progress_updated.emit(p))
        task.status_changed.connect(lambda tid, status: self.signals.status_updated.emit(tid, status))
        task.finished.connect(lambda success, msg, tid=task_id: self._on_priority_remaining_finished(success, msg, tid))
        task.layer_changed.connect(lambda name, curr, tot: self.signals.layer_changed.emit(name, curr, tot))
        task.layer_status_changed.connect(lambda layer, status, tid=task_id: self.signals.layer_status_updated.emit(tid, layer, status))

        self._render_tasks[task_id] = task
        self._current_task_id = task_id
        self._render_start_time = time.time()

        self._current_file_label.setText(f"继续渲染剩余帧: {task_id}")
        task.start()
        self._update_task_status(task_id, RenderStatus.RENDERING)

    def _on_priority_remaining_finished(self, success: bool, message: str, task_id: str = None):
        """优先帧剩余帧渲染完成回调"""
        if task_id is None:
            task_id = self._current_task_id
        
        if task_id and task_id in self._render_tasks:
            task = self._render_tasks[task_id]
            if task.isRunning():
                task.wait(3000)
            del self._render_tasks[task_id]

        if task_id:
            # 检查是否是暂停导致的停止
            is_paused_stop = self._is_paused and ("已停止" in message or "暂停" in message)
            status = '已停止' if is_paused_stop else ('完成' if success else '失败')
            
            timestamp = self._get_current_time()
            render_duration = ""
            if self._render_start_time > 0:
                elapsed = time.time() - self._render_start_time
                hours = int(elapsed // 3600)
                minutes = int((elapsed % 3600) // 60)
                seconds = int(elapsed % 60)
                if hours > 0:
                    render_duration = f"{hours}小时{minutes}分{seconds}秒"
                elif minutes > 0:
                    render_duration = f"{minutes}分{seconds}秒"
                else:
                    render_duration = f"{seconds}秒"

            if task_id in self._file_info:
                self._file_list_manager.set_render_status(task_id, status, message, timestamp, render_duration)
                
                # 只有真正成功完成时才清除优先帧完成状态
                if success and not is_paused_stop:
                    self._file_list_manager.clear_priority_frames_completed(task_id)
                    self._file_info[task_id].pop('remaining_frames', None)
                    self._log(f"已清除优先帧完成状态: {task_id}", "INFO")

            self._task_history_manager.add_history(task_id, status, timestamp, message, 
                self._get_file_output_path(task_id), 
                self._file_info.get(task_id, {}).get('file_path', ''), 
                render_duration)
            
            if success:
                self._log(f"任务 {task_id} 剩余帧渲染完成", "SUCCESS")
            else:
                self._log(f"任务 {task_id} 渲染失败: {message}", "ERROR")

        # 继续处理下一个优先帧完成任务（暂停时不自动继续）
        if self._full_speed_mode and not self._is_paused:
            # 全速模式下：从选中的任务队列中找下一个任务
            if hasattr(self, '_full_speed_task_queue') and self._full_speed_task_queue:
                next_task = self._full_speed_task_queue.pop(0)
                self._log(f"继续渲染下一个优先帧剩余帧: {next_task}", "INFO")
                self._render_priority_remaining_frames(next_task, list(self._full_speed_task_queue))
            else:
                self._full_speed_mode = False
                self._log("所有优先帧剩余帧渲染完成", "INFO")
                self._on_all_rendering_completed()
        elif self._is_paused:
            # 暂停时：不自动继续，等待用户点击继续按钮
            pass
        else:
            self._continue_priority_completed_tasks()

    def _find_task_row(self, task_id: str) -> int:
        # 在树中查找任务ID对应的节点索引
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id == task_id:
                return i
        return -1

    def _on_priority_frames_completed(self, task_id: str, remaining_frames: list):
        """处理优先帧完成事件"""
        self._log(f"DEBUG: _on_priority_frames_completed 被调用, task_id={task_id}, current_task_index={self._current_task_index}, queue_len={len(self._task_queue)}", "INFO")
        self._log(f"优先帧渲染完成: {task_id}, 剩余帧: {remaining_frames}", "INFO")
        
        # 标记当前任务为"优先帧完成"状态
        if task_id in self._file_info:
            self._file_info[task_id]['status'] = RenderStatus.PRIORITY_COMPLETED
            self._file_info[task_id]['remaining_frames'] = remaining_frames
            
            # 保存状态到 file_list.json，以便重启后可恢复（使用 task_id）
            self._file_list_manager.set_priority_frames_completed(task_id, remaining_frames)
            self._log(f"已保存优先帧完成状态到 file_list.json: 剩余帧 {remaining_frames}", "INFO")

            # 添加任务历史记录
            timestamp = self._get_current_time()
            message = f"优先帧完成，剩余帧: {remaining_frames}"
            self._task_history_manager.add_history(
                task_id,
                RenderStatus.PRIORITY_COMPLETED,
                timestamp,
                message,
                self._get_file_output_path(task_id),
                self._file_info[task_id].get('file_path', ''),
                ""
            )
            
            # 更新UI显示
            for i in range(self._file_tree.topLevelItemCount()):
                file_item = self._file_tree.topLevelItem(i)
                item_task_id = file_item.data(0, Qt.UserRole)
                if item_task_id == task_id:
                    file_item.setText(0, RenderStatus.PRIORITY_COMPLETED)
                    file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PRIORITY_COMPLETED))
                    break
        
        # 启用"开始渲染"和"全速渲染剩余帧"按钮
        self._start_btn.setEnabled(True)
        self._full_speed_btn.setEnabled(True)
        
        # 清理渲染任务对象（因为优先帧完成后不会发射finished信号）
        if task_id in self._render_tasks:
            task = self._render_tasks[task_id]
            if task.isRunning():
                task.wait(3000)
            del self._render_tasks[task_id]

        # 标记当前任务已处理，避免 finished 中重复处理
        self._priority_completed_tasks.append(task_id)

        # _start_next_task 启动当前任务时已经递增索引，这里直接继续下一个任务
        self._start_next_task()

    def _on_full_speed_render(self):
        """全速渲染剩余帧 - 渲染所有优先帧完成状态的剩余帧"""
        self._log("开始全速渲染剩余帧", "INFO")
        
        # 禁用按钮防止重复点击
        self._full_speed_btn.setEnabled(False)
        
        # 分布式模式：将暂存的普通帧加入队列
        if self._config_manager.get_dist_render_enabled() and hasattr(self, '_dist_server') and self._dist_server:
            dispatched_ids = []
            # 先尝试从内存中的 _pending_normal_frames 分发
            for task_id in list(self._dist_server._pending_normal_frames.keys()):
                if self._dist_server.dispatch_pending_frames(task_id):
                    dispatched_ids.append(task_id)
            
            # 如果内存中没有，从 file_list.json 恢复（软件重启后恢复）
            if not dispatched_ids:
                for task_id, info in self._file_info.items():
                    if info.get('status') != RenderStatus.PRIORITY_COMPLETED or not info.get('remaining_frames'):
                        continue
                    remaining = list(info['remaining_frames'])
                    file_path = info['file_path']
                    
                    # 获取环境变量（文件自定义 > 预设 > 全局）
                    file_preset_name = self._config_manager.get_file_preset(task_id)
                    file_preset = self._config_manager.get_preset(file_preset_name) if file_preset_name else None
                    task_env_vars = self._custom_env_vars
                    if info.get('use_custom_env_vars', False) and info.get('custom_env_vars'):
                        task_env_vars = info['custom_env_vars']
                    elif file_preset and file_preset.get('env_vars'):
                        task_env_vars = file_preset['env_vars']
                    
                    # 剩余帧按层归属：持久化的 remaining_frames 是不分层的帧号列表，
                    # 这里按各层帧范围反推，归属不明的帧退回第一层；已完成打勾的层跳过
                    completed_layers = set(info.get('completed_layers') or [])
                    layers = [l for l in info.get('layers', [])
                              if l and l not in completed_layers]
                    if not layers:
                        self._finalize_dist_all_layers_completed(task_id, info)
                        continue
                    layer_frames = info.get('layer_frames', {}) or {}
                    pending_layers = []
                    if len(layers) > 1:
                        buckets = {l: [] for l in layers}
                        unknown = []
                        for f in remaining:
                            matched = []
                            for l in layers:
                                fi = layer_frames.get(l, {}) or {}
                                try:
                                    sf = int(float(fi.get('start_frame')))
                                    ef = int(float(fi.get('end_frame')))
                                except (TypeError, ValueError):
                                    continue
                                if sf <= f <= ef:
                                    matched.append(l)
                            if len(matched) == 1:
                                buckets[matched[0]].append(f)
                            else:
                                unknown.append(f)
                        if unknown:
                            self._log(f"任务 {task_id} 有 {len(unknown)} 个剩余帧无法确定所属层，归到第一层 {layers[0]}", "WARNING")
                            buckets[layers[0]].extend(unknown)
                        pending_layers = [(l, sorted(v)) for l, v in buckets.items() if v]
                    if not pending_layers:
                        pending_layers = [(layers[0] if layers else '', sorted(remaining))]
                    
                    # 构建 ref_task（字段要和 _split_task_to_frames 暂存的一致）
                    ref_info = {
                        'task_id': task_id, 'file_name': task_id,
                        'file_path': file_path,
                        'maya_exe': self._maya_combo.currentData() if hasattr(self, '_maya_combo') else '',
                        'layer_name': pending_layers[0][0],
                        'output_path': self._get_file_output_path(task_id),
                        'renderer': info.get('renderer', ''),
                        'output_format': info.get('output_format', 'png'),
                        'name_format': '', 'project_path': info.get('project_path', ''),
                        'gpu_accel': info.get('gpu_accel', False),
                        'gpu_device': info.get('gpu_device', ''),
                        'thread_count': info.get('thread_count', 0),
                        'plugins': info.get('plugins', []),
                        'env_vars': task_env_vars,
                        'timeout': info.get('timeout', 86400),
                        'preset_path': self._config_manager.get_dist_preset_path(),
                        'skip_existing_frames': info.get('skip_existing_frames', False),
                        'clean_env': self._clean_env_check.isChecked(),
                        'render_layer_mode': info.get('render_layer_mode', ''),
                        'override_resolution': self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False,
                        'resolution_width': self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920,
                        'resolution_height': self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080,
                        'override_format': self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False,
                        'override_name': self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False,
                        'concurrent_frames': self._config_manager.get_dist_concurrent_frames(),
                        'pending_layers': pending_layers,
                    }
                    
                    with self._dist_server.lock:
                        self._dist_server._pending_normal_frames[task_id] = (sorted(remaining), ref_info)
                        self._dist_server._priority_completed_ids.add(task_id)
                    
                    if self._dist_server.dispatch_pending_frames(task_id):
                        dispatched_ids.append(task_id)
            
            for task_id in dispatched_ids:
                # 记录待完成的 task_id，供完成判定使用
                if not hasattr(self, '_dist_pending_task_ids'):
                    self._dist_pending_task_ids = set()
                self._dist_pending_task_ids.add(task_id)
                # 清除优先帧完成状态
                if task_id in self._file_info:
                    info = self._file_info[task_id]
                    info['status'] = RenderStatus.PENDING
                    info.pop('remaining_frames', None)
                    # 更新 UI
                    for i in range(self._file_tree.topLevelItemCount()):
                        file_item = self._file_tree.topLevelItem(i)
                        item_task_id = file_item.data(0, Qt.UserRole)
                        if item_task_id == task_id or file_item.text(1) == task_id or file_item.text(1).startswith(task_id + ' ['):
                            file_item.setText(0, RenderStatus.PENDING)
                            file_item.setForeground(0, UIHelper.get_status_color(RenderStatus.PENDING))
                            break
            if not dispatched_ids:
                self._log("没有需要分发的剩余帧", "WARNING")
                self._full_speed_btn.setEnabled(True)
            return
        
        # 非分布式模式
        
        # 获取当前选中的文件
        selected_files = self._get_selected_file_names()
        
        # 收集优先帧完成状态的任务
        self._full_speed_task_queue = []
        for task_id, info in self._file_info.items():
            if info.get('status') == RenderStatus.PRIORITY_COMPLETED and info.get('remaining_frames'):
                # 如果有选中文件，只渲染选中的；否则渲染所有
                if not selected_files or task_id in selected_files:
                    self._full_speed_task_queue.append(task_id)
        
        if not self._full_speed_task_queue:
            if selected_files:
                self._log("选中的文件中没有优先帧完成的任务需要渲染剩余帧", "INFO")
            else:
                self._log("没有优先帧完成的任务需要渲染剩余帧", "INFO")
            self._full_speed_btn.setEnabled(True)
            return
        
        self._log(f"将渲染 {len(self._full_speed_task_queue)} 个任务的剩余帧: {self._full_speed_task_queue}", "INFO")
        
        # 标记渲染状态
        self._is_rendering = True
        self._is_paused = False
        self._full_speed_mode = True
        self._task_stop_reason.clear()
        
        # 启用暂停/停止按钮
        self._pause_btn.setEnabled(True)
        self._stop_btn.setEnabled(True)
        
        # 直接开始渲染第一个优先帧完成任务的剩余帧
        self._render_priority_remaining_frames(self._full_speed_task_queue[0], self._full_speed_task_queue[1:])

    def _render_priority_remaining_frames(self, task_id: str, remaining_tasks: list):
        """渲染优先帧完成任务的剩余帧"""
        if task_id not in self._file_info:
            self._log(f"任务 {task_id} 不存在，跳过", "WARNING")
            if remaining_tasks:
                self._render_priority_remaining_frames(remaining_tasks[0], remaining_tasks[1:])
            else:
                self._full_speed_mode = False
                self._log("所有优先帧剩余帧渲染完成", "INFO")
                self._on_all_rendering_completed()
            return
        
        info = self._file_info[task_id]
        remaining_frames = info.get('remaining_frames', [])
        
        if not remaining_frames:
            if remaining_tasks:
                self._render_priority_remaining_frames(remaining_tasks[0], remaining_tasks[1:])
            else:
                self._full_speed_mode = False
                self._log("所有优先帧剩余帧渲染完成", "INFO")
                self._on_all_rendering_completed()
            return
        
        # 确保全速渲染过程中暂停/停止按钮保持启用
        self._pause_btn.setEnabled(True)
        self._stop_btn.setEnabled(True)
        
        self._log(f"渲染任务 {task_id} 的剩余帧: {remaining_frames}", "INFO")
        self._current_file_label.setText(f"全速渲染剩余帧: {task_id}")
        
        # 调用 _start_single_task_with_remaining_frames 来渲染剩余帧
        self._start_single_task_with_remaining_frames(task_id, remaining_frames, full_speed_mode=True)

    def _on_single_task_finished(self, success: bool, message: str, task_id: str = None):
        """任务完成回调"""
        if task_id is None:
            task_id = self._current_task_id
        
        # 从 _task_stop_reason 获取停止原因，若无则为正常完成
        stop_reason = self._task_stop_reason.pop(task_id, None)
        
        # 分帧子任务：单独聚合处理，不走整段渲染的完成逻辑
        if task_id in self._split_units or task_id in self._split_stale_units:
            parent_id = self._split_units.pop(task_id, None)
            self._split_stale_units.discard(task_id)
            spec = self._split_unit_specs.pop(task_id, None)
            task = self._render_tasks.get(task_id)
            if task is not None:
                if task.isRunning():
                    task.wait(3000)
                if self._render_tasks.get(task_id) is task:
                    del self._render_tasks[task_id]
            if stop_reason == 'pause':
                # 暂停处理已把运行中的分帧任务迁移到新 key；这里仅处理极端竞态残留
                state = self._split_parents.get(parent_id) if parent_id else None
                if state is not None and spec is not None and task_id in state.get('running', {}):
                    self._requeue_split_spec(parent_id, spec, state, task_id)
            if stop_reason == 'task_pause':
                # 右键暂停单个分帧镜头：只清理该帧任务，不回写失败或完成
                state = self._split_parents.get(parent_id) if parent_id else None
                if state is not None:
                    state['running'].pop(task_id, None)
                    state['progress'].pop(task_id, None)
                    if state.get('paused') and not state.get('running'):
                        self._cleanup_split_parent(parent_id)
                if self._is_rendering and not self._is_paused:
                    self._start_next_task()
                return
            if stop_reason in ('pause', 'stop') or parent_id is None:
                if self._is_rendering and not self._is_paused:
                    self._start_next_task()
            else:
                self._on_split_unit_finished(parent_id, task_id, success, message, stop_reason)
            return

        if stop_reason == 'pause' and not self._is_paused:
            # 全局暂停后已恢复：忽略旧任务的迟到回调，避免覆盖或误删同 task_id 的新任务
            return

        if task_id and task_id in self._render_tasks:
            task = self._render_tasks[task_id]
            if task.isRunning():
                task.wait(3000)
            del self._render_tasks[task_id]

        if task_id:
            # 如果是优先帧完成（已通过 _on_priority_frames_completed 处理），只清除标记
            if task_id in self._priority_completed_tasks:
                self._priority_completed_tasks.remove(task_id)
                return
            
            # 计算渲染耗时
            render_duration = ""
            if self._render_start_time > 0:
                elapsed = time.time() - self._render_start_time
                hours = int(elapsed // 3600)
                minutes = int((elapsed % 3600) // 60)
                seconds = int(elapsed % 60)
                if hours > 0:
                    render_duration = f"{hours}小时{minutes}分{seconds}秒"
                elif minutes > 0:
                    render_duration = f"{minutes}分{seconds}秒"
                else:
                    render_duration = f"{seconds}秒"
            
            timestamp = self._get_current_time()
            
            # 根据停止原因确定最终状态
            if stop_reason in ('pause', 'task_pause'):
                status = '已停止'
            elif stop_reason == 'stop':
                status = '已停止'
            elif success:
                status = '完成'
                self._completed_tasks.append(task_id)
            else:
                status = '失败'
            
            if task_id in self._file_info:
                self._file_list_manager.set_render_status(task_id, status, message, timestamp, render_duration)
                # 更新内存状态
                self._file_info[task_id]['status'] = status
                
                # 只有真正完成时才清除优先帧完成状态
                if success and self._file_info[task_id].get('remaining_frames'):
                    self._file_list_manager.clear_priority_frames_completed(task_id)
                    self._file_info[task_id].pop('remaining_frames', None)
                    self._log(f"已清除优先帧完成状态: {task_id}", "INFO")
            
            self._task_history_manager.add_history(task_id, status, timestamp, message, 
                self._get_file_output_path(task_id), 
                self._file_info.get(task_id, {}).get('file_path', ''), 
                render_duration)
            
            if stop_reason in ('pause', 'task_pause'):
                self._log(f"任务 {task_id} 已暂停", "INFO")
            elif stop_reason == 'stop':
                pass  # _on_stop_render 已统一输出日志
            elif success:
                self._log(f"任务 {task_id} 渲染完成", "SUCCESS")
            else:
                self._log(f"任务 {task_id} 渲染失败: {message}", "ERROR")

        # 控制流程：根据停止原因决定后续动作
        if stop_reason == 'pause':
            # 全局暂停：等待用户点继续
            if self._is_rendering and not self._is_paused:
                # 旧任务在恢复之后才退出回调，补一次调度避免并行槽位空等
                self._start_next_task()
        elif stop_reason == 'stop':
            # 全局停止：_on_stop_render 已处理 UI 重置，此处跳过
            pass
        elif stop_reason == 'task_pause':
            # 右键暂停：继续处理下一个任务
            self._start_next_task()
        elif self._is_rendering:
            # 正常完成或失败：继续下一个任务
            self._start_next_task()

    def _on_task_completed(self):
        self._current_task_index += 1
        if self._current_task_index < len(self._task_queue):
            self._start_next_task()
        else:
            self._on_all_rendering_completed()

    def _on_all_rendering_completed(self):
        if self._split_units or self._split_unit_queue or self._split_parents:
            return
        self._is_rendering = False
        self._current_task_id = None
        self._full_speed_mode = False
        self._split_stale_units.clear()
        self._paused_normal_tasks = []

        self._start_btn.setEnabled(True)
        self._pause_btn.setEnabled(False)
        self._pause_btn.setText("暂停")
        self._stop_btn.setEnabled(False)

        # 检查是否有优先帧完成的任务，如果有则启用全速渲染按钮
        has_priority_completed = any(
            info.get('status') == RenderStatus.PRIORITY_COMPLETED 
            for info in self._file_info.values()
        )
        if has_priority_completed:
            self._full_speed_btn.setEnabled(True)
        else:
            self._full_speed_btn.setEnabled(False)

        self._current_file_label.setText("当前文件: 无")
        self._progress_bar.setValue(100)
        self._progress_label.setText("100%")
        self._frame_progress_label.setText("当前帧: --")

        # 渲染完成通知
        if self._notify_sound_check.isChecked() or self._notify_alert_check.isChecked():
            completed = sum(1 for task_id in self._session_tasks if self._file_info[task_id].get('status') == RenderStatus.COMPLETED)
            failed = sum(1 for task_id in self._session_tasks if self._file_info[task_id].get('status') == RenderStatus.FAILED)

            if self._notify_sound_check.isChecked():
                try:
                    winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)
                except Exception:
                    winsound.Beep(800, 300)

            if self._notify_alert_check.isChecked():
                try:
                    msg_title = "渲染完成"
                    msg_body = f"所有渲染任务已完成！\n成功: {completed} 个  |  失败: {failed} 个"
                    self._tray_icon.showMessage(
                        msg_title,
                        msg_body,
                        QSystemTrayIcon.Information,
                        5000
                    )
                except Exception:
                    try:
                        import subprocess
                        ps_script = f'''
                        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
                        $template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
                        $textNodes = $template.GetElementsByTagName("text")
                        $textNodes.Item(0).AppendChild($template.CreateTextNode("{msg_title}")) > $null
                        $textNodes.Item(1).AppendChild($template.CreateTextNode("{msg_body}")) > $null
                        $toast = [Windows.UI.Notifications.ToastNotification]::new($template)
                        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Maya批量渲染").Show($toast)
                        '''
                        # 不加 CREATE_NO_WINDOW 的话，每发一次通知都会闪一个 powershell 黑框
                        subprocess.run(["powershell", "-Command", ps_script], capture_output=True,
                                       timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
                    except Exception:
                        pass

        # 检查是否启用关机电脑功能
        if self._shutdown_timeout_check.isChecked():
            try:
                shutdown_minutes = int(self._shutdown_timeout_edit.text())
            except ValueError:
                shutdown_minutes = 0
            if shutdown_minutes > 0:
                shutdown_seconds = shutdown_minutes * 60
                self._log(f"将在 {shutdown_minutes} 分钟后关机电脑...", "WARNING")
                import subprocess
                subprocess.Popen(
                    f'shutdown /s /f /t {shutdown_seconds}',
                    shell=True,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )

    def _on_pause_render(self):
        if not self._is_rendering:
            return

        # 分布式渲染模式
        if self._config_manager.get_dist_render_enabled():
            if self._is_paused:
                # 恢复渲染
                self._is_paused = False
                self._pause_btn.setText("暂停")
                if hasattr(self, '_dist_server') and self._dist_server:
                    self._dist_server.resume_all_tasks()
                self._log("分布式渲染已恢复", "INFO")
            else:
                # 暂停渲染
                if hasattr(self, '_dist_server') and self._dist_server:
                    self._dist_server.pause_all_tasks()
                self._pause_btn.setText("继续")
                self._is_paused = True
                self._log("分布式渲染已暂停", "WARNING")
            return

        if self._is_paused:
            # ========== 继续渲染 ==========
            self._is_paused = False
            self._pause_btn.setText("暂停")
            
            # 全速模式下：继续渲染当前任务的剩余帧
            if self._full_speed_mode and self._current_task_id:
                task_id = self._current_task_id
                if task_id in self._file_info:
                    remaining_frames = self._file_info[task_id].get('remaining_frames', [])
                    if remaining_frames:
                        self._log(f"继续全速渲染: {task_id}", "INFO")
                        self._update_task_status(task_id, RenderStatus.RENDERING)
                        self._render_priority_remaining_frames(task_id, [])
                    else:
                        self._log(f"任务 {task_id} 没有剩余帧，继续下一个", "INFO")
                        self._on_full_speed_render()
                else:
                    self._on_full_speed_render()
            else:
                # 普通模式：恢复被暂停的任务
                for tid in list(self._paused_normal_tasks):
                    old_task = self._render_tasks.get(tid)
                    if old_task is not None:
                        if old_task.isRunning():
                            old_task.wait(3000)
                        if self._render_tasks.get(tid) is old_task:
                            del self._render_tasks[tid]
                if self._split_parents:
                    for pid in list(self._split_parents.keys()):
                        self._update_task_status(pid, RenderStatus.RENDERING)
                        self._refresh_split_parent_display(pid)
                self._start_next_task()
        else:
            # ========== 暂停渲染 ==========
            # 标记所有运行中任务的停止原因为 'pause'
            self._paused_normal_tasks = []
            for fn, task in list(self._render_tasks.items()):
                self._task_stop_reason[fn] = 'pause'
                if fn in self._split_units:
                    # 分帧子任务：换新 key 重新入队，恢复后整块重跑
                    parent_id = self._split_units.pop(fn)
                    spec = self._split_unit_specs.pop(fn, None)
                    state = self._split_parents.get(parent_id)
                    if state is not None and spec is not None:
                        self._requeue_split_spec(parent_id, spec, state, fn)
                        self._split_stale_units.add(fn)
                elif fn not in self._paused_normal_tasks:
                    if fn in self._split_stale_units:
                        # 已重新入队的旧分帧任务：只等它退出，不要当成整段任务恢复
                        pass
                    else:
                        # 被全局暂停的整段渲染任务，恢复时优先重跑
                        self._paused_normal_tasks.append(fn)
                task.stop()
            
            self._pause_btn.setText("继续")
            self._is_paused = True
            self._log("渲染已暂停", "WARNING")

    def _on_stop_render(self):
        if not self._is_rendering:
            return

        reply = QMessageBox.question(
            self, "确认停止",
            "确定要停止所有渲染任务吗？",
            QMessageBox.Yes | QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        # 分布式渲染模式
        if self._config_manager.get_dist_render_enabled():
            if hasattr(self, '_dist_server') and self._dist_server:
                self._dist_server.stop_all_tasks()
            
            self._is_rendering = False
            self._is_paused = False
            self._full_speed_mode = False
            self._current_task_id = None
            self._dist_pending_task_ids = set()
            
            # 根据当前渲染情况立即更新任务状态
            for task_id, info in self._file_info.items():
                status = info.get('status')
                if status == RenderStatus.RENDERING:
                    # 正在渲染的任务标记为已停止
                    info['status'] = RenderStatus.STOPPED
                    self._update_task_status(task_id, RenderStatus.STOPPED)
                    # 保存到 file_list.json（使用 task_id）
                    self._file_list_manager.set_render_status(task_id, RenderStatus.STOPPED, '', self._get_current_time(), '')
                    self._file_list_manager.clear_priority_frames_completed(task_id)
                elif status == RenderStatus.PRIORITY_COMPLETED:
                    # 优先帧完成的任务保持状态不变
                    pass
                # 已完成的任务（COMPLETED）保持状态不变
            
            self._update_ui_after_stop()
            self._log("分布式渲染任务已停止", "WARNING")
            return

        # ========== 停止所有渲染 ==========
        # 标记所有运行中任务的停止原因为 'stop'
        for fn, task in self._render_tasks.items():
            self._task_stop_reason[fn] = 'stop'
            try:
                task.stop()
            except Exception as e:
                self._log(f"停止任务时出错: {e}", "WARNING")

        self._is_rendering = False
        self._is_paused = False
        self._full_speed_mode = False
        self._current_task_id = None

        # 清理分帧渲染队列（运行中的帧任务由 finished 回调自行清理）
        for spec in self._split_unit_queue:
            key = spec.get('key')
            self._split_units.pop(key, None)
            self._split_unit_specs.pop(key, None)
        self._split_unit_queue = []
        self._split_parents.clear()
        self._paused_normal_tasks = []

        # 停止分布式渲染
        if self._config_manager.get_dist_render_enabled():
            self._stop_dist_render_service()

        # 将未完成的任务状态重置为等待中（已完成的任务保持不变）
        for task_id in self._task_queue:
            if task_id in self._file_info and task_id not in self._completed_tasks:
                self._file_info[task_id]['status'] = RenderStatus.PENDING
                self._update_task_status(task_id, RenderStatus.PENDING)

        self._update_ui_after_stop()
        self._log("所有渲染任务已停止", "WARNING")

        # 取消已计划的关机
        try:
            import subprocess
            subprocess.Popen(
                'shutdown /a',
                shell=True,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
        except Exception:
            pass

    def _on_layer_changed(self, layer_name: str, current: int, total: int):
        self._current_file_label.setText("当前文件: {} ({}/{}) - 层: {} ({}/{})".format(
            self._current_task_id, self._current_task_index + 1, len(self._task_queue),
            layer_name, current + 1, total))

    def _on_show_task_history(self):
        # 检查是否已有任务历史对话框存在且有效
        if hasattr(self, '_history_dialog') and self._history_dialog:
            try:
                if self._history_dialog.isVisible():
                    self._history_dialog.activateWindow()
                    return
            except RuntimeError:
                # C++对象已被删除，清除无效引用
                self._history_dialog = None
        
        from PyQt5.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox, QLabel, QLineEdit, QDateEdit, QCalendarWidget
        from PyQt5.QtCore import QDate, Qt, QObject, QEvent
        from PyQt5.QtGui import QColor, QTextCharFormat

        dialog = QDialog(self)
        self._history_dialog = dialog  # 保存对话框引用
        dialog.setWindowTitle("任务历史记录")
        dialog.resize(1100, 600)
        
        main_layout = QVBoxLayout(dialog)
        
        # 设置日历控件的全局样式
        dialog.setStyleSheet(
            dialog.styleSheet() +
            "QCalendarWidget { background-color: #2b2b2b; color: #ffffff; }"
            "QCalendarWidget QToolButton { background-color: #3c3c3c; color: #ffffff; border: none; padding: 4px; }"
            "QCalendarWidget QToolButton:hover { background-color: #4a4a4a; }"
            "QCalendarWidget QMenu { background-color: #3c3c3c; color: #ffffff; }"
            "QCalendarWidget QSpinBox { background-color: #3c3c3c; color: #ffffff; }"
            "QCalendarWidget QWidget#qt_calendar_navigationbar { background-color: #3c3c3c; border: none; }"
            "QCalendarWidget QAbstractItemView:enabled { background-color: #2b2b2b; color: #ffffff; selection-background-color: #0d47a1; selection-color: #ffffff; }"
            "QCalendarWidget QTableView { background-color: #2b2b2b; alternate-background-color: #2b2b2b; gridline-color: #3c3c3c; color: #ffffff; }"
            "QCalendarWidget QTableView QHeaderView { background-color: #808080; color: #ffffff; }"
            "QCalendarWidget QTableView QHeaderView::section { background-color: #808080; color: #ffffff; border: 1px solid #555555; padding: 4px; font-weight: bold; }"
            "QCalendarWidget QTableView::item { background-color: #2b2b2b; color: #ffffff; border: none; padding: 2px; }"
            "QCalendarWidget QTableView::item:selected { background-color: #0d47a1; color: #ffffff; }"
            "QCalendarWidget QTableView::item:alternate { background-color: #2b2b2b; color: #ffffff; }"
            "QCalendarWidget QTableView::item:disabled { color: #666666; }"
            "QCalendarWidget QWidget { background-color: #2b2b2b; color: #ffffff; }"
        )
        
        # 获取所有有渲染记录的日期
        history = self._task_history_manager.get_history()
        dates_with_history = set()
        for info in history.values():
            timestamp = info.get('timestamp', '')
            if timestamp:
                try:
                    date_str = timestamp.split(' ')[0]
                    date = QDate.fromString(date_str, "yyyy-MM-dd")
                    if date.isValid():
                        dates_with_history.add(date)
                except:
                    pass
        
        # 筛选区域
        filter_layout = QHBoxLayout()
        
        # 日期筛选
        filter_layout.addWidget(QLabel("日期范围:"))
        self._history_start_date = QDateEdit()
        self._history_start_date.setCalendarPopup(True)
        self._history_start_date.setDate(QDate.currentDate().addDays(-7))
        self._history_start_date.setDisplayFormat("yyyy-MM-dd")
        self._history_start_date.setMinimumWidth(120)
        self._history_start_date.setStyleSheet(
            "QDateEdit { background-color: #2b2b2b; color: #ffffff; border: 1px solid #555555; padding: 2px; }"
            "QDateEdit::drop-down { background-color: #3c3c3c; border: 1px solid #555555; }"
            "QDateEdit::down-arrow { image: none; border: none; }"
        )
        filter_layout.addWidget(self._history_start_date)
        
        filter_layout.addWidget(QLabel("至"))
        self._history_end_date = QDateEdit()
        self._history_end_date.setCalendarPopup(True)
        self._history_end_date.setDate(QDate.currentDate())
        self._history_end_date.setDisplayFormat("yyyy-MM-dd")
        self._history_end_date.setMinimumWidth(120)
        self._history_end_date.setStyleSheet(
            "QDateEdit { background-color: #2b2b2b; color: #ffffff; border: 1px solid #555555; padding: 2px; }"
            "QDateEdit::drop-down { background-color: #3c3c3c; border: 1px solid #555555; }"
            "QDateEdit::down-arrow { image: none; border: none; }"
        )
        filter_layout.addWidget(self._history_end_date)
        
        # 标记日历上有记录的日期
        def mark_dates_on_calendar(date_edit):
            cal = date_edit.calendarWidget()
            if cal:
                fmt = QTextCharFormat()
                fmt.setBackground(QColor("#ff9800"))
                fmt.setForeground(QColor("#ffffff"))
                for date in dates_with_history:
                    cal.setDateTextFormat(date, fmt)
        
        # 使用事件过滤器在日历弹出时标记
        class CalendarMarkFilter(QObject):
            def __init__(self, dates):
                super().__init__()
                self.dates = dates
                self.marked_ids = set()
            
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Show and isinstance(obj, QCalendarWidget):
                    obj_id = id(obj)
                    if obj_id not in self.marked_ids:
                        fmt = QTextCharFormat()
                        fmt.setBackground(QColor("#ff9800"))
                        fmt.setForeground(QColor("#ffffff"))
                        for date in self.dates:
                            obj.setDateTextFormat(date, fmt)
                        self.marked_ids.add(obj_id)
                return False
        
        calendar_filter = CalendarMarkFilter(dates_with_history)
        from PyQt5.QtWidgets import QApplication
        QApplication.instance().installEventFilter(calendar_filter)
        
        # 同时立即标记（处理日历控件已存在的情况）
        mark_dates_on_calendar(self._history_start_date)
        mark_dates_on_calendar(self._history_end_date)
        
        filter_layout.addSpacing(20)
        
        # 搜索框
        filter_layout.addWidget(QLabel("搜索:"))
        self._history_search_edit = QLineEdit()
        self._history_search_edit.setPlaceholderText("输入文件名或镜头名搜索...")
        self._history_search_edit.setMinimumWidth(200)
        filter_layout.addWidget(self._history_search_edit, 1)
        
        # 筛选按钮
        filter_btn = QPushButton("筛选")
        reset_btn = QPushButton("重置")
        filter_layout.addWidget(filter_btn)
        filter_layout.addWidget(reset_btn)
        
        main_layout.addLayout(filter_layout)

        table = QTableWidget()
        table.setColumnCount(8)
        table.setHorizontalHeaderLabels(["文件名", "状态", "开始时间", "结束时间", "渲染时间", "文件路径", "输出路径", "信息"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Interactive)
        table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Interactive)
        table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Interactive)
        table.setColumnWidth(5, 250)
        table.setColumnWidth(6, 250)
        table.setColumnWidth(7, 250)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        def get_filtered_history():
            """获取筛选后的历史记录（按时间戳倒序排列）"""
            history = self._task_history_manager.get_history()
            filtered = {}
            
            start_date = self._history_start_date.date()
            end_date = self._history_end_date.date()
            search_text = self._history_search_edit.text().strip().lower()
            
            for task_id, info in history.items():
                # 日期筛选
                timestamp = info.get('timestamp', '')
                if timestamp:
                    try:
                        record_date = QDate.fromString(timestamp.split(' ')[0], "yyyy-MM-dd")
                        if record_date < start_date or record_date > end_date:
                            continue
                    except:
                        pass
                
                # 搜索筛选
                if search_text:
                    if search_text not in task_id.lower() and search_text not in info.get('file_path', '').lower() and search_text not in info.get('message', '').lower():
                        continue
                
                filtered[task_id] = info
            
            # 按时间戳倒序排列（最新的在前）
            sorted_history = dict(sorted(
                filtered.items(),
                key=lambda x: x[1].get('timestamp', ''),
                reverse=True
            ))
            
            return sorted_history

        def refresh_table():
            """刷新表格显示"""
            table.setRowCount(0)
            row = 0
            for task_id, info in get_filtered_history().items():
                table.insertRow(row)
                table.setItem(row, 0, QTableWidgetItem(task_id))

                status_item = QTableWidgetItem(info['status'])
                if info['status'] == '完成':
                    status_item.setForeground(Qt.green)
                elif info['status'] == RenderStatus.PRIORITY_COMPLETED:
                    status_item.setForeground(QColor('#FF9800'))  # 橙色
                else:
                    status_item.setForeground(Qt.red)
                table.setItem(row, 1, status_item)

                start_time = info.get('render_start_time', '')
                start_item = QTableWidgetItem(start_time)
                if start_time:
                    start_item.setForeground(QColor('#4FC3F7'))
                table.setItem(row, 2, start_item)

                table.setItem(row, 3, QTableWidgetItem(info.get('timestamp', '')))
                
                render_duration = info.get('render_duration', '')
                duration_item = QTableWidgetItem(render_duration)
                if render_duration:
                    duration_item.setForeground(Qt.cyan)
                table.setItem(row, 4, duration_item)
                
                file_path = info.get('file_path', '')
                file_path_item = QTableWidgetItem(file_path)
                file_path_item.setToolTip(file_path)
                table.setItem(row, 5, file_path_item)
                
                output_path = info.get('output_path', '')
                output_item = QTableWidgetItem(output_path)
                output_item.setToolTip(output_path)
                table.setItem(row, 6, output_item)
                
                table.setItem(row, 7, QTableWidgetItem(info.get('message', '')))
                row += 1

        main_layout.addWidget(table, 1)

        btn_layout = QHBoxLayout()
        
        # 清除选中按钮
        clear_selected_btn = QPushButton("清除选中")
        # 清除完成按钮
        clear_completed_btn = QPushButton("清除完成")
        # 清除失败按钮
        clear_failed_btn = QPushButton("清除失败")
        # 清空记录按钮（保留原有功能）
        clear_btn = QPushButton("清空记录")
        # 重新渲染按钮
        rerender_btn = QPushButton("重新渲染")
        rerender_btn.setStyleSheet("QPushButton { background-color: #2e7d32; color: white; font-weight: bold; } QPushButton:hover { background-color: #4caf50; }")
        # 打开文件按钮
        open_file_btn = QPushButton("打开文件")
        # 打开输出路径按钮
        open_path_btn = QPushButton("打开输出路径")
        close_btn = QPushButton("关闭")

        def rerender_selected():
            """将选中的历史记录重新添加到渲染列表"""
            try:
                selected_items = table.selectedItems()
                if not selected_items:
                    QMessageBox.information(dialog, "提示", "请先选中要重新渲染的记录")
                    return
                
                selected_rows = sorted(set(item.row() for item in selected_items))
                
                added_count = 0
                skipped_count = 0
                
                for row in selected_rows:
                    try:
                        file_path_item = table.item(row, 5)
                        if file_path_item is None:
                            skipped_count += 1
                            continue
                        
                        file_path = file_path_item.text()
                        if not file_path:
                            skipped_count += 1
                            continue
                        
                        if not os.path.exists(file_path):
                            self._log(f"文件不存在，跳过: {file_path}", "WARNING")
                            skipped_count += 1
                            continue
                        
                        task_id = os.path.basename(file_path)
                        
                        # 检查文件是否已在渲染列表中
                        already_exists = False
                        for existing_task_id, info in self._file_info.items():
                            if info['file_path'] == file_path:
                                already_exists = True
                                break
                        
                        if already_exists:
                            self._log(f"文件已在渲染列表中，跳过: {task_id}", "WARNING")
                            skipped_count += 1
                            continue
                        
                        # 添加文件到渲染列表
                        self._add_file_to_table(file_path)
                        added_count += 1
                    except Exception as e:
                        self._log(f"处理第 {row} 行时出错: {e}", "ERROR")
                        skipped_count += 1
                        continue
                
                if added_count > 0:
                    self._log(f"已从历史记录添加 {added_count} 个文件到渲染列表", "SUCCESS")
                
                if skipped_count > 0:
                    QMessageBox.information(dialog, "提示", f"已添加 {added_count} 个文件，跳过 {skipped_count} 个文件")
                else:
                    QMessageBox.information(dialog, "提示", f"已成功添加 {added_count} 个文件到渲染列表")
            except RuntimeError:
                QMessageBox.information(dialog, "提示", "对话框已关闭，请重新打开任务历史")
                return

        def clear_selected():
            """清除选中的记录"""
            selected_items = table.selectedItems()
            if not selected_items:
                QMessageBox.information(dialog, "提示", "请先选中要删除的记录")
                return
            
            selected_rows = sorted(set(item.row() for item in selected_items), reverse=True)
            
            count = 0
            for row in selected_rows:
                item = table.item(row, 0)
                if item is not None:
                    task_id = item.text()
                    self._task_history_manager.remove_history(task_id)
                    if task_id in self._completed_tasks:
                        self._completed_tasks.remove(task_id)
                    count += 1
            
            table.clearSelection()
            refresh_table()
            self._log(f"已删除 {count} 条选中的任务历史记录", "INFO")

        def clear_by_status(status):
            """按状态清除记录"""
            history = get_filtered_history()
            count = sum(1 for info in history.values() if info['status'] == status)
            if count == 0:
                status_text = "完成" if status == "完成" else "失败"
                QMessageBox.information(dialog, "提示", f"没有{status_text}的记录")
                return
            
            status_text = "完成" if status == "完成" else "失败"
            for task_id, info in list(history.items()):
                if info['status'] == status:
                    self._task_history_manager.remove_history(task_id)
                    if task_id in self._completed_tasks:
                        self._completed_tasks.remove(task_id)
            refresh_table()

        def clear_history():
            """清空所有记录"""
            self._task_history_manager.clear_history()
            self._completed_tasks.clear()
            table.setRowCount(0)

        def open_file_location():
            """打开选中记录对应的文件所在目录"""
            selected_items = table.selectedItems()
            if not selected_items:
                QMessageBox.information(dialog, "提示", "请先选中要打开的记录")
                return
            
            selected_rows = sorted(set(item.row() for item in selected_items))
            row = selected_rows[0]
            
            file_path_item = table.item(row, 5)
            if file_path_item is None:
                QMessageBox.information(dialog, "提示", "该记录没有文件路径")
                return
            
            file_path = file_path_item.text()
            
            if file_path and os.path.exists(file_path):
                os.startfile(os.path.dirname(file_path))
            elif file_path:
                QMessageBox.warning(dialog, "错误", f"文件不存在: {file_path}")
            else:
                QMessageBox.information(dialog, "提示", "该记录没有文件路径")

        def open_output_path():
            """打开选中记录对应的输出路径"""
            selected_items = table.selectedItems()
            if not selected_items:
                QMessageBox.information(dialog, "提示", "请先选中要打开的记录")
                return
            
            selected_rows = sorted(set(item.row() for item in selected_items))
            row = selected_rows[0]
            
            output_path_item = table.item(row, 6)
            if output_path_item is None:
                QMessageBox.information(dialog, "提示", "该记录没有输出路径")
                return
            
            output_path = output_path_item.text()
            
            if output_path and os.path.exists(output_path):
                os.startfile(output_path)
            elif output_path:
                try:
                    os.makedirs(output_path, exist_ok=True)
                    os.startfile(output_path)
                except Exception as e:
                    QMessageBox.warning(dialog, "错误", f"无法打开输出目录: {str(e)}")
            else:
                QMessageBox.information(dialog, "提示", "该记录没有输出路径")

        clear_selected_btn.clicked.connect(clear_selected)
        clear_completed_btn.clicked.connect(lambda: clear_by_status("完成"))
        clear_failed_btn.clicked.connect(lambda: clear_by_status("失败"))
        clear_btn.clicked.connect(clear_history)
        rerender_btn.clicked.connect(rerender_selected)
        open_file_btn.clicked.connect(open_file_location)
        open_path_btn.clicked.connect(open_output_path)
        close_btn.clicked.connect(dialog.accept)
        filter_btn.clicked.connect(refresh_table)
        reset_btn.clicked.connect(lambda: (self._history_start_date.setDate(QDate.currentDate().addDays(-7)), self._history_end_date.setDate(QDate.currentDate()), self._history_search_edit.clear(), refresh_table()))
        self._history_search_edit.textChanged.connect(refresh_table)

        btn_layout.addWidget(rerender_btn)
        btn_layout.addWidget(clear_selected_btn)
        btn_layout.addWidget(clear_completed_btn)
        btn_layout.addWidget(clear_failed_btn)
        btn_layout.addWidget(clear_btn)
        btn_layout.addWidget(open_file_btn)
        btn_layout.addWidget(open_path_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        main_layout.addLayout(btn_layout)

        # 设置为非模态窗口，允许在主窗口继续操作
        dialog.setModal(False)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        
        # 初始加载
        refresh_table()

        dialog.show()

    def _update_ui_after_stop(self):
        self._start_btn.setEnabled(True)
        self._pause_btn.setEnabled(False)
        self._pause_btn.setText("暂停")
        self._stop_btn.setEnabled(False)
        self._progress_bar.setValue(0)
        self._frame_progress_label.setText("当前帧: --")
        self._current_file_label.setText("当前文件: 无")
        
        # 检查是否有优先帧完成的任务，如果有则启用全速渲染按钮
        has_priority_completed = any(
            info.get('status') == RenderStatus.PRIORITY_COMPLETED 
            for info in self._file_info.values()
        )
        if has_priority_completed:
            self._full_speed_btn.setEnabled(True)
        else:
            self._full_speed_btn.setEnabled(False)

    def _on_clear_log(self):
        self._log_text.clear()

    def _on_open_output(self):
        # 获取选中的文件
        selected_items = self._file_tree.selectedItems()
        
        output_path = None
        
        if selected_items:
            # 获取第一个选中文件的信息
            item = selected_items[0]
            # 确保是文件节点（顶层节点）
            if item.parent() is None:
                # 从 UserRole 中获取 task_id（这是正确的方式）
                task_id = item.data(0, Qt.UserRole)
                if task_id and task_id in self._file_info:
                    # 使用统一的方法获取输出路径（自定义 > 项目预设 > 全局）
                    output_path = self._get_file_output_path(task_id)
                else:
                    # 文件不在列表中，使用全局路径
                    output_path = self._output_edit.text() if self._output_edit.text() else None
            else:
                # 选中的不是顶层节点，使用全局路径
                output_path = self._output_edit.text() if self._output_edit.text() else None
        else:
            # 没有选中文件，使用全局路径
            output_path = self._output_edit.text() if self._output_edit.text() else None
        
        if output_path and os.path.exists(output_path):
            os.startfile(output_path)
        elif output_path:
            try:
                os.makedirs(output_path, exist_ok=True)
                os.startfile(output_path)
            except Exception as e:
                self._log("无法打开输出目录: {}".format(str(e)), "ERROR")
        else:
            self._log("请先设置输出路径", "WARNING")
    
    def _resolve_output_template(self, output_path: str, file_path: str, template: str) -> str:
        """解析输出路径模板"""
        file_dir = os.path.dirname(file_path)
        file_name = os.path.splitext(os.path.basename(file_path))[0]
        
        # 生成多级父目录（完整路径）
        parents = []
        current = file_dir
        for _ in range(10):  # 最多支持10级
            parent = os.path.dirname(current)
            # 盘符根（S:\）或 UNC 共享根（\\server\share）本身也是有效的
            # 上一级目录，要收进来再停；否则场景放在根下第一层时 {parent} 解析不出来
            if not parent or parent == current:
                break
            parents.append(parent)
            current = parent
        
        result = template
        result = result.replace('{dir}', file_dir)
        result = result.replace('{name}', file_name)
        
        # 替换parent层级
        for i, parent in enumerate(parents, 1):
            result = result.replace(f'{{parent{i}}}', parent)
            if i == 1:
                result = result.replace('{parent}', parent)  # 别名兼容
        
        # 如果模板解析后包含绝对路径，直接使用
        if os.path.isabs(result):
            return os.path.normpath(result)
        
        # 否则与全局路径组合
        if output_path:
            result = os.path.join(output_path, result)
        
        return os.path.normpath(result)

    def _on_open_log_file(self):
        log_path = self._log_manager.log_file_path
        if log_path and os.path.exists(log_path):
            try:
                os.startfile(log_path)
            except Exception as e:
                self._log("无法打开日志文件: {}".format(str(e)), "ERROR")
                try:
                    os.startfile(os.path.dirname(log_path))
                except Exception as e2:
                    self._log("无法打开日志目录: {}".format(str(e2)), "ERROR")
        elif log_path:
            self._log("日志文件路径: {}".format(log_path), "INFO")
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                os.startfile(os.path.dirname(log_path))
            except Exception as e:
                self._log("无法打开日志目录: {}".format(str(e)), "ERROR")
        else:
            self._log("日志文件未启用", "WARNING")

    def _append_log(self, message: str, level: str = "INFO"):
        prefix_map = {
            "INFO": "[INFO]",
            "WARNING": "[WARNING]",
            "ERROR": "[ERROR]",
            "SUCCESS": "[SUCCESS]",
            "DEBUG": "[DEBUG]"
        }
        prefix = prefix_map.get(level, "[INFO]")
        self._log_text.appendPlainText("{} {}".format(prefix, message))

    def _update_progress(self, value: int):
        self._progress_bar.setValue(value)
        self._progress_label.setText("{}%".format(value))
        if value <= 0:
            self._frame_progress_label.setText("当前帧: --")

    def _update_frame_progress(self, value: int):
        """当前这一帧的渲染百分比（从渲染器输出里读出来的，不是帧数进度）"""
        self._frame_progress_label.setText(
            "当前帧: {}%".format(max(0, min(100, int(value)))))

    def _update_task_status(self, task_id: str, status: str):
        # 更新 _file_info 中的状态
        if task_id in self._file_info:
            self._file_info[task_id]['status'] = status
        # 任务历史需要记录真实开始时间，结束时 add_history 会自动带上
        if status == RenderStatus.RENDERING:
            self._task_history_manager.set_start_time(task_id, self._get_current_time())
        # 重新渲染或状态被重置为等待中时：已记录完成的层保留勾选并跳过，其余恢复默认符号；
        # 整个文件完成时把没收到信号的层也补上勾
        if status in (RenderStatus.RENDERING, RenderStatus.PENDING, RenderStatus.PENDING_CONFIRM):
            self._sync_layer_marks(task_id)
        elif status == RenderStatus.COMPLETED:
            self._mark_all_layers_completed(task_id)
        # 在树中查找对应节点并更新状态
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            item_task_id = file_item.data(0, Qt.UserRole)
            if item_task_id == task_id:
                file_item.setText(0, status)
                file_item.setForeground(0, UIHelper.get_status_color(status))
                if status == RenderStatus.PENDING_CONFIRM:
                    file_item.setToolTip(0, "双击镜头打开渲染层预览确认")
                else:
                    file_item.setToolTip(0, "")
                break

    def _iter_layer_items(self, task_id: str):
        """遍历某个文件下的渲染层子节点"""
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            for j in range(file_item.childCount()):
                layer_item = file_item.child(j)
                key = str(layer_item.data(0, Qt.UserRole) or "")
                if key == "{}_{}".format(task_id, layer_item.data(2, Qt.UserRole) or layer_item.text(2)):
                    yield layer_item

    def _set_layer_completed(self, task_id: str, layer: str, completed: bool):
        """记录/取消单个渲染层的完成标记，并保存到 file_list.json"""
        info = self._file_info.get(task_id)
        if not info or not layer:
            return
        layers = list(info.get('completed_layers') or [])
        if completed:
            if layer in layers:
                return
            layers.append(layer)
        else:
            if layer not in layers:
                return
            layers = [name for name in layers if name != layer]
        info['completed_layers'] = layers
        self._file_list_manager.set_file_setting(task_id, 'completed_layers', layers)

    def _set_completed_layers(self, task_id: str, layers):
        """整批写入已完成渲染层记录（用于整体完成/状态重置）"""
        info = self._file_info.get(task_id)
        if not info:
            return
        names = []
        for name in layers or []:
            if name and name not in names:
                names.append(name)
        info['completed_layers'] = names
        self._file_list_manager.set_file_setting(task_id, 'completed_layers', names)

    def _sync_layer_marks(self, task_id: str):
        """按完成记录刷新层标记：已完成打勾，其余恢复默认符号"""
        info = self._file_info.get(task_id) or {}
        completed = set(info.get('completed_layers') or [])
        for layer_item in self._iter_layer_items(task_id):
            layer = layer_item.data(2, Qt.UserRole) or layer_item.text(2)
            if layer in completed:
                layer_item.setText(0, "✓")
                layer_item.setForeground(0, UIHelper.get_status_color(RenderStatus.COMPLETED))
            else:
                layer_item.setText(0, "▸")
                layer_item.setData(0, Qt.ForegroundRole, None)

    def _invalidate_completed_layers(self, task_id: str, layer_names=None):
        """帧设置变化后清除对应层的完成记录（默认清除该任务全部层）"""
        info = self._file_info.get(task_id)
        if not info:
            return
        completed = list(info.get('completed_layers') or [])
        if not completed:
            return
        if layer_names is None:
            remaining = []
        else:
            changed = set(layer_names)
            remaining = [name for name in completed if name not in changed]
        if remaining == completed:
            return
        info['completed_layers'] = remaining
        self._file_list_manager.set_file_setting(task_id, 'completed_layers', remaining)
        self._sync_layer_marks(task_id)

    def _on_layer_status_changed(self, task_id: str, layer: str, status: str):
        """单个渲染层渲完后，把行首的 ▸ 换成勾，并记录完成状态供续渲跳过"""
        if status == RenderStatus.COMPLETED:
            self._set_layer_completed(task_id, layer, True)
        else:
            self._set_layer_completed(task_id, layer, False)
        key = "{}_{}".format(task_id, layer)
        for i in range(self._file_tree.topLevelItemCount()):
            file_item = self._file_tree.topLevelItem(i)
            for j in range(file_item.childCount()):
                layer_item = file_item.child(j)
                if layer_item.data(0, Qt.UserRole) == key:
                    if status == RenderStatus.COMPLETED:
                        layer_item.setText(0, "✓")
                        layer_item.setForeground(0, UIHelper.get_status_color(status))
                    else:
                        # 只渲了优先帧，层还没渲完，保持原来的行首符号
                        layer_item.setText(0, "▸")
                        layer_item.setData(0, Qt.ForegroundRole, None)
                    return

    def _clear_layer_marks(self, task_id: str, clear_record: bool = False):
        """把该文件的层标记恢复成默认符号；clear_record 时同时清掉完成记录"""
        if clear_record and task_id in self._file_info:
            self._file_info[task_id]['completed_layers'] = []
            self._file_list_manager.clear_file_setting(task_id, 'completed_layers')
        for layer_item in self._iter_layer_items(task_id):
            layer_item.setText(0, "▸")
            layer_item.setData(0, Qt.ForegroundRole, None)

    def _mark_all_layers_completed(self, task_id: str):
        """文件整体完成时，所有层都补上勾并记录"""
        completed = []
        for layer_item in self._iter_layer_items(task_id):
            layer_item.setText(0, "✓")
            layer_item.setForeground(0, UIHelper.get_status_color(RenderStatus.COMPLETED))
            layer = layer_item.data(2, Qt.UserRole) or layer_item.text(2)
            if layer and layer not in completed:
                completed.append(layer)
        if completed:
            self._set_completed_layers(task_id, completed)

    def _log(self, message: str, level: str = "INFO"):
        # 关键 INFO 日志始终显示（开始渲染任务、渲染完成等）
        always_show_info = (
            message.startswith("开始渲染任务") or
            message.startswith("任务 ") and "渲染完成" in message or
            "正在渲染层" in message or
            message.startswith("渲染命令")
        )
        
        # 实时捕获日志：未勾选时不显示 INFO 日志（关键日志除外）
        if level == "INFO" and not self._capture_output_check.isChecked() and not always_show_info:
            if self._log_enabled_check.isChecked():
                self._log_manager._emit(level, message)
            return
        
        # 显示日志：未勾选时不显示 DEBUG 日志
        if level == "DEBUG" and not self._show_env_log_check.isChecked():
            if self._log_enabled_check.isChecked():
                self._log_manager._emit(level, message)
            return
        
        # DEBUG 级别只写入文件，不更新 UI，避免频繁 UI 操作影响性能
        if level != "DEBUG":
            self.signals.log_updated.emit(message, level)
        if self._log_enabled_check.isChecked():
            self._log_manager._emit(level, message)

    def _get_current_time(self) -> str:
        from datetime import datetime
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _get_effective_settings(self, task_id, info):
        """获取文件 effective settings (preset name + env vars + plugins) 用于分组"""
        file_preset_name = self._config_manager.get_file_preset(task_id)
        file_preset = None
        if file_preset_name:
            file_preset = self._config_manager.get_preset(file_preset_name)

        if info.get('use_custom_env_vars', False) and info.get('custom_env_vars'):
            file_env_vars = tuple((e['name'], e['value']) for e in info['custom_env_vars'])
        elif file_preset and file_preset.get('env_vars'):
            file_env_vars = tuple((e['name'], e['value']) for e in file_preset['env_vars'])
        else:
            file_env_vars = tuple((e['name'], e['value']) for e in self._custom_env_vars)

        if info.get('use_custom_plugins', False) and info.get('custom_plugins'):
            file_plugins = tuple(sorted(info['custom_plugins']))
        elif file_preset and file_preset.get('plugins'):
            file_plugins = tuple(sorted(file_preset['plugins']))
        else:
            file_plugins = tuple(sorted(self._custom_plugins))

        return (file_preset_name, file_env_vars, file_plugins)

    def _build_bat_env_lines(self, env_vars, use_quotes=True, renderer=""):
        """生成 bat 的环境变量 set 命令。

        同名变量合并；Maya_ui_language 放最前，REDSHIFT_* 紧随其后，
        再输出 PATH / MAYA_* 等可能引用它们的变量。
        两套渲染器同时存在时从 REDSHIFT_* 推导 Maya 基础变量，
        当前渲染器的路径排在前面（Arnold 渲染时 Arnold 优先，反之 Redshift 优先），
        避免另一套的同名 DLL 顶掉正在用的渲染器。
        PATH 按变量表原样写入，不自动追加 %PATH%。
        """
        env_map = {}
        env_order = []
        for name, value in env_vars:
            env_key = str(name).upper()
            if env_key not in env_map:
                env_order.append(env_key)
            env_map[env_key] = (name, value)
        
        def get_value(key):
            return str(env_map.get(key, ("", ""))[1])
        
        prefer_arnold = str(renderer).lower() == "arnold"
        
        def first_segment(value):
            return str(value or "").split(";")[0].strip().rstrip("\\/")
        
        # Redshift 基础变量（从 REDSHIFT_* 推导）
        rs_core = first_segment(get_value("REDSHIFT_COREDATAPATH"))
        rs_derived = {
            "PATH": os.path.join(rs_core, "bin") if rs_core else "",
            "MAYA_PLUG_IN_PATH": get_value("REDSHIFT_PLUG_IN_PATH"),
            "MAYA_SCRIPT_PATH": get_value("REDSHIFT_SCRIPT_PATH"),
            "XBMLANGPATH": get_value("REDSHIFT_XBMLANGPATH"),
            "PYTHONPATH": get_value("REDSHIFT_SCRIPT_PATH"),
            "MAYA_RENDER_DESC_PATH": get_value("REDSHIFT_RENDER_DESC_PATH"),
            "MAYA_CUSTOM_TEMPLATE_PATH": get_value("REDSHIFT_CUSTOM_TEMPLATE_PATH"),
        }
        
        # Arnold 基础变量（从 ARNOLD_PLUGIN_PATH / MTOA_EXTENSIONS_PATH 反推根目录），
        # 这样共用变量被 Redshift 的行覆盖过时也能补回来
        arnold_root = ""
        arnold_shaders = first_segment(get_value("ARNOLD_PLUGIN_PATH"))
        if arnold_shaders:
            arnold_root = os.path.dirname(arnold_shaders)
        elif get_value("MTOA_EXTENSIONS_PATH"):
            arnold_root = os.path.dirname(first_segment(get_value("MTOA_EXTENSIONS_PATH")))
        arnold_derived = {
            "PATH": os.path.join(arnold_root, "bin") if arnold_root else "",
            "MAYA_PLUG_IN_PATH": os.path.join(arnold_root, "plug-ins") if arnold_root else "",
            "MAYA_SCRIPT_PATH": os.path.join(arnold_root, "scripts") if arnold_root else "",
            "XBMLANGPATH": os.path.join(arnold_root, "icons") if arnold_root else "",
            "PYTHONPATH": os.path.join(arnold_root, "scripts") if arnold_root else "",
            "MAYA_RENDER_DESC_PATH": arnold_root,
        }
        
        rs_source = {
            "PATH": "REDSHIFT_COREDATAPATH",
            "MAYA_PLUG_IN_PATH": "REDSHIFT_PLUG_IN_PATH",
            "MAYA_SCRIPT_PATH": "REDSHIFT_SCRIPT_PATH",
            "XBMLANGPATH": "REDSHIFT_XBMLANGPATH",
            "PYTHONPATH": "REDSHIFT_SCRIPT_PATH",
            "MAYA_RENDER_DESC_PATH": "REDSHIFT_RENDER_DESC_PATH",
            "MAYA_CUSTOM_TEMPLATE_PATH": "REDSHIFT_CUSTOM_TEMPLATE_PATH",
        }
        for target in ("PATH", "MAYA_PLUG_IN_PATH", "MAYA_SCRIPT_PATH", "XBMLANGPATH",
                       "PYTHONPATH", "MAYA_RENDER_DESC_PATH", "MAYA_CUSTOM_TEMPLATE_PATH"):
            env_key = target.upper()
            existing = str(env_map[env_key][1]).rstrip(";") if env_key in env_map else ""
            rs_value = rs_derived.get(target, "")
            # 变量表里已经用 %REDSHIFT_*% 引用过，就不再重复写一份绝对路径
            if rs_value and existing and f"%{rs_source[target]}%" in existing.upper():
                rs_value = ""
            arnold_value = arnold_derived.get(target, "")
            pieces = [arnold_value, existing, rs_value] if prefer_arnold \
                else [rs_value, existing, arnold_value]
            merged = ""
            for piece in pieces:
                if piece:
                    merged = self._merge_path_values(merged, piece)
            if not merged:
                continue
            if env_key in env_map:
                env_map[env_key] = (env_map[env_key][0], merged)
            else:
                env_order.append(env_key)
                env_map[env_key] = (target, merged)
        
        ordered_keys = [k for k in env_order if k == "MAYA_UI_LANGUAGE"]
        ordered_keys += [k for k in env_order if k.startswith("REDSHIFT_")]
        ordered_keys += [k for k in env_order
                         if k != "MAYA_UI_LANGUAGE" and not k.startswith("REDSHIFT_")]
        
        lines = []
        for env_key in ordered_keys:
            name, value = env_map[env_key]
            if use_quotes:
                lines.append(f'set "{name}={value}"')
            else:
                lines.append(f'set {name}={value}')
        return lines

    def _generate_script_for_files(self, file_info_to_process: dict):
        """为指定文件生成完整的渲染脚本"""
        output_path = self._output_edit.text()
        selected_renderer = self._renderer_combo.currentText()

        # 构建 Maya 版本名称到路径的映射
        maya_path_map = {}
        for i in range(self._maya_combo.count()):
            name = self._maya_combo.itemText(i)
            path = self._maya_combo.itemData(i)
            if path:
                maya_path_map[name] = path

        renderer_short_map = {
            "V-Ray": "vray", "Arnold": "arnold", "Octane": "octane", "Maya Software": "sw",
            "Pencil+ 4 Line": "pencil4line",
            "Maya Hardware": "hw", "Maya Hardware 2.0": "hw2", "Redshift": "redshift",
            "RenderMan": "renderman", "Mental Ray": "mr", "IRay": "iray", "FinalRender": "fr",
        }
        renderer_skip_node_map = {
            "vray": "vraySettings", "arnold": "defaultRenderGlobals", "octane": "defaultRenderGlobals", "redshift": "redshiftOptions",
            "sw": "defaultRenderGlobals", "hw": "defaultRenderGlobals", "hw2": "defaultRenderGlobals",
            "pencil4line": "defaultRenderGlobals",
            "renderman": "renderManGlobals", "mr": "miDefaultOptions", "iray": "irayOptions",
            "fr": "finalRenderGlobals",
        }

        script_lines = []
        script_lines.append("@echo off")
        script_lines.append("chcp 65001 >nul")
        script_lines.append("echo ========================================")
        script_lines.append("echo Maya 批量渲染脚本")
        script_lines.append("echo 生成时间: %date% %time%")
        script_lines.append("echo ========================================")
        script_lines.append("echo.")
        script_lines.append("")
        script_lines.append("echo [开始渲染]")
        script_lines.append("echo.")

        current_env_key = None
        for task_id, info in file_info_to_process.items():
            file_path = info['file_path'].replace('\\', '/')

            file_preset_name = self._config_manager.get_file_preset(task_id)
            file_preset = None
            if file_preset_name:
                file_preset = self._config_manager.get_preset(file_preset_name)

            # 获取 Maya 路径：预设 > 全局
            if file_preset and file_preset.get('maya_version'):
                preset_maya_name = file_preset['maya_version']
                maya_exe = maya_path_map.get(preset_maya_name)
                if not maya_exe:
                    self._log(f"警告: 预设中的 Maya 版本 '{preset_maya_name}' 未找到，使用全局设置", "WARNING")
                    maya_exe = self._maya_combo.currentData()
            else:
                maya_exe = self._maya_combo.currentData()

            if not maya_exe or not os.path.exists(maya_exe):
                self._log(f"错误: Maya 渲染器路径无效 ({task_id})", "ERROR")
                continue

            render_exe = os.path.join(os.path.dirname(maya_exe), "Render.exe")
            if not os.path.exists(render_exe):
                render_exe = maya_exe
            render_exe = render_exe.replace('\\', '/')

            if output_path:
                output_path = output_path.replace('\\', '/')
            
            # 先确定渲染器：环境的先后顺序要按当前渲染器决定
            # 空字符串等同于未设置，应回退到预设或全局设置
            has_explicit_renderer = 'renderer' in info and info['renderer'] and info['renderer'] != 'file_parser'
            if has_explicit_renderer:
                renderer = info['renderer']
            elif file_preset and file_preset.get('renderer') and file_preset['renderer'] != 'file_parser':
                renderer = file_preset['renderer']
            else:
                renderer = selected_renderer if selected_renderer != "file_parser" else ""
            renderer_short = renderer_short_map.get(renderer, "")
            add_renderer = renderer_short and renderer != "file_parser" and renderer != ""

            settings_key = self._get_effective_settings(task_id, info)
            env_key = (settings_key, renderer)
            if env_key != current_env_key:
                current_env_key = env_key
                file_preset_name, file_env_vars, file_plugins = settings_key
                preset_label = file_preset_name if file_preset_name else '全局'

                if file_env_vars:
                    script_lines.append(f"echo --- 设置环境变量 (预设: {preset_label}) ---")
                    use_quotes = self._config_manager.get('use_set_quotes', True)
                    script_lines.extend(self._build_bat_env_lines(file_env_vars, use_quotes, renderer_short))
                    script_lines.append("echo.")

                if file_plugins:
                    script_lines.append(f"echo --- 设置插件路径 (预设: {preset_label}) ---")
                    plugin_paths = []
                    module_paths = []
                    for plugin in file_plugins:
                        plugin_lower = plugin.lower()
                        if plugin_lower.endswith('.mod'):
                            mod_dir = os.path.dirname(plugin).replace('\\', '/')
                            if mod_dir and mod_dir not in module_paths:
                                module_paths.append(mod_dir)
                        elif plugin_lower.endswith('.mll') or os.path.isfile(plugin):
                            plugin_dir = os.path.dirname(plugin).replace('\\', '/')
                            if plugin_dir and plugin_dir not in plugin_paths:
                                plugin_paths.append(plugin_dir)
                        else:
                            plugin_paths.append(plugin)

                    if plugin_paths:
                        script_lines.append(f'set "MAYA_PLUG_IN_PATH={";".join(plugin_paths)};%MAYA_PLUG_IN_PATH%"')
                    if module_paths:
                        script_lines.append(f'set "MAYA_MODULE_PATH={";".join(module_paths)};%MAYA_MODULE_PATH%"')
                    script_lines.append("echo.")

            if info.get('use_custom_output', False) and info.get('custom_output_path'):
                file_output_path = info['custom_output_path'].replace('\\', '/')
                file_output_template = ""
                file_output_template_enabled = False
            elif file_preset and (file_preset.get('output_path') or file_preset.get('output_template')):
                file_output_path = file_preset.get('output_path', '').replace('\\', '/')
                file_output_template = file_preset.get('output_template', '')
                file_output_template_enabled = file_preset.get('output_template_enabled', False)
            else:
                file_output_path = output_path
                file_output_template = self._output_template_edit.text()
                file_output_template_enabled = self._output_template_enabled_check.isChecked()
            
            # 解析模板路径
            if file_output_template and file_output_template_enabled:
                file_output_path = self._resolve_output_template(file_output_path, info['file_path'], file_output_template)
                if file_output_path:
                    file_output_path = file_output_path.replace('\\', '/')

            if info.get('skip_existing_frames') is not None:
                file_skip_existing = info['skip_existing_frames']
                file_skip_renderer = info.get('skip_renderer', None)
                file_skip_compatible_mode = info.get('skip_compatible_mode') if info.get('skip_compatible_mode') is not None else False
            elif file_preset and 'skip_existing_frames' in file_preset:
                file_skip_existing = file_preset['skip_existing_frames']
                file_skip_renderer = file_preset.get('skip_renderer', None)
                file_skip_compatible_mode = file_preset.get('skip_compatible_mode', False)
            else:
                file_skip_existing = self._skip_existing_check.isChecked()
                file_skip_renderer = None
                file_skip_compatible_mode = self._skip_compatible_check.isChecked()

            # 渲染器跳过节点映射（用于 preRender MEL 脚本）
            skip_renderer_to_use = file_skip_renderer or renderer
            skip_renderer_short = renderer_short_map.get(skip_renderer_to_use, skip_renderer_to_use)
            skip_node = renderer_skip_node_map.get(skip_renderer_short, "defaultRenderGlobals")
            skip_mel = f"setAttr {skip_node}.skipExistingFrames 1"

            # 覆盖帧率：Maya 命令行没有 fps 参数，用 -preRender 执行 MEL 修改。
            # 和跳过已存在帧共用一条 -preRender，避免命令行里出现两个同名参数
            fps_mel = ""
            if hasattr(self, '_fps_override_check') and self._fps_override_check.isChecked():
                _fps_unit = self._fps_override_combo.currentData() or ""
                if _fps_unit:
                    fps_mel = 'currentUnit -time \\"{}\\";'.format(_fps_unit)
            _skip_uses_pre_render = bool(
                file_skip_existing and file_skip_compatible_mode
                and skip_renderer_short in renderer_skip_node_map)
            if fps_mel and _skip_uses_pre_render:
                skip_mel = fps_mel + " " + skip_mel
                _fps_standalone = False
            else:
                _fps_standalone = bool(fps_mel)

            script_lines.append(f"echo --- 渲染文件: {task_id} ---")

            if info['layer_frames']:
                layer_groups = {}
                for layer_name, layer_info in info['layer_frames'].items():
                    if not layer_name:
                        layer_name = ''
                    frame_key = (layer_info['start_frame'], layer_info['end_frame'], layer_info['by_frame'])
                    if frame_key not in layer_groups:
                        layer_groups[frame_key] = []
                    layer_groups[frame_key].append(layer_name)

                for frame_key, layer_names in layer_groups.items():
                    start_frame, end_frame, by_frame = frame_key
                    valid_layers = [ln for ln in layer_names if ln]
                    layer_names_str = ','.join(valid_layers) if valid_layers else ''

                    # 获取间断帧和优先帧设置
                    seq_frames = None
                    priority_frames = None
                    for ln in layer_names:
                        layer_info = info['layer_frames'].get(ln, {})
                        if layer_info.get('seq_frames'):
                            seq_frames = layer_info['seq_frames']
                        if layer_info.get('priority_frames'):
                            priority_frames = layer_info['priority_frames']

                    cmd_parts = [f'"{render_exe}"']
                    if add_renderer:
                        cmd_parts.extend(["-r", renderer_short])
                    # 属性配置参数：线程数
                    multi_thread = self._multi_thread_check.isChecked() if hasattr(self, '_multi_thread_check') else False
                    thread_count = self._thread_count_spin.value() if hasattr(self, '_thread_count_spin') else 0
                    if multi_thread and thread_count > 0 and thread_count != 1:
                        if renderer_short in ("sw", "hw", "hw2"):
                            cmd_parts.extend(["-n", str(thread_count)])
                        elif renderer_short == "vray":
                            cmd_parts.extend(["-threads", str(thread_count)])
                        elif renderer_short == "mr":
                            cmd_parts.extend(["-rt", str(thread_count)])
                        elif renderer_short == "arnold":
                            cmd_parts.extend(["-ai:threads", str(thread_count)])
                        elif renderer_short == "renderman":
                            cmd_parts.extend(["-setPref", "rfmBatchThreads %d" % thread_count])
                    # 属性配置参数：GPU 设备
                    gpu_accel = self._gpu_accel_check.isChecked() if hasattr(self, '_gpu_accel_check') else False
                    gpu_device = self._gpu_device_edit.text().strip() if hasattr(self, '_gpu_device_edit') else ""
                    if gpu_accel and renderer_short == "redshift" and gpu_device:
                        cmd_parts.extend(["-gpu", f"{{{gpu_device}}}"])
                    # 帧率覆盖（兼容模式下已合并进 skip_mel，这里只处理其余情况）
                    if _fps_standalone:
                        cmd_parts.extend(["-preRender", f'"{fps_mel}"'])
                    if file_output_path:
                        cmd_parts.extend(["-rd", f'"{file_output_path}"'])
                    if layer_names_str:
                        cmd_parts.extend(["-rl", layer_names_str])
                    
                    # 获取项目路径（优先级：文件设置 > 预设 > 全局）
                    project_path = None
                    info_project_path = info.get('project_path')
                    if info_project_path and str(info_project_path).strip():
                        project_path = str(info_project_path).strip().replace('\\', '/')
                    elif file_preset and file_preset.get('project_path'):
                        preset_project_path = file_preset['project_path']
                        if preset_project_path and str(preset_project_path).strip():
                            project_path = str(preset_project_path).strip().replace('\\', '/')
                    if project_path:
                        cmd_parts.extend(["-proj", f'"{project_path}"'])
                    
                    # 优先帧：先渲染优先帧，再渲染剩余帧
                    if priority_frames and not seq_frames:
                        # 计算剩余帧
                        all_frames = []
                        if str(start_frame) != "" and str(end_frame) != "" and str(by_frame) != "":
                            f = start_frame
                            while f <= end_frame:
                                all_frames.append(int(f))
                                f += by_frame
                        
                        remaining_frames = [f for f in all_frames if f not in priority_frames]
                        
                        # 先渲染优先帧
                        if priority_frames:
                            priority_str = " ".join(str(f) for f in priority_frames)
                            if renderer_short == "arnold":
                                # Arnold 使用 -seq 参数
                                priority_cmd = list(cmd_parts)
                                priority_cmd.extend(["-seq", f'"{priority_str}"'])
                                if file_skip_existing:
                                    if file_skip_compatible_mode and skip_renderer_short in renderer_skip_node_map:
                                        priority_cmd.extend(["-preRender", f'"{skip_mel}"'])
                                    else:
                                        priority_cmd.extend(["-skipExistingFrames", "1"])
                                if info['camera']:
                                    priority_cmd.extend(["-cam", info['camera']])
                                # 属性配置参数：覆盖渲染尺寸/格式/名称
                                if self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False:
                                    priority_cmd.extend(["-x", str(self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920)])
                                    priority_cmd.extend(["-y", str(self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080)])
                                if self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False:
                                    priority_cmd.extend(["-of", self._output_format_combo.currentText() if hasattr(self, '_output_format_combo') else "exr"])
                                if (self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False) and renderer_short != "redshift":
                                    priority_cmd.extend(["-fnc", self._name_format_combo.currentText() if hasattr(self, '_name_format_combo') else "name.#.ext"])
                                priority_cmd.append(f'"{file_path}"')
                                priority_cmd_str = " ".join(str(p) for p in priority_cmd)
                                script_lines.append(f"echo 渲染优先帧: {priority_str}")
                                script_lines.append(priority_cmd_str)
                                script_lines.append(f"if errorlevel 1 (")
                                script_lines.append(f"    echo [ERROR] 渲染失败: {task_id} - 优先帧")
                                script_lines.append(f"    pause")
                                script_lines.append(f"    exit /b 1")
                                script_lines.append(f")")
                                script_lines.append(f"echo 完成: 优先帧")
                                script_lines.append("echo.")
                            else:
                                # 非 Arnold 渲染器不支持 -seq，使用单帧渲染
                                for pf in priority_frames:
                                    single_cmd = list(cmd_parts)
                                    single_cmd.extend(["-s", str(pf), "-e", str(pf), "-b", "1"])
                                    if file_skip_existing:
                                        if file_skip_compatible_mode and skip_renderer_short in renderer_skip_node_map:
                                            single_cmd.extend(["-preRender", f'"{skip_mel}"'])
                                        else:
                                            single_cmd.extend(["-skipExistingFrames", "1"])
                                    if info['camera']:
                                        single_cmd.extend(["-cam", info['camera']])
                                    # 属性配置参数：覆盖渲染尺寸/格式/名称
                                    if self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False:
                                        single_cmd.extend(["-x", str(self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920)])
                                        single_cmd.extend(["-y", str(self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080)])
                                    if self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False:
                                        single_cmd.extend(["-of", self._output_format_combo.currentText() if hasattr(self, '_output_format_combo') else "exr"])
                                    if (self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False) and renderer_short != "redshift":
                                        single_cmd.extend(["-fnc", self._name_format_combo.currentText() if hasattr(self, '_name_format_combo') else "name.#.ext"])
                                    single_cmd.append(f'"{file_path}"')
                                    single_cmd_str = " ".join(str(p) for p in single_cmd)
                                    script_lines.append(f"echo 渲染优先帧: {pf}")
                                    script_lines.append(single_cmd_str)
                                    script_lines.append(f"if errorlevel 1 (")
                                    script_lines.append(f"    echo [ERROR] 渲染失败: {task_id} - 帧 {pf}")
                                    script_lines.append(f"    pause")
                                    script_lines.append(f"    exit /b 1")
                                    script_lines.append(f")")
                                    script_lines.append(f"echo 完成: 帧 {pf}")
                                    script_lines.append("echo.")
                        
                        # 再渲染剩余帧
                        if remaining_frames:
                            remaining_str = " ".join(str(f) for f in remaining_frames)
                            remaining_cmd = list(cmd_parts)
                            if renderer_short == "arnold":
                                remaining_cmd.extend(["-seq", f'"{remaining_str}"'])
                                if file_skip_existing:
                                    if file_skip_compatible_mode and skip_renderer_short in renderer_skip_node_map:
                                        remaining_cmd.extend(["-preRender", f'"{skip_mel}"'])
                                    else:
                                        remaining_cmd.extend(["-skipExistingFrames", "1"])
                            else:
                                # 非 Arnold 渲染器，使用起始帧-结束帧 + 跳过已存帧命令
                                remaining_cmd.extend(["-s", str(min(remaining_frames)), "-e", str(max(remaining_frames)), "-b", "1"])
                                remaining_cmd.extend(["-skipExistingFrames", "1"])
                            
                            if info['camera']:
                                remaining_cmd.extend(["-cam", info['camera']])
                            # 属性配置参数：覆盖渲染尺寸/格式/名称
                            if self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False:
                                remaining_cmd.extend(["-x", str(self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920)])
                                remaining_cmd.extend(["-y", str(self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080)])
                            if self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False:
                                remaining_cmd.extend(["-of", self._output_format_combo.currentText() if hasattr(self, '_output_format_combo') else "exr"])
                            if (self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False) and renderer_short != "redshift":
                                remaining_cmd.extend(["-fnc", self._name_format_combo.currentText() if hasattr(self, '_name_format_combo') else "name.#.ext"])
                            remaining_cmd.append(f'"{file_path}"')
                            remaining_cmd_str = " ".join(str(p) for p in remaining_cmd)
                            script_lines.append(f"echo 渲染剩余帧: {remaining_str}")
                            script_lines.append(remaining_cmd_str)
                            script_lines.append(f"if errorlevel 1 (")
                            script_lines.append(f"    echo [ERROR] 渲染失败: {task_id} - 剩余帧")
                            script_lines.append(f"    pause")
                            script_lines.append(f"    exit /b 1")
                            script_lines.append(f")")
                            script_lines.append(f"echo 完成: 剩余帧")
                            script_lines.append("echo.")
                        
                        # 优先帧处理完成，跳过后续的正常渲染层逻辑
                        continue
                    # 间断帧优先（Arnold -seq 参数）
                    elif seq_frames and renderer_short == "arnold":
                        seq_str = " ".join(str(f) for f in seq_frames)
                        cmd_parts.extend(["-seq", f'"{seq_str}"'])
                    elif str(start_frame) != "" and str(end_frame) != "" and str(by_frame) != "":
                        cmd_parts.extend(["-s", str(start_frame), "-e", str(end_frame), "-b", str(by_frame)])
                    
                    if file_skip_existing:
                        if file_skip_compatible_mode and skip_renderer_short in renderer_skip_node_map:
                            # 勾选兼容模式：使用 preRender MEL 脚本
                            cmd_parts.extend(["-preRender", f'"{skip_mel}"'])
                        else:
                            # 不勾选兼容模式：使用 Maya 内置的 -skipExistingFrames
                            cmd_parts.extend(["-skipExistingFrames", "1"])
                    if info['camera']:
                        cmd_parts.extend(["-cam", info['camera']])
                    # 属性配置参数：覆盖渲染尺寸/格式/名称
                    if self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False:
                        cmd_parts.extend(["-x", str(self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920)])
                        cmd_parts.extend(["-y", str(self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080)])
                    if self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False:
                        cmd_parts.extend(["-of", self._output_format_combo.currentText() if hasattr(self, '_output_format_combo') else "exr"])
                    if (self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False) and renderer_short != "redshift":
                        cmd_parts.extend(["-fnc", self._name_format_combo.currentText() if hasattr(self, '_name_format_combo') else "name.#.ext"])
                    cmd_parts.append(f'"{file_path}"')

                    cmd = " ".join(str(p) for p in cmd_parts)
                    script_lines.append(f"echo 渲染层: {layer_names_str}")
                    script_lines.append(cmd)
                    script_lines.append(f"if errorlevel 1 (")
                    script_lines.append(f"    echo [ERROR] 渲染失败: {task_id} - {layer_names_str}")
                    script_lines.append(f"    pause")
                    script_lines.append(f"    exit /b 1")
                    script_lines.append(f")")
                    script_lines.append(f"echo 完成: {layer_names_str}")
                    script_lines.append("echo.")
            else:
                cmd_parts = [f'"{render_exe}"']
                if add_renderer:
                    cmd_parts.extend(["-r", renderer_short])
                # 属性配置参数：线程数
                multi_thread = self._multi_thread_check.isChecked() if hasattr(self, '_multi_thread_check') else False
                thread_count = self._thread_count_spin.value() if hasattr(self, '_thread_count_spin') else 0
                if multi_thread and thread_count > 0 and thread_count != 1:
                    if renderer_short in ("sw", "hw", "hw2"):
                        cmd_parts.extend(["-n", str(thread_count)])
                    elif renderer_short == "vray":
                        cmd_parts.extend(["-threads", str(thread_count)])
                    elif renderer_short == "mr":
                        cmd_parts.extend(["-rt", str(thread_count)])
                    elif renderer_short == "arnold":
                        cmd_parts.extend(["-ai:threads", str(thread_count)])
                    elif renderer_short == "renderman":
                        cmd_parts.extend(["-setPref", "rfmBatchThreads %d" % thread_count])
                # 属性配置参数：GPU 设备
                gpu_accel = self._gpu_accel_check.isChecked() if hasattr(self, '_gpu_accel_check') else False
                gpu_device = self._gpu_device_edit.text().strip() if hasattr(self, '_gpu_device_edit') else ""
                if gpu_accel and renderer_short == "redshift" and gpu_device:
                    cmd_parts.extend(["-gpu", gpu_device])
                # 帧率覆盖（兼容模式下已合并进 skip_mel，这里只处理其余情况）
                if _fps_standalone:
                    cmd_parts.extend(["-preRender", f'"{fps_mel}"'])
                if file_output_path:
                    cmd_parts.extend(["-rd", f'"{file_output_path}"'])
                
                # 获取项目路径（优先级：文件设置 > 预设 > 渲染层设置）
                project_path = None
                info_project_path = info.get('project_path')
                if info_project_path and str(info_project_path).strip():
                    project_path = str(info_project_path).strip().replace('\\', '/')
                elif file_preset and file_preset.get('project_path'):
                    preset_project_path = file_preset['project_path']
                    if preset_project_path and str(preset_project_path).strip():
                        project_path = str(preset_project_path).strip().replace('\\', '/')
                elif info.get('layer_frames'):
                    first_layer_key = next(iter(info['layer_frames'].keys()), None)
                    if first_layer_key:
                        first_layer_info = info['layer_frames'][first_layer_key]
                        layer_project_path = first_layer_info.get('project_path')
                        if layer_project_path and str(layer_project_path).strip():
                            project_path = str(layer_project_path).strip().replace('\\', '/')
                if project_path:
                    cmd_parts.extend(["-proj", f'"{project_path}"'])
                
                if file_skip_existing:
                    if file_skip_compatible_mode and skip_renderer_short in renderer_skip_node_map:
                        # 勾选兼容模式：使用 preRender MEL 脚本
                        cmd_parts.extend(["-preRender", f'"{skip_mel}"'])
                    else:
                        # 不勾选兼容模式：使用 Maya 内置的 -skipExistingFrames
                        cmd_parts.extend(["-skipExistingFrames", "1"])
                if info['camera']:
                    cmd_parts.extend(["-cam", info['camera']])
                # 属性配置参数：覆盖渲染尺寸/格式/名称
                if self._override_resolution_check.isChecked() if hasattr(self, '_override_resolution_check') else False:
                    cmd_parts.extend(["-x", str(self._resolution_width_spin.value() if hasattr(self, '_resolution_width_spin') else 1920)])
                    cmd_parts.extend(["-y", str(self._resolution_height_spin.value() if hasattr(self, '_resolution_height_spin') else 1080)])
                if self._override_format_check.isChecked() if hasattr(self, '_override_format_check') else False:
                    cmd_parts.extend(["-of", self._output_format_combo.currentText() if hasattr(self, '_output_format_combo') else "exr"])
                if (self._override_name_check.isChecked() if hasattr(self, '_override_name_check') else False) and renderer_short != "redshift":
                    cmd_parts.extend(["-fnc", self._name_format_combo.currentText() if hasattr(self, '_name_format_combo') else "name.#.ext"])
                cmd_parts.append(f'"{file_path}"')

                cmd = " ".join(str(p) for p in cmd_parts)
                script_lines.append(cmd)
                script_lines.append(f"if errorlevel 1 (")
                script_lines.append(f"    echo [ERROR] 渲染失败: {task_id}")
                script_lines.append(f"    pause")
                script_lines.append(f"    exit /b 1")
                script_lines.append(f")")
                script_lines.append("echo.")

        script_lines.append("echo ========================================")
        script_lines.append("echo 所有渲染任务完成！")
        script_lines.append("echo ========================================")
        script_lines.append("echo.")
        script_lines.append("pause")

        from PyQt5.QtWidgets import QFileDialog
        script_path, _ = QFileDialog.getSaveFileName(
            self, "保存渲染脚本", "", "Batch Scripts (*.bat);;All Files (*)"
        )
        if script_path:
            try:
                with open(script_path, 'w', encoding='utf-8') as f:
                    f.write('\n'.join(script_lines))
            except Exception as e:
                self._log(f"保存脚本失败: {str(e)}", "ERROR")
                QMessageBox.warning(self, "错误", f"保存脚本失败: {str(e)}")

    def _on_generate_script_selected(self, selected_files):
        """为选中的文件生成渲染脚本（使用完整命令生成逻辑）"""
        if not selected_files:
            self._log("错误: 没有选中的文件", "ERROR")
            QMessageBox.warning(self, "错误", "请先选择文件")
            return

        file_info_to_process = {
            task_id: info for task_id, info in self._file_info.items()
            if task_id in selected_files
        }
        if not file_info_to_process:
            self._log("错误: 选中的文件无效", "ERROR")
            QMessageBox.warning(self, "错误", "请选择有效的文件")
            return

        self._generate_script_for_files(file_info_to_process)

    def _on_generate_script(self):
        """生成渲染脚本（统一调用共享生成逻辑）"""
        if not self._file_info:
            self._log("错误: 没有文件可以生成脚本", "ERROR")
            QMessageBox.warning(self, "错误", "请先添加文件")
            return

        selected_items = self._file_tree.selectedItems()
        if selected_items:
            selected_task_ids = set()
            for item in selected_items:
                role_data = item.data(0, Qt.UserRole)
                if role_data:
                    if '_' in str(role_data) and item.parent():
                        task_id = item.parent().data(0, Qt.UserRole)
                    else:
                        task_id = role_data
                    selected_task_ids.add(task_id)
            file_info_to_process = {
                task_id: info for task_id, info in self._file_info.items()
                if task_id in selected_task_ids
            }
            if not file_info_to_process:
                self._log("错误: 选中的项目没有对应的文件", "ERROR")
                QMessageBox.warning(self, "错误", "请选择有效的文件")
                return
            self._log(f"将为 {len(file_info_to_process)} 个选中的文件生成脚本", "INFO")
        else:
            file_info_to_process = self._file_info
            self._log(f"将为全部 {len(file_info_to_process)} 个文件生成脚本", "INFO")

        self._generate_script_for_files(file_info_to_process)

    # ==================== 系统托盘 ====================

    def _on_tray_activated(self, reason):
        """左键单击 / 双击托盘图标都唤起主窗口"""
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_main_window()

    def _tray_ready(self):
        """托盘真的可用才敢把窗口收起来，否则窗口藏了就没法叫回来"""
        return (QSystemTrayIcon.isSystemTrayAvailable()
                and self._tray_icon.isVisible())

    def _show_main_window(self):
        """从托盘中恢复主窗口，并还原隐藏前的最大化状态"""
        if self._maximized_before_hide:
            self.showMaximized()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def _exit_app(self):
        """托盘菜单「退出应用」：绕过「关闭到托盘」直接退出"""
        self._really_exiting = True
        self.close()

    def _show_tray_hint(self, msg):
        """收进托盘时气泡提示一次，避免用户以为程序被关掉了"""
        if self._tray_hint_shown:
            return
        self._tray_hint_shown = True
        self._tray_icon.showMessage("Maya Batch Render", msg,
                                    QSystemTrayIcon.Information, 3000)

    def _on_session_end(self, manager):
        """系统关机/注销时放行关闭，否则「关闭到托盘」会把系统关机卡住"""
        self._really_exiting = True

    def _on_window_settings(self):
        """窗口设置：最小化/点关闭时是收进托盘还是按常规处理，以及启动实例限制"""
        from PyQt5.QtWidgets import QRadioButton, QPushButton

        dialog = QDialog(self)
        dialog.setWindowTitle("窗口设置")
        dialog.resize(400, 360)
        layout = QVBoxLayout(dialog)

        # 最小化时的行为
        min_group = QGroupBox("最小化时")
        min_layout = QVBoxLayout(min_group)
        min_tray_radio = QRadioButton("显示在托盘")
        min_taskbar_radio = QRadioButton("显示在任务栏")
        min_tray_radio.setChecked(self._minimize_to_tray)
        min_taskbar_radio.setChecked(not self._minimize_to_tray)
        min_layout.addWidget(min_tray_radio)
        min_layout.addWidget(min_taskbar_radio)
        layout.addWidget(min_group)

        # 点右上角关闭按钮时的行为
        close_group = QGroupBox("点关闭时")
        close_layout = QVBoxLayout(close_group)
        close_tray_radio = QRadioButton("最小化到托盘")
        close_exit_radio = QRadioButton("退出应用")
        close_tray_radio.setChecked(self._close_to_tray)
        close_exit_radio.setChecked(not self._close_to_tray)
        close_layout.addWidget(close_tray_radio)
        close_layout.addWidget(close_exit_radio)
        layout.addWidget(close_group)

        # 启动实例限制
        instance_group = QGroupBox("启动实例")
        instance_layout = QVBoxLayout(instance_group)
        instance_radio_layout = QHBoxLayout()
        single_radio = QRadioButton("只能开一个版本")
        unlimited_radio = QRadioButton("无限开（不限制）")
        single_radio.setChecked(self._single_instance)
        unlimited_radio.setChecked(not self._single_instance)
        instance_radio_layout.addWidget(single_radio)
        instance_radio_layout.addStretch()
        instance_radio_layout.addWidget(unlimited_radio)
        instance_layout.addLayout(instance_radio_layout)
        instance_hint = QLabel("只能开一个：已在运行就直接切回，不再重复启动")
        instance_hint.setStyleSheet("color: #888888; font-size: 12px;")
        instance_layout.addWidget(instance_hint)
        layout.addWidget(instance_group)

        layout.addStretch()

        def apply():
            self._minimize_to_tray = min_tray_radio.isChecked()
            self._close_to_tray = close_tray_radio.isChecked()
            self._single_instance = single_radio.isChecked()
            self._save_settings_to_config()
            self._log("窗口设置已更新: 最小化{}，关闭{}，启动实例{}".format(
                "显示在托盘" if self._minimize_to_tray else "显示在任务栏",
                "最小化到托盘" if self._close_to_tray else "退出应用",
                "只能开一个" if self._single_instance else "不限制数量"), "INFO")
            dialog.accept()

        ok_btn = QPushButton("确定")
        ok_btn.clicked.connect(apply)
        layout.addWidget(ok_btn)
        dialog.exec_()

    def changeEvent(self, event):
        """最小化时按设置决定是留在任务栏还是收进托盘"""
        super().changeEvent(event)
        if (event.type() == QEvent.WindowStateChange and self.isMinimized()
                and self._minimize_to_tray and self._tray_ready()
                and not self._hide_scheduled):
            # 这里不能直接 hide()：showMinimized() 的显示动作还没走完，会被它顶回来。
            # 延到当前事件处理结束之后再收，才真的藏得住
            self._hide_scheduled = True
            QTimer.singleShot(0, self._hide_to_tray)

    def _hide_to_tray(self):
        """最小化收托盘的实际动作（延后执行，见 changeEvent）"""
        self._hide_scheduled = False
        if not self.isMinimized() or not self.isVisible():
            return
        # 最小化不会清掉 WindowMaximized，所以这里的 isMaximized() 仍是最大化前的状态
        self._maximized_before_hide = self.isMaximized()
        self.hide()
        self._show_tray_hint("已收进托盘，双击托盘图标可以重新打开")

    def closeEvent(self, event):
        # 点右上角关闭按钮时，如果设置了「最小化到托盘」，就藏起来而不退出。
        # 只有托盘菜单「退出应用」和系统关机才真正放行。
        # 托盘不可用时不能藏，否则窗口再也叫不回来
        if (not self._really_exiting and self._close_to_tray
                and self._tray_ready()):
            self._save_settings_to_config()
            event.ignore()
            self._maximized_before_hide = self.isMaximized()
            self.hide()
            self._show_tray_hint("已最小化到托盘，双击托盘图标可以重新打开；右键可选择「退出应用」")
            return

        # 分布式模式下检查是否所有任务已完成（包括优先帧状态的任务）
        if self._is_rendering:
            all_done = True
            for task_id, info in self._file_info.items():
                if info.get('status') not in (RenderStatus.COMPLETED, RenderStatus.PRIORITY_COMPLETED):
                    all_done = False
                    break
            if all_done:
                self._is_rendering = False
        
        if self._is_rendering:
            reply = QMessageBox.question(
                self, "确认退出",
                "渲染任务正在运行，确定要退出吗？",
                QMessageBox.Yes | QMessageBox.No
            )
            if reply == QMessageBox.No:
                # 这次退出放弃了，标记要复位，否则下次点关闭按钮会被当成
                # 「托盘退出应用」直接放行，绕过「关闭到托盘」把渲染任务一起带走
                self._really_exiting = False
                event.ignore()
                return

            for task in self._render_tasks.values():
                task.stop()

        # 停止分布式渲染服务
        try:
            self._stop_dist_render_service()
        except Exception:
            pass

        # 停止本地 Worker
        try:
            self._stop_local_worker()
        except Exception:
            pass

        # 等待 Deadline 检测/提交线程结束，避免 QThread 运行中被销毁导致崩溃
        self._wait_deadline_workers()

        # 清理使用说明临时文件
        if self._manual_temp_file and os.path.exists(self._manual_temp_file):
            try:
                os.remove(self._manual_temp_file)
                self._log("已清理使用说明临时文件", "INFO")
            except Exception as e:
                self._log(f"清理使用说明临时文件失败: {e}", "WARNING")
        
        # 保存配置
        self._save_settings_to_config()
        event.accept()
        # 关窗口已不再等同于退出程序（托盘模式需要进程常驻），这里显式收尾
        QApplication.quit()


if __name__ == "__main__":
    # 打包后文本解析用 multiprocessing 起自身作为常驻子进程，必须最先接管：
    # 否则子进程会当成正常启动，重新跑一遍界面和单实例检查
    import multiprocessing
    multiprocessing.freeze_support()
    import traceback
    # 单实例用的本地套接字名，同一用户会话下唯一即可
    SINGLE_INSTANCE_KEY = "MayaBatchRender.SingleInstance.v1"
    try:
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
        app = QApplication(sys.argv)
        # 收进托盘时主窗口会被隐藏，而 Qt 默认「最后一个窗口关闭即退出程序」，
        # 不关掉这个行为，隐藏窗口就等于把整个程序退掉
        app.setQuitOnLastWindowClosed(False)

        # 启动实例限制：只能开一个时，第二个进程把已运行的窗口切回前台后直接退出。
        # 配置要在创建主窗口之前读，否则会先闪出一个新窗口才发现该退出
        single_instance_server = None
        if ConfigManager().get('single_instance', True):
            from PyQt5.QtNetwork import QLocalServer, QLocalSocket
            probe = QLocalSocket()
            probe.connectToServer(SINGLE_INSTANCE_KEY)
            if probe.waitForConnected(300):
                probe.write(b"show")
                probe.flush()
                probe.waitForBytesWritten(300)
                probe.disconnectFromServer()
                sys.exit(0)
            # 上次异常退出可能留下同名的服务端，先清掉再监听
            single_instance_server = QLocalServer()
            QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
            single_instance_server.listen(SINGLE_INSTANCE_KEY)

        window = RenderManager()
        # 系统关机/注销时放行关闭，避免被「关闭到托盘」挡住
        app.commitDataRequest.connect(window._on_session_end)

        if single_instance_server is not None:
            def _activate_existing_window():
                # 把排队的连接收干净，否则每来一个连接都会重复触发
                while single_instance_server.hasPendingConnections():
                    conn = single_instance_server.nextPendingConnection()
                    if conn is None:
                        break
                    conn.readAll()
                    conn.disconnectFromServer()
                    conn.deleteLater()
                window._show_main_window()

            single_instance_server.newConnection.connect(_activate_existing_window)

        window.show()
        sys.exit(app.exec_())
    except Exception as e:
        with open(os.path.join(os.path.dirname(__file__), 'crash.log'), 'w', encoding='utf-8') as f:
            f.write(f"Crash at startup:\n{traceback.format_exc()}\n")
        print(f"CRASH: {e}")
        traceback.print_exc()
        sys.exit(1)
