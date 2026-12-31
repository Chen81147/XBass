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
.venv/bin/python scripts/dev.py --background  # 后台启动，可关闭终端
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

### 调试端口规则（强制）

- **所有调试/验证必须走开发服务器端口**：XBass 固定 `http://localhost:5173`；
  XDrumer 同样固定走它自己的调试端口，不要用安装版/正式端口，也不要临时改用其他
  前端端口。
- 调试前先确认 5173 的 `/api/health` 代理到本仓库后端：XBass 的 `root` 是当前仓库
  路径且 `packaged: false`。若 `root` 是 `/Applications/XBass.app/Contents/Resources`
  之类的安装版路径，说明代理连错了后端；先按 `scripts/dev.py` 重启开发环境，直到
  5173 指向本仓库后再调试或让用户验证。
- 改完代码后要重启/刷新 5173 上的调试环境，不能只跑 CLI、只改产物或只看静态文件就
  当作调试完成；调试结论必须对应 5173 上实际加载的服务和产物。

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

## 推送流程（强制）

远端：`origin` 是码云主仓库（`https://gitee.com/kevin95/xbass.git`），`github` 是
GitHub 副仓库（`git@github.com:Chen81147/XBass.git`）。后续用户要求推送改动时，按以下顺序执行：

1. 在 `dev` 提交并推送：`git push origin dev`（如用户要求同步副仓库，再 `git push github dev`）。
2. 切到 `master` 并合并 `dev`：`git switch master && git merge dev`。
3. 推送 `master` 到码云：`git push origin master`。
4. 推送 GitHub 副仓库：`git push github dev master --tags`（同步全部分支用 `git push github --all` 加 `git push github --tags`）。
5. 切回 `dev`，确认工作区干净。

不要强推、不要删除远端分支，除非用户明确要求；推送前确认当前分支和工作区状态。

## 更新日志维护（强制）

- 修改 `docs/changelog/V*.md` 前先通读该版本已有条目，并对照本轮全部改动判断每条属于
  「新增 / 改进 / 修复」；不要只补最后一次改动，也不要重复写同一个功能。
- 同一功能只在「新增」出现一次：首次落地时写一条概括最终能力的条目；后续对它的调参、
  补行为、边界修复不重复写成新增，按性质归入「改进」或「修复」，能并入原条目就并入。
- 改完用户可见功能后同步更新更新日志；发布前检查是否遗漏未提交的改动。
- 按最终用户可见结果描述，不写开发过程流水账。

## 验证顺序

仓库没有 jest/eslint；脚本与后端有基于标准库 `unittest` 的测试，放 `tests/`（不引入新依赖）。
按改动类型选择验证强度：

```bash
# 纯 Python 逻辑（midi_to_alphatex / detect_tempo / recognize_chords），用根 .venv
.venv/bin/python -m unittest discover -s tests
# 后端辅助函数，用 app/backend/.venv
app/backend/.venv/bin/python -m unittest tests.test_backend_helpers
```

- 纯前端样式/布局：只跑 `npm run typecheck` + `npm run build`，不跑 Playwright。
- 涉及转录、播放、alphaTab、文件接口、任务流程：再跑对应的 Playwright 聚焦验证。
  当前环境若 Chrome/Edge 无头启动即 SIGABRT，先用 alphaTab 的 Node 导入导出校验
  `bass.alphatex`（`app/web/scripts/score-notes.mjs` / `alphatex-to-gp7.mjs`），并在结论里注明
  浏览器验证未执行。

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
  不要覆盖受版本管理的截图（如 `docs/ui-main.png`），必要时先备份再恢复。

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
- `editor-e2e.mjs` 最后会写出 `docs/ui-editor.png` 调试图（不属于 README 截图），跑完注意删除。
- 没有单元测试；需要聚焦验证时，用 Playwright 检查 DOM / `window.__xbassApi`，
  临时脚本放系统临时目录，不要留在仓库里。

## 发版 / 回归验证素材

