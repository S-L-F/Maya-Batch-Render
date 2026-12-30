"""Deadline 10 作业提交支持（MayaBatch 插件）。

不依赖 Deadline 的 Python 库：生成 jobInfo / pluginInfo 临时文件后调用本机的
``deadlinecommand -SubmitJob``，这样源码运行和 PyInstaller 打包后的 exe 都能用。
"""

import os
import re
import shutil
import subprocess
import tempfile
import uuid
from typing import Iterable, List, Optional, Tuple


class DeadlineError(Exception):
    """Deadline 未安装、连接失败或提交失败。"""


# 主界面渲染器名称 → Deadline MayaBatch 插件的 Renderer 值
RENDERER_TO_DEADLINE = {
    "Arnold": "arnold",
    "V-Ray": "vray",
    "Redshift": "redshift",
    "Maya Software": "mayaSoftware",
    "Pencil+ 4 Line": "pencil4line",
    "Maya Hardware": "mayaHardware",
    "Maya Hardware 2.0": "mayaHardware2",
    "RenderMan": "renderman22",
    "Mental Ray": "mentalRay",
    "Octane": "octaneRender",
    "IRay": "ifmIrayPhotoreal",
    "FinalRender": "finalRender",
}

_CREATE_NO_WINDOW = 0x08000000


def find_deadlinecommand() -> Optional[str]:
    """按 DEADLINE_PATH → PATH → 常见安装目录的顺序查找 deadlinecommand。"""
    candidates = []

    deadline_path = os.environ.get("DEADLINE_PATH", "").strip()
    if deadline_path:
        candidates.append(os.path.join(deadline_path, "deadlinecommand.exe"))
        candidates.append(os.path.join(deadline_path, "deadlinecommand"))

    which = shutil.which("deadlinecommand")
    if which:
        candidates.append(which)

    for root_key in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(root_key)
        if not root:
            continue
        for folder in ("Deadline10", "Deadline"):
            candidates.append(os.path.join(root, "Thinkbox", folder, "bin", "deadlinecommand.exe"))
    candidates.extend([
        r"C:\Program Files\Thinkbox\Deadline10\bin\deadlinecommand.exe",
        r"A:\Program Files\Thinkbox\Deadline10\bin\deadlinecommand.exe",
    ])

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def is_available() -> bool:
    return find_deadlinecommand() is not None


def _run(arguments: List[str], timeout: int = 60) -> str:
    executable = find_deadlinecommand()
    if not executable:
        raise DeadlineError("未找到 deadlinecommand，请确认已安装 Deadline 并设置 DEADLINE_PATH")

    creationflags = _CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            [executable] + arguments,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise DeadlineError("deadlinecommand 执行超时（%s 秒）" % timeout)
    except OSError as exc:
        raise DeadlineError("无法启动 deadlinecommand: %s" % exc)

    text = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else str(output)
    if proc.returncode != 0:
        raise DeadlineError(text.strip() or "deadlinecommand 返回错误码 %s" % proc.returncode)
    return text


def get_repository_path() -> str:
    return _run(["-GetRepositoryPath"], timeout=30).strip()


def _get_names(command: str, repository: str = "") -> List[str]:
    if repository:
        # RunCommandForRepository 里的子命令不带前导短横线
        text = _run(["-RunCommandForRepository", "Direct", repository, command.lstrip("-")], timeout=30)
    else:
        text = _run([command], timeout=30)
    return [line.strip() for line in text.splitlines() if line.strip()]


def get_pool_names(repository: str = "") -> List[str]:
    return _get_names("-GetPoolNames", repository)


def get_group_names(repository: str = "") -> List[str]:
    return _get_names("-GetGroupNames", repository)


def check_repository(repository: str) -> str:
    """验证手动填写的仓库地址，返回该路径。

    用 GetRepositoryVersion 校验：GetRepositoryRoot 在路径无效时会静默回退到本机
    默认仓库，没法用来判断手动填写的地址是否可用。
    """
    if not repository:
        raise DeadlineError("仓库地址为空")
    _run(["-RunCommandForRepository", "Direct", repository, "GetRepositoryVersion"], timeout=30)
    return repository.strip()


def build_frame_string(start, end, by_step=1) -> str:
    """把工具里的帧范围转成 Deadline 的帧列表：1-100、1-100x2、1,3,5。"""
    try:
        start_value = float(start)
        end_value = float(end)
    except (TypeError, ValueError):
        return ""

    try:
        step = float(by_step) if by_step not in (None, "") else 1.0
    except (TypeError, ValueError):
        step = 1.0
    if step <= 0:
        step = 1.0
    if end_value < start_value:
        start_value, end_value = end_value, start_value

    if step.is_integer():
        first = int(round(start_value))
        last = int(round(end_value))
        step_int = int(round(step))
        if step_int == 1:
            return str(first) if first == last else "%d-%d" % (first, last)
        return "%d-%dx%d" % (first, last, step_int)

    frames = []
    value = start_value
    while value <= end_value + 1e-6:
        frames.append("%g" % value)
        value += step
    return ",".join(frames)


def _clean(value) -> str:
    """jobInfo 的一行一个字段，值里的换行会破坏格式。"""
    return str(value if value is not None else "").replace("\r", " ").replace("\n", " ")


def _clean_worker_list(value) -> str:
    """Whitelist/Blacklist 按逗号拆分，名字两侧多出的空格会被当成另一台机器。"""
    names = []
    for part in re.split(r"[,;\r\n]+", str(value or "")):
        name = part.strip()
        if name and name not in names:
            names.append(name)
    return ",".join(names)


