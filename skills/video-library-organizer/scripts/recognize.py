"""Read-only evidence collection. A numeric filename alone never supplies a season."""

import json
import re
import subprocess
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

from library_io import AUDIO, SUB, VIDEO, relative_path, walk_files

NUM = r"[0-9一二三四五六七八九十百〇零两]+"
SE = re.compile(r"(?<![a-z0-9])s(\d{1,3})\s*[._ -]?\s*e(\d{1,4})(?!\d)", re.I)
X_EP = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![a-z0-9])", re.I)
EP_ONLY = re.compile(r"(?<![a-z0-9])(?:episode|ep|e)[ ._-]*(\d{1,4})(?![a-z0-9])", re.I)
SEASON = re.compile(r"^(?:season[ ._-]*0*(\d+)|s(\d{1,3}))$|第(" + NUM + r")季", re.I)
COURSE_DIR = re.compile(
    r"第(" + NUM + r")(?:章|单元|模块)|^(?:unit|module|chapter)[ ._-]*(\d+)(?:$|\b)",
    re.I,
)
NUMBERED = re.compile(r"^(\d{1,3})(?:\s*[.、_ -]\s*|$)")
CH_EP = re.compile(r"第(" + NUM + r")(集|话|講|讲|课|节)")
YEAR_DIR = re.compile(r"^(.+?)\s*[\(（]((?:19|20)\d\d)[\)）]$")
SPECIAL = re.compile(
    r"(?<![a-z0-9])(?:sp\d*|extra[s]?|special[s]?|trailer|ova|oad)(?![a-z])|预告|花絮|特别篇",
    re.I,
)
COMPOUND = re.compile(
    r"s\d+e\d+(?:\s*e\d+|\s*-\s*(?:s\d+)?e\d+|-\d{1,4}(?=$|[. _-]))|(?<![a-z])(?:cd|disc|part)\s*\d+(?!\d)|第[0-9一二三四五六七八九十]+[-~至]第?[0-9一二三四五六七八九十]+集|[（(][上下][）)]",
    re.I,
)
FIELDS = {
    "kind",
    "title",
    "year",
    "folder",
    "season",
    "episode",
    "episode_title",
    "edition",
    "tmdb_id",
    "skip",
    "reason",
    "single",
    "attachments",
}
GENERIC_DIRS = {
    "tv",
    "shows",
    "series",
    "downloads",
    "media",
    "video",
    "videos",
    "source",
    "input",
    "library",
    "电视剧",
    "剧集",
    "下载",
    "视频",
    "课程",
    "合集",
    "动漫",
    "电影",
    "待整理",
    "原始文件",
    "片源",
    "动画片",
}


def title_key(value):
    return re.sub(r"[\W_]+", "", str(value)).casefold()


def plausible_title(name):
    if name.casefold() in GENERIC_DIRS or re.search(r"合集|字幕|打包|全\d+集", name):
        return False
    opaque = re.fullmatch(
        r"(?:[a-f0-9-]{12,}|\d+|(?:img|vid|video|file|clip|download|movie)[-_ ]?\d*|(?:720|1080|2160)p)",
        name,
        re.I,
    )
    return not opaque and any(c.isalpha() for c in name)


def numeral(value):
    if value.isascii() and value.isdigit():
        return int(value)
    digits = dict(zip("零一二三四五六七八九〇两", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 2]))
    if all(c in digits for c in value):
        return int("".join(str(digits[c]) for c in value))
    n = total = 0
    for c in value:
        if c in digits:
            n = digits[c]
        elif c in "十百":
            total += (n or 1) * (10 if c == "十" else 100)
            n = 0
        else:
            raise ValueError(value)
    return total + n


def season_nr(name):
    m = SEASON.search(name)
    return numeral(next(x for x in m.groups() if x is not None)) if m else None


