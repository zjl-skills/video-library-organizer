"""Create a deterministic, reviewable plan; only the executor mutates a library."""

import hashlib
import json
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict

from library_io import (
    IMAGE,
    absolute,
    component,
    identical,
    relative_path,
    signature,
    within,
)
from recognize import decisions_for, inventory, title_key, unused_rules


def seal(data):
    raw = json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(raw).hexdigest()


def metadata(source, tag, fields, provider=None):
    node = ET.parse(source).getroot() if source else ET.Element(tag)
    if node.tag != tag:
        raise ValueError(f"NFO 类型冲突: {source}")
    changed = False
    for name, value in fields.items():
        if value is None:
            continue
        text = str(value)
        child = node.find(name)
        if child is None:
            child = ET.SubElement(node, name)
        if child.text != text:
            child.text = text
            changed = True
    if provider:
        child = node.find("uniqueid[@type='tmdb']")
        if child is None:
            child = ET.SubElement(node, "uniqueid", type="tmdb")
        if child.text != str(provider):
            child.text = str(provider)
            changed = True
    if not source and not provider and tag in {"movie", "tvshow", "episodedetails"}:
        identity = [tag] + [
            str(fields.get(k, ""))
            for k in ("showtitle", "title", "year", "season", "episode")
            if tag != "episodedetails" or k != "title"
        ]
        ET.SubElement(node, "uniqueid", type="local", default="true").text = str(
            uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(identity, ensure_ascii=False))
        )
    if source and not changed:
        return None
    ET.indent(node, space="  ")
    return ET.tostring(node, encoding="utf-8", xml_declaration=True).decode() + "\n"


