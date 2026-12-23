<p align="center">
  <img src="app/web/public/favicon.svg" width="112" height="112" alt="XBass">
</p>

<p align="center">
  <a href="README.md">中文</a> | <a href="README.en.md">English</a>
</p>

> 本地音频 → 贝斯谱 → Guitar Pro 7。全部在本机完成，音频不上传云端。

XBass 是本地优先的音频转贝斯谱工具：先用 Demucs 分出贝斯轨，再用 Dettato 转录、Beat This! 检测速度，MIDI 转成 alphaTex，最后在浏览器里渲染、编辑、试听并导出 Guitar Pro 7。不需要账号，音频不出本机。

![XBass 主界面：转录完成后查看分轨波形、流程进度与可编辑谱面](docs/ui-main.png)

## 功能

- **本机处理**：上传音频后后台跑 Demucs + Dettato，音频不上传云端
- **先分轨再转录**：把混音拆成鼓 / 贝斯 / 人声 / 其他，只转录贝斯轨；结果页可逐轨试听，支持音量、静音、波形拖动，并与乐谱关闭 / 拖动 / 跟随联动
- **两段式流程**：选文件只准备任务，确认调式和贝斯弦数后点「开始转谱」才真正处理
- **五段流程栏**：分轨 → 转录 → 检测 BPM → 指法转谱 → 生成 GP 文件，逐节点显示耗时与状态；支持取消任务、全局 / 单任务日志和垃圾桶恢复
- **长音频保护**：按内存自动分段、重叠合并、MPS 缓存清理、内存看门狗
- **调式**：自动检测原调（大调 / 小调）；支持 12 大调 + 12 小调整体移调
- **四弦 / 五弦贝斯**：上传前可选标准四弦（EADG）或五弦（BEADG）；生成后可在乐谱信息里切换
- **浏览器编辑与播放**：五线谱 + 四线谱切换、独立简谱开关；点击音符改弦 / 改品、撤销、从该音试听；走带支持节拍器、预备拍、循环、0.5–2x 变速，可拖动谱面选择小节片段循环
- **音色**：顶部播放栏可切换贝斯音色并试听，不影响当前播放位置
- **首选项**：启动恢复上次项目、任务完成提示音、自定义快捷键、分轨试听配置、数据 / 日志目录、内置更新日志与关于页
- **导出**：GP7 与 PDF（中文显示正常）；编辑后的 `.gp` 会回存项目目录
- **MCP 接入**：通过独立 `xbass-mcp` 让 AI 客户端（WorkBuddy、Claude 等）调用本机 XBass 转谱

## 下载安装

请从 [Releases](https://gitee.com/kevin95/xbass/releases) 下载最新版安装包，不要下载源码压缩包。

- **macOS（仅支持苹果 M 系列芯片）**：下载 `XBass-<版本>-mac-arm64.dmg`，打开后把 XBass 拖入「应用程序」。仅支持 Apple Silicon（M 系列芯片）的 Mac，不支持 Intel 芯片 Mac，最低 macOS 14；应用未做签名 / 公证，首次打开如被拦截，请在应用上右键 →「打开」。
- **Windows x64**：下载 `XBass-<版本>-win-x64.zip`，解压后双击 `XBass.cmd` 启动。如弹出 SmartScreen 提示，选择「更多信息」→「仍要运行」。

运行环境：macOS 14+（仅支持苹果 M 系列芯片，不支持 Intel 芯片 Mac）或 Windows 10/11 x64，建议 16GB 内存。当前 Release 提供的是 **slim 包**（约 36–69MB）：首次启动会在网页向导里联网下载推理引擎、模型、Node 和 ffmpeg（Windows 有 NVIDIA 显卡时可选择 CUDA，下载量约 2.4GB；CPU 约 560MB），下载完成后即可离线使用。组件与作品保存在用户目录（macOS `~/Library/Application Support/XBass`，Windows `%LOCALAPPDATA%\XBass`），覆盖安装不会丢失。

从源码运行、开发调试或自行构建安装包，见 [开发与配置](docs/DEVELOPMENT.md) 与 [打包说明](docs/PACKAGING.md)。

## 使用方式

1. 打开 XBass，拖入或选择音频（mp3 / wav / flac / m4a / aac / ogg / aiff / mkv / webm 等）
2. 在流程图右侧选择调式（默认「原调（自动检测）」）和贝斯弦数，点「开始转谱」
3. 等待五段流程完成；需要排查时可展开「任务日志」，也可以随时取消任务
4. 完成后可播放谱面、切换音色与速度、拖动小节循环，或在下方试听条里单独听鼓 / 贝斯 / 人声 / 其他
5. 点击谱面音符，在右侧「选中音符」里改弦 / 改品；歌曲名、作者可在「乐谱信息」里修改
6. 在「乐谱设置」里切换谱面显示、简谱开关和分轨乐谱联动；顶部齿轮打开「首选项」，可配置快捷键、试听和启动行为
7. 「导出」菜单可下载 `.gp` 或 `.pdf`，编辑版本同时存回项目目录里的 `bass.edited.gp`
8. 任务可悬停删除或拖进垃圾桶（逻辑删除）；垃圾桶弹框里可恢复，「清空垃圾桶」才物理删除

![首选项：全局设置、快捷键和分轨试听](docs/ui-preferences.png)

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

## 已知限制

1. BPM 由本地 Beat This! 检测，弱节奏、变速或无鼓点的歌曲可能偏差
2. 只处理 4/4、十六分音符网格（短音按三十二分网格保留），三连音 / 摇摆未处理；指法是 DP 近似（低把位优先 + 减少换把），不是最优演奏指法
3. 演奏技法识别（击弦、勾弦、滑音、装饰音、幽灵音、闷音等）仍不够可靠，暂不视为已支持
4. 只导出 GP7，GP5 未接
5. 长音频分段和分轨回退可能带来边界差异或多余泛音；每个项目约占 70MB（bass.wav + 三轨 MP3）
6. 分轨固定使用本地 `htdemucs`，不提供云端精细分轨；贝斯很不清晰的混音转录质量有限
7. 安装包目前仅覆盖 Apple Silicon macOS 与 Windows x64，未签名 / 公证；Windows 包仅在 macOS 交叉构建并做过结构检查，尚未在真实 Windows 机器上完整验证；无自动更新，升级需覆盖安装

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

## 更多文档

- [开发与配置](docs/DEVELOPMENT.md)：从源码运行、开发 / 应用模式、环境变量、项目结构、测试
- [API](docs/API.md)：本机 HTTP 接口与 curl 示例
- [打包说明](docs/PACKAGING.md)：slim / offline 分发包构建、首次启动组件安装
- [V1.0.4 发布说明](docs/releases/V1.0.4.md)：安装包、平台要求和验证记录
- [更新日志](docs/changelog/V1.0.4.md)：当前版本 V1.0.4（更多版本见 `docs/changelog/`）
