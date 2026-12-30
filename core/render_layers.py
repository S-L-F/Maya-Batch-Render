"""渲染层系统（传统渲染层 / Render Setup）的共用判定逻辑。

非分布式和分布式渲染都要在渲染前决定：场景到底是哪套层系统。
解析结果里带回的层系统最可靠；没有解析结果时，.ma 是文本，扫一下
createNode renderSetup 就能判断（与解析器 auto 模式的判定一致）。
"""
import re
from decimal import Decimal

# 让 Maya 以传统渲染层模式启动的环境变量（等价于首选项切「传统渲染层」）
LEGACY_LAYERS_ENV = "MAYA_ENABLE_LEGACY_RENDER_LAYERS"


def frame_decimal(value):
    if isinstance(value, bool):
        raise ValueError(f'无效帧号: {value!r}')
    try:
        number = Decimal(str(value).strip())
    except (TypeError, ValueError, ArithmeticError):
        raise ValueError(f'无效帧号或步长: {value!r}') from None
    if not number.is_finite():
        raise ValueError(f'帧号和步长必须是有限数字，收到 {value!r}')
    return number


def frame_number(value):
    number = frame_decimal(value)
    return int(number) if number == number.to_integral_value() else float(number)


def frame_integer(value):
    number = frame_decimal(value)
    if number != number.to_integral_value():
        raise ValueError(f'输出帧编号必须是整数，收到 {value!r}')
    return int(number)


def frame_key(value):
    return format(frame_decimal(value), 'f')


def sample_frames(start, end, step):
    first, last, stride = (frame_decimal(v) for v in (start, end, step))
    if stride <= 0:
        raise ValueError('步长必须大于 0')
    count = int((last - first) // stride) + 1
    if count < 1:
        return []
    return [frame_number(first + i * stride) for i in range(count)]


def build_frame_plan(data):
    """返回采样时间与输出文件整数编号的一一映射。

    Maya 允许 -b 0.5 这类时间采样；官网场渲染流程要求另开重新编号，
    使输出扩展名成为从起始号开始的整数序列。
    """
    if data.get('seq_frames'):
        samples = sorted({frame_number(v) for v in data['seq_frames']},
                         key=lambda v: frame_decimal(v))
    else:
        start = data.get('start_frame', 1)
        end = data.get('end_frame', 100)
        step = data.get('by_frame', 1)
        if start in (None, '') or end in (None, '') or step in (None, ''):
            return []
        samples = sample_frames(start, end, step)

    renumber = bool(data.get('renumber_frames')) or any(
        frame_decimal(v) != frame_decimal(v).to_integral_value() for v in samples)
    if not renumber:
        return [{'sample': frame_integer(v), 'output': frame_integer(v)} for v in samples]

    output_start = frame_integer(data.get('output_start_frame', 1))
    output_step = frame_integer(data.get('output_by_frame', 1))
    if output_step <= 0:
        raise ValueError('输出编号步长必须是正整数')
    return [{'sample': sample, 'output': output_start + i * output_step}
            for i, sample in enumerate(samples)]


def validate_layer_frames(data):
    plan = build_frame_plan(data)
    for key in ('start_frame', 'end_frame'):
        value = data.get(key)
        if value not in (None, ''):
            frame_number(value)
    step = data.get('by_frame')
    if step not in (None, ''):
        if frame_decimal(step) <= 0:
            raise ValueError('采样步长必须大于 0')
    for key in ('seq_frames', 'priority_frames'):
        for value in data.get(key) or []:
            frame_number(value)
    if data.get('renumber_frames') or any(
            frame_decimal(p['sample']) != frame_decimal(p['output']) for p in plan):
        frame_integer(data.get('output_start_frame', 1))
        output_step = frame_integer(data.get('output_by_frame', 1))
        if output_step <= 0:
            raise ValueError('输出编号步长必须是正整数')


def detect_layer_mode(file_path: str) -> str:
    """按文件内容判断层系统，返回 legacy / renderSetup / ''（无法判断）。

    .ma 可以流式扫描，.mb 是二进制判断不了，返回空。
    """
    if not file_path or not file_path.lower().endswith('.ma'):
        return ''
    pattern = re.compile(r'createNode\s+renderSetup\b')
    tail = ''
    try:
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            while True:
                chunk = f.read(4 * 1024 * 1024)
                if not chunk:
                    return 'legacy'
                # 拼接上一块的尾部，避免关键字正好被切在块边界
                if pattern.search(tail + chunk):
                    return 'renderSetup'
                tail = chunk[-64:]
    except OSError:
        return ''


def resolve_layer_mode(render_layer_mode: str, file_path: str) -> str:
    """优先用解析结果里的层系统，没有就按文件内容探测。"""
    if render_layer_mode in ('legacy', 'renderSetup'):
        return render_layer_mode
    return detect_layer_mode(file_path)


def apply_legacy_layer_env(env: dict, render_layer_mode: str, file_path: str) -> str:
    """传统渲染层场景给 Maya 进程注入环境变量，返回最终判定到的层系统。"""
    mode = resolve_layer_mode(render_layer_mode, file_path)
    if mode == 'legacy':
        env[LEGACY_LAYERS_ENV] = "1"
    return mode