class Planner:
    def __init__(self, root, library, known, options):
        self.root, self.library, self.known, self.options = (
            root,
            library,
            known,
            options,
        )
        self.ops, self.seen, self.groups, self.preserved = {}, {}, {}, set()
        self.show_sources = {}
        self.expected_media = set()
        self.local_images = defaultdict(list)
        self.destination_images = {}
        for path in sorted(known):
            if path.suffix.lower() in IMAGE:
                self.local_images[(path.parent, path.stem.casefold())].append(path)

    def add(self, dest, kind, source=None, text=None, relocate=False, style=None):
        rel = dest.relative_to(self.library).as_posix()
        within(self.library, rel)
        component(dest.name)
        op = {"kind": kind, "target": rel}
        if source:
            op.update(
                source=source.relative_to(self.root).as_posix(), stat=signature(source)
            )
        if text is not None:
            op["text"] = text
        if style:
            op["style"] = style
        if relocate:
            op["relocate"] = True
        key = rel.casefold()
        if key in self.seen:
            if self.seen[key] != op:
                raise ValueError(f"目标路径有冲突，确认名称或版本后重建计划: {rel}")
            return
        self.seen[key] = op
        if dest.exists():
            if not dest.is_file():
                raise ValueError(f"同名目标不是文件: {dest}")
            if (
                kind == "frame"
                or (kind == "copy" and identical(source, dest))
                or (kind == "text" and dest.read_bytes() == text.encode("utf8"))
            ):
                self.preserved.add(rel)
                return
            raise ValueError(f"发现不同内容的现有目标，请先核对: {rel}")
        self.ops[key] = op

    def nfo(
        self, dest, tag, fields, source=None, provider=None, relocate=False, aliases=()
    ):
        if self.options["only_art"]:
            return
        if dest.is_file():
            within(self.library, dest.relative_to(self.library).as_posix())
            doc = ET.parse(dest).getroot()
            if doc.tag != tag:
                raise ValueError(f"现有本地 NFO 类型冲突: {dest}")
            for name in ("showtitle", "season", "episode", "seasonnumber"):
                if name in fields and doc.findtext(name) not in {
                    None,
                    str(fields[name]),
                }:
                    if name == "showtitle" and title_key(doc.findtext(name)) in aliases:
                        continue
                    raise ValueError(f"现有 NFO 的 {name} 与计划不同: {dest}")
            if tag in {"tvshow", "movie"}:
                names = {
                    title_key(doc.findtext(k, "")) for k in ("title", "originaltitle")
                }
                if doc.findtext("title") and not names.intersection(
                    {title_key(fields["title"]), *aliases}
                ):
                    raise ValueError(f"目标 NFO 指向不同作品: {dest}")
                if fields.get("year") and doc.findtext("year") not in {
                    None,
                    str(fields["year"]),
                }:
                    raise ValueError(f"目标 NFO 年份冲突: {dest}")
                local_ids = [
                    doc.findtext("tmdbid"),
                    *(el.text for el in doc.findall("uniqueid[@type='tmdb']")),
                ]
                if provider and any(x and x != str(provider) for x in local_ids):
                    raise ValueError(f"目标 NFO 的作品 ID 冲突: {dest}")
            self.preserved.add(dest.relative_to(self.library).as_posix())
            return
        text = metadata(source, tag, fields, provider)
        if text is None:
            self.add(dest, "copy", source=source, relocate=relocate)
        else:
            self.add(dest, "text", source=source, text=text)

    def artwork(self, base, candidates, video, fallback=None):
        if base.parent not in self.destination_images:
            index = defaultdict(list)
            if base.parent.is_dir():
                for p in base.parent.iterdir():
                    if p.suffix.lower() in IMAGE:
                        index[p.stem.casefold()].append(p)
            self.destination_images[base.parent] = index
        existing = self.destination_images[base.parent][base.name.casefold()]
        if existing:
            for p in existing:
                within(self.library, p.relative_to(self.library).as_posix())
                check_image(p)
                self.preserved.add(p.relative_to(self.library).as_posix())
            return
        found = list(dict.fromkeys(p for p in candidates if p in self.known))
        if len(found) > 1 and any(not identical(found[0], p) for p in found[1:]):
            raise ValueError(
                f"多张不同图片可绑定 {base.name}，请用 artwork 指定: {found}"
            )
        if found:
            check_image(found[0])
            self.add(
                base.parent / (base.name + found[0].suffix.lower()),
                "copy",
                source=found[0],
            )
        elif fallback:
            self.add(
                base.parent / (base.name + ".jpg"),
                "frame",
                source=video,
                style=fallback,
            )

    def images(self, directory, name):
        if directory is None:
            return []
        return self.local_images[(directory, name.casefold())]

    def record(self, row, rules, shared_art):
        v = row["values"]
        file = row["file"]
        source = within(self.root, file)
        settings = decisions_for(file, rules)
        movie = v["kind"] == "movie"
        show_src = self.root / row["show_dir"] if "show_dir" in row else None
        season_src = self.root / row["season_dir"] if "season_dir" in row else None
        if (
            movie
            and not show_src
            and sum(1 for p in self.videos if p.parent == source.parent) == 1
        ):
            show_src = source.parent
        stem = component(v["title"] + (f" ({v['year']})" if v.get("year") else ""))
        folder = v.get("folder") or (
            show_src.name
            if show_src and show_src / "tvshow.nfo" in self.known
            else stem
        )
        folder = component(folder)
        base = (
            self.library
            if self.library == self.root and self.root.name == folder
            else self.library / folder
        )
        edition = " - " + component(v["edition"]) if v.get("edition") else ""
        if movie:
            season = None
            destbase = base / (stem + edition)
        else:
            season = v["season"]
            code = f"S{season:02d}E{v['episode']:02d}"
            label = settings.get("episode_title", row.get("label", ""))
            label_suffix = (
                " - " + component(label) if label and self.options["labels"] else ""
            )
            prefix = v["title"] + " - " if self.options["prefix"] else ""
            destbase = (
                base
                / f"Season {season:02d}"
                / component(prefix + code + label_suffix + edition)
            )
        dest = destbase.parent / (destbase.name + source.suffix.lower())
        in_place_art = (
            self.options["only_art"]
            and source.is_relative_to(self.library)
            and show_src
            and show_src.is_relative_to(self.library)
            and (movie or season_src)
        )
        if in_place_art:
            base = show_src
            dest = source
            destbase = source.with_suffix("")
        within(self.library, dest.relative_to(self.library).as_posix())
        self.expected_media.add(dest.relative_to(self.library).as_posix())
        # Even in artwork-only mode the image must point to the actual library video.
        if self.options["only_art"]:
            if not dest.is_file() or not identical(source, dest):
                raise ValueError(f"只补图片时，请将命名选项与现有视频路径对齐: {dest}")
        else:
            self.add(dest, "copy", source=source, relocate=self.options["move"])
            for src, tail in row["attachments"]:
                side = within(self.root, src)
                self.add(
                    dest.parent / (destbase.name + tail),
                    "copy",
                    source=side,
                    relocate=self.options["move"],
                )
        key = base.as_posix().casefold()
        identity = (v["kind"], v["title"], v.get("year"), str(v.get("tmdb_id", "")))
        if key in self.groups and self.groups[key] != identity:
            raise ValueError(f"不同作品或来源拟写入同一目录，需核实归属: {base}")
        first = key not in self.groups
        if (
            not first
            and self.show_sources[key] != show_src
            and not (v.get("tmdb_id") or "title" in settings)
        ):
            raise ValueError(f"不同来源拟合并到 {base}，请核对后在规则中指定共同作品名")
        self.show_sources[key] = show_src
        self.groups[key] = identity

        def art(role, target, candidates, fallback=None):
            exact = shared_art.get((file, role))
            self.artwork(target, [exact] if exact else candidates, source, fallback)

        if first:
            if not movie:
                local = show_src / "tvshow.nfo" if show_src else None
                show_fields = {
                    "title": v["title"],
                    "year": v.get("year"),
                    "tmdbid": v.get("tmdb_id"),
                }
                self.nfo(
                    base / "tvshow.nfo",
                    "tvshow",
                    show_fields,
                    local if local in self.known else None,
                    v.get("tmdb_id"),
                    aliases=row["title_aliases"],
                )
            movie_posters = (
                self.images(source.parent, source.stem + "-poster") if movie else []
            )
            movie_backdrops = (
                self.images(source.parent, source.stem + "-fanart") if movie else []
            )
            art(
                "poster",
                base / "poster",
                movie_posters + self.images(show_src, "poster"),
                "poster" if self.options["covers"] else None,
            )
            art(
                "fanart",
                base / "fanart",
                movie_backdrops
                + self.images(show_src, "fanart")
                + self.images(show_src, "backdrop"),
                "wide" if self.options["covers"] else None,
            )
        side = self.root / row["nfo"] if row.get("nfo") else None
        if movie:
            self.nfo(
                destbase.parent / (destbase.name + ".nfo"),
                "movie",
                {
                    "title": v["title"],
                    "year": v.get("year"),
                    "tmdbid": v.get("tmdb_id"),
                },
                side,
                v.get("tmdb_id"),
                self.options["move"],
            )
        else:
            seasonkey = (key, season)
            if seasonkey not in self.groups:
                self.groups[seasonkey] = True
                directory = season_src if in_place_art else destbase.parent
                sea_nfo = season_src / "season.nfo" if season_src else None
                fields = {"seasonnumber": season, "showtitle": v["title"]}
                if sea_nfo not in self.known:
                    fields["title"] = f"第 {season} 季"
                self.nfo(
                    directory / "season.nfo",
                    "season",
                    fields,
                    sea_nfo if sea_nfo in self.known else None,
                    aliases=row["title_aliases"],
                )
                candidates = self.images(season_src, "poster") + self.images(
                    show_src, f"season{season:02}-poster"
                )
                art(
                    "season-poster",
                    directory / "poster",
                    candidates,
                    "poster" if self.options["covers"] else None,
                )
                art(
                    "season-poster",
                    base / f"season{season:02}-poster",
                    candidates,
                    "poster" if self.options["covers"] else None,
                )
            fields = {
                "showtitle": v["title"],
                "season": season,
                "episode": v["episode"],
                "title": v.get("episode_title") or f"第 {v['episode']} 集",
            }
            self.nfo(
                destbase.parent / (destbase.name + ".nfo"),
                "episodedetails",
                fields,
                side,
                relocate=self.options["move"],
                aliases=row["title_aliases"],
            )
        art(
            "thumb",
            destbase.parent / (destbase.name + "-thumb"),
            self.images(source.parent, source.stem + "-thumb")
            + self.images(source.parent, source.stem),
            "wide" if self.options["previews"] else None,
        )


