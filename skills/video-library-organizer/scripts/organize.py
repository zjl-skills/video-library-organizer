#!/usr/bin/env python3
"""Command-line entry point. Scan and plan are read-only with respect to media."""

import argparse
import sys
from pathlib import Path

from execute import apply, undo
from library_io import absolute, dumps, read_json
from plan import build
from recognize import inventory, unused_rules


def output(data, filename):
    if not filename:
        print(dumps(data), end="")
        return
    path = absolute(filename)
    if path.suffix.lower() != ".json":
        raise ValueError("输出请使用新 JSON 文件")
    with path.open("x", encoding="utf8") as out:
        out.write(dumps(data))


def parser():
    cli = argparse.ArgumentParser(description="从片源线索整理可复核的本地媒体库")
    commands = cli.add_subparsers(dest="action", required=True)
    scan = commands.add_parser("scan", help="读取逐文件证据、附件与待确认项")
    plan = commands.add_parser("plan", help="预览归档路径与将生成的文件")
    for sub in (scan, plan):
        sub.add_argument("source", type=Path)
        sub.add_argument("--decisions", type=Path, help="已核实的映射或使用者答复")
        sub.add_argument("--probe", action="store_true", help="同时读取容器标签与片长")
        sub.add_argument("--out", type=Path, help="写入新 JSON 文件，默认输出至终端")
    plan.add_argument("library", type=Path, help="目标媒体库，通常为所有剧集目录的上级")
    plan.add_argument(
        "--move",
        action="store_true",
        help="完整校验后移动视频及已配对的同名附件，默认复制",
    )
    plan.add_argument("--prefix", action="store_true", help="在季集号前加剧名")
    plan.add_argument(
        "--no-labels",
        dest="labels",
        action="store_false",
        help="文件名仅保留季集号及版本",
    )
    plan.add_argument(
        "--previews", action="store_true", help="缺少分集或电影预览图时从正片提取"
    )
    plan.add_argument(
        "--covers", action="store_true", help="缺少海报和背景时从正片制作本地图片"
    )
    plan.add_argument(
        "--only-art", action="store_true", help="仅为已归档在目标位置的视频补图"
    )
    plan.add_argument(
        "--ready-only", action="store_true", help="仅处理明确的独立项目，继续列出疑点"
    )
    commit = commands.add_parser("apply", help="重验并执行未变动的计划")
    commit.add_argument("plan", type=Path)
    commit.add_argument(
        "--journal", type=Path, required=True, help="本次操作的新 JSON 日志"
    )
    reverse = commands.add_parser("undo", help="按本次日志核验并恢复")
    reverse.add_argument("journal", type=Path)
    return cli


def main():
    args = parser().parse_args()
    if args.action in {"scan", "plan"}:
        root = absolute(args.source)
        rules = read_json(args.decisions) if args.decisions else {}
        if args.action == "scan":
            rows, loose, ignored, _ = inventory(root, rules, args.probe)
            data = {
                "source": str(root),
                "items": rows,
                "unmatched_attachments": loose,
                "ignored": ignored,
                "unused_rules": unused_rules(rows, rules),
            }
        else:
            opts = {
                k: getattr(args, k)
                for k in (
                    "probe",
                    "move",
                    "prefix",
                    "labels",
                    "previews",
                    "covers",
                    "only_art",
                    "ready_only",
                )
            }
            data = build(root, args.library, rules, opts)
        output(data, args.out)
        if args.out:
            if args.action == "plan":
                print(
                    f"已确定 {data['ready']}，待确认 {len(data['review'])}，待配对附件 {len(data['unmatched_attachments'])}，文件操作 {len(data['operations'])}，阻止执行 {data['blocked']}"
                )
            else:
                print(f"读取 {len(data['items'])} 个视频，结果已写入 {args.out}")
    elif args.action == "apply":
        print(dumps(apply(args.plan, args.journal)), end="")
    else:
        undo(args.journal)
        print("已完成撤销核验")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"整理中止：{exc}", file=sys.stderr)
        sys.exit(2)
