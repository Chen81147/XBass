# AGENTS.md

本文件给后续 OpenCode 会话使用。目标：少踩坑、快速验证，不要重复摸索。

## 项目概览

- XBass：本地音频 → 贝斯 MIDI → alphaTex → Guitar Pro 7。
- 前端：`app/web`（Vite + React 19 + alphaTab 1.9）。
- 后端：`app/backend/main.py`（FastAPI，负责任务编排、进度、日志、文件接口）。
- 流水线脚本：`scripts/`。
- 产物和音频都在 `data/`，已被 `.gitignore` 忽略。

## 环境（最容易踩坑）

有两套 Python venv，不要混用：

- 根目录 `.venv`：Python 3.11，装 Dettato、Beat This 和所有流水线依赖。
- `app/backend/.venv`：只装 FastAPI / uvicorn / mido / python-multipart。

后端启动后会用根目录 `.venv/bin/python` 去跑 `scripts/dettato_worker.py` 和
`scripts/midi_to_alphatex.py`。根 `.venv` 缺失时，接口能启动，但任务一定失败。

首次安装：

```bash
scripts/setup.sh
cp .env.example .env
```

`vendor/dettato` 必须存在，否则 `setup.sh` 直接退出。`vendor/` 是第三方源码，
不要修改，也不要提交。

## 启动

```bash
# 开发模式：一条命令启停后端 + Vite，端口自动收敛
.venv/bin/python scripts/dev.py
.venv/bin/python scripts/dev.py --status   # 只读：每个端口属于谁
.venv/bin/python scripts/dev.py --stop     # 只停本脚本启动的进程
.venv/bin/python scripts/dev.py --restart
# http://localhost:5173
```

`scripts/dev.py` 在 8000/8001/8002 里挑一个没被别的 XBass 占用的后端端口（安装版常驻
8000 时用 8001），通过 `XBASS_API` 传给 Vite，pid 和日志写在 `.cache/xbass-dev/`。
手动起两个终端也可以：Vite 的 `/api` 默认指向 `127.0.0.1:8000`，可用 `XBASS_API`
覆盖；`vite.config.ts` 在端口/后端不对时会打印警告。

端口约定：正式使用（`scripts/launch_app.py` / 安装包）只占 **一个** 端口，候选
8000→8001→8002；Vite `:5173` 只是开发期热更新。不要新增常驻端口，也不要把它写死。

后端在 import 时自动加载仓库根目录 `.env`；`poc_dettato.sh` 也会 source 它。
环境变量重点：

- `XBASS_DEVICE`：macOS 默认 `mps`，其他平台 `cpu`。
- `XBASS_SEPARATE`：未显式传 `separate` 的接口调用是否先分轨，默认 `1`；Web 上传固定先分轨。
- `XBASS_SEPARATOR_MODEL`：仅支持 `htdemucs`。旧的 `htdemucs_ft` 精细档已删除，
  因为实测约慢 11 倍，听感和制谱收益都不明显；接口和 worker 会把它映射回 `htdemucs`。
- `XBASS_SEPARATOR_DEVICE`：默认同 `XBASS_DEVICE`，MPS 报错自动回退 CPU。
- `XBASS_SEPARATE_FALLBACK`：分轨失败是否回退整首混音，默认 `1`。
- `XBASS_CHUNK_SECONDS`：长音频分段长度，默认按内存自动选 30/60/90 秒。
- `XBASS_MAX_WORKER_MB`：worker 内存看门狗，超限直接中止任务。
- `XBASS_JOB_TIMEOUT`：单任务超时，默认 7200 秒。
- `HF_HOME` / `HF_ENDPOINT`：模型缓存和 Hugging Face 镜像。
- 模型权重只在首次使用或缺失时联网，音频不上传：Dettato 走 HF 缓存；Demucs worker 强制
  `HF_HUB_OFFLINE=1`，缓存缺失时回退 Meta CDN（`dl.fbaipublicfiles.com`），不走 HF 配额；
  Beat This 先查本地缓存，缺失才下载。