def check_rules(rules):
    if not isinstance(rules, dict) or set(rules) - {
        "defaults",
        "folders",
        "files",
        "artwork",
        "leave_attachments",
    }:
        raise ValueError(
            "决策文件支持 defaults、folders、files、artwork、leave_attachments"
        )
    if not isinstance(rules.get("leave_attachments", []), list):
        raise ValueError("leave_attachments 需要已确认留在片源目录的相对路径列表")
    for name in rules.get("leave_attachments", []):
        relative_path(name)
    scopes = [(False, rules.get("defaults", {}))]
    for group in ("folders", "files"):
        if not isinstance(rules.get(group, {}), dict):
            raise ValueError(group)
        for name, entry in rules.get(group, {}).items():
            relative_path(name)
            scopes.append((group == "files", entry))
    for per_file, entry in scopes:
        if not isinstance(entry, dict) or set(entry) - FIELDS:
            raise ValueError(f"决策字段异常: {entry}")
        if not per_file and set(entry) & {
            "episode",
            "episode_title",
            "edition",
            "single",
            "attachments",
        }:
            raise ValueError("单集属性请配置在 files 下")
        if entry.get("kind", "series") not in {"series", "course", "movie"}:
            raise ValueError("kind 应为 series、course 或 movie")
        for key in ("season", "episode", "year"):
            if key in entry and (
                type(entry[key]) is not int
                or entry[key] < (0 if key == "season" else 1)
            ):
                raise ValueError(f"{key} 需要整数")
        for key in ("title", "folder", "episode_title", "edition", "reason"):
            if key in entry and (
                not isinstance(entry[key], str) or not entry[key].strip()
            ):
                raise ValueError(f"{key} 需要非空文本")
        for key in ("single", "skip"):
            if key in entry and type(entry[key]) is not bool:
                raise ValueError(f"{key} 需要布尔值")
        if "tmdb_id" in entry and not re.fullmatch(r"[1-9]\d*", str(entry["tmdb_id"])):
            raise ValueError("tmdb_id 需要已核实的正整数")
        if not isinstance(entry.get("attachments", {}), dict):
            raise ValueError("attachments 需要 路径 → 后缀 的对象")
        for src, tail in entry.get("attachments", {}).items():
            relative_path(src)
            if (
                not isinstance(tail, str)
                or not re.fullmatch(r"(?:\.[\w-]+)+", tail)
                or Path("x" + tail).suffix.lower() not in SUB | AUDIO
            ):
                raise ValueError(f"附件后缀异常: {tail}")
    if not isinstance(rules.get("artwork", []), list):
        raise ValueError("artwork 需要列表")


def decisions_for(rel, rules):
    result = dict(rules.get("defaults", {}))
    for folder in reversed(Path(rel).parents):
        result.update(rules.get("folders", {}).get(folder.as_posix(), {}))
    result.update(rules.get("files", {}).get(rel, {}))
    return result


def read_nfo(path, cache):
    if path not in cache:
        try:
            if path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError("文件过大")
            cache[path] = (ET.parse(path).getroot(), None)
        except (ET.ParseError, OSError, ValueError) as exc:
            cache[path] = (None, f"NFO 无法读取: {path.name} ({exc})")
    return cache[path]


def probe_tags(video):
    args = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:format_tags",
        "-of",
        "json",
        str(video),
    ]
    try:
        data = json.loads(
            subprocess.check_output(args, stderr=subprocess.PIPE, timeout=20)
        ).get("format", {})
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {}, str(exc)
    return data, None


