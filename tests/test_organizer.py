"""Behavioral regression tests with disposable media libraries."""

import base64
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "video-library-organizer"
    / "scripts"
)
sys.path.insert(0, str(SCRIPTS))
from execute import apply, undo
from library_io import dumps, read_json
from plan import build

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWFAAAAAASUVORK5CYII="
)


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name) / "source"
        self.root.mkdir()
        self.library = self.root.parent / "library"
        self.plan_path = self.root.parent / "plan.json"
        self.journal = self.root.parent / "run.json"

    def write(self, name, data=b"simulated video"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf8"))
        return path

    def plan(self, rules=None, **flags):
        options = dict(
            probe=False,
            move=False,
            prefix=False,
            labels=True,
            previews=False,
            covers=False,
            only_art=False,
            ready_only=False,
        )
        options.update(flags)
        data = build(self.root, self.library, rules or {}, options)
        self.plan_path.write_text(dumps(data), encoding="utf8")
        return data

    def test_number_in_story_is_not_episode_or_range(self):
        self.write("数字积木/Season 02/S02E13 - 10和9的球赛.mp4")
        self.write("数字积木/第三季/03. 数字8去冒险.mp4")
        p = self.plan()
        self.assertFalse(p["blocked"])
        self.assertEqual(
            p["media"],
            [
                "数字积木/Season 02/S02E13 - 10和9的球赛.mp4",
                "数字积木/Season 03/S03E03 - 数字8去冒险.mp4",
            ],
        )

    def test_unknown_and_conflict_must_wait(self):
        raw = self.write("无名来源/001.mp4")
        self.write("另一部/Season 01/S01E02.mp4")
        self.write(
            "另一部/Season 01/S01E02.nfo",
            "<episodedetails><episode>4</episode></episodedetails>",
        )
        p = self.plan()
        self.assertEqual(len(p["review"]), 2)
        with self.assertRaisesRegex(ValueError, "待确认"):
            apply(self.plan_path, self.journal)
        self.assertFalse(self.library.exists())
        rules = {
            "folders": {"无名来源": {"title": "我的系列", "season": 2}},
            "files": {
                "另一部/Season 01/S01E02.mp4": {"episode": 2, "reason": "已核对标题卡"}
            },
        }
        fixed = self.plan(rules)
        self.assertEqual((fixed["ready"], fixed["blocked"]), (2, False))
        self.assertTrue(raw.exists())

    def test_course_movie_and_custom_id_offline(self):
        self.write("数学/第二单元/第3课 分数.mp4")
        self.write("电影/春日 (2020).mkv")
        p = self.plan({"folders": {"电影": {"kind": "movie"}}})
        self.assertFalse(p["blocked"])
        apply(self.plan_path, self.journal)
        movie = self.library / "春日 (2020)" / "春日 (2020).nfo"
        self.assertEqual(ET.parse(movie).getroot().tag, "movie")
        self.assertEqual(ET.parse(movie).findtext("year"), "2020")
        self.assertIsNone(ET.parse(movie).find("tmdbid"))
        nfo = self.library / "数学" / "Season 02" / "S02E03 - 分数.nfo"
        self.assertEqual(ET.parse(nfo).findtext("episode"), "3")
        self.assertTrue(ET.parse(nfo).findtext("uniqueid[@type='local']"))
        self.assertFalse(
            self.plan({"folders": {"电影": {"kind": "movie"}}})["operations"]
        )

    def test_subtitles_versions_and_artwork(self):
        self.write("谜题 (2020)/Season 01/01. 开场.mkv")
        self.write("谜题 (2020)/Season 01/01. 开场.en.forced.ass", "English")
        self.write("谜题 (2020)/Season 01/Subs/01.zh-Hans.srt", "中文")
        self.write("谜题 (2020)/Season 01/01. 开场.zh.idx", "idx")
        self.write("谜题 (2020)/Season 01/01. 开场.zh.sub", b"sub")
        self.write("谜题 (2020)/Season 01/01. 开场.mka", b"audio")
        self.write("谜题 (2020)/Season 01/02. 下一集.mp4")
        self.write("图/第一季.png", TINY_PNG)
        rules = {
            "artwork": [
                {
                    "video": "谜题 (2020)/Season 01/02. 下一集.mp4",
                    "role": "season-poster",
                    "source": "图/第一季.png",
                }
            ]
        }
        data = self.plan(rules)
        self.assertFalse(data["blocked"])
        apply(self.plan_path, self.journal)
        season = self.library / "谜题 (2020)" / "Season 01"
        for tail in (".en.forced.ass", ".zh-Hans.srt", ".zh.idx", ".zh.sub", ".mka"):
            self.assertTrue((season / ("S01E01 - 开场" + tail)).is_file())
        self.assertEqual((season / "poster.png").read_bytes(), TINY_PNG)
        self.assertEqual((season.parent / "season01-poster.png").read_bytes(), TINY_PNG)

    def test_generic_subtitle_ambiguity_and_explicit_assignment(self):
        a = "剧 A/Season 01/S01E03.mp4"
        self.write(a)
        self.write("剧 A/Season 01/Subs/剧 B - S01E03.zh.srt", "wrong series")
        self.write("译稿/第三集.ass", "correct subtitle")
        loose = self.plan()
        self.assertEqual(len(loose["unmatched_attachments"]), 2)
        rules = {
            "leave_attachments": ["剧 A/Season 01/Subs/剧 B - S01E03.zh.srt"],
            "files": {a: {"attachments": {"译稿/第三集.ass": ".zh.ass"}}},
        }
        result = self.plan(rules)
        self.assertFalse(result["blocked"])
        self.assertTrue(
            any(o["target"].endswith("S01E03.zh.ass") for o in result["operations"])
        )

    def test_skip_and_independent_subset_do_not_number_an_unknown_season(self):
        self.write("谜题/Season 02/S02E04.mp4")
        self.write("合集/099.mp4")
        self.assertTrue(self.plan()["blocked"])
        p = self.plan(ready_only=True)
        self.assertEqual((p["ready"], len(p["review"]), p["blocked"]), (1, 1, False))
        apply(self.plan_path, self.journal)
        self.assertEqual(len(list(self.library.rglob("*.mp4"))), 1)
        self.assertTrue((self.root / "合集/099.mp4").exists())

    def test_multi_episode_and_duplicate_encodes_are_held(self):
        self.write("A/Season 01/A.S01E01-E02.mkv")
        a = "A/Season 01/S01E03.mkv"
        b = "A/Season 01/S01E03.mp4"
        self.write(a)
        self.write(b, b"other")
        self.assertEqual(len(self.plan()["review"]), 3)
        result = self.plan(
            {
                "files": {
                    a: {"edition": "英语版"},
                    b: {"edition": "国语版"},
                    "A/Season 01/A.S01E01-E02.mkv": {"skip": True},
                }
            }
        )
        self.assertEqual((result["ready"], result["blocked"]), (2, False))
        self.assertTrue(any("国语版" in n for n in result["media"]))

    def test_move_and_undo_preserve_original_files_and_existing_metadata(self):
        video = self.write("谜题/第一季/01.mp4", b"v1")
        subs = self.write("谜题/第一季/01.zh.srt", "你好")
        nfo = self.write(
            "谜题/第一季/01.nfo",
            "<episodedetails><title>开场</title><showtitle>谜题</showtitle><season>1</season><episode>1</episode><plot>手工简介</plot></episodedetails>",
        )
        original = nfo.read_bytes()
        self.plan(move=True)
        result = apply(self.plan_path, self.journal)
        self.assertEqual(result["moved"], 3)
        self.assertFalse(video.exists())
        directory = self.library / "谜题" / "Season 01"
        self.assertEqual((directory / "S01E01.nfo").read_bytes(), original)
        unrelated = directory / "用户文件.txt"
        unrelated.write_text("keep", encoding="utf8")
        undo(self.journal)
        undo(self.journal)
        self.assertEqual(
            (video.read_bytes(), subs.read_text(encoding="utf8"), nfo.read_bytes()),
            (b"v1", "你好", original),
        )
        self.assertTrue(unrelated.exists())
        self.assertFalse((directory / "S01E01.mp4").exists())

    def test_undo_detects_changed_target_before_removing_any_file(self):
        self.write("谜题/第一季/01.mp4")
        self.plan()
        apply(self.plan_path, self.journal)
        target = next(self.library.rglob("*.mp4"))
        target.write_bytes(b"user edit")
        with self.assertRaisesRegex(ValueError, "修改"):
            undo(self.journal)
        self.assertTrue((self.library / "谜题" / "tvshow.nfo").exists())
        self.assertEqual(target.read_bytes(), b"user edit")

    def test_stale_plan_collision_and_escape(self):
        v = self.write("谜题/第一季/01.mp4")
        self.plan()
        v.write_bytes(b"updated")
        with self.assertRaisesRegex(ValueError, "变化"):
            apply(self.plan_path, self.journal)
        self.assertFalse(self.library.exists())
        target = self.library / "谜题" / "Season 01" / "S01E01.mp4"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"keep this")
        with self.assertRaisesRegex(ValueError, "不同内容"):
            self.plan()
        with self.assertRaises(ValueError):
            self.plan({"defaults": {"folder": "../escaped"}})
        self.assertFalse((self.root.parent / "escaped").exists())

    def test_processing_failure_rolls_back(self):
        src = self.write("谜题/第一季/01.mp4")
        self.plan(previews=True, move=True)
        with (
            patch("execute.make_frame", side_effect=ValueError("模拟解码失败")),
            patch("execute.shutil.which", return_value="tool"),
        ):
            with self.assertRaisesRegex(ValueError, "模拟"):
                apply(self.plan_path, self.journal)
        self.assertEqual(src.read_bytes(), b"simulated video")
        self.assertFalse(self.library.exists())
        self.assertEqual(read_json(self.journal)["state"], "undone")

    def test_reuse_rules_after_moving_last_batch(self):
        self.write("数学/第一单元/02. 求和.mp4")
        rules = {
            "defaults": {"kind": "course"},
            "files": {
                "旧目录/上周.mp4": {"season": 1, "episode": 1, "reason": "此前已整理"}
            },
        }
        data = self.plan(rules)
        self.assertFalse(data["blocked"])
        self.assertEqual(data["unused_rules"], ["旧目录/上周.mp4"])

    def test_existing_tv_id_is_work_level_and_custom_fields_survive(self):
        self.write(
            "Numberblocks (2017)/tvshow.nfo",
            "<tvshow><title>数字积木</title><originaltitle>Numberblocks</originaltitle><tmdbid>106009</tmdbid><plot>手工填写</plot></tvshow>",
        )
        self.write("Numberblocks (2017)/Season 01/Numberblocks.S01E01.mp4")
        self.write("Numberblocks (2017)/Season 01/Poster.PNG", TINY_PNG)
        data = self.plan()
        self.assertFalse(data["blocked"])
        apply(self.plan_path, self.journal)
        group = self.library / "Numberblocks (2017)"
        self.assertEqual(ET.parse(group / "tvshow.nfo").findtext("plot"), "手工填写")
        self.assertEqual(ET.parse(group / "tvshow.nfo").findtext("tmdbid"), "106009")
        self.assertIsNone(ET.parse(group / "Season 01" / "S01E01.nfo").find("tmdbid"))
        self.assertEqual((group / "Season 01" / "poster.png").read_bytes(), TINY_PNG)

    def test_conflicting_show_titles_with_a_filename_prefix_still_need_review(self):
        self.write(
            "A/tvshow.nfo",
            "<tvshow><title>A</title><originaltitle>Show A</originaltitle></tvshow>",
        )
        self.write("A/Season 01/A.S01E01.mp4")
        self.write(
            "A/Season 01/A.S01E01.nfo",
            "<episodedetails><showtitle>Unrelated B</showtitle></episodedetails>",
        )
        p = self.plan()
        self.assertTrue(p["blocked"])
        self.assertEqual(p["operations"], [])

    def test_target_nfo_for_a_different_show_stops_the_plan(self):
        self.write("A/Season 01/S01E01.mp4")
        target = self.library / "A" / "tvshow.nfo"
        target.parent.mkdir(parents=True)
        target.write_text("<tvshow><title>Other Show</title></tvshow>", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "不同作品"):
            self.plan()

    def test_other_numbering_conventions_and_opaque_movies(self):
        self.write("剧名 第三季第2集.mp4")
        self.write("Show.2x04.mkv")
        self.write("数学/Unit 1/EP03.mp4")
        self.write("电影/f30fb8b765ac4310a1a03b18.mp4")
        p = self.plan({"folders": {"电影": {"kind": "movie"}}})
        self.assertEqual(p["ready"], 3)
        self.assertEqual(len(p["review"]), 1)
        self.assertIn("缺少可靠的 title", p["review"][0]["issues"])
        self.assertEqual(
            set(p["media"]),
            {
                "剧名/Season 03/S03E02.mp4",
                "Show/Season 02/S02E04.mkv",
                "数学/Season 01/S01E03.mp4",
            },
        )

    def test_mislabeled_image_is_reported_before_copying(self):
        self.write("A/Season 01/S01E04.mp4")
        self.write("A/poster.jpg", b"<html>error</html>")
        with self.assertRaisesRegex(ValueError, "图片内容"):
            self.plan()
        self.assertFalse(self.library.exists())

    def test_course_nfo_and_mismatched_parent_titles(self):
        self.write("数学/第一单元/01.mp4")
        self.write(
            "数学/第一单元/01.nfo",
            "<episodedetails><title>数数</title></episodedetails>",
        )
        self.assertFalse(self.plan()["blocked"])
        self.write("数学/tvshow.nfo", "<tvshow><title>数学</title></tvshow>")
        self.write(
            "数学/第一单元/season.nfo",
            "<season><showtitle>无关节目</showtitle><seasonnumber>1</seasonnumber></season>",
        )
        self.assertTrue(self.plan()["blocked"])

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg 和 ffprobe"
    )
    def test_normal_cli_real_video_and_missing_art(self):
        video = self.write("课程/第一单元/01. 入门.mp4")
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=192x108:rate=12",
                "-t",
                "2",
                "-c:v",
                "mpeg4",
                str(video),
            ],
            check=True,
        )
        cli = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "organize.py")]

        def run(*args):
            return subprocess.run(
                cli + list(map(str, args)),
                check=True,
                capture_output=True,
                encoding="utf8",
            ).stdout

        rules = self.root.parent / "answers.json"
        rules.write_text(
            dumps({"defaults": {"title": "我的课程", "kind": "course"}}),
            encoding="utf8",
        )
        run(
            "plan",
            self.root,
            self.library,
            "--decisions",
            rules,
            "--covers",
            "--previews",
            "--out",
            self.plan_path,
        )
        run("apply", self.plan_path, "--journal", self.journal)
        group = self.library / "我的课程"
        thumb = group / "Season 01" / "S01E01 - 入门-thumb.jpg"
        for img, shape in (
            (group / "poster.jpg", "600x900"),
            (group / "fanart.jpg", "960x540"),
            (thumb, "960x540"),
        ):
            out = subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=width,height",
                    "-of",
                    "csv=s=x:p=0",
                    str(img),
                ],
                text=True,
            ).strip()
            self.assertEqual(out, shape)
        second = json.loads(
            run("plan", group, self.library, "--only-art", "--covers", "--previews")
        )
        self.assertEqual(second["operations"], [])


if __name__ == "__main__":
    unittest.main()