- `XBASS_BEAT_CHECKPOINT`：Beat This! 本地 checkpoint 路径。

## 常用命令

```bash
# 应用模式：启动后端 + 独立浏览器窗口（先 npm run build 出 dist）
.venv/bin/python scripts/launch_app.py
.venv/bin/python scripts/launch_app.py --stop

# 整条 CLI 流水线（不经过 Web）
scripts/poc_dettato.sh data/input/your-song.wav

# 只跑分轨（产出 bass.wav + 三轨 MP3 + separation.json）
.venv/bin/python scripts/separate_worker.py audio.mp3 --out data/output/stems --model htdemucs

# 单独跑转录 worker（自动模式：完整 Dettato，grouper + drums）
.venv/bin/python scripts/dettato_worker.py audio.wav --out data/output/dettato

# 已经是贝斯轨时用 bass 模式：跳过 grouper/drums，只输出一个 Electric Bass 轨
.venv/bin/python scripts/dettato_worker.py stems/bass.wav --out data/output/dettato --mode bass

# MIDI -> alphaTex（--key 支持大调/小调，如 D / Am；省略则自动检测原调）
.venv/bin/python scripts/midi_to_alphatex.py bass.mid -o bass.alphatex --key D

# alphaTex -> GP7（从 app/web 运行，路径相对 app/web）
cd app/web
npm run gp7 -- ../../data/output/song.alphatex ../../data/output/song.gp
```

发布包（产物在 `dist-release/`，细节见 `docs/PACKAGING.md`）：

```bash
# 默认 slim（Gitee 发布，单产物 36–69MB）
.venv/bin/python scripts/release.py --target mac-arm64 --formats dmg
.venv/bin/python scripts/release.py --target win-x64 --formats zip
# 完整离线包（首次启动不下载组件，体积大，放外部存储）
.venv/bin/python scripts/release.py --variant offline --target mac-arm64 --formats zip,dmg
```

slim 包首次启动由网页向导调用 `scripts/components.py`，把 torch、模型、Node、
ffmpeg 下载到 `XBASS_HOME`；`/api/transcribe` 在组件 ready 前返回 409。

## 验证顺序

仓库没有 jest/pytest/eslint。按改动类型选择验证强度：

- 纯前端样式/布局：只跑 `npm run typecheck` + `npm run build`，不跑 Playwright。
- 涉及转录、播放、alphaTab、文件接口、任务流程：再跑对应的 Playwright 聚焦验证。

## 验证与交互边界（重要）

- 验证默认**无头**：Playwright 用 `headless: true` + 临时 browser context/profile，
  断言 DOM / `window.__xbassApi` / 截图即可。不要用 `headless: false`，不要弹出窗口、
  抢焦点或放声音；用户就在这台机器上工作。
- 不要使用用户的 Chrome 配置 / Cookies / 已登录会话，也不要连用户的调试端口。
- 能用非浏览器手段验证的先做：`npm run typecheck`、`npm run build`、curl 打接口、读日志。
- 需要真实听感、需要看动画，或 headless 下复现不出来时，**停下来告诉用户**，让用户自己点；
  不要擅自开可见窗口。
- 不要启动/停止/占用用户已经在跑的服务：安装版后端常驻 8000，Vite 同时只跑一个；
  不要 `kill` 不是你启动的进程。开发服务器用 `scripts/dev.py`（`--status` 只读），
  需要额外端口时选空闲端口，用完停掉。
- 自己起的临时服务、临时脚本、Playwright profile 用完即删（放系统临时目录，不要进仓库）；
  不要覆盖受版本管理的截图（如 `docs/ui-editor.png`），必要时先备份再恢复。

提交前至少跑：

```bash
cd app/web
npm run typecheck
npm run build

cd "$(git rev-parse --show-toplevel)"
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/separate_worker.py scripts/dettato_worker.py scripts/midi_to_alphatex.py scripts/detect_tempo.py scripts/dev.py scripts/launch_app.py
```