def inspect_one(root, video, known, rules, cache, probe, siblings):
    rel = video.relative_to(root).as_posix()
    chosen = decisions_for(rel, rules)
    evidence = defaultdict(list)
    issues, notes = [], []
    row = {
        "file": rel,
        "values": {},
        "evidence": evidence,
        "issues": issues,
        "notes": notes,
        "attachments": [],
    }
    if chosen.get("skip"):
        row["status"] = "skipped"
        return row

    def add(field, value, source):
        if value is None or value == "":
            return
        if field in {"season", "episode", "year"}:
            if not re.fullmatch(r"\d+", str(value).strip()):
                (notes if field in chosen else issues).append(
                    f"{source} 中的 {field} 无法解析"
                )
                return
            value = int(value)
            if field == "episode" and value < 1:
                (notes if field in chosen else issues).append(
                    f"{source} 的集号需要确认"
                )
                return
        evidence[field].append([value, source])

    def work_metadata(doc, source):
        date = doc.findtext("premiered", "")
        add(
            "year",
            doc.findtext("year") or (date[:4] if re.match(r"^\d{4}-", date) else None),
            source,
        )
        ids = [
            doc.findtext("tmdbid"),
            *(node.text for node in doc.findall("uniqueid[@type='tmdb']")),
        ]
        for value in dict.fromkeys(ids):
            if value and re.fullmatch(r"[1-9]\d*", value.strip()):
                add("tmdb_id", value.strip(), source)
            elif value:
                (notes if "tmdb_id" in chosen else issues).append(
                    f"{source} 的作品 ID 需要核实"
                )

    parents = []
    for p in video.parents:
        parents.append(p)
        if p == root:
            break
    show_dir = season_dir = None
    label = ""
    aliases = set()
    for p in parents:
        if show_dir is None and p / "tvshow.nfo" in known:
            show_dir = p
            doc, err = read_nfo(p / "tvshow.nfo", cache)
            if err or doc.tag != "tvshow":
                issues.append(err or "tvshow.nfo 类型不符")
            else:
                add("kind", "series", "tvshow.nfo")
                add("title", doc.findtext("title"), "tvshow.nfo")
                work_metadata(doc, "tvshow.nfo")
                aliases.add(title_key(doc.findtext("title", "")))
                aliases.add(title_key(doc.findtext("originaltitle", "")))
        num = season_nr(p.name)
        unit = COURSE_DIR.search(p.name)
        if num is not None or unit:
            add(
                "season",
                num if num is not None else numeral(unit[1] or unit[2]),
                p.name,
            )
            if unit:
                add("kind", "course", p.name)
            if season_dir is None:
                season_dir = p
        if p / "season.nfo" in known:
            if season_dir is None:
                season_dir = p
            doc, err = read_nfo(p / "season.nfo", cache)
            if err or doc.tag != "season":
                issues.append(err or "season.nfo 类型不符")
            else:
                add("season", doc.findtext("seasonnumber"), "season.nfo")
                add("title", doc.findtext("showtitle"), "season.nfo")
    stem = video.stem
    match = SE.search(stem) or X_EP.search(stem)
    chinese = CH_EP.search(stem)
    lead = NUMBERED.match(stem)
    cn_season = re.search(r"第(" + NUM + r")季", stem)
    if cn_season:
        add("season", numeral(cn_season[1]), "文件名中文季号")
        prefix = stem[: cn_season.start()].strip(" ._-")
        if prefix and plausible_title(prefix):
            add("filename_show", prefix, "中文季号之前的片名")
    ep_only = EP_ONLY.search(stem)
    if ep_only and not match:
        add("episode", int(ep_only[1]), "文件名 EP/E")
        label = stem[ep_only.end() :].strip(" ._-")
    if match:
        add("season", int(match[1]), "文件名 S/E")
        add("episode", int(match[2]), "文件名 S/E")
        prefix = stem[: match.start()].strip(" ._-")
        if prefix and not re.match(r"^\[", prefix):
            with_year = YEAR_DIR.fullmatch(prefix)
            if with_year:
                prefix = with_year[1]
                add("year", with_year[2], "文件名前缀")
            add("filename_show", prefix, "季集号之前的片名")
        if stem[match.end() :].startswith(" - "):
            label = stem[match.end() :].strip(" -")
    if chinese:
        add("episode", numeral(chinese[1]), "文件名第几集/课")
        if not label:
            label = stem[chinese.end() :].strip(" ._、-")
    if lead and not match:
        add("episode", int(lead[1]), "文件名前置序号")
        if not label:
            label = stem[lead.end() :].strip()
    range_suffix = bool(
        match and re.match(r"(?:[+~至-]\d{1,4})(?=$|[. _-])", stem[match.end() :])
    )
    edition_or_parts = bool(
        COMPOUND.search(stem)
        or range_suffix
        or len(SE.findall(stem)) + len(X_EP.findall(stem)) > 1
        or len(CH_EP.findall(stem)) > 1
    )
    if edition_or_parts and not chosen.get("single"):
        issues.append("疑似合并集、上下集或分碟；需核实实际播放单元")
    if (
        SPECIAL.search(video.relative_to(root).as_posix())
        and not match
        and "season" not in chosen
    ):
        issues.append("特别篇或花絮的归属待确认")
    side = video.with_suffix(".nfo")
    if side not in known and video.parent / "movie.nfo" in known:
        if len(siblings) == 1:
            side = video.parent / "movie.nfo"
        else:
            issues.append("同目录多部视频共用 movie.nfo，归属待确认")
    if side in known:
        row["nfo"] = side.relative_to(root).as_posix()
        doc, err = read_nfo(side, cache)
        if err:
            issues.append(err)
        elif doc.tag == "episodedetails":
            add("kind", "series", "分集 NFO")
            for field, tag in (
                ("title", "showtitle"),
                ("season", "season"),
                ("episode", "episode"),
                ("episode_title", "title"),
            ):
                add(field, doc.findtext(tag), side.name)
        elif doc.tag == "movie":
            add("kind", "movie", "电影 NFO")
            add("title", doc.findtext("title"), side.name)
            work_metadata(doc, side.name)
            aliases.add(title_key(doc.findtext("originaltitle", "")))
        else:
            issues.append("视频同名 NFO 类型待确认")
    if probe:
        info, err = probe_tags(video)
        if err:
            notes.append("ffprobe 未提供线索: " + err)
        tags = {k.lower(): v for k, v in info.get("tags", {}).items()}
        for field, tag in (
            ("title", "show"),
            ("season", "season_number"),
            ("episode", "episode_sort"),
        ):
            add(field, tags.get(tag), "容器 " + tag)
        episode_id = str(tags.get("episode_id", ""))
        tag_code = SE.fullmatch(episode_id) or X_EP.fullmatch(episode_id)
        if tag_code:
            add("season", tag_code[1], "容器 episode_id")
            add("episode", tag_code[2], "容器 episode_id")
        row["probe"] = {"duration": info.get("duration"), "title": tags.get("title")}
    if season_dir and not show_dir and season_dir != root:
        show_dir = season_dir.parent
    if not show_dir and YEAR_DIR.fullmatch(video.parent.name):
        show_dir = video.parent
    if show_dir:
        row["show_dir"] = show_dir.relative_to(root).as_posix()
        named = YEAR_DIR.fullmatch(show_dir.name)
        if named:
            if not evidence["title"]:
                add("title", named[1], "剧目录")
            add("year", named[2], "剧目录")
        elif not evidence["title"] and show_dir.name.casefold() not in GENERIC_DIRS:
            if (
                season_dir
                and season_dir.parent == show_dir
                and plausible_title(show_dir.name)
            ):
                add("title", show_dir.name, "季/单元目录的上级")
            else:
                add("directory_hint", show_dir.name, "目录名待核实")
    is_movie = chosen.get("kind") == "movie" or any(
        v == "movie" for v, _ in evidence["kind"]
    )
    movie_name = YEAR_DIR.fullmatch(stem)
    if is_movie and movie_name:
        add("title", movie_name[1], "电影文件名")
        add("year", movie_name[2], "电影文件名")
    elif (
        is_movie
        and not evidence["title"]
        and not (match or lead)
        and plausible_title(stem)
    ):
        add("title", stem, "已确认的电影目录")
    if season_dir:
        row["season_dir"] = season_dir.relative_to(root).as_posix()
    if not evidence["title"] and evidence["filename_show"]:
        add("title", evidence["filename_show"][0][0], "文件名前缀")
    elif evidence["filename_show"] and evidence["title"]:
        candidate = evidence["filename_show"][0][0]
        names = aliases | {title_key(v) for v, _ in evidence["title"]}
        if title_key(candidate) not in names and "title" not in chosen:
            issues.append("文件名前缀与剧名不同，需核对别名或混放片源")
    if not evidence["kind"] and (evidence["season"] or evidence["episode"]):
        add("kind", "series", "季集线索")
    for field in (
        "kind",
        "title",
        "year",
        "season",
        "episode",
        "episode_title",
        "tmdb_id",
    ):
        values = [v for v, _ in evidence[field]]
        if field in chosen:
            row["values"][field] = chosen[field]
        elif values:
            if field == "kind" and set(values) == {"course", "series"}:
                # Courses intentionally use the episodic NFO schema.
                row["values"][field] = "course"
                continue
            names = {title_key(v) for v in values}
            equivalent_title = field == "title" and (
                len(names) == 1 or names <= aliases
            )
            if len({str(v).casefold() for v in values}) > 1 and not equivalent_title:
                issues.append(f"{field} 的多条线索冲突")
            else:
                row["values"][field] = next(
                    (
                        v
                        for v, src in evidence[field]
                        if field == "title" and src == "tvshow.nfo"
                    ),
                    values[0],
                )
    row["title_aliases"] = sorted(aliases - {""})
    row["values"].update(
        {k: chosen[k] for k in ("folder", "edition", "tmdb_id") if k in chosen}
    )
    if label and "episode_title" not in row["values"]:
        row["values"]["episode_title"] = label
    row["label"] = label
    v = row["values"]
    required = (
        ["kind", "title"]
        if v.get("kind") == "movie"
        else ["kind", "title", "season", "episode"]
    )
    for field in required:
        if field not in v:
            issues.append(f"缺少可靠的 {field}")
    row["status"] = "review" if issues else "ready"
    return row


