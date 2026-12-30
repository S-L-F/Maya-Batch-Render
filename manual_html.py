MANUAL_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Maya Batch_Render 使用说明</title>
    <style>
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }

        body {
            font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
            background-color: #1a1a2e;
            color: #e0e0e0;
            line-height: 1.8;
        }

        .container {
            max-width: 1200px;
            margin: 0 auto;
            padding: 40px 20px;
        }

        header {
            text-align: center;
            padding: 60px 20px;
            background: linear-gradient(135deg, #16213e 0%, #0f3460 100%);
            border-radius: 12px;
            margin-bottom: 40px;
        }

        header h1 {
            font-size: 3em;
            color: #00bfff;
            margin-bottom: 10px;
        }

        header p {
            font-size: 1.2em;
            color: #a0a0a0;
        }

        .version-badge {
            display: inline-block;
            background: #00bfff;
            color: #000;
            padding: 4px 12px;
            border-radius: 20px;
            font-size: 0.9em;
            margin-top: 15px;
        }

        nav {
            background: #16213e;
            border-radius: 12px;
            padding: 20px 30px;
            margin-bottom: 40px;
            position: sticky;
            top: 0;
            z-index: 100;
            box-shadow: 0 4px 20px rgba(0, 0, 0, 0.3);
        }

        nav ul {
            list-style: none;
            display: flex;
            flex-wrap: wrap;
            gap: 15px;
            justify-content: center;
        }

        nav a {
            color: #00bfff;
            text-decoration: none;
            padding: 8px 16px;
            border-radius: 6px;
            transition: all 0.3s;
        }

        nav a:hover {
            background: #00bfff;
            color: #000;
        }

        section {
            background: #16213e;
            border-radius: 12px;
            padding: 30px;
            margin-bottom: 30px;
            box-shadow: 0 4px 15px rgba(0, 0, 0, 0.2);
        }

        section h2 {
            color: #00bfff;
            font-size: 1.8em;
            margin-bottom: 20px;
            padding-bottom: 10px;
            border-bottom: 2px solid #0f3460;
        }

        section h3 {
            color: #4ecdc4;
            font-size: 1.3em;
            margin: 25px 0 15px 0;
        }

        section h4 {
            color: #a0a0a0;
            font-size: 1.1em;
            margin: 15px 0 10px 0;
        }

        p {
            margin-bottom: 15px;
            color: #c0c0c0;
        }

        ul, ol {
            margin: 15px 0 15px 30px;
            color: #c0c0c0;
        }

        li {
            margin-bottom: 8px;
        }

        .feature-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
            gap: 20px;
            margin: 20px 0;
        }

        .feature-card {
            background: #0f3460;
            border-radius: 10px;
            padding: 20px;
            border-left: 4px solid #00bfff;
        }

        .feature-card h4 {
            color: #00bfff;
            margin-bottom: 10px;
        }

        .feature-card p {
            font-size: 0.95em;
            margin-bottom: 0;
        }

        table {
            width: 100%;
            border-collapse: collapse;
            margin: 20px 0;
            background: #0f3460;
            border-radius: 8px;
            overflow: hidden;
        }

        th {
            background: #0a1628;
            color: #00bfff;
            padding: 12px 15px;
            text-align: left;
            font-weight: 600;
        }

        td {
            padding: 10px 15px;
            border-bottom: 1px solid #1a2a4a;
        }

        tr:last-child td {
            border-bottom: none;
        }

        tr:hover {
            background: #1a2a4a;
        }

        code {
            background: #0a1628;
            color: #4ecdc4;
            padding: 2px 8px;
            border-radius: 4px;
            font-family: "Consolas", "Courier New", monospace;
            font-size: 0.9em;
        }

        .code-block {
            background: #0a1628;
            border-radius: 8px;
            padding: 20px;
            margin: 15px 0;
            overflow-x: auto;
            border: 1px solid #1a2a4a;
        }

        .code-block pre {
            margin: 0;
            font-family: "Consolas", "Courier New", monospace;
            font-size: 0.9em;
            line-height: 1.6;
            color: #e0e0e0;
        }

        .code-block .comment {
            color: #6a9955;
        }

        .code-block .keyword {
            color: #569cd6;
        }

        .code-block .string {
            color: #ce9178;
        }

        .tip-box {
            background: #0f3460;
            border-left: 4px solid #4ecdc4;
            border-radius: 0 8px 8px 0;
            padding: 15px 20px;
            margin: 20px 0;
        }

        .tip-box .tip-title {
            color: #4ecdc4;
            font-weight: bold;
            margin-bottom: 8px;
        }

        .warning-box {
            background: #3d2a0f;
            border-left: 4px solid #ff9800;
            border-radius: 0 8px 8px 0;
            padding: 15px 20px;
            margin: 20px 0;
        }

        .warning-box .warning-title {
            color: #ff9800;
            font-weight: bold;
            margin-bottom: 8px;
        }

        .step-list {
            counter-reset: step;
            list-style: none;
            margin-left: 0;
        }

        .step-list li {
            counter-increment: step;
            padding: 15px 15px 15px 60px;
            position: relative;
            background: #0f3460;
            margin-bottom: 10px;
            border-radius: 8px;
        }

        .step-list li::before {
            content: counter(step);
            position: absolute;
            left: 15px;
            top: 50%;
            transform: translateY(-50%);
            width: 30px;
            height: 30px;
            background: #00bfff;
            color: #000;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-weight: bold;
        }

        .priority-table .priority-high {
            color: #ff6b6b;
            font-weight: bold;
        }

        .priority-table .priority-medium {
            color: #ffd93d;
        }

        .priority-table .priority-low {
            color: #6bff6b;
        }

        .shortcut-key {
            display: inline-block;
            background: #0a1628;
            border: 1px solid #333;
            border-radius: 4px;
            padding: 2px 8px;
            font-family: monospace;
            font-size: 0.85em;
            color: #fff;
            box-shadow: 0 2px 0 #333;
        }

        footer {
            text-align: center;
            padding: 40px 20px;
            color: #666;
            border-top: 1px solid #1a2a4a;
            margin-top: 40px;
        }

        .toc-item {
            display: inline-block;
        }

        @media (max-width: 768px) {
            header h1 {
                font-size: 2em;
            }

            nav ul {
                flex-direction: column;
                align-items: center;
            }

            .feature-grid {
                grid-template-columns: 1fr;
            }

            table {
                font-size: 0.9em;
            }
        }
    </style>
