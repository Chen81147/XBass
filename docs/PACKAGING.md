# 打包说明（XBass 分发包）

目标：给不懂编程的用户一个“安装后双击即用”的 XBass。默认发布 **slim 包**：
只带 Python 运行时、后端核心依赖和前端，推理引擎、模型、ffmpeg、Node 在首次
启动时由网页向导下载到用户目录。界面用本机 Chrome/Edge 的 `--app` 模式打开为
独立窗口，找不到时退回默认浏览器。

当前支持：

- **macOS Apple Silicon（arm64）**：`.app` + `.zip` + `.dmg`。仅支持苹果 M 系列芯片
  （Apple Silicon），不支持 Intel 芯片 Mac；最低 macOS 14（torch 2.15 的 arm64 wheel 要求）
- **Windows x64**：`.zip`（双击 `XBass.cmd` 启动；exe 安装包以后再补）

不做代码签名/公证：macOS 首次需要右键 → 打开；Windows 会弹 SmartScreen，
点“更多信息 → 仍要运行”。只支持 4/4、16 分网格，和开发版行为一致。

## 两种变体

| | `slim`（默认，Gitee 发布） | `offline`（完整离线包） |
| --- | --- | --- |
| Python 运行时 | 内置 | 内置 |
| 后端核心依赖 | 内置 | 内置 |
| torch / torchaudio | 首次启动下载 | 内置 |
| Demucs / Beat This! / 音频库 | 首次启动下载 | 内置 |
| 模型缓存 | 首次启动下载（约 278MB） | 内置（约 278MB） |
| Node / ffmpeg | 首次启动下载 | 内置 |
| 首次启动联网 | 必须 | 不需要 |
| 典型产物 | mac zip 41MB / dmg 69MB / win zip 36MB | 数百 MB 到 2.4GB |

Gitee 普通仓库限制单附件 100MB、总量 1GB，所以默认只发布 slim 的
`mac-arm64.dmg` 或 `win-x64.zip`，单版本 36–69MB。完整离线包仍可用
`--variant offline` 构建，放到对象存储或内部测试环境，不占 Gitee 配额。

`slim` 构建带产物大小门禁：任一产物超过 100MB 会直接失败，提示改用
`--variant offline`。

## 产物布局

```text
XBass/
  runtime/                 python-build-standalone 3.11
  app/backend/main.py      FastAPI
  app/web/dist/            已构建前端（含首次启动向导）
  app/web/node_modules/@coderline/alphatab
                           slim 只保留 headless GP7 导出所需文件
  scripts/                 worker、组件安装器、启动器等
  VERSION

离线包额外包含：
  bin/                     node、ffmpeg
  models/huggingface/      离线模型缓存（已解引用，无符号链接/blob）
  runtime/.../site-packages/torch 等完整依赖
```

分发包设置 `XBASS_HOME` 后，作品、日志、模型缓存和首次启动下载的组件都放到用户目录：

- macOS：`~/Library/Application Support/XBass`
- Windows：`%LOCALAPPDATA%\XBass`

```text
XBASS_HOME/
  python/                  pip --target 安装的推理依赖
  bin/                     node、ffmpeg
  models/huggingface/      模型缓存
  cache/downloads/         断点续传临时文件
  logs/setup.log           首次安装日志
  components.json          已安装的 profile / 版本
```

卸载/覆盖安装不会删除这些目录；升级后会复用已下载的组件。

## 构建

构建机要求：

- macOS（两种包都可以在 macOS 上构建）
- 根目录 `.venv` 可用（Python 3.11，装了 `huggingface_hub`）
- `uv` 0.12+
- Node 22 + `app/web` 已 `npm install`
- 磁盘至少 15GB（构建 `offline` 的 Windows CUDA 包约 7GB 峰值）

slim 构建只需要 Python 运行时缓存和 PyPI 核心依赖，不再下载 Node、ffmpeg、
torch 或模型。离线构建首次会下载这些内容（约 1GB），缓存在 `.cache/release/`；
之后的构建更快。默认走国内镜像（阿里云 PyPI、NJU 的
python-build-standalone、npmmirror Node、阿里云 PyTorch wheels），在别的网络
可以用环境变量覆盖：

