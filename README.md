# XBass

音频 → 贝斯四线谱/六线谱 → Guitar Pro。先做贝斯，后续再扩吉他。

## 状态（2026-12-03）

- 阶段：**POC + 最小编辑器已跑通**
- 已验证链路：`Dettato（30s 真实歌曲）→ MIDI → alphaTex → .gp（GP7）`
- 已验证：生成的 `.gp` 能被 alphaTab 重新读取，4 弦贝斯调弦 `G2 D2 A1 E1`，Guitar Pro 8 已安装可人工打开确认
- 已验证：浏览器里上传 → 渲染标准谱+四线谱 → 点击音符 → 改弦/改品 → 撤销 → 导出 GP7（Playwright E2E 通过）
- 未完成：MuScriptor（权重 gated，需要 HF token）、GP5 导出、波形同步、MuseScore 4

## 目录

```text
xbass/
├── docs/           调研与设计文档
├── app/
│   ├── backend/     FastAPI + Python 3.11
│   └── web/         Node + alphaTab（后续加 React）
├── vendor/         第三方源码（只读参考，见 vendor/README.md）
├── data/
│   ├── input/      待转录音频（gitignore）
│   └── output/     转录产物（gitignore）
├── eval/           评测集与错误记录
└── scripts/        环境与 POC 脚本
```

## 快速开始

```bash
# 1. 一次性环境
scripts/setup.sh

# 2. 无 token 的 POC（Dettato，Apache-2.0）
scripts/poc_dettato.sh data/input/your-song.wav
# -> data/output/your-song.gp

# 3. MuScriptor（可选，质量更好；权重 CC BY-NC，需要 HF 账号）
export HF_TOKEN=hf_xxx
scripts/poc_muscriptor.sh data/input/your-song.wav small
```

> HuggingFace 直连不可用时，脚本默认走 `HF_ENDPOINT=https://hf-mirror.com`。
> PyPI 直连慢时，`setup.sh` 默认走阿里云镜像。

## 最小编辑器

```bash
# 终端 1：API
cd app/backend
.venv/bin/uvicorn main:app --reload --port 8000

# 终端 2：前端
cd app/web
npm run dev
# 打开 http://localhost:5173
```

功能：

- 上传音频，后台跑 Dettato，轮询进度
- alphaTab 渲染标准谱 + 四线谱
- 播放/暂停/停止、0.5–1.5x 变速
- 点击音符，在左侧改弦/改品，“应用”后重绘
- 撤销
- 导出 GP7，并把编辑后的 `.gp` 存回项目目录

![编辑器截图](docs/ui-editor.png)

## 当前流水线

```text
音频 → Dettato / MuScriptor → MIDI
     → scripts/midi_to_alphatex.py（贝斯 DP 指法）
     → alphaTex
     → alphaTab（Node）→ .gp (GP7)
```

后续会替换/增强的部分：

- 节拍/量化：先验证 Dettato 的 120 BPM 是否够用，不够接 Beat This!
- 指法：先用简单 DP，后续接 TabSampler / Fretting-Transformer
- 导出：GP7 已通；GP5 用 PyGuitarPro
- 界面：FastAPI + React + alphaTab + Wavesurfer，点击改品/循环

## 产物示例

`data/output/norwegian-wood-30s.gp` 是 30 秒真实歌曲的 POC 产物（本地测试，不提交音频）。
alphaTex 片段：

```text
\title "挪威的森林 (30s)"
\tempo 120
\ts (4 4)
\tuning (G2 D2 A1 E1)
\track ("Bass" "Bass") { instrument electricbass }
2.2.4 -.2.8 0.3.8 2.3.16 r.8 ...
```

## 许可

- MuScriptor：代码 MIT / **权重 CC BY-NC 4.0**，仅限非商业
- Dettato：**Apache-2.0（代码+权重）**，商用可用
- alphaTab：MPL-2.0
- PyGuitarPro：LGPL-3.0

## 文档

- [技术调研（2026-12 复核版）](docs/音频转GuitarPro谱-技术调研.md)
- [POC 记录（2026-12-03）](docs/POC-2026-12-03.md)
- [评测说明](eval/README.md)
- [第三方源码说明](vendor/README.md)