上线前发布验证或简单回归，优先从 `/Users/cody/Music/精选集汇总` 挑歌，不要只拿
`data/input/` 里的旧测试音频。选歌前先确认该歌曲目录里实际有哪些文件：

- 不是每首歌都有初始原曲 MP3；有原曲 MP3 时用它上传转录。
- 如遇到 `*无贝斯*` 文件先忽略，不用于本轮验证。
- 有参考贝斯 GP 谱（部分歌曲还有 PDF 和图片谱）时，可用于对照小节、音高、时值和
  休止符。

使用约定：

- 有原曲 MP3 时保持默认四弦；除非专门验证五弦或转码，不要上传无贝斯版本。
- 参考 GP 只作为质量基准，不一定覆盖整首：例如 `10.Isnt She Lovely` 的参考谱是
  61 小节、120 BPM、带三连音/swing 的编排，而全曲转录约 193 小节。对照时先确认
  参考谱范围、是否含重复小节和节奏网格，再判断休止符/时值是否合理。
- 已用于验证的曲目：`10.Isnt She Lovely`（原曲
  `Stevie Wonder - Isn't She Lovely .mp3`，参考 `Isn't She Lovely.gp`）。该曲的
  参考谱以三连音 8 分（约 320 ticks）为主，当前 16 分网格会把休止符切碎，是观察
  时值问题的一个好样本。

## 架构与数据流

```text
上传（自动分轨，默认）
  → separate_worker.py（根 .venv，Demucs 分轨，默认 htdemucs）
  → stems/bass.wav（+ drums/vocals/other.mp3 供试听）
  → dettato_worker.py（根 .venv，只转录贝斯轨，长音频分段 + 去重 + 内存看门狗）
  → bass.mid
  → Beat This! 检测 BPM 与拍号（跑原曲，不跑贝斯轨）
  → midi_to_alphatex.py（贝斯轨选择 + DP 指法 + 调式移调）
  → bass.alphatex
  → node app/web/scripts/alphatex-to-gp7.mjs
  → bass.gp
```

任务目录：`data/output/projects/<jobId>/`

- `job.json` / `job.log`
- `stems/bass.wav`、`stems/{drums,vocals,other}.mp3`、`stems/separation.json`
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
- `POST /api/transcribe`：除 `file`、`key`、`separate` 外，支持可选
  `title` / `artist` / `source_url` 表单字段；`tuning` 取 `4` / `5`（默认 `4`），
  写入 `job.json` 顶层和 `job.result.tuning`，并传给 `midi_to_alphatex.py --tuning`。
  给了 `title` 时项目文件夹名用 `歌手 - 歌名`，否则仍用上传文件名。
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
- m4a/aac/mp3 等格式 libsndfile 读不了或会失败：后端会先用 ffmpeg 转 `analysis.wav`
  再分轨/测速/转谱，任务结束会删掉临时 `analysis.wav`。mp3 也走这条路径：损坏帧会让
  libsndfile/mpg123 报 `Unspecified internal error`（`SFE_INTERNAL`），Demucs 无回退时会直接
  分轨失败并回退整首混音。flac/wav/ogg 等可直接解码的格式不再复制。ffmpeg 优先用
  `XBASS_FFMPEG` / 组件目录里的二进制，只有都缺失时才查系统 PATH，所以打包版不依赖
  全局 ffmpeg；webm/opus（yt-dlp 默认）也走同一条转码路径。
- 后端启动时如果 `app/web/dist/index.html` 存在，会在所有 API 路由之后挂载 `/`
  托管静态文件，并对无扩展名路径回退 `index.html`（`_SPAStaticFiles`）；
  `/api/*` 和带扩展名的缺失文件仍返回 404。开发模式仍然用 Vite `:5173` + `/api` 代理，
  两者互不影响。`scripts/launch_app.py` 依赖这个 mount 打开 `--app` 独立窗口，
  状态写在 `.cache/xbass-app/server.json`，只停止自己启动的后端。
