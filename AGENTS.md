# AGENTS.md

本文件给后续 OpenCode 会话使用。目标：少踩坑、快速验证，不要重复摸索。

## 项目概览

- **XDrumer**：本地音频 → 鼓 MIDI → 出版级双声部鼓谱 alphaTex → Guitar Pro 7 / PDF。
- 只保留一条鼓谱流程，不包含贝斯转录、调式移调、弦品编辑、已有贝斯/鼓轨上传。
- 前端：`app/web`（Vite + React 19 + alphaTab 1.9）。
- 后端：`app/backend/main.py`（FastAPI，负责任务编排、进度、日志、文件接口）。
- 流水线脚本：`scripts/`。
- 产物和音频都在 `data/`，已被 `.gitignore` 忽略。

## 环境（最容易踩坑）

有两套 Python venv，不要混用：

- 根目录 `.venv`：Python 3.11，装 Dettato（`vendor/dettato`）、Demucs、Beat This!、
  `mido`、`psutil` 和所有流水线依赖。
- `app/backend/.venv`：只装 FastAPI / uvicorn / mido / python-multipart / psutil。

后端启动后会用根目录 `.venv/bin/python` 去跑 `scripts/separate_worker.py`、
`scripts/drum_worker.py`、`scripts/detect_tempo.py` 和 `scripts/drum_midi_to_alphatex.py`。
根 `.venv` 缺失时，接口能启动，但任务一定失败。

首次安装：

```bash
scripts/setup.sh
cp .env.example .env
```

`vendor/dettato` 必须存在（`drum_worker.py` 从这里 `import dettato`），否则 `setup.sh`
直接退出。`vendor/` 是第三方源码，不要修改，也不要提交。
模型权重来自 `kobimusic/dettato-drums`、`adefossez/HTDemucs`、`MuScriptor/assets`
（Beat This! checkpoint），首次使用或缺失时联网下载（HF 镜像见环境变量）。

## 启动

```bash
# 开发模式：一条命令启停后端 + Vite，端口自动收敛
.venv/bin/python scripts/dev.py
.venv/bin/python scripts/dev.py --status   # 只读：每个端口属于谁
.venv/bin/python scripts/dev.py --stop     # 只停本脚本启动的进程
.venv/bin/python scripts/dev.py --restart
# http://localhost:6173
```

`scripts/dev.py` 在 9000/9001/9002 里挑一个没被别的 XDrumer 占用的后端端口，通过
`XDRUMER_API` 传给 Vite，pid 和日志写在 `.cache/xdrumer-dev/`。
手动起两个终端也可以：Vite 的 `/api` 默认指向 `127.0.0.1:9000`，可用 `XDRUMER_API`
覆盖；`vite.config.ts` 在端口/后端不对时会打印警告。

端口约定：XBass 安装版使用 8000–8002，不要占用；XDrumer 使用独立端口段——开发后端和
正式启动器（`scripts/launch_app.py` / 安装包）候选 9000→9001→9002，Vite `:6173` 只是
开发期热更新。`launch_app.py` 扫描列表保留 8000–8004/8765 以复用或停止旧版 XDrumer，
但 `_health` 只认 `service == "xdrumer"`，不会动 XBass。不要新增常驻端口，也不要回到 8000 段。

后端在 import 时自动加载仓库根目录 `.env`。环境变量重点：

- `XDRUMER_DEVICE`：macOS 默认 `mps`，其他平台 `cpu`。
- `XDRUMER_SEPARATOR_MODEL`：仅支持 `htdemucs`，旧 `htdemucs_ft` 已删除。
- `XDRUMER_SEPARATOR_DEVICE`：默认同 `XDRUMER_DEVICE`，MPS 报错自动回退 CPU。
- `XDRUMER_DRUM_CHUNK_SECONDS` / `XDRUMER_DRUM_CHUNK_OVERLAP_SECONDS`：鼓点识别分段长度与重叠，
  默认按内存自动选 30/60/90 秒和 4–12 秒重叠。
- `XDRUMER_MAX_WORKER_MB`：worker 内存看门狗，超限直接中止任务。
- `XDRUMER_JOB_TIMEOUT`：单任务（鼓点识别）超时，默认 7200 秒。
- `XDRUMER_BEAT_TIMEOUT`：Beat This! 超时（默认 900 秒）；测速失败会回退 120 BPM 网格并把
  阶段标为 `skipped`，任务仍继续生成鼓谱。
