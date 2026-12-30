import json
import os
import sys
from typing import Any, Dict, List, Optional


class ConfigManager:
    DEFAULT_CONFIG = {
        "env_vars": [],
        "plugins": [],
        "maya_version": "",
        "output_path": "",
        "output_template": "",
        "output_template_enabled": False,
        "timeout_enabled": True,
        "timeout": 1440,
        "include_default_layer": False,
        "skip_existing_frames": False,
        "skip_renderer": None,
        "renderer": None,
        "renderer_global_enabled": False,
        "log_enabled": False,
        "presets": {},
        "env_presets": {},
        "file_presets": {},
        "file_settings": {},
        "file_list": [],
        "default_preset": None,
        "env_expansion_depth": 10,
        "column_order": None,
        # 新添加的持久化设置
        "parse_file_enabled": False,
        "mayapy_parse_enabled": False,
        "parse_preview_enabled": False,
        "persistent_process_render": False,
        # 渲染过程中新添加的文件是否自动排入当前队列继续渲染
        "auto_render_added_files": False,
        "play_sound_on_complete": False,
        "show_notification_on_complete": False,
        # 窗口设置：最小化/点关闭时是收进托盘还是按常规处理
        "minimize_to_tray": False,
        "close_to_tray": False,
        # 启动实例：True 只能开一个（已在运行就切回原窗口），False 不限
        "single_instance": True,
        # Arnold 逐帧进度（需给渲染命令追加 -ai:lve，参数名待产线验证，默认关闭）
        "arnold_frame_progress": False,
        # 分布式渲染设置
        "dist_render_enabled": False,
        "dist_render_mode": "Master (主控)",
        "dist_render_port": 9999,
        "dist_master_address": "",
        "dist_master_as_worker": False,
        "dist_master_worker_count": 1,
        # Deadline 提交设置
        "deadline_repository": "",
        "deadline_repo_locked": False,
        "deadline_job_prefix": "",
        "deadline_comment": "Maya Batch_Render 提交",
        "deadline_pool": "none",
        "deadline_group": "none",
        "deadline_priority": 50,
        "deadline_chunk_size": 1,
        "deadline_suspend": False,
        "deadline_skip_existing": False,
        "deadline_pass_env": False,
        "deadline_machine_limit": 0,
        "deadline_worker_list": "",
        "deadline_worker_list_mode": "allow",
        "deadline_output_filename": "",
    }

    def __init__(self, config_path: str = None):
        self.config_path = config_path or self._get_default_config_path()
        self.config = self.DEFAULT_CONFIG.copy()
        self.load_config()

    def _get_default_config_path(self) -> str:
        if getattr(sys, "frozen", False):
            base_dir = os.path.dirname(sys.executable)
        else:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base_dir, "config", "config.json")

    def load_config(self):
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as file:
                    saved_config = json.load(file)
                self.config.update(saved_config)
                # 迁移：将旧版字典格式的环境变量转换为列表格式
                if isinstance(self.config.get("env_vars"), dict):
                    old_env_vars = self.config["env_vars"]
                    self.config["env_vars"] = [
                        {"name": k, "value": v} for k, v in old_env_vars.items()
                    ]
            except (json.JSONDecodeError, IOError) as exc:
                print(f"加载配置文件失败: {exc}")
                self.config = self.DEFAULT_CONFIG.copy()

    def save_config(self):
        try:
            config_dir = os.path.dirname(self.config_path)
            if config_dir:
                os.makedirs(config_dir, exist_ok=True)
            with open(self.config_path, "w", encoding="utf-8") as file:
                json.dump(self.config, file, indent=4, ensure_ascii=False)
            return True
        except IOError as exc:
            print(f"保存配置文件失败: {exc}")
            return False

    def get(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def set(self, key: str, value: Any):
        self.config[key] = value

    def get_env_vars(self) -> List[Dict[str, str]]:
        return self.config.get("env_vars", [])

    def set_env_vars(self, env_vars: List[Dict[str, str]]):
        self.config["env_vars"] = env_vars

    def get_plugins(self) -> List[str]:
        return self.config.get("plugins", [])

    def set_plugins(self, plugins: List[str]):
        self.config["plugins"] = plugins

    def get_maya_version(self) -> str:
        return self.config.get("maya_version", "")

    def set_maya_version(self, version: str):
        self.config["maya_version"] = version

    def get_output_path(self) -> str:
        return self.config.get("output_path", "")

    def set_output_path(self, path: str):
        self.config["output_path"] = path

    def get_output_template(self) -> str:
        return self.config.get("output_template", "")

    def set_output_template(self, template: str):
        self.config["output_template"] = template

    def get_output_template_enabled(self) -> bool:
        return self.config.get("output_template_enabled", False)

    def set_output_template_enabled(self, enabled: bool):
        self.config["output_template_enabled"] = enabled

    def get_timeout_enabled(self) -> bool:
        return self.config.get("timeout_enabled", True)

    def set_timeout_enabled(self, enabled: bool):
        self.config["timeout_enabled"] = enabled

    def get_timeout(self) -> int:
        return self.config.get("timeout", 1440)

    def set_timeout(self, timeout: int):
        self.config["timeout"] = timeout

    def get_shutdown_timeout_enabled(self) -> bool:
        return self.config.get("shutdown_timeout_enabled", False)

    def set_shutdown_timeout_enabled(self, enabled: bool):
        self.config["shutdown_timeout_enabled"] = enabled

    def get_shutdown_timeout(self) -> int:
        return self.config.get("shutdown_timeout", 60)

    def set_shutdown_timeout(self, shutdown_timeout: int):
        self.config["shutdown_timeout"] = shutdown_timeout

    def get_include_default_layer(self) -> bool:
        return self.config.get("include_default_layer", False)

    def set_include_default_layer(self, value: bool):
        self.config["include_default_layer"] = value

    def get_skip_existing_frames(self) -> bool:
        return self.config.get("skip_existing_frames", False)

    def set_skip_existing_frames(self, value: bool):
        self.config["skip_existing_frames"] = value

    def get_skip_compatible_mode(self) -> bool:
        return self.config.get("skip_compatible_mode", False)

    def set_skip_compatible_mode(self, value: bool):
        self.config["skip_compatible_mode"] = value

    def get_skip_renderer(self) -> str:
        return self.config.get("skip_renderer", None)

    def set_skip_renderer(self, value: str):
        self.config["skip_renderer"] = value

    def get_renderer(self) -> str:
        return self.config.get("renderer", None)

    def set_renderer(self, value: str):
        self.config["renderer"] = value

    def get_renderer_global_enabled(self) -> bool:
        return self.config.get("renderer_global_enabled", False)

    def set_renderer_global_enabled(self, value: bool):
        self.config["renderer_global_enabled"] = value

    def get_mayapy_parse_enabled(self) -> bool:
        return self.config.get("mayapy_parse_enabled", False)

    def set_mayapy_parse_enabled(self, value: bool):
        self.config["mayapy_parse_enabled"] = value

    def get_log_enabled(self) -> bool:
        return self.config.get("log_enabled", False)

    def set_log_enabled(self, value: bool):
        self.config["log_enabled"] = value

    def get_env_expansion_depth(self) -> int:
        return self.config.get("env_expansion_depth", 10)

    def set_env_expansion_depth(self, depth: int):
        self.config["env_expansion_depth"] = depth

    def get_column_order(self):
        import base64
        order = self.config.get("column_order", None)
        if order:
            try:
                return base64.b64decode(order)
            except:
                return None
        return None

    def set_column_order(self, order):
        import base64
        if order:
            self.config["column_order"] = base64.b64encode(order).decode('utf-8')
        else:
            self.config["column_order"] = None

    def reset_to_default(self):
        self.config = self.DEFAULT_CONFIG.copy()
        self.save_config()

    def get_presets(self) -> Dict[str, dict]:
        return self.config.get("presets", {})

    def set_presets(self, presets: Dict[str, dict]):
        self.config["presets"] = presets

    def get_preset(self, preset_name: str) -> Optional[dict]:
        presets = self.config.get("presets", {})
        return presets.get(preset_name)

    def save_preset(self, preset_name: str, preset_data: dict):
        presets = self.config.get("presets", {})
        presets[preset_name] = preset_data
        self.config["presets"] = presets

    def delete_preset(self, preset_name: str):
        presets = self.config.get("presets", {})
        if preset_name in presets:
            del presets[preset_name]
            self.config["presets"] = presets

    def get_env_presets(self) -> Dict[str, dict]:
        return self.config.get("env_presets", {})

    def save_env_preset(self, preset_name: str, env_vars: list):
        env_presets = self.config.get("env_presets", {})
        env_presets[preset_name] = {'env_vars': env_vars}
        self.config["env_presets"] = env_presets

    def delete_env_preset(self, preset_name: str):
        env_presets = self.config.get("env_presets", {})
        if preset_name in env_presets:
            del env_presets[preset_name]
            self.config["env_presets"] = env_presets

    def get_plugin_presets(self) -> Dict[str, dict]:
        return self.config.get("plugin_presets", {})

    def save_plugin_preset(self, preset_name: str, plugins: list):
        plugin_presets = self.config.get("plugin_presets", {})
        plugin_presets[preset_name] = {'plugins': plugins}
        self.config["plugin_presets"] = plugin_presets

    def delete_plugin_preset(self, preset_name: str):
        plugin_presets = self.config.get("plugin_presets", {})
        if preset_name in plugin_presets:
            del plugin_presets[preset_name]
            self.config["plugin_presets"] = plugin_presets

    def get_file_preset(self, file_name: str) -> Optional[str]:
        file_presets = self.config.get("file_presets", {})
        return file_presets.get(file_name)

    def set_file_preset(self, file_name: str, preset_name: str):
        file_presets = self.config.get("file_presets", {})
        file_presets[file_name] = preset_name
        self.config["file_presets"] = file_presets

    def clear_file_preset(self, file_name: str):
        file_presets = self.config.get("file_presets", {})
        if file_name in file_presets:
            del file_presets[file_name]
            self.config["file_presets"] = file_presets

    def get_file_list(self) -> List[str]:
        return self.config.get("file_list", [])

    def set_file_list(self, file_list: List[str]):
        self.config["file_list"] = file_list

    def add_file_to_list(self, file_path: str):
        file_list = self.config.get("file_list", [])
        if file_path not in file_list:
            file_list.append(file_path)
            self.config["file_list"] = file_list

    def remove_file_from_list(self, file_path: str):
        file_list = self.config.get("file_list", [])
        if file_path in file_list:
            file_list.remove(file_path)
            self.config["file_list"] = file_list

    def clear_file_list(self):
        self.config["file_list"] = []

    def get_file_settings(self, file_name: str) -> dict:
        file_settings = self.config.get("file_settings", {})
        return file_settings.get(file_name, {})

    def set_file_settings(self, file_name: str, settings: dict):
        file_settings = self.config.get("file_settings", {})
        file_settings[file_name] = settings
        self.config["file_settings"] = file_settings

    def clear_file_settings(self, file_name: str):
        file_settings = self.config.get("file_settings", {})
        if file_name in file_settings:
            del file_settings[file_name]
            self.config["file_settings"] = file_settings

    def clear_all_file_data(self, file_name: str):
        """清除文件相关的所有配置：文件预设、文件设置等"""
        # 清除文件预设
        self.clear_file_preset(file_name)
        # 清除文件设置
        self.clear_file_settings(file_name)
        # 注意：文件状态和渲染历史等保存在 file_list_manager 中
        self.save_config()

    def get_default_preset(self) -> Optional[str]:
        return self.config.get("default_preset")

    def set_default_preset(self, preset_name: Optional[str]):
        self.config["default_preset"] = preset_name

    def get_parse_file_enabled(self) -> bool:
        return self.config.get("parse_file_enabled", False)

    def set_parse_file_enabled(self, value: bool):
        self.config["parse_file_enabled"] = value

    def get_mayapy_parse_enabled(self) -> bool:
        return self.config.get("mayapy_parse_enabled", False)

    def set_mayapy_parse_enabled(self, value: bool):
        self.config["mayapy_parse_enabled"] = value

    def get_parse_preview_enabled(self) -> bool:
        return self.config.get("parse_preview_enabled", False)

    def set_parse_preview_enabled(self, value: bool):
        self.config["parse_preview_enabled"] = value

    def get_auto_render_added_files(self) -> bool:
        return self.config.get("auto_render_added_files", False)

    def set_auto_render_added_files(self, value: bool):
        self.config["auto_render_added_files"] = value

    def get_render_layer_mode(self) -> str:
        """解析方式：auto（按场景判定）/ legacy / renderSetup。"""
        return self.config.get("render_layer_mode", "auto")

    def set_render_layer_mode(self, value: str):
        self.config["render_layer_mode"] = value

    def get_play_sound_on_complete(self) -> bool:
        return self.config.get("play_sound_on_complete", False)

    def set_play_sound_on_complete(self, value: bool):
        self.config["play_sound_on_complete"] = value

    def get_show_notification_on_complete(self) -> bool:
        return self.config.get("show_notification_on_complete", False)

    def set_show_notification_on_complete(self, value: bool):
        self.config["show_notification_on_complete"] = value

    # ==================== 分布式渲染设置 ====================

    def get_dist_render_enabled(self) -> bool:
        return self.config.get("dist_render_enabled", False)

    def set_dist_render_enabled(self, value: bool):
        self.config["dist_render_enabled"] = value

    def get_dist_render_mode(self) -> str:
        return self.config.get("dist_render_mode", "Master (主控)")

    def set_dist_render_mode(self, value: str):
        self.config["dist_render_mode"] = value

    def get_dist_render_port(self) -> int:
        return self.config.get("dist_render_port", 9999)

    def set_dist_render_port(self, value: int):
        self.config["dist_render_port"] = value

    def get_dist_master_address(self) -> str:
        return self.config.get("dist_master_address", "")

    def set_dist_master_address(self, value: str):
        self.config["dist_master_address"] = value

    def get_dist_concurrent_frames(self) -> int:
        return self.config.get("dist_concurrent_frames", 1)

    def set_dist_concurrent_frames(self, value: int):
        self.config["dist_concurrent_frames"] = value

    def get_dist_preset_path(self) -> str:
        return self.config.get("dist_preset_path", "")

    def set_dist_preset_path(self, value: str):
        self.config["dist_preset_path"] = value

    def get_dist_master_as_worker(self) -> bool:
        return self.config.get("dist_master_as_worker", False)

    def set_dist_master_as_worker(self, value: bool):
        self.config["dist_master_as_worker"] = value

    def get_dist_master_worker_count(self) -> int:
        return self.config.get("dist_master_worker_count", 1)

    def set_dist_master_worker_count(self, value: int):
        self.config["dist_master_worker_count"] = value