```bash
XBASS_PBS_MIRROR=... XBASS_NODE_MIRROR=... XBASS_TORCH_MIRROR=... \
  .venv/bin/python scripts/release.py --variant offline --target win-x64 --formats zip
```

```bash
# macOS slim（Gitee 建议只发 dmg）
.venv/bin/python scripts/release.py --target mac-arm64 --formats dmg

# Windows slim（首次启动时选择 CPU / CUDA）
.venv/bin/python scripts/release.py --target win-x64 --formats zip

# 完整离线包，放外部存储
.venv/bin/python scripts/release.py --variant offline --target mac-arm64 --formats zip,dmg
```

产物在 `dist-release/`：

- `XBass-<version>-mac-arm64.zip` / `.dmg`（slim）
- `XBass-<version>-win-x64.zip`（slim）
- `XBass-<version>-mac-arm64-mps.zip` / `XBass-<version>-win-x64-cuda.zip`（offline）
- `manifest-<target>-<variant>.json`、`SHA256SUMS-<target>-<variant>.txt`

`--keep-work` 保留中间目录，方便排查。`--version 1.0.3` 可覆盖版本号（默认取
`app/web/package.json`）。

## 首次启动组件安装

`scripts/components.py` 是唯一的组件清单和安装器，后端通过
`/api/setup/status|start|cancel|log` 驱动，前端 `SetupGate` 在主界面之前展示：

1. 检查磁盘空间
2. `pip --target XBASS_HOME/python` 用**一条命令**安装 torch、torchaudio、Demucs、
   Beat This!、numpy/scipy、音频库（拆成两次会被 pip 重新解析并覆盖 torch，见下）
3. 从 HF 镜像下载固定 revision 的模型文件（逐个 SHA256 校验）
4. 下载 Node 和 ffmpeg 到 `XBASS_HOME/bin`
5. 导入校验后标记 ready

关键行为：

- 安装前 `/api/transcribe` 返回 409，前端也不会挂载上传界面。
- 组件缺失时后端自动把 `XBASS_HOME/python` 加入 `PYTHONPATH`，
  把 `XBASS_HOME/bin` 加入 `PATH`；worker 直接复用包内解释器。
- 安装完成不重启后端，`_refresh_runtime()` 重新解析 Python、Node、ffmpeg 和设备。
- 中途关闭后，下次启动会跳过已完成的包/模型/工具继续安装。
- macOS 固定 `mps`；Windows 用 `nvidia-smi -L` 判断有没有可用 GPU：
  没有时 CUDA 方案在向导里置灰、默认并强制使用 CPU 兼容模式，
  后端也会拒绝 `profile=cuda` 的请求。
- **pip `--target` 会强制 `ignore_installed=True`**，即完全无视目标目录里已装的包。
  因此 torch 和其余依赖必须一次装完，分两次会把 CUDA wheel 换成索引里的 CPU wheel。
- **依赖就绪判断必须用 `_module_present()`，不能只看 `is_dir()`**：`lameenc` 在 Windows
  装成 `lameenc.cp311-win_amd64.pyd`、`soundfile` 装成 `soundfile.py`（macOS 同理是
  `.so`）。只看目录会让一次完全成功的安装在校验环节报「组件校验失败：推理引擎与音频依赖」——
  日志里 pip、import check、node、ffmpeg 全部成功，最后一步却失败，就是这个问题。
- **HF 缓存的 `refs/main` 必须用 `write_bytes(revision)`，不能 `write_text(revision + "\n")`**：
  `hf_hub_download` 把该文件内容原样当 commit hash，文本模式在 Windows 会把 `\n` 变成
  CRLF，拼出的快照路径带 `\r\n`，本地缓存永远命中不了；worker 又设了 `HF_HUB_OFFLINE=1`，
  于是每次任务都在转录阶段抛 `LocalEntryNotFoundError`（分轨已经成功，看起来很莫名其妙）。
  `model_ready()` 里带一步 `_repair_refs()`，老安装不用重装即可自愈。
