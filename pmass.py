"""P mass: copy Father Pongthep's finished Facebook live Masses to his YouTube channel.

Runs on GitHub Actions, once per Facebook link (workflow input "fb_url"):
  1. Reads the video. If it is still live, checks again every 5 minutes until it has ended.
  2. Downloads the finished video to a temporary folder (never into the repository).
  3. Writes the YouTube title/description from the Facebook caption (title_rules.py).
  4. Uploads to YouTube and deletes the local file.
  5. Prints one "RESULT: {...}" line and saves the outcome in state/processed.json.
     Nothing is e-mailed; whoever started the run reads the result.

Settings come from environment variables (GitHub Secrets) - see README.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
import urllib.request
from datetime import datetime, timedelta, timezone
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from title_rules import make_title

THAI_TZ = timezone(timedelta(hours=7))
ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state" / "processed.json"

YT_PRIVACY = os.environ.get("YT_PRIVACY", "private")  # private | unlisted | public
LIVE_END_GRACE = timedelta(minutes=10)     # upload only when the stream ended at least this long ago
LIVE_SURELY_ENDED = timedelta(minutes=30)  # ...and skip the "length stopped growing" check after this
CHECK_EVERY = 300       # seconds between checks while a live is still going
MAX_ERRORS = 3          # give up after this many failed tries in a row...
ERROR_RETRY = 60        # ...this many seconds apart
MAX_ERRORS_LIVE = 36    # once the live has been seen, Facebook may hide it for a while after it ends: try for 3 hours
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(*a):
    print(datetime.now(THAI_TZ).strftime("%H:%M:%S"), *a, flush=True)


# ----------------------------------------------------------------------------- state

def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text("utf-8"))
    return {"videos": {}}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n", "utf-8")


# ----------------------------------------------------------------------------- Facebook

def cookie_file() -> str | None:
    """FB_COOKIES secret (Netscape cookies.txt text) -> temp file path, if provided."""
    data = os.environ.get("FB_COOKIES", "").strip()
    if not data:
        return None
    path = Path(tempfile.gettempdir()) / "fb_cookies.txt"
    if not data.startswith("# "):
        data = "# Netscape HTTP Cookie File\n" + data
    path.write_text(data + "\n", "utf-8")
    return str(path)


def ydl_opts(cookies: str | None, **extra) -> dict:
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "http_headers": {"User-Agent": UA},
            "retries": 10, "fragment_retries": 10, "socket_timeout": 60}
    if cookies:
        opts["cookiefile"] = cookies
    opts.update(extra)
    return opts


LOGIN_URL_RE = re.compile(r"https?://(?:[\w-]+\.)?facebook\.com/login(?:\.php)?/?\?[^\s'\"]+", re.I)


def unwrap_login(url: str) -> str:
    """facebook.com/login/?next=<real page> -> <real page>. Other links are returned unchanged."""
    p = urlparse(url)
    if "facebook.com" in p.netloc and p.path.rstrip("/") in ("/login", "/login.php"):
        nxt = parse_qs(p.query).get("next", [""])[0]
        if nxt.startswith("http"):
            return nxt
    return url


def related_urls(url: str) -> list[str]:
    """Other addresses of the same Facebook video/post that yt-dlp's Facebook extractor understands.

    A share link (facebook.com/share/v/...) sometimes lands on the login page, with the real post
    (story.php?story_fbid=...&id=...) in its "next" parameter. yt-dlp cannot read the login page,
    but it can often read the post itself.
    """
    url = unwrap_login(url)
    out: list[str] = []
    q = parse_qs(urlparse(url).query)
    vid = (q.get("v") or q.get("video_id") or [""])[0]
    m = re.search(r"/(?:videos|reel)/(?:[^/?#]+/)?(\d{9,20})", url)
    vid = vid or (m.group(1) if m else "")
    if vid:
        out.append(f"https://www.facebook.com/watch/?v={vid}")
    fbid, owner = (q.get("story_fbid") or [""])[0], (q.get("id") or [""])[0]
    if fbid and owner:
        out += [f"https://www.facebook.com/{owner}/posts/{fbid}/",
                f"https://www.facebook.com/story.php?story_fbid={fbid}&id={owner}",
                f"https://m.facebook.com/story.php?story_fbid={fbid}&id={owner}"]
    if not out and "/login" not in urlparse(url).path:
        out.append(url)
    return out


def resolve_share(url: str, cookies: str | None) -> list[str]:
    """Follow a share / fb.watch short link ourselves and return the addresses it points to."""
    if not re.search(r"facebook\.com/share/|fb\.watch/", url):
        return []
    try:
        handlers = []
        if cookies:
            jar = MozillaCookieJar(cookies)
            jar.load(ignore_discard=True, ignore_expires=True)
            handlers.append(urllib.request.HTTPCookieProcessor(jar))
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "th-TH,th;q=0.9,en;q=0.8"})
        with urllib.request.build_opener(*handlers).open(req, timeout=40) as r:
            final = r.geturl()
    except Exception as e:  # noqa: BLE001
        final = getattr(e, "url", None) or (e.geturl() if hasattr(e, "geturl") else "")
        if not final:
            log("Could not follow share link", url, "-", e)
            return []
    log("Share link leads to:", final)
    return related_urls(final)


def get_info(url: str, cookies: str | None) -> dict:
    """Read video details with yt-dlp, trying other addresses of the same post if the link fails.

    The address that worked is stored in info["_source_url"] so the download uses it too.
    """
    import yt_dlp
    candidates = [url]
    tried: list[str] = []
    first_error: Exception | None = None
    resolved = False
    while candidates:
        cand = candidates.pop(0)
        if cand in tried:
            continue
        tried.append(cand)
        try:
            with yt_dlp.YoutubeDL(ydl_opts(cookies)) as ydl:
                info = ydl.extract_info(cand, download=False)
            if cand != url:
                log("Read the video via", cand)
            info["_source_url"] = cand
            return info
        except Exception as e:  # noqa: BLE001
            log(f"Could not read {cand}: {str(e)[:300]}")
            first_error = first_error or e
            for login in LOGIN_URL_RE.findall(str(e)):
                candidates += related_urls(login)
            if not resolved:
                resolved = True
                candidates += resolve_share(url, cookies)
    msg = str(first_error)
    if LOGIN_URL_RE.search(msg) and not cookies:
        msg += f"\n(Facebook asks for a login; tried {len(tried)} addresses of this post)"
    raise RuntimeError(msg) from first_error


def download(url: str, cookies: str | None, folder: Path) -> Path:
    import yt_dlp
    opts = ydl_opts(
        cookies,
        format="bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        merge_output_format="mp4",
        outtmpl=str(folder / "%(id)s.%(ext)s"),
        concurrent_fragment_downloads=4,
    )
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    files = sorted(folder.glob("*.mp4"), key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise RuntimeError("Download finished but no .mp4 file was produced")
    return files[0]


# ----------------------------------------------------------------------------- YouTube

def youtube():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def recent_uploads(yt) -> dict[str, str]:
    """Latest uploads on the channel: title -> video id."""
    ch = yt.channels().list(part="contentDetails", mine=True).execute()["items"][0]
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    items = yt.playlistItems().list(part="snippet", playlistId=uploads, maxResults=25).execute().get("items", [])
    return {i["snippet"]["title"]: i["snippet"]["resourceId"]["videoId"] for i in items}


def upload(yt, path: Path, title: str, description: str, recorded: datetime | None) -> str:
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload
    body = {
        "snippet": {"title": title, "description": description[:5000], "categoryId": "29",
                    "defaultLanguage": "th", "defaultAudioLanguage": "th"},
        "status": {"privacyStatus": YT_PRIVACY, "selfDeclaredMadeForKids": True},
    }
    if recorded:
        body["recordingDetails"] = {"recordingDate": recorded.astimezone(timezone.utc).isoformat()}
    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=64 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part=",".join(body), body=body, media_body=media, notifySubscribers=False)
    response, errors = None, 0
    while response is None:
        try:
            status, response = req.next_chunk()
            if status:
                log(f"Upload {int(status.progress() * 100)}%")
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and errors < 8:
                errors += 1
                time.sleep(2 ** errors)
                continue
            raise
    return response["id"]


# ----------------------------------------------------------------------------- main flow

def live_start(info: dict) -> datetime | None:
    ts = info.get("release_timestamp") or info.get("timestamp")
    return datetime.fromtimestamp(ts, THAI_TZ) if ts else None


def process(vid: str, url: str, state: dict, cookies: str | None, dry_run: bool) -> None:
    rec = state["videos"].setdefault(vid, {"status": "new", "attempts": 0})
    rec["last_check"] = datetime.now(THAI_TZ).isoformat(timespec="minutes")
    if rec.get("status") == "done" and not dry_run:
        log("Already uploaded:", rec.get("youtube_id"))
        return
    info = get_info(url, cookies)
    vid = str(info.get("id") or vid)
    caption = (info.get("description") or info.get("title") or "").strip()
    started = live_start(info)
    live_status = info.get("live_status")
    log(f"Video {vid}: live_status={live_status} started={started} duration={info.get('duration')}")

    # Facebook does not always report live_status, so also treat "live" flag / no length as not finished.
    if live_status in ("is_live", "is_upcoming", "post_live") or info.get("is_live") or not info.get("duration"):
        log("Still live / replay not ready yet - will check again")
        rec["status"] = "waiting"
        return
    # When the video is read via the post address, Facebook gives no live status at all and the
    # length is just "how much has been streamed so far". So only treat the live as finished when
    # (a) its start time + length is at least LIVE_END_GRACE ago, and (b) the length has not changed
    # since the previous check (or the live clearly ended long ago).
    duration = float(info["duration"])
    seen, rec["seen_duration"] = rec.get("seen_duration"), duration
    ended_ago = (datetime.now(THAI_TZ) - (started + timedelta(seconds=duration))) if started else None
    stable = seen is not None and abs(float(seen) - duration) < 1
    if ended_ago is not None and ended_ago < LIVE_END_GRACE:
        log(f"Live seems to be still going (stream reaches {int(ended_ago.total_seconds() // 60)} min ago) - will check again")
        rec["status"] = "waiting"
        return
    if not stable and (ended_ago is None or ended_ago < LIVE_SURELY_ENDED):
        log("Waiting one more check to make sure the video length has stopped growing")
        rec["status"] = "waiting"
        return

    t = make_title(caption, started)
    rec["title"] = t.title
    rec["warnings"] = t.warnings
    log("Title:", t.title, f"({len(t.title)} chars)")

    if dry_run:
        log("Description:\n" + t.description)
        rec["status"] = "dry_run_ok"
        return

    yt = youtube()
    recent = recent_uploads(yt)
    if t.title in recent and not rec.get("replace"):
        log("Same title already on YouTube - skipped (probably uploaded by hand)")
        rec.update(status="skipped_duplicate", youtube_id=recent[t.title])
        return

    work = Path(tempfile.mkdtemp(prefix="pmass-"))  # outside the repository
    try:
        file = download(info.get("_source_url") or url, cookies, work)
        size_mb = file.stat().st_size // (1024 * 1024)
        log(f"Downloaded {file.name} ({size_mb} MB)")
        yt_id = upload(yt, file, t.title, t.description, started)
    finally:
        shutil.rmtree(work, ignore_errors=True)  # video deleted right after upload
        log("Temporary video files deleted")

    rec.pop("replace", None)
    rec.update(status="done", youtube_id=yt_id,
               uploaded_at=datetime.now(THAI_TZ).isoformat(timespec="minutes"))
    save_state(state)
    log(f"UPLOADED: https://studio.youtube.com/video/{yt_id}/edit")


NOT_PUBLIC_RE = re.compile(r"registered users|facebook\.com/login|asks for a login", re.I)


def record_key(url: str) -> str:
    """Name of this video in the state file; the same for every way of copying the same link."""
    m = re.search(r"(\d{9,20})", url.split("/share/")[0] if "/share/" in url else url)
    if m:
        return m.group(1)
    p = urlparse(url)
    if "/share/" in p.path or "fb.watch" in p.netloc:
        host = "fb.watch" if "fb.watch" in p.netloc else "www.facebook.com"
        return f"https://{host}{p.path.rstrip('/')}/"
    return url


def handle_link(url: str, state: dict, cookies: str | None, dry_run: bool, wait_minutes: int) -> dict:
    """Process one link, waiting for a live to end. Returns the outcome; never raises for a bad link."""
    vid = record_key(url)
    rec = state["videos"].setdefault(vid, {"status": "new", "attempts": 0})
    errors, waited, seen_live = 0, 0, False
    while True:
        try:
            process(vid, url, state, cookies, dry_run)
            errors = 0
            rec.pop("last_error", None)
            if rec["status"] != "waiting":
                break
            seen_live = True
            pause = CHECK_EVERY
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            errors += 1
            rec["attempts"] = rec.get("attempts", 0) + 1
            rec["last_error"] = str(e)[:300]
            rec["status"] = "failed"
            if errors >= (MAX_ERRORS_LIVE if seen_live else MAX_ERRORS):
                if NOT_PUBLIC_RE.search(str(e)):
                    rec["status"] = "not_public"
                break
            pause = CHECK_EVERY if seen_live else ERROR_RETRY
        if waited + pause > wait_minutes * 60:
            log("Waited long enough - stopping")
            break
        if not dry_run:
            save_state(state)
        time.sleep(pause)
        waited += pause
    if not dry_run:
        save_state(state)
    result = {"key": vid, "url": url, "status": rec["status"]}
    result.update({k: rec[k] for k in ("title", "warnings", "youtube_id", "last_error") if rec.get(k)})
    if rec.get("youtube_id"):
        result["youtube_url"] = f"https://youtu.be/{rec['youtube_id']}"
    return result


def merge_record(key: str, mine: Path) -> None:
    """Copy one video's record from another state file into this one (two links can run at once)."""
    state = load_state()
    state["videos"][key] = json.loads(mine.read_text("utf-8"))["videos"][key]
    save_state(state)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="the Facebook video link to put on YouTube")
    ap.add_argument("--dry-run", action="store_true", help="read Facebook + make title, no upload")
    ap.add_argument("--wait-minutes", type=int, default=300, help="how long to wait for a live to end")
    ap.add_argument("--merge-from", type=Path, help="only copy this link's record from another state file")
    args = ap.parse_args()
    url = args.url.strip()

    if args.merge_from:
        merge_record(record_key(url), args.merge_from)
        return 0

    result = handle_link(url, load_state(), cookie_file(), args.dry_run, args.wait_minutes)
    line = json.dumps(result, ensure_ascii=False)
    log("RESULT:", line)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"```json\n{line}\n```\n")
    # Always 0: a non-zero exit would make GitHub e-mail the owner "run failed".
    return 0


if __name__ == "__main__":
    sys.exit(main())