## E2E / 单点验证

Playwright 脚本需要前后端都已启动：

```bash
cd app/web
node scripts/e2e.mjs
E2E_PROJECT=<项目文件夹名> node scripts/editor-e2e.mjs
```

- `e2e.mjs` 默认上传 `data/input/norwegian-wood-30s.wav`，可用 `E2E_AUDIO` 覆盖。
- `editor-e2e.mjs` 需要一个已完成项目，默认 `05482624`，可用 `E2E_PROJECT` 覆盖。
- 两个脚本都默认无头运行，页面地址可用 `XBASS_WEB_URL` 覆盖；Chrome 路径可以用
  `CHROME_PATH` 覆盖（默认写死 macOS 的 Google Chrome）。
- `editor-e2e.mjs` 会覆盖 `docs/ui-editor.png`，跑完注意检查是否要恢复。
- 没有单元测试；需要聚焦验证时，用 Playwright 检查 DOM / `window.__xbassApi`，
  临时脚本放系统临时目录，不要留在仓库里。

## 架构与数据流

```text
上传（自动分轨，默认）
  → separate_worker.py（根 .venv，Demucs 分轨，默认 htdemucs）
  → stems/bass.wav（+ drums/vocals/other.mp3 供试听）
  → dettato_worker.py（根 .venv，只转录贝斯轨，长音频分段 + 去重 + 内存看门狗）
  → bass.mid
  → Beat This! 检测 BPM（跑原曲，不跑贝斯轨）

上传（已有贝斯轨 / inputMode = stems）
  → stems/bass.<ext>（硬链接上传文件，跳过 Demucs）
  → dettato_worker.py
  → bass.mid
  → Beat This! 检测 BPM（只有贝斯轨，跑贝斯轨）

两种模式共用后续：
  → midi_to_alphatex.py（贝斯轨选择 + DP 指法 + 调式移调）
  → bass.alphatex
  → node app/web/scripts/alphatex-to-gp7.mjs
  → bass.gp
```

任务目录：`data/output/projects/<jobId>/`

- `job.json` / `job.log`
- `stems/bass.wav`、`stems/{drums,vocals,other}.mp3`、`stems/original.<ext>`、`stems/separation.json`
- `tempo.json`
- `bass.mid`
- `bass.stats.json`（`midi_to_alphatex.py --stats-json` 的音符/小节/音域/丢音统计）
- `bass.alphatex`
- `bass.gp`
- `bass.edited.gp`（浏览器编辑后回存）

`jobId` 现在就是项目文件夹名，取自上传文件名（保留扩展名，最长前 40 个字符；
重名时追加 ` (2)` 等后缀）。旧的 8 位十六进制项目仍可读取。服务重启会把运行中的
任务标记为 `interrupted`，旧任务不能续跑，只能重新上传。

分轨失败而 `XBASS_SEPARATE_FALLBACK=1` 时，任务继续用整首混音转录，`job.json`
写 `separationFailed`，流程栏的「分轨」节点显示琥珀色的“已回退整首混音”。

同一时间只允许一个 Dettato 任务（后端有 semaphore）。分轨和转录串行，整首歌
在 M2 / 16GB 上的经验值：7 分钟歌 `htdemucs` 约 3 分 20 秒、峰值 3.2 GB。

## 外部客户端 / MCP

同级仓库 `../xbass-mcp` 是独立的 TypeScript MCP 服务，通过 HTTP 调本后端，
不复制流水线。它只接收本地文件，不负责下载歌曲。

WorkBuddy 走 stdio：配置在 `~/.workbuddy/mcp.json`（Windows 为
`%USERPROFILE%\.workbuddy\mcp.json`），条目要写绝对 Node 路径和 `XBASS_API`，
不要假设它的 PATH 与终端一致。改完配置要在 MCP 面板批准/启用；
`mcp-approvals.json` 的 key 是 `sha256(command|排序后的args|排序后的env键)::server名`。

后端为它提供的契约（改这些会破坏 MCP，`API_VERSION` 在 `main.py` 顶部）：

