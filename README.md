# XBass

> 本地音频 → 贝斯四线谱 → Guitar Pro 7。全部在本机完成，不上传云端。

XBass 是本地优先的音频转贝斯谱工具：用 Dettato 转录贝斯，Beat This! 检测速度，
MIDI 转 alphaTex，在浏览器里渲染、编辑后导出 Guitar Pro 7。不需要账号，音频不出本机。

[中文](README.md) | [English](README.en.md)

![概览](docs/ui-overview.png)

| 处理进度 | 任务日志 |
|---|---|
| ![处理进度](docs/ui-progress.png) | ![任务日志](docs/ui-log.png) |

| 编辑器 | 垃圾桶与恢复 |
|---|---|
| ![编辑器](docs/ui-editor.png) | ![垃圾桶](docs/ui-trash.png) |

## 功能

- **本机处理**：上传音频后后台跑 Demucs + Dettato，音频不上传云端
- **先分轨再转录**：把混音拆成鼓/贝斯/人声/其他，只转录贝斯轨，结果页可逐轨试听
- **已有贝斯轨**：已经用 Demucs/UVR/Moises 分好轨的，可直接上传贝斯轨跳过分轨（BPM 只能用贝斯轨检测，界面会提示准确度可能下降）
- **两段式流程**：选文件只准备任务，确认调式后点「开始转谱」才真正处理
- **五段流程栏**：分轨 → 转录 → 检测 BPM → 指法转谱 → 生成 GP 文件，逐节点显示耗时与状态，另有全局/单任务日志和垃圾桶恢复
- **长音频保护**：按内存自动分段、重叠合并、MPS 缓存清理、内存看门狗
- **调式**：自动检测原调（大调/小调）；支持 12 大调 + 12 小调整体移调
- **浏览器编辑与播放**：标准谱 + 四线谱切换，点击音符改弦/改品、撤销、从该音试听；Logic Pro 风格走带，光标跟随，0.5–2x 变速
- **导出**：GP7 与 PDF；编辑后的 `.gp` 回存项目目录
- **MCP 接入**：通过独立 `xbass-mcp` 让 AI 客户端（WorkBuddy、Claude 等）调用本机 XBass 转谱

## 流水线

```text
音频
  → Demucs（分轨：drums / bass / vocals / other，默认 htdemucs）
  → bass.wav
  → Dettato（只转录贝斯轨，跳过 grouper/drums，长音频自动分段）
  → MIDI
  → Beat This!（检测原曲 BPM，用原曲而不是贝斯轨）
     · 上传已有贝斯轨时跳过分轨，BPM 只能用贝斯轨检测
  → scripts/midi_to_alphatex.py（拍点/小节线对齐 + 跨小节 tie + DP 指法 + 调式移调）
  → alphaTex
  → alphaTab（Node）→ .gp（GP7）
  → 浏览器 alphaTab 渲染 / 编辑 / 播放 / 导出
```

分轨（`scripts/separate_worker.py`）：

- 只做一次 Demucs 推理，`bass.wav` 给 Dettato，其余三轨压成 192 kbps MP3 试听
- 固定 `htdemucs`（旧的 `htdemucs_ft` 约慢 11 倍且收益不明显，已删除）
- MPS 失败自动回退 CPU；分轨整体失败时按 `XBASS_SEPARATE_FALLBACK` 回退整首混音转录，并在结果页提示

转录（`scripts/dettato_worker.py`）：

- 16GB 机器 30 秒一段，24GB 60 秒，32GB+ 90 秒；相邻分段重叠 4–12 秒后按音高/起始时间去重合并
- 超过 `XBASS_MAX_WORKER_MB` 主动中止任务，保护整机

## 快速开始

### 环境

