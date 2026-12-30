# Maya Batch Render（Maya 批量渲染工具）

一款面向 Windows 的 Maya 批量渲染桌面工具，基于 **Python + PyQt5**。支持按文件/渲染层/帧段批量调用 Maya 渲染，提供渲染层解析、参数覆盖、环境变量与插件预设、多机分布式渲染以及 Deadline 农场提交。

本仓库只包含源码和打包配置，**不包含测试场景（`.ma` / `.mb`）、渲染日志、本地配置和历史记录**。运行或测试时请使用自己的 Maya 场景文件。

---

## 1. 运行环境与依赖

- **操作系统**：Windows（代码中使用了 `winsound`、注册表读取、`Render.exe` / `mayabatch.exe` 路径规则及盘符路径处理）。
- **Python**：Python 3（当前开发环境为 CPython 3.13）。
- **第三方 Python 依赖**：`PyQt5>=5.15`（见 `requirements.txt`）。其余均为标准库。
- **Maya**：本机需安装 Maya（程序会自动扫描 `Program Files\Autodesk`、注册表及自定义目录中的 Maya 版本，也可手动指定 `Render.exe`）。`.mb` 解析和勾选 `mayapy` 解析时会调用对应版本的 `mayapy`。
- **渲染器（按场景需要）**：支持跟随场景设置（`file_parser`），或指定 Maya Software、Arnold、Redshift、V-Ray、Octane、RenderMan、Mental Ray、Pencil+ 4 Line、Maya Hardware / Hardware 2.0、IRay、FinalRender 等。
- **可选外部系统**：Thinkbox Deadline（本机需有 `deadlinecommand`，用于 Deadline 提交）；局域网内其他运行本程序的机器（用于分布式渲染）。

安装依赖并启动：

```bash
pip install -r requirements.txt
python main.py
```

> 注意：直接双击或用普通 `python main.py` 启动即可。程序默认开启单实例（`single_instance`），重复启动会把已有窗口切到前台。

---

## 2. 打包为 exe

项目使用 PyInstaller，入口脚本为 `Maya_Batch_Render.spec`：

```bash
python -m PyInstaller --clean Maya_Batch_Render.spec
```

或直接双击 `build.bat`（会先清理旧的 exe 再执行打包）。打包产物输出到 `dist/`。

**打包与改包注意事项：**

- 入口 `main.py` 的 `if __name__ == "__main__":` 中**第一行必须保留** `multiprocessing.freeze_support()`。打包后文本解析会通过 `multiprocessing` 启动程序自身作为常驻子进程，缺少这行会导致子进程重复打开 GUI。
- 当前 spec 的 `datas` 只包含 `Maya_Batch_Render.ico`。如果新增外部资源文件（例如 `core/maya_scenefile_parser/modules/maya/2012/typeids.dat`），需要加入 `datas`，并注意 PyInstaller onefile 模式下 `__file__` 指向临时解压目录（`sys._MEIPASS`）。
- 打包后的配置文件保存在 **exe 同级目录的 `config/`** 下，首次运行自动创建；源码运行时保存在项目根目录的 `config/` 下（见 `ConfigManager._get_default_config_path`）。

---

## 3. 目录结构与模块职责

```text
.
├── main.py                         # GUI 主程序：RenderManager 主窗口、解析/Deadline 后台线程、渲染器环境变量构建、启动与单实例逻辑
├── ui_main.py                      # UIHelper（全局样式表、状态颜色）与 DropZone 拖拽组件
├── manual_html.py                  # MANUAL_HTML 字符串：内置「使用说明」HTML，运行时写入系统临时目录并用默认浏览器打开
├── requirements.txt                # Python 依赖
├── build.bat                       # Windows 一键打包脚本
├── Maya_Batch_Render.spec          # PyInstaller 配置
├── Maya_Batch_Render.ico           # 程序与窗口图标
└── core/                           # 核心业务逻辑（尽量不依赖具体界面控件，便于复用与测试）
    ├── config_manager.py           # ConfigManager：读写 config/config.json，管理默认值与旧格式迁移
    ├── maya_scanner.py             # MayaScanner：扫描本机已安装的 Maya 版本、定位 Render.exe
    ├── file_parser.py              # 场景解析统一入口 parse_scene() 与 FileParser（.ma 正则解析 / mayapy 子进程解析）
    ├── parse_process.py            # 常驻解析子进程：把大 .ma 文件的 CPU 正则解析移出界面进程，避免 GIL 卡顿
    ├── maya_scenefile_parser/      # Maya 场景文件解析器（ascii.py / binary.py / iff.py / common.py 及 typeids.dat）
    ├── render_layers.py            # 传统渲染层 vs Render Setup 判定、小数帧/帧序列计算（frame_plan）
    ├── render_task.py              # RenderTask(QThread)：本地渲染任务执行器，调用 Render.exe / mayabatch.exe 并监控输出与超时
    ├── dist_render.py              # 自建多机分布式渲染：UDP 广播发现（默认端口 9998）+ TCP 任务分发（Master / Worker）
    ├── deadline_submitter.py       # Deadline 封装：查找 deadlinecommand、读取 Pool/Group、拼接 job_info / plugin_info 并提交
    ├── file_list_manager.py        # 文件列表持久化（config/file_list.json）与单文件禁用、覆盖参数、渲染状态
    ├── task_history_manager.py     # 渲染历史记录（config/task_history.json）
    ├── log_manager.py              # LogManager：日志回调分发与可选文件日志（ToggleableFileHandler）
    └── original_env.py             # 保存启动时的原始环境变量，清理子进程环境（避免 Qt/插件环境互相污染）
```

