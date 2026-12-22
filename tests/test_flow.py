import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pmass  # noqa: E402

CAPTION = ("พิธีมิสซาวัด น.อันนา ท่าจีน วันจันทร์ที่ 23/11/2026 : 6.30 น สัปดาห์ที่ 34 เทศกาลธรรมดา "
           "ระลึกถึงน.เคลเมนต์ที่1 พระสันตะปาปา และน.โคลัมบัน เจ้าอธิการ ออกอากาศเพื่อผู้เดินไปวัดไม่ได้")


def info(vid, status="was_live", caption=CAPTION, ts=datetime(2026, 11, 23, 6, 30, tzinfo=pmass.THAI_TZ)):
    return {"id": vid, "live_status": status, "description": caption, "timestamp": ts.timestamp(), "duration": 3600}


URL = "https://www.facebook.com/watch/?v=222222222"


class World:
    """Fake Facebook + YouTube. `steps` is what each check of the link sees (last one repeats)."""

    def __init__(self, monkeypatch, tmp_path, steps, recent=None):
        self.uploads, self.files, self.sleeps, self.checks = [], [], [], 0
        self.monkeypatch = monkeypatch

        def get_info(url, cookies):
            step = steps[min(self.checks, len(steps) - 1)]
            self.checks += 1
            if isinstance(step, Exception):
                raise step
            return step

        def download(url, cookies, folder):
            f = folder / "v.mp4"
            f.write_bytes(b"x" * 10)
            self.files.append(f)
            return f

        now = datetime(2026, 11, 23, 8, 0, tzinfo=pmass.THAI_TZ)

        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        monkeypatch.setattr(pmass, "datetime", FakeDT)
        monkeypatch.setattr(pmass, "STATE_FILE", tmp_path / "processed.json")
        monkeypatch.setattr(pmass, "get_info", get_info)
        monkeypatch.setattr(pmass, "download", download)
        monkeypatch.setattr(pmass, "youtube", lambda: object())
        monkeypatch.setattr(pmass, "recent_uploads", lambda yt: recent or {})
        monkeypatch.setattr(pmass, "upload", lambda yt, p, t, d, r: self.uploads.append(t) or "YT123")
        monkeypatch.setattr(pmass.time, "sleep", self.sleeps.append)

    def run(self, capsys, *extra, url=URL):
        self.monkeypatch.setattr(sys, "argv", ["pmass.py", "--url", url, *extra])
        assert pmass.main() == 0
        return json.loads(capsys.readouterr().out.split("RESULT: ")[1])


def test_finished_live_is_uploaded_once(monkeypatch, tmp_path, capsys):
    w = World(monkeypatch, tmp_path, [info("222222222")])
    r = w.run(capsys)
    assert r["status"] == "done" and r["youtube_url"] == "https://youtu.be/YT123"
    assert w.uploads[0].startswith("มิสซาวัด น.อันนา ท่าจีน วันจันทร์ที่ 23 พ.ย. 2026")
    assert not w.files[0].parent.exists()  # video deleted
    assert w.sleeps == []
    assert w.run(capsys)["youtube_id"] == "YT123" and len(w.uploads) == 1  # same link again


def test_same_run_waits_for_the_live_to_end(monkeypatch, tmp_path, capsys):
    live = info("222222222", status="is_live")
    w = World(monkeypatch, tmp_path, [live, live, info("222222222")])
    assert w.run(capsys)["status"] == "done"
    assert w.sleeps == [300, 300] and len(w.uploads) == 1


def test_live_without_status_waits_until_length_stops_growing(monkeypatch, tmp_path, capsys):
    # Read via the post address: no live_status, length = what has been streamed so far.
    started = datetime(2026, 11, 23, 7, 0, tzinfo=pmass.THAI_TZ)  # fake "now" is 8:00
    going = info("222222222", status=None, ts=started) | {"duration": 3540}
    ended = going | {"duration": 2400}
    w = World(monkeypatch, tmp_path, [going, ended, ended])
    assert w.run(capsys)["status"] == "done"
    assert w.checks == 3 and len(w.uploads) == 1


def test_waiting_has_a_limit(monkeypatch, tmp_path, capsys):
    w = World(monkeypatch, tmp_path, [info("222222222", status="is_live")])
    assert w.run(capsys, "--wait-minutes", "20")["status"] == "waiting"
    assert sum(w.sleeps) == 20 * 60 and w.uploads == []