def build(root, library, rules, options):
    root, library = absolute(root), absolute(library)
    if library != root and root in library.parents:
        raise ValueError("为避免重复扫描输出，请选择片源目录本身或其以外的媒体库目录")
    if options["only_art"] and options["move"]:
        raise ValueError("只补图无需移动原视频")
    rows, loose, ignored, known = inventory(root, rules, options["probe"])
    plan = Planner(root, library, known, options)
    plan.videos = {within(root, row["file"]) for row in rows}
    reviews = [r for r in rows if r["status"] == "review"]
    ready = [r for r in rows if r["status"] == "ready"]
    by_name = {r["file"]: r for r in ready}
    art = {}
    # A poster can be attached to any resolved member of its show or season.
    bindings = {}

    def art_scope(row, role):
        v = row["values"]
        common = (v["kind"], v["title"], v.get("year"), v.get("folder"))
        if role == "thumb":
            return (role, row["file"])
        return (role, common, v.get("season") if role == "season-poster" else None)

    inactive_art = []
    for item in rules.get("artwork", []):
        if (
            not isinstance(item, dict)
            or set(item) != {"video", "role", "source"}
            or item["role"] not in {"poster", "fanart", "season-poster", "thumb"}
        ):
            raise ValueError(f"图片绑定格式错误: {item}")
        relative_path(item["video"])
        photo = within(root, item["source"])
        if item["video"] not in by_name:
            inactive_art.append(item["video"])
            continue
        if photo not in known or photo.suffix.lower() not in IMAGE:
            raise ValueError(f"图片或已确认的视频不存在: {item}")
        scope = art_scope(by_name[item["video"]], item["role"])
        if scope in bindings and bindings[scope] != photo:
            raise ValueError("同一范围内的图片绑定冲突")
        bindings[scope] = photo
    for row in ready:
        for role in ("poster", "fanart", "season-poster", "thumb"):
            scope = art_scope(row, role)
            if scope in bindings:
                art[(row["file"], role)] = bindings[scope]
        plan.record(row, rules, art)
    blocked = bool((reviews or loose) and not options["ready_only"]) or bool(
        loose and options["move"]
    )
    protected = {
        str(library / t).casefold() for t in plan.preserved | plan.expected_media
    }
    for op in plan.ops.values():
        if op.get("relocate") and str(root / op["source"]).casefold() in protected:
            op.pop("relocate")
    result = {
        "version": 1,
        "source": str(root),
        "library": str(library),
        "options": options,
        "rules": rules,
        "blocked": blocked,
        "ready": len(ready),
        "review": reviews,
        "unmatched_attachments": loose,
        "skipped": [r["file"] for r in rows if r["status"] == "skipped"],
        "ignored": ignored,
        "unused_rules": unused_rules(rows, rules),
        "inactive_artwork": inactive_art,
        "existing": sorted(plan.preserved),
        "media": sorted(plan.expected_media),
        "operations": list(plan.ops.values()),
    }
    result["checksum"] = seal(result)
    return result


def check_image(path):
    with path.open("rb") as stream:
        head = stream.read(12)
    valid = {
        ".jpg": head.startswith(b"\xff\xd8\xff"),
        ".jpeg": head.startswith(b"\xff\xd8\xff"),
        ".png": head.startswith(b"\x89PNG\r\n\x1a\n"),
        ".webp": head[:4] == b"RIFF" and head[8:12] == b"WEBP",
    }
    if not valid.get(path.suffix.lower()):
        raise ValueError(f"图片内容与扩展名不符，请核实素材: {path}")