- `XDRUMER_SEPARATE_TIMEOUT`：分轨超时（默认 1800 秒）。
- `XDRUMER_MAX_UPLOAD_MB`：默认 100；超限返回 413。
- `HF_HOME` / `HF_ENDPOINT`：模型缓存和 Hugging Face 镜像。
- `XDRUMER_BEAT_CHECKPOINT`：Beat This! 本地 checkpoint 路径。

分轨失败**不会**回退整首混音：`run_job` 捕获异常、删除 `stems/` 并抛出
`分轨失败，无法继续生成鼓谱：...`，任务进入 `error`。

## 常用命令

```bash
# 应用模式：启动后端 + 独立浏览器窗口（先 npm run build 出 dist）
.venv/bin/python scripts/launch_app.py
.venv/bin/python scripts/launch_app.py --stop

# 只跑分轨（产出 drums.wav + drums/bass/vocals/other.mp3 + separation.json）
.venv/bin/python scripts/separate_worker.py audio.mp3 --out data/output/stems --model htdemucs

# 只跑鼓点识别（产出 drums.mid + drums.json）
.venv/bin/python scripts/drum_worker.py stems/drums.wav --out data/output/drum_work --device mps

# 原曲测速（产出 tempo.json：bpm / beats / downbeats）
.venv/bin/python scripts/detect_tempo.py audio.wav -o data/output/tempo.json

# 鼓 MIDI -> 出版级鼓谱 alphaTex
.venv/bin/python scripts/drum_midi_to_alphatex.py drums.mid -o drums.alphatex \
  --title "Song" --artist "Artist" --bpm 120 --tempo-json tempo.json \
  --stats-json drums.stats.json

# alphaTex -> GP7（从 app/web 运行，路径相对 app/web；--kit 可省略，默认 standard）
cd app/web
npm run gp7 -- ../../data/output/drums.alphatex ../../data/output/drums.gp --kit room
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
ffmpeg 下载到 `XDRUMER_HOME`；`/api/transcribe` 在组件 ready 前返回 409。

## 验证顺序

仓库没有 jest/pytest/eslint。按改动类型选择验证强度：

- 纯前端样式/布局：只跑 `npm run typecheck` + `npm run build`，不跑 Playwright。
- 涉及转录、播放、alphaTab、文件接口、任务流程：再跑对应的 headless Playwright 聚焦验证。

## 验证与交互边界（重要）

- 验证默认**无头**：Playwright 用 `headless: true` + 临时 browser context/profile，
  断言 DOM / `window.__xdrumerApi` / 截图即可。不要用 `headless: false`，不要弹出窗口、
  抢焦点或放声音；用户就在这台机器上工作。
- 不要使用用户的 Chrome 配置 / Cookies / 已登录会话，也不要连用户的调试端口。
- 能用非浏览器手段验证的先做：`npm run typecheck`、`npm run build`、curl 打接口、读日志。
- 需要真实听感、需要看动画，或 headless 下复现不出来时，**停下来告诉用户**，让用户自己点；
  不要擅自开可见窗口。
- 不要启动/停止/占用用户已经在跑的服务：XBass 安装版后端常驻 8000，Vite 同时只跑一个（XDrumer 开发用 6173）；
  不要 `kill` 不是你启动的进程。开发服务器用 `scripts/dev.py`（`--status` 只读），
  需要额外端口时选空闲端口，用完停掉。
- 自己起的临时服务、临时脚本、Playwright profile 用完即删（放系统临时目录，不要进仓库）；
  不要覆盖受版本管理的截图（如 `docs/ui-*.png`），必要时先备份再恢复。
- 自动化测试项目/上传文件在用完后清理；不要删除用户已有的 `data/output/projects/*`。

提交前至少跑：

```bash
cd app/web
npm run typecheck
npm run build

cd "$(git rev-parse --show-toplevel)"
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/separate_worker.py scripts/drum_worker.py scripts/drum_midi_to_alphatex.py scripts/detect_tempo.py scripts/dev.py scripts/launch_app.py scripts/components.py scripts/release.py
```

## E2E / 单点验证

Playwright 脚本需要前后端都已启动：

```bash
cd app/web
node scripts/e2e.mjs
```

- `e2e.mjs` 默认上传 `data/input/norwegian-wood-30s.wav`，可用 `E2E_AUDIO` 覆盖。
- 默认无头运行，页面地址可用 `XDRUMER_WEB_URL` 覆盖；Chrome 路径可以用
  `CHROME_PATH` 覆盖（默认写死 macOS 的 Google Chrome）。
- 没有单元测试；需要聚焦验证时，用 Playwright 检查 DOM / `window.__xdrumerApi`
  （开发模式下挂在 window 上），临时脚本放系统临时目录，不要留在仓库里。

## 架构与数据流

```text
上传
  → separate_worker.py（根 .venv，Demucs 分轨，默认 htdemucs）
  → stems/drums.wav + drums/bass/vocals/other.mp3 + stems/original.<ext> + separation.json
  → drum_worker.py（根 .venv，Dettato 鼓模型，长音频分段 + 去重 + 内存看门狗）
  → drums.mid
  → detect_tempo.py（Beat This! 在原曲上检测 BPM / beats / downbeats）
  → tempo.json
  → drum_midi_to_alphatex.py（16 分量化 + 拍点对齐 + 双声部出版级鼓谱）
  → drums.alphatex + drums.stats.json
  → node app/web/scripts/alphatex-to-gp7.mjs --kit <recommended>
  → drums.gp
```

任务目录：`data/output/projects/<jobId>/`

- `job.json` / `job.log`
- `stems/drums.wav`（立体声 16-bit，转录用）、`stems/drums.mp3`、`stems/bass.mp3`、
  `stems/vocals.mp3`、`stems/other.mp3`、`stems/original.<ext>`、`stems/separation.json`
- `tempo.json`（若测速失败可能没有）
- `drums.mid`
- `drums.stats.json`（鼓点/小节/鼓件分布/丢弃统计/`composition`/`droppedAuxiliary`/
  `droppedPitches`/`drumKit`/`empty`）
- `drums.alphatex`
- `drums.gp`
- `drums.edited.gp`（浏览器修改歌名/作者后回存）

`jobId` 就是项目文件夹名，取自上传文件名（保留扩展名，最长前 40 个字符；
重名时追加 ` (2)` 等后缀）。旧的 8 位十六进制项目目录文件还在磁盘上，但不保证能在新界面
正常显示，本版明确不兼容旧 XBass 项目。服务重启会把运行中的任务标记为 `interrupted`，
旧任务不能续跑，只能重新上传。

同一时间只允许一个任务（后端有 semaphore）。分轨和识别串行。取消任务：
`POST /api/jobs/{id}/cancel` 对排队任务立即置 `cancelled`，运行中的 worker 先 SIGTERM、
8 秒后 SIGKILL；终态 `cancelled`，`stageHistory` 标记 `aborted`。

## 鼓谱记谱细节（不可随意改坏）

- `scripts/drum_midi_to_alphatex.py` 负责出版级双声部鼓谱：
  - 中性谱号、4/4、16 分网格（`--tempo-json` 的 beats/downbeats 用于插值和对齐小节线，
    没有则用 `--bpm` 或 120）。
  - 只保留标准套鼓 GM 音高（35–53、55、57、59）；54/56/58 与 60–87 等辅助/拉丁打击乐
    直接丢弃并计入 `droppedAuxiliary`/`droppedPitches`（原始 `drums.mid` 不动）。
  - 上声部（hands）：踩镲/镲片/军鼓/通鼓，符干朝上。
  - 下声部（feet）：只含 GM 35/36（底鼓）和 44（踩镲踏板），符干朝下。
  - 同拍多鼓件写和弦 `(A B)`；每个声部独立时值和休止；每小节按 4 个 16 分槽一拍构建，
    不使用 alphaTex 的 `:8.` / `r.` 附点写法，必须用 `{d}` / `{dd}`，全小节休止用 `:1 r`。
  - alphaTex 多声部语法：`\voice` 后先写完整上声部所有小节，再写 `\voice` 和下声部所有小节；
    同拍多鼓件用和弦括号；alphaTab 自动保留 `bar.voices` 两个声部并导出到 GP7。
  - 鼓件 token 使用 `\articulation defaults` 映射的 alphaTab 内置名称
    （如 `HiHatClosed`、`SnareHit`、`KickHit`/`KickHit2`、`PedalHiHathit`、`HiHatOpen`），
    不要改成 GM 音高数字。
  - 不根据模型置信度自动加重音、力度、装饰音；谱头写 `\hidedynamics`，前端也设置
    `score.stylesheet.hideDynamics = true`（alphaTab 默认会在第一个音显示 Forte）。
  - 每行固定 4 小节：`\defaultsystemslayout 4`，前端/导出设置
    `score.defaultSystemsLayout = 4`、`track.defaultSystemsLayout = 4`、
    `display.systemsLayoutMode = SystemsLayoutMode.UseModelLayout`。

## 非显而易见的约束

- 分发包走 `scripts/release.py` + `docs/PACKAGING.md`，产物在 `dist-release/`。
  默认 `--variant slim`：只带 Python 运行时、核心后端依赖和前端，torch/模型/Node/ffmpeg
  由 `scripts/components.py` 首次启动下载到 `XDRUMER_HOME`，单产物门禁 100MB；
  `--variant offline` 才内置全部组件。打包时用 `XDRUMER_HOME` 把 `data/`、`logs/`、
  模型缓存移到用户目录（macOS `~/Library/Application Support/XDrumer`，Windows
  `%LOCALAPPDATA%\XDrumer`）；源码开发不设置时路径不变。后端找不到根 `.venv` 时会回退
  `sys.executable`（包内解释器），`XDRUMER_PYTHON` / `XDRUMER_BIN` / `XDRUMER_NODE` /
  `XDRUMER_FFMPEG` 可显式覆盖。组件安装完成后 `_refresh_runtime()` 重新解析路径和设备，
  不需要重启后端。
- 首次启动组件向导：前端 `SetupGate`（`app/web/src/Setup.tsx`）在主界面之前调用
  `/api/setup/status|start|cancel|log`；后端用 `scripts/components.py` 下载到
  `XDRUMER_HOME/python|bin|models`，ready 前 `/api/transcribe` 返回 409。
  组件状态有三处：`python_ready()`（安装标记 `.xdrumer-ready`）、
  `_bundled_python_ready()`（离线包）、`model_ready()`（用户目录或包内模型）。
  模型清单只有 3 个仓库：`kobimusic/dettato-drums`、`adefossez/HTDemucs`、
  `MuScriptor/assets`（Beat This! checkpoint）。
- Windows 上有没有 N 卡只认 `nvidia-smi -L` 是否列出 `GPU 0:`（结果有缓存，
  `/api/setup/start` 会先 `refresh_gpu()`）。没有 GPU 时 CUDA 方案在向导里置灰、
  后端 `profile=cuda` 直接 400。所有子进程都要走 `components._no_window()`，
  否则 pythonw 下会不停闪 cmd 窗口。
- **pip `--target` 会强制 `ignore_installed=True`**：它完全无视目标目录里已装的包。
  torch 和 `PACKAGES_COMMON` 必须放在同一条 pip 命令里，拆成两次会把 CUDA wheel
  重新解析成索引里的 CPU wheel。
- Windows 包只在 macOS 上交叉构建、做过结构检查，**没有真机运行验证**；
  发布前必须在干净 Windows 10/11 x64 上跑完整流程。
- m4a/aac 等格式 libsndfile 读不了：后端会先用 ffmpeg 转 `analysis.wav` 再分轨/测速，
  原始上传保留为 `stems/original.*` 试听；任务结束会删掉 `analysis.wav`。ffmpeg 优先用
  `XDRUMER_FFMPEG` / 组件目录里的二进制，只有都缺失时才查系统 PATH；webm/opus 也走同一路径。
- 后端启动时如果 `app/web/dist/index.html` 存在，会在所有 API 路由之后挂载 `/`
  托管静态文件，并对无扩展名路径回退 `index.html`（`_SPAStaticFiles`）；
  `/api/*` 和带扩展名的缺失文件仍返回 404。开发模式仍然用 Vite `:6173` + `/api` 代理，
  两者互不影响。`scripts/launch_app.py` 依赖这个 mount 打开 `--app` 独立窗口，
  状态写在 `.cache/xdrumer-app/server.json`，只停止自己启动的后端。
- `/api/projects/{id}/gp` 优先返回 `drums.edited.gp`，其次 `drums.gp`。浏览器里改歌曲名/作者
  会同时 `PUT /api/projects/{id}/gp`（存 `drums.edited.gp`）和
  `PUT /api/projects/{id}/meta`（写 `job.json`），然后刷新任务列表。
- 删除分两种：
  - `POST /api/projects/{id}/trash`：逻辑删除，写 `job.json` 的 `trashed` 标记，文件保留。
  - `DELETE /api/trash`：清空垃圾桶，物理删除所有逻辑删除任务。
  - `DELETE /api/projects/{id}`：物理删除单个项目，UI 不再直接使用。
- 运行中/排队中的任务不能删除。
- 分轨试听接口：`GET /api/projects/{id}/stems` 返回可用轨道
  （只允许 `original` / `drums` / `bass` / `vocals` / `other`），
  `GET /api/projects/{id}/stems/{name}` 走白名单 + `FileResponse` Range，浏览器可拖动进度。
  没有 `stems/` 目录的项目返回空列表，前端隐藏试听条。
  `POST /api/projects/{id}/reveal` 在系统文件管理器中打开分轨目录 `stems/`（macOS `open`）。
- `stems/original.<ext>` 是指向 `data/input/` 上传文件的硬链接（失败才复制），不额外占空间。
- 分轨试听和谱面播放共用扬声器：播放按钮 / 试听条会互相暂停。
- 分轨混音默认静音 `original`、其余 4 条分离轨 100%；默认选中 `drums` 波形。
- 鼓组音色：`sonivox.sf2` bank 128 有 4 套鼓组（Standard 0 / Room 8 / Jazz 32 / Brush 40），
  由 `drum_midi_to_alphatex.py` 的 `recommend_drum_kit` 写入 `stats.drumKit.recommended`；
  前端设置下拉按 `drumKitPref`（`xdrumer:drumKit:<jobId>`，值 `auto|standard|room|jazz|brush`）
  切换试听音色。alphaTex 的 `\instrument percussion` 会在第一拍生成 program 25 的
  instrument automation，alphaTab 解析时也会把打击乐 track program 重置为 0；切鼓组必须
  同时改 `track.playbackInfo.program` 和所有 type=2 的 `beat.automations` 的 value，
  再调用 `api.loadMidiForScore()`（见 `applyDrumKitProgram`），否则 MIDI 里仍被 25 覆盖。
  `alphatex-to-gp7.mjs --kit` 同样同时写两者，GPIF 的 `<MIDI><Program>` 才带推荐鼓组。
- 流程栏固定 5 个节点：分轨 → 鼓点识别 → 检测 BPM → 鼓谱记谱 → 生成 GP 文件。
- 前端只读鼓谱：`staveProfile` 固定 `Score`（值 2），不能提供弦/品/移调编辑。
  谱面静止时 `.at-cursor-bar` / `.at-cursor-beat` 必须隐藏：`.alphaTab:not(.has-played)` 的 CSS
  把 opacity 置 0，`scoreLoaded` 移除 host 的 `has-played`，首次 `Playing` 才添加。
- PDF 导出不是 `api.print()`：`renderScorePdf()` 在离屏 A4 布局重新渲染，按系统行分页、
  光栅化成 JPEG 后用 `jspdf` 打包。**每个离屏 SVG 内必须内嵌 `Bravura.woff2` 的 data-URI
  `@font-face` 及 `.at` / `text` 样式**：alphaTab 内联 SVG 使用私用区字形（`font-family:'alphaTab'`），
  以 `image/svg+xml` blob 加载的 SVG 看不到页面 CSS 的 `@font-face`，不内嵌会变成黑方块并错位。
  `jspdf` 只在导出时动态加载。
- 前端持久化键：`xdrumer:lastJobId`、`xdrumer:theme`、`xdrumer:playback`
  （节拍器/预备拍/循环/速度）、`xdrumer:mix:<jobId>`（分轨试听每轨音量/静音与当前波形轨）、
  `xdrumer:stemHidden`（隐藏的试听轨道名）、`xdrumer:stemBarHidden`（整条试听栏是否隐藏）、
  `xdrumer:stemSync`（试听联动 `off` / `scrub` / `follow`，默认 `follow`）、
  `xdrumer:drumKit:<jobId>`（鼓组 `auto|standard|room|jazz|brush`，默认 `auto`）、
  `xdrumer:sidebarCollapsed`、`xdrumer:railCollapsed`。
- 播放速度是顶部播放栏的 7 档下拉（0.5/0.75/1/1.25/1.5/1.75/2），存在 `xdrumer:playback`；
  读取旧值时先夹到 0.5–2 再吸附到最近档位。
- 顶部信息区右侧 `.score-card` 固定 `height: 180px`，内部 `.rail-section` 允许滚动并强制
  `overflow-x: hidden`；设置布局必须放进这个高度，否则卡片变高会把分轨条和谱面往下推。
- 分轨显示和试听栏合并成同一个下拉：面板用 `position: fixed` + 打开时按触发按钮
  `getBoundingClientRect()` 写 left/top，不能改回 `absolute`——它位于可滚动的 `.rail-section` 里，
  绝对定位会被裁切并让卡片长出滚动条。
- alphaTab 资源由 `@coderline/alphatab-vite` 复制到 `app/web/public/font|soundfont`，
  这些目录被 gitignore，不要手写或提交。

## alphaTab 相关坑

- `BarNumberDisplay` 枚举没有从包顶层导出，设置小节号时用数值
  `0 = AllBars`、`1 = FirstOfSystem`、`2 = Hide`。
- 谱面颜色通过 `api.settings.display.resources` 设置，改完调用
  `updateSettings()` / `render()`；浅色主题必须重新应用，否则新谱可能保留白音符。
- `ScrollMode.OffScreen` 用于避免加载后自动滚到谱面中段；播放时仍会在光标离开视口后滚动。
- 鼓谱只使用 `StaveProfile.Score`（标准五线谱 + 中性谱号），不再有 Tab 四线谱切换。
- 鼓件音色/谱位依赖 `\articulation defaults`，不要换成无效 token；alphaTab 解析后
  `track.percussionArticulations` 才保存实际 staffLine / noteHead / outputMidiNumber。
- 分轨波形拖动会触发 `handleStemSeek`：按 `masterBars` 时间轴把秒数换算成小节，
  用 `api.boundsLookup.findMasterBarByIndex()` 取 `realBounds`，在 `.alphaTab` 内绝对定位
  `.xdrumer-bar-highlight`，再用 `api.uiFacade.scrollToY()` 滚动 `.viewer`。
  不要改成 `api.highlightPlaybackRange()`，它会污染用户的播放区间选择。
- 试听联动由 `xdrumer:stemSync` 控制：`off` 不联动，`scrub` 只在拖动时定位，`follow`
  （默认）还通过 `StemMixer` 的 `onTime` 在播放时逐小节跟随。`handleStemTime` 只在小节
  索引变化时滚动，否则会在 120ms 回调里反复和用户抢滚动。
- 试听高亮是琥珀色虚线框，谱面播放光标是蓝色实心条。高亮存在时 `.alphaTab` 会加
  `has-stem-highlight`，用 CSS 把 `.at-cursor-bar` / `.at-cursor-beat` 的 opacity 置 0；
  谱面开始播放时 `clearBarHighlight()` 会移除这个类。

## 已知限制

- 只处理 4/4、16 分网格；三连音/摇摆未处理。
- Dettato 鼓模型输出 performance MIDI；`drum_midi_to_alphatex.py` 量化到 16 分网格并用
  downbeat 对齐小节线，不做三连音/摇摆量化，也不按置信度补充演奏法。
- 只导出 GP7，GP5 未接；鼓谱只读，只支持修改歌名/作者。
- 分轨固定本地 `htdemucs`，失败直接报错，无整首混音回退；云端精细分轨暂不接入。
- BPM 检测依赖本地 Beat This!（原曲），弱节奏或变速歌曲可能偏差；测速失败回退 120 BPM。
- 长音频分段会带来轻微边界差异。
- 外部同级仓库 `../xbass-mcp` 仍按旧 XBass 契约（`service == "xbass"`、
  `/api/transcribe/bass`、旧 quality 字段）访问后端；本版没有适配它。

## 不要做

- 不要同时跑多个转谱任务。
- 不要删除 `data/output/projects/` 下的用户任务，除非用户明确要求。
- 不要修改 `vendor/` 或提交 `data/`、`.cache/`、`node_modules/`。
- 不要假设 `drums.gp` 是最新版；优先看 `drums.edited.gp`。
- 不要恢复贝斯转录/调式移调/四线谱/双谱面切换/已有贝斯轨模式，除非用户明确要求。
