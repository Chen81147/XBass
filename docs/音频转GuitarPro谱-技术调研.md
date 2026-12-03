# 音频自动转 Guitar Pro 谱：技术调研（2026-12 复核版）

> 调研日期：2026-12-03　｜　项目：XBass　｜　代码：`~/music/xbass`
> 目标：导入歌曲，自动出指定乐器（贝斯优先）的六线谱/四线谱，可校对、可导出 `.gp` / `.gp5`
> 定位：**自用/非商业优先**；商用差异集中在第八节“风险”

---

## 〇、本次复核修正

| 原稿说法 | 复核结果 |
|---|---|
| Demucs MIT，直接用，不用犹豫 | **代码 MIT，预训练权重仅科研用途**。作者在 issue #327 说明权重不覆盖在 MIT 里；MUSDB18 本身是 CC BY-NC-SA，禁止商用 |
| TabSmith 是开源全链路 CLI，只输出 MusicXML 不做 UI | 仓库真实存在，但 **0 star、无 LICENSE（默认保留所有权利）**，2026-07-28 一次性上传；实际是 Tauri 桌面端 + Python 引擎，**有 UI**；量化固定 16 分/4/4 |
| 贝斯没有带指法标注的公开数据集 | **有，但小且非商用**：IDMT-SMT-Bass-Single-Track 17 条，逐音标注 string/fret，还标注 plucking/expression；吉他有 GuitarSet、GOAT |
| BandTab Studio 完成度高、开源 | **未能找到可靠来源**，已从清单移除；如你有链接可以补回 |
| alphaTab 是 MIT | **MPL-2.0**（文件级 copyleft，作为库使用没问题） |
| 导出三件套（MusicXML/gp5/gp7）都给 | **GP7 不能由 Python 直接写**：alphaTab 的导出 API 在 JS/C#/Kotlin；MuseScore 不能导出 GP；TuxGuitar 的 MusicXML 导入不可靠 |
| 贝斯 SDR ≈ 11 dB，吉他 2.6 dB | 贝斯 ≈ 11.3 dB 有据（BS-RoFormer / MUSDB18）；**吉他 2.6 dB 未找到原始出处**，且 guitar 不是 MUSDB 标准四轨，引用需谨慎 |
| MuScriptor 只是“多乐器转录” | 它还把 **BPM、拍号、小节线、tempo map、量化、MusicXML、分乐器 tab PDF** 一起做了；代价是权重 CC BY-NC |
| 贝斯 onset F1 约 0.69 | 对得上：STRUM（2026）在 htdemucs_6s 分轨后贝斯 onset F1 = **0.694**（±100ms） |

---

## 一、结论

- **可行，且已有成熟零件**。2026 年不需要自己发明转录/节拍/指法算法，主体是集成、调参、校对体验。
- **自用最快路径**：MuScriptor（转录 + 节拍 + 量化）→ MusicXML/alphaTex → alphaTab → GP7。**3–5 天可出 POC**。
- **商用最快路径**：Klangio API（直接买转录）或 Dettato（Apache-2.0）+ Beat This! + 自建指法；**不要直接商用 MuScriptor 权重和 Demucs 权重**。
- **瓶颈不再是模型**：量化已有现成方案；真正稀缺的是**校对 UI、评测集、分发/场景**。
- **贝斯仍是好的技术切口**（单音为主、四弦、分轨质量最好），但**市场已不是空白**：Tabtify、Songscription、Klangio 都支持贝斯。差异化要换维度：离线/隐私、中文歌、老师批量、5 弦/slap、极顺手的校对。
- **定位**：AI 出草稿 + 极顺手的校对工具，不承诺一键出成品谱。

---

## 二、流水线与难度

`音频 →（可选分轨）→ 转录 → 节拍/量化 → 指法映射 → 导出 → 校对`

