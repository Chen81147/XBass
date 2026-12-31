# API

XBass 后端默认监听本机 `127.0.0.1`，正式使用 / 应用模式下端口为 8000 → 8001 → 8002 中选一个空闲的；开发模式下 Vite `:5173` 会把 `/api` 代理到实际后端。完整任务示例：

```bash
# 上传并创建任务（自动分轨）
curl -F "file=@data/input/your-song.wav" http://127.0.0.1:8000/api/transcribe
# -> {"jobId":"your-song.wav"}（项目文件夹名，取自上传文件名）

# 轮询任务状态
curl http://127.0.0.1:8000/api/jobs/your-song.wav
```

## 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/transcribe` | 上传音频，创建任务（自动分轨）；可选表单字段 `title` / `artist` / `source_url` / `tuning`（`4` 或 `5`，默认 `4`） |
| `GET` | `/api/jobs` | 最近任务列表（不含垃圾桶） |
| `GET` | `/api/jobs/{id}` | 任务状态、阶段、进度、ETA |
| `GET` | `/api/jobs/{id}/log` | 任务日志（`tail` 可调） |
| `POST` | `/api/jobs/{id}/cancel` | 取消排队中 / 运行中的任务（终态 `cancelled`） |
| `GET` | `/api/projects/{id}` | 项目文件列表 |
| `GET` | `/api/projects/{id}/gp` | 下载 GP7（优先编辑版） |
| `PUT` | `/api/projects/{id}/gp` | 保存浏览器编辑后的 GP7 |
| `GET` | `/api/projects/{id}/alphatex` | alphaTex 文本 |
| `GET` | `/api/projects/{id}/midi` | MIDI |
| `GET` | `/api/projects/{id}/chords` | 每小节和弦识别结果（缓存于 `chords.json`，旧项目首次请求自动生成） |
| `GET` | `/api/projects/{id}/sync` | 乐谱小节对应的真实音频时间轴 `barStartSeconds`（旧项目自动回填 `tempo.json`） |
| `GET` | `/api/projects/{id}/stems` | 可用试听轨道（bass / drums / vocals / other） |
| `GET` | `/api/projects/{id}/stems/{name}` | 获取单条分轨音频（支持 Range，可拖动进度） |
| `POST` | `/api/projects/{id}/reveal` | 在系统文件管理器中打开分轨目录 |
| `POST` | `/api/projects/{id}/trash` | 逻辑删除：移入垃圾桶，保留文件 |
| `POST` | `/api/projects/{id}/restore` | 从垃圾桶恢复任务 |
| `GET` | `/api/trash` | 垃圾桶列表 |
| `DELETE` | `/api/trash` | 清空垃圾桶：物理删除所有项目 |
| `DELETE` | `/api/projects/{id}` | 物理删除单个任务（运行中不可删） |
| `POST` | `/api/reveal/data` | 在系统文件管理器中打开数据目录 |
| `POST` | `/api/reveal/logs` | 在系统文件管理器中打开日志目录 |
| `GET` | `/api/setup/status` | 首次启动组件状态 / 可选 profile |
| `POST` | `/api/setup/start` | 开始下载并安装组件（`?profile=cpu\|cuda\|mps`） |
| `POST` | `/api/setup/cancel` | 取消当前安装 |
| `GET` | `/api/setup/log` | 组件安装日志（内存中最近 400 行） |
| `POST` | `/api/client-log` | 前端上报错误，写入 `logs/xbass.err.log` |
| `GET` | `/api/health`（`/health` 同义） | 健康检查：版本、`apiVersion`、`root`、`home`、设备、`setupReady`、上传上限等 |

任务状态机最终态：`done` / `error` / `interrupted` / `cancelled`。`job.result` 包含质量字段（`notes`、`bars`、`droppedNotes`、音域、移调、原调等）和检测到的拍号 `timeSignature`（如 `6/8`，旧任务或回退时为 `4/4`），供 MCP 等外部客户端判断空谱 / 半首谱。

外部客户端（MCP）依赖的契约见 [AGENTS.md](../AGENTS.md) 的「外部客户端 / MCP」一节；修改 `/api/health`、`/api/transcribe`、`/api/jobs/{id}/cancel` 等字段前请同步检查 `xbass-mcp`。
