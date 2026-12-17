# XDrumer

> 本地音频 → 鼓谱 → Guitar Pro 7 / PDF。全部在本机完成，不上传云端。

XDrumer 是本地优先的音频转鼓谱工具：用 Demucs 分离出鼓轨，Dettato 鼓模型识别鼓点，
Beat This! 在原曲上检测 BPM，把鼓点量化并排成出版级双声部鼓谱（alphaTex），
在浏览器里只读预览和播放，并导出 Guitar Pro 7（`.gp`）或 PDF。无需账号，音频不会离开本机。

[中文](README.md) | [English](README.en.md)

## 特性

- **本机处理**：上传后分轨、鼓点识别、测速和记谱都在后台本机完成，音频不上传
- **专注鼓谱**：只保留一条鼓谱流程——分轨 → 鼓点识别 → 检测 BPM → 鼓谱记谱 → 生成 GP 文件
- **出版级鼓谱记谱**：五线谱 + 中性谱号、4/4、16 分网格；上声部（踩镲/镲片/军鼓/通鼓等）
  符干朝上，下声部（底鼓/踩镲踏板）符干朝下；同拍多鼓件写和弦，两声部各自有时值和休止，
  按拍连梁；空小节为全小节休止；每行 4 小节、小节号、标题/作者/速度齐全。
  不根据模型置信度自动添加重音、力度或装饰音
- **分轨失败明确报错**：鼓谱只依赖鼓轨，所以分轨失败时任务直接失败并提示原因，不回退整首混音
- **分轨试听**：展示原曲与分离出的鼓轨/贝斯/人声/其他 5 条轨道，可调音量/静音/隐藏、切换波形轨并与谱面联动
- **标准套鼓谱面**：只记标准套鼓（底鼓/军鼓/踩镲/通鼓/镲片）；Dettato 误检的铃鼓、
  Cabasa、Maraca、Shaker 等辅助打击乐直接丢弃并写入统计，不挤入谱面
- **4 套鼓组音色**：内置 Standard / Room / Jazz / Brush，按鼓点密度、力度和鼓件占比自动推荐，
  也可在设置里手动切换试听音色
- **只读浏览器体验**：alphaTab 渲染与播放、循环、0.5–2x 变速、节拍器、预备拍；
  可修改歌曲名/作者并随 GP 保存，鼓谱本身保持只读
- **导出**：GP7 和 A4 分页 PDF；修改后的 GP 回存为 `drums.edited.gp`
- **长音频保护**：按可用内存自动分段识别、重叠去重、MPS/CUDA 缓存释放和内存看门狗
- **任务管理**：五阶段进度条、任务日志、取消任务、逻辑删除与垃圾桶恢复

## 流程

```text
音频
  → Demucs 分轨（htdemucs，保留全部 4 条分轨供试听）
  → drums.wav（供 Dettato）+ drums/bass/vocals/other 192 kbps 预览 + 原曲硬链接
  → Dettato 鼓模型（长音频自动分段 + 边界去重）
  → drums.mid
  → Beat This!（在原始音频上检测 BPM / beats / downbeats）
  → scripts/drum_midi_to_alphatex.py（16 分量化 + 拍点对齐 + 双声部出版级鼓谱）
  → drums.alphatex + drums.stats.json（含推荐鼓组）
  → app/web/scripts/alphatex-to-gp7.mjs → drums.gp（GP7，写入推荐鼓组）
  → alphaTab 浏览器只读渲染 / 播放 / GP 或 PDF 导出
```

分轨（`scripts/separate_worker.py`）：

- 只做一次 Demucs 推理，产出 `stems/drums.wav`（立体声 16-bit，供转录）以及
  `drums.mp3`、`bass.mp3`、`vocals.mp3`、`other.mp3`（192 kbps 试听预览）
- 固定 `htdemucs`，MPS 报错时自动回退 CPU
- 分轨失败不会回退整首混音，任务以 `error` 结束并给出明确提示

鼓点识别（`scripts/drum_worker.py`）：

- 16GB 机器 30 秒分段、24GB 60 秒、32GB+ 90 秒；相邻分段重叠 4–12 秒并按鼓件/时间去重
- 超过 `XDRUMER_MAX_WORKER_MB` 直接中止任务，保护本机内存

记谱（`scripts/drum_midi_to_alphatex.py`）：