def inventory(root, rules, probe=False):
    check_rules(rules)
    files, ignored = walk_files(root)
    known = set(files)
    cache = {}
    videos = [p for p in files if p.suffix.lower() in VIDEO]
    by_folder = defaultdict(list)
    for p in videos:
        by_folder[p.parent].append(p)
    rows = [
        inspect_one(root, p, known, rules, cache, probe, by_folder[p.parent])
        for p in videos
    ]
    by_rel = {r["file"]: r for r in rows}
    occupied = defaultdict(list)
    for row in rows:
        if row["status"] != "skipped":
            v = row["values"]
            if "title" in v and (
                v.get("kind") == "movie" or all(k in v for k in ("season", "episode"))
            ):
                key = (
                    v.get("kind"),
                    v["title"].casefold(),
                    v.get("year"),
                    v.get("season"),
                    v.get("episode"),
                    v.get("edition", "").casefold(),
                )
                occupied[key].append(row)
    for group in occupied.values():
        if len(group) > 1:
            for row in group:
                row["issues"].append(
                    "同一编号/版本有多个视频；核对版本、分段或重复文件"
                )
                row["status"] = "review"
    assigned = {}
    for row in rows:
        rel = row["file"]
        for src, tail in decisions_for(rel, rules).get("attachments", {}).items():
            if (
                src in assigned
                or root / src not in known
                or Path(src).suffix.lower() not in SUB | AUDIO
                or Path(src).suffix.lower() != Path("x" + tail).suffix.lower()
            ):
                raise ValueError(f"附件映射无效或重复: {src}")
            assigned[src] = rel
            row["attachments"].append([src, tail])
    loose = []
    leave = set(rules.get("leave_attachments", []))
    if leave & set(assigned):
        raise ValueError("同一附件同时被配对和标记留在原位")
    for side in files:
        ext = side.suffix.lower()
        if ext not in SUB | AUDIO:
            continue
        src = side.relative_to(root).as_posix()
        if src in assigned or src in leave:
            continue
        folder = side.parent
        if folder != root and folder.name.casefold() in {
            "subs",
            "subtitles",
            "字幕",
            "audio",
            "音轨",
        }:
            folder = folder.parent
        siblings = by_folder[folder]
        matches = [
            p
            for p in siblings
            if side.name.casefold().startswith(p.stem.casefold() + ".")
        ]
        tail = None
        if not matches:
            tag = SE.search(side.stem)
            numeric = re.fullmatch(r"(\d{1,3})((?:\.[\w-]+)*)", side.stem)
            if tag or numeric:
                number = int(tag[2] if tag else numeric[1])
                suffix = side.name[tag.end() :] if tag else numeric[2] + side.suffix
                if re.fullmatch(r"(?:\.[\w-]+)+", suffix):
                    contexts = {
                        (r["values"].get("title"), r["values"].get("season"))
                        for p in siblings
                        for r in [by_rel[p.relative_to(root).as_posix()]]
                    }
                    for p in siblings:
                        r = by_rel[p.relative_to(root).as_posix()]
                        prefix = side.stem[: tag.start()].strip(" ._-") if tag else ""
                        if prefix and title_key(prefix) != title_key(
                            r["values"].get("title", "")
                        ):
                            continue
                        if not prefix and len(contexts) > 1 and not tag:
                            continue
                        if (
                            r["status"] == "ready"
                            and r["values"].get("episode") == number
                            and (not tag or r["values"].get("season") == int(tag[1]))
                        ):
                            matches.append(p)
                    tail = suffix
        if len(matches) == 1:
            p = matches[0]
            by_rel[p.relative_to(root).as_posix()]["attachments"].append(
                [src, tail or side.name[len(p.stem) :]]
            )
        else:
            loose.append(src)
    return rows, loose, ignored, known


def unused_rules(rows, rules):
    paths = {row["file"] for row in rows}
    unused = set(rules.get("files", {})) - paths
    for folder in rules.get("folders", {}):
        if not any(name.startswith(folder + "/") for name in paths):
            unused.add(folder + "/")
    return sorted(unused)