- `/api/projects/{id}/gp` 优先返回 `bass.edited.gp`，其次才是 `bass.gp`。
  移调、切换弦数、歌曲名/歌手修改和导出都会回存到 `bass.edited.gp`。
  音符改弦/改品编辑器目前由 `NOTE_EDITOR_ENABLED = false` 隐藏（功能保留但暂未开放），
  不要在没有完整验证前打开或把它写进用户可见功能列表。
- 删除分两种：
  - `POST /api/projects/{id}/trash`：逻辑删除，写 `job.json` 的 `trashed` 标记，文件保留。
  - `DELETE /api/trash`：清空垃圾桶，物理删除所有逻辑删除任务。
  - `DELETE /api/projects/{id}`：物理删除单个项目，UI 不再直接使用。
- 运行中/排队中的任务不能删除。
- 分轨试听接口：`GET /api/projects/{id}/stems` 返回可用轨道（bass/drums/vocals/other），
  `GET /api/projects/{id}/stems/{name}` 走白名单 + `FileResponse` Range，浏览器可拖动进度。
  原曲音轨已从分轨试听和设置列表中移除；后端也不再生成 `stems/original.*`，旧项目遗留文件
  保留在磁盘上但不再返回或提供访问。
  没有 `stems/` 目录的旧项目返回空列表，前端隐藏试听条。
  `POST /api/projects/{id}/reveal` 在系统文件管理器中打开分轨目录 `stems/`（macOS `open`）。
  设置面板可逐轨隐藏试听卡片；隐藏轨同时静音，全部隐藏时试听条整体消失；
  「分轨试听」开关可整条隐藏试听栏。
- 「已有贝斯轨」上传功能和 `/api/transcribe/bass` 已移除；旧项目 `job.json` 里的
  `inputMode: "stems"` 仅保留只读展示兼容，不能再新建。
- 分轨试听和谱面播放共用扬声器：`startJob` / 播放按钮 / 试听条会互相暂停。
- 流程栏固定 5 个节点：分轨 → 转录 → 检测 BPM&拍号 → 指法转谱 → 生成 GP 文件。
  旧项目没有 `separation` 时「分轨」节点显示“未分轨”；分轨失败回退时显示琥珀色警告。
- PDF 导出不是 `api.print()`：`renderScorePdf()` 在离屏 A4 布局重新渲染，按系统行分页、
  光栅化成 JPEG 后用 `jspdf` 打包，这样中文字体不会丢。`jspdf` 只在导出时动态加载。
  PDF 与 GP 导出沿用 `api.score` 上的 staff 显示标志，因此会包含当前页面开启的简谱；
  打印用 `AlphaTabApi` 同样必须 `core.useWorkers: false`，否则会回退到默认的谱面顺序。
- 右侧卡片标签页：`乐谱信息 / [选中音符] / 乐谱设置`。`乐谱设置` 只放谱面显示（谱+四线 /
  仅四线谱）、简谱（关闭 / 显示）和分轨乐谱联动，三项都用同一种 `.segmented` 分段按钮；
  简谱默认关闭、不持久化，开启后始终排在最下方（五线 → 四线 → 简谱，或四线 → 简谱）。
- 音色下拉在顶部播放胶囊最右侧（`transport-timbre`），不是原生 `<select>`，而是自定义
  `.transport-timbre-trigger` + `.timbre-popover` 选项菜单（按钮列表，避免原生 select 留焦点
  吃掉空格）；没有「跟随乐谱」选项，默认 33 指弹电贝斯，旧值 `auto` 会迁移回 33。试听按钮
  `.timbre-audition-item` 在菜单底部，不在触发器右侧。窄屏（≤1100px）隐藏“音色”文字。未试听时选完选项关闭菜单；试听中选其他音色保持菜单打开并用新音色重播。
  切换音色会重新生成 MIDI：先暂停播放，再用 `tickPosition` + `.viewer.scrollTop` 恢复原位
  （不自动续播，下次播放从原位置继续）。试听用 `buildTimbreAuditionMidi` 构造一小段 MIDI
  交给 `player.playOneTimeMidiFile`，不会改动主 MIDI、光标或滚动；若主播放正在运行会先就地
  暂停，试听结束保持暂停，定时器 `TIMBRE_PREVIEW_MS` 清除状态。
