# 打包说明（XBass 分发包）

目标：给不懂编程的用户一个“解压/安装后双击即用”的 XBass。所有模型内置，
运行时不联网、不上传音频。界面用本机 Chrome/Edge 的 `--app` 模式打开为独立窗口，
找不到时退回默认浏览器。

当前支持：

- **macOS Apple Silicon（arm64）**：`.app` + `.zip` + `.dmg`（最低 macOS 14，
  torch 2.15 的 arm64 wheel 要求）
- **Windows x64**：`.zip`（双击 `XBass.cmd` 启动；exe 安装包以后再补）

不做代码签名/公证：macOS 首次需要右键 → 打开；Windows 会弹 SmartScreen，
点“更多信息 → 仍要运行”。只支持 4/4、16 分网格，和开发版行为一致。

## 产物布局

所有平台共用同一份 payload：

```text
XBass/
  runtime/                 python-build-standalone 3.11 + 全部 Python 依赖
  bin/                     node、ffmpeg
  models/huggingface/      离线模型缓存（已解引用，无符号链接/blob）
  app/backend/main.py      FastAPI
  app/web/dist/            已构建前端
  app/web/node_modules/@coderline/alphatab   仅 GP7 导出所需
  scripts/                 worker、启动器等
  VERSION
```

分发包设置 `XBASS_HOME` 后，作品、日志、模型缓存都放到用户目录：

- macOS：`~/Library/Application Support/XBass`
- Windows：`%LOCALAPPDATA%\XBass`

卸载/覆盖安装不会删除这些目录。

## 构建

构建机要求：

- macOS（两种包都可以在 macOS 上构建）
- 根目录 `.venv` 可用（Python 3.11，装了 `huggingface_hub`）
- `uv` 0.12+
- Node 22 + `app/web` 已 `npm install`
- 磁盘至少 15GB（Windows CUDA 包单独就要约 7GB 峰值）

首次构建会下载 Python、Node、ffmpeg 和模型（约 1GB），缓存在
`.cache/release/`；之后的构建更快。默认走国内镜像（阿里云 PyPI、NJU 的
python-build-standalone、npmmirror Node、阿里云 PyTorch wheels），在别的网络
可以用环境变量覆盖：

```bash
XBASS_PBS_MIRROR=... XBASS_NODE_MIRROR=... XBASS_TORCH_MIRROR=... \
  .venv/bin/python scripts/release.py --target win-x64 --formats zip
```

```bash
# macOS：冒烟测试 + zip + dmg
.venv/bin/python scripts/release.py --target mac-arm64 --formats zip,dmg

# Windows：CUDA 版，无 N 卡自动回退 CPU
.venv/bin/python scripts/release.py --target win-x64 --formats zip
```

产物在 `dist-release/`：

- `XBass-<version>-mac-arm64.zip` / `.dmg`
- `XBass-<version>-win-x64-cuda.zip`
- `manifest-<target>.json`、`SHA256SUMS-<target>.txt`

`--keep-work` 保留中间目录，方便排查。`--version 0.2.1` 可覆盖版本号（默认取
`app/web/package.json`）。

### 模型

`scripts/fetch_models.py` 负责下载/整理模型：

```bash
.venv/bin/python scripts/fetch_models.py --out .cache/huggingface
.venv/bin/python scripts/fetch_models.py --materialize .cache/huggingface /tmp/models
```

第二步把 Hugging Face 缓存里的符号链接展开成真实文件并丢掉 `blobs/`，
Windows zip 和只读 app bundle 才能正常工作。离线加载已用
`HF_HUB_OFFLINE=1` 验证过 Dettato、HTDemucs、Beat This!。

模型来源与许可见 `.env.example`。Beat This! checkpoint 来自 `MuScriptor/assets`，
公开/商用分发前需要确认其许可；bundle 内的 ffmpeg 来自 `imageio-ffmpeg`，
通常按 GPL 分发，也需要在发布说明里注明。

### macOS 细节

- 构建脚本会渲染图标、生成 `.app`、`codesign --sign -` 做 ad-hoc 签名。
- 首次启动把内置模型复制到 `~/Library/Application Support/XBass/models`
  （约 600MB）；之后完全离线。
- 彻底退出后台服务：

```bash
/Applications/XBass.app/Contents/Resources/runtime/bin/python3 \
  /Applications/XBass.app/Contents/Resources/scripts/launch_app.py --stop
```

### Windows 细节

- 在 macOS 上用 `uv --python-platform x86_64-pc-windows-msvc` 组装，
  torch 固定 `2.15.0+cu132`。CUDA wheel 自带运行时 DLL，不依赖本机 CUDA Toolkit；
  驱动不满足时 `scripts/device_utils.py` 自动退回 CPU。
- torchaudio 没有 cu132 版本，使用 PyPI 的 2.11.0；Beat This! 只用它做
  CPU 侧频谱，不影响 CUDA 推理。
- 后端用 `pythonw.exe` 启动，worker 子进程带 `CREATE_NO_WINDOW`，不会闪黑框。
- zip 是边写边删源文件的，构建峰值不会同时保留 payload + zip。
- 构建脚本会检查 python.exe/pythonw.exe、torch 的 CUDA DLL、模型、前端和
  `alphatab` 是否齐全，但**无法验证运行行为**。
- **Windows 包没有在真机上跑过**：目前只做了文件结构检查和依赖解析。
  首次发布前必须在一台干净的 Windows 10/11 x64 机器上完成：
  解压 → 双击 → 上传 30 秒音频 → 生成 GP7 → 播放 → 删除项目。

## 运行环境变量

打包后由启动器/启动脚本设置，一般用户不需要改：

| 变量 | 作用 |
| --- | --- |
| `XBASS_HOME` | 作品、日志、模型缓存的根目录 |
| `XBASS_PYTHON` | 覆盖 worker 的 Python（默认包内解释器） |
| `XBASS_BIN` | 覆盖 worker 可执行文件目录 |
| `XBASS_NODE` | 覆盖 node 路径 |
| `XBASS_DEVICE` | `mps` / `cuda` / `cpu` |
| `HF_HOME` | 模型缓存目录（启动器会指向用户目录） |
| `HF_HUB_OFFLINE` | 有内置模型时设为 `1` 可确保不联网 |

音频解码：Demucs 和 Beat This! 依赖 libsndfile，读不了 m4a/aac。后端会在任务开始时
用包内 ffmpeg 转一份 `analysis.wav` 供分析与测速，原始上传仍保留为
`stems/original.*` 供试听。

## 验证清单

macOS（每次构建自动执行）：

1. 打包后的后端能启动，`/api/health` 返回 `ok: true`
2. `/` 能返回前端页面
3. 离线加载 Dettato / HTDemucs / Beat This!
4. 包内 node 能导出 GP7

手工补充（发布前）：

```bash
XBASS_HOME=/tmp/xbass-smoke \
  /Applications/XBass.app/Contents/Resources/runtime/bin/python3 \
  /Applications/XBass.app/Contents/Resources/scripts/launch_app.py --dry-run
```

然后在干净用户目录里完整跑一首 30 秒样例，检查分轨试听、谱面播放、GP 下载、
m4a 上传和「已有贝斯轨」模式。

## 已知限制

- 仅 Apple Silicon macOS + Windows x64；无 Intel Mac / Linux / AMD GPU。
- 无签名/公证；Windows 只有 zip，没有 exe 安装器。
- 无自动更新；升级 = 覆盖安装，用户作品保留。
- 单任务串行，长音频分段处理；三连音/摇摆未支持。
