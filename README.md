# XBass

> 本地音频 → 贝斯四线谱 → Guitar Pro 7。全部在本机完成，不上传云端。

XBass is a local-first audio-to-bass-tab pipeline. It transcribes the bass part with
Dettato, detects tempo with Beat This!, converts MIDI to alphaTex, and renders/edits
the score in the browser before exporting Guitar Pro 7. No cloud upload, no account.

![概览](docs/ui-overview.png)

| 处理进度 | 任务日志 |
|---|---|
| ![处理进度](docs/ui-progress.png) | ![任务日志](docs/ui-log.png) |

| 编辑器 | 垃圾桶与恢复 |
|---|---|
| ![编辑器](docs/ui-editor.png) | ![垃圾桶](docs/ui-trash.png) |

---

## 当前状态

阶段：**POC + 最小编辑器 + 长音频内存保护已跑通**（2026-12-04）。

已验证：

- 30 秒真实歌曲：`Dettato → MIDI → alphaTex → .gp`，浏览器渲染、播放、改品、撤销、导出
- 6 分 34 秒完整歌曲：自动切成 30 秒分段，约 4 分 34 秒完成，内存峰值约 6.5GB
- GP7 可被 alphaTab 重新读取，四弦贝斯调弦 `G2 D2 A1 E1`
- 每个任务有独立日志；进度按真实转录窗口推进，不是假定时器
- 本地 Beat This! 检测原曲 BPM，谱面和 GP7 使用真实速度
- 深色 / 浅色主题，深色下谱纸同步变暗、音符变亮
- 12 个大调整体移调，谱面调号和音高同步更新
- 播放光标跟随，谱面自动滚动；每个小节显示编号

未完成：

- GP5 导出（PyGuitarPro）
- 音频波形与谱面联动（Wavesurfer）
- MuScriptor 质量对比（权重 gated，需要 HF token）
- 更聪明的贝斯指法（TabSampler / Fretting-Transformer）

## 功能

- **本机处理**：上传音频，后台跑 Dettato；不上传云端
- **两段式流程**：选择文件只准备任务，确认调式后点“开始转谱”才真正处理
- **真实进度**：阶段、百分比、已处理音频时长、预计剩余时间；每个节点显示耗时
- **任务日志**：全局日志 + 单任务日志，UI 内可查看/刷新/复制
- **任务管理**：逻辑删除、垃圾桶弹框恢复、清空垃圾桶物理删除
- **长音频保护**：按内存自动分段、重叠合并、MPS 缓存清理、内存看门狗
- **调式**：自动检测原调；支持 12 个大调整体移调，预览时随时切换
- **浏览器编辑**：标准谱 + 四线谱，可切换仅四线谱；点击音符改弦/改品、撤销、从该音试听
- **歌曲信息**：歌曲名和作者可编辑，随 GP7 回存
- **播放**：Logic Pro 风格走带；播放光标跟随并自动滚动；0.5–1.5x 变速
- **导出**：GP7，并把编辑后的 `.gp` 回存项目目录

## 流水线

```text
音频
  → Dettato（分轨转录，长音频自动分段）
  → MIDI
  → Beat This!（检测原曲 BPM）
  → scripts/midi_to_alphatex.py（贝斯轨选择 + DP 指法 + 调式移调）
  → alphaTex
  → alphaTab（Node）→ .gp（GP7）
  → 浏览器 alphaTab 渲染 / 编辑 / 播放 / 导出
```

长音频的分段逻辑在 `scripts/dettato_worker.py`：

- 16GB 机器默认 30 秒一段，24GB 60 秒，32GB+ 90 秒
- 相邻分段带 4–12 秒重叠，转录后按音高/起始时间去重合并
- 每段结束调用 `torch.mps.empty_cache()`
- 超过 `XBASS_MAX_WORKER_MB` 时中止任务，保护整机

## 快速开始

### 环境