</head>
<body>
    <div class="container">
        <header>
            <h1>Maya Batch_Render</h1>
            <p>Maya 批量渲染管理工具</p>
            <span class="version-badge">使用手册 v4</span>
        </header>

        <nav>
            <ul>
                <li><a href="#overview">软件概述</a></li>
                <li><a href="#quickstart">快速开始</a></li>
                <li><a href="#interface">界面说明</a></li>
                <li><a href="#features">功能详解</a></li>
                <li><a href="#renderers">渲染器支持</a></li>
                <li><a href="#presets">预设系统</a></li>
                <li><a href="#envvars">环境变量</a></li>
                <li><a href="#plugins">插件加载</a></li>
                <li><a href="#scripts">脚本生成</a></li>
                <li><a href="#rightclick">右键菜单</a></li>
            <li><a href="#resume-render">断点续渲</a></li>
            <li><a href="#deadline-submit">Deadline 提交</a></li>
            <li><a href="#dist-render">分布式渲染</a></li>
            <li><a href="#troubleshooting">常见问题</a></li>
        </ul>
        </nav>

        <!-- 软件概述 -->
        <section id="overview">
            <h2>软件概述</h2>
            <p>Maya Batch_Render 是一款专业的 Maya 批量渲染管理工具，支持多文件、多渲染层、多渲染器的批量渲染任务管理。通过直观的图形界面，用户可以轻松配置渲染参数、管理渲染队列、监控渲染进度。</p>

            <div class="feature-grid">
                <div class="feature-card">
                    <h4>批量渲染</h4>
                    <p>支持同时添加多个 Maya 文件，解析渲染层和帧范围，按队列顺序渲染。</p>
                </div>
                <div class="feature-card">
                    <h4>多渲染器支持</h4>
                    <p>支持 Arnold、Redshift、V-Ray、Mental Ray 等多种主流渲染器。</p>
                </div>
                <div class="feature-card">
                    <h4>预设系统</h4>
                    <p>为不同项目或镜头创建独立的渲染预设，支持默认预设自动应用。</p>
                </div>
                <div class="feature-card">
                    <h4>脚本生成</h4>
                    <p>自动生成批处理脚本，支持环境变量配置，方便离线或服务器渲染。</p>
                </div>
                <div class="feature-card">
                    <h4>插件管理</h4>
                    <p>支持加载 .mll 插件和 .mod 模块文件，自动配置环境变量。</p>
                </div>
                <div class="feature-card">
                    <h4>超时控制</h4>
                    <p>可设置单任务超时时间，自动终止异常渲染任务。</p>
                </div>
                <div class="feature-card">
                    <h4>文件列表持久化</h4>
                    <p>自动保存文件列表和所有设置到 JSON 文件，下次启动时自动加载。</p>
                </div>
                <div class="feature-card">
                    <h4>单独设置优先级</h4>
                    <p>文件单独设置的渲染器、摄像机等参数，优先级高于项目预设。</p>
                </div>
                <div class="feature-card">
                    <h4>任务历史</h4>
                    <p>自动记录渲染任务结果，查看成功/失败状态和时间戳。</p>
                </div>
                <div class="feature-card">
                    <h4>渲染优先级</h4>
                    <p>可设置文件渲染优先级，高优先级文件优先渲染，支持右键菜单设置。</p>
                </div>
                <div class="feature-card">
                    <h4>列顺序记忆</h4>
                    <p>文件列表列可拖拽调整顺序，自动保存并恢复列顺序设置。</p>
                </div>
                <div class="feature-card">
                    <h4>日历日期高亮</h4>
                    <p>日期选择器自动高亮有渲染记录的日期，方便查看渲染历史。</p>
                </div>
            </div>
        </section>

        <!-- 快速开始 -->
        <section id="quickstart">
            <h2>快速开始</h2>
            <ol class="step-list">
                <li><strong>选择 Maya 版本</strong> - 从下拉列表中选择要使用的 Maya 版本，或手动添加 Maya 路径。</li>
                <li><strong>添加渲染文件</strong> - 点击"添加文件"按钮或直接拖拽 .ma/.mb 文件到窗口任意位置。</li>
                <li><strong>配置渲染参数</strong> - 手动设置渲染器、输出路径、环境变量等参数，或创建项目预设后从顶部「项目预设管理」下拉框选择预设，点击「应用到选中文件」或「应用到全部」快速配置。</li>
                <li><strong>设置输出路径</strong> - 指定渲染输出文件的保存目录。</li>
                <li><strong>选择渲染器</strong> - 选择全局渲染器，或不设置让软件使用文件自带的渲染器设置。</li>
                <li><strong>开始渲染</strong> - 点击"开始渲染"按钮，软件将按队列顺序依次渲染每个文件。</li>
            </ol>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>首次使用时，软件会自动扫描系统中已安装的 Maya 版本。如果未检测到，可点击 Maya 版本下拉框旁的"+"按钮手动添加。</p>
            </div>

            <h3>Maya 版本检测说明</h3>
            <p>软件支持多种方式自动检测系统中已安装的 Maya 版本：</p>

            <h4>自动检测方式</h4>
            <table>
                <thead>
                    <tr>
                        <th>检测方式</th>
                        <th>说明</th>
                        <th>可检测路径示例</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><strong>环境变量</strong></td>
                        <td>使用 Windows 系统变量 <code>ProgramFiles</code> 和 <code>ProgramFiles(x86)</code></td>
                        <td><code>C:\\Program Files\\Autodesk</code></td>
                    </tr>
                    <tr>
                        <td><strong>注册表</strong></td>
                        <td>读取 Windows 注册表中的 Maya 安装路径（最可靠）</td>
                        <td>任何通过官方安装程序安装的 Maya</td>
                    </tr>
                    <tr>
                        <td><strong>常见路径</strong></td>
                        <td>扫描常见盘符的 Program Files 目录</td>
                        <td><code>D:\\Program Files\\Autodesk</code>、<code>E:\\Program Files\\Autodesk</code> 等</td>
                    </tr>
                </tbody>
            </table>

            <h4>注册表检测路径</h4>
            <ul>
                <li><code>HKEY_LOCAL_MACHINE\SOFTWARE\Autodesk\Maya\&lt;Version&gt;\InstallPath</code></li>
                <li><code>HKEY_LOCAL_MACHINE\SOFTWARE\WOW6432Node\Autodesk\Maya\&lt;Version&gt;\InstallPath</code></li>
                <li><code>HKEY_CURRENT_USER\SOFTWARE\Autodesk\Maya\&lt;Version&gt;\InstallPath</code></li>
            </ul>

            <h4>手动添加 Maya</h4>
            <p>如果自动检测未找到您的 Maya 版本，可以手动添加：</p>
            <ol>
                <li>点击 Maya 版本下拉框旁的 <strong>"+"</strong> 按钮</li>
                <li>在弹出的文件选择对话框中，定位到 Maya 安装目录下的 <code>bin\Render.exe</code></li>
                <li>选择该文件并确认</li>
            </ol>
            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>手动添加的 Maya 版本会标注为"手动添加"，方便识别。</p>
            </div>

            <h4>启动 Maya 按钮</h4>
            <p>超时设置那一行右侧有一个 <strong>"启动 Maya"</strong> 按钮（在"使用说明"按钮左边），用于<strong>按当前配置直接打开 Maya</strong>，省去手动找快捷方式：</p>
            <ul>
                <li><strong>用哪个版本</strong> — 取"渲染设置"面板里 Maya 版本下拉框中选中的那个，与实际渲染用的是同一版本</li>
                <li><strong>环境变量</strong> — 自动注入"环境变量配置"里设置的自定义变量，打开的就是配置好插件与路径的 Maya 环境</li>
                <li><strong>两套渲染器同时加载</strong> — 环境变量里同时有 Arnold(MtoA) 和 Redshift 两套时全部注入；<code>REDSHIFT_*</code> 会自动推导出 <code>PATH</code> / <code>MAYA_PLUG_IN_PATH</code> 等基础变量，并排在 Arnold 路径前面，打开后两套插件都可用。自定义 <code>PATH</code> 只追加系统 PATH，不会覆盖</li>
                <li><strong>插件路径</strong> — 把"插件加载配置"里的插件按渲染时的同一套规则注入 <code>MAYA_PLUG_IN_PATH</code> / <code>MAYA_MODULE_PATH</code>，这样装在非默认目录的渲染器插件（如 Redshift）才能被 Maya 找到</li>
                <li><strong>Qt 隔离</strong> — 启动前会清掉本程序注入的 Qt 环境变量，避免 Maya 自带的 Qt 与之冲突（Maya 2024 及以下尤其需要）</li>
            </ul>
            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>Maya 以独立进程打开，不会阻塞本程序；启动结果可在渲染日志中查看（会显示启动路径、注入的变量个数与插件路径个数）。</p>
                <p>插件路径只是让 Maya <strong>能找到</strong>插件，实际加载仍由场景自身完成 —— 打开 Redshift 场景时 Maya 会自动加载它。若希望刚打开 Maya 就加载某个插件，可在"插件加载配置"里设置后手动在插件管理器中勾选"自动加载"。</p>
            </div>
        </section>

        <!-- 界面说明 -->
        <section id="interface">
            <h2>界面说明</h2>

            <h3>主界面布局</h3>
            <table>
                <thead>
                    <tr>
                        <th>区域</th>
                        <th>功能</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>顶部按钮行</td>
                        <td>项目预设快速应用（下拉框、应用到选中文件、应用到全部）、项目预设管理、默认预设、环境变量配置、插件加载配置</td>
                    </tr>
                    <tr>
                        <td>文件列表区</td>
                        <td>显示已添加的渲染文件及其状态、渲染层、帧范围等信息。支持拖拽调整渲染顺序，右键菜单提供更多操作</td>
                    </tr>
                    <tr>
                        <td>操作按钮行</td>
                        <td>添加文件、刷新列表、选中移除、清除已完成、清空列表、添加层、生成脚本</td>
                    </tr>
                    <tr>
                        <td>设置区域</td>
                        <td>Maya 版本选择、渲染器选择、超时设置（含<strong>启动 Maya</strong>按钮）、输出路径设置、输出路径模板、兼容模式、解析选项、高级选项</td>
                    </tr>
                    <tr>
                        <td>进度条</td>
                        <td>显示当前文件的渲染进度百分比</td>
                    </tr>
                    <tr>
                        <td>底部控制栏</td>
                        <td>开始渲染、暂停、停止、全速渲染剩余帧、任务历史等控制按钮</td>
                    </tr>
                    <tr>
                        <td>日志输出区（右侧）</td>
                        <td>实时显示渲染日志、错误信息和操作记录。右上角提供 "?" 帮助按钮查看使用说明。可通过"记录日志文件"复选框控制是否写入 render.log 文件</td>
                    </tr>
                </tbody>
            </table>

            <h3>属性配置面板</h3>
            <p>界面右侧的属性配置面板，点击标题栏可展开/收起，与渲染设置面板互斥。所有设置勾选后生效，状态自动保存到配置文件：</p>
            <table>
                <thead>
                    <tr>
                        <th>分组</th>
                        <th>设置项</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td rowspan="3" style="vertical-align: top;">渲染优化</td>
                        <td>启用多线程渲染</td>
                        <td>勾选后启用多核CPU渲染支持，默认关闭。各渲染器参数不同：Maya 软件 (-n)、V-Ray (-threads)、Arnold (-ai:threads)、Mental Ray (-threads)、RenderMan (-setPref rfmBatchThreads)、Redshift/Octane 在场景内设置</td>
                    </tr>
                    <tr>
                        <td>线程数</td>
                        <td>设置渲染线程数量，范围 1-32，默认 4</td>
                    </tr>
                    <tr>
                        <td>启用 GPU 加速渲染</td>
                        <td>将 GPU_DEVICE 环境变量或 -gpu 参数（Redshift）传递给渲染器，需填写 GPU 设备索引（如 {0}）</td>
                    </tr>
                    <tr>
                        <td>启用并行渲染</td>
                        <td>允许同时渲染多个文件，提升总体渲染效率。任务数范围 2-16，需确保硬件资源充足</td>
                    </tr>
                    <tr>
                        <td rowspan="3" style="vertical-align: top;">输出设置</td>
                        <td>渲染尺寸</td>
                        <td>勾选后设置自定义渲染分辨率（宽度 x 高度），对应 -x/-y 参数</td>
                    </tr>
                    <tr>
                        <td>输出格式</td>
                        <td>勾选后设置输出文件格式（exr/png/jpg 等），对应 -of 参数</td>
                    </tr>
                    <tr>
                        <td>名称格式</td>
                        <td>勾选后设置输出文件名格式，对应 -fnc 参数（非 Redshift 渲染器）</td>
                    </tr>
                </tbody>
            </table>
            <p><strong>注意</strong>：GPU 设备索引从 0 开始（如单张 RTX 3080 则为 0）。Redshift 的名称格式 (-fnc) 不支持，会自动忽略。</p>

            <h4>线程数设置参考</h4>
            <table>
                <thead>
                    <tr>
                        <th>渲染器</th>
                        <th>参数</th>
                        <th>建议线程数</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>Maya 软件</td>
                        <td><code>-n</code></td>
                        <td>总线程 - 2</td>
                        <td>留 2 个线程给系统（如 24 线程设 22）</td>
                    </tr>
                    <tr>
                        <td>Arnold</td>
                        <td><code>-ai:threads</code></td>
                        <td>总线程数</td>
                        <td>Arnold 自动调度，全开无问题（如 24 线程设 24）</td>
                    </tr>
                    <tr>
                        <td>V-Ray</td>
                        <td><code>-threads</code></td>
                        <td>总线程 - 1~2</td>
                        <td>全开或留 1-2 个线程</td>
                    </tr>
                    <tr>
                        <td>Mental Ray</td>
                        <td><code>-threads</code></td>
                        <td>总线程 - 2</td>
                        <td>建议留 2 个线程给系统</td>
                    </tr>
                    <tr>
                        <td>RenderMan</td>
                        <td><code>-setPref rfmBatchThreads</code></td>
                        <td>总线程数</td>
                        <td>RenderMan 自动调度，可全开</td>
                    </tr>
                    <tr>
                        <td>Redshift</td>
                        <td>—</td>
                        <td>无需设置</td>
                        <td>走 GPU 渲染，CPU 线程数不生效</td>
                    </tr>
                    <tr>
                        <td>Octane</td>
                        <td>—</td>
                        <td>无需设置</td>
                        <td>走 GPU 渲染，CPU 线程数不生效</td>
                    </tr>
                    <tr>
                        <td>IRay / FinalRender / Hardware</td>
                        <td>—</td>
                        <td>无需设置</td>
                        <td>线程在场景内设置，不使用命令行参数</td>
                    </tr>
                </tbody>
            </table>
            <p><strong>查看线程数</strong>：任务管理器 → 性能 → CPU → 逻辑处理器；或命令 <code>wmic cpu get NumberOfLogicalProcessors</code></p>

            <h3>更多设置面板</h3>
            <p>界面右侧的更多设置面板，点击标题栏可展开/收起，与渲染设置、属性配置面板互斥。所有设置勾选后生效，状态自动保存到配置文件：</p>
            <table>
                <thead>
                    <tr>
                        <th>分组</th>
                        <th>设置项</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td rowspan="3" style="vertical-align: top;">文件解析</td>
                        <td>使用 mayapy 解析文件</td>
                        <td>使用 mayapy 程序解析文件，提高 .ma 文件解析准确率。勾选后需设置 mayapy 路径（默认使用当前选择的 Maya 版本）。解析时自动获取层和帧数信息，并同时支持传统渲染层与 Render Setup 两套层系统</td>
                    </tr>
                    <tr>
                        <td>解析时预览渲染层设置</td>
                        <td>勾选后，添加文件时弹出预览对话框，可直观查看并选择渲染层及帧数。仅添加层时不会修改已有层的帧设置。需要同时勾选"解析文件"；场景使用 Render Setup 时还需勾选"mayapy 解析"，才能读到正确的层名与帧范围</td>
                    </tr>
                    <tr>
                        <td>解析方式</td>
                        <td>选择按哪套渲染层系统解析：<strong>自动（按场景判定）</strong> / <strong>传统渲染层</strong> / <strong>Render Setup</strong>。自动会按场景判断；手动选择时<strong>只解析对应层系统的层</strong>（选传统渲染层不包含 Render Setup 内部层，选 Render Setup 不包含传统渲染层），场景中没有对应层时结果为空，不会回退到另一套系统。Render Setup 场景建议同时勾选"使用 mayapy 解析文件"以获取正确层名和帧范围。切换只保存配置、<strong>不会自动解析</strong>，需要时用右键菜单的"解析文件"重新解析</td>
                    </tr>
                    <tr>
                        <td rowspan="2" style="vertical-align: top;">渲染完成通知</td>
                        <td>完成后播放提示音</td>
                        <td>所有渲染任务完成后播放 Windows 系统提示音（默认关闭）。可通过系统托盘图标播放通知声音</td>
                    </tr>
                    <tr>
                        <td>完成后弹出通知</td>
                        <td>所有渲染任务完成后通过系统托盘弹出气泡通知，标题"渲染完成"，内容包含成功和失败的任务统计（如"成功: 5 个 | 失败: 2 个"）。如果 Qt 通知失败，会自动切换到 Windows Toast 通知</td>
                    </tr>
                    <tr>
                        <td rowspan="9" style="vertical-align: top;">分布式渲染</td>
                        <td>启用局域网分布式渲染</td>
                        <td>启用后，可通过局域网将渲染任务分发到其他计算机执行。支持 Master（主控）和 Worker（工作节点）两种模式</td>
                    </tr>
                    <tr>
                        <td>模式</td>
                        <td><strong>Master (主控)</strong>: 负责任务分发和节点管理，显示本机 IP、节点管理<br><strong>Worker (工作节点)</strong>: 接收 Master 分配的任务并执行渲染，需要设置 Master 地址</td>
                    </tr>
                    <tr>
                        <td>端口</td>
                        <td>通信端口，默认 9999。Master 和 Worker 必须使用相同端口</td>
                    </tr>
                    <tr>
                        <td>一机多帧</td>
                        <td>控制单个 Worker 同时渲染的帧数。<strong>0=使用帧范围命令</strong>（不拆分任务）；<strong>1=逐帧渲染</strong>；<strong>&gt;1=一机多帧</strong>（单个 Render.exe 进程同时渲染多帧）。范围 0-999 </td>
                    </tr>
                    <tr>
                        <td>管理节点</td>
                        <td>Master 模式下可点击此按钮查看已连接的 Worker 节点状态。显示内容包括：节点 IP、状态（空闲/渲染中）、当前任务、当前渲染层、<strong>帧进度（如 5/100）</strong>、完成数量</td>
                    </tr>
                    <tr>
                        <td>Master 地址</td>
                        <td>Worker 模式下需要填写 Master 计算机的局域网 IP 地址（如 192.168.1.100）</td>
                    </tr>
                    <tr>
                        <td>跳过已存在帧</td>
                        <td>启用后，Worker 渲染前会检查输出目录是否已存在该帧文件。如果存在则跳过，避免重复渲染。支持多种 Maya 输出命名格式</td>
                    </tr>
                    <tr>
                        <td>使用干净环境变量</td>
                        <td>启用后，渲染进程仅使用必要的系统环境变量和用户配置的环境变量，避免第三方软件环境变量冲突（如 ADSSO 等）</td>
                    </tr>
                    <tr>
                        <td>渲染行为</td>
                        <td>渲染中新增的文件自动排队渲染</td>
                        <td>默认关闭。勾选后，开始渲染后再添加的文件会自动排到当前队列末尾并继续渲染，无需等本批次结束后手动再次开始。未勾选时保持原行为：新文件只进入列表，需等当前批次结束后手动点"开始渲染"。悬停该选项时说明会显示在界面底部提示栏。仅适用于本机顺序/并行渲染，分布式渲染不支持</td>
                    </tr>
                </tbody>
            </table>

            <h3>文件列表列说明</h3>
            <table>
                <thead>
                    <tr>
                        <th>列名</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>状态</td>
                        <td>显示文件当前渲染状态：等待中（橙色）、渲染中（深橙）、完成（绿色）、失败（红色）、已停止（灰色）、暂停（浅灰）、超时（红色）、跳过（禁用，灰色）、<strong>优先帧完成（橙色）</strong></td>
                    </tr>
                    <tr>
                        <td>文件名</td>
                        <td>Maya 文件名，应用预设后会显示 [预设名] 后缀</td>
                    </tr>
                    <tr>
                        <td>渲染层</td>
                        <td>文件包含的渲染层列表，多个层以逗号分隔，双击可打开渲染层设置对话框</td>
                    </tr>
                    <tr>
                        <td>起始帧</td>
                        <td>渲染起始帧号。设置间断帧（Arnold -seq）时，此列显示间断帧列表，如 <code>1, 5, 10, 15</code>；设置优先帧时显示 <code>优先:1, 5, 10, 15</code></td>
                    </tr>
                    <tr>
                        <td>结束帧</td>
                        <td>渲染结束帧号。设置间断帧或优先帧时显示 <code>-</code></td>
                    </tr>
                    <tr>
                        <td>步长</td>
                        <td>帧步长（byFrame），如 1.0 表示每帧都渲染。设置间断帧或优先帧时显示 <code>-</code></td>
                    </tr>
                    <tr>
                        <td>总帧数</td>
                        <td>该文件需要渲染的总帧数</td>
                    </tr>
                    <tr>
                        <td>摄像机</td>
                        <td>当前使用的摄像机名称，双击可打开摄像机设置对话框</td>
                    </tr>
                    <tr>
                        <td>渲染器</td>
                        <td>文件使用的渲染器，双击可打开渲染器设置对话框</td>
                    </tr>
                    <tr>
                        <td>输出路径</td>
                        <td>文件自定义输出路径，显示"全局"表示使用全局输出路径</td>
                    </tr>
                    <tr>
                        <td>优先级</td>
                        <td>文件渲染优先级：高、中、低。开始渲染时高优先级文件优先渲染</td>
                    </tr>
                </tbody>
            </table>

            <h3>渲染优先级</h3>
            <p>可以为文件设置渲染优先级，高优先级的文件会优先渲染：</p>
            <ul>
                <li><strong>设置优先级</strong> - 右键文件选择"设置优先级"子菜单，可选择"高"、"中"、"低"三个等级。</li>
                <li><strong>批量设置</strong> - 选中多个文件后右键，可批量设置优先级。</li>
                <li><strong>优先级排序</strong> - 开始渲染时，任务队列会按优先级排序：高优先级 > 中优先级 > 低优先级 > 未设置。</li>
                <li><strong>视觉区分</strong> - 文件列表中会显示优先级列，方便查看。</li>
                <li><strong>持久化</strong> - 优先级设置会自动保存，下次启动时恢复。</li>
            </ul>
            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>优先级只影响渲染顺序，不影响渲染质量或速度。适合需要优先完成某些重要镜头的场景。</p>
            </div>

            <h3>超时设置</h3>
            <p>在渲染设置面板提供超时控制，可灵活管理渲染任务：</p>

            <h4>单任务超时（分钟）</h4>
            <ul>
                <li><strong>功能</strong>：设置单个文件渲染的最大时间</li>
                <li><strong>默认值</strong>：1440 分钟（24小时）</li>
                <li><strong>优先级</strong>：项目预设超时 > 全局超时</li>
                <li><strong>生效条件</strong>：勾选"单任务超时"复选框后生效</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>如果在关机倒计时期间取消渲染，或点击"清空"按钮，已计划的关机将被自动取消。</p>
            </div>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>超时时间设置应根据实际渲染场景进行调整。复杂场景可能需要更长超时时间。</p>
            </div>
        </section>

        <!-- 功能详解 -->
        <section id="features">
            <h2>功能详解</h2>

            <h3>文件添加</h3>
            <p>支持多种方式添加文件：</p>
            <ul>
                <li><strong>按钮添加</strong> - 点击"添加文件"按钮，在文件选择对话框中选择一个或多个 .ma/.mb 文件。</li>
                <li><strong>拖拽添加</strong> - 直接将文件从资源管理器拖拽到窗口任意位置。</li>
            </ul>

            <h3>项目预设快速应用</h3>
            <p>在文件列表上方有一排快速预设操作按钮：</p>
            <ul>
                <li><strong>项目预设下拉框</strong> - 选择已创建的预设</li>
                <li><strong>应用到选中文件</strong> - 将选中的预设应用到当前选中的文件</li>
                <li><strong>应用到全部</strong> - 将选中的预设应用到所有文件</li>
                <li><strong>项目预设管理</strong> - 打开预设管理窗口，创建/编辑/删除预设</li>
                <li><strong>环境变量配置</strong> - 设置自定义环境变量和预设</li>
                <li><strong>插件加载配置</strong> - 配置预加载的插件和模块</li>
                <li><strong>?</strong> - 查看完整使用说明</li>
            </ul>
            <p><strong>提示</strong>：应用预设后，文件名后会显示预设名称，如 <code>test.ma [Arnold 2024]</code></p>

            <h3>文件解析</h3>
            <p>勾选"解析文件"后，软件会解析每个 Maya 文件，提取以下信息：</p>
            <ul>
                <li>渲染层列表</li>
                <li>帧范围（起始帧、结束帧、步长）</li>
                <li>摄像机列表（包含场景中的所有摄像机）</li>
                <li>当前渲染器</li>
            </ul>
            <p><strong>注意</strong>：解析文件时不会自动设置摄像机和渲染器，需要用户手动选择。这样可以保留用户手动设置的优先级。</p>

            <h4>什么时候会解析</h4>
            <p>解析需要启动 Maya 进程，耗时几秒到几十秒，所以软件<strong>只在下面两种情况下解析</strong>，其余时候不会自作主张地跑起来：</p>
            <ul>
                <li><strong>添加文件时</strong> — 在勾选了"解析文件"的前提下，新加入的文件会自动解析。解析在后台进行，期间状态列显示"解析中"，界面可正常操作。</li>
                <li><strong>右键「解析文件」时</strong> — 对已存在的文件重新解析，完成后<strong>自动展开</strong>它的渲染层列表。支持多选批量解析。</li>
            </ul>
            <p><strong>启动软件不会自动解析</strong>：上次的解析结果已随文件列表一起保存，启动时直接复用；如果某个文件还没有解析结果，它会保持未解析状态，等你需要时再右键解析。</p>
            <p>同理，在属性配置面板里切换"使用 mayapy 解析文件"或"解析方式"，也<strong>只保存配置、不会触发解析</strong>，改动需要重新解析才生效。</p>

            <h4>mayapy 解析</h4>
            <p>勾选"mayapy 解析"后，所有文件（包括 .ma）都会通过 Maya 的 mayapy 程序打开场景后再读取，而不是直接读取文件内容。这可以提供更准确的解析结果，特别是在以下场景：</p>
            <ul>
                <li>.ma 文件直接解析不准确时</li>
                <li>需要获取更完整的渲染层信息</li>
                <li><strong>场景使用 Render Setup（新层系统）时</strong></li>
                <li>文件中包含复杂表达式或引用</li>
            </ul>
            <p><strong>注意</strong>：勾选"mayapy 解析"要求系统已安装 Maya 且能检测到安装路径。如果系统未安装 Maya，软件会自动回退到直接解析 .ma 文件，不会影响使用。</p>
            <p><strong>注意</strong>：切换该开关<strong>只保存配置，不会立即解析</strong>。要让它对已有文件生效，用右键菜单的"解析文件"重新解析；新添加的文件则照常自动解析。</p>

            <div class="warning-box">
                <div class="warning-title">.mb 文件说明</div>
                <p><strong>.ma 文件</strong>（ASCII 格式）：可直接解析，无需 Maya 运行环境。<br>
                <strong>.mb 文件</strong>（二进制格式）：需要通过 Maya 的 mayapy 解析，要求系统已安装 Maya 且能正确检测到安装路径。如果 Maya 未安装或路径检测失败，.mb 文件将无法解析帧范围和渲染层信息。</p>
            </div>

            <p>无论是否勾选"mayapy 解析"，.mb 文件始终需要通过 mayapy 解析。</p>

            <h4>渲染层系统（传统渲染层 / Render Setup）</h4>
            <p>Maya 有两套互斥的渲染层系统，两者存放"层覆盖"（例如某层单独设置的帧范围）的位置完全不同，解析时必须分开处理：</p>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr><th>系统</th><th>场景特征</th><th>层覆盖存放位置</th></tr>
                    </thead>
                    <tbody>
                        <tr><td>传统渲染层</td><td>只有 <code>renderLayer</code> 节点</td><td>该层自己的 <code>adjustments</code> 数组</td></tr>
                        <tr><td>Render Setup</td><td>存在 <code>renderSetup</code> 节点（Maya 2017+）</td><td>层下 collection 上的 <code>absUniqueOverride</code> 节点</td></tr>
                    </tbody>
                </table>
            </div>
            <ul>
                <li><strong>未勾选"mayapy 解析"时</strong>，.ma 文件走直接解析，只能识别传统渲染层。Render Setup 场景会读到内部层名（带 <code>rs_</code> 前缀），且读不到各层的帧覆盖。引用文件中的渲染层现在会一并读取（只支持 .ma 引用，.mb 引用仍需勾选 mayapy）。</li>
                <li><strong>勾选"mayapy 解析"后</strong>，两套系统都能正确解析，Render Setup 场景会给出美术看到的层名与各自的帧范围。</li>
            </ul>
            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>"解析方式"建议保持"自动（按场景判定）"：工具会按场景里的 <code>renderSetup</code> 节点自动选择层系统，老场景也不会读空。手动选择"传统渲染层"时只解析传统渲染层，Render Setup 的内部层（带 <code>rs_</code> 前缀）不会纳入；手动选择"Render Setup"时只解析 Render Setup 系统层，传统渲染层不会纳入。所选层系统在场景中不存在时结果为空，不会回退到另一套系统。Deadline 提交面板里也有同样的解析方式下拉，两处双向同步。</p>
                <p>解析时会读取每层的「可渲染(Renderable)」开关（传统层读 <code>renderLayer.renderable</code>，Render Setup 读内部 <code>rs_&lt;层名&gt;.renderable</code>）。关闭渲染的层不会显示在渲染层列表里，本地批渲染和 Deadline 提交也会自动跳过，与 Maya 官方批渲染行为一致。需要渲染这类层时，在「选择渲染层」对话框里手动勾选添加即可，之后以手动选择为准，照常参与渲染。</p>
                <p>Render Setup 场景仍需勾选"mayapy 解析"，因为直接读 .ma 只能识别传统渲染层。也可以在"添加层"对话框的"从文件解析"选项卡里单独指定，该处选择优先。</p>
                <p>渲染时工具会自动按场景层系统设置 <code>MAYA_ENABLE_LEGACY_RENDER_LAYERS</code>，详见「环境变量配置 → 旧层系统开关」。</p>
            </div>

            <h4>解析时预览渲染层设置</h4>
            <p>勾选"解析时预览渲染层设置"后，添加文件时会弹出预览对话框，可直观查看并选择渲染层及帧数。在预览对话框中：</p>
            <ul>
                <li>可以勾选/取消勾选需要的渲染层</li>
                <li>可以编辑每个层的帧范围（起始帧、结束帧、步长）</li>
                <li>点击"确认选择"后，只添加选中的层，不会修改已有层的帧设置</li>
                <li>点击"取消"会移除该文件</li>
            </ul>
            <p><strong>注意</strong>：此选项需要同时勾选"解析文件"；场景使用 Render Setup 时还需勾选"mayapy 解析"，否则预览里会出现带 <code>rs_</code> 前缀的内部层名，帧范围也不准确。</p>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>解析过程在后台线程中进行，不会阻塞界面操作。大型文件可能需要几秒到几十秒不等。</p>
                <p>勾选"解析文件"后，解析到的帧范围会自动应用到所有渲染层。如需单独设置各层帧范围，可双击起始帧/结束帧/步长/总帧数列进行编辑。</p>
            </div>

            <h3>帧范围设置</h3>
            <p>帧范围可通过以下方式设置：</p>
            <ul>
                <li><strong>自动解析</strong> - 勾选"解析文件"选项后，自动从 Maya 文件中读取帧范围并应用到所有渲染层。</li>
                <li><strong>帧范围来源</strong> - 勾选"mayapy 解析"时读取的是场景的<strong>渲染设置</strong>（Render Settings 中的 Frame Range），而不是时间轴范围。Maya 里这两者是互相独立的，时间轴拉到 1-125 而实际只渲染 101-108 是很常见的情况。</li>
                <li><strong>双击编辑</strong> - 双击文件节点或渲染层节点的起始帧/结束帧/步长/总帧数列，直接编辑修改。</li>
                <li><strong>帧范围设置对话框</strong> - 双击文件节点的任意帧数列，弹出帧范围设置对话框，包含"从场景文件获取帧数范围"按钮。</li>
            </ul>

            <h4>自动计算</h4>
            <p>修改任意帧数参数后，其他相关参数会自动计算：</p>
            <ul>
                <li>修改起始帧或结束帧 → 自动计算总帧数</li>
                <li>修改总帧数 → 自动计算结束帧</li>
                <li>修改步长 → 自动更新总帧数</li>
            </ul>

            <h4>间断帧（Arnold -seq）</h4>
            <p>在帧范围设置对话框中，可以设置间断帧（仅 Arnold 渲染器支持）：</p>
            <ul>
                <li><strong>输入格式</strong> - 支持多种格式：
                    <ul>
                        <li>空格分隔的单个帧号：<code>1 5 10 15</code></li>
                        <li>范围格式：<code>1-10,35-40,50-101</code></li>
                        <li>混合格式：<code>1 5 10-20,30-40</code></li>
                    </ul>
                </li>
                <li><strong>优先级</strong> - 使用间断帧时，起始帧/结束帧/步长将被忽略。</li>
                <li><strong>总帧数</strong> - 自动计算为间断帧列表的长度。</li>
                <li><strong>渲染命令</strong> - Arnold 渲染器使用 <code>-seq</code> 参数批量渲染指定帧。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>间断帧适用于只渲染特定帧的场景，如测试渲染或补帧渲染。</p>
                <p>文件节点的帧数修改会同步应用到所有渲染层。渲染层节点的帧数修改只影响当前层。</p>
            </div>

            <h4>优先帧渲染</h4>
            <p>可以设置优先帧，让指定的帧优先渲染，然后再渲染剩余帧：</p>
            <ul>
                <li><strong>输入格式</strong> - 空格分隔的帧号列表，如 <code>1 5 10 15</code>。</li>
                <li><strong>渲染顺序</strong> - 先渲染优先帧，再渲染剩余帧（起始帧到结束帧范围内，排除优先帧）。</li>
                <li><strong>Arnold 支持</strong> - Arnold 渲染器使用 <code>-seq</code> 参数批量渲染优先帧，如 <code>-seq 1 5 10 15</code>。</li>
                <li><strong>其他渲染器</strong> - Redshift/V-Ray/Octane 等非 Arnold 渲染器采用逐帧渲染方式，每帧单独执行一个命令，如 <code>-s 1 -e 1</code>、<code>-s 5 -e 5</code>。</li>
                <li><strong>跳过已存在帧</strong> - 优先帧渲染不添加跳过已存在帧命令；剩余帧渲染时添加 <code>-skipExistingFrames 1</code>（默认模式）或 <code>-preRender "setAttr redshiftOptions.skipExistingFrames 1"</code>（兼容模式）。</li>
                <li><strong>显示方式</strong> - 文件列表中起始帧列显示 <code>优先:1, 5, 10, 15</code>。</li>
                <li><strong>状态变化</strong> - 优先帧完成后，文件状态显示为"优先帧完成"（橙色），任务历史中也会记录优先帧完成状态。</li>
            </ul>

            <h5>渲染命令示例</h5>
            <p><strong>Arnold 渲染器（优先帧 101, 105, 108）</strong>：</p>
            <div class="code-block">