---

## 4. 核心数据流与调用链

### 4.1 从添加文件到渲染完成

1. **添加文件与列表管理**：拖拽或文件对话框加入 `.ma` / `.mb`，列表数据由 `FileListManager` 维护，GUI 在 `main.py` 的 `RenderManager`（`main.py` 中约 1.7 万行，绝大部分界面和调度逻辑都在此类）中展示。
2. **场景解析（`core/file_parser.py` 的 `parse_scene()`）**：
   - `.mb` 文件，或用户勾选了 `mayapy` 解析：走 `FileParser` → 启动对应 Maya 版本的 `mayapy` 子进程，注入扫描脚本读取渲染层、相机、帧范围等。支持取消令牌 `ParseCancelToken` 和超时控制。
   - `.ma` 文件且未勾选 `mayapy`：走 `core/parse_process.py` 的常驻子进程做文本正则扫描（小文件直接在当前解析工作线程内完成）。`core/maya_scenefile_parser/` 提供底层 `.ma`/`.mb` 语法解析能力。
   - 界面侧通过 `FileParseWorker` / `AsyncSceneParser`（`main.py`）包装成后台线程，解析结果用 Qt 信号回传 UI。
3. **渲染层模式判定（`core/render_layers.py`）**：
   - Maya 有两套层系统：传统渲染层（Legacy）和 Render Setup。程序支持 `auto` / `legacy` / `renderSetup` 三种模式（`resolve_layer_mode`）。
   - 使用传统渲染层时通过环境变量 `MAYA_ENABLE_LEGACY_RENDER_LAYERS` 让 Maya 以兼容模式启动。
   - 帧号统一经过 `Decimal` 处理（`frame_number` / `sample_frames` / `build_frame_plan`），支持小数帧和非整数步长采样；小数采样映射为整数输出编号时会自动回退到安全的逐帧渲染。
4. **本地渲染执行（`core/render_task.py` 的 `RenderTask`）**：
   - 默认调用 Maya 的 `Render.exe`，按渲染层拆分子进程或帧段执行。
   - 开启 `persistent_process_render` 时，若同目录存在 `mayabatch.exe`，会优先使用 `mayabatch.exe` 一次加载场景连续渲染多个批次（内部通过 `Render.exe -test` 提取 MEL 渲染命令），减少重复开场景的开销。
   - 支持暂停/继续/停止、每帧超时、跳过已存在帧（按渲染器写入 `skipExistingFrames`）、输出尺寸/格式/命名覆盖、帧率覆盖、CPU 线程数与 Redshift GPU 指定、干净环境启动（`clean_env`）等。
   - 所有跨线程通信通过 Qt 信号（`log_updated`、`frame_progress_updated`、`status_changed`、`finished` 等）回到主线程。
5. **另外两条渲染/提交路径**（与本地渲染并列，由 `RenderManager` 根据模式选择）：
   - **自建分布式**：`core/dist_render.py` 的 `DistMaster` / `DistWorker`。Worker 通过 UDP 广播（`DISCOVERY_PORT = 9998`）宣告自己，Master 通过 TCP socket 派发帧/任务并回收状态。修改协议消息时看 `MessageType` 与各 `_send`/`_handle` 方法。
   - **Deadline 农场**：`core/deadline_submitter.py` 不直接起 Maya，而是组装 JobInfo / PluginInfo 文件并调用 `deadlinecommand` 提交；界面侧对应 `DeadlineInfoWorker` 和 `DeadlineSubmitWorker`。

### 4.2 环境变量与插件预设

- 环境变量在 `config.json` 中的结构是**列表字典**，不是普通字典：
  ```json
  "env_vars": [
    {"name": "PATH", "value": "C:\\path\\to\\bin"},
    {"name": "REDSHIFT_COREDATAPATH", "value": "D:\\Redshift"}
  ]
  ```
  `ConfigManager.load_config()` 会把旧版字典格式自动迁移成上述列表格式，改动这里时不要回退成 dict。
- `main.py` 顶部提供自动环境变量模板：
  - Arnold：`ARNOLD_ENV_SUBDIRS` + `build_arnold_env_vars()`
  - Redshift：`REDSHIFT_ENV_SUBDIRS` + `resolve_redshift_root()` + `build_redshift_env_vars()`
  - Pencil+：`resolve_pencil_modules_dir()` + `build_pencil_env_vars()`
- 新增环境变量合并规则或路径拼接问题时，优先检查 `merge_env_text()`、`join_path_values()` 以及 `core/original_env.py` 的 `clean_child_env()`。

---

## 5. 本地运行时生成的文件（不入库）

