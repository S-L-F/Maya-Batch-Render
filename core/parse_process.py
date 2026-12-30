# -*- coding: utf-8 -*-
"""把 .ma 文本解析放到独立进程里执行。

文本解析（正则扫描）是纯 Python 的 CPU 活，即使放在 QThread 里也照样要抢
GIL：大场景解析期间界面线程拿不到执行权，窗口会掉帧、拖不动。这里用一个
「按需启动、之后复用」的常驻子进程承担解析，界面线程只做一次管道收发。

- 小文件（TEXT_PARSE_PROCESS_THRESHOLD 以下）解析只要几十毫秒，就地解析，
  不付进程启动和通信的开销。
- 大文件走子进程，首次会付一次进程启动开销，后续复用同一个进程。
- 子进程崩溃或超时会被杀掉，下一次解析自动重建。
"""
import os
import time
import threading
import multiprocessing

from .file_parser import FileParser, ParseCancelled

# 超过这个大小才值得付出进程启动/通信开销（SHA 级别的小场景解析不足 50ms）
TEXT_PARSE_PROCESS_THRESHOLD = 4 * 1024 * 1024

# 单个文件的解析超时。大场景正则在秒级完成，超过这个时间说明卡死了，
# 杀掉进程报错比让用户一直等下去好。
TEXT_PARSE_TIMEOUT = 120


def _child_loop(conn):
    """常驻解析子进程：收一个任务 -> 解析 -> 回传结果或错误，然后继续等下一条。"""
    while True:
        try:
            task = conn.recv()
        except (EOFError, OSError):
            return
        if task is None:
            return
        try:
            layers, settings = FileParser(**task).parse()
        except BaseException as exc:
            try:
                conn.send(('error', str(exc)))
            except Exception:
                return
            continue
        try:
            conn.send(('ok', layers, settings))
        except Exception:
            return


class _ParseProcess(object):
    """常驻解析子进程的句柄。

    多个工作线程可能同时提交解析（主界面队列 + 对话框），用锁串行化：
    解析本身是 CPU 密集的，并行跑反而互相拖慢。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._conn = None

    def _spawn(self):
        # Windows 只有 spawn，显式指定以免将来被父进程状态影响；
        # spawn 会重新执行本程序（打包后是自身 exe），listener 由 freeze_support 接管
        ctx = multiprocessing.get_context('spawn')
        parent_conn, child_conn = ctx.Pipe()
        proc = ctx.Process(target=_child_loop, args=(child_conn,), daemon=True)
        proc.start()
        # 父进程必须关掉子端句柄，否则子进程退出后管道不会出现 EOF
        child_conn.close()
        self._proc = proc
        self._conn = parent_conn

    def _discard(self):
        conn, proc = self._conn, self._proc
        self._conn = None
        self._proc = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if proc is not None:
            try:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(3)
            except Exception:
                pass

    def request(self, task, timeout=TEXT_PARSE_TIMEOUT, cancel_token=None):
        with self._lock:
            if cancel_token is not None and cancel_token.is_cancelled():
                raise ParseCancelled("解析已取消")
            if self._proc is None or not self._proc.is_alive():
                self._discard()
                self._spawn()
            try:
                self._conn.send(task)
                deadline = time.time() + timeout
                reply = None
                while reply is None:
                    if self._conn.poll(0.1):
                        reply = self._conn.recv()
                        break
                    # 取消时直接杀掉子进程：光不再等待，子进程还会继续吃 CPU
                    if cancel_token is not None and cancel_token.is_cancelled():
                        self._discard()
                        raise ParseCancelled("解析已取消")
                    if time.time() > deadline:
                        self._discard()
                        raise RuntimeError(
                            '文本解析进程 %d 秒内没有返回结果，已终止' % timeout)
            except (EOFError, OSError) as exc:
                self._discard()
                raise RuntimeError('文本解析进程异常退出: %s' % exc)
        if reply[0] == 'ok':
            return reply[1], reply[2]
        raise RuntimeError(reply[1])

    def shutdown(self):
        with self._lock:
            if self._proc is not None and self._proc.is_alive():
                try:
                    self._conn.send(None)
                except Exception:
                    pass
            self._discard()


_parse_process = _ParseProcess()


def parse_text_file(file_path, cancel_token=None, **parser_kwargs):
    """解析 .ma 文本文件（不启动 Maya）：小文件就地解析，大文件交给子进程。

    cancel_token 为用户取消令牌，大文件解析期间会被轮询；命中就杀掉子进程。
    """
    try:
        size = os.path.getsize(file_path)
    except OSError:
        size = 0
    if size <= TEXT_PARSE_PROCESS_THRESHOLD:
        return FileParser(file_path, cancel_token=cancel_token, **parser_kwargs).parse()
    task = dict(parser_kwargs)
    task['file_path'] = file_path
    return _parse_process.request(task, cancel_token=cancel_token)


def shutdown_parse_process():
    """退出程序时收掉常驻子进程（daemon 进程本身会随父进程结束，这里主动收更干净）。"""
    _parse_process.shutdown()