- `GET /api/health`：`version`、`apiVersion`、`root`、`home`、`device`、
  `setupReady`、`maxUploadMB`。MCP 用 `service == "xbass"` 验证端口。
- `POST /api/transcribe` / `/api/transcribe/bass`：除 `file`、`key`、`separate`
  外，支持可选 `title` / `artist` / `source_url` 表单字段。给了 `title` 时项目
  文件夹名用 `歌手 - 歌名`，否则仍用上传文件名。
- `POST /api/jobs/{id}/cancel`：取消排队中或运行中的任务。运行中的 worker 先
  SIGTERM，8 秒后 SIGKILL；排队中的任务立即置 `cancelled`，拿到 semaphore 后
  不再启动任何模型。终态新增 `cancelled`，`stageHistory` 标记为 `aborted`。
- `job.result` 增加质量字段（来自 `bass.stats.json`）：`notes`、`bars`、
  `droppedNotes`、`pitchLow/pitchHigh`、`pitchLowName/pitchHighName`、
  `transposeSemitones`、`sourceKey`、`keyMode`。MCP 用它们判断空谱/半首谱。
- 任务状态机最终态：`done` / `error` / `interrupted` / `cancelled`。

上传相关：

- 单文件上限 100 MB（`XBASS_MAX_UPLOAD_MB`，默认 100），超限返回 413。
- 上传白名单在 `AUDIO_MEDIA_TYPES`，包含 `webm/opus/oga/mka/mkv/wav/mp3/flac...`。
  `_TRANSCODE_SUFFIXES` 里的容器会先经 ffmpeg 转成 `analysis.wav`。yt-dlp 默认
  下载的 webm/opus 因此可直接用，不必强制转 wav。

## 非显而易见的约束

- 分发包走 `scripts/release.py` + `docs/PACKAGING.md`，产物在 `dist-release/`。
  默认 `--variant slim`：只带 Python 运行时、核心后端依赖和前端，torch/模型/Node/ffmpeg
  由 `scripts/components.py` 首次启动下载到 `XBASS_HOME`，单产物门禁 100MB；
  `--variant offline` 才内置全部组件。打包时用 `XBASS_HOME` 把 `data/`、`logs/`、
  模型缓存移到用户目录；源码开发不设置时路径不变。后端找不到根 `.venv` 时会回退
  `sys.executable`（包内解释器），`XBASS_PYTHON` / `XBASS_BIN` / `XBASS_NODE` /
  `XBASS_FFMPEG` 可显式覆盖。组件安装完成后 `_refresh_runtime()` 重新解析路径和设备，
  不需要重启后端。
- 首次启动组件向导：前端 `SetupGate`（`app/web/src/Setup.tsx`）在主界面之前调用
  `/api/setup/status|start|cancel|log`；后端用 `scripts/components.py` 下载到
  `XBASS_HOME/python|bin|models`，ready 前 `/api/transcribe*` 返回 409。
  组件状态有三处：`python_ready()`（安装标记）、`_bundled_python_ready()`（离线包）、
  `model_ready()`（用户目录或包内模型）。改这里时三处都要一起考虑。
- Windows 上有没有 N 卡只认 `nvidia-smi -L` 是否列出 `GPU 0:`（结果有缓存，
  `/api/setup/start` 会先 `refresh_gpu()`）。没有 GPU 时 CUDA 方案在向导里置灰、
  后端 `profile=cuda` 直接 400。所有子进程都要走 `components._no_window()`，
  否则 pythonw 下会不停闪 cmd 窗口。
- **pip `--target` 会强制 `ignore_installed=True`**：它完全无视目标目录里已装的包。
  torch 和 `PACKAGES_COMMON` 必须放在同一条 pip 命令里，拆成两次会把 CUDA wheel
  重新解析成索引里的 CPU wheel（2GB 白下、CUDA 静默失效）。
- Windows 包只在 macOS 上交叉构建、做过结构检查，**没有真机运行验证**；
  发布前必须在干净 Windows 10/11 x64 上跑完整流程。
