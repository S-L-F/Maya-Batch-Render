import json
import os
import sys
import uuid
from typing import List, Dict


class FileListManager:
    def __init__(self, file_list_path: str = None):
        self.file_list_path = file_list_path or self._get_default_file_list_path()
        self.file_list: List[dict] = []  # 改为存储对象：{'id': str, 'file_path': str}
        self.file_status: Dict[str, bool] = {}  # key: task_id
        self.file_settings: Dict[str, dict] = {}  # key: task_id
        self.render_history: Dict[str, dict] = {}  # key: task_id
        self.load()

    def _get_default_file_list_path(self) -> str:
        if getattr(sys, "frozen", False):
            base_dir = os.path.dirname(sys.executable)
        else:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base_dir, "config", "file_list.json")

    def load(self):
        if os.path.exists(self.file_list_path):
            try:
                with open(self.file_list_path, "r", encoding="utf-8") as file:
                    data = json.load(file)
                    if isinstance(data, dict):
                        # 兼容旧格式：如果 files 是字符串列表，转换为新格式
                        raw_files = data.get("files", [])
                        if isinstance(raw_files, list):
                            if raw_files and isinstance(raw_files[0], str):
                                # 旧格式，转换为新格式
                                self.file_list = [{'id': self._generate_id(), 'file_path': f} for f in raw_files]
                            else:
                                self.file_list = raw_files
                        else:
                            self.file_list = []
                        
                        # 兼容旧格式：如果 status/settings/render_history 使用 file_path 作为 key
                        self.file_status = data.get("status", {})
                        self.file_settings = data.get("settings", {})
                        self.render_history = data.get("render_history", {})
                        
                        # 如果是旧格式，需要重新映射键
                        if self.file_list and 'id' not in self.file_list[0]:
                            self._migrate_old_format()
                    else:
                        # 非常旧的格式（纯字符串列表）
                        self.file_list = [{'id': self._generate_id(), 'file_path': f} for f in data]
                        self.file_status = {}
                        self.file_settings = {}
                        self.render_history = {}
            except (json.JSONDecodeError, IOError) as exc:
                print(f"加载文件列表失败: {exc}")
                self.file_list = []
                self.file_status = {}
                self.file_settings = {}
                self.render_history = {}
    
    def _generate_id(self) -> str:
        """生成唯一ID"""
        return str(uuid.uuid4())[:8]
    
    def _migrate_old_format(self):
        """迁移旧格式到新格式（内部使用）"""
        new_status = {}
        new_settings = {}
        new_history = {}
        
        for entry in self.file_list:
            if 'id' in entry and 'file_path' in entry:
                task_id = entry['id']
                file_path = entry['file_path']
                
                # 迁移状态
                if file_path in self.file_status:
                    new_status[task_id] = self.file_status[file_path]
                
                # 迁移设置
                if file_path in self.file_settings:
                    new_settings[task_id] = self.file_settings[file_path]
                
                # 迁移渲染历史
                if file_path in self.render_history:
                    new_history[task_id] = self.render_history[file_path]
        
        self.file_status = new_status
        self.file_settings = new_settings
        self.render_history = new_history

    def save(self):
        try:
            config_dir = os.path.dirname(self.file_list_path)
            if config_dir:
                os.makedirs(config_dir, exist_ok=True)
            with open(self.file_list_path, "w", encoding="utf-8") as file:
                json.dump({
                    "files": self.file_list, 
                    "status": self.file_status, 
                    "settings": self.file_settings,
                    "render_history": self.render_history
                }, file, indent=4, ensure_ascii=False)
            return True
        except IOError as exc:
            print(f"保存文件列表失败: {exc}")
            return False

    def get_file_list(self) -> List[dict]:
        """获取文件列表，每个条目包含 {'id': str, 'file_path': str}"""
        return self.file_list.copy()

    def set_file_list(self, file_list: List[dict]):
        """设置文件列表，每个条目应包含 {'id': str, 'file_path': str}"""
        self.file_list = file_list.copy()
        self.save()

    def add_file(self, file_path: str, task_id: str = None):
        """添加文件，可指定 task_id，否则自动生成"""
        if task_id is None:
            task_id = self._generate_id()
        
        # 检查是否已存在相同的 task_id
        for entry in self.file_list:
            if entry.get('id') == task_id:
                task_id = self._generate_id()  # 生成新的唯一ID
        
        self.file_list.append({'id': task_id, 'file_path': file_path})
        self.save()
        return task_id

    def remove_file_by_id(self, task_id: str, auto_save: bool = True):
        """根据 task_id 删除文件"""
        for i, entry in enumerate(self.file_list):
            if entry.get('id') == task_id:
                del self.file_list[i]
                self.file_status.pop(task_id, None)
                self.file_settings.pop(task_id, None)
                self.render_history.pop(task_id, None)
                if auto_save:
                    self.save()
                return True
        return False

    def remove_file(self, file_path: str):
        """根据文件路径删除文件（兼容旧接口）"""
        for i, entry in enumerate(self.file_list):
            if entry.get('file_path') == file_path:
                task_id = entry.get('id')
                del self.file_list[i]
                if task_id:
                    self.file_status.pop(task_id, None)
                    self.file_settings.pop(task_id, None)
                    self.render_history.pop(task_id, None)
                self.save()
                return

    def get_task_id_by_path(self, file_path: str) -> str:
        """根据文件路径获取 task_id"""
        for entry in self.file_list:
            if entry.get('file_path') == file_path:
                return entry.get('id')
        return None

    def clear(self):
        self.file_list = []
        self.file_status = {}
        self.file_settings = {}
        self.render_history = {}
        self.save()

    def set_file_disabled(self, task_id: str, disabled: bool):
        """设置文件禁用状态（使用 task_id）"""
        self.file_status[task_id] = disabled
        self.save()

    def is_file_disabled(self, task_id: str) -> bool:
        """检查文件是否禁用（使用 task_id）"""
        return self.file_status.get(task_id, False)

    def set_file_setting(self, task_id: str, key: str, value):
        """设置文件设置（使用 task_id）"""
        if task_id not in self.file_settings:
            self.file_settings[task_id] = {}
        self.file_settings[task_id][key] = value
        self.save()

    def get_file_setting(self, task_id: str, key: str, default=None):
        """获取文件设置（使用 task_id）"""
        return self.file_settings.get(task_id, {}).get(key, default)

    def clear_file_setting(self, task_id: str, key: str):
        """清除文件设置（使用 task_id）"""
        if task_id in self.file_settings and key in self.file_settings[task_id]:
            del self.file_settings[task_id][key]
            self.save()

    def get_all_file_settings(self, task_id: str) -> dict:
        """获取文件所有设置（使用 task_id）"""
        settings = self.file_settings.get(task_id, {}).copy()
        return settings

    def set_no_preset_flag(self, task_id: str):
        """设置无预设标记（使用 task_id）"""
        if task_id not in self.file_settings:
            self.file_settings[task_id] = {}
        self.file_settings[task_id]['_no_preset'] = True
        self.save()

    def clear_no_preset_flag(self, task_id: str):
        """清除无预设标记（使用 task_id）"""
        if task_id in self.file_settings and '_no_preset' in self.file_settings[task_id]:
            del self.file_settings[task_id]['_no_preset']
            if not self.file_settings[task_id]:
                del self.file_settings[task_id]
            self.save()

    def set_render_status(self, task_id: str, status: str, message: str = "", timestamp: str = "", render_duration: str = ""):
        """设置渲染状态（使用 task_id）"""
        self.render_history[task_id] = {
            'status': status,
            'message': message,
            'timestamp': timestamp,
            'render_duration': render_duration
        }
        self.save()

    def get_render_status(self, task_id: str) -> dict:
        """获取渲染状态（使用 task_id）"""
        return self.render_history.get(task_id, {})

    def clear_render_status(self, task_id: str):
        """清除渲染状态（使用 task_id）"""
        if task_id in self.render_history:
            del self.render_history[task_id]
            self.save()

    def set_priority_frames_completed(self, task_id: str, remaining_frames: list):
        """保存优先帧完成状态到 render_history，重启后可恢复（使用 task_id）"""
        from datetime import datetime
        self.render_history[task_id] = {
            'status': '优先帧完成',
            'message': '优先帧完成',
            'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'render_duration': '',
            'remaining_frames': remaining_frames
        }
        self.save()

    def get_priority_frames_completed(self, task_id: str) -> dict:
        """获取优先帧完成状态，返回 {'completed': bool, 'remaining_frames': list}（使用 task_id）"""
        history = self.render_history.get(task_id, {})
        if history.get('status') == '优先帧完成':
            return {
                'completed': True,
                'remaining_frames': history.get('remaining_frames', [])
            }
        return {'completed': False, 'remaining_frames': []}

    def clear_priority_frames_completed(self, task_id: str):
        """清除优先帧完成状态（使用 task_id）"""
        if task_id in self.render_history:
            if self.render_history[task_id].get('status') == '优先帧完成':
                del self.render_history[task_id]
            else:
                self.render_history[task_id].pop('remaining_frames', None)
        self.save()