@pytest.mark.parametrize("message,status", [
    ("This video is only available for registered users.", "not_public"),
    ("Unsupported URL: https://www.facebook.com/login/?next=x", "not_public"),
    ("HTTP Error 500", "failed"),
])
def test_unreadable_post_is_reported_quickly(monkeypatch, tmp_path, capsys, message, status):
    w = World(monkeypatch, tmp_path, [RuntimeError(message)])
    r = w.run(capsys)
    assert r["status"] == status and message in r["last_error"]
    assert w.checks == 3 and sum(w.sleeps) == 120


def test_one_failed_check_is_retried(monkeypatch, tmp_path, capsys):
    w = World(monkeypatch, tmp_path, [RuntimeError("timeout"), info("222222222")])
    r = w.run(capsys)
    assert r["status"] == "done" and "last_error" not in r


def test_live_hidden_after_it_ends_is_not_given_up_early(monkeypatch, tmp_path, capsys):
    hidden = RuntimeError("only available for registered users")
    w = World(monkeypatch, tmp_path, [info("222222222", status="is_live")] + [hidden] * 10 + [info("222222222")])
    assert w.run(capsys)["status"] == "done"


def test_same_title_already_on_youtube(monkeypatch, tmp_path, capsys):
    title = pmass.make_title(CAPTION, datetime(2026, 11, 23, 6, 30, tzinfo=pmass.THAI_TZ)).title
    w = World(monkeypatch, tmp_path, [info("222222222")], recent={title: "OLD1"})
    r = w.run(capsys)
    assert r["status"] == "skipped_duplicate" and r["youtube_id"] == "OLD1" and w.uploads == []

    state = pmass.load_state()
    state["videos"]["222222222"]["replace"] = True
    pmass.save_state(state)
    assert w.run(capsys)["youtube_id"] == "YT123"
    assert "replace" not in pmass.load_state()["videos"]["222222222"]


def test_dry_run_uploads_and_saves_nothing(monkeypatch, tmp_path, capsys):
    w = World(monkeypatch, tmp_path, [info("222222222")])
    r = w.run(capsys, "--dry-run")
    assert r["status"] == "dry_run_ok" and r["title"] and w.uploads == []
    assert not pmass.STATE_FILE.exists()


def test_same_link_copied_differently_has_one_record():
    want = "https://www.facebook.com/share/v/1JSxYNyDBe/"
    for link in (want, want[:-1], want + "?mibextid=wwXIfr", "https://m.facebook.com/share/v/1JSxYNyDBe?x=123456789012"):
        assert pmass.record_key(link) == want
    assert pmass.record_key("https://www.facebook.com/watch/?v=222222222") == "222222222"


def test_merge_keeps_records_saved_by_another_run(monkeypatch, tmp_path):
    monkeypatch.setattr(pmass, "STATE_FILE", tmp_path / "processed.json")
    link = "https://www.facebook.com/share/v/abc/"
    mine = tmp_path / "mine.json"
    mine.write_text(json.dumps({"videos": {link: {"status": "done"}, "other": {"status": "waiting"}}}))
    pmass.save_state({"videos": {"other": {"status": "done"}}})
    monkeypatch.setattr(sys, "argv", ["pmass.py", "--url", link, "--merge-from", str(mine)])
    pmass.main()
    assert pmass.load_state()["videos"] == {link: {"status": "done"}, "other": {"status": "done"}}


LOGIN = ("https://www.facebook.com/login/?next=https%3A%2F%2Fwww.facebook.com%2Fstory.php%3Fstory_fbid%3D2350792388791818"
         "%26id%3D100003864790229%26rdid%3DDjg2czI1QpwIOJKF&rdid=Djg2czI1QpwIOJKF&_fb_noscript=1")


def test_login_wall_is_unwrapped_to_the_post():
    urls = pmass.related_urls(LOGIN)
    assert "https://www.facebook.com/100003864790229/posts/2350792388791818/" in urls
    assert all("/login" not in u for u in urls)
    assert pmass.related_urls("https://www.facebook.com/x/videos/1234567890/") == ["https://www.facebook.com/watch/?v=1234567890"]


def test_get_info_retries_with_post_address(monkeypatch):
    import yt_dlp
    seen = []

    class FakeYDL:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def extract_info(self, url, download=False):
            seen.append(url)
            if "share/v" in url:
                raise yt_dlp.utils.DownloadError(f"ERROR: Unsupported URL: {LOGIN}")
            return {"id": "987654321", "duration": 10}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(pmass, "resolve_share", lambda u, c: [])
    info = pmass.get_info("https://www.facebook.com/share/v/1Q9J8Goia1/", None)
    assert info["_source_url"] == "https://www.facebook.com/100003864790229/posts/2350792388791818/"
    assert len(seen) == 2
