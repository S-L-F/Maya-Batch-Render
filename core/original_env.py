"""
保存程序启动时的原始环境变量
在导入PyQt5之前就保存，确保环境干净
"""
import os
import sys

# 这个变量会在main.py中初始化
ORIGINAL_ENV: dict = None

# PyInstaller 单文件运行时注入的变量
_PYI_KEYS = (
    "_MEIPASS2",
    "_PYI_APPLICATION_HOME_DIR",
    "_PYI_ARCHIVE_FILE",
    "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_SPLASH_IPC",
)

# 可能包含解包目录的路径型变量
_PATH_KEYS = (
    "PATH",
    "PYTHONPATH",
    "PYTHONHOME",
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QML2_IMPORT_PATH",
    "QML_IMPORT_PATH",
)


def clean_child_env(env: dict) -> dict:
    """去掉 PyInstaller 单文件运行时注入的临时解包目录。

    打包后 bootloader 和 PyQt5 钩子会把解包目录（...\\Temp\\_MEIxxxx）写进
    PATH、QT_PLUGIN_PATH、QML2_IMPORT_PATH 等变量。子进程（Maya / mayapy /
    Render）继承后可能从该目录加载 DLL 并一直占用，导致关闭本程序时
    PyInstaller 删不掉临时目录，弹 “Failed to remove temporary directory”。
    启动子进程前统一用这个函数清理一遍。
    """
    for key in _PYI_KEYS:
        env.pop(key, None)

    meipass = getattr(sys, "_MEIPASS", "")
    if not meipass:
        return env
    root = os.path.normcase(os.path.normpath(meipass))

    for key in _PATH_KEYS:
        value = env.get(key)
        if not value:
            continue
        parts = []
        for part in str(value).split(os.pathsep):
            if not part:
                continue
            try:
                norm = os.path.normcase(os.path.normpath(part))
            except (OSError, ValueError):
                continue
            if norm == root or norm.startswith(root + os.sep):
                continue
            parts.append(part)
        if parts:
            env[key] = os.pathsep.join(parts)
        else:
            env.pop(key, None)

    return env


def init_original_env(env: dict):
    """初始化原始环境变量（在main.py导入PyQt5之前调用）"""
    global ORIGINAL_ENV
    ORIGINAL_ENV = dict(env)


def get_original_env() -> dict:
    """获取原始环境变量的副本（已去掉打包用的临时目录）"""
    if ORIGINAL_ENV is None:
        return clean_child_env(dict(os.environ))
    return clean_child_env(dict(ORIGINAL_ENV))
