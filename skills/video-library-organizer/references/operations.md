# 执行、图片与恢复

## 常用方式

以下示例在技能的 `scripts` 目录执行，或改为脚本的实际路径。`SRC` 是原始片源目录，`LIB` 是容纳作品目录的媒体库父目录。控制文件用新的文件名，便于回查历次结果。媒体库位于片源树内部时，扫描范围会把新输出再次当作输入，此时应把 `SRC` 收窄到实际片源，或选择独立目标。已归档目录也可指定为 `SRC`，把它的上级作为 `LIB`。

```text
python organize.py scan "SRC" --probe --out "WORK/inventory.json"
python organize.py plan "SRC" "LIB" --decisions "WORK/decisions.json" --previews --out "WORK/plan.json"
python organize.py apply "WORK/plan.json" --journal "WORK/run.json"
python organize.py undo "WORK/run.json"
```

- `scan`、`plan` 读取片源，把 JSON 输出到终端或指定的新文件。诊断和预览都可以独立使用。计划中的 `ready` 是已辨认的媒体数量，`existing` 是保留项，`operations` 列出源、目标、内容或图片处理方式。
- `apply` 在写入前按原决策重建计划。新增冲突、源文件被替换或目标已有不同内容，均需重新检查。对已存在且相同的媒体、已经有图的目标，只作核验。执行日志记录每个新建文件的身份与哈希。日志旁的 `.lock` 用于协调对同一本日志的并发操作。
- 默认复制。使用者要求移动时，在生成计划时加 `--move`。先完整发布所有新文件，再核实目标与源内容并移除已成功迁移的原路径。同盘支持时会用硬链接过渡，跨盘或不支持硬链接的文件系统采用复制验证。因此大批移动应预留足够空间。共享海报、原始目录和仍需保留的元数据可继续留在来源位置。
- 遇到执行错误会尝试撤销本次已发布的变动。进程异常退出后，核对原日志并运行 `undo`。如果目标已被他人修改，工具保留现场并指出冲突。先向使用者确认处置方式。撤销只处理本次日志列出的文件和本次新建的空目录。计划与日志应使用本次任务自己生成的文件。
- 重新扫描同一片源时，相同的目标无需再复制。移动后原文件路径已变化，可扫描新的媒体目录，或将下一次新增素材单独作为来源。旧决策中的失效路径会被指出，应将仍适用的规则用于当前输入。

## 飞牛影视目录示例

```text
媒体库/
  动画片名 (2017)/
    tvshow.nfo
    poster.jpg
    fanart.jpg
    season01-poster.jpg
    Season 01/
      season.nfo
      poster.jpg
      S01E01 - 初次相遇.mp4
      S01E01 - 初次相遇.nfo
      S01E01 - 初次相遇.zh-Hans.srt
      S01E01 - 初次相遇-thumb.jpg
  电影片名 (2020)/
    电影片名 (2020).mkv
    电影片名 (2020).nfo
    poster.jpg
    fanart.jpg
```

默认复用本地的 JPEG、PNG 或 WebP，后缀随实际素材保留。优先保留媒体库中的自选图片。公开作品找不到已核实的海报时，可用正片截图作为本地封面。FFmpeg 和 ffprobe 是抽帧及容器探测的可选依赖。已知片源存在特别宽高比、烧录双语字幕或多数画面是片头时，应抽查生成结果，必要时按具体视频换帧。

在现有库上运行 `plan --only-art --previews --covers` 可以预览补图。确认目标指向同一视频，并将命名参数与现有布局对齐。对已有 NAS 副本，可按相对路径同步本次新增的图片和 NFO。飞牛影视可在媒体库高级设置中优先读取本地 NFO 和图片。扫描后打开具体作品，检查季选择和分集预览。[飞牛官方媒体库说明](https://help.fnnas.com/articles/v1/media/media_install)

公共资料可参考 [Kodi 剧集 NFO](https://kodi.wiki/view/NFO_files/TV_shows) 和 [Kodi 分集 NFO](https://kodi.wiki/view/NFO_files/Episodes)。其他播放器的命名及读图行为以目标产品为准。