- 分轨试听下拉在首选项「全局设置」最上方的「当前项目」分组，面板内是试听栏开关、
  轨道多选和全部显示/隐藏。
- 前端持久化键：`xbass:lastJobId`、`xbass:theme`、`xbass:staveProfile`、`xbass:key:<jobId>`、
  `xbass:playback`（音色/节拍器/预备拍/循环/速度）、`xbass:mix:<jobId>`（分轨试听每轨音量/
  静音与当前波形轨）、`xbass:stemSync`（试听联动方式 `off` / `scrub` / `follow`，默认 `follow`）、
  `xbass:sidebarCollapsed`、
  `xbass:railCollapsed`（左侧栏/上方流程与乐谱详情折叠状态）、
  `xbass:preferences`（启动恢复上次项目 / 任务完成提示音）、`xbass:shortcuts`（播放快捷键映射）。
- 分轨试听、简谱开关不持久化：每次打开或切换项目都默认四轨全部显示、试听栏显示、简谱关闭；
  会话内手动隐藏/开启只影响当前项目，旧的 `xbass:stemHidden` / `xbass:stemBarHidden` /
  `xbass:jianpu` 值会被忽略。
- 播放速度是顶部播放栏的 7 档下拉（0.5/0.75/1/1.25/1.5/1.75/2），存在 `xbass:playback`；
  读取旧值时先夹到 0.5–2 再吸附到最近档位。
- 顶栏齿轮打开「首选项」弹窗（`app/web/src/Preferences.tsx`）：标签页顺序为
  「全局设置 / 更新日志 / 关于」。关于页读 `/api/health`（不显示在线更新状态、上传上限、
  技术栈、运行方式、后端/API 版本），只放版本信息与转录流程。全局设置依次是
  分轨试听（当前项目，藏在 `StemPreviewConfig` props 里）、启动恢复上次项目、任务完成提示音、
  快捷键（谱面播放/暂停、音轨播放/暂停、回到开头、降低/提高倍速，默认
  Space / T / Home / [ / ]，录制时拒绝浏览器保留组合和重复键）、数据目录与日志目录
  （`/api/reveal/data`、`/api/reveal/logs`，路径来自健康检查的
  `dataDir` / `logsDir`）。「恢复默认设置」只重置 `xbass:preferences` 与 `xbass:shortcuts`
  对应的内容，不动主题、播放、右侧设置或项目数据。更新日志源文件在
  `docs/changelog/V*.md`，由 `app/web/src/changelog.ts` 用 `import.meta.glob(...?raw)`
  在构建时内联进前端（发布包不含 `docs/` 也能离线显示）；`vite.config.ts` 的
  `server.fs.allow` 已放开到仓库根目录，否则开发服务器读不到这些 md。
- 顶部信息区右侧 `.score-card` 固定 `height: 160px`（与流程卡片一致），内部
  `.rail-section` 允许滚动并强制 `overflow-x: hidden`（`overflow-y: auto` 会把另一轴
  也算成 auto，窄窗口会冒出横向滚动条）；乐谱设置必须放进这个高度
  （第一行是 `谱面显示 | 简谱开关`，第二行是整行的 `分轨乐谱联动`），否则卡片变高会把分轨条和谱面整体往下推。
- 分轨显示和试听栏合并成同一个下拉，固定在首选项「全局设置」顶部，浮层用绝对定位贴着
  触发按钮右对齐；它所在的第一个 `.prefs-group` 必须有 `.prefs-group-stem`（`overflow:
  visible`），否则圆角裁剪会把浮层藏在后面的「通用」分组下面。点外部或按 Esc 关闭。
