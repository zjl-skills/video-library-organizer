# video-library-organizer

根据已有文件名、目录和元数据识别剧集，整理季集编号、字幕、海报与预览图，生成适合飞牛影视等媒体库的目录结构。

这是一个 Codex skill，支持电视剧、动画、单片电影，以及按“课程 / 单元 / 课次”编排的本地视频。它先盘点已有线索，再预览要生成的目录。经过核查仍无法确定的剧名、集序或版本，会集中询问使用者，得到明确答复后才执行相关变更。

## 安装与使用

在 Codex 里可以直接使用这条安装指令。

> 使用 $skill-installer 安装 GitHub 仓库 `zjl-skills/video-library-organizer` 中的 `skills/video-library-organizer`。

也可以将 [技能目录](skills/video-library-organizer) 整个复制到本机 Codex 的 `skills` 目录下，保留目录名 `video-library-organizer`。在新会话中可以这样调用。

> 使用 $video-library-organizer 把我指定的片源整理到电视剧媒体库。保留中文集名和双语字幕，补齐海报与逐集预览，无法判断的分季先问我。

也可以只要求“检查现有媒体库缺哪些图”“把两个教学单元整理成一门课程”，或者“按电影名和年份整理这些单片，分别保留国语和原声版”。

## 直接运行

核心工具使用 Python 3.9+ 标准库。读取容器标签或生成图片时需要 FFmpeg 和 ffprobe。在克隆好的仓库根目录运行下面的命令，把示例路径换成实际目录。示例中的 `work` 是已有的任务工作目录。

```text
python skills/video-library-organizer/scripts/organize.py scan "incoming" --out "work/inventory.json"
python skills/video-library-organizer/scripts/organize.py plan "incoming" "library" --previews --out "work/plan.json"
python skills/video-library-organizer/scripts/organize.py apply "work/plan.json" --journal "work/run.json"
```

可以在 `scan` 或 `plan` 时传入 `--decisions "work/decisions.json"`，复用已经核实的作品、分季范围、版本或字幕配对。默认复制，需要移动时在规划阶段加 `--move`。撤销用 `undo "work/run.json"`。原有封面优先保留，`--covers` 提供从正片生成本地海报和背景的离线选项。联网核对分集、寻找公开海报由执行技能的代理按需完成。

详细说明见 [整理流程](skills/video-library-organizer/SKILL.md)、[决策文件示例](skills/video-library-organizer/references/decisions.md) 和 [执行、飞牛目录与恢复](skills/video-library-organizer/references/operations.md)。

运行 `python -m unittest discover -s tests -v` 可用临时片源验证识别、配对、归档与撤销。装有 FFmpeg 时，还会运行真实视频抽帧测试。