程序首次运行会在 `config/`（源码运行时）或 exe 同级 `config/`（打包后）自动生成：

- `config.json`：全局设置（Maya 版本、渲染器、超时、环境变量、预设、分布式、Deadline、渲染覆盖参数等）。
- `file_list.json`：当前导入的文件列表、禁用状态、单文件覆盖参数。
- `task_history.json`：历史渲染任务记录。
- 自定义环境预设也会保存为 `config/*.json`（例如 `arnold.json`）。

这些都包含本机绝对路径、内网 Deadline 仓库地址或机器名，已在 `.gitignore` 中忽略。给同事分发预设时，注意清理其中的私有路径。如果程序启动崩溃，入口异常处理会在程序目录写出 `crash.log`。

---

## 6. 二次开发常见修改位置

| 需求 | 主要修改位置 |
| --- | --- |
| 改主窗口布局、按钮、设置面板 | `main.py` 中 `RenderManager._create_left_panel` / `_create_right_panel` / `_create_settings_group` / `_create_properties_panel` / `_create_more_settings_panel` / `_create_deadline_panel`；样式在 `ui_main.py` 的 `UIHelper.get_stylesheet()` |
| 新增全局配置项并持久化 | 在 `core/config_manager.py` 的 `DEFAULT_CONFIG` 加默认值和 `get_xxx`/`set_xxx`，然后在 `RenderManager._save_settings_to_config` 与配置加载逻辑中读写对应控件 |
| 新增/调整支持的渲染器 | `main.py` 中 `_renderer_combo` 的 `addItems`（约 1480 行）、`file_parser.py` 的 `_normalize_renderer_name` 与 `renderer_plugin_name`、`render_task.py` 的 `_get_renderer_short_name` 与 `skipExistingFrames` 映射，以及环境变量模板 |
| 新增输出路径模板占位符 | `core/render_task.py` 的 `_resolve_output_template`（已有 `{dir}`、`{parent}`、`{name}` 等） |
| 改渲染命令行参数（分辨率、步长、相机、MEL 前后处理等） | `core/render_task.py` 中构造 `Render.exe` / `mayabatch.exe` 命令的位置（普通命令构造段与 `_persistent_make_command` 等持久进程方法），分布式场景还需同步 `core/dist_render.py` |
| 改渲染层解析或帧范围规则 | `core/file_parser.py`（解析）、`core/render_layers.py`（层系统判定与帧序列计算）、`core/parse_process.py`（大文件子进程解析阈值 `TEXT_PARSE_PROCESS_THRESHOLD` 默认 4MB） |
| 改分布式通信协议或端口 | `core/dist_render.py`（注意 UDP 发现端口 `DISCOVERY_PORT` 与 TCP 监听端口、防火墙放行、Master/Worker 两侧同步升级） |
| 改 Deadline 提交参数 | `core/deadline_submitter.py` 的 `build_job_info` / `build_plugin_info` / `submit_job` |
| 改软件内置「使用说明」 | 编辑 `manual_html.py` 里的 `MANUAL_HTML` 字符串；程序内打开逻辑在 `main.py` 的 `_on_open_manual`（写入系统临时目录 `render_r_manual.html` 并用浏览器打开） |
| 改单实例行为 / 托盘行为 | `main.py` 末尾 `__main__` 块（`SINGLE_INSTANCE_KEY`、`QLocalServer` 名称为 `MayaBatchRender.SingleInstance.v1`）及 `RenderManager` 的 `closeEvent` / `_on_session_end` |

---

## 7. 开发与调试建议

1. **线程安全**：`RenderManager` 里大量耗时操作已经放在 `QThread` 或独立子进程。新增后台任务时请继承 `QThread` 并通过 `pyqtSignal` 更新界面，不要在工作线程里直接调用 `setText` / `setItem` 等 GUI 方法。
2. **子进程与 GIL**：大 `.ma` 文件的正则解析不要直接放进 `QThread` 跑在 GUI 进程内，Python 正则与字符串处理会一直占着 GIL 导致界面掉帧；复用 `parse_process.py` 的常驻子进程机制。
3. **环境隔离**：修改环境变量传递逻辑前，先理解 `core/original_env.py` 为什么要在 `import PyQt5` 之前保存并清理 Qt 相关环境变量（`QT_QPA_PLATFORM_PLUGIN_PATH` 等），否则容易和 Maya 自带 Qt 或第三方渲染器插件冲突。
4. **编码与路径**：源码与 JSON 统一 UTF-8；传给 Maya 的路径建议统一转为正斜杠 `/`（参考 `RenderTask._normalize_path`），正则解析时同时兼容正斜杠和反斜杠。
5. **自测场景**：仓库不附带测试工程。本地验证时可把测试用的 `.ma`/`.mb`、日志和临时输出放在项目目录（`.gitignore` 已全局忽略 `*.ma`、`*.mb`、`*.log`、`images/`、`.tmp/`），正常执行 `git add` / `git push` 不会把测试文件推到 GitHub。
6. **提交更新**：改完后执行：
   ```bash
   git add -A
   git status   # 确认没有混入敏感配置或大文件
   git commit -m "说明本次修改"
   git push
   ```