- macOS（Apple Silicon 推荐，自动用 MPS）或 Linux
- Python 3.11、Node.js 22+、[uv](https://docs.astral.sh/uv/)
- `ffmpeg`（m4a/aac 必需；mp3/wav/flac 不装也能用）
- Guitar Pro 8 / alphaTab 兼容的 `.gp` 查看器（可选）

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

### 启动

日常使用推荐 app 模式（只有一个端口）。改前端时要热更新，用开发模式：

```bash
# 开发模式：后端 + Vite，一条命令，端口自动收敛
.venv/bin/python scripts/dev.py

# 只看端口占用 / 停止 / 强制重启
.venv/bin/python scripts/dev.py --status
.venv/bin/python scripts/dev.py --stop
.venv/bin/python scripts/dev.py --restart
# 打开 http://localhost:5173
```

- 后端会在 8000/8001/8002 里选一个没被别的 XBass 占用的端口（安装版常驻 8000 时用 8001），
  并通过 `XBASS_API` 告诉 Vite 代理到哪，不会再出现"Vite 连到安装版"的错乱；
- 两个进程的 pid 记录在 `.cache/xbass-dev/server.json`，日志在 `.cache/xbass-dev/*.log`；
- `--status` 是只读的，能看出每个端口属于本仓库还是别的安装；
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

- 自动选空闲端口（8000 → 8001 → 8002），等 `/api/health` 就绪后再开窗口；
- 优先使用 Chrome / Edge / Chromium 的 `--app` 模式，没有则退回默认浏览器；
- 再次运行会复用同版本的后端；检测到同目录旧版本会先停止再重启，避免打开旧界面；
- 关闭窗口不会结束后台服务；需要结束时用 `--stop`（有任务运行时会拒绝）；
- `--dry-run` 只打印将要执行的命令；`--stop` 按端口定位本安装的后端，
  状态文件丢失也能停（有任务运行时拒绝，加 `--force` 强制）。

构建过 `dist` 之后，也可以直接访问 `http://127.0.0.1:8000/`；
开发时仍用上面的 `scripts/dev.py`（Vite `:5173` + `/api` 代理到实际后端端口）。

端口约定：正式使用时整个应用只占 **一个** 端口；只有开发模式才会多一个 Vite
`:5173`（热更新用），它由 `scripts/dev.py` 统一管理。

给自己或他人分发安装包（macOS arm64 / Windows x64）见
[`docs/PACKAGING.md`](docs/PACKAGING.md)。默认是 **slim 包**：首次启动在网页里
下载推理引擎、模型、Node 和 ffmpeg，之后离线使用：

```bash
# Gitee 发布：单产物 36–69MB
.venv/bin/python scripts/release.py --target mac-arm64 --formats dmg
.venv/bin/python scripts/release.py --target win-x64 --formats zip

# 完整离线包（不下载组件，体积大，放外部存储）
.venv/bin/python scripts/release.py --variant offline --target mac-arm64 --formats zip,dmg
```

当前版本的更新内容和验证记录见
[`docs/releases/V1.0.3.md`](docs/releases/V1.0.3.md)。

也可以直接跑 CLI 全流程：

```bash
scripts/poc_dettato.sh data/input/your-song.wav
# -> data/output/your-song.alphatex
# -> data/output/your-song.gp
```

## 使用方式

### 浏览器

1. 打开 `http://localhost:5173`，拖入或选择音频（mp3 / wav / flac / m4a / aac / ogg / aiff）
2. 在流程图右侧选择调式（默认「原调（自动检测）」），点「开始转谱」
3. 等待流程完成；需要排查时可展开「任务日志」
4. 点击谱面音符，在流程图右侧改弦/改品后应用；歌曲名、作者可在「乐谱信息」里修改
5. 「导出」菜单下载 `.gp` 或 `.pdf`，编辑版本同时存回 `data/output/projects/<jobId>/bass.edited.gp`
6. 任务可悬停删除或拖进垃圾桶（逻辑删除）；垃圾桶弹框里可恢复，「清空垃圾桶」才物理删除

### API

```bash
# 上传并创建任务（自动分轨）
curl -F "file=@data/input/your-song.wav" http://127.0.0.1:8000/api/transcribe
# -> {"jobId":"your-song.wav"}（项目文件夹名，取自上传文件名）

# 轮询任务状态
curl http://127.0.0.1:8000/api/jobs/your-song.wav
```

主要接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/transcribe` | 上传音频，创建任务（自动分轨）；可选表单字段 `title` / `artist` / `source_url` |
| `POST` | `/api/transcribe/bass` | 上传已分好的贝斯轨，跳过 Demucs；同样支持 `title` / `artist` / `source_url` |
| `GET` | `/api/jobs` | 最近任务列表（不含垃圾桶） |
| `GET` | `/api/jobs/{id}` | 任务状态、阶段、进度、ETA |
| `GET` | `/api/jobs/{id}/log` | 任务日志（`tail` 可调） |
| `POST` | `/api/jobs/{id}/cancel` | 取消排队中/运行中的任务（终态 `cancelled`） |
| `POST` | `/api/projects/{id}/trash` | 逻辑删除：移入垃圾桶，保留文件 |
| `POST` | `/api/projects/{id}/restore` | 从垃圾桶恢复任务 |
| `GET` | `/api/trash` | 垃圾桶列表 |
| `DELETE` | `/api/trash` | 清空垃圾桶：物理删除所有项目 |
| `GET` | `/api/projects/{id}/gp` | 下载 GP7（优先编辑版） |
| `PUT` | `/api/projects/{id}/gp` | 保存浏览器编辑后的 GP7 |
| `GET` | `/api/projects/{id}/alphatex` | alphaTex 文本 |
| `GET` | `/api/projects/{id}/midi` | MIDI |
| `DELETE` | `/api/projects/{id}` | 物理删除单个任务（运行中不可删） |
| `GET` | `/api/setup/status` | 首次启动组件状态 / 可选 profile |
| `POST` | `/api/setup/start` | 开始下载并安装组件（`?profile=cpu|cuda|mps`） |
| `POST` | `/api/setup/cancel` | 取消当前安装 |
| `GET` | `/api/setup/log` | 组件安装日志 |
| `GET` | `/health` | 健康检查、设备、内存上限 |

### MCP（AI 客户端接入）

[MCP（Model Context Protocol）](https://modelcontextprotocol.io) 是让 AI 客户端调用外部工具的协议。
[`xbass-mcp`](https://gitee.com/kevin95/xbass-mcp) 是独立的 Node.js MCP 服务，负责把 AI 客户端和本机
XBass 后端接起来：AI 客户端自己获取音频，把本地文件交给 XBass 转谱，再通过工具取回 GP / alphaTex / MIDI。
它只通过 HTTP 调用本机后端接口，不复制流水线、不需要 Python 环境，音频仍在本机处理，不会上传云端。

> 使用前先启动 XBass（桌面版或开发服务均可），并准备 Node.js ≥ 18.17 和 Git。目前只发布在 Gitee，
> 尚未发布到 npm，不要使用 `npx xbass-mcp`。

快速安装：

```bash
git clone https://gitee.com/kevin95/xbass-mcp.git
cd xbass-mcp
npm install
npm run build

node dist/index.js doctor   # 检查 XBass 后端是否可达
node dist/index.js init     # 输出 MCP 客户端配置片段
```

`init` 会输出类似下面的 JSON（使用本机 Node 绝对路径和构建后的 `dist/index.js`；检测到运行中的
XBass 时自动带上 `XBASS_API`）：

```json
{
  "mcpServers": {
    "xbass": {
      "command": "/usr/local/bin/node",
      "args": ["/path/to/xbass-mcp/dist/index.js"],
      "env": { "XBASS_API": "http://127.0.0.1:8000" }
    }
  }
}
```

把 JSON 合并到 AI 客户端的 MCP 配置（如 WorkBuddy 的 `~/.workbuddy/mcp.json`，Windows 为
`%USERPROFILE%\.workbuddy\mcp.json`；Claude 等客户端用各自的配置入口），重启或刷新客户端并启用
`xbass` 服务。未写 `XBASS_API` 时，`xbass-mcp` 会自动读取启动器状态文件并尝试常见端口；
后端端口不固定时手动指定即可（`XBASS_API=http://127.0.0.1:<端口>`）。

MCP 提供这些工具：`xbass_transcribe`（提交本地音频）、`xbass_wait`（等待完成）、
`xbass_artifacts`（取 GP / alphaTex / MIDI 路径与质量信息）、`xbass_job` / `xbass_log` /
`xbass_cancel` / `xbass_projects`，以及 `xbass_doctor`。典型流程是
`xbass_transcribe → xbass_wait → xbass_artifacts`。其中 `xbass_artifacts` 会返回 `quality`
（`ok` / `low` / `empty` / `unknown`）和 `warnings`，空谱通常意味着拿到的音频版本不对，应让 AI
先向你展示这些提示。完整工具说明见
[xbass-mcp README](https://gitee.com/kevin95/xbass-mcp#tools)。

## 配置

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
| `XBASS_HOME` | 未设置 | 设置后进入打包模式，组件/模型/作品都放该目录 |
| `XBASS_COMPONENT_PROFILE` | 自动 | 强制首次安装使用 `mps` / `cpu` / `cuda` |
| `XBASS_PIP_INDEX` | 中科大 PyPI | 组件安装使用的 Python 镜像（默认依次为清华/华为/腾讯/阿里云/pypi.org） |
| `XBASS_NODE` / `XBASS_FFMPEG` | `XBASS_HOME/bin` | 覆盖首次下载的 Node / ffmpeg 路径 |

## 项目结构

```text
xbass/
├── app/
│   ├── backend/            FastAPI + Python 3.11
│   │   └── main.py         任务、进度、日志、垃圾桶、内存看门狗
│   └── web/                Vite + React + alphaTab
│       ├── src/App.tsx
│       ├── src/Setup.tsx    首次启动组件安装向导
│       ├── src/styles.css
│       └── public/         favicon + alphaTab 生成资源（font/soundfont 不提交）
├── scripts/
│   ├── separate_worker.py  Demucs 分轨 + 真实进度事件
│   ├── dettato_worker.py   安全分段转录 + 真实进度事件
│   ├── components.py       首次启动组件清单 / 下载 / 校验
│   ├── release.py          slim / offline 分发包构建
│   ├── detect_tempo.py     Beat This! BPM 检测
│   ├── midi_to_alphatex.py MIDI → alphaTex + 指法 + 移调
│   ├── poc_dettato.sh      CLI 全流程
│   └── logs/               本地日志（不提交）
├── data/
│   ├── input/              上传音频（不提交）
│   └── output/             产物与 job.json/job.log（不提交）
├── docs/                   设计、POC、截图
├── vendor/                 第三方源码（不提交）
├── AGENTS.md               给后续开发会话的仓库说明
├── LICENSE                 MIT
├── .env.example
└── README.md
```

## 开发与测试

```bash
# 前端类型检查 / 构建
cd app/web && npm run typecheck && npm run build

# 后端与脚本语法检查
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/separate_worker.py scripts/dettato_worker.py scripts/midi_to_alphatex.py scripts/detect_tempo.py
```

E2E 需要前后端都已启动，并准备本地测试素材：

```bash
cd app/web && node scripts/e2e.mjs                        # 上传 30 秒音频 → 等完成 → 检查渲染
cd app/web && E2E_PROJECT=<项目文件夹名> node scripts/editor-e2e.mjs  # 载入已完成任务 → 改品 → 撤销 → 导出
```

- `e2e.mjs` 默认读取 `data/input/norwegian-wood-30s.wav`，可用 `E2E_AUDIO` 覆盖
- `editor-e2e.mjs` 默认使用已完成项目 `05482624`，可用 `E2E_PROJECT` 覆盖
- 脚本里的 Chrome 路径是 macOS 默认位置，其他平台需改 `CHROME` 常量
- 纯前端样式/布局改动只需 `typecheck + build`；涉及转录、播放、alphaTab、文件接口或任务流程时才跑 E2E

## 已知限制

1. BPM 由本地 Beat This! 检测，弱节奏、变速或无鼓点的歌曲可能偏差；已有贝斯轨模式容易测出双倍速
2. 指法是 DP 近似（低把位优先 + 减少换把），不是最优演奏指法；只处理 4/4、16 分网格，三连音/摇摆未处理
3. 只导出 GP7，GP5 未接
4. 长音频分段和分轨回退都可能带来边界差异或多余泛音；每个项目多占约 70 MB（bass.wav + 三轨 MP3）
5. 浏览器暂不支持拖动循环和波形同步

## 许可与致谢

本项目代码使用 **MIT License**，见根目录 `LICENSE`。第三方组件遵循各自许可：

- Dettato：**Apache-2.0（代码 + 权重）**，可商用
- Demucs：代码 MIT；权重与训练数据条款商用前需自行确认
- alphaTab：MPL-2.0
- Beat This! 及模型权重：遵循上游许可
- Bravura 字体：SIL OFL；soundfont 许可见生成目录内的 LICENSE

感谢 [kobimusic/dettato](https://github.com/kobimusic/dettato)、
[Demucs](https://github.com/facebookresearch/demucs)、
[alphaTab](https://www.alphatab.net/)、
[Guitar Pro](https://www.guitar-pro.com/) 以及所有开源音频转录项目。

> 仓库不提交受版权保护的音频；`data/input/` 和 `data/output/` 默认被忽略，请只处理你有权使用的音频。