| 阶段 | 干什么 | 自用首选 | 商用/备选 | 难度 | 工时占比 |
|---|---|---|---|---|---|
| 0 API 旁路 | 不自己做转录，直接买 | — | Klangio API | 低 | — |
| 1 分轨 | 从混音里抠出贝斯 | htdemucs_ft | Dettato 内置分组 / Klangio | 低 | 5% |
| 2 转录 | 音频 → 音符事件 | **MuScriptor**（small/medium） | Dettato（Apache-2.0） | 中 | 15% |
| 3 节拍/量化 | BPM/拍号/小节线/网格 | MuScriptor 内置 | **Beat This!** + 网格择优 | 中 | 20% |
| 4 指法映射 | 音高 → 弦号 + 品位 | TabSampler / Fretting-Transformer | 自写 DP + TabSampler | 中 | 15% |
| 5 导出 | gp5 / gp7 / MusicXML | alphaTab（GP7）、PyGuitarPro（GP5） | 同左 | 低 | 5% |
| 6 校对 UI | 播放对齐、改品、循环 | alphaTab + Wavesurfer | 同左 | **高** | **40%** |

**工期估算（自用，已有模型）**

| 目标 | 工作量 |
|---|---|
| POC：一首歌出 GP7，能播 | 3–5 天 |
| 贝斯初稿可用（自己愿意用） | 1–2 人月 |
| 产品级（多风格、多弦数、可对外） | 6–12 人月（窄场景） |

---

## 三、现成开源项目

| 项目 | 做什么 | 许可 | 可用性判断 |
|---|---|---|---|
| **MuScriptor**（Kyutai/Mirelo） | 多乐器转录 + 节拍/拍号/小节线/量化 + MusicXML/tab PDF | 代码 MIT / **权重 CC BY-NC 4.0** | ★★★★★ 自用首选；`--instruments` 可限定乐器；需 HuggingFace 登录 + 接受 NC 协议；`--format sheets` 需 MuseScore 4 |
| **Dettato**（kobimusic） | 音频 → 多轨 MIDI（转录/修复/分组/鼓，四个小模型共 28M） | **Apache-2.0（代码+权重）** | ★★★★ 商用最干净；9 个基准综合 F1 59.2；输出 performance MIDI，**不量化**；最弱是乐器分组 |
| **Basic Pitch**（Spotify） | 音频 → MIDI | Apache-2.0 | ★★★ 事实标准 baseline；TensorFlow/Python 3.11；贝斯单音够用，八度易错 |
| **Beat This!**（CPJKU） | beat + downbeat | MIT | ★★★★★ ISMIR 2024，无 DBN，509 star；可反推拍号 |
| **All-in-One**（mir-aidj） | tempo/beat/downbeat/段落 | MIT | ★★★★ 897 star；最后更新 2024-05，够用 |
| **Demucs**（Meta） | 分轨 | 代码 MIT / **权重仅科研** | ★★★★ 自用直接上；商用需换权重或买 API |
| **BS-Roformer / MSST** | SOTA 分轨 | 代码 MIT / 权重商用状态不明确 | ★★★★ 贝斯 SDR ≈ 11.3 dB（MUSDB18）；商用前先查权重许可 |
| **Fretting-Transformer** | MIDI → 弦/品 | 论文 + 开源实现 | ★★★★ 2025，T5 encoder-decoder；比纯规则 DP 更值得作为指法起点 |
| **open-fret** | Fretting-Transformer 实现 | MIT | ★★★ CPU 可跑，支持 capo/tuning（部分 WIP） |
| **TabSampler** | 音频 → 弦/品 + 不确定度 | MIT | ★★★★ Viterbi + forward-backward；输出 GP5/MusicXML/JSON/ASCII，适合做校对高亮 |
| **Guitab** | 独奏吉他 → gp5 | MIT | ★★★★ GuitarSet string+fret F1 0.838；手机录音退化到 0.685；干净录音约 85% 音符正确 |
| **taBello** | 离线桌面端全链路 | **GPL-3.0** | ★★★★ Electron/TS，beta；分轨、编辑器、视频看手、GP/MIDI/alphaTex 导出；GPL 不能闭源复用 |
| **TabSmith**（warjiang） | Tauri 桌面 + Python 引擎 | **无 LICENSE** | ★★ 架构可读，但不能当开源代码复用；量化固定 16 分/4/4 |
| **TabScribe**（ejq17） | 浏览器端谱面编辑器 | MIT | ★★★ 音频只支持单音；GP/MusicXML/ABC 导入导出完整；可参考编辑器交互 |
| **alphaTab** | 谱面渲染 + 播放 + GP3–8/MusicXML 读写 + GP7 导出 | **MPL-2.0** | ★★★★★ 前端事实标准；Node.js 可做服务端导出 |
| **PyGuitarPro** | GP3/4/5 读写 | **LGPL-3.0** | ★★★★ 写 gp5 用它；0.11（2026-05）仍维护 |
| **guitar-pro-mcp** | PyGuitarPro 的 MCP 封装 | 开源 | ★ 只覆盖落盘，只测过 gp5，无音频能力 |