Render.exe -r arnold -rd D:/output -proj D:/project -seq 101 105 108 scene.ma
            </div>

            <p><strong>Redshift 渲染器（优先帧 101, 105, 108）</strong>：</p>
            <div class="code-block">
Render.exe -r redshift -rd D:/output -proj D:/project -s 101 -e 101 scene.ma
Render.exe -r redshift -rd D:/output -proj D:/project -s 105 -e 105 scene.ma
Render.exe -r redshift -rd D:/output -proj D:/project -s 108 -e 108 scene.ma
            </div>

            <p><strong>Redshift 剩余帧渲染（默认模式）</strong>：</p>
            <div class="code-block">
Render.exe -r redshift -rd D:/output -proj D:/project -s 102 -e 104 -b 1 -skipExistingFrames 1 scene.ma
            </div>

            <p><strong>Redshift 剩余帧渲染（兼容模式）</strong>：</p>
            <div class="code-block">
Render.exe -r redshift -rd D:/output -proj D:/project -s 102 -e 102 -preRender "setAttr redshiftOptions.skipExistingFrames 1" scene.ma
Render.exe -r redshift -rd D:/output -proj D:/project -s 103 -e 103 -preRender "setAttr redshiftOptions.skipExistingFrames 1" scene.ma
Render.exe -r redshift -rd D:/output -proj D:/project -s 104 -e 104 -preRender "setAttr redshiftOptions.skipExistingFrames 1" scene.ma
...
            </div>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>优先帧适用于需要优先查看关键帧效果的场景，如先渲染镜头的关键动作帧，再渲染中间过渡帧。</p>
                <p>优先帧和间断帧不能同时使用，设置优先帧时不能设置间断帧。</p>
                <p>优先帧完成后状态显示为橙色"优先帧完成"，全速渲染剩余帧完成后恢复为绿色"完成"。</p>
            </div>

            <h4>全速渲染剩余帧</h4>
            <p>当优先帧渲染完成后，可以使用"全速渲染剩余帧"功能继续渲染剩余帧：</p>
            <ul>
                <li><strong>普通模式</strong> - 优先帧完成后，所有任务暂停等待。用户点击"全速渲染剩余帧"按钮后，按任务队列顺序依次渲染每个任务的剩余帧。</li>
                <li><strong>全速模式</strong> - 点击"全速渲染剩余帧"按钮后，系统进入全速模式，自动按队列顺序继续渲染所有暂停任务，无需手动干预。</li>
                <li><strong>选中渲染</strong> - 在文件列表中选中部分优先帧完成的任务后点击"全速渲染剩余帧"，只渲染选中任务的剩余帧；未选中任何文件时，渲染所有优先帧完成任务的剩余帧。</li>
                <li><strong>渲染顺序</strong> - 按任务队列顺序依次处理，每个任务的剩余帧渲染完成后自动处理下一个。</li>
                <li><strong>任务状态</strong> - 优先帧完成的任务会显示为"优先帧完成"（橙色），全速渲染完成后恢复"已完成"（绿色）。</li>
                <li><strong>持久化</strong> - 优先帧完成状态会保存到配置文件，重启后可恢复并继续渲染剩余帧。</li>
            </ul>

            <h5>按钮状态说明</h5>
            <table>
                <thead>
                    <tr>
                        <th>场景</th>
                        <th>开始渲染按钮</th>
                        <th>全速渲染剩余帧按钮</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>无优先帧任务</td>
                        <td>可用</td>
                        <td>禁用</td>
                    </tr>
                    <tr>
                        <td>存在优先帧完成的任务</td>
                        <td>可用</td>
                        <td>可用（橙色高亮）</td>
                    </tr>
                    <tr>
                        <td>全速渲染进行中</td>
                        <td>禁用</td>
                        <td>禁用</td>
                    </tr>
                    <tr>
                        <td>渲染进行中（非全速）</td>
                        <td>禁用</td>
                        <td>禁用</td>
                    </tr>
                </tbody>
            </table>

            <h5>工作流程示意</h5>
            <ol class="step-list">
                <li><strong>设置优先帧</strong> - 在"优先帧"输入框中输入需要优先渲染的帧号，如 <code>1 10 20</code></li>
                <li><strong>开始渲染</strong> - 点击"开始渲染"按钮，软件会优先渲染指定的帧</li>
                <li><strong>等待优先帧完成</strong> - 优先帧渲染完成后，任务状态变为"优先帧完成"（橙色），渲染暂停</li>
                <li><strong>检查效果</strong> - 用户可以检查优先帧的渲染效果，确认是否继续渲染</li>
                <li><strong>全速渲染</strong> - 点击"全速渲染剩余帧"按钮，继续渲染所有任务的剩余帧</li>
                <li><strong>完成</strong> - 所有剩余帧渲染完成后，任务状态恢复为"完成"（绿色）</li>
            </ol>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>点击"全速渲染剩余帧"后，系统会禁用该按钮并进入全速模式，后续任务完成后会自动继续下一个暂停任务。</p>
                <p>如果想中途停止全速模式，可以点击"停止"按钮终止所有渲染任务。</p>
                <p>如果想放弃渲染剩余帧，可以右键文件选择"重置状态"，将状态重置为"等待中"。</p>
            </div>

            <h5>手动标记优先帧完成</h5>
            <p>除了自动检测外，还可以手动标记文件为"优先帧完成"状态：</p>
            <ul>
                <li><strong>右键菜单</strong> - 右键文件选择"标记为优先帧完成"</li>
                <li><strong>批量操作</strong> - 选中多个文件后，右键选择"文件设置" → "标记为优先帧完成"</li>
                <li><strong>用途</strong> - 适用于优先帧已经通过其他方式渲染完成的场景</li>
            </ul>

            <h4>项目路径（-proj）</h4>
            <p>可以设置 Maya 项目路径，让渲染器使用该项目路径下的资源（贴图、缓存、引用文件等）：</p>
            <ul>
                <li><strong>输入格式</strong> - Maya 项目文件夹路径，如 <code>D:/projects/shot01</code>。</li>
                <li><strong>渲染命令</strong> - 添加 <code>-proj</code> 参数到渲染命令中。</li>
                <li><strong>资源查找</strong> - 渲染器会优先从项目路径中查找贴图、缓存等资源。</li>
                <li><strong>引用文件</strong> - 如果场景中有引用文件，项目路径会影响引用文件的查找路径。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>项目路径适用于场景文件依赖项目结构的场景，如使用项目相对路径的贴图或缓存。</p>
                <p>如果不设置项目路径，渲染器会使用场景文件所在目录作为项目路径。</p>
            </div>

            <h3>渲染器设置</h3>
            <p>渲染器可以通过以下方式设置（优先级从高到低）：</p>
            <ul>
                <li><strong>单独设置</strong> - 双击文件列表中的渲染器列，可为单个文件设置不同的渲染器（优先级最高）。</li>
                <li><strong>预设设置</strong> - 应用预设时使用预设中的渲染器设置。</li>
                <li><strong>全局设置</strong> - 在设置区域选择渲染器，所有文件使用同一渲染器。</li>
                <li><strong>文件自带</strong> - 不设置渲染器时，使用 Maya 文件本身设置的渲染器。</li>
            </ul>

            <h3>同步到文件</h3>
            <p>渲染器选择器右侧有一个"同步到文件"复选框：</p>
            <ul>
                <li><strong>勾选（默认）</strong> - 切换渲染器时，会同步更新所有文件的渲染器设置。适合统一使用同一渲染器的场景。</li>
                <li><strong>取消勾选</strong> - 切换渲染器时，不会修改已有文件的渲染器设置。适合不同文件使用不同渲染器的场景。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>"同步到文件"设置会保存到 <code>config/config.json</code>，下次启动时自动恢复。</p>
                <p>即使取消勾选，新添加的文件仍会使用当前选择的渲染器。</p>
            </div>

            <h3>摄像机设置</h3>
            <p>摄像机可以通过以下方式设置：</p>
            <ul>
                <li><strong>单独设置</strong> - 双击文件列表中的摄像机列，可从文件解析的摄像机列表中选择或手动输入摄像机名称。</li>
                <li><strong>预设设置</strong> - 应用预设时使用预设中的摄像机设置。</li>
            </ul>

            <h3>单独设置优先级</h3>
            <p>重要：单独设置的渲染器、摄像机、渲染层等参数，优先级高于项目预设。</p>
            <ul>
                <li>如果用户手动修改了某个参数，预设中的相同参数不会覆盖手动设置的值。</li>
                <li>可以通过右键菜单"清除所有设置"或"清除渲染器/摄像机"来清除单独设置。</li>
            </ul>

            <h3>刷新列表</h3>
            <p>点击"刷新列表"按钮会重新加载文件列表，同时保持以下状态：</p>
            <ul>
                <li><strong>渲染状态保持</strong> - 已完成、失败等渲染状态不会因刷新而丢失</li>
                <li><strong>设置保持</strong> - 渲染器、摄像机、输出路径等设置保持不变</li>
                <li><strong>智能更新</strong> - 只更新文件的基本信息，不覆盖用户手动设置</li>
            </ul>

            <h3>日志控制</h3>
            <p>日志输出区下方提供三个复选框，分别控制不同类型的日志输出：</p>
            
            <h4>实时捕获渲染日志 vs 显示日志</h4>
            <p>这两个选项控制不同来源和层级的日志，功能独立：</p>
            
            <table>
                <thead>
                    <tr>
                        <th>选项</th>
                        <th>位置</th>
                        <th>作用</th>
                        <th>用途</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><strong>实时捕获渲染日志</strong></td>
                        <td>渲染设置</td>
                        <td><strong>总闸</strong>，控制是否从渲染进程读取输出。关闭后看不到任何渲染日志，可提升速度</td>
                        <td>日常渲染可关闭以提速</td>
                    </tr>
                    <tr>
                        <td><strong>显示日志</strong></td>
                        <td>渲染设置</td>
                        <td>控制 DEBUG 级别、环境变量加载、路径解析等调试信息是否显示</td>
                        <td>调试配置问题时启用</td>
                    </tr>
                </tbody>
            </table>
            
            <h4>详细说明</h4>
            <ul>
                <li><strong>实时捕获渲染日志</strong> - 勾选后会捕获 Maya 渲染器（如 Arnold、V-Ray、Redshift 等）的实时输出，包括渲染进度百分比、渲染器初始化信息、渲染错误和警告等。软件会自动过滤无用的插件加载日志（如 Arnold 插件加载信息、系统信息等）。</li>
                <li><strong>显示日志</strong> - 勾选后显示软件自身的详细调试信息，包括：输出路径解析结果、Render.exe 路径、文件路径、选择的渲染器、环境变量数量、QT_QPA_PLATFORM 设置、完整执行命令等。未勾选时，只显示最简化的日志："[INFO] 开始渲染任务..." 和 "[SUCCESS] 任务...渲染完成"。此选项不影响渲染速度，仅控制软件自身日志的详细程度。</li>
                <li><strong>记录日志文件</strong>（默认关闭） - 勾选后会将所有日志写入 <code>render.log</code> 文件。日志文件在勾选时创建，不勾选时不会创建。</li>
            </ul>
            
            <div class="tip-box">
                <div class="tip-title">使用建议</div>
                <p><strong>日常渲染</strong>：关闭"实时捕获"和"显示日志"，速度最快。<br>
                <strong>调试问题</strong>：同时勾选两个选项，查看完整的渲染过程和环境变量配置。<br>
                <strong>仅看进度</strong>：仅勾选"实时捕获渲染日志"，可看到渲染进度而不显示调试信息。</p>
            </div>
            
            <p>日志设置会自动保存，下次启动时保持上次的状态。</p>

            <div class="tip-box">
                <div class="tip-title">性能提示</div>
                <p>启用"实时捕获渲染日志"会在后台线程中读取渲染器输出，对渲染性能影响极小。软件会自动过滤无用的插件加载日志，减少 UI 更新频率。如需极致性能可取消勾选。</p>
            </div>

            <h4>自动过滤的日志类型</h4>
            <p>启用实时捕获后，软件会自动过滤以下无用日志，减少 UI 更新：</p>
            <ul>
                <li><strong>插件加载信息</strong> - 包含 "uses Arnold" 或 ".dll:" 的日志</li>
                <li><strong>渲染器启动信息</strong> - 以时间戳开头的 Arnold 渲染器初始化日志</li>
                <li><strong>空行和分隔符</strong> - 空白行和 "|" 符号</li>
            </ul>

            <h3>输出路径</h3>
            <p>输出路径支持三种设置方式：</p>
            <ul>
                <li><strong>全局路径</strong> - 在设置区域设置，所有文件输出到同一目录。</li>
                <li><strong>预设路径</strong> - 在预设中配置，应用预设的文件使用预设的输出路径。</li>
                <li><strong>文件自定义</strong> - 右键文件选择"设置输出路径"，为单个文件指定独立输出目录。</li>
            </ul>

            <h4>文件级别自定义设置</h4>
            <p>通过右键菜单的"文件设置"子菜单，可以为单个文件配置独立的设置项，这些设置的优先级最高（文件自定义 > 预设 > 全局）：</p>
            <ul>
                <li><strong>设置环境变量</strong> - 为该文件配置独立的环境变量列表，覆盖全局和预设的环境变量设置。支持添加、删除、清空操作。</li>
                <li><strong>设置插件</strong> - 为该文件配置独立的插件列表，覆盖全局和预设的插件设置。支持手动添加路径、从文件导入（.mll/.mod）、删除、清空操作。</li>
                <li><strong>设置输出路径模板</strong> - 为该文件配置独立的输出路径模板，覆盖全局和预设的模板设置。支持启用/禁用开关和模板变量（<code>{dir}</code>、<code>{parent}</code>、<code>{name}</code> 等）。</li>
            </ul>
            <p><strong>注意</strong>：文件级别自定义设置会保存到 config/file_list.json 中，重启应用后自动恢复。可通过"清除所有设置"清除这些自定义设置。</p>

            <h4>输出路径模板</h4>
            <p>输出路径模板功能允许使用占位符动态生成输出路径，便于按项目结构组织渲染输出：</p>
            
            <h4>启用开关</h4>
            <ul>
                <li><strong>启用输出路径模板</strong> - 勾选此复选框后，模板功能才会生效。未勾选时，即使设置了模板内容也不会应用。</li>
            </ul>

            <h4>支持的占位符</h4>
            <table>
                <thead>
                    <tr>
                        <th>占位符</th>
                        <th>说明</th>
                        <th>示例</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><code>{dir}</code></td>
                        <td>场景文件所在目录</td>
                        <td><code>D:/project/scene</code></td>
                    </tr>
                    <tr>
                        <td><code>{parent}</code> / <code>{parent1}</code></td>
                        <td>上一级目录</td>
                        <td><code>D:/project</code></td>
                    </tr>
                    <tr>
                        <td><code>{parent2}</code></td>
                        <td>上上级目录</td>
                        <td><code>D:/</code></td>
                    </tr>
                    <tr>
                        <td><code>{parent3}</code> ~ <code>{parent10}</code></td>
                        <td>更多级父目录（最多支持10级）</td>
                        <td>逐级向上查找</td>
                    </tr>
                    <tr>
                        <td><code>{name}</code></td>
                        <td>文件名（不含扩展名）</td>
                        <td><code>scene</code></td>
                    </tr>
                </tbody>
            </table>

            <h4>使用示例</h4>
            <div class="code-block">
                <pre><span class="comment"># 示例 1：输出到场景文件的上一级目录的 output 文件夹</span>
