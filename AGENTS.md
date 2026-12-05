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
# 后端
cd app/backend
.venv/bin/uvicorn main:app --reload --port 8000

# 前端（另一个终端）
cd app/web
npm run dev
# http://localhost:5173
```

Vite 已把 `/api` 代理到 `http://127.0.0.1:8000`，前端不要写死后端地址。

后端在 import 时自动加载仓库根目录 `.env`；`poc_dettato.sh` 也会 source 它。
环境变量重点：

- `XBASS_DEVICE`：macOS 默认 `mps`，其他平台 `cpu`。
- `XBASS_CHUNK_SECONDS`：长音频分段长度，默认按内存自动选 30/60/90 秒。
- `XBASS_MAX_WORKER_MB`：worker 内存看门狗，超限直接中止任务。
- `XBASS_JOB_TIMEOUT`：单任务超时，默认 7200 秒。
- `HF_HOME` / `HF_ENDPOINT`：模型缓存和 Hugging Face 镜像。
- `XBASS_BEAT_CHECKPOINT`：Beat This! 本地 checkpoint 路径。

## 常用命令

```bash
# 整条 CLI 流水线（不经过 Web）
scripts/poc_dettato.sh data/input/your-song.wav

# 单独跑转录 worker
.venv/bin/python scripts/dettato_worker.py audio.wav --out data/output/dettato

# MIDI -> alphaTex（--key 支持 12 个大调；省略则自动检测原调）
.venv/bin/python scripts/midi_to_alphatex.py bass.mid -o bass.alphatex --key D

# alphaTex -> GP7（从 app/web 运行，路径相对 app/web）
cd app/web
npm run gp7 -- ../../data/output/song.alphatex ../../data/output/song.gp
```

## 验证顺序

仓库没有 jest/pytest/eslint。按改动类型选择验证强度：

- 纯前端样式/布局：只跑 `npm run typecheck` + `npm run build`，不跑 Playwright。
- 涉及转录、播放、alphaTab、文件接口、任务流程：再跑对应的 Playwright 聚焦验证。

提交前至少跑：

```bash
cd app/web
npm run typecheck
npm run build

cd "$(git rev-parse --show-toplevel)"
app/backend/.venv/bin/python -m py_compile app/backend/main.py
.venv/bin/python -m py_compile scripts/dettato_worker.py scripts/midi_to_alphatex.py scripts/detect_tempo.py
```

## E2E / 单点验证

Playwright 脚本需要前后端都已启动：

```bash
cd app/web
node scripts/e2e.mjs
E2E_PROJECT=<8位jobId> node scripts/editor-e2e.mjs
```

- `e2e.mjs` 默认上传 `data/input/norwegian-wood-30s.wav`，可用 `E2E_AUDIO` 覆盖。
- `editor-e2e.mjs` 需要一个已完成项目，默认 `05482624`，可用 `E2E_PROJECT` 覆盖。
- 两个脚本都把 Chrome 路径写死为 macOS 的
  `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`，其他平台要改。
- `editor-e2e.mjs` 会覆盖 `docs/ui-editor.png`，跑完注意检查是否要恢复。
- 没有单元测试；需要聚焦验证时，直接用 Playwright 打开页面检查 DOM / `window.__xbassApi`。

## 架构与数据流

```text
上传
  → dettato_worker.py（根 .venv，长音频分段 + 去重 + 内存看门狗）
  → bass.mid
  → Beat This! 检测 BPM
  → midi_to_alphatex.py（贝斯轨选择 + DP 指法 + 调式移调）
  → bass.alphatex
  → node app/web/scripts/alphatex-to-gp7.mjs
  → bass.gp
```

任务目录：`data/output/projects/<jobId>/`

- `job.json` / `job.log`
- `bass.mid`
- `bass.alphatex`
- `bass.gp`
- `bass.edited.gp`（浏览器编辑后回存）

`jobId` 固定是 8 位小写十六进制。服务重启会把运行中的任务标记为
`interrupted`，旧任务不能续跑，只能重新上传。

同一时间只允许一个 Dettato 任务（后端有 semaphore）。长音频任务可能跑几分钟，
不要并行开多个转谱任务。

## 非显而易见的约束

- `/api/projects/{id}/gp` 优先返回 `bass.edited.gp`，其次才是 `bass.gp`。
  浏览器里的改弦/改品、移调、歌曲名/作者修改都会回存到 `bass.edited.gp`。
- 删除分两种：
  - `POST /api/projects/{id}/trash`：逻辑删除，写 `job.json` 的 `trashed` 标记，文件保留。
  - `DELETE /api/trash`：清空垃圾桶，物理删除所有逻辑删除任务。
  - `DELETE /api/projects/{id}`：物理删除单个项目，UI 不再直接使用。
- 运行中/排队中的任务不能删除。
- 前端持久化键：`xbass:lastJobId`、`xbass:theme`、`xbass:staveProfile`、`xbass:key:<jobId>`、
  `xbass:playback`（音色/音量/节拍器/预备拍/循环/速度）、`xbass:sidebarCollapsed`、
  `xbass:railCollapsed`（左侧栏/上方流程与乐谱详情折叠状态）。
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

## 已知限制

- 只处理 4/4、16 分网格；三连音/摇摆未处理。
- 指法是简单 DP，不是最优演奏指法。
- Dettato 输出 performance MIDI，不做量化。
- 只导出 GP7，GP5 未接。
- 长音频分段会带来轻微边界差异；分段太短会导致分轨命名不稳定。
- BPM 检测依赖本地 Beat This!，弱节奏或变速歌曲可能偏差。

## 不要做

- 不要同时跑多个转谱任务。
- 不要删除 `data/output/projects/` 下的用户任务，除非用户明确要求。
- 不要修改 `vendor/` 或提交 `data/`、`.cache/`、`node_modules/`。
- 不要假设 `bass.gp` 是最新版；优先看 `bass.edited.gp`。