- 按 Beat This! 的 beats/downbeats 把鼓点量化到 4/4 的 16 分槽
- 只保留标准套鼓音高（35–53、55、57、59）；GM 35/36（底鼓）与 44（踩镲踏板）归下声部，
  其余套鼓归上声部；54/56/58 与 60–87 等辅助打击乐丢弃并计入 `droppedAuxiliary`，
  原始 MIDI 与 `drums.stats.json` 的丢弃分布保持可查
- 根据鼓点密度、平均力度、底鼓/军鼓/叮叮镲占比推荐 `standard` / `room` / `jazz` / `brush`，
  写入 `drumKit`；其中叮叮镲占比高且底鼓克制偏 Jazz，力度轻柔且稀疏偏 Brush，
  密集且底鼓/军鼓突出偏 Room，其余 Standard
- alphaTab / GP7 使用内置默认鼓件 articulation 表，和弦、附点、休止、连梁由 alphaTex
  声部语法生成；默认隐藏力度记号，不推断额外演奏法

## 快速开始

### 环境要求

- macOS（Apple Silicon 推荐，自动使用 MPS）、Linux 或 Windows
- Python 3.11、Node.js 22+、[uv](https://docs.astral.sh/uv/)
- `ffmpeg`（m4a/aac 等容器必需；mp3/wav/flac 可选）
- Guitar Pro 8 或任意兼容 `.gp` 的 alphaTab 查看器（可选）

### 安装

`vendor/` 默认不提交，先拉取第三方源码（固定 commit 见 `vendor/README.md`）：

```bash
mkdir -p vendor
git clone https://github.com/kobimusic/dettato vendor/dettato

scripts/setup.sh
cp .env.example .env
```

`setup.sh` 会创建根目录 `.venv` 和 `app/backend/.venv`，安装 Dettato、Demucs、Beat This!、
后端和前端依赖。首次运行时会从模型缓存或网络获取权重，镜像设置见 `.env.example`。

### 启动

日常使用推荐应用模式（只占一个端口）；改前端时用开发模式：

```bash
# 开发模式：一条命令启停后端 + Vite，端口自动收敛
.venv/bin/python scripts/dev.py

# 只读查看端口 / 停止 / 重启
.venv/bin/python scripts/dev.py --status
.venv/bin/python scripts/dev.py --stop
.venv/bin/python scripts/dev.py --restart
# 打开 http://localhost:6173
```

- 后端在 9000/9001/9002 里选一个没被别的 XDrumer 占用的端口（与 XBass 的 8000 段隔离），
  并通过 `XDRUMER_API` 告诉 Vite 代理到哪
- 两个进程的 pid 记录在 `.cache/xdrumer-dev/server.json`，日志在 `.cache/xdrumer-dev/*.log`
- `--status` 只读，能看出每个端口属于本仓库还是别的安装
- 想手动开两个终端也可以，Vite 的 `/api` 默认指向 `127.0.0.1:9000`：

```bash
# 终端 1
cd app/backend && .venv/bin/uvicorn main:app --reload --port 9000
# 终端 2（后端端口不是 9000 时用 XDRUMER_API 指过去）
cd app/web && XDRUMER_API=http://127.0.0.1:9000 npm run dev
```

### 应用模式（独立窗口，无地址栏）

先构建一次前端，之后后端直接托管 `app/web/dist`：

```bash
cd app/web && npm run build && cd ../..
.venv/bin/python scripts/launch_app.py
```

- 自动选空闲端口（9000 → 9001 → 9002），等 `/api/health` 就绪后再开窗口
- 优先使用 Chrome / Edge / Chromium 的 `--app` 模式，没有则退回默认浏览器
- 再次运行会复用同版本后端；检测到同目录旧版本会先停止再重启
- 关闭窗口不会结束后台服务；需要结束时用 `--stop`（有任务运行时会拒绝）
- `--dry-run` 只打印将要执行的命令；`--stop` 按端口定位本安装的后端，
  状态文件丢失也能停（有任务运行时拒绝，加 `--force` 强制）

端口约定：XBass 安装版使用 8000–8002；XDrumer 使用独立端口段（应用模式后端 9000–9002，开发模式后端同为 9000–9002 并额外运行 Vite `:6173`），互不占用。

分发安装包（macOS arm64 / Windows x64）见 [`docs/PACKAGING.md`](docs/PACKAGING.md)。
默认 **slim 包**首次启动在网页里下载推理引擎、模型、Node 和 ffmpeg，之后离线使用：

```bash
# Gitee 发布：单产物 36–69MB
.venv/bin/python scripts/release.py --target mac-arm64 --formats dmg
.venv/bin/python scripts/release.py --target win-x64 --formats zip

# 完整离线包（不下载组件，体积大，放外部存储）
.venv/bin/python scripts/release.py --variant offline --target mac-arm64 --formats zip,dmg
```

### 手动分步 CLI

```bash
# 1. 分轨（产出 drums.wav + drums.mp3 + separation.json）
.venv/bin/python scripts/separate_worker.py data/input/song.wav --out data/output/kits --model htdemucs

# 2. 鼓点识别（产出 drums.mid + drums.json）
.venv/bin/python scripts/drum_worker.py data/output/kits/drums.wav --out data/output/drum_work --device mps

# 3. 原曲测速（产出 tempo.json）
.venv/bin/python scripts/detect_tempo.py data/input/song.wav -o data/output/tempo.json

# 4. 鼓 MIDI → 出版级 alphaTex（可选 --stats-json 输出统计）
.venv/bin/python scripts/drum_midi_to_alphatex.py data/output/drum_work/drums.mid \
  -o data/output/drums.alphatex --title "Song" --artist "Artist" \
  --bpm 120 --tempo-json data/output/tempo.json --stats-json data/output/drums.stats.json

# 5. alphaTex → GP7（从 app/web 运行）
cd app/web
npm run gp7 -- ../../data/output/drums.alphatex ../../data/output/drums.gp
```

## 使用方式

### 浏览器

1. 打开 `http://localhost:6173`，拖入或选择音频（mp3 / wav / flac / m4a / aac / ogg / aiff / webm 等）
2. 点击「开始转谱」，等待五个阶段完成；需要排查时可展开「任务日志」
3. 完成后可在「乐谱信息」修改歌曲名 / 作者，在「设置」里调分轨试听与谱面联动
4. 顶部走带栏支持播放/暂停、循环、速度（0.5/0.75/1/1.25/1.5/1.75/2）、节拍器、预备拍
5. 「导出」菜单下载 `.gp` 或 `.pdf`；歌曲名/作者修改会随编辑版 GP 存回
   `data/output/projects/<jobId>/drums.edited.gp`
6. 任务可悬停删除或拖进垃圾桶（逻辑删除）；垃圾桶弹框里可恢复，「清空垃圾桶」才物理删除

鼓谱只读，不支持改弦/改品/移调；旧 XBass 项目与本版本不兼容。

### API

```bash
# 上传并创建任务（自动分轨）
curl -F "file=@data/input/your-song.wav" http://127.0.0.1:9000/api/transcribe
# -> {"jobId":"your-song.wav"}（项目文件夹名，取自上传文件名）

# 轮询任务状态
curl http://127.0.0.1:9000/api/jobs/your-song.wav
```

主要接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/transcribe` | 上传音频并创建任务；可选表单字段 `title` / `artist` / `source_url` |
| `GET` | `/api/jobs` | 最近任务列表（不含垃圾桶） |
| `GET` | `/api/jobs/{id}` | 任务状态、阶段、进度、ETA、结果摘要 |
| `GET` | `/api/jobs/{id}/log` | 任务日志（`tail` 可调） |
| `POST` | `/api/jobs/{id}/cancel` | 取消排队中/运行中的任务（终态 `cancelled`） |
| `POST` | `/api/projects/{id}/trash` | 逻辑删除：移入垃圾桶，保留文件 |
| `POST` | `/api/projects/{id}/restore` | 从垃圾桶恢复任务 |
| `GET` | `/api/trash` | 垃圾桶列表 |
| `DELETE` | `/api/trash` | 清空垃圾桶：物理删除所有逻辑删除项目 |
| `GET` | `/api/projects/{id}/gp` | 下载 GP7（优先 `drums.edited.gp`） |
| `PUT` | `/api/projects/{id}/gp` | 保存浏览器修改过的 GP7（歌名/作者） |
| `GET` | `/api/projects/{id}/alphatex` | alphaTex 文本 |
| `GET` | `/api/projects/{id}/midi` | 鼓 MIDI |
| `GET` | `/api/projects/{id}/stats` | 鼓谱统计（鼓点/小节/鼓件分布/丢弃数等） |
| `PUT` | `/api/projects/{id}/meta` | 保存歌曲名 / 作者 |
| `GET` | `/api/projects/{id}/stems` | 可试听音轨（`original` / `drums` / `bass` / `vocals` / `other`） |
| `GET` | `/api/projects/{id}/stems/{name}` | 试听音频（支持 Range） |
| `POST` | `/api/projects/{id}/reveal` | 在系统文件管理器中打开分轨目录 |
| `GET` | `/api/projects/{id}` | 项目文件列表 |
| `DELETE` | `/api/projects/{id}` | 物理删除单个任务（运行中不可删） |
| `GET` | `/api/setup/status` | 首次启动组件状态 / 可选 profile |
| `POST` | `/api/setup/start` | 开始下载并安装组件（`?profile=cpu|cuda|mps`） |
| `POST` | `/api/setup/cancel` | 取消当前安装 |
| `GET` | `/api/setup/log` | 组件安装日志 |
| `GET` | `/api/health` | 健康检查、版本、设备、内存上限 |

## 配置

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `HF_ENDPOINT` | `https://hf-mirror.com` | Hugging Face 镜像 |
| `HF_HOME` | `./.cache/huggingface` | 模型缓存目录 |
| `HF_HUB_OFFLINE` | 自动 | 权重都已缓存时自动设为 `1`，跳过联网检查 |
| `XDRUMER_DEVICE` | macOS `mps`，其他 `cpu` | 强制 `cpu` 可换稳定性，但会慢很多 |
| `XDRUMER_DRUM_CHUNK_SECONDS` | 按内存自动 | 鼓点识别分段长度（默认 30/60/90 秒） |
| `XDRUMER_DRUM_CHUNK_OVERLAP_SECONDS` | 自动 | 分段重叠秒数（默认 4–12 秒） |
| `XDRUMER_MAX_WORKER_MB` | 内存的一半，上限 12288 | worker 内存看门狗 |
| `XDRUMER_JOB_TIMEOUT` | `7200` | 鼓点识别/单任务超时（秒） |
| `XDRUMER_MAX_UPLOAD_MB` | `100` | 单个上传文件上限，超限返回 413 |
| `XDRUMER_BEAT_CHECKPOINT` | 自动下载 | Beat This! 本地 checkpoint 路径 |
| `XDRUMER_BEAT_TIMEOUT` | `900` | 测速超时（秒）；失败时回退 120 BPM 网格 |
| `XDRUMER_SEPARATOR_MODEL` | `htdemucs` | 仅 `htdemucs` |
| `XDRUMER_SEPARATOR_DEVICE` | 同 `XDRUMER_DEVICE` | 分轨设备，MPS 失败自动回退 CPU |
| `XDRUMER_SEPARATOR_OVERLAP` | `0.25` | Demucs 分段重叠，越小越快 |
| `XDRUMER_SEPARATOR_SHIFTS` | `1` | Demucs 移位平均次数，>1 更慢更稳 |
| `XDRUMER_SEPARATE_TIMEOUT` | `1800` | 分轨超时（秒） |
| `XDRUMER_HOME` | 未设置 | 设置后进入打包模式，组件/模型/作品都放该目录 |
| `XDRUMER_COMPONENT_PROFILE` | 自动 | 强制首次安装使用 `mps` / `cpu` / `cuda` |
| `XDRUMER_PIP_INDEX` | 中科大 PyPI | 组件安装使用的 Python 镜像 |
| `XDRUMER_NODE` / `XDRUMER_FFMPEG` | `XDRUMER_HOME/bin` | 覆盖首次下载的 Node / ffmpeg 路径 |

## 项目结构

```text
xbass/                        仓库目录名可能仍保留旧名
├── app/
│   ├── backend/              FastAPI + Python 3.11
│   │   ├── main.py           任务、进度、日志、垃圾桶、内存看门狗
│   │   └── pyproject.toml
│   └── web/                  Vite + React + alphaTab
│       ├── src/App.tsx       只读鼓谱界面与 __xdrumerApi 测试钩子
│       ├── src/Setup.tsx     首次启动组件安装向导
│       ├── src/StemMixer.tsx 原曲 + 4 条分轨试听/混音
│       ├── src/styles.css
│       └── public/           favicon + alphaTab 生成资源（font/soundfont 不提交）
├── scripts/
│   ├── separate_worker.py    Demucs 分轨 + 真实进度事件
│   ├── drum_worker.py        Dettato 鼓模型分段识别 + 去重
│   ├── drum_midi_to_alphatex.py 出版级双声部鼓谱生成
│   ├── detect_tempo.py       Beat This! 原曲 BPM 检测
│   ├── components.py         首次启动组件清单 / 下载 / 校验
│   ├── release.py            slim / offline 分发包构建
│   ├── launch_app.py         应用模式启动器
│   ├── dev.py                开发模式启动器
│   └── logs/                 本地日志（不提交）
├── data/
│   ├── input/                上传音频（不提交）
│   └── output/               产物与 job.json/job.log（不提交）
├── docs/                     设计、历史调研、发布说明
├── vendor/                   第三方源码（不提交）
├── AGENTS.md                 给后续开发会话的仓库说明
├── LICENSE                   MIT
├── .env.example
└── README.md
```

## 任务产物

任务目录：`data/output/projects/<jobId>/`

- `job.json` / `job.log`
- `stems/drums.wav`（转录用）、`stems/drums.mp3`、`stems/bass.mp3`、`stems/vocals.mp3`、
  `stems/other.mp3`、`stems/original.<ext>`、`stems/separation.json`
- `tempo.json`
- `drums.mid`
- `drums.stats.json`（含 `composition`、`droppedAuxiliary`、`droppedPitches`、`drumKit`）
- `drums.alphatex`
- `drums.gp`
- `drums.edited.gp`（浏览器修改歌名/作者后回存）

## 开发与测试

```bash
# 前端类型检查 / 构建
cd app/web && npm run typecheck && npm run build

# 后端与脚本语法检查
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/separate_worker.py scripts/drum_worker.py \
  scripts/drum_midi_to_alphatex.py scripts/detect_tempo.py scripts/dev.py \
  scripts/launch_app.py scripts/components.py scripts/release.py
```

E2E 需要前后端都已启动，并准备本地测试素材：

```bash
cd app/web && node scripts/e2e.mjs
```

- `e2e.mjs` 默认上传 `data/input/norwegian-wood-30s.wav`，可用 `E2E_AUDIO` 覆盖
- 默认无头运行，页面地址可用 `XDRUMER_WEB_URL` 覆盖；Chrome 路径可用 `CHROME_PATH` 覆盖
- 没有单元测试；聚焦验证可用 headless Playwright 检查 DOM / `window.__xdrumerApi`，
  临时脚本放系统临时目录，不要留在仓库里
- 纯前端样式/布局改动只需 `typecheck + build`；涉及转录、播放、alphaTab、文件接口或任务流程时
  再跑对应无头验证

## 已知限制

1. 只处理 4/4、16 分网格；三连音/摇摆未处理
2. BPM 由本地 Beat This! 在原曲上检测，弱节奏、变速歌曲可能偏差；测速失败回退 120 BPM 网格
3. 只导出 GP7，GP5 未接；鼓谱只读，只支持修改歌名/作者
4. 本版不支持上传已有鼓轨，也不兼容旧 XBass 项目
5. 分轨固定本地 `htdemucs`；分轨失败直接报错，没有整首混音回退
6. 长音频分段识别可能带来轻微边界差异；分段太短或歌太安静时可能产生空谱或少量误检
7. 没有手动力度/重音/装饰音编辑，也不会根据模型置信度自动添加这些记号
8. 只记标准套鼓；辅助/拉丁打击乐（铃鼓、Cabasa、Maraca、Shaker 等）默认丢弃，不折叠到其他鼓件

## 许可与致谢

本项目代码使用 **MIT License**，见根目录 `LICENSE`。第三方组件遵循各自许可：

- Dettato：**Apache-2.0（代码 + 权重）**，可商用（使用 `kobimusic/dettato-drums` 鼓模型）
- Demucs：代码 MIT；权重与训练数据条款商用前需自行确认
- alphaTab：MPL-2.0
- Beat This! 及模型权重：遵循上游许可
- Bravura 字体：SIL OFL；soundfont 许可见生成目录内的 LICENSE

感谢 [kobimusic/dettato](https://github.com/kobimusic/dettato)、
[Demucs](https://github.com/facebookresearch/demucs)、
[alphaTab](https://www.alphatab.net/)、
[Guitar Pro](https://www.guitar-pro.com/) 以及所有开源音频转录项目。

> 仓库不提交受版权保护的音频；`data/input/` 和 `data/output/` 默认被忽略，请只处理你有权使用的音频。
