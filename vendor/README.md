# vendor

第三方源码只读参考，不直接修改。`vendor/*` 默认不进主仓库。

| 目录 | 来源 | 许可 | 用途 |
|---|---|---|---|
| `muscriptor/` | https://github.com/muscriptor/muscriptor | 代码 MIT / 权重 CC BY-NC 4.0 | 主力转录（自用 POC） |
| `dettato/` | https://github.com/kobimusic/dettato | Apache-2.0（代码+权重） | 商用干净备选 |
| `TabSampler/` | https://github.com/Afillex/TabSampler | MIT | 弦/品指法与不确定度参考 |

下载方式：GitHub 直连不稳定时用 `codeload.github.com` 的 tar.gz，而不是 `git clone`。

更新记录：

- 2026-12-03：首次拉取上述三个仓库的 `main` 分支快照。

| 目录 | 快照 commit |
|---|---|
| muscriptor | `2d8f3289cd65`（2026-11-29） |
| dettato | `097b0bd3061f`（2026-11-28） |
| TabSampler | `8279f581c6bf`（2026-10-08） |