- m4a/aac 等格式 libsndfile 读不了：后端会先用 ffmpeg 转 `analysis.wav` 再分轨/测速，
  原始上传保留为 `stems/original.*` 试听；任务结束会删掉 `analysis.wav`。ffmpeg 优先用
  `XBASS_FFMPEG` / 组件目录里的二进制，只有都缺失时才查系统 PATH，所以打包版不依赖全局
  ffmpeg；webm/opus（yt-dlp 默认）也走同一条转码路径。
- 后端启动时如果 `app/web/dist/index.html` 存在，会在所有 API 路由之后挂载 `/`
  托管静态文件，并对无扩展名路径回退 `index.html`（`_SPAStaticFiles`）；
  `/api/*` 和带扩展名的缺失文件仍返回 404。开发模式仍然用 Vite `:5173` + `/api` 代理，
  两者互不影响。`scripts/launch_app.py` 依赖这个 mount 打开 `--app` 独立窗口，
  状态写在 `.cache/xbass-app/server.json`，只停止自己启动的后端。
- `/api/projects/{id}/gp` 优先返回 `bass.edited.gp`，其次才是 `bass.gp`。
  浏览器里的改弦/改品、移调、歌曲名/作者修改都会回存到 `bass.edited.gp`。
- 删除分两种：
  - `POST /api/projects/{id}/trash`：逻辑删除，写 `job.json` 的 `trashed` 标记，文件保留。
  - `DELETE /api/trash`：清空垃圾桶，物理删除所有逻辑删除任务。
  - `DELETE /api/projects/{id}`：物理删除单个项目，UI 不再直接使用。
- 运行中/排队中的任务不能删除。
- 分轨试听接口：`GET /api/projects/{id}/stems` 返回可用轨道，`GET /api/projects/{id}/stems/{name}`
  走白名单（original/bass/drums/vocals/other）+ `FileResponse` Range，浏览器可拖动进度。
  没有 `stems/` 目录的旧项目返回空列表，前端隐藏试听条。
  `POST /api/projects/{id}/reveal` 在系统文件管理器中打开分轨目录 `stems/`（macOS `open`）。
  设置面板可逐轨隐藏试听卡片；隐藏轨同时静音，全部隐藏时试听条整体消失；
  「分轨试听」开关可整条隐藏试听栏。
- `stems/original.<ext>` 是指向 `data/input/` 上传文件的硬链接（失败才复制），不额外占空间。
  已有贝斯轨模式同样把上传文件硬链接成 `stems/bass.<ext>`。
- 已有贝斯轨模式：`POST /api/transcribe/bass`，`job.json` 写 `inputMode: "stems"`、
  `separate: false`、`separateModel: "uploaded"`、`bpmInput: "bass"`，`separation.source = "uploaded"`。
  「分轨」节点显示“已跳过 · 使用上传贝斯轨”，转录从 40% 开始。BPM 只能用贝斯轨检测，
  前端播放栏显示“BPM 来自贝斯轨”提示。
- 已有贝斯轨的标题会清掉 `bass / bassline / 贝斯 / 低音` 后缀（`_clean_bass_title`），
  所以 `杨乃文-推开世界的门 (贝斯)bass.wav` 的标题是 `杨乃文-推开世界的门`。
- 分轨试听和谱面播放共用扬声器：`startJob` / 播放按钮 / 试听条会互相暂停。
- 流程栏固定 5 个节点：分轨 → 转录 → 检测 BPM → 指法转谱 → 生成 GP 文件。
  旧项目没有 `separation` 时「分轨」节点显示“未分轨”；分轨失败回退时显示琥珀色警告。
- PDF 导出不是 `api.print()`：`renderScorePdf()` 在离屏 A4 布局重新渲染，按系统行分页、
  光栅化成 JPEG 后用 `jspdf` 打包，这样中文字体不会丢。`jspdf` 只在导出时动态加载。
- 前端持久化键：`xbass:lastJobId`、`xbass:theme`、`xbass:staveProfile`、`xbass:key:<jobId>`、
  `xbass:playback`（音色/节拍器/预备拍/循环/速度）、`xbass:mix:<jobId>`（分轨试听每轨音量/
  静音与当前波形轨）、`xbass:stemHidden`（隐藏的试听轨道名）、`xbass:stemBarHidden`（整条试听栏
  是否隐藏）、`xbass:stemSync`（试听联动方式 `off` / `scrub` / `follow`，默认 `follow`）、
  `xbass:sidebarCollapsed`、
  `xbass:railCollapsed`（左侧栏/上方流程与乐谱详情折叠状态）。
- 播放速度是顶部播放栏的 7 档下拉（0.5/0.75/1/1.25/1.5/1.75/2），存在 `xbass:playback`；
  读取旧值时先夹到 0.5–2 再吸附到最近档位。
- 顶部信息区右侧 `.score-card` 固定 `height: 180px`（与流程卡片一致），内部
  `.rail-section` 允许滚动并强制 `overflow-x: hidden`（`overflow-y: auto` 会把另一轴
  也算成 auto，窄窗口会冒出横向滚动条）；设置布局必须放进这个高度
  （第二行是 `分轨试听 | 分轨乐谱联动` 两列），否则卡片变高会把分轨条和谱面整体往下推。
- 分轨显示和试听栏合并成同一个下拉：面板用 `position: fixed` + 打开时按触发按钮
  `getBoundingClientRect()` 写 left/top，不能改回 `absolute`——它位于可滚动的
  `.rail-section` 里，绝对定位会被裁切并让卡片长出竖向滚动条。面板内是「试听栏」总开关、
  多选轨道和「全部显示/全部隐藏」。
- alphaTab 资源由 `@coderline/alphatab-vite` 复制到
  `app/web/public/font|soundfont`，这些目录被 gitignore，不要手写或提交。

## alphaTab 相关坑

- 点击音符需要 `core.includeNoteBounds: true`，否则 `noteMouseDown` 不触发。
- `BarNumberDisplay` 枚举没有从包顶层导出，设置小节号时用数值
  `0 = AllBars`、`1 = FirstOfSystem`、`2 = Hide`。
- 谱面颜色通过 `api.settings.display.resources` 设置，改完调用
  `updateSettings()` / `render()`；浅色主题必须重新应用，否则新谱可能保留白音符。
- `ScrollMode.OffScreen` 用于避免加载后自动滚到谱面中段；播放时仍会在光标离开视口后滚动。
- 仅四线谱/标准谱切换用 `StaveProfile.Tab` / `StaveProfile.ScoreTab`。
- alphaTex 的贝斯音色 token 必须用 `electricbassfinger` / `electricbasspick` 等有效名；
  写成 `electricbass` 会被解析成 program 0（钢琴），播放音色会完全不对。
- 分轨波形拖动会触发 `handleStemSeek`：按 `masterBars` 的时间轴把秒数换算成小节，
  用 `api.boundsLookup.findMasterBarByIndex()` 取 `realBounds`，在 `.alphaTab` 内绝对定位
  `.xbass-bar-highlight`，再用 `api.uiFacade.scrollToY()` 滚动 `.viewer`。只到小节级；
  不要改成 `api.highlightPlaybackRange()`，它会污染用户的播放区间选择。
- 试听联动由 `xbass:stemSync` 控制：`off` 不联动，`scrub` 只在拖动时定位，`follow`
  （默认）还通过 `StemMixer` 的 `onTime` 在播放时逐小节跟随。`handleStemTime` 只在小节
  索引变化时滚动，否则会在 120ms 回调里反复和用户抢滚动。
- 试听高亮是琥珀色虚线框，谱面播放光标是蓝色实心条。高亮存在时 `.alphaTab` 会加
  `has-stem-highlight`，用 CSS 把 `.at-cursor-bar` / `.at-cursor-beat` 的 opacity 置 0，
  避免同时出现两个“当前位置”；谱面开始播放时 `clearBarHighlight()` 会移除这个类。

## 已知限制

- 只处理 4/4、16 分网格；三连音/摇摆未处理。
- 指法是 DP 近似，不是最优演奏指法；没有手位/跨度硬约束。
- Dettato 输出 performance MIDI；`midi_to_alphatex.py` 会按 Beat This! 的拍点量化到
  16 分网格，并用 downbeat 对齐小节线，但不会做三连音或摇摆量化。
- 只导出 GP7，GP5 未接。
- 长音频分段会带来轻微边界差异；回退整首混音转录时，分段太短还会让 grouper 分轨命名不稳定。
- BPM 检测依赖本地 Beat This!，弱节奏或变速歌曲可能偏差。
- 已有贝斯轨模式只用贝斯轨测 BPM，容易测出双倍速（实测同一首歌贝斯轨 136 BPM、
  原曲 69.77 BPM）。当前没有自动半速校正，也没有手动 BPM 覆盖，只能提示用户。
- 分轨只有本地 `htdemucs` 一档；没有云端专用贝斯模型。

## 分轨质量升级（暂缓，用户反馈时提醒）

当前分轨固定本地 `htdemucs`，不上传音频、不需要付费。云端「精细」分轨入口刻意不在 UI/接口中提供，
因为用户付费、隐私和网络依赖问题暂不接入。曾评估过更强的方案：

1. **本地 `audio-separator` + BS-RoFormer/MDX 贝斯模型**：不上传，适合先做 A/B；
   需要额外依赖和权重，模型许可商用前要确认。
2. **云端 MVSEP API 的 MVSep Bass**（`sep_type=41`，bass SDR ~14.87）：质量最高，
   但每次上传音频、需要用户自己的 token 和额度，并且云端排队可能比本地 80 秒更慢。
3. **不要恢复 `htdemucs_ft`**：已删除，实测约慢 11 倍，听感和制谱收益都不明显。

如果用户后续说“分轨不够干净 / 贝斯听不清 / 转谱错音多”，先建议用同一首 `bass.wav`
做 A/B，再按上面的顺序评估；不要直接接云端或重新引入 `htdemucs_ft`。

## 转谱质量要点

- 分轨成功后，`dettato_worker.py` 用 `--mode bass`：跳过 grouper 和 drums，把所有
  repaired notes 作为一个 `Electric Bass` 轨，避免 grouper 把音符分到 cello/flute
  后被 `midi_to_alphatex.py` 丢弃。分轨失败回退整首混音时才用 `--mode auto`。
- `midi_to_alphatex.py` 用 `tempo.json` 的 beats/downbeats 做拍点插值和小节线对齐；
  跨小节长音用 tie 延续，不再重新起音。
- 调式检测同时支持大调和小调；alphaTex `\ks` 用 `cmajor` / `aminor` 这类 token。
  生成前的下拉仍列 12 大调 + 12 小调（此时没有可用调式）；生成后的调式下拉只列
  当前调式的 12 个调，并在选项和标题行标出原调（`job.result.sourceKey` /
  `sourceKeyMode`；旧任务在 `requestedKey` 为空时回退到 `result.key`）。
  `↺` 用于还原原调，原调属于另一个调式时也只能靠它回去。
- 移调后会先丢掉超出贝斯音域的音（低于最粗空弦、高于最高弦 + 24 品），
  不再把越界音夹到 24 品；24 品的 G4 属于合法音，会保留。
- Beat This! 的拍点从贝斯进入处才开始时（纯贝斯轨常见），`BeatGrid` 会按整小节
  把网格向前补到 0 秒，保留开头空小节，而不是把第一拍当第 1 小节。

## 不要做

- 不要同时跑多个转谱任务。
- 不要删除 `data/output/projects/` 下的用户任务，除非用户明确要求。
- 不要修改 `vendor/` 或提交 `data/`、`.cache/`、`node_modules/`。
- 不要假设 `bass.gp` 是最新版；优先看 `bass.edited.gp`。