模板: {parent}/output
场景文件: D:/project/scenes/scene.ma
最终路径: D:/project/output

<span class="comment"># 示例 2：输出到场景文件所在目录的 render 文件夹</span>
模板: {dir}/render
场景文件: D:/project/scenes/scene.ma
最终路径: D:/project/scenes/render

<span class="comment"># 示例 3：输出到上上级目录的 renders/文件名 文件夹</span>
模板: {parent2}/renders/{name}
场景文件: D:/project/scenes/shot01/scene.ma
最终路径: D:/project/renders/scene

<span class="comment"># 示例 4：结合输出路径使用（模板为相对路径）</span>
输出路径: S:/LX
模板: vender
场景文件: D:/project/scenes/shot01/scene.ma
最终路径: S:/LX/vender

<span class="comment"># 示例 5：模板为绝对路径时，忽略输出路径（二选一）</span>
输出路径: S:/LX
模板: {parent}/output
场景文件: D:/project/scenes/scene.ma
最终路径: D:/project/output（模板解析为绝对路径，忽略输出路径）

<span class="comment"># 示例 6：使用多级父目录</span>
模板: {parent3}/renders/{name}
场景文件: D:/a/b/c/d/scene.ma
最终路径: D:/a/renders/scene</pre>
            </div>

            <h4>输出路径与模板的关系</h4>
            <div class="warning-box">
                <div class="warning-title">重要说明</div>
                <p><strong>输出路径和输出路径模板是二选一的关系：</strong></p>
                <ul>
                    <li><strong>模板解析为绝对路径时</strong>：直接使用模板解析结果，忽略输出路径设置。例如模板 <code>{dir}/vender</code> 中的 <code>{dir}</code> 会替换为场景文件所在目录的完整路径（如 <code>D:/project</code>），最终路径为 <code>D:/project/vender</code>，输出路径设置被忽略。</li>
                    <li><strong>模板为相对路径时</strong>：模板解析结果会与输出路径组合。例如输出路径 <code>S:/LX</code>，模板 <code>vender</code>，最终路径为 <code>S:/LX/vender</code>。</li>
                </ul>
                <p><strong>建议用法：</strong></p>
                <ul>
                    <li>如果需要固定输出目录，只设置输出路径，不启用模板。</li>
                    <li>如果需要根据场景文件位置动态生成输出目录，启用模板，输出路径留空或设置为基础路径配合相对路径模板。</li>
                </ul>
            </div>

            <h4>优先级说明</h4>
            <p>输出路径的优先级从高到低：</p>
            <ol>
                <li><strong>文件级自定义输出路径</strong>（最高优先级）- 通过右键菜单设置，不使用模板</li>
                <li><strong>项目预设输出路径</strong> - 如果预设中设置了输出路径和模板，则应用预设的模板</li>
                <li><strong>全局输出路径 + 模板</strong>（最低优先级）- 使用全局设置的路径和模板</li>
            </ol>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>如果只设置了模板而没有设置基础路径，模板解析结果将直接作为最终输出路径。</p>
                <p>模板功能在项目预设中完全支持，可以为不同项目配置不同的模板。</p>
            </div>

            <h3>渲染控制</h3>
            <table>
                <thead>
                    <tr>
                        <th>按钮</th>
                        <th>功能</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>开始渲染</td>
                        <td>从头开始按队列顺序渲染所有文件。如有已完成任务，会询问是否跳过</td>
                    </tr>
                    <tr>
                        <td>暂停</td>
                        <td>暂停所有正在渲染的任务，任务状态变为"已停止"。再次点击"继续"时，从暂停的任务位置重新开始渲染</td>
                    </tr>
                    <tr>
                        <td>停止</td>
                        <td>停止所有渲染任务，清空当前队列</td>
                    </tr>
                    <tr>
                        <td>任务历史</td>
                        <td>查看渲染任务历史记录，支持清空记录</td>
                    </tr>
                    <tr>
                        <td>清空</td>
                        <td>清空文件列表和所有设置</td>
                    </tr>
                    <tr>
                        <td>生成脚本</td>
                        <td>生成批处理渲染脚本</td>
                    </tr>
                </tbody>
            </table>

            <h3>渲染过程中添加文件</h3>
            <p>开始渲染后再添加文件，行为取决于"更多设置 → 渲染行为 → 渲染中新增的文件自动排队渲染"是否勾选（默认关闭，状态自动保存；悬停该项时说明会显示在底部提示栏）：</p>
            <ul>
                <li><strong>未勾选（默认，原有行为）</strong>：新文件只进入列表，状态显示"等待中"，<strong>不会</strong>加入当前渲染批次。需要等本批次全部结束（"开始渲染"按钮重新可用）后手动再点一次。</li>
                <li><strong>已勾选</strong>：新文件会自动追加到当前队列末尾并继续渲染，无需手动重新开始。队列已经跑空、没有任务在运行时，添加后会立即启动。</li>
            </ul>
            <p>细节：</p>
            <ul>
                <li>勾选了"解析文件"的新文件会先处于"解析中"，<strong>等解析完成、层数据就绪后才会入队</strong>，避免用空的层信息启动渲染；</li>
                <li>新文件追加在队列末尾，不会打乱已在渲染或已排队的任务顺序；</li>
                <li>只接收"等待中"的文件，已完成、失败、已禁用的文件不会被重新加入；</li>
                <li>暂停状态下添加只会入队，恢复后才继续渲染；</li>
                <li>该功能仅适用于本机渲染（顺序渲染和单机并行渲染）。<strong>分布式渲染不适用</strong>：任务由 Master 统一拆分分发，渲染中添加的文件需要重新发起渲染。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>渲染过程中仍然可以添加文件，但"刷新列表"会被拒绝，避免正在渲染的任务和界面数据不一致。</p>
            </div>

            <h3>帧进度（Redshift）</h3>
            <p>Redshift 不打印帧内百分比，但每渲一帧都会在日志里给出帧序号，工具直接据此推进进度，不需要额外开关。</p>
            <ul>
                <li><strong>帧进度来源</strong>：Redshift 每渲一帧都会打印 <code>Rendering layer 'X', frame 101 (1/10)</code>，括号里是「该层第几帧 / 该层总帧数」。工具直接解析这个序号推进总进度，总工作量按「层数 × 帧数」计算，因此 7 个层各 1 帧时会依次显示 14%、28%、42%、57%、71%、85%、100%，多帧多层也能正确换算。</li>
                <li><strong>帧内耗时估算</strong>：Redshift 不输出帧内百分比，所以当前帧的进度用最近 5 帧的中位耗时估算（个别特别快/特别慢的帧不会带偏整体），每 0.5 秒刷新一次；实际耗时超过预估时，进度会继续缓慢逼近 99%，不会卡死；该帧渲完时直接跳到 100%。第一帧还没有历史耗时，会停在 0% 直到渲完。</li>
                <li><strong>兼容旧版</strong>：Redshift 3.0.x 没有 <code>Frame done</code> 行，工具用「下一帧开始」来推断上一帧已完成；两个版本的输出都能正确推进。</li>
            </ul>
            <p>说明：</p>
            <ul>
                <li>Redshift 不提供帧内真实百分比，层内的数值是估算值：真实的层完成信号到达时会直接跳到该层的比例（如 14% → 28%），估算值仅供参考；</li>
                <li>仅对使用 Render.exe 的本机渲染生效，分布式渲染仍由 Master 自己的拆帧逻辑处理；</li>
                <li>不输出帧号的渲染器只能按已完成的帧数推进，帧内进度条可能长时间不动。</li>
            </ul>

            <h3>任务历史记录</h3>
            <p>软件会自动记录每次渲染任务的结果，包括：</p>
            <ul>
                <li><strong>文件名</strong>：渲染的 Maya 文件名</li>
                <li><strong>状态</strong>：完成（绿色）、失败（红色）或优先帧完成（橙色）</li>
                <li><strong>时间</strong>：任务完成的时间戳</li>
                <li><strong>文件路径</strong>：Maya 源文件的完整路径</li>
                <li><strong>输出路径</strong>：该文件渲染时的输出目录路径</li>
                <li><strong>信息</strong>：任务执行的详细信息</li>
            </ul>

            <h4>任务历史管理</h4>
            <p>点击"任务历史"按钮打开任务历史对话框，支持以下批量清除操作：</p>
            <ul>
                <li><strong>清除选中</strong> - 删除选中的任务历史记录</li>
                <li><strong>清除完成</strong> - 删除所有状态为"完成"的任务历史记录</li>
                <li><strong>清除失败</strong> - 删除所有状态为"失败"的任务历史记录</li>
                <li><strong>清空记录</strong> - 清空所有任务历史记录</li>
                <li><strong>打开文件</strong> - 打开选中记录对应的 Maya 文件所在目录</li>
                <li><strong>打开输出路径</strong> - 打开选中记录对应的输出路径文件夹</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>清除操作无需确认，点击后立即执行。任务历史记录独立于文件列表，清除历史记录不会影响文件列表中的文件。</p>
            </div>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>渲染任务的渲染历史会自动保存到 config/file_list.json，下次启动时会自动恢复。可以通过右键菜单手动标记文件状态为完成或失败。</p>
            </div>

            <h3>文件列表持久化</h3>
            <p>软件会自动将添加的文件列表及其设置保存到配置文件中，下次启动时自动加载：</p>
            <ul>
                <li><strong>自动保存</strong>：添加、删除文件或修改设置时自动保存到 config/file_list.json 和 config/config.json</li>
                <li><strong>自动加载</strong>：启动软件时自动加载上次保存的文件列表及其设置</li>
                <li><strong>智能过滤</strong>：启动时只加载仍然存在的文件，已删除的文件会自动跳过</li>
                <li><strong>不自动解析</strong>：启动加载列表时直接复用上次的解析结果，<strong>不会自动重新解析</strong>；没有解析结果的文件会保持未解析状态，需要时右键「解析文件」触发</li>
                <li><strong>手动清空</strong>：点击"清空列表"按钮会同时清空所有记录和设置</li>
                <li><strong>完整保存</strong>：保存文件路径、禁用状态、渲染层、帧范围、摄像机、渲染器、输出路径等所有设置</li>
            </ul>

            <h3>禁用/启用文件</h3>
            <p>在文件列表中右键点击文件，可以选择"禁用"或"启用"：</p>
            <ul>
                <li><strong>禁用</strong>：该文件将被跳过，不参与渲染队列</li>
                <li><strong>启用</strong>：恢复文件的渲染状态，加入渲染队列</li>
                <li><strong>视觉区分</strong>：禁用的文件在列表中显示为灰色</li>
                <li><strong>持久化</strong>：禁用状态会保存到 config/file_list.json，下次启动时自动恢复</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>禁用功能适用于临时跳过某些文件，而不需要从列表中删除。适合分批渲染或选择性渲染的场景。</p>
            </div>

            <h3>手动设置文件状态</h3>
            <p>如果某些文件已经渲染完成但状态未正确更新，可以手动标记文件状态：</p>
            <ul>
                <li><strong>标记为完成</strong> - 将文件状态标记为"完成"，绿色显示</li>
                <li><strong>标记为失败</strong> - 将文件状态标记为"失败"，红色显示</li>
                <li><strong>标记为优先帧完成</strong> - 将文件状态标记为"优先帧完成"，橙色显示。用于手动标记优先帧已渲染完成，可继续渲染剩余帧</li>
                <li><strong>重置状态</strong> - 将文件状态重置为"等待中"，可重新加入渲染队列</li>
            </ul>
            <p>手动设置的状态会持久化保存，下次启动软件时自动恢复。</p>

            <h3>调整文件顺序</h3>
            <p>可以通过以下方式调整文件在渲染队列中的顺序：</p>
            <ul>
                <li><strong>拖拽排序</strong> - 选中一个或多个文件，拖拽到目标位置。支持多选拖拽，保持相对顺序</li>
                <li><strong>右键菜单</strong> - 右键文件选择"调整顺序"子菜单中的"上移"或"下移"</li>
            </ul>
            <p>文件顺序会持久化保存，下次启动时自动恢复。</p>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>拖拽时不能将文件拖入子节点（渲染层），只能在顶级文件节点之间移动。</p>
            </div>

            <h3>暂停/继续/停止功能</h3>
            <p>底部控制栏提供三个渲染控制按钮，功能各不相同：</p>

            <h4>暂停按钮（切换按钮）</h4>
            <ul>
                <li><strong>渲染中</strong>：显示"暂停"，点击后暂停所有正在渲染的任务，任务状态变为"已停止"</li>
                <li><strong>暂停后</strong>：按钮变为"继续"，点击后从暂停的任务位置重新开始渲染</li>
            </ul>

            <h4>停止按钮</h4>
            <ul>
                <li>点击后弹出确认对话框，确认后停止所有渲染任务</li>
                <li>所有未完成的任务状态重置为"等待中"，已完成的任务保持"完成"状态</li>
                <li>队列被清空，需要重新添加文件或点击"开始渲染"重新开始</li>
            </ul>

            <h4>右键暂停（单文件）</h4>
            <ul>
                <li>在文件列表中右键选中正在渲染的任务，选择"暂停任务"可暂停该任务</li>
                <li>与全局暂停不同，右键暂停后会自动继续渲染队列中的下一个任务</li>
                <li>被暂停的任务状态变为"已停止"，不会被重新渲染</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>暂停会终止当前 Maya 渲染进程。继续时会重新启动 Maya 渲染进程，从暂停的任务重新开始渲染（非恢复进度）。</p>
                <p>全局暂停和右键暂停的行为不同：全局暂停后需要手动点"继续"，右键暂停后自动继续下一个任务。</p>
            </div>

            <h3>超时设置</h3>
            <p>在顶部工具栏设置单任务超时时间（分钟）。如果单个渲染任务超过设定时间，软件会自动终止该任务。</p>

            <div class="warning-box">
                <div class="warning-title">注意</div>
                <p>超时时间是从任务开始渲染后计算。启用"实时捕获渲染日志"时，超时计时会在检测到新帧输出时重置，实现更精确的超时控制。</p>
            </div>

            <h3>跳过已存在的帧（断点续渲）</h3>
            <p>勾选"跳过已存在的帧"选项后，渲染时会自动跳过输出目录中已存在的帧文件，只渲染缺失的帧。</p>
            <ul>
                <li>适用于中断后恢复渲染的场景</li>
                <li>避免重复渲染已完成的帧，节省时间</li>
                <li>默认模式使用 <code>-skipExistingFrames 1</code> 参数，兼容模式使用 <code>-preRender</code> 参数配合对应渲染器节点属性</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>详细的断点续渲功能说明、各渲染器配置和使用示例，请参阅 <a href="#resume-render">断点续渲</a> 独立章节。</p>
            </div>
        </section>

        <!-- 渲染器支持 -->
        <section id="renderers">
            <h2>渲染器支持</h2>

            <h3>渲染器设置</h3>
            <p>在渲染设置面板中，可以通过下拉框选择全局渲染器：</p>
            <ul>
                <li><strong>file_parser</strong>（默认）：不指定渲染器，使用 Maya 文件自带的渲染器设置</li>
                <li><strong>其他渲染器</strong>：选择后会在渲染命令中添加 <code>-r 渲染器名称</code> 参数，覆盖文件自带设置</li>
            </ul>

            <h4>同步到文件</h4>
            <p>渲染器下拉框右侧有一个"同步到文件"复选框：</p>
            <ul>
                <li><strong>未勾选</strong>（默认）：切换渲染器只影响全局设置，不会修改文件列表中各文件的渲染器列显示</li>
                <li><strong>勾选后</strong>：切换渲染器时，会同步更新所有文件的渲染器列显示，方便直观查看当前使用的渲染器</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>"同步到文件"只是更新文件列表的显示列，不影响实际渲染命令。实际渲染时仍以全局渲染器设置或文件单独设置的渲染器为准。</p>
                <p>如果某个文件单独设置了渲染器（通过右键菜单），则该文件的渲染器优先级高于全局设置。</p>
            </div>

            <h3>添加渲染层</h3>
            <p>点击操作按钮行的"添加层"按钮，可以为选中的文件添加渲染层：</p>
            <ul>
                <li>选中一个或多个文件后点击"添加层"按钮</li>
                <li>弹出"添加渲染层"对话框，包含两个选项卡：</li>
            </ul>

            <h4>选项卡 1：从文件解析</h4>
            <ul>
                <li>选择解析方式："传统渲染层"或"Render Setup"</li>
                <li>点击"从文件解析"按钮，弹出预览对话框</li>
                <li>在预览对话框中勾选需要的渲染层，可修改帧范围</li>
                <li>确认后，新层会合并到现有层列表中（去重），已存在的层会更新帧数据</li>
            </ul>
            <p>选择"Render Setup"时会强制按 Render Setup 解析；选择"传统渲染层"时软件会自动判断场景用的是哪套系统（场景内存在 <code>renderSetup</code> 节点即按 Render Setup 处理），因此不必担心选错而读不到层。</p>

            <h4>选项卡 2：手动添加</h4>
            <ul>
                <li>输入层名称、起始帧和结束帧</li>
                <li>点击"添加到列表"将层加入待添加列表</li>
                <li>可添加多个层，列表中支持删除操作</li>
                <li>点击"确认添加"将列表中的所有层添加到选中的文件</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>添加层功能只添加新的渲染层，不会修改其他已有层的帧设置。</p>
                <p>如果添加的层名称已存在，则会更新该层的帧数据。</p>
                <p>"Render Setup"是 Maya 2017 起引入的渲染层系统，Maya 2025 起为默认。</p>
            </div>

            <h3>单文件设置渲染器</h3>
            <p>在文件列表中，可以通过以下方式单独设置文件的渲染器：</p>
            <ul>
                <li><strong>双击渲染器列</strong>：直接弹出渲染器选择对话框，修改该文件的渲染器</li>
                <li><strong>右键菜单</strong>：选中文件后右键，选择"文件设置 → 设置渲染器"</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>文件单独设置的渲染器优先级高于全局渲染器设置。如果文件单独设置了渲染器，即使全局切换了渲染器，该文件仍使用单独设置的渲染器。</p>
                <p>清除文件单独设置的渲染器后，该文件将使用全局渲染器设置。</p>
            </div>

            <h3>支持的渲染器</h3>
            <p>软件支持以下渲染器，渲染命令格式为：</p>

            <div class="code-block">
                <pre><span class="comment"># 未手动设置渲染器时（使用文件自带渲染器）</span>