- alphaTab 资源由 `@coderline/alphatab-vite` 复制到
  `app/web/public/font|soundfont`，这些目录被 gitignore，不要手写或提交。
- 品牌图标统一在 `app/web/src/branding.tsx`：顶栏与安装页用 `BrandMark`、关于页用
  `BrandAppIcon`。无论深浅主题都使用同一套 iOS 蓝色玻璃图标（白/蓝主色 + 金色速度线），
  首选项里不再提供图标外观配置。favicon 统一是 `public/favicon.svg`，不再维护黑白两套变体。
- macOS 应用图标（`scripts/release.py` 的 `ICON_HTML` + `make_icns`）使用同一套图标，
  透明外圈 + 824/1024 安全边距，是静态 `.icns`。
- **不要在启动时自动刷新 macOS 图标缓存**：`os.utime`/`touch` `.app` 会触发 macOS
  App Management 保护弹窗（“已阻止 XBass 修改应用”）。图标刷新只由用户在
  「首选项 → 关于」点击图标下方的刷新按钮触发（`POST /api/system/refresh-icon-cache`），
  后端只清缓存并重启 `iconservicesagent` / `Dock`，绝不修改 `.app` 包。

## alphaTab 相关坑

- 点击音符需要 `core.includeNoteBounds: true`，否则 `noteMouseDown` 不触发。
- `BarNumberDisplay` 枚举没有从包顶层导出，设置小节号时用数值
  `0 = AllBars`、`1 = FirstOfSystem`、`2 = Hide`。
- 谱面颜色通过 `api.settings.display.resources` 设置，改完调用
  `updateSettings()` / `render()`；浅色主题必须重新应用，否则新谱可能保留白音符。
- `ScrollMode.OffScreen` 用于避免加载后自动滚到谱面中段；播放时仍会在光标离开视口后滚动。
- 谱面显示现在统一用 `StaveProfile.Default` + staff 的 `showStandardNotation` / `showTablature` /
  `showNumbered` 控制；`StaveProfile.Tab` 会把 numbered renderer 过滤掉，不能用于简谱。
- alphaTab 默认 staff 渲染顺序是 Score → Numbered → Tab；XBass 在模块初始化时把
  `Environment.defaultRenderers` 里的 `numbered` 工厂移到末尾，让简谱固定在最下方。
  这个顺序只在主线程渲染生效，因此主 `AlphaTabApi` 和 PDF 的 `printApi` 都必须
  `core.useWorkers: false`（播放仍走各自的 worker）。
- 小节片段循环是 `App.tsx` 自实现的（`barLoop.ts` 负责小节命中、tick 区间和覆盖层定位），
  因此关闭了 alphaTab 内置的 `enablePlaybackRangeSelection`，只保留 `enableSeekToClick`
  的单击跳转。`loopRange` 只在内存中按小节索引保存，不写入 `xbass:playback`；存在片段时
  直接视为循环生效，清除后恢复整曲循环偏好。拖动超过约 5px 才进入选择；单击谱面、顶部
  「循环」按钮、胶囊 `×` 都会清除片段，Esc 取消拖动。取消拖动后要抑制 alphaTab 对同行
  mouseup 的 click-seek（临时关闭 `enableSeekToClick` 再恢复），否则播放头会被拉走。
- alphaTex 的贝斯音色 token 必须用 `electricbassfinger` / `electricbasspick` 等有效名；
  写成 `electricbass` 会被解析成 program 0（钢琴），播放音色会完全不对。
- alphaTex 三连音是 beat 修饰 `{tu 3}`，写在时值后面（`3.2.8{tu 3}`，连音延续 `-.2.8{tu 3}`，
  休止 `r.8{tu 3}`），不是 note 修饰；`{d}` 附点等其余 beat 修饰同理。`tu 3` 的
  `.8/.4/.16/.32` 分别是三连音 8 分/4 分/16 分/32 分，导出 GP7 后再用 alphaTab 读回校验。