**TabSmith 的正确用法**：只读它的 `fretboard.py`（DP 代价函数）和 `arranger.py`（难度分级）思路，不复制代码。它的 SPEC 里把 string/fret 当 `textExpression` 写进 MusicXML，不是真正的 `<technical><string>/<fret>`；如果实现没改，Guitar Pro / alphaTab 不会把它当六线谱。

---

## 四、商业产品与 API（2026-12）

| 产品 | 贝斯 | 输入 | 导出 | 关键点 |
|---|---|---|---|---|
| **Tabtify** | 4/5/6 弦 | 音频、YouTube/TikTok/Instagram、MIDI、PDF/照片 | GP、MIDI、PDF、MusicXML、alphaTex | 编辑器免费，AI 转换 Pro/Max；底部标注 alphaTab 渲染 |
| **Songscription** | 吉他/贝斯/double bass/多乐器 | 音频/视频、YouTube、MIDI/MusicXML、PDF/照片 | GP、MusicXML、MIDI、PDF | 有编辑器 + AI 助手 Annie；API/批量可邮件谈 |
| **Klangio API** | 支持 | 音频 | **GP5**、MusicXML、MIDI、PDF | 还卖分轨、beat tracking、strum/chord；官方称 1500 万+ 次转录 |
| **Moises** | 分轨 + 和弦/tab 显示 | 音频 | 偏练习 | 不是完整 GP 工作流 |

**启示**：贝斯不是空白；如果做产品，别只卖“能出贝斯谱”，要卖“出得更顺、改得更快、离线/隐私/中文歌/批量”。

---

## 五、八个真正的坑

1. **量化不是四舍五入**。要在 16 分 / 三连音 / 摇摆几种网格里按整曲代价择优，配合 downbeat 与拍号推断。只按 16 分量化会直接丢掉三连音。MuScriptor 已内置网格选择；Dettato 不量化，需要自己补。
2. **低频八度错误**。贝斯基频常低于 60Hz，谐波少，容易整体差一个八度。需要谐波求和 + 音域先验；5 弦低 B（31Hz）单独处理。
3. **可读性 ≠ 准确率**。换把、空弦、跨弦、休止、连音线，用户感知的“准”有一半来自排版和指法是否顺手。Fretting-Transformer / TabSampler 比纯规则 DP 更值得参考。
4. **没有校对编辑器就是废品**。音频同步播放 + 点击改品 + 小节循环，是唯一能做出差异化的地方。对标 Soundslice / Tabtify / taBello 的交互。
5. **评测数据不是“完全没有”**。IDMT-SMT-Bass（17 条，string/fret，CC BY-NC-ND）、GuitarSet（吉他，string/fret/beat）、GOAT（5.9h 电吉他，仅研究）都存在；但**商用友好且足够大的贝斯指法集没有**，自建 30–50 首仍是必须投入。
6. **模型/数据许可比 GP 格式更危险**。Demucs 权重仅科研、MUSDB18 非商用、MuScriptor 权重 NC、GOAT 仅研究、IDMT 是 NC-ND。自用无所谓；商用必须逐项查。
7. **乐器分组会错**。Dettato 作者自己说最弱是把音符分到正确乐器轨（爵士里萨克斯音符可能跑到钢琴轨）。贝斯优先正好绕开；如果做全乐队，必须解决。
8. **GP 导出链路不是“三件套随便给”**。GP5 用 PyGuitarPro；GP7 用 alphaTab（JS/Node/.NET）；MusicXML 只做交换。MuseScore 不能导出 GP，TuxGuitar 的 MusicXML 导入也不可靠；music21 的 tablature 在和弦上有已知 bug。

---

## 六、技术选型

**硬约束**：模型推理用 Python（PyTorch 生态）；谱面渲染/编辑用 alphaTab；导出 GP7 必须经过 alphaTab 的 JS/Node/.NET 运行时。

### 四条路线