Render.exe -rd <span class="string">"输出路径"</span> <span class="string">"文件路径"</span>

<span class="comment"># 手动设置渲染器后</span>
Render.exe -r <span class="string">渲染器名称</span> -rd <span class="string">"输出路径"</span> <span class="string">"文件路径"</span></pre>
            </div>

            <table>
                <thead>
                    <tr>
                        <th>渲染器</th>
                        <th>命令参数</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>Arnold</td>
                        <td><code>-r arnold</code></td>
                        <td>Autodesk 官方渲染器</td>
                    </tr>
                    <tr>
                        <td>Redshift</td>
                        <td><code>-r redshift</code></td>
                        <td>Maxon GPU 渲染器</td>
                    </tr>
                    <tr>
                        <td>V-Ray</td>
                        <td><code>-r vray</code></td>
                        <td>Chaos Group 渲染器</td>
                    </tr>
                    <tr>
                        <td>RenderMan</td>
                        <td><code>-r renderman</code></td>
                        <td>Pixar 渲染器</td>
                    </tr>
                    <tr>
                        <td>Octane</td>
                        <td><code>-r octane</code></td>
                        <td>OTOY GPU 渲染器</td>
                    </tr>
                    <tr>
                        <td>Maya Software</td>
                        <td><code>-r sw</code></td>
                        <td>Maya 软件渲染器</td>
                    </tr>
                    <tr>
                        <td>Pencil+ 4 Line</td>
                        <td><code>-r pencil4line</code></td>
                        <td>PSOFT Pencil+ 4 线条渲染器（需安装 Pencil+ 4 for Maya）</td>
                    </tr>
                    <tr>
                        <td>Maya Hardware</td>
                        <td><code>-r hw</code></td>
                        <td>Maya 硬件渲染器</td>
                    </tr>
                    <tr>
                        <td>Maya Hardware 2.0</td>
                        <td><code>-r hw2</code></td>
                        <td>Maya 硬件渲染器 2.0</td>
                    </tr>
                    <tr>
                        <td>Mental Ray</td>
                        <td><code>-r mr</code></td>
                        <td>旧版渲染器（已弃用）</td>
                    </tr>
                    <tr>
                        <td>IRay</td>
                        <td><code>-r iray</code></td>
                        <td>NVIDIA GPU 渲染器</td>
                    </tr>
                    <tr>
                        <td>FinalRender</td>
                        <td><code>-r fr</code></td>
                        <td>FinalRender 渲染器</td>
                    </tr>
                    <tr>
                        <td>不设置渲染器</td>
                        <td>（不添加 -r 参数）</td>
                        <td>使用 Maya 文件自带的渲染器设置</td>
                    </tr>
                </tbody>
            </table>
        </section>

        <!-- 预设系统 -->
        <section id="presets">
            <h2>预设系统</h2>
            <p>预设系统分为两个独立的配置体系：</p>
            <ul>
                <li><strong>全局环境变量</strong> - 工具栏"环境变量"按钮配置，<strong>始终生效</strong>，适用于所有渲染任务</li>
                <li><strong>项目预设</strong> - "项目预设管理"按钮配置，包含 Maya 版本、渲染器、输出路径、环境变量、插件等，适合管理多个项目配置</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>全局环境变量和项目预设可以同时使用。全局环境变量始终加载，项目预设中的环境变量仅在该预设被应用时加载。两者合并后传递给渲染进程。</p>
            </div>

            <h3>创建预设</h3>
            <p>有两种方式创建预设：</p>

            <h4>方式一：手动创建（推荐）</h4>
            <ol class="step-list">
                <li>点击工具栏的"项目预设管理"按钮打开预设管理对话框。</li>
                <li>点击"创建预设"按钮，弹出预设编辑对话框。</li>
                <li>在对话框中配置：
                    <ul>
                        <li><strong>预设名称</strong> - 输入预设名称</li>
                        <li><strong>Maya 版本</strong> - 从下拉列表选择</li>
                        <li><strong>渲染器</strong> - 从下拉列表选择</li>
                        <li><strong>输出路径模板</strong> - 输入模板（可选），支持占位符</li>
                        <li><strong>项目路径(-proj)</strong> - 设置Maya项目路径，让渲染器使用该项目路径下的资源（贴图、缓存、引用文件等）。如 D:/projects/shot01</li>
                        <li><strong>环境变量</strong> - 每行一个，格式：名称=值；也可以填「MtoA 根目录 / Redshift 根目录」后点「填充变量」，自动生成对应渲染器的整套路径变量</li>
                    </ul>
                </li>
                <li>点击"OK"按钮保存预设。</li>
            </ol>

            <h4>方式二：从当前设置保存</h4>
            <ol class="step-list">
                <li>在主界面配置好所需的 Maya 版本、渲染器、输出路径、环境变量、插件等。</li>
                <li>打开预设管理对话框，在"预设名称"输入框中输入名称。</li>
                <li>点击"保存当前设置为预设"按钮，当前配置将被保存为预设。</li>
            </ol>

            <h3>编辑预设</h3>
            <p>可以编辑已有的预设配置：</p>
            <ol class="step-list">
                <li>打开预设管理对话框。</li>
                <li>在预设列表中选中要编辑的预设。</li>
                <li>点击"编辑预设"按钮，弹出预设编辑对话框。</li>
                <li>修改预设配置（预设名称、Maya 版本、渲染器、输出路径模板、项目路径、环境变量等）。</li>
                <li>点击"OK"按钮保存修改。</li>
            </ol>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>编辑预设时可以修改预设名称，系统会自动处理重命名。</p>
                <p>手动创建预设方式适合快速创建新预设，无需在主界面预先配置。</p>
            </div>

            <h3>默认预设</h3>
            <p>可以设置一个默认预设，新添加的文件会自动应用该预设（如果文件没有单独设置的话）：</p>
            <ol class="step-list">
                <li>点击工具栏的"默认预设"按钮打开默认预设设置对话框。</li>
                <li>在"默认预设"下拉框中选择要设为默认的预设，或选择"-- 不设置默认预设 --"来禁用。</li>
                <li>点击"保存"按钮保存设置。</li>
            </ol>
            <p>也可以在"项目预设管理"对话框中设置默认预设。</p>
            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>默认预设只应用于没有任何单独设置的文件。如果文件已有渲染层、摄像机、渲染器等设置，不会被默认预设覆盖。</p>
                <p>如果文件被"清除所有设置"过，会标记为"无预设"状态，即使有默认预设也不会自动应用。</p>
            </div>

            <h3>从文件创建预设</h3>
            <p>可以基于已配置好的文件快速创建预设：</p>
            <ol class="step-list">
                <li>打开预设管理对话框，切换到"文件预设"标签页。</li>
                <li>在列表中选择一个已配置好的文件作为模板。</li>
                <li>切换回"预设管理"标签页，输入预设名称。</li>
                <li>点击"从选中文件创建预设"按钮，将提取该文件的渲染层、相机、输出路径等配置创建预设。</li>
            </ol>

            <h3>预设详情查看</h3>
            <p>在"预设管理"标签页中，点击左侧预设列表中的预设名称，右侧会显示该预设的详细信息，包括：</p>
            <ul>
                <li>全局设置（Maya版本、渲染器、输出路径、项目路径、超时时间等）</li>
                <li>环境变量列表</li>
                <li>插件列表</li>
                <li>渲染层设置</li>
                <li>相机设置</li>
            </ul>

            <h3>预设导入/导出</h3>
            <p>预设支持导入导出为 JSON 文件，方便在不同设备间共享：</p>
            <ul>
                <li><strong>导出</strong> - 选中预设后点击"导出选中预设"，保存为 JSON 文件。</li>
                <li><strong>导入</strong> - 点击"导入预设"，选择之前导出的 JSON 文件。如果预设名称已存在，会询问是否覆盖。</li>
            </ul>

            <h3>删除预设</h3>
            <p>选中预设后点击"删除预设"按钮，确认后即可删除。删除预设不会影响已应用该预设的文件。</p>

            <h3>应用预设到文件</h3>
            <p>有两种方式应用预设：</p>

            <h4>方式一：主界面快速应用</h4>
            <ol class="step-list">
                <li>在文件列表中选择一个或多个文件。</li>
                <li>从顶部「项目预设」下拉框选择要应用的预设。</li>
                <li>点击「应用到选中文件」按钮（或「应用到全部」应用到所有文件）。</li>
            </ol>

            <h4>方式二：右键菜单</h4>
            <ol class="step-list">
                <li>在文件列表中右键点击目标文件。</li>
                <li>选择"设置预设"子菜单。</li>
                <li>从列表中选择要应用的预设（当前应用的预设会打勾标记）。</li>
                <li>选择"无预设"可清除文件的预设。</li>
            </ol>

            <h3>应用预设到全局设置</h3>
            <p>在预设管理对话框的"预设管理"标签页中，可以快速将预设应用到当前全局设置：</p>
            <ol class="step-list">
                <li>打开预设管理对话框，切换到"预设管理"标签页。</li>
                <li>在预设列表中选择一个预设。</li>
                <li>点击"应用选中预设"按钮。</li>
                <li>当前界面的 Maya 版本、渲染器、输出路径、超时时间、跳过已存在帧、环境变量、插件等设置将立即更新为预设中的值。</li>
            </ol>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>"应用选中预设"功能适合在不同项目间快速切换全局配置，无需手动逐项修改。</p>
            </div>

            <h3>预设优先级</h3>
            <p>预设采用分层优先级设计，确保用户灵活性同时简化操作：</p>

            <h4>渲染器/摄像机/输出路径/跳帧优先级</h4>
            <table class="priority-table">
                <thead>
                    <tr>
                        <th>配置项</th>
                        <th>优先级</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>文件单独设置</td>
                        <td class="priority-high">最高</td>
                        <td>用户手动设置的渲染器、摄像机、输出路径等，优先使用</td>
                    </tr>
                    <tr>
                        <td>文件预设</td>
                        <td class="priority-medium">中等</td>
                        <td>文件应用了预设，使用预设中的配置（仅当无单独设置时）</td>
                    </tr>
                    <tr>
                        <td>全局设置</td>
                        <td class="priority-low">最低</td>
                        <td>使用主界面的全局配置（仅当无预设和单独设置时）</td>
                    </tr>
                </tbody>
            </table>

            <h4>超时设置优先级</h4>
            <table class="priority-table">
                <thead>
                    <tr>
                        <th>配置项</th>
                        <th>优先级</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>项目预设超时</td>
                        <td class="priority-high">最高</td>
                        <td>使用预设中配置的超时时间</td>
                    </tr>
                    <tr>
                        <td>全局超时</td>
                        <td class="priority-low">最低</td>
                        <td>使用主界面的全局超时设置</td>
                    </tr>
                </tbody>
            </table>

            <h4>环境变量/插件优先级</h4>
            <table class="priority-table">
                <thead>
                    <tr>
                        <th>配置项</th>
                        <th>优先级</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>全局环境变量</td>
                        <td class="priority-high">最高</td>
                        <td>工具栏"环境变量"配置，始终生效</td>
                    </tr>
                    <tr>
                        <td>项目预设环境变量</td>
                        <td class="priority-medium">中等</td>
                        <td>应用项目预设后，该预设的环境变量也生效</td>
                    </tr>
                </tbody>
            </table>
            <div class="tip-box">
                <div class="tip-title">环境变量合并说明</div>
                <p>全局环境变量和项目预设环境变量是<strong>合并关系</strong>，不是替换关系。如果变量名相同，项目预设中的值会覆盖全局值。</p>
                <p>示例：全局设置了 <code>VARIABLE_A=1</code>，预设中设置了 <code>VARIABLE_A=2</code>，则最终生效的是 <code>VARIABLE_A=2</code>。</p>
            </div>

            <h3>预设包含的配置项</h3>
            <table>
                <thead>
                    <tr>
                        <th>配置项</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>Maya 版本</td>
                        <td>预设使用的 Maya 版本</td>
                    </tr>
                    <tr>
                        <td>渲染器</td>
                        <td>预设使用的渲染器</td>
                    </tr>
                    <tr>
                        <td>输出路径</td>
                        <td>预设的输出目录</td>
                    </tr>
                    <tr>
                        <td>超时时间</td>
                        <td>预设的单任务超时设置</td>
                    </tr>
                    <tr>
                        <td>环境变量</td>
                        <td>预设的环境变量配置（整份使用；填了就不再使用全局环境变量）</td>
                    </tr>
                    <tr>
                        <td>插件/模块</td>
                        <td>预设要加载的插件和模块</td>
                    </tr>
                    <tr>
                        <td>跳过已存在帧</td>
                        <td>是否启用断点续渲功能</td>
                    </tr>
                    <tr>
                        <td>跳帧渲染器</td>
                        <td>用于判断已存在帧的渲染器类型（Arnold/V-Ray/Redshift/Octane等），勾选"跳过已存在帧"后可选择</td>
                    </tr>
                </tbody>
            </table>

            <h3>预设不包含的配置项</h3>
            <p>以下设置不会保存到项目预设中，保持为全局独立设置：</p>
            <ul>
                <li><strong>关机电脑</strong> - 超时后自动关机的设置，属于全局行为，不随项目变化。</li>
                <li><strong>记录日志文件</strong> - 是否写入 render.log 文件，属于全局偏好设置。</li>
                <li><strong>实时捕获渲染日志</strong> - 是否实时显示渲染输出，属于全局偏好设置。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>应用预设后，文件名会显示为 <code>文件名.ma [预设名]</code> 格式，方便识别。右键选择"清除所有设置"可清除预设，恢复到无预设状态。</p>
            </div>
        </section>

        <!-- 环境变量 -->
        <section id="envvars">
            <h2>环境变量配置</h2>
            <p>环境变量在渲染时会传递给 Maya 进程，常用于配置渲染器路径、许可证服务器等。系统支持两套环境变量配置：</p>

            <h3>全局环境变量 vs 项目预设环境变量</h3>
            <table>
                <thead>
                    <tr>
                        <th>类型</th>
                        <th>配置位置</th>
                        <th>生效方式</th>
                        <th>优先级</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><strong>全局环境变量</strong></td>
                        <td>工具栏"环境变量配置"对话框</td>
                        <td>全局默认</td>
                        <td>最低（有预设/文件自定义时整份不用）</td>
                    </tr>
                    <tr>
                        <td><strong>项目预设环境变量</strong></td>
                        <td>项目预设中配置（编辑预设 → 环境变量）</td>
                        <td>仅当文件应用该预设时生效</td>
                        <td>高于全局</td>
                    </tr>
                    <tr>
                        <td><strong>文件自定义环境变量</strong></td>
                        <td>右键文件 → 设置环境变量</td>
                        <td>仅对该文件生效</td>
                        <td>最高</td>
                    </tr>
                </tbody>
            </table>

            <div class="warning-box">
                <div class="warning-title">优先级：三选一，不是合并</div>
                <p>渲染时只会使用其中<strong>一份</strong>：文件自定义 → 项目预设 → 全局，取第一个非空的。</p>
                <p>也就是说，只要文件套用的预设里填了环境变量（哪怕只有一条），"环境变量配置"里的全局变量就<strong>完全不会</strong>传给 Maya；反过来，没套预设（或预设里没填环境变量）的文件才会用全局那份。</p>
                <p>公共变量（许可证、插件路径、<code>MAYA_ENABLE_LEGACY_RENDER_LAYERS</code> 等）建议统一放进预设，或让文件都使用"当前设置"、不套带环境变量的预设，避免一半在全局一半在预设导致丢失。</p>
            </div>

            <h3>添加全局环境变量</h3>
            <p>点击工具栏的"环境变量配置"按钮打开配置对话框：</p>
            <ul>
                <li><strong>表格编辑</strong> - 直接在表格中添加变量名和变量值。</li>
                <li><strong>粘贴导入</strong> - 在粘贴区域输入 <code>KEY = VALUE</code> 格式，点击"从粘贴内容导入"。</li>
                <li><strong>批处理格式</strong> - 支持粘贴 <code>set "KEY=VALUE"</code> 格式，勾选"保留 set 前缀"和"使用 set 格式"选项。</li>
                <li><strong>从项目预设提取</strong> - 在"从项目预设提取"下拉列表中选择一个项目预设，点击"提取环境变量"按钮，可将该项目预设中保存的环境变量追加到当前列表中。</li>
            </ul>

            <h3>旧层系统开关（MAYA_ENABLE_LEGACY_RENDER_LAYERS）</h3>
            <p>Maya 有两套互斥的渲染层系统：传统渲染层（旧层）和 Render Setup（新层）。批量渲染进程只能用其中一种启动，具体走哪套由 <code>MAYA_ENABLE_LEGACY_RENDER_LAYERS</code> 这个环境变量控制，等价于设置方式：</p>
            <div class="code-block">
                <pre>MAYA_ENABLE_LEGACY_RENDER_LAYERS = 1</pre>
            </div>
            <p>在"环境变量配置"对话框的表格下方，提供了「启用传统渲染层（旧层）」勾选框：</p>
            <ul>
                <li><strong>勾选</strong> - 自动向表格添加 <code>MAYA_ENABLE_LEGACY_RENDER_LAYERS = 1</code>，已有的重复行会合并、值统一为 <code>1</code>。</li>
                <li><strong>取消勾选</strong> - 删除该变量，恢复新层系统（Render Setup）。</li>
            </ul>

            <div class="warning-box">
                <div class="warning-title">这个变量是「存在即生效」</div>
                <p>Maya 只判断变量有没有定义，<strong>不看值</strong>：写 <code>=1</code> 和写 <code>=0</code> 都会进入传统渲染层模式。要回到 Render Setup，必须<strong>删除变量</strong>，把它设成 0 是无效的。工具在勾选状态下会自动把值规范为 <code>1</code>，避免误解。</p>
            </div>

            <p><strong>什么时候需要它</strong>：老场景（传统渲染层）在 Render Setup 模式下渲染时，会出现以下报错之一：</p>
            <div class="code-block">
                <pre>此文件包含传统渲染层，Maya 当前处于"渲染设置"模式。该组合不受支持。
[Redshift] No render layers are marked as renderable. Render aborted.</pre>
            </div>
            <p>此时需要让 Maya 以传统渲染层模式启动，否则旧层会被整体忽略。</p>

            <div class="tip-box">
                <div class="tip-title">工具默认会自动处理</div>
                <p>解析文件时会记录场景用的是哪套层系统；渲染时如果判定为传统渲染层，工具会自动给该任务的 Maya 进程注入 <code>MAYA_ENABLE_LEGACY_RENDER_LAYERS=1</code>（非分布式和分布式渲染都支持），Render Setup 场景不会注入。因此<strong>大多数情况下不需要手动勾选这个开关</strong>。</p>
                <p>手动开关适合作为兜底：例如未解析的 .mb 文件无法判断层系统，或需要强制整批任务走传统渲染层时。</p>
            </div>

            <p><strong>确认当前层系统</strong>：在正常启动的 Maya 中执行 <code>optionVar -q "renderSetupEnable";</code>，返回 <code>1</code> 表示 Render Setup，<code>0</code> 表示传统渲染层。<strong>不要用 mayapy 独立模式验证</strong>——该模式下这个 optionVar 根本不存在，查询会默认返回 0，容易误判。</p>

            <div class="warning-box">
                <div class="warning-title">机器级设置会盖过工具</div>
                <p>如果渲染机的 <code>Maya.env</code> 或系统环境变量里全局写了 <code>MAYA_ENABLE_LEGACY_RENDER_LAYERS</code>，那么所有场景（包括 Render Setup 场景）都会被强制走传统层，工具无法按任务"抵消"这个设置。遇到这种情况需要删除该机器上的配置，把层系统交给工具按场景自动判断。</p>
            </div>

            <h3>常用环境变量</h3>
            <table>
                <thead>
                    <tr>
                        <th>变量名</th>
                        <th>用途</th>
                        <th>示例值</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><code>REDSHIFT_COREDATAPATH</code></td>
                        <td>Redshift 核心数据路径</td>
                        <td><code>A:\\Redshift\\Redshift_3.5.24</code></td>
                    </tr>
                    <tr>
                        <td><code>REDSHIFT_PLUG_IN_PATH</code></td>
                        <td>Redshift 插件路径</td>
                        <td><code>%REDSHIFT_COREDATAPATH%\\Plugins\\Maya\\2020\\nt-x86-64</code></td>
                    </tr>
                    <tr>
                        <td><code>MAYA_RENDER_DESC_PATH</code></td>
                        <td>Maya 渲染描述路径</td>
                        <td><code>%REDSHIFT_COREDATAPATH%\\Plugins\\Maya\\Common\\rendererDesc</code></td>
                    </tr>
                    <tr>
                        <td><code>OCIO</code></td>
                        <td>OpenColorIO 配置文件路径</td>
                        <td><code>M:\\Pipeline\\OCIO\\config.ocio</code></td>
                    </tr>
                    <tr>
                        <td><code>ARNOLD_PLUGIN_PATH</code></td>
                        <td>Arnold 插件路径</td>
                        <td><code>A:\\Arnold\\plugins</code></td>
                    </tr>
                    <tr>
                        <td><code>MAYA_ENABLE_LEGACY_RENDER_LAYERS</code></td>
                        <td>让 Maya 以传统渲染层（旧层）模式启动；存在即生效，写 0 也生效，删除才回到 Render Setup</td>
                        <td><code>1</code></td>
                    </tr>
                </tbody>
            </table>

            <h3>变量引用</h3>
            <p>环境变量支持变量引用，使用 <code>%变量名%</code> 格式：</p>
            <div class="code-block">
                <pre>REDSHIFT_COREDATAPATH = A:\\Redshift\\Redshift_3.5.24
REDSHIFT_PLUG_IN_PATH = %REDSHIFT_COREDATAPATH%\\Plugins\\Maya\\2020\\nt-x86-64</pre>
            </div>

            <h3>嵌套层数设置</h3>
            <p>环境变量支持多层嵌套引用，例如：</p>
            <div class="code-block">
                <pre>REDSHIFT_COREDATAPATH = A:\\Redshift\\Redshift_3.5.24
REDSHIFT_PLUG_IN_PATH = %REDSHIFT_COREDATAPATH%\\Plugins\\Maya\\2020\\nt-x86-64
MAYA_PLUG_IN_PATH = %REDSHIFT_PLUG_IN_PATH%
CUSTOM_PATH = %MAYA_PLUG_IN_PATH%\\extensions</pre>
            </div>
            <p>在环境变量对话框中，可以设置变量展开的最大嵌套层数：</p>
            <ul>
                <li><strong>默认值</strong> - 10 层，适用于大多数场景。</li>
                <li><strong>自定义</strong> - 根据实际需求调整，范围 1-50。</li>
                <li><strong>保存位置</strong> - 嵌套层数设置会保存到 <code>config/config.json</code>，下次启动时自动加载。</li>
            </ul>

            <div class="warning-box">
                <div class="warning-title">注意</div>
                <p>嵌套层数过多可能导致展开性能下降。如果不需要多层嵌套，建议保持默认值或设置为较小的数值。</p>
                <p>如果嵌套层数超过设置的最大值，超出部分的变量引用将不会被展开，保留原始的 <code>%变量名%</code> 格式。</p>
            </div>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>变量引用会按顺序展开，确保被引用的变量在引用它的变量之前定义。</p>
            </div>
        </section>

        <!-- 插件加载 -->
        <section id="plugins">
            <h2>插件/模块加载</h2>
            <p>支持加载 Maya 插件（.mll）和模块文件（.mod），在渲染时自动加载。</p>

            <h3>添加插件/模块</h3>
            <p>点击工具栏的"插件"按钮打开配置对话框：</p>
            <ul>
                <li><strong>手动添加</strong> - 输入插件/模块的完整路径，点击"添加"。</li>
                <li><strong>文件选择</strong> - 点击"导入"按钮，选择 .mll 或 .mod 文件。</li>
                <li><strong>批量导入</strong> - 可一次选择多个文件。</li>
            </ul>

            <h3>.mll 插件</h3>
            <p>.mll 是 Maya 的动态链接库插件文件。加载方式：</p>
            <ul>
                <li>将插件目录添加到 <code>MAYA_PLUG_IN_PATH</code> 环境变量。</li>
                <li>渲染时 Maya 会自动加载该路径下的插件。</li>
            </ul>

            <h3>.mod 模块文件</h3>
            <p>.mod 是 Maya 的模块描述文件，包含插件路径、脚本路径等信息。加载方式：</p>
            <ul>
                <li>将 .mod 文件所在目录添加到 <code>MAYA_MODULE_PATH</code> 环境变量。</li>
                <li>Maya 启动时会自动读取模块文件并加载相关配置。</li>
            </ul>

            <div class="code-block">
                <pre><span class="comment"># .mod 文件示例</span>
+ JYXTools 1.0 A:\\Plugins\\JYXTools
PATH +:= bin
MAYA_PLUG_IN_PATH +:= plug-ins
MAYA_SCRIPT_PATH +:= scripts</pre>
            </div>

            <h3>插件预设</h3>
            <p>支持保存和加载插件预设，方便在不同项目间快速切换插件配置：</p>
            <ul>
                <li><strong>保存预设</strong> - 在插件对话框中配置好插件列表后，点击"保存为预设"按钮，输入预设名称即可保存。</li>
                <li><strong>加载预设</strong> - 从预设下拉框选择预设，点击"加载预设"即可快速切换插件列表。</li>
                <li><strong>删除预设</strong> - 选择预设后点击"删除预设"可删除不需要的预设。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>插件预设独立于项目预设，仅保存插件/模块列表。项目预设中也包含插件配置，两者可以同时使用。</p>
                <p>模块文件（.mod）是 Maya 推荐的插件分发方式，比直接加载 .mll 更规范，支持自动配置多个环境变量。</p>
            </div>
        </section>

        <!-- 脚本生成 -->
        <section id="scripts">
            <h2>脚本生成</h2>
            <p>点击"生成脚本"按钮，软件会根据当前配置生成批处理脚本（.bat），可用于离线渲染或服务器渲染。</p>

            <h3>脚本包含的内容</h3>
            <ul>
                <li><strong>预设设置</strong> — 每个文件按其应用的预设写入 Maya 版本、渲染器、输出路径/模板、项目路径（<code>-proj</code>）和环境变量；预设里同时有 Arnold 和 Redshift 两套变量时会一起写入，<code>REDSHIFT_*</code> 会排在前面，并自动推导 <code>PATH</code> / <code>MAYA_PLUG_IN_PATH</code> 等基础变量。脚本里的 <code>PATH</code> 按变量表原样写入，<strong>不会自动追加 %PATH%</strong>（Maya 用自己的 PATH 就能启动；要保留系统 PATH 就把值写成 <code>...;%PATH%</code>）</li>
                <li><strong>摄像机（镜头）</strong> — 摄像机是每个文件单独设置的，脚本会按文件的摄像机写入 <code>-cam</code>；预设本身不保存摄像机</li>
            </ul>

            <h3>完整渲染命令示例</h3>
            <p>以下是 Maya Render.exe 的完整命令参数说明和示例：</p>

            <h4>命令格式</h4>
            <div class="code-block">
                <pre><span class="comment"># 默认模式（不跳过已存在帧）</span>
Render.exe -r <span class="string">&lt;渲染器&gt;</span> -rd <span class="string">"&lt;输出路径&gt;"</span> -rl <span class="string">"&lt;渲染层&gt;"</span> -s <span class="string">&lt;起始帧&gt;</span> -e <span class="string">&lt;结束帧&gt;</span> -b <span class="string">&lt;步长&gt;</span> [-cam <span class="string">&lt;摄像机&gt;</span>] <span class="string">"&lt;场景文件&gt;"</span>

<span class="comment"># 跳过已存在帧（默认模式）</span>
Render.exe -r <span class="string">&lt;渲染器&gt;</span> -rd <span class="string">"&lt;输出路径&gt;"</span> -rl <span class="string">"&lt;渲染层&gt;"</span> -s <span class="string">&lt;起始帧&gt;</span> -e <span class="string">&lt;结束帧&gt;</span> -b <span class="string">&lt;步长&gt;</span> -skipExistingFrames 1 [-cam <span class="string">&lt;摄像机&gt;</span>] <span class="string">"&lt;场景文件&gt;"</span>

<span class="comment"># 跳过已存在帧（兼容模式）</span>
Render.exe -r <span class="string">&lt;渲染器&gt;</span> -rd <span class="string">"&lt;输出路径&gt;"</span> -rl <span class="string">"&lt;渲染层&gt;"</span> -s <span class="string">&lt;起始帧&gt;</span> -e <span class="string">&lt;结束帧&gt;</span> -b <span class="string">&lt;步长&gt;</span> -preRender <span class="string">"&lt;MEL命令&gt;"</span> [-cam <span class="string">&lt;摄像机&gt;</span>] <span class="string">"&lt;场景文件&gt;"</span></pre>
            </div>

            <h4>Arnold 渲染命令示例</h4>
            <div class="code-block">
                <pre><span class="comment"># Arnold 默认模式（不跳过已存在帧）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Arnold 单层渲染 1-100帧</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Arnold 间断帧渲染（仅渲染指定帧）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -seq <span class="string">"1 5 10 15 20"</span> <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Arnold 多层合并渲染</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty,shadow,reflection"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Arnold 指定摄像机渲染</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot01"</span> -cam <span class="string">"persp"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Arnold 断点续渲（跳过已存在帧，默认模式）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -skipExistingFrames 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Arnold 断点续渲（兼容模式 MEL 命令）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -preRender <span class="string">"setAttr defaultRenderGlobals.skipExistingFrames 1"</span> <span class="string">"D:/projects/shot01.ma"</span></pre>
            </div>

            <h4>Redshift 渲染命令示例</h4>
            <div class="code-block">
                <pre><span class="comment"># Redshift 默认模式（不跳过已存在帧）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Redshift 单层渲染 1-100帧</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Redshift 多层渲染</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"shadow"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Redshift 断点续渲（跳过已存在帧，默认模式）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -skipExistingFrames 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Redshift 断点续渲（兼容模式 MEL 命令）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -preRender <span class="string">"setAttr redshiftOptions.skipExistingFrames 1"</span> <span class="string">"D:/projects/shot01.ma"</span></pre>
            </div>

            <h4>V-Ray 渲染命令示例</h4>
            <div class="code-block">
                <pre><span class="comment"># V-Ray 默认模式（不跳过已存在帧）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r vray -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># V-Ray 单层渲染 1-100帧</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r vray -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># V-Ray 断点续渲（跳过已存在帧，默认模式）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r vray -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -skipExistingFrames 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># V-Ray 断点续渲（兼容模式 MEL 命令）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r vray -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -preRender <span class="string">"setAttr vraySettings.skipExistingFrames 1"</span> <span class="string">"D:/projects/shot01.ma"</span></pre>
            </div>

            <h4>Maya Software 渲染命令示例</h4>
            <div class="code-block">
                <pre><span class="comment"># Maya Software 默认模式（不跳过已存在帧）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r sw -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Maya Software 渲染</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r sw -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Maya Software 断点续渲（跳过已存在帧，默认模式）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r sw -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -skipExistingFrames 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># Maya Software 断点续渲（兼容模式 MEL 命令）</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r sw -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty"</span> -s 1 -e 100 -b 1 -preRender <span class="string">"setAttr defaultRenderGlobals.skipExistingFrames 1"</span> <span class="string">"D:/projects/shot01.ma"</span></pre>
            </div>

            <h4>使用文件自带渲染器</h4>
            <div class="code-block">
                <pre><span class="comment"># 不指定 -r 参数，使用 Maya 文件中设置的渲染器</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -rd <span class="string">"D:/render_output/shot01"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>

<span class="comment"># 指定摄像机</span>
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -rd <span class="string">"D:/render_output/shot01"</span> -cam <span class="string">"persp"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span></pre>
            </div>

            <h3>脚本内容</h3>
            <p>生成的脚本包含以下部分：</p>
            <div class="code-block">
                <pre><span class="keyword">@echo</span> off