- 量化时间轴：四分音符 = 24 ticks（16 分 = 6、32 分 = 3、三连音 8 分 = 8、三连音 16 分 = 4）。
  修改 `quantize_rows` / `split_durations` / `emit_note` / `to_alphatex` / `score_bar_start_seconds`
  时保持这个比例；叠加音符要在量化阶段就钳成单音（`prev["end"] = row["start"]`），否则发射器
  的游标截断会产生无法表示的长度并丢拍。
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
- 点击谱面选播放点走的是 alphaTab 内部 `beatMouseUp → _seekToBeat`（空格即从该处
  播放），所以蓝光标的“位置反馈”也要挂在 `beatMouseDown` 上：`clearBarHighlight()`
  先清掉残留的琥珀框再让蓝光标出现。注意 `noteMouseDown` 只在精确点中音符头时才
  触发，大部分谱面点击不会 fire，不能用它做点击反馈；分轨暂停后琥珀框会一直残留
  （设计如此，标记暂停位置），靠谱面点击或谱面播放来归还蓝光标。

## 已知限制

- 常见拍号（4/4、3/4、2/4、5/4、6/8）由 Beat This! 的 beats/downbeats 与重音推断，拿不准回退 4/4；
  普通音符在直拍歌曲里以 16 分为主，三连音/摇摆歌曲自动切到三连音八分网格，装饰音可保留
  32 分或三连音 16 分；混合直拍与三连音的段落仍只用单一网格、判不准时回退 16 分。
- 指法是 DP 近似，不是最优演奏指法；没有手位/跨度硬约束。
- Dettato 输出 performance MIDI；`midi_to_alphatex.py` 用「四分音符 = 24 ticks」的整数
  时间轴，按起音对 16 分/三连音八分网格的均方误差自动选节奏型（`--feel auto|binary|ternary`，
  仅 4 拍子、非复合拍启用），用 `{tu 3}` 输出三连音，并用 downbeat 对齐小节线。
- 只导出 GP7，GP5 未接。
- 长音频分段会带来轻微边界差异；回退整首混音转录时，分段太短还会让 grouper 分轨命名不稳定。
- BPM 检测依赖本地 Beat This!，弱节奏或变速歌曲可能偏差。
- 没有自动半速校正，也没有手动 BPM 覆盖。
- 分轨只有本地 `htdemucs` 一档；没有云端专用贝斯模型。
- 演奏技法识别（装饰音、幽灵音、闷音等）实际尚未真正落地，击弦、勾弦、滑音标记目前也不够可靠；当前版本暂不视为已支持，下个版本再考虑补齐。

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
- 贝斯弦数支持标准四弦（EADG）和标准五弦（BEADG），不做自动识别和高音 C 五弦。
  前端每次选择/上传文件时 `pendingTuning` 默认 4 弦（不跨文件记忆），`startJob` 传 `tuning`；生成后 `convertScoreTuning`
  直接改 `staff.stringTuning.tunings` 与 `Note.string`（4→5 追加 B0、所有弦号 +1；
  5→4 移除 B0，低 B 弦 0–4 品先确认再删并把空拍置空/转休止，≥5 品移到 E 弦且品位 −5，
  其余弦号 −1），随后导出 GP7 保存 `bass.edited.gp` 并 `api.load(bytes)` 重建连线。
  弦数 UI 从实际 `staff.tuning.length` 推导，不依赖 `job.result.tuning`。
  `midi_to_alphatex.py` 的低频频谱/补音下限随 `tuning` 放宽到 B0；四弦仍沿用
  `24..60` / 35 Hz 的旧阈值，出谱结果不变。
- 分轨波形峰值解码优先使用 `OfflineAudioContext`，失败才回退普通 `AudioContext`；
  不要为波形创建常驻播放上下文，否则自动播放策略或上下文数量上限会让波形静默变平。
