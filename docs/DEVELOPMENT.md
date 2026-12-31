# 开发与配置

本文面向从源码运行、调试或构建 XBass 的开发者。普通用户请直接看 [README](../README.md)，下载最新 Release 安装包。

## 从源码运行

### 环境

- macOS（Apple Silicon 推荐，自动用 MPS）或 Linux
- Python 3.11、Node.js 22+、[uv](https://docs.astral.sh/uv/)
- `ffmpeg`（m4a / aac 必需；mp3 / wav / flac 不装也能用）
- Guitar Pro 8 / alphaTab 兼容的 `.gp` 查看器（可选）

有两套 Python venv，不要混用：

- 根目录 `.venv`：Python 3.11，装 Dettato、Beat This 和所有流水线依赖
- `app/backend/.venv`：只装 FastAPI / uvicorn / mido / python-multipart

后端启动后会用根目录 `.venv/bin/python` 去跑 `scripts/dettato_worker.py` 和
`scripts/midi_to_alphatex.py`。根 `.venv` 缺失时接口能启动，但任务一定失败。

### 安装

`vendor/` 默认不提交，先拉取第三方源码（快照 commit 见 `vendor/README.md`）：

```bash
mkdir -p vendor
git clone https://github.com/kobimusic/dettato vendor/dettato

scripts/setup.sh
cp .env.example .env
```

`setup.sh` 会创建根目录 `.venv` 和 `app/backend/.venv`，安装 Dettato / 后端 / 前端依赖。
首次运行会下载模型权重，`.env.example` 里提供了镜像配置。

后端在 import 时自动加载仓库根目录 `.env`；`poc_dettato.sh` 也会 source 它。

### 启动

日常使用推荐 app 模式（只有一个端口）。改前端时要热更新，用开发模式：

```bash
# 开发模式：后端 + Vite，一条命令，端口自动收敛
.venv/bin/python scripts/dev.py
# 后台启动：命令立即返回，可关闭终端
.venv/bin/python scripts/dev.py --background

# 只看端口占用 / 停止 / 强制重启
.venv/bin/python scripts/dev.py --status
.venv/bin/python scripts/dev.py --stop
.venv/bin/python scripts/dev.py --restart
# 打开 http://localhost:5173
```

- 后端会在 8000/8001/8002 里挑一个没被别的 XBass 占用的端口（安装版常驻 8000 时用 8001），
  并通过 `XBASS_API` 告诉 Vite 代理到哪，不会再出现「Vite 连到安装版」的错乱
- 两个进程的 pid 记录在 `.cache/xbass-dev/server.json`，日志在 `.cache/xbass-dev/*.log`
- `--status` 是只读的，能看出每个端口属于本仓库还是别的安装
- 想手动开两个终端也可以，Vite 的 `/api` 默认仍指向 `127.0.0.1:8000`：

```bash
# 终端 1
cd app/backend && .venv/bin/uvicorn main:app --reload --port 8000
# 终端 2（后端端口不是 8000 时用 XBASS_API 指过去）
cd app/web && XBASS_API=http://127.0.0.1:8001 npm run dev
```

### 应用模式（独立窗口，无地址栏）

前端构建一次后，后端会直接托管 `app/web/dist`，一个命令即可启动并在独立窗口打开：

```bash
cd app/web && npm run build && cd ../..
.venv/bin/python scripts/launch_app.py
```

- 自动选空闲端口（8000 → 8001 → 8002），等 `/api/health` 就绪后再开窗口
- 优先使用 Chrome / Edge / Chromium 的 `--app` 模式，没有则退回默认浏览器
- 再次运行会复用同版本的后端；检测到同目录旧版本会先停止再重启，避免打开旧界面
- 关闭窗口不会结束后台服务；需要结束时用 `--stop`（有任务运行时会拒绝）
- `--dry-run` 只打印将要执行的命令；`--stop` 按端口定位本安装的后端，
  状态文件丢失也能停（有任务运行时拒绝，加 `--force` 强制）

构建过 `dist` 之后，也可以直接访问 `http://127.0.0.1:8000/`；
开发时仍用上面的 `scripts/dev.py`（Vite `:5173` + `/api` 代理到实际后端端口）。

端口约定：正式使用时整个应用只占 **一个** 端口；只有开发模式才会多一个 Vite
`:5173`（热更新用），它由 `scripts/dev.py` 统一管理。

### CLI 全流程

```bash
scripts/poc_dettato.sh data/input/your-song.wav
# -> data/output/your-song.alphatex
# -> data/output/your-song.gp
```

常用单步命令：

```bash
# 只跑分轨（产出 bass.wav + 三轨 MP3 + separation.json）
.venv/bin/python scripts/separate_worker.py audio.mp3 --out data/output/stems --model htdemucs

# 只跑转录 worker（自动模式：完整 Dettato，grouper + drums）
.venv/bin/python scripts/dettato_worker.py audio.wav --out data/output/dettato

# 已经是贝斯轨时用 bass 模式：跳过 grouper/drums，只输出一个 Electric Bass 轨
.venv/bin/python scripts/dettato_worker.py stems/bass.wav --out data/output/dettato --mode bass

# MIDI -> alphaTex（--key 支持大调/小调，如 D / Am；省略则自动检测原调）
.venv/bin/python scripts/midi_to_alphatex.py bass.mid -o bass.alphatex --key D

# alphaTex -> GP7（从 app/web 运行，路径相对 app/web）
cd app/web && npm run gp7 -- ../../data/output/song.alphatex ../../data/output/song.gp
```

### 构建发布包

默认是 **slim 包**：只带 Python 运行时、后端核心依赖和前端，torch / 模型 / Node / ffmpeg
由首次启动向导下载到用户目录；`--variant offline` 才内置全部组件。细节和验证清单见
[`docs/PACKAGING.md`](PACKAGING.md)。

```bash
# Gitee 发布：单产物约 40–75MB
.venv/bin/python scripts/release.py --target mac-arm64 --formats dmg
.venv/bin/python scripts/release.py --target win-x64 --formats zip

# 完整离线包（不下载组件，体积大，放外部存储）
.venv/bin/python scripts/release.py --variant offline --target mac-arm64 --formats zip,dmg
```

产物在 `dist-release/`。

## 环境变量

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `HF_ENDPOINT` | `https://hf-mirror.com` | Hugging Face 镜像 |
| `HF_HOME` | `./.cache/huggingface` | 模型缓存目录 |
| `HF_HUB_OFFLINE` | 自动 | 权重都已缓存时自动设为 `1`，跳过联网检查 |
| `XBASS_DEVICE` | macOS `mps`，其他 `cpu` | 强制 `cpu` 可换稳定性，但会慢很多 |
| `XBASS_CHUNK_SECONDS` | 按内存自动 | 分段长度，默认 30/60/90 秒；越小越省内存、越慢 |
| `XBASS_MAX_WORKER_MB` | 内存的一半，上限 12288 | worker 内存看门狗 |
| `XBASS_JOB_TIMEOUT` | `7200` | 单任务超时（秒） |
| `XBASS_MAX_UPLOAD_MB` | `100` | 单个上传文件上限，超限返回 413 |
| `XBASS_BEAT_CHECKPOINT` | 自动下载 | Beat This! 本地 checkpoint 路径 |
| `XBASS_SEPARATE` | `1` | 未显式传 `separate` 的接口调用是否先分轨；Web 上传固定分轨 |
| `XBASS_SEPARATOR_MODEL` | `htdemucs` | 仅 `htdemucs`（`htdemucs_ft` 已删除） |
| `XBASS_SEPARATOR_DEVICE` | 同 `XBASS_DEVICE` | 分轨设备，MPS 失败自动回退 CPU |
| `XBASS_SEPARATOR_OVERLAP` | `0.25` | Demucs 分段重叠，越小越快 |
| `XBASS_SEPARATOR_SHIFTS` | `1` | Demucs 移位平均次数，>1 更慢更稳 |
| `XBASS_SEPARATE_FALLBACK` | `1` | 分轨失败时回退整首混音转录 |
| `XBASS_SEPARATE_TIMEOUT` | `1800` | 分轨超时（秒） |
| `XBASS_HOME` | 未设置 | 设置后进入打包模式，组件 / 模型 / 作品都放该目录 |
| `XBASS_COMPONENT_PROFILE` | 自动 | 强制首次安装使用 `mps` / `cpu` / `cuda` |
| `XBASS_PIP_INDEX` | 中科大 PyPI | 组件安装使用的 Python 镜像（默认依次为清华 / 华为 / 腾讯 / 阿里云 / pypi.org） |
| `XBASS_NODE` / `XBASS_FFMPEG` | `XBASS_HOME/bin` | 覆盖首次下载的 Node / ffmpeg 路径 |

## 项目结构

```text
xbass/
├── app/
│   ├── backend/            FastAPI + Python 3.11
│   │   └── main.py         任务、进度、日志、垃圾桶、内存看门狗
│   └── web/                Vite + React + alphaTab
│       ├── src/App.tsx
│       ├── src/Preferences.tsx  首选项弹窗（全局设置 / 更新日志 / 关于）
│       ├── src/Setup.tsx        首次启动组件安装向导
│       ├── src/StemMixer.tsx    分轨试听与波形
│       ├── src/barLoop.ts       小节片段循环
│       └── src/styles.css
├── scripts/
│   ├── separate_worker.py  Demucs 分轨 + 真实进度事件
│   ├── dettato_worker.py   安全分段转录 + 真实进度事件
│   ├── components.py       首次启动组件清单 / 下载 / 校验
│   ├── release.py          slim / offline 分发包构建
│   ├── detect_tempo.py     Beat This! BPM 与拍号检测
│   ├── midi_to_alphatex.py MIDI → alphaTex + 指法 + 移调
│   ├── poc_dettato.sh      CLI 全流程
│   └── logs/               本地日志（不提交）
├── data/
│   ├── input/              上传音频（不提交）
│   └── output/             产物与 job.json/job.log（不提交）
├── docs/                   设计、POC、截图、打包说明、更新日志
├── vendor/                 第三方源码（不提交）
├── AGENTS.md               给后续开发会话的仓库说明
├── LICENSE                 MIT
├── .env.example
└── README.md
```

## 开发与测试

仓库没有 jest / pytest / eslint；脚本与后端有基于标准库 `unittest` 的测试（`tests/`，不引入新依赖）。
按改动类型选择验证强度：纯前端样式 / 布局只跑 `typecheck + build`；涉及转录、播放、alphaTab、
文件接口或任务流程时再跑回归测试与 E2E。

```bash
# 前端类型检查 / 构建
cd app/web && npm run typecheck && npm run build

# 脚本回归测试（根 .venv：midi_to_alphatex / detect_tempo / recognize_chords）
.venv/bin/python -m unittest discover -s tests

# 后端辅助函数（app/backend/.venv）
app/backend/.venv/bin/python -m unittest tests.test_backend_helpers

# 后端与脚本语法检查
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/separate_worker.py scripts/dettato_worker.py scripts/midi_to_alphatex.py scripts/detect_tempo.py scripts/dev.py scripts/launch_app.py
```

生成谱与参考 GP 的音符级对比（音高 + 起音，输出 P/R/F1 与平均起音误差）：

```bash
.venv/bin/python scripts/evaluate_against_gp.py path/to/bass.alphatex \
  "/path/to/reference.gp" --auto-shift --max-bars 12 --tolerance 0.2
```

更多分轨/记谱评测背景见 [SEPARATION_BENCHMARK.md](SEPARATION_BENCHMARK.md)。

E2E 需要前后端都已启动，并准备本地测试素材：

```bash
cd app/web && node scripts/e2e.mjs                        # 上传 30 秒音频 → 等完成 → 检查渲染
cd app/web && E2E_PROJECT=<项目文件夹名> node scripts/editor-e2e.mjs  # 载入已完成任务 → 改品 → 撤销 → 导出
```

- `e2e.mjs` 默认读取 `data/input/norwegian-wood-30s.wav`，可用 `E2E_AUDIO` 覆盖
- `editor-e2e.mjs` 默认使用已完成项目 `05482624`，可用 `E2E_PROJECT` 覆盖
- 脚本里的 Chrome 路径是 macOS 默认位置，可用 `CHROME_PATH` 覆盖
- 页面地址默认 `http://127.0.0.1:5173/`，可用 `XBASS_WEB_URL` 覆盖
- `editor-e2e.mjs` 最后会写出一张 `docs/ui-editor.png` 调试图，不是 README 截图，跑完请删除
- 验证默认无头运行，不要弹出窗口、抢焦点或放声音；临时脚本放系统临时目录，不要留在仓库

## 相关文档

- [API](API.md)
- [打包说明](PACKAGING.md)
- [更新日志](changelog/)