def _bool(value) -> str:
    return "True" if value else "False"


def build_job_info(name: str, batch_name: str, frames: str, pool: str = "none",
                   group: str = "none", priority: int = 50, chunk_size: int = 1,
                   suspended: bool = False, comment: str = "",
                   env_vars: Optional[Iterable[Tuple[str, str]]] = None,
                   machine_limit: int = 0, worker_list_mode: str = "allow",
                   worker_list: str = "",
                   output_dirs: Optional[Iterable[str]] = None,
                   output_files: Optional[Iterable[str]] = None) -> str:
    lines = [
        "Plugin=MayaBatch",
        "Name=" + _clean(name),
        "BatchName=" + _clean(batch_name or name),
        "Comment=" + _clean(comment),
        "Pool=" + _clean(pool or "none"),
        "SecondaryPool=",
        "Group=" + _clean(group or "none"),
        "Priority=%d" % int(priority),
        "MachineLimit=%d" % max(0, int(machine_limit or 0)),
        "ConcurrentTasks=1",
        "OnJobComplete=Nothing",
        "TaskTimeoutMinutes=0",
        "MinRenderTimeMinutes=0",
        "EnableAutoTimeout=False",
        "Department=",
        "LimitGroups=",
        "JobDependencies=",
        "Frames=" + _clean(frames),
        "ChunkSize=%d" % max(1, int(chunk_size)),
    ]
    if worker_list_mode == "deny":
        lines.append("Blacklist=" + _clean_worker_list(worker_list))
    else:
        lines.append("Whitelist=" + _clean_worker_list(worker_list))
    if suspended:
        lines.append("InitialStatus=Suspended")
    # Monitor 的右键菜单依赖作业级输出信息：
    # OutputDirectory# 启用 Explore Output，OutputFilename# 启用 View Output
    for index, directory in enumerate(output_dirs or []):
        if directory:
            lines.append("OutputDirectory%d=%s" % (index, _clean(directory)))
    for index, filename in enumerate(output_files or []):
        if filename:
            lines.append("OutputFilename%d=%s" % (index, _clean(filename)))
    for index, (key, value) in enumerate(env_vars or []):
        lines.append("EnvironmentKeyValue%d=%s=%s" % (index, _clean(key), _clean(value)))
    return "\n".join(lines) + "\n"


def build_plugin_info(scene_file: str, version: str, project_path: str = "",
                      output_path: str = "", renderer: str = "mayaSoftware",
                      render_layer: str = "", using_render_layers: bool = False,
                      legacy_layers: bool = False, camera: str = "",
                      skip_existing: bool = False, max_processors: int = 0) -> str:
    lines = [
        "Renderer=" + _clean(renderer),
        "UsingRenderLayers=" + _bool(using_render_layers),
        "RenderLayer=" + _clean(render_layer),
        "Version=" + _clean(version),
        "Build=64bit",
        "SceneFile=" + _clean(scene_file),
        "ProjectPath=" + _clean(project_path),
        "OutputFilePath=" + _clean(output_path),
        "OutputFilePrefix=",
        "Camera=" + _clean(camera),
        "Animation=True",
        "UseLegacyRenderLayers=" + _bool(legacy_layers),
        "StrictErrorChecking=True",
        "SkipExistingFrames=" + _bool(skip_existing),
    ]
    if int(max_processors or 0) > 0:
        lines.append("MaxProcessors=%d" % int(max_processors))
    return "\n".join(lines) + "\n"


def parse_job_ids(output: str) -> List[str]:
    """从 deadlinecommand 输出里取 JobID（正常是 24 位十六进制）。"""
    ids = []
    for match in re.finditer(r"Job\s*ID\s*[=:]\s*([0-9a-fA-F]{16,})", output or ""):
        ids.append(match.group(1))
    if not ids:
        for match in re.finditer(r"\b([0-9a-f]{24,})\b", output or ""):
            ids.append(match.group(1))
    return list(dict.fromkeys(ids))


def submit_job(job_info: str, plugin_info: str, label: str = "job",
               repository: str = "") -> Tuple[str, List[str]]:
    """提交单个作业，返回 (原始输出, JobID 列表)。失败时抛出 DeadlineError。

    指定 repository 时通过 RunCommandForRepository 提交到该仓库；
    否则使用本机 deadlinecommand 默认连接的仓库。
    """
    temp_dir = os.path.join(tempfile.gettempdir(), "maya_batch_render_deadline")
    os.makedirs(temp_dir, exist_ok=True)

    safe_label = re.sub(r"[^0-9A-Za-z_.-]+", "_", label or "job")[:40] or "job"
    base = "%s_%s" % (safe_label, uuid.uuid4().hex[:8])
    job_file = os.path.join(temp_dir, base + ".job")
    plugin_file = os.path.join(temp_dir, base + "_plugin.job")

    if repository:
        arguments = ["-RunCommandForRepository", "Direct", repository, "SubmitJob", job_file, plugin_file]
    else:
        arguments = ["-SubmitJob", job_file, plugin_file]

    try:
        with open(job_file, "w", encoding="utf-8", newline="\n") as file:
            file.write(job_info)
        with open(plugin_file, "w", encoding="utf-8", newline="\n") as file:
            file.write(plugin_info)
        output = _run(arguments, timeout=120)
    except DeadlineError as exc:
        # 提交失败时保留临时文件，方便排查；路径写进日志
        raise DeadlineError("%s（作业信息保留在 %s）" % (exc, temp_dir))

    for path in (job_file, plugin_file):
        try:
            os.remove(path)
        except OSError:
            pass
    return output, parse_job_ids(output)