| 维度 | A. 全 Python 单体 | B. 推理服务 + 独立前后端 | C. 桌面本地 | D. 本地服务 + 浏览器 |
|---|---|---|---|---|
| 形态 | FastAPI + 模板/React 内嵌 | Python worker + 任意后端 + SPA | Tauri/Electron + Python sidecar | 本地 FastAPI + 浏览器（localhost） |
| 上手速度 | 最快 | 中 | 中 | **最快** |
| 部署成本 | 低 | 中 | 零服务端 | 零服务端 |
| 离线能力 | 可 | 难 | 原生 | **可（不上传）** |
| 适合阶段 | MVP 验证 | 产品化、多用户 | 打“隐私/离线”卖点 | **自用/小团队首选** |
| 风险 | 后期拆分麻烦 | 早期过度设计 | 打包/模型体积/跨平台 | 浏览器兼容/本地端口 |

**推荐**：自用先走 **D**（本地 FastAPI + 浏览器 + alphaTab），不上传音频、不打 2GB 桌面包；验证后再决定是否包 Tauri。商用再按 B 演进。

### 各层候选

| 层 | 选项 | 建议 |
|---|---|---|
| 推理编排 | 直接脚本 / FastAPI / Gradio | POC 用脚本；产品用 FastAPI |
| 任务队列 | RQ、Arq（轻）/ Celery（重） | 单机 RQ/Arq，MVP 可同步 |
| 存储 | SQLite → Postgres | 先 SQLite |
| 前端 | React / Vue / Svelte | 跟 alphaTab 集成都简单；推荐 React |
| 谱面引擎 | alphaTab / VexFlow（仅渲染） | alphaTab：能读 GP、能播放、能导 GP7 |
| 导出 | GP7（alphaTab）、GP5（PyGuitarPro）、MusicXML | 三件套都给，但路径不同 |
| 部署 | 本地 CPU / 云按需 GPU | 单曲 30s–2min；CPU 也能忍，但 MuScriptor 1.3B 在 CPU 上偏慢 |

### 导出链路（重要）

```text
Python 转录 → MIDI / MusicXML / alphaTex
                    │
                    ├─ alphaTab (浏览器或 Node) → .gp (GP7)
                    └─ PyGuitarPro (Python) → .gp5
```

- **alphaTex** 是 Python → alphaTab 最轻的桥：文本格式，`fret.string.duration` 直接表达弦/品，alphaTab 可导入并导出 GP7。
- **MusicXML** 适合和 MuseScore/Sibelius 交换，但不要假设它自动带指法；要写 `<technical><string>/<fret>`，并注意 music21 的和弦 bug。
- **GP7 导出**：alphaTab 官方支持 Node.js，可在服务端批量导出；浏览器端导出更简单。

---

## 七、分期计划

| 阶段 | 时间 | 做什么 | 验收 |
|---|---|---|---|
| **P-1 可行性** | 3–5 天 | MuScriptor 跑 5 首（流行/摇滚/放克/爵士/华语），对比全混音 vs 贝斯分轨；用 Klangio 免费额度当质量天花板 | 至少 3 首“能连续听完不出戏”；知道 MusicXML 是否带 string/fret |
| **P0 打通链路** | 2–3 周 | CLI：分轨 → 转录 → 节拍 → 量化 → 指法 → alphaTex → GP7；10 首错误分布 | 能稳定出 GP7；错误分类表成型 |
| **P1 校对编辑器** | 4–6 周 | 波形同步、点击改品/改弦、AB 循环、撤销、GP5 导出 | 改 10 个错音 ≤ 1 分钟 |
| **P2 质量工程** | 持续 | 30 首校准集、5/6 弦、slap/闷音/滑音、批量、中文 UI、离线打包 | 10 首平均主观评分 ≥ 3.5 |

---

## 八、风险

| 风险 | 说明 | 应对 |
|---|---|---|
| **模型/数据许可** | Demucs 权重仅科研；MUSDB18 非商用；MuScriptor 权重 NC；GOAT 仅研究；IDMT 是 NC-ND | 自用可忽略；商用换 Dettato（Apache）/ Klangio API，或买授权数据重训 |
| 版权 | 处理商业录音自用没问题，做成公开曲库/服务会踩线 | 本地处理、不托管音频、不做公开曲库 |
| **竞品已覆盖贝斯** | Tabtify/Songscription/Klangio 都支持贝斯 | 差异化：离线/隐私、中文歌、老师批量、5 弦/slap、校对体验 |
| 隐私/DMCA | 上传音频到服务器有隐私和版权风险 | 本地优先、明确删除策略、不训练用户数据 |
| 格式 | GP 是专有格式，直接写 `.gp` 有法律灰区 | 用 alphaTab/PyGuitarPro 做互操作；注意商标，不捆绑 Guitar Pro 资源 |
| 预期管理 | 用户以为能一键出成品谱 | 文案定位“草稿 + 校对”，给不确定度高亮 |

