import json
import os
import sys
from typing import Any, Dict, List, Optional


class TaskHistoryManager:
    """任务历史记录管理器 - 使用单独文件存储任务历史"""
    
    def __init__(self, history_path: str = None):
        self.history_path = history_path or self._get_default_history_path()
        self._history: Dict[str, dict] = {}
        # 本次运行中任务的实际开始时间，写入历史时一并带上（不单独落盘）
        self._pending_start_times: Dict[str, str] = {}
        self.load_history()
    
    def _get_default_history_path(self) -> str:
        """获取默认的任务历史记录文件路径"""
        if getattr(sys, "frozen", False):
            base_dir = os.path.dirname(sys.executable)
        else:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base_dir, "config", "task_history.json")
    
    def load_history(self):
        """从文件加载任务历史记录"""
        if os.path.exists(self.history_path):
            try:
                with open(self.history_path, "r", encoding="utf-8") as file:
                    self._history = json.load(file)
            except (json.JSONDecodeError, IOError) as exc:
                print(f"加载任务历史记录失败: {exc}")
                self._history = {}
    
    def save_history(self):
        """保存任务历史记录到文件"""
        try:
            history_dir = os.path.dirname(self.history_path)
            if history_dir:
                os.makedirs(history_dir, exist_ok=True)
            with open(self.history_path, "w", encoding="utf-8") as file:
                json.dump(self._history, file, indent=4, ensure_ascii=False)
            return True
        except IOError as exc:
            print(f"保存任务历史记录失败: {exc}")
            return False
    
    def set_start_time(self, task_id: str, start_time: str):
        """记录任务本次渲染的开始时间，下次 add_history 时写进记录里"""
        self._pending_start_times[task_id] = start_time

    def add_history(self, task_id: str, status: str, timestamp: str, message: str = "", output_path: str = "", file_path: str = "", render_duration: str = ""):
        """添加任务历史记录"""
        existing = self._history.get(task_id, {})
        # 优先用本次运行的开始时间；没有则沿用旧记录，避免重复写入时丢失
        render_start_time = (self._pending_start_times.get(task_id)
                             or existing.get('render_start_time', ''))
        self._history[task_id] = {
            "status": status,
            "timestamp": timestamp,
            "message": message,
            "output_path": output_path,
            "file_path": file_path,
            "render_duration": render_duration,
            "render_start_time": render_start_time
        }
        self.save_history()
    
    def get_history(self) -> Dict[str, dict]:
        """获取所有任务历史记录"""
        return self._history
    
    def clear_history(self):
        """清空所有任务历史记录"""
        self._history = {}
        self.save_history()
    
    def get_history_by_id(self, task_id: str) -> Optional[dict]:
        """根据任务ID获取历史记录"""
        return self._history.get(task_id)
    
    def remove_history(self, task_id: str):
        """删除指定任务的历史记录"""
        self._pending_start_times.pop(task_id, None)
        if task_id in self._history:
            del self._history[task_id]
            self.save_history()