<span class="keyword">setlocal</span> enabledelayedexpansion

<span class="comment">REM === 环境变量设置 ===</span>
<span class="keyword">set</span> <span class="string">"REDSHIFT_COREDATAPATH=C:\\Redshift\\Redshift_3.5.24"</span>
<span class="keyword">set</span> <span class="string">"REDSHIFT_PLUG_IN_PATH=%REDSHIFT_COREDATAPATH%\\Plugins\\Maya\\2020\\nt-x86-64"</span>

<span class="comment">REM === 渲染命令 ===</span>
<span class="keyword">echo</span> [渲染] test1.ma
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:\\output"</span> <span class="string">"D:/test1.ma"</span>

<span class="keyword">echo</span> [渲染] test2.ma
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -rd <span class="string">"D:\\output"</span> <span class="string">"D:/test2.ma"</span>

<span class="keyword">echo</span> [完成] 所有渲染任务已完成
<span class="keyword">pause</span></pre>
            </div>

            <h3>完整脚本示例</h3>
            <p>以下是一个包含多文件、多渲染层、环境变量的完整脚本示例：</p>
            <div class="code-block">
                <pre><span class="keyword">@echo</span> off
<span class="keyword">chcp</span> 65001 >nul
<span class="keyword">echo</span> ========================================
<span class="keyword">echo</span> Maya 批量渲染脚本
<span class="keyword">echo</span> 生成时间: %date% %time%
<span class="keyword">echo</span> ========================================
<span class="keyword">echo</span>.

<span class="comment">REM === 设置环境变量 ===</span>
<span class="keyword">set</span> <span class="string">"REDSHIFT_COREDATAPATH=C:\\Redshift\\Redshift_3.5.24"</span>
<span class="keyword">set</span> <span class="string">"REDSHIFT_PLUG_IN_PATH=%REDSHIFT_COREDATAPATH%\\Plugins\\Maya\\2020\\nt-x86-64"</span>
<span class="keyword">set</span> <span class="string">"MAYA_RENDER_DESC_PATH=%REDSHIFT_COREDATAPATH%\\Plugins\\Maya\\Common\\rendererDesc"</span>
<span class="keyword">set</span> <span class="string">"OCIO=M:\\Pipeline\\OCIO\\config.ocio"</span>
<span class="keyword">echo</span> 环境变量设置完成
<span class="keyword">echo</span>.

<span class="comment">REM === 开始渲染 ===</span>
<span class="keyword">echo</span>.

<span class="comment">REM --- 渲染文件: shot01.ma ---</span>
<span class="keyword">echo</span> 渲染层: beauty,shadow
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"beauty,shadow"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>
<span class="keyword">if</span> errorlevel 1 (
    <span class="keyword">echo</span> [ERROR] 渲染失败: shot01.ma - beauty,shadow
    <span class="keyword">pause</span>
    <span class="keyword">exit</span> /b 1
)
<span class="keyword">echo</span> 完成: beauty,shadow
<span class="keyword">echo</span>.

<span class="comment">REM --- 渲染文件: shot01.ma - 层: reflection ---</span>
<span class="keyword">echo</span> 渲染层: reflection
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r redshift -rd <span class="string">"D:/render_output/shot01"</span> -rl <span class="string">"reflection"</span> -s 1 -e 100 -b 1 <span class="string">"D:/projects/shot01.ma"</span>
<span class="keyword">if</span> errorlevel 1 (
    <span class="keyword">echo</span> [ERROR] 渲染失败: shot01.ma - reflection
    <span class="keyword">pause</span>
    <span class="keyword">exit</span> /b 1
)
<span class="keyword">echo</span> 完成: reflection
<span class="keyword">echo</span>.

<span class="comment">REM --- 渲染文件: shot02.ma - 层: beauty ---</span>
<span class="keyword">echo</span> 渲染层: beauty
<span class="string">"C:\\Program Files\\Autodesk\\Maya2020\\bin\\Render.exe"</span> -r arnold -rd <span class="string">"D:/render_output/shot02"</span> -rl <span class="string">"beauty"</span> -s 1 -e 50 -b 1 <span class="string">"D:/projects/shot02.ma"</span>
<span class="keyword">if</span> errorlevel 1 (
    <span class="keyword">echo</span> [ERROR] 渲染失败: shot02.ma
    <span class="keyword">pause</span>
    <span class="keyword">exit</span> /b 1
)
<span class="keyword">echo</span>.
<span class="keyword">echo</span> ========================================
<span class="keyword">echo</span> 所有渲染任务完成！
<span class="keyword">echo</span> ========================================
<span class="keyword">echo</span>.
<span class="keyword">pause</span></pre>
            </div>

            <h3>脚本参数说明</h3>
            <table>
                <thead>
                    <tr>
                        <th>参数</th>
                        <th>说明</th>
                        <th>示例</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><code>-r</code></td>
                        <td>指定渲染器</td>
                        <td><code>-r redshift</code>、<code>-r arnold</code>、<code>-r vray</code></td>
                    </tr>
                    <tr>
                        <td><code>-rd</code></td>
                        <td>输出目录</td>
                        <td><code>-rd "D:/render_output"</code></td>
                    </tr>
                    <tr>
                        <td><code>-rl</code></td>
                        <td>渲染层（多个层用逗号分隔）</td>
                        <td><code>-rl "beauty,shadow"</code></td>
                    </tr>
                    <tr>
                        <td><code>-s</code></td>
                        <td>起始帧</td>
                        <td><code>-s 1</code></td>
                    </tr>
                    <tr>
                        <td><code>-e</code></td>
                        <td>结束帧</td>
                        <td><code>-e 100</code></td>
                    </tr>
                    <tr>
                        <td><code>-b</code></td>
                        <td>帧步长（byFrame）</td>
                        <td><code>-b 1</code>（每帧渲染）、<code>-b 2</code>（隔帧渲染）</td>
                    </tr>
                    <tr>
                        <td><code>-skipExistingFrames</code></td>
                        <td>跳过已存在帧（默认模式）</td>
                        <td><code>-skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td><code>-preRender</code></td>
                        <td>渲染前执行的 MEL 命令（兼容模式）</td>
                        <td><code>-preRender "setAttr redshiftOptions.skipExistingFrames 1"</code></td>
                    </tr>
                    <tr>
                        <td><code>-cam</code></td>
                        <td>指定摄像机</td>
                        <td><code>-cam "persp"</code></td>
                    </tr>
                    <tr>
                        <td><code>-im</code></td>
                        <td>输出文件名前缀</td>
                        <td><code>-im "shot01_beauty"</code></td>
                    </tr>
                </tbody>
            </table>

            <h3>脚本特点</h3>
            <ul>
                <li><strong>环境变量</strong> - 包含所有配置的环境变量设置。</li>
                <li><strong>路径统一</strong> - 所有路径使用正斜杠（/）保持一致性。</li>
                <li><strong>条件渲染器</strong> - 手动设置渲染器时添加 <code>-r</code> 参数，否则使用文件自带渲染器。</li>
                <li><strong>渲染层合并</strong> - 帧范围相同的层会合并为一条命令，使用 <code>-rl 层1,层2,...</code> 参数。</li>
                <li><strong>间断帧支持</strong> - Arnold 渲染器支持 <code>-seq</code> 参数渲染间断帧（如 <code>-seq "1 5 10 15 20"</code>）。</li>
                <li><strong>断点续渲</strong> - 勾选"跳过已存在帧"时，使用默认模式 <code>-skipExistingFrames 1</code> 参数跳过已渲染的帧。</li>
                <li><strong>全速渲染</strong> - 优先帧完成后，点击"全速渲染剩余帧"可批量渲染剩余帧。选中部分文件时仅渲染选中任务，未选中时渲染所有优先帧完成的任务。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>生成的脚本可以独立运行，无需打开 Maya Batch_Render 软件。适合在渲染农场或服务器上执行。</p>
                <p>右键文件列表可选择"为选中文件生成脚本"，只为选中的文件生成脚本。</p>
            </div>
        </section>

        <!-- 右键菜单 -->
        <section id="rightclick">
            <h2>右键菜单功能</h2>
            <p>在文件列表中选中一个或多个文件后右键点击，可使用以下功能。根据选中文件数量，菜单内容会有所不同。</p>

            <h3>单文件右键菜单</h3>
            <p>仅选中一个文件时，显示完整的单文件操作菜单。菜单已按功能分类整理：</p>

            <table>
                <thead>
                    <tr>
                        <th>菜单项</th>
                        <th>功能</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><strong>解析文件</strong></td>
                        <td>重新解析该文件，解析完成后<strong>自动展开</strong>它的渲染层列表。解析在后台进行，期间状态列显示"解析中"，界面可正常操作</td>
                    </tr>
                    <tr>
                        <td><strong>设置状态</strong></td>
                        <td>子菜单，包含"标记为完成"、"标记为失败"、"重置状态"。可手动标记文件渲染状态，适用于已渲染完成但状态未更新的情况</td>
                    </tr>
                    <tr>
                        <td><strong>调整顺序</strong></td>
                        <td>子菜单，包含"上移"、"下移"。可调整文件在渲染队列中的顺序</td>
                    </tr>
                    <tr>
                        <td><strong>文件设置</strong></td>
                        <td>子菜单，整合了所有文件级别的设置项：</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置渲染器 / 清除渲染器</td>
                        <td>打开渲染器设置对话框或清除该文件的渲染器设置</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置摄像机 / 清除摄像机</td>
                        <td>打开摄像机设置对话框或清除该文件的摄像机设置</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置输出路径</td>
                        <td>为该文件设置独立的输出目录。设置后文件名会标注 <code>[自定义输出]</code></td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置环境变量</td>
                        <td>打开环境变量设置对话框，可为该文件配置独立的环境变量（覆盖全局和预设设置）。支持添加/删除/清空操作，设置后优先级最高</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置插件</td>
                        <td>打开插件设置对话框，可为该文件配置独立的插件列表（覆盖全局和预设设置）。支持手动添加、从文件导入（.mll/.mod）、删除/清空操作</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置输出路径模板</td>
                        <td>打开输出路径模板设置对话框，可为该文件配置独立的输出路径模板。支持启用/禁用开关，模板变量包括 <code>{dir}</code>（目录名）、<code>{parent}</code>（父目录名）、<code>{name}</code>（文件名不含扩展名）</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置预设</td>
                        <td>子菜单，选择要应用的预设或清除预设</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;跳过已存在的帧</td>
                        <td>子菜单，为该文件单独开启/关闭断点续渲功能。可选择渲染器类型（V-Ray、Arnold、Redshift 等），勾选后跳过已渲染的帧</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置帧数</td>
                        <td>打开帧范围设置对话框，可设置起始帧、结束帧、步长，或设置间断帧（Arnold -seq）</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;清除渲染层</td>
                        <td>清除该文件的渲染层列表和帧范围设置，保留摄像机、渲染器、输出路径等其他设置</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;清除帧数</td>
                        <td>仅清除帧数设置（起始帧、结束帧、步长、总帧数），保留渲染层名称</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;清除所有设置</td>
                        <td>清除该文件的所有单独设置（渲染器、摄像机、渲染层、输出路径等），<strong>同时清除项目预设</strong>，恢复到无预设状态。清除后即使重启应用也不会自动应用默认预设</td>
                    </tr>
                    <tr>
                        <td><strong>打开路径</strong></td>
                        <td>子菜单，包含"打开渲染路径"和"打开文件所在路径"</td>
                    </tr>
                    <tr>
                        <td>删除</td>
                        <td>从文件列表中移除该文件，同时清除预设关联和渲染任务</td>
                    </tr>
                    <tr>
                        <td>暂停任务</td>
                        <td>暂停正在渲染的任务（仅渲染中状态可用）</td>
                    </tr>
                    <tr>
                        <td>禁用/启用</td>
                        <td>禁用文件跳过渲染，启用文件恢复渲染队列。禁用状态持久化保存，禁用文件显示为灰色。禁用渲染中的任务会先终止进程再标记为跳过</td>
                    </tr>
                </tbody>
            </table>

            <h3>多文件右键菜单（批量操作）</h3>
            <p>按住 <strong>Ctrl</strong> 或 <strong>Shift</strong> 键选中多个文件后右键点击，显示批量操作菜单（已分类整理）：</p>

            <table>
                <thead>
                    <tr>
                        <th>菜单项</th>
                        <th>功能</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><strong>解析文件</strong></td>
                        <td>重新解析所有选中文件，解析完成后<strong>自动展开</strong>各自的渲染层列表</td>
                    </tr>
                    <tr>
                        <td><strong>任务状态</strong></td>
                        <td>子菜单，包含"标记为完成"、"标记为失败"、"重置状态"，可批量设置文件渲染状态</td>
                    </tr>
                    <tr>
                        <td><strong>文件设置</strong></td>
                        <td>子菜单，整合了所有批量设置项：</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;渲染器</td>
                        <td>子菜单，包含"设置渲染器"和"清除渲染器"，可批量设置或清除渲染器</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;摄像机</td>
                        <td>子菜单，包含"设置摄像机"和"清除摄像机"，可批量设置或清除摄像机</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置输出路径</td>
                        <td>弹出目录选择器，为所有选中文件统一设置输出目录</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置环境变量</td>
                        <td>弹出环境变量设置对话框，为所有选中文件统一配置环境变量（覆盖全局和预设设置）</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置插件</td>
                        <td>弹出插件设置对话框，为所有选中文件统一配置插件列表（覆盖全局和预设设置）</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置输出路径模板</td>
                        <td>弹出输出路径模板设置对话框，为所有选中文件统一配置输出路径模板</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;设置预设</td>
                        <td>弹出对话框，为所有选中文件统一应用预设或清除预设</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;跳过已存在的帧</td>
                        <td>弹出对话框，为所有选中文件统一设置断点续渲功能和渲染器类型</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;清除渲染层</td>
                        <td>批量清除所有选中文件的渲染层列表和帧范围设置，保留摄像机、渲染器、输出路径等其他设置</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;清除帧数</td>
                        <td>批量清除所有选中文件的帧数设置（起始帧、结束帧、步长、总帧数），保留渲染层名称</td>
                    </tr>
                    <tr>
                        <td>&nbsp;&nbsp;清除所有设置</td>
                        <td>清除所有选中文件的单独设置（渲染器、摄像机、渲染层、输出路径等），<strong>同时清除项目预设</strong>，恢复到无预设状态。清除后即使重启应用也不会自动应用默认预设</td>
                    </tr>
                    <tr>
                        <td>删除</td>
                        <td>从文件列表中移除所有选中文件，同时清除预设关联和渲染任务</td>
                    </tr>
                    <tr>
                        <td>禁用选中 / 启用选中</td>
                        <td>根据当前状态智能显示。全部启用时显示"禁用选中"，全部禁用时显示"启用选中"，混合状态时同时显示两个选项</td>
                    </tr>
                    <tr>
                        <td>开始渲染</td>
                        <td><strong>只渲染选中的文件</strong>，忽略其他未选中的文件</td>
                    </tr>
                    <tr>
                        <td>暂停渲染</td>
                        <td><strong>暂停选中的渲染任务</strong>，将选中文件的状态设为"暂停"。适用于临时停止某些文件的渲染</td>
                    </tr>
                    <tr>
                        <td>生成脚本</td>
                        <td>只为选中的文件生成批处理渲染脚本</td>
                    </tr>
                </tbody>
            </table>

            <div class="tip-box">
                <div class="tip-title">多选技巧</div>
                <ul>
                    <li><strong>Ctrl + 点击</strong> - 逐个选择或取消选择文件</li>
                    <li><strong>Shift + 点击</strong> - 范围选择（从上次选中到当前点击之间的所有文件）</li>
                    <li><strong>Ctrl + A</strong> - 全选所有文件</li>
                    <li>选中多个文件后右键，即可进行批量操作</li>
                </ul>
            </div>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>双击渲染器列可直接修改该文件的渲染器，无需打开右键菜单。</p>
                <p>"开始渲染"在单文件和多文件选中时行为不同：单文件时渲染全部文件，多文件时只渲染选中文件。</p>
            </div>
        </section>

        <!-- 断点续渲 -->
        <section id="resume-render">
            <h2>断点续渲</h2>
            <p>断点续渲功能允许在渲染中断后，从已完成的帧继续渲染，避免重复渲染已经完成的内容。</p>

            <h3>功能说明</h3>
            <p>勾选"跳过已存在的帧"选项后，渲染时会自动跳过输出目录中已存在的帧文件，只渲染缺失的帧。</p>
            <ul>
                <li>适用于中断后恢复渲染的场景</li>
                <li>避免重复渲染已完成的帧，节省时间和计算资源</li>
                <li>默认模式使用 <code>-skipExistingFrames 1</code> 参数，兼容模式使用 <code>-preRender</code> 参数配合对应渲染器节点属性</li>
            </ul>

            <h3>使用场景</h3>
            <p><strong>场景示例：</strong>一个 100 帧的镜头，已渲染了 1-50 帧，因故中断。恢复渲染时只需渲染 51-100 帧。</p>

            <div class="code-block">
                <pre>REM 启用跳过已存在帧后的渲染命令示例
REM 渲染器会在渲染前检查输出目录，跳过已存在的帧文件

REM 默认模式 - 使用 -skipExistingFrames 1 参数
Render.exe -r redshift -rd "D:/render_output" -s 1 -e 100 -b 1 -skipExistingFrames 1 "D:/projects/shot01.ma"
Render.exe -r arnold -rd "D:/render_output" -s 1 -e 100 -b 1 -skipExistingFrames 1 "D:/projects/shot01.ma"
Render.exe -r vray -rd "D:/render_output" -s 1 -e 100 -b 1 -skipExistingFrames 1 "D:/projects/shot01.ma"

REM 兼容模式 - 使用 -preRender 参数配合对应节点属性
REM Redshift 渲染器
Render.exe -r redshift -rd "D:/render_output" -s 1 -e 100 -b 1 -preRender "setAttr redshiftOptions.skipExistingFrames 1" "D:/projects/shot01.ma"

