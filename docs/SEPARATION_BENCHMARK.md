# 分轨与转谱质量评测记录

本文汇总本地的分轨方案对比结论，以及一个可复现的「生成谱 vs 参考 GP」音符级评测脚本。
所有评测都在本机离线完成，不上传音频，不接入云端分轨服务。

## 1. 分轨模型对比结论

测试曲目：`/Users/cody/Music/精选集汇总/10.Isnt She Lovely/` 前 45 秒（24 秒转录片段，CPU），
同一 Dettato 流水线与 `midi_to_alphatex.py`。详细数据来自 xbass-mac 的实测
（`docs/SEPARATION_BENCHMARK.md`，2026-12-27，macOS arm64 / 16GB）。

| 方案 | 45s 耗时 | 峰值内存 | 权重 | 相对 Demucs 的 SI-SDR | 转录 F1（相对 4 模型共识） | 结论 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| htdemucs（本仓库默认） | 9.4s（MPS） | 988MB | 80MB | 参考 | 0.981 | 继续作为质量基准 |
| Spleeter 4stems ONNX | 9.7s（CPU） | 1.2GB | 76MB | 4.15 dB | 0.860 | 偏薄、泛音少，但权重许可最清楚 |
| SC-Former Small | 68s（CPU） | 1.2GB | 40MB | 10.63 dB | 0.945 | 音质/转录最接近 Demucs，需确认许可与提速 |
| SCNet XL IHF | 674s（CPU） | 9GB | 214MB | 11.04 dB | 0.679 | 太慢、内存过高，且让 Dettato 误检翻倍，不采用 |

要点：

- **当前 XBass 继续使用 `htdemucs`**（本地、质量最好）；SC-Former Small 是唯一值得继续评估的
  升级候选，但要先解决 CPU 速度和训练数据许可问题。
- **不要恢复 `htdemucs_ft`**：约慢 11 倍，听感和制谱收益都不明显。
- 高 SDR 不等于更适合 Dettato（SCNet 的 bass stem 产生约 103 个原始音符，误检明显）。
- 任何分轨方案升级都应先跑「同一首 bass.wav 的转录 A/B」，看下游音符 F1，而不是只看 SDR。

## 2. 生成谱 vs 参考 GP 的音乐级评测

`scripts/evaluate_against_gp.py` 把生成的 `.alphatex` / `.gp` 和参考 GP 按音符（音高 + 起音）
对齐，输出 precision / recall / F1 与平均起音误差（四分音符拍）。重复段会自动展开；生成谱
与参考谱开头存在空小节偏移时用 `--auto-shift` 自动对齐。

```bash
# 比较生成谱与参考 GP（需要 Node 和 app/web 的 alphaTab 依赖）
.venv/bin/python scripts/evaluate_against_gp.py path/to/bass.alphatex \
  "/path/to/reference.gp" --auto-shift --max-bars 12 --tolerance 0.2
```

依赖 `app/web/scripts/score-notes.mjs`（通过 alphaTab 读出两份谱的音符事件）。

### 示例：《Isn't She Lovely》前 12 小节（参考重复段之前）

| 版本 | F1 | Precision | Recall | 平均起音误差（拍） |
| --- | ---: | ---: | ---: | ---: |
| 旧版 16 分网格（二进制） | 0.818 | 0.818 | 0.818 | 0.097 |
| 三连音/摇摆网格（本次新增） | **0.840** | **0.840** | **0.840** | **0.041** |

参考谱本身以三连音八分音符为主（约 320 ticks）；旧版 16 分网格把三连音音符吸附到
1/4 拍附近（误差约 0.08~0.10 拍），三连音网格能落到 1/3 拍（误差约 0.03~0.04 拍）。
注意：参考谱只覆盖全曲前段且含反复；超过反复点后生成谱按整曲线性展开，比较时限制
`--max-bars` 到反复段之前更可靠。