- 调式检测同时支持大调和小调；alphaTex `\ks` 用 `cmajor` / `aminor` 这类 token。
  评分是 K-S 相关 + 音阶覆盖 + 主三和弦（1-3-5）+ 属三和弦（5-7-2）的混合：
  单用 K-S 会把强属和弦的贝斯大调误判成关系小调（例如《大石碎胸口》D#/Eb 大调被
  判成 G 小调），改权重时不要退回纯相关评分。
  生成前的下拉仍列 12 大调 + 12 小调（此时没有可用调式）；生成后的调式下拉只列
  当前调式的 12 个调，并在选项和标题行标出原调（`job.result.sourceKey` /
  `sourceKeyMode`；旧任务在 `requestedKey` 为空时回退到 `result.key`）。
  `↺` 用于还原原调，原调属于另一个调式时也只能靠它回去。
- `midi_to_alphatex.py` 在调式检测前用 `--audio` 贝斯轨的能量过滤近乎静音区间里的
  Dettato 误识别音符（音符起音 RMS 低于全曲 75 分位音符能量的 2%，且绝对下限 0.0008
  时丢弃）：贝斯尚未进入的吉他引子常被识别成高把位贝斯音，统计计入
  `filteredSilentNotes`。阈值是保守的相对/绝对双门槛，正常安静乐句不会被删。
- 移调后会先丢掉超出贝斯音域的音（低于最粗空弦、高于最高弦 + 24 品），
  不再把越界音夹到 24 品；24 品的 G4 属于合法音，会保留。
- Beat This! 的拍点从贝斯进入处才开始时（纯贝斯轨常见），`BeatGrid` 会按整小节
  把网格向前补到 0 秒，保留开头空小节，而不是把第一拍当第 1 小节。
- `midi_to_alphatex.py` 会从演奏 MIDI 推断技法标记（`detect_articulations`），
  全部保守阈值，拿不准一律不标：击勾弦 `{h}`（同弦 + 小音程 + 重叠或明显更轻的
  attack；`b.gap` 用 parse 阶段记录的原始间隙，不能现场重算——单音截断早已把
  `prev.end` 剪到 `next.start`）；滑音 `{sl}`（短音滑入串合并成 grace，或两个实音
  且到达点偏离 32 分网格）；装饰音 `{gr}`（≤32 分且紧贴长主音，不占小节时长）；
  幽灵音/闷音 `{g}`/`{x}`（相对全曲中位速度的比例阈值，不是固定分位数）。
  alphaTex 语法已实测：note 修饰写在弦号和时值之间（`3.4{h}.8`），beat 修饰写在
  时值之后（`3.4.16{gr}`），多个属性必须在同一个花括号块里。`{h}`/`{sl}` 由
  alphaTab 链接到同弦下一音，因此 origin 到 destination 之间不能隔着休止符、
  tie 延续或装饰音（emitter 有对应后处理；跨小节/非 2 的幂长度时标记会被丢弃，
  非幂长音的标记移到最后一个 tie 延续 token 上）。
- 量化内部按 32 分网格计算，但普通音符仍吸附到 16 分网格；只有装饰音（grace/hammer/slide）
  在短于 16 分时保留 32 分分辨率。同音相邻的音**不合并成 tie**——贝斯弦在两次
  拨弦间持续振动，gap=0 的同音对是重复拨弦（第二 onset 落在网格点上），不是延音。
- `--plain` 关闭全部技法检测（含 32 分之外的修饰），用于 A/B 对比；`bass.stats.json`
  新增 `articulations` 计数（grace/slide/hammer/ghost/dead/accent/absorbed）。

## 不要做

- 不要同时跑多个转谱任务。
- 不要删除 `data/output/projects/` 下的用户任务，除非用户明确要求。
- 不要修改 `vendor/` 或提交 `data/`、`.cache/`、`node_modules/`。
- 不要假设 `bass.gp` 是最新版；优先看 `bass.edited.gp`。