- **`pythonw.exe` 下 `sys.stdout` / `sys.stderr` 是 `None`**：`XBass.cmd` 用 `start` 启动
  `launch_app.py`，任何 `.isatty()` 调用都会抛 `AttributeError` 把启动器静默打死
  （没有控制台、没有日志、窗口也不出现）。用 `_tty()` / `getattr(sys, "stdout", None)`
  判断，并把关键信息用 `_say()` 同时写进 `logs/app.log`。
- **`subprocess(..., text=True)` 在 `PYTHONUTF8=1` 下按 UTF-8 解码**，而 `taskkill`、
  `nvidia-smi` 这类系统程序输出是 GBK（`--stop` 会打印 `UnicodeDecodeError` 但还能停）。
  统一加 `errors="replace"`；worker 输出流的 Popen 同样加，避免一个坏字节打断整个任务日志。
- 首次解压后立刻双击启动是「冷启动」：Windows Defender 要实时扫描 `runtime/` 的
  4800+ 个文件，实测后端就绪要 90 秒以上（第二次 2–5 秒）。`launch_app.START_TIMEOUT`
  是 240 秒，别按 mac 上的体感再调小。
- pip 阶段把 `TEMP` 指到 `XBASS_HOME/cache/pip-tmp`，按该目录增长上报已下载字节和
  速率（pip 先下到临时文件，`--target` 和 HTTP 缓存都要等全部下载完才动，
  只看它们会让界面长时间停在 8%）。失败会带最后 25 行输出，并按
  中科大 → 清华 → 华为 → 腾讯 换源重试，最后才用官方 pypi.org 兜底
  （`_pip_shortlist()`；CUDA wheel 的 find-links 用官方 `download.pytorch.org`，
  其次阿里云，不混 pypi.org）。
  同一个 wheel 在 2026-12 实测：阿里云约 120 KB/s，中科大/清华/华为/腾讯 12–30 MB/s，
  所以默认源不是阿里云。
- 大于 8MB 的模型/Node 下载先发 `Range: bytes=0-0` 探测，服务器支持 206 时用
  8 个线程分段并发下载（`XBASS_DOWNLOAD_THREADS` 可调），进度按单文件聚合；
  不支持或失败自动回退单流。模型、Node、ffmpeg 依次下载，一次只显示一个组件的
  字节进度和速率。
- 安装后校验会记录 `torch.__version__` / `torch.cuda.is_available()`；
  CUDA 版装了却不可用时日志告警并把 profile 降级为 cpu。
- 旧版本已经放在用户目录的模型缓存会被识别并复用。
- 离线包同样带这些接口，只是 `ready` 一开始就是 true。

首次下载量（2026-12 打包时测得）：

| Profile | 组件 | 下载量 |
| --- | --- | ---: |
| macOS arm64 | torch 138MB + 依赖 60MB + 模型 278MB + node 50MB + ffmpeg 23MB | 约 550MB |
| Windows CPU | torch 127MB + 依赖 80MB + 模型 278MB + node 36MB + ffmpeg 39MB | 约 560MB |
| Windows CUDA | CUDA torch 2.0GB + 依赖 80MB + 模型 278MB + node 36MB + ffmpeg 39MB | 约 2.4GB |

### 模型

`scripts/fetch_models.py` 仍然负责开发机缓存下载/整理：

```bash
.venv/bin/python scripts/fetch_models.py --out .cache/huggingface
.venv/bin/python scripts/fetch_models.py --materialize .cache/huggingface /tmp/models
```

`slim` 的模型清单固定在 `scripts/components.py`（repo + revision + 文件大小 +
SHA256），下载源默认 `https://hf-mirror.com`，可用 `HF_ENDPOINT` / `HF_TOKEN`
覆盖。离线包继续用 `fetch_models.py --materialize` 展开符号链接。

模型来源与许可见 `.env.example`。Beat This! checkpoint 来自 `MuScriptor/assets`，
公开/商用分发前需要确认其许可；ffmpeg 来自 `imageio-ffmpeg`，通常按 GPL 分发，
需要在发布说明里注明——改成首次下载并不消除许可义务。