- macOS（Apple Silicon 推荐，自动用 MPS）或 Linux
- Python 3.11
- Node.js 22+
- [uv](https://docs.astral.sh/uv/)
- `ffmpeg`（可选；mp3/m4a 建议安装）
- Guitar Pro 8 / alphaTab 兼容的 `.gp` 查看器（可选）

### 1. 获取第三方源码

`vendor/` 默认不提交到主仓库（见 `vendor/README.md`）。先拉取 Dettato：

```bash
mkdir -p vendor
git clone https://github.com/kobimusic/dettato vendor/dettato
# 需要和 README 记录一致时：
# git -C vendor/dettato checkout 097b0bd3061f

# 可选：MuScriptor（权重 CC BY-NC，仅非商业）
git clone https://github.com/muscriptor/muscriptor vendor/muscriptor
```

> GitHub 直连不稳定时，用 `codeload.github.com` 的 tar.gz 下载。
> 具体快照 commit 见 `vendor/README.md`。

### 2. 安装依赖

```bash
scripts/setup.sh
cp .env.example .env
```

脚本会创建根目录 `.venv`、`app/backend/.venv`，安装 Dettato / 后端 / 前端依赖。
首次运行会从 Hugging Face 下载模型权重；`.env.example` 里提供了镜像配置。

### 3. 启动

```bash
# 终端 1：后端
cd app/backend
.venv/bin/uvicorn main:app --reload --port 8000

# 终端 2：前端
cd app/web
npm run dev
# 打开 http://localhost:5173
```

也可以直接跑 CLI POC：

```bash
scripts/poc_dettato.sh data/input/your-song.wav
# -> data/output/your-song.alphatex
# -> data/output/your-song.gp
```

## 使用方式

### 浏览器

1. 打开 `http://localhost:5173`
2. 拖入或选择 `mp3 / wav / flac / m4a / aac / ogg / aiff`
3. 在流程图右侧选择调式（默认“原调（自动检测）”），点进度条左侧的“开始转谱”
4. 等待流程完成；可以展开“任务日志”看每个阶段
5. 在谱面里点击音符，在流程图右侧改弦/改品，点“应用”
6. 歌曲名、作者可直接在“乐谱信息”里修改
7. “导出 GP7”下载；编辑后的版本也会存回 `data/output/projects/<jobId>/bass.edited.gp`
8. 不需要的任务可悬停删除或拖进垃圾桶（逻辑删除）
9. 点击垃圾桶打开弹框，可恢复任务；点“清空垃圾桶”才会物理删除项目文件

### API

```bash
# 上传并创建任务
curl -F "file=@data/input/your-song.wav" http://127.0.0.1:8000/api/transcribe
# 指定目标大调（可选）
curl -F "file=@data/input/your-song.wav" -F "key=D" http://127.0.0.1:8000/api/transcribe
# -> {"jobId":"abcd1234"}

# 轮询
curl http://127.0.0.1:8000/api/jobs/abcd1234

# 任务日志
curl http://127.0.0.1:8000/api/jobs/abcd1234/log?tail=200

# 最近任务 / 垃圾桶
curl http://127.0.0.1:8000/api/jobs?limit=50
curl http://127.0.0.1:8000/api/trash

# 逻辑删除 / 恢复 / 清空垃圾桶
curl -X POST http://127.0.0.1:8000/api/projects/abcd1234/trash
curl -X POST http://127.0.0.1:8000/api/projects/abcd1234/restore
curl -X DELETE http://127.0.0.1:8000/api/trash
```

主要接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/transcribe` | 上传音频，创建任务 |
| `GET` | `/api/jobs` | 最近任务列表（不含垃圾桶） |
| `GET` | `/api/jobs/{id}` | 任务状态、阶段、进度、ETA |
| `GET` | `/api/jobs/{id}/log` | 任务日志（`tail` 可调） |
| `POST` | `/api/projects/{id}/trash` | 逻辑删除：移入垃圾桶，保留文件 |
| `POST` | `/api/projects/{id}/restore` | 从垃圾桶恢复任务 |
| `GET` | `/api/trash` | 垃圾桶列表 |
| `DELETE` | `/api/trash` | 清空垃圾桶：物理删除所有项目 |
| `GET` | `/api/projects/{id}/gp` | 下载 GP7（优先编辑版） |
| `PUT` | `/api/projects/{id}/gp` | 保存浏览器编辑后的 GP7 |
| `GET` | `/api/projects/{id}/alphatex` | alphaTex 文本 |
| `GET` | `/api/projects/{id}/midi` | MIDI |
| `DELETE` | `/api/projects/{id}` | 物理删除单个任务（运行中不可删） |
| `GET` | `/health` | 健康检查、设备、内存上限 |

## 进度、日志与长音频

### 进度

后端任务状态包含：

- `status`：`queued / running / done / error / interrupted`
- `stage` / `stageLabel`：`load / audio / transcribe / save / beat / midi / alphatex / gp7`
- `progress`：0–100，按真实阶段和转录窗口计算
- `detail`：例如“第 3/15 段 · 转录中 · 已处理 1:58 / 6:34”
- `eta`：根据当前阶段速度和剩余阶段估算
- `audioSeconds` / `audioBytes` / `peakMemoryMB`

转录阶段不是按时间假装推进：`dettato_worker.py` 统计 Dettato 实际处理了多少
音频窗口，再把窗口数映射到总进度。

### 日志

- 全局：`scripts/logs/xbass-api.log`（5MB 轮转，保留 3 份）
- 单任务：`data/output/projects/<jobId>/job.log`
- 内容：上传信息、命令、子进程输出、阶段变化、内存峰值、异常栈
- UI 的“任务日志”是模态窗口，可刷新、可复制文本，自动跟随运行中的任务

### 长音频与内存

```text
默认分段（按总内存自动选择）：
  16GB → 30s
  24GB → 60s
  32GB+ → 90s
```

分段越小越省内存，但也越容易让 Dettato 的分轨命名不稳定（比如 20 秒以下
可能把贝斯并到吉他轨）。默认 30 秒是内存和分轨质量之间的折中。
转谱脚本会优先找名字含 `bass` 的轨；找不到时按 GM 贝斯 program 或最低音轨兜底。

若仍然紧张，可以手动调小：

```bash
cd app/backend
XBASS_CHUNK_SECONDS=20 XBASS_MAX_WORKER_MB=6144 \
  .venv/bin/uvicorn main:app --port 8000
```

如果分段仍然超限，worker 会主动中止并写入错误，而不是继续拖到系统 swap。
宁可任务失败，也不让整机死机。

## 配置

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `HF_ENDPOINT` | `https://hf-mirror.com` | Hugging Face 镜像 |
| `HF_HOME` | `./.cache/huggingface` | 模型缓存目录 |
| `HF_HUB_OFFLINE` | 自动 | 权重都已缓存时自动设为 `1`，跳过联网检查 |
| `XBASS_DEVICE` | macOS `mps`，其他 `cpu` | 强制 `cpu` 可换稳定性，但会慢很多 |
| `XBASS_CHUNK_SECONDS` | 按内存自动 | 分段长度；越小越省内存、越慢 |
| `XBASS_MAX_WORKER_MB` | 内存的一半，上限 12288 | worker 内存看门狗 |
| `XBASS_JOB_TIMEOUT` | `7200` | 单任务超时（秒） |
| `XBASS_BEAT_CHECKPOINT` | 自动下载 | Beat This! 本地 checkpoint 路径 |

## 项目结构

```text
xbass/
├── app/
│   ├── backend/            FastAPI + Python 3.11
│   │   └── main.py         任务、进度、日志、垃圾桶、内存看门狗
│   └── web/                Vite + React + alphaTab
│       ├── src/App.tsx
│       ├── src/styles.css
│       └── public/         favicon + alphaTab 生成资源（font/soundfont 不提交）
├── scripts/
│   ├── dettato_worker.py   安全分段转录 + 真实进度事件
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

# 后端语法检查
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/dettato_worker.py scripts/midi_to_alphatex.py scripts/detect_tempo.py

# E2E：上传 30 秒音频 → 等完成 → 检查 alphaTab 渲染
cd app/web && node scripts/e2e.mjs

# 编辑器 E2E：载入已完成项目 → 选音符 → 改品 → 撤销 → 导出
cd app/web && E2E_PROJECT=<jobId> node scripts/editor-e2e.mjs
```

E2E 需要先启动后端和前端，并准备本地测试素材：

- `e2e.mjs` 默认读取 `data/input/norwegian-wood-30s.wav`（可用 `E2E_AUDIO` 覆盖）
- `editor-e2e.mjs` 默认使用已完成项目 `05482624`（可用 `E2E_PROJECT` 覆盖）
- 两个脚本里的 Chrome 路径是 macOS 默认安装位置，其他平台需要改 `CHROME` 常量
- 仓库不提交音频和 `data/output/` 产物，所以新克隆的仓库要先跑一次 POC
- 纯前端样式/布局改动只需 `typecheck + build`，不必跑 Playwright；涉及转录、播放、
  alphaTab、文件接口或任务流程时才跑 E2E

## 已知限制

1. BPM 由本地 Beat This! 检测；弱节奏、变速或无鼓点的歌曲可能偏差（首次使用需下载约 77 MB 权重）
2. 指法是简单 DP（低把位优先 + 减少换把），不是最优演奏指法
3. 只处理 4/4、16 分网格；三连音/摇摆未处理
4. 只导出 GP7；GP5 未接
5. Dettato 输出的是 performance MIDI，不做量化
6. 长音频分段会带来轻微的分段边界差异；目前用重叠 + 去重减小影响
7. 浏览器暂不支持拖动循环和波形同步

## 许可与致谢

本项目代码使用 **MIT License**，见根目录 `LICENSE`。

第三方组件遵循各自许可：

- Dettato：**Apache-2.0（代码 + 权重）**，可商用
- alphaTab：MPL-2.0
- Beat This! 及模型权重：遵循上游许可
- MuScriptor（可选）：代码 MIT / **权重 CC BY-NC 4.0**，仅非商业
- Bravura 字体：SIL OFL；soundfont 许可见生成目录内的 LICENSE

感谢 [kobimusic/dettato](https://github.com/kobimusic/dettato)、
[alphaTab](https://www.alphatab.net/)、
[Guitar Pro](https://www.guitar-pro.com/) 以及所有开源音频转录项目。

> 仓库不提交受版权保护的音频；`data/input/` 和 `data/output/` 默认被忽略。
> 请只处理你有权使用的音频。
