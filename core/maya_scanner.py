import os
import re
from typing import List, Dict, Optional

class MayaScanner:
    def __init__(self):
        self._maya_versions = []

    def scan_installed_versions(self) -> List[Dict[str, str]]:
        self._maya_versions = self._detect_maya_versions()
        self._maya_versions.sort(key=lambda x: x['version'], reverse=True)
        return self._maya_versions

    def _detect_maya_versions(self) -> List[Dict[str, str]]:
        versions = []
        try:
            # 方法1：使用环境变量检测
            program_files = os.environ.get("ProgramFiles", "C:\\Program Files")
            program_files_x86 = os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")

            autodesk_paths = [
                os.path.join(program_files, "Autodesk"),
                os.path.join(program_files_x86, "Autodesk"),
                r"A:\Program Files\Autodesk",
                r"A:\Program Files (x86)\Autodesk"
            ]
            
            # 方法2：从注册表读取 Maya 安装路径
            registry_paths = self._get_registry_maya_paths()
            autodesk_paths.extend(registry_paths)
            
            # 方法3：添加常见安装路径
            common_paths = [
                r"D:\Program Files\Autodesk",
                r"E:\Program Files\Autodesk",
                r"F:\Program Files\Autodesk",
                r"D:\Program Files (x86)\Autodesk",
                r"E:\Program Files (x86)\Autodesk",
            ]
            autodesk_paths.extend(common_paths)
            
            # 去重
            autodesk_paths = list(dict.fromkeys(autodesk_paths))

            for autodesk_path in autodesk_paths:
                if os.path.exists(autodesk_path):
                    try:
                        folders = os.listdir(autodesk_path)
                        for folder in folders:
                            if folder.startswith("Maya") and not folder.startswith("MayaCreative"):
                                match = re.search(r'Maya(\d{4})', folder)
                                if match:
                                    version = match.group(1)
                                    install_path = os.path.join(autodesk_path, folder)
                                    render_exe = os.path.join(install_path, "bin", "Render.exe")

                                    if os.path.exists(render_exe):
                                        # 避免重复添加
                                        if not any(v['version'] == version for v in versions):
                                            versions.append({
                                                'version': version,
                                                'display_name': f"Maya {version}",
                                                'install_path': install_path,
                                                'render_exe': render_exe
                                            })
                    except (PermissionError, OSError):
                        pass
        except Exception:
            pass

        return versions
    
    def _get_registry_maya_paths(self) -> list:
        """从 Windows 注册表获取 Maya 安装路径"""
        paths = []
        try:
            import winreg
            # 尝试读取注册表中的 Maya 安装路径
            reg_keys = [
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Autodesk\Maya"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Autodesk\Maya"),
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Autodesk\Maya"),
            ]
            
            for hkey, subkey in reg_keys:
                try:
                    maya_key = winreg.OpenKey(hkey, subkey)
                    i = 0
                    while True:
                        try:
                            version_key_name = winreg.EnumKey(maya_key, i)
                            version_match = re.search(r'\d{4}', version_key_name)
                            if version_match:
                                # 尝试读取安装路径
                                try:
                                    version_key = winreg.OpenKey(maya_key, version_key_name)
                                    try:
                                        install_path, _ = winreg.QueryValueEx(version_key, "InstallPath")
                                        if install_path and os.path.exists(install_path):
                                            paths.append(install_path)
                                    except FileNotFoundError:
                                        pass
                                    winreg.CloseKey(version_key)
                                except WindowsError:
                                    pass
                            i += 1
                        except WindowsError:
                            break
                    winreg.CloseKey(maya_key)
                except WindowsError:
                    pass
        except Exception:
            pass
        return paths

    def get_highest_version(self) -> Optional[Dict[str, str]]:
        if self._maya_versions:
            return self._maya_versions[0]
        return None

    def find_render_exe(self, version: str = None) -> Optional[str]:
        if version:
            for maya in self._maya_versions:
                if maya['version'] == version:
                    return maya['render_exe']
        highest = self.get_highest_version()
        return highest['render_exe'] if highest else None

if __name__ == "__main__":
    scanner = MayaScanner()
    versions = scanner.scan_installed_versions()
    for v in versions:
        print(f"{v['display_name']}: {v['render_exe']}")