### macOS 细节

- 构建脚本会渲染图标、生成 `.app`、`codesign --sign -` 做 ad-hoc 签名。
- slim 首次启动在网页里下载组件到 `~/Library/Application Support/XBass`，
  之后完全离线。
- 彻底退出后台服务（`--force` 跳过运行中任务检查）：

```bash
"/Applications/XBass.app/Contents/MacOS/XBass" --stop --force
# 状态文件丢失时兜底：
lsof -ti tcp:8000-8004 | xargs kill 2>/dev/null
```

  必须走 app 内的 `Contents/MacOS/XBass` 启动器：它会 export `XBASS_HOME`。
  直接调 `Resources/runtime/bin/python3 ... --stop` 而不设 `XBASS_HOME` 会去
  app 包内找 `server.json`，打印“没有在运行”却什么都没停。
  `launch_app.py` 现在在打包形态下会自解析默认 `XBASS_HOME`，`--stop` 也会用
  `lsof` 按端口找监听进程并校验 cmdline，所以删掉 `server.json` 也能停。
- 覆盖安装后旧后台仍占着 8000 时，新启动器会把同 root/同 home 但版本不同的
  实例判定为 `restart`，先停掉再起新进程；不同 home 的实例视为 `foreign`，不打扰。
- 升级后如果启动台 / 应用程序列表还是旧图标，通常不是包内图标的问题：废纸篓、
  `dist-release/archive/` 或仍挂载的 dmg 里存在同 `com.xbass.desktop` 的旧
  `XBass.app`，LaunchServices 可能命中旧副本。`launch_app.py` 在打包形态下会在
  版本或 `XBass.icns` 指纹变化后的首次启动自动执行一次：touch `.app`、
  `lsregister -f` 重新注册、用 `notifyutil -p
  com.apple.iconservicesd.clearCache.immediately` 让 `iconservicesd` 清掉系统级
  `/Library/Caches/com.apple.iconservices.store`（无需 sudo，启动台/Apps 视图读的就是
  这份缓存）、清理当前用户的 `com.apple.iconservices` /
  `com.apple.dock.iconcache` 缓存并重启 `iconservicesagent` / `Dock`（不碰 Finder、
  不杀 XBass 后台）。指纹和刷新时间记在
  `~/Library/Application Support/XBass/cache/xbass-app/icon-refresh.json`，之后启动
  不再重复刷新。手动兜底（例如旧版本遗留的脏缓存）：

```bash
LSR=/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/LaunchServices.framework/Versions/A/Support/lsregister
"$LSR" -u "/旧/XBass.app"
"$LSR" -f /Applications/XBass.app
touch /Applications/XBass.app
killall Dock Finder iconservicesagent 2>/dev/null || true
```

  图标或界面有改动时不要用同一个版本号反复覆盖发布包，至少递增 `CFBundleVersion`。
- 安装包只会占一个端口：候选是 8000 → 8001 → 8002，8765 只留在 `--stop`
  的扫描列表里，用于清理老版本留下的后台，不会被新启动器选中。

### Windows 细节

- 在 macOS 上用 `uv --python-platform x86_64-pc-windows-msvc` 组装。
- slim 不再内置 CUDA torch；首次启动检测到 NVIDIA 时下载 CUDA 版（约 2.4GB），
  也可以选 CPU 兼容模式（约 560MB）。
- CUDA wheel 自带运行时 DLL，不依赖本机 CUDA Toolkit；驱动不满足时
  `scripts/device_utils.py` 自动退回 CPU。
- 后端用 `pythonw.exe` 启动，worker 子进程带 `CREATE_NO_WINDOW`，不会闪黑框。
- 包内带 `XBass-stop.cmd`：双击执行 `runtime\python.exe scripts\launch_app.py
  --stop --force`。**升级前必须先停服务**：运行中的 `runtime\python.exe` /
  `pythonw.exe` 被占用，直接解压覆盖会报“进程已存在 / 文件被占用”。
  `使用说明.txt` 第 6–7 条已写上这个顺序。
