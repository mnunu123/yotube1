"""yt-dlp로 유튜브 영상을 찾고, 고른 화질로 내려받는다."""

import copy
import logging
import re
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import imageio_ffmpeg
from yt_dlp import YoutubeDL
from yt_dlp.postprocessor import PostProcessor
from yt_dlp.utils import DownloadCancelled, sanitize_filename

log = logging.getLogger("yotube1")

COOKIES = Path(__file__).with_name("cookies.txt")
WORK_DIR = Path(tempfile.gettempdir()) / "yotube1"
KEEP_SECONDS = 60 * 60  # 다 받은 파일을 임시 폴더에 두는 시간
FRESH_SECONDS = 60 * 60  # 찾아 둔 영상 정보를 다시 쓰는 시간. 유튜브가 준 파일 주소는 몇 시간 뒤 만료된다.
SLOTS = threading.Semaphore(2)  # 동시에 받는 영상 수

# 이름이 -sr로 끝나는 화질은 유튜브가 저화질 영상을 AI로 키운 것이다. 원본이 아니라서 고르지 않는다.
UPSCALED = "-sr"

# 소리는 MP4에 넣었을 때 어디서나 재생되는 AAC(mp4a)를 먼저 고른다.
BEST = "bv*[format_id!$=-sr]+ba[acodec^=mp4a]/bv*[format_id!$=-sr]+ba/bv*[format_id!$=-sr]/b"

# yt-dlp 오류 문구 → 화면에 보여줄 말. 위에서부터 먼저 맞는 것을 쓴다.
REASONS = [
    (r"not a bot", "유튜브가 이 인터넷 주소를 봇으로 의심해서 막았어요. 잠시 뒤에 다시 해보고, 계속 막히면 README의 '쿠키 넣기'를 따라 해주세요."),
    (r"confirm your age|age.restricted", "나이 제한 영상이에요. README의 '쿠키 넣기'를 하면 받을 수 있어요."),
    (r"members.only|join this channel", "채널 멤버십 전용 영상이에요."),
    (r"private video", "비공개 영상이에요."),
    (r"your country", "이 나라에서는 볼 수 없게 막아 둔 영상이에요."),
    (r"live event will begin|premieres in", "아직 시작하지 않은 방송이에요."),
    (r"\bDRM\b", "복제 방지(DRM)가 걸린 영상이라 받을 수 없어요."),
    (r"no space left|not enough space", "디스크 공간이 부족해요."),
    (r"HTTP Error 429", "요청이 너무 많아서 유튜브가 잠시 막았어요. 조금 있다가 다시 해주세요."),
    (r"HTTP Error 403", "유튜브가 다운로드를 거부했어요. 프로그램을 껐다 켜면 yt-dlp가 최신으로 바뀌니 그 뒤에 다시 해주세요."),
    (r"HTTP Error 5|resolve|getaddrinfo|unreachable|timed out|connection", "유튜브에 연결하지 못했어요. 인터넷 연결을 확인하고 다시 해주세요."),
    (r"unavailable|has been removed|no longer available|terminated", "볼 수 없는 영상이에요. 삭제됐거나 주소가 틀렸을 수 있어요."),
]


class UserError(Exception):
    """화면에 그대로 보여줄 오류."""


def explain(error):
    """yt-dlp 오류를 사람이 읽을 말로 바꾼다."""
    text = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*(\S+:\s)?)?", "", str(error))
    for pattern, message in REASONS:
        if re.search(pattern, text, re.IGNORECASE):
            return message
    return f"받지 못했어요. yt-dlp가 알려준 이유: {text.splitlines()[0][:200] if text else type(error).__name__}"


# ---------------------------------------------------------------- 영상 찾기


def read_video_id(text):
    """유튜브 주소에서 영상 ID만 뽑는다."""
    text = text.strip()
    try:
        url = urlsplit(text if "://" in text else f"https://{text}")
        host = (url.hostname or "").lower()
    except ValueError:
        raise UserError("주소를 읽을 수 없어요. 유튜브 영상 주소를 그대로 붙여넣어 주세요.") from None

    path = [part for part in url.path.split("/") if part]
    query = parse_qs(url.query)
    if host in ("youtu.be", "www.youtu.be"):
        found = path[0] if path else ""
    elif host in ("youtube.com", "youtube-nocookie.com") or host.endswith((".youtube.com", ".youtube-nocookie.com")):
        if len(path) > 1 and path[0] in ("shorts", "live", "embed", "v"):
            found = path[1]
        else:
            found = query.get("v", [""])[0]
    else:
        raise UserError("유튜브 주소가 아니에요. youtube.com이나 youtu.be 주소를 넣어주세요.")

    if re.fullmatch(r"[\w-]{11}", found, re.ASCII):
        return found
    if "list" in query:
        raise UserError("재생목록 주소예요. 받고 싶은 영상을 열고 그 주소를 넣어주세요.")
    raise UserError("영상 주소가 아니에요. 받고 싶은 영상을 열고 그 주소를 넣어주세요.")


def watch_url(video_id):
    return f"https://www.youtube.com/watch?v={video_id}"


def ydl_options(**extra):
    options = {
        "quiet": True,
        "noprogress": True,
        "color": "never",
        "logger": log,
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        **extra,
    }
    if COOKIES.exists():
        options["cookiefile"] = str(COOKIES)
    return options


# 영상 ID → (찾은 시각, yt-dlp가 알아낸 정보). 유튜브는 자주 물으면 봇으로 의심하므로 받을 때 다시 묻지 않는다.
found = {}


def find_video(text):
    """주소로 영상을 찾아 제목과 고를 수 있는 화질을 돌려준다."""
    video_id = read_video_id(text)
    try:
        with YoutubeDL(ydl_options(format=BEST)) as ydl:
            info = ydl.extract_info(watch_url(video_id), download=False)
            info = ydl.sanitize_info(info, remove_private_keys=True)
    except Exception as error:
        raise UserError(explain(error)) from error
    refuse_live(info)
    choices = list_choices(info["formats"])
    if not choices:
        raise UserError("받을 수 있는 화질을 찾지 못했어요. 프로그램을 껐다 켠 뒤에 다시 해주세요.")

    now = time.monotonic()
    for old in [key for key, (when, _) in list(found.items()) if now - when > FRESH_SECONDS]:
        found.pop(old, None)
    found[video_id] = (now, info)
    return {
        "id": video_id,
        "title": info.get("title") or video_id,
        "channel": info.get("channel") or info.get("uploader") or "",
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "choices": choices,
    }


def recall(video_id):
    """조금 전에 찾은 영상이면 그때 알아낸 정보를 돌려준다."""
    when, info = found.get(video_id, (0, None))
    return copy.deepcopy(info) if info and time.monotonic() - when < FRESH_SECONDS else None


def refuse_live(info):
    if info.get("live_status") in ("is_live", "post_live"):
        raise UserError("라이브 방송은 끝나고 유튜브가 영상으로 정리한 뒤에 받을 수 있어요.")


def list_choices(formats):
    """화질마다 가장 좋은 것 하나씩, 좋은 순서로 고른다.

    formats는 yt-dlp가 나쁜 것부터 좋은 것 순으로 정렬해 둔 목록이다.
    """
    best_first = list(reversed(formats))
    videos = [
        f for f in best_first
        if f.get("vcodec") != "none" and f.get("width") and f.get("height")
        and not f["format_id"].endswith(UPSCALED)
    ]
    audios = [f for f in best_first if f.get("vcodec") == "none" and f.get("acodec") != "none"]
    audio = next((f for f in audios if (f.get("acodec") or "").startswith("mp4a")), audios[0] if audios else {})

    sdr, hdr, h264 = {}, None, None
    for f in videos:
        if is_hdr(f):
            hdr = hdr or f
        else:
            sdr.setdefault(lines(f), f)
            if (f.get("vcodec") or "").startswith("avc1"):
                h264 = h264 or f

    picked = sorted(sdr.values(), key=lines, reverse=True)
    if hdr and (not picked or lines(hdr) >= lines(picked[0])):
        picked.insert(0, hdr)
    choices = [describe(f, audio) for f in picked]
    if h264 and h264 not in picked:
        # 1080p까지만 있는 옛 코덱이지만 어떤 편집 프로그램에서도 열린다. 같은 화질 바로 뒤에 둔다.
        place = picked.index(sdr[lines(h264)]) + 1
        choices.insert(place, describe(h264, audio, codec="H.264", note="편집 프로그램에서 안 열릴 때"))
    return choices


def describe(f, audio, codec="", note=None):
    video_bytes, audio_bytes = size_of(f), size_of(audio)
    has_sound = f.get("acodec") not in (None, "none")
    return {
        "format_id": f["format_id"],
        "label": f"{label(f)} {codec}".strip(),
        "width": f["width"],
        "height": f["height"],
        "bytes": video_bytes and video_bytes + (0 if has_sound else audio_bytes),
        "hdr": is_hdr(f),
        "note": note or ("HDR 모니터나 TV용" if is_hdr(f) else None),
    }


def lines(f):
    """유튜브가 부르는 화질 숫자(2160p의 2160). 세로 영상은 짧은 쪽이 기준이다."""
    named = re.search(r"(\d{3,4})p", f.get("format_note") or "")
    return int(named[1]) if named else min(f["width"], f["height"])


def label(f):
    parts = [{4320: "8K", 2160: "4K"}.get(lines(f), f"{lines(f)}p")]
    if (f.get("fps") or 0) > 30:
        parts.append(f"{round(f['fps'])}fps")
    if is_hdr(f):
        parts.append("HDR")
    return " ".join(parts)


def is_hdr(f):
    return (f.get("dynamic_range") or "SDR") != "SDR"


def size_of(f):
    return int(f.get("filesize") or f.get("filesize_approx") or 0)


# ---------------------------------------------------------------- 내려받기

jobs = {}


def start_job(video_id, format_id):
    job = Job(video_id, format_id)
    jobs[job.id] = job
    threading.Thread(target=job.run, daemon=True).start()
    return job


def clear_work_dir():
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)


class Job:
    """다운로드 하나. state: waiting → preparing → downloading → merging → done (또는 failed, cancelled)"""

    def __init__(self, video_id, format_id):
        self.id = uuid.uuid4().hex
        self.video_id = video_id
        self.format_id = format_id
        self.folder = WORK_DIR / self.id
        self.state = "waiting"
        self.error = None
        self.file = None
        self.file_name = None
        self.speed = None
        self.sizes = {}  # 영상과 소리를 따로 받으므로 크기도 따로 센다
        self.received = {}
        self.cancelled = False

    def status(self):
        total, received = sum(list(self.sizes.values())), sum(list(self.received.values()))
        return {
            "state": self.state,
            "error": self.error,
            "file_name": self.file_name,
            "received": received,
            "total": total,
            "speed": self.speed,
            "seconds_left": (total - received) / self.speed if self.speed and total > received else None,
        }

    def cancel(self):
        self.cancelled = True

    def stop_if_cancelled(self):
        if self.cancelled:
            raise DownloadCancelled

    def run(self):
        with SLOTS:
            try:
                self.stop_if_cancelled()
                self.state = "preparing"
                self.download()
                self.state = "done"
            except DownloadCancelled:
                self.state = "cancelled"
            except UserError as error:
                self.error, self.state = str(error), "failed"
            except Exception as error:
                log.exception("다운로드 실패")
                self.error, self.state = explain(error), "failed"

        if self.state == "done":
            timer = threading.Timer(KEEP_SECONDS, self.discard)
            timer.daemon = True
            timer.start()
        else:
            shutil.rmtree(self.folder, ignore_errors=True)

    def download(self):
        self.folder.mkdir(parents=True)
        chosen = self.format_id
        options = ydl_options(
            format=f"{chosen}+ba[acodec^=mp4a]/{chosen}+ba/{chosen}/{BEST}",
            merge_output_format="mp4",
            outtmpl=str(self.folder / "%(id)s.%(ext)s"),
            progress_hooks=[self.on_progress],
            postprocessor_hooks=[self.on_postprocess],
        )
        with YoutubeDL(options) as ydl:
            ydl.add_post_processor(BeforeDownload(self), when="before_dl")
            info = recall(self.video_id)
            if info:
                info = ydl.process_ie_result(info, download=True)
            else:
                info = ydl.extract_info(watch_url(self.video_id))
        self.file = Path(info["requested_downloads"][0]["filepath"])
        title = sanitize_filename(info.get("title") or self.video_id)[:120].strip()
        self.file_name = f"{title} ({label(info)}){self.file.suffix}"

    def before_download(self, info):
        refuse_live(info)
        for f in info.get("requested_formats") or [info]:
            self.sizes[f["format_id"]] = size_of(f)
        # 따로 받은 영상과 소리를 합치는 동안은 두 벌이 함께 있다
        if shutil.disk_usage(WORK_DIR).free < sum(self.sizes.values()) * 2:
            raise UserError("디스크 공간이 부족해요. 영상 크기의 두 배쯤 비워 두고 다시 해주세요.")

    def on_progress(self, progress):
        self.stop_if_cancelled()
        part = progress["info_dict"]["format_id"]
        self.received[part] = progress.get("downloaded_bytes") or 0
        total = progress.get("total_bytes") or progress.get("total_bytes_estimate")
        if total:
            self.sizes[part] = total
        self.speed = progress.get("speed")
        self.state = "downloading"

    def on_postprocess(self, progress):
        self.stop_if_cancelled()
        if progress["postprocessor"] == "Merger" and progress["status"] == "started":
            self.state = "merging"

    def discard(self):
        jobs.pop(self.id, None)
        shutil.rmtree(self.folder, ignore_errors=True)


class BeforeDownload(PostProcessor):
    """yt-dlp가 화질을 고른 뒤, 받기 직전에 Job에게 알려준다."""

    def __init__(self, job):
        super().__init__()
        self.job = job

    def run(self, info):
        self.job.before_download(info)
        return [], info