REM Arnold 渲染器
Render.exe -r arnold -rd "D:/render_output" -s 1 -e 100 -b 1 -preRender "setAttr defaultRenderGlobals.skipExistingFrames 1" "D:/projects/shot01.ma"

REM V-Ray 渲染器
Render.exe -r vray -rd "D:/render_output" -s 1 -e 100 -b 1 -preRender "setAttr vraySettings.skipExistingFrames 1" "D:/projects/shot01.ma"</pre>
            </div>

            <h3>帧文件命名规则</h3>
            <p>渲染器会根据输出路径和帧号生成对应的帧文件，常见命名格式：</p>
            <div class="code-block">
                <pre>REM Redshift / Arnold / V-Ray 默认命名格式
D:/render_output/shot01_beauty.0001.exr
D:/render_output/shot01_beauty.0002.exr
...
D:/render_output/shot01_beauty.0050.exr  &lt;-- 已存在，跳过
D:/render_output/shot01_beauty.0051.exr  &lt;-- 不存在，渲染
...
D:/render_output/shot01_beauty.0100.exr</pre>
            </div>

            <h3>各渲染器配置（兼容模式）</h3>
            <p>兼容模式下，不同渲染器使用不同的 MEL 命令通过 <code>-preRender</code> 参数来启用断点续渲功能：</p>

            <table>
                <thead>
                    <tr>
                        <th>渲染器</th>
                        <th>MEL 命令</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>Maya Software / Hardware / Hardware 2.0</td>
                        <td><code>setAttr defaultRenderGlobals.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>Pencil+ 4 Line</td>
                        <td><code>setAttr defaultRenderGlobals.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>Arnold</td>
                        <td><code>setAttr defaultRenderGlobals.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>Octane</td>
                        <td><code>setAttr defaultRenderGlobals.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>Redshift</td>
                        <td><code>setAttr redshiftOptions.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>V-Ray</td>
                        <td><code>setAttr vraySettings.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>Mental Ray</td>
                        <td><code>setAttr miDefaultOptions.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>RenderMan</td>
                        <td><code>setAttr renderManGlobals.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>IRay</td>
                        <td><code>setAttr irayOptions.skipExistingFrames 1</code></td>
                    </tr>
                    <tr>
                        <td>FinalRender</td>
                        <td><code>setAttr finalRenderGlobals.skipExistingFrames 1</code></td>
                    </tr>
                </tbody>
            </table>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>断点续渲功能依赖于输出目录中的帧文件命名规则。确保输出路径正确，且之前渲染的帧文件未被移动或删除。</p>
                <p>如果更改了输出路径或文件命名格式，已渲染的帧可能无法被正确识别，导致重复渲染。</p>
            </div>

            <h3>相关设置</h3>
            <p>断点续渲功能可在以下位置找到和设置：</p>
            <ul>
                <li><strong>界面设置</strong>：在文件列表中，每个文件可单独设置是否启用跳过已存在帧</li>
                <li><strong>批量设置</strong>：支持批量应用设置到多个文件</li>
                <li><strong>预设保存</strong>：可在渲染预设中保存跳帧设置，下次渲染时自动应用</li>
            </ul>
        </section>

        <!-- Deadline 提交 -->
        <section id="deadline-submit">
            <h2>Deadline 提交</h2>
            <p>在「Deadline 提交」面板把选中的文件按渲染层拆成 Deadline 的 MayaBatch 作业提交。提交在后台线程执行，主界面不会卡住，也不会出现等待光标。</p>

            <h3>前提条件</h3>
            <ul>
                <li>本机已安装 Deadline 客户端，能找到 <code>deadlinecommand</code>（未设置时可用 <code>DEADLINE_PATH</code> 环境变量指定）。</li>
                <li>Deadline 仓库可访问。仓库地址留空会自动检测；也可以手动填写后勾选「锁定」防止误改。</li>
                <li>Worker 上已安装对应渲染器（Redshift、Arnold 等），并且路径与提交端一致。</li>
                <li><strong>Redshift / Arnold 需要勾选「传递环境变量」（默认不勾选）</strong>：工具会把渲染器 <code>bin</code> 加到作业 PATH，并补齐 <code>MAYA_PLUG_IN_PATH</code> 等变量，否则 Worker 上插件加载失败，作业会显示完成但没有图。</li>
            </ul>

            <h3>使用步骤</h3>
            <ol class="step-list">
                <li><strong>解析文件</strong>：在文件列表右键文件选择「解析文件」，拿到渲染层和帧范围（未解析的文件提交时会被跳过）。</li>
                <li><strong>展开面板</strong>：点击「Deadline 提交」标题展开，填写仓库、任务名前缀、提交备注等参数。</li>
                <li><strong>选中文件</strong>：在文件列表选中要提交的文件；选中渲染层子节点也会提交它所属的文件。</li>
                <li><strong>提交</strong>：点「提交选中文件」或「提交全部文件」，确认后开始后台提交。进度和结果会写到渲染日志。</li>
            </ol>

            <h3>参数说明</h3>
            <table>
                <tr><th>参数</th><th>说明</th></tr>
                <tr><td>仓库</td><td>Deadline 仓库根路径，如 <code>\\服务器\DeadlineRepository10</code>。留空自动检测；手动填写后，提交作业和查询池/组都会使用该仓库。</td></tr>
                <tr><td>锁定</td><td>勾选后仓库地址只读，防止误改；锁定状态会保存。</td></tr>
                <tr><td>任务名前缀</td><td>作业名前缀，实际名称为「前缀 - 场景名 - 渲染层」；留空则使用场景名。</td></tr>
                <tr><td>提交备注</td><td>写入 Deadline Monitor 的 Comment 列，用于标记提交人/项目/批次。</td></tr>
                <tr><td>池 / 组</td><td>Deadline 的 Pool 和 Group，默认 none；检测连接后会自动填充服务器上已有的池和组。</td></tr>
                <tr><td>优先级</td><td>作业优先级，0-100，默认 50。</td></tr>
                <tr><td>分块大小</td><td>每个任务渲染的帧数。默认 1（每帧一个任务），分发最快；数值越大单个任务渲染的帧越多。</td></tr>
                <tr><td>提交后暂停</td><td>作业以挂起状态提交，需要到 Deadline Monitor 手动恢复。</td></tr>
                <tr><td>传递环境变量</td><td>把当前文件环境变量写入作业，并按渲染器根目录补齐 PATH、MAYA_* 等路径。<strong>默认不勾选</strong>；使用 Redshift/Arnold 时再手动勾选。</td></tr>
                <tr><td>跳过已存在帧</td><td>让 MayaBatch 渲染时跳过磁盘上已存在的帧。</td></tr>
                <tr><td>解析方式</td><td>与「属性配置」里的解析方式<strong>双向同步</strong>（自动 / 传统渲染层 / Render Setup），提交前可直接在这里确认或切换。修改后需要重新解析文件才生效。</td></tr>
                <tr><td>作业设置</td><td>配置 <code>MachineLimit</code>（同时渲染的 Worker 上限，0=不限制）、Allow List / Deny List 和输出文件名。<br />
                    Worker 列表已改为<strong>多行输入</strong>（每行一个 Worker，也支持逗号分隔），窗口加大方便多机器查看；支持从 txt 加载、保存成 txt，加载时会自动去掉名字两侧空格并去重。<br />
                    <strong>输出文件名</strong>用于 Deadline Monitor 的 View Output，填写带帧号占位的模板，如 <code>beauty.####.exr</code>，支持 <code>{scene}</code>、<code>{layer}</code> 自动替换；留空则只能 Explore Output。</td></tr>
            </table>

            <h3>作业拆分规则</h3>
            <ul>
                <li>每个文件的<strong>每个渲染层</strong>提交一个独立 MayaBatch 作业，便于多台 Worker 并行。</li>
                <li>自动识别场景用的是<strong>传统渲染层</strong>还是 <strong>Render Setup</strong>，并写入 <code>UseLegacyRenderLayers</code>，避免只渲出 masterLayer。</li>
                <li>帧范围会转成 Deadline 帧列表，例如 <code>101-110x2</code>。</li>
                <li>输出路径模板（<code>{dir}</code>、<code>{parent}</code>、<code>{name}</code> 等）会在提交前解析；仍有未解析占位符时不会写进作业，改用场景自身的输出设置。</li>
            </ul>

            <h3>输出查看（View Output / Explore Output）</h3>
            <ul>
                <li>提交时会写入作业属性 <code>OutputDirectory0</code>，Deadline Monitor 右键任务即可用 <strong>Explore Output</strong> 打开输出目录。</li>
                <li>在「作业设置」里填写<strong>输出文件名</strong>后，提交时同时写入 <code>OutputFilename0</code>，<strong>View Output</strong> 才能直接打开该帧的图片。</li>
                <li>输出文件名要填带帧号占位的模板（如 <code>beauty.####.exr</code>），支持 <code>{scene}</code>、<code>{layer}</code> 自动替换；留空则只启用 Explore Output。</li>
                <li>已经提交的旧作业不会补写这些属性，需要用新版本重新提交才会出现这两个菜单。</li>
            </ul>

            <h3>常见问题</h3>
            <ul>
                <li><strong>作业显示完成但没出图</strong>：先看 Worker 渲染日志。常见原因是渲染器环境未设置（使用 Redshift/Arnold 时需要手动勾选「传递环境变量」）、场景是传统渲染层但 <code>UseLegacyRenderLayers</code> 不对，或 Worker 上没有对应渲染器。</li>
                <li><strong>提交失败</strong>：检查仓库地址是否可访问、<code>deadlinecommand</code> 是否可用；手动填写的仓库会在提交前校验。</li>
                <li><strong>文件被跳过</strong>：提示「未解析帧范围」时，先右键文件「解析文件」再提交。</li>
                <li><strong>旧作业不生效</strong>：作业参数在提交时就固定了，修改环境或层设置后需要删除旧作业并重新提交。</li>
            </ul>
        </section>

        <!-- 分布式渲染 -->
        <section id="dist-render">
            <h2>分布式渲染</h2>
            <p>分布式渲染功能允许多台计算机通过局域网协同渲染，大幅提升渲染效率。采用 Master-Worker 架构，支持 UDP 自动发现、一机多 Worker、一机多帧并发和环境变量隔离。</p>

            <h3>基本架构</h3>
            <ul>
                <li><strong>Master (主控)</strong>: 负责任务分发、节点管理和进度跟踪</li>
                <li><strong>Worker (工作节点)</strong>: 接收任务并执行渲染，支持一机多 Worker</li>
                <li><strong>UDP 自动发现</strong>: Worker 自动广播，Master 一键扫描连接</li>
            </ul>

            <h3>使用步骤</h3>
            <ol class="step-list">
                <li><strong>配置 Master 主控端</strong>: 运行 Maya Batch_Render，点击"更多设置"，模式选择"Master"，确认端口（默认 9999），勾选"启用局域网分布式渲染"，等待其他 Worker 连接</li>
                <li><strong>配置 Worker 节点</strong>: 运行 Maya Batch_Render，点击"更多设置"，模式选择"Worker"，勾选"启用局域网分布式渲染"，填写 Master 地址（如 192.168.1.100），确认端口（默认 9999），Worker会自动连接到 Master</li>
                <li><strong>查看节点状态</strong>: 在 Master 点击"管理节点"按钮，查看所有已连接的 Worker 状态（空闲/渲染中）、当前任务和帧进度</li>
                <li><strong>开始渲染</strong>: 在 Master 添加需要渲染的文件，配置渲染参数后点击"开始渲染"，任务自动分发到所有空闲 Worker（包括勾选本机参与渲染）</li>
            </ol>

            <h3>配置说明</h3>
            <table>
                <thead>
                    <tr>
                        <th>配置项</th>
                        <th>说明</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>模式</td>
                        <td>Master (主控) 或 Worker (工作节点)</td>
                    </tr>
                    <tr>
                        <td>端口</td>
                        <td>TCP 通信端口，默认 9999，Master 和 Worker 必须一致</td>
                    </tr>
                    <tr>
                        <td>管理节点</td>
                        <td>Master 模式下查看所有已连接 Worker 的状态和帧进度</td>
                    </tr>
                    <tr>
                        <td>Master 地址</td>
                        <td>Worker 模式下填写 Master 的局域网 IP（如 192.168.1.100）</td>
                    </tr>
                    <tr>
                        <td>Worker 标识</td>
                        <td>Worker 模式下显示本机 IP:端口，用于识别 Worker</td>
                    </tr>
                    <tr>
                        <td>一机多帧</td>
                        <td>0-999，控制单个 Worker 分配渲染帧数。<strong>0</strong>=使用帧范围命令；<strong>1</strong>=逐帧渲染；<strong>&gt;1</strong>=一机多帧</td>
                    </tr>
                    <tr>
                        <td>跳过已存在帧</td>
                        <td>启用后自动跳过已渲染的帧，支持断点续渲</td>
                    </tr>
                    <tr>
                        <td>使用干净环境变量</td>
                        <td>避免第三方软件环境变量冲突（如 ADSSO）</td>
                    </tr>
                </tbody>
            </table>

            <h3>关键功能</h3>
            <ul>
                <li><strong>一机多帧</strong>: 单个 Worker 进程渲染，需在属性配置中先勾选"启用多线程渲染"</li>
                <li><strong>一机多 Worker</strong>: 同一电脑可启动多个 Worker 实例，充分利用硬件资源</li>
                <li><strong>环境变量隔离</strong>: 勾选后仅使用必要变量，避免冲突</li>
                <li><strong>优先帧渲染</strong>: 支持优先渲染关键帧，完成后点击"全速渲染剩余帧"</li>
                <li><strong>即时状态更新</strong>: 所有层渲染完成后立即更新文件状态</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>Worker 需要安装相同版本的 Maya 和渲染器，确保局域网互通且防火墙允许端口 9999 和 UDP 9998 通过。</p>
                <p>软件是便携式的，可直接拷贝到其他电脑使用。</p>
            </div>
        </section>

        <!-- 常见问题 -->
        <section id="troubleshooting">
            <h2>常见问题</h2>

            <h3>渲染失败怎么办？</h3>
            <ol class="step-list">
                <li>查看日志输出区的错误信息。</li>
                <li>点击"打开日志文件"按钮查看完整的 render.log。</li>
                <li>检查 Maya 文件路径是否正确，文件是否存在。</li>
                <li>确认渲染器插件已正确加载。</li>
                <li>检查环境变量配置是否正确。</li>
            </ol>

            <h3>文件解析很慢或卡顿？</h3>
            <ul>
                <li>文件解析在后台线程进行，不会阻塞界面。</li>
                <li>大型文件（包含大量节点）可能需要较长时间。</li>
                <li>可同时添加多个文件，解析会并行进行。</li>
            </ul>

            <h3>渲染器未找到？</h3>
            <ul>
                <li>确认渲染器插件已正确安装。</li>
                <li>在"插件"配置中添加渲染器插件路径。</li>
                <li>在"环境变量"中配置渲染器相关路径。</li>
                <li>尝试手动设置渲染器，或不设置渲染器使用文件自带的渲染器设置。</li>
            </ul>

            <h3>Maya 2024 及以下 Arnold 渲染器报错？</h3>
            <p>如果遇到 <code>"This application failed to start because no Qt platform plugin could be initialized"</code> 错误：</p>
            <ul>
                <li>软件已内置解决方案：渲染时自动设置 <code>QT_QPA_PLATFORM=offscreen</code> 环境变量。</li>
                <li>此设置可避免 Arnold 渲染器尝试加载 Qt 图形界面插件。</li>
                <li>脚本能渲染是因为在控制台环境中运行时，系统已提供显示上下文。</li>
            </ul>

            <h3>配置文件说明</h3>
            <p>软件使用以下配置文件，所有 JSON 配置文件存储在 <code>config/</code> 子目录中：</p>
            <ul>
                <li><code>config/config.json</code> - 主配置文件：环境变量、插件列表、预设配置、文件预设关联、日志开关、默认预设、属性配置面板设置、分布式渲染设置等</li>
                <li><code>config/file_list.json</code> - 文件列表配置：文件路径列表、文件禁用状态、文件自定义设置（渲染层、帧范围、摄像机、渲染器、输出路径、跳过已存在帧、渲染历史等）</li>
                <li><code>config/task_history.json</code> - 任务历史记录：所有渲染任务的结果记录（文件名、状态、时间戳、执行信息等）</li>
                <li><code>render.log</code> - 渲染操作日志（如果勾选"记录日志文件"，存储在软件根目录）</li>
            </ul>
            <p>首次运行会在 <code>config/</code> 目录自动生成配置文件。配置文件会实时保存，无需手动备份。文件自定义设置会在修改时实时保存，下次启动时自动恢复。删除文件时会同时清除该文件的所有设置。</p>

            <h3>task_history.json 说明</h3>
            <p><code>config/task_history.json</code> 用于记录所有渲染任务的历史记录，方便追溯渲染结果：</p>
            <ul>
                <li><strong>自动记录</strong> - 每次渲染任务完成或失败时，自动追加一条记录。</li>
                <li><strong>记录内容</strong> - 包含文件名、状态（完成/失败）、时间戳、执行信息等。</li>
                <li><strong>批量管理</strong> - 通过"任务历史"对话框可以清除选中、清除完成、清除失败或清空所有记录。</li>
                <li><strong>独立存储</strong> - 任务历史记录独立于文件列表，清除历史记录不会影响文件列表中的文件状态。</li>
            </ul>

            <div class="tip-box">
                <div class="tip-title">提示</div>
                <p>任务历史记录可以帮助您追踪渲染任务的执行情况，特别适合批量渲染后回顾哪些文件成功、哪些失败。</p>
            </div>

            <div class="warning-box">
                <div class="warning-title">注意</div>
                <p>本工具仅用于合法软件的版权保护和渲染管理，不得用于恶意软件。请遵守相关法律法规。</p>
            </div>
        </section>

        <footer>
            <p>Maya Batch_Render 批量渲染管理工具 | Author: ShaoLF | Email: 2957666320@qq.com</p>
            <p>使用手册 v4 | 最后更新：2026-12-31 | 更新：</p>
        </footer>
    </div>
</body>
</html>"""