- zip 是边写边删源文件的，构建峰值不会同时保留 payload + zip。
- 构建脚本会检查 python.exe/pythonw.exe、核心依赖、前端和 `alphatab`；
  `offline` 变体额外检查 torch DLL、模型、Node 和 ffmpeg。
- **Windows 包没有在真机上跑过**：目前只做了文件结构检查和依赖解析。
  首次发布前必须在一台干净的 Windows 10/11 x64 机器上完成：
  解压 → 双击 → 首次组件安装（CPU 与 CUDA 各一次）→ 上传 30 秒音频 →
  生成 GP7 → 播放 → 删除项目。

## 运行环境变量

打包后由启动器/启动脚本设置，一般用户不需要改：

| 变量 | 作用 |
| --- | --- |
| `XBASS_HOME` | 作品、日志、组件和模型缓存的根目录；设置后进入打包模式 |
| `XBASS_PYTHON` | 覆盖 worker 的 Python（默认包内解释器） |
| `XBASS_BIN` | 覆盖 worker 可执行文件目录 |
| `XBASS_NODE` | 覆盖 node 路径 |
| `XBASS_FFMPEG` | 覆盖 ffmpeg 路径 |
| `XBASS_COMPONENT_PROFILE` | 强制首次安装使用 `mps` / `cpu` / `cuda` |
| `XBASS_PIP_INDEX` | 覆盖组件安装使用的 PyPI 镜像（默认中科大） |
| `XBASS_DOWNLOAD_THREADS` | 大文件分段下载线程数，默认 8，范围 1–16 |
| `XBASS_TORCH_MIRROR` | 覆盖 Windows CUDA wheel 索引 |
| `XBASS_DEVICE` | `mps` / `cuda` / `cpu` |
| `HF_ENDPOINT` / `HF_TOKEN` | 模型下载镜像和授权 token |
| `HF_HOME` | 模型缓存目录（启动器会指向用户目录） |
| `HF_HUB_OFFLINE` | 离线包设为 `1` 可确保不联网 |

音频解码：Demucs 和 Beat This! 依赖 libsndfile，读不了 m4a/aac。后端会在任务开始时
用 ffmpeg 转一份 `analysis.wav` 供分析与测速，原始上传仍保留为
分轨试听只保留贝斯/鼓/人声/其他（不再生成原曲音轨）。slim 包在组件安装完成后才有 ffmpeg；在此之前上传
会被 409 拦截。

## 验证清单

macOS slim（每次构建自动执行）：

1. 打包后的后端能启动，`/api/health` 返回 `ok: true`
2. `/` 能返回前端页面
3. `/api/setup/status` 报告 `packaged: true`、空用户目录下 `ready: false`
4. 核心依赖 `fastapi` / `uvicorn` / `mido` / `psutil` 可导入

macOS offline 额外执行：

5. 离线加载 Dettato / HTDemucs / Beat This!
6. 包内 node 能导出 GP7

手工补充（发布前）：

```bash
XBASS_HOME=/tmp/xbass-smoke \
  /Applications/XBass.app/Contents/Resources/runtime/bin/python3 \
  /Applications/XBass.app/Contents/Resources/scripts/launch_app.py --dry-run
```

然后在干净用户目录里完整跑首次安装（至少 macOS 一次、Windows CPU/CUDA 各一次），
再跑一首 30 秒样例，检查分轨试听、谱面播放、GP 下载和 m4a 上传。

## 已知限制

- 仅 Apple Silicon macOS + Windows x64；无 Intel Mac / Linux / AMD GPU。
- 首次启动必须联网；没有离线组件包导入入口（后续可加）。
- 无签名/公证；Windows 只有 zip，没有 exe 安装器。
- 无自动更新；升级 = 覆盖安装，用户作品和已下载组件保留。
- 用旧安装器（≤0.2.0，两次 pip）装过 CUDA 的机器，`XBASS_HOME/python` 里其实是
  索引上的 CPU 版 torch：需要先 `python scripts/components.py --reset`（或删掉
  `XBASS_HOME/python` 和 `components.json`）再重装，才会真正用上 GPU。
- 单任务串行，长音频分段处理；三连音/摇摆未支持。