**许可速查**

| 资产 | 许可 | 商用 |
|---|---|---|
| MuScriptor 代码 / 权重 | MIT / CC BY-NC 4.0 | 代码可，权重不可 |
| Dettato 代码+权重 | Apache-2.0 | 可 |
| Basic Pitch | Apache-2.0 | 可 |
| Demucs 代码 / 权重 | MIT / 仅科研 | 代码可，权重不可 |
| MUSDB18 | CC BY-NC-SA | 不可 |
| alphaTab | MPL-2.0 | 可（作为库） |
| PyGuitarPro | LGPL-3.0 | 可（保留可替换） |
| GOAT | 仅研究 | 不可 |
| IDMT-SMT-Bass | CC BY-NC-ND 4.0 | 不可 |
| taBello | GPL-3.0 | 不能闭源复用 |

---

## 九、下一步三件事

1. **质量上限验证**：MuScriptor vs Klangio vs Dettato+Beat This!，同 5 首歌对比；记录“能弹程度”。
2. **确认导出链路**：检查 MuScriptor 的 `score.musicxml` 是否带 `<technical><string>/<fret>`；带就直接 alphaTab → GP7，不带就用 TabSampler/Fretting-Transformer 补指法，再走 alphaTex。
3. **建 30 首校准集**：每首记录五类错误（错音/八度/节奏/指法/缺技巧），作为后续所有迭代的唯一标尺。

---

## 附录 A：自用版最小技术栈

| 层 | 选择 |
|---|---|
| 形态 | 本地 FastAPI + React（localhost，不上传） |
| 分轨 | htdemucs_ft（贝斯） |
| 转录 | MuScriptor small/medium |
| 节拍/量化 | MuScriptor 内置；fallback Beat This! |
| 指法 | MuScriptor tab 优先；否则 TabSampler |
| 渲染/编辑 | alphaTab + Wavesurfer.js |
| 导出 | GP7 alphaTab；GP5 PyGuitarPro |
| 存储 | SQLite |
| 评测 | 10 首起步，逐步到 30 首 |

## 附录 B：本机环境（2026-12-03）

- Apple Silicon，16GB RAM，磁盘剩余约 8GB（注意模型体积）
- Python 3.11（uv 管理），Node 22，Git 2.56
- Guitar Pro 8 已安装，可用于验证 `.gp` / `.gp5`
- MuseScore 4 未安装；MuScriptor `--format sheets` 需要它
- HuggingFace 直连不可用，需 `HF_ENDPOINT=https://hf-mirror.com`
- GitHub 直连不稳定，clone 失败时用 `codeload.github.com` 的 tar.gz

## 附录 C：参考链接

- MuScriptor: https://github.com/muscriptor/muscriptor
- Dettato: https://github.com/kobimusic/dettato
- Beat This!: https://github.com/CPJKU/beat_this
- All-in-One: https://github.com/mir-aidj/all-in-one
- Fretting-Transformer: https://arxiv.org/abs/2506.14223
- open-fret: https://github.com/Sidmaz666/open-fret
- TabSampler: https://github.com/Afillex/TabSampler
- Guitab: https://github.com/DanieleMorotti/guitab
- taBello: https://github.com/JackF007/taBello
- alphaTab: https://alphatab.net/docs/features/export/export-to-guitar-pro-7
- PyGuitarPro: https://pypi.org/project/PyGuitarPro/
- Tabtify: https://tabtify.com
- Songscription: https://songscription.ai/faq
- Klangio API: https://klang.io/api
- IDMT-SMT-Bass: https://zenodo.org/records/7544099
- GOAT: https://arxiv.org/abs/2509.22655
- STRUM (bass onset F1): https://arxiv.org/abs/2605.12135
- Demucs 权重许可讨论: https://github.com/facebookresearch/demucs/issues/327
- MUSDB18 许可说明: https://source-separation.github.io/tutorial/data/musdb18.html