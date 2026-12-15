"""Havoladan video va rasmlarni yuklab berish: Instagram, Pinterest.

- Video: yt-dlp (Unlicense, kutubxona sifatida).
- Rasm/karusel: gallery-dl (GPL-2) — kodini import qilmaymiz, alohida dastur
  (subprocess) sifatida chaqiramiz, shuning uchun repo MIT bo'lib qoladi.
- Har bir video ffmpeg orqali MP4 (H.264 + AAC) ga keltiriladi: VP9/AV1 iPhone va
  Mac'dagi Telegram'da ochilmaydi. Telegram limitidan katta bo'lsa siqiladi.
"""

import asyncio
import base64
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile, InputMediaDocument, InputMediaPhoto, InputMediaVideo, Message

log = logging.getLogger("genty.downloader")

ENABLED = os.getenv("DOWNLOADER", "true").lower() not in ("0", "false", "no", "off")
MAX_MB = float(os.getenv("DL_MAX_MB", "49"))  # Bot API orqali yuborish limiti 50 MB
MAX_MINUTES = float(os.getenv("DL_MAX_MINUTES", "30"))  # bundan uzun videolar yuklanmaydi
PARALLEL = int(os.getenv("DL_PARALLEL", "2"))
# Rasmlar fayl (document) qilib yuboriladi: Telegram foto sifatida siqib, xiralashtiradi
PHOTO_AS_FILE = os.getenv("DL_PHOTO_AS_FILE", "true").lower() not in ("0", "false", "no", "off")
TIMEOUT = float(os.getenv("DL_TIMEOUT", "300"))  # bitta havola uchun umumiy vaqt (soniya)
# Netscape cookies.txt mazmuni (oddiy matn yoki base64). Instagram blok qilsa kerak bo'ladi.
COOKIES = os.getenv("DL_COOKIES", "")

MAX_BYTES = int(MAX_MB * 1024 * 1024)
PHOTO_MAX_BYTES = 10 * 1024 * 1024  # sendPhoto limiti
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".flv", ".3gp", ".ts"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".gif", ".bmp"}

URL_RE = re.compile(
    r"(?:https?://)?(?:[\w-]+\.)*(?:"
    r"(?:instagram\.com|instagr\.am)/(?:[\w.]+/)?(?:p|reel|reels|tv|share)/|"
    r"pinterest\.[a-z.]+/pin/|pin\.it/"
    r")[^\s<>\"'«»]+",
    re.I,
)
KEYWORDS = re.compile(r"\b(yukla|yuklab|download|скача|скачай|сохрани)", re.I)

_sem = asyncio.Semaphore(PARALLEL)


class DownloadError(Exception):
    """Foydalanuvchiga ko'rsatiladigan xato matni."""


@dataclass
class Media:
    path: Path | None
    kind: str  # "video" | "photo" | "document"
    width: int | None = None
    height: int | None = None
    duration: int | None = None
    file_id: str | None = None  # Telegram'da allaqachon bor fayl (keshdan)


def find_urls(text: str) -> list[str]:
    urls = []
    for m in URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(").,!?")
        urls.append(url if re.match(r"https?://", url, re.I) else "https://" + url)
    return urls


def message_text(message: Message) -> str:
    """Matn + yashirin havolalar (text_link) — ulashilgan xabarlarda havola matn ostida bo'lishi mumkin."""
    text = message.text or message.caption or ""
    hidden = [e.url for e in (message.entities or message.caption_entities or []) if getattr(e, "url", None)]
    return " ".join([text, *hidden]) if hidden else text


def wants_download(message: Message) -> bool:
    """Xabarda qo'llab-quvvatlanadigan havola bo'lsa va u savol emas bo'lsa."""
    if not ENABLED:
        return False
    text = message_text(message)
    urls = find_urls(text)
    if not urls:
        return False
    rest = URL_RE.sub("", text)
    if KEYWORDS.search(rest):
        return True
    # Faqat havola, yoki "Pinterest'dagi shu pinni ko'ring:" kabi qisqa ulashish matni bilan.
    # Savol bo'lsa ("bu videoda nima deyilgan?") AI javob beradi.
    words = re.findall(r"\w+", rest)
    return "?" not in rest and len(words) <= 12


# ---------- yordamchi vositalar ----------

def ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:  # zaxira: pip paketidagi statik ffmpeg
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # noqa: BLE001
        raise DownloadError("Serverda ffmpeg topilmadi.") from e


def cookies_file(workdir: Path) -> str | None:
    if not COOKIES.strip():
        return None
    raw = COOKIES.strip()
    if "\t" not in raw and "Netscape" not in raw:
        try:
            raw = base64.b64decode(raw).decode()
        except Exception:  # noqa: BLE001
            pass
    path = workdir / "cookies.txt"
    path.write_text(normalize_cookies(raw))
    return str(path)


def normalize_cookies(raw: str) -> str:
    """Railway yoki nusxalashda TAB'lar bo'shliqqa aylanib qoladi: qatorlarni qayta TAB bilan yig'amiz."""
    lines = ["# Netscape HTTP Cookie File"]
    for line in raw.replace("\r", "").split("\n"):
        line = line.strip()
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        parts = line.split("\t") if line.count("\t") >= 6 else line.split()
        if len(parts) < 7:
            continue
        lines.append("\t".join(parts[:6] + [" ".join(parts[6:])]))
    return "\n".join(lines) + "\n"


class _QuietLogger:
    """yt-dlp xabarlarini logga yozadi, lekin cookie qiymatlarini chiqarmaydi."""

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        if "cookie" not in msg.lower():
            log.info("yt-dlp: %s", msg[:300])

    def error(self, msg: str) -> None:
        log.info("yt-dlp: %s", msg[:500])


async def run(*args: str, timeout: float = 900) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise DownloadError("Yuklash juda uzoq davom etdi.")
    except asyncio.CancelledError:  # umumiy vaqt tugadi: jarayonni ham to'xtatamiz
        proc.kill()
        raise
    return proc.returncode, out.decode(errors="replace")


@dataclass
class Probe:
    vcodec: str | None
    acodec: str | None
    width: int
    height: int
    duration: float
    rotate: int = 0


async def probe(path: Path) -> Probe:
    """ffprobe shart emas: `ffmpeg -i` chiqishidan kodek, o'lcham va davomiylikni o'qiymiz."""
    _, out = await run(ffmpeg_bin(), "-hide_banner", "-i", str(path), timeout=60)
    v = re.search(r"Stream #.*?Video: (\w+).*?(\d{2,5})x(\d{2,5})", out)
    a = re.search(r"Stream #.*?Audio: (\w+)", out)
    d = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", out)
    r = re.search(r"rotate\s*:\s*(-?\d+)|rotation of (-?\d+(?:\.\d+)?)", out)
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0.0
    w, h = (int(v.group(2)), int(v.group(3))) if v else (0, 0)
    rot = abs(int(float(r.group(1) or r.group(2)))) if r else 0
    if rot in (90, 270):
        w, h = h, w
    return Probe(v.group(1) if v else None, a.group(1) if a else None, w, h, dur, rot)


async def to_h264(src: Path) -> Media:
    """Videoni iOS/macOS'da ochiladigan MP4 (H.264 + AAC) ga keltiradi, kerak bo'lsa siqadi."""
    info = await probe(src)
    if not info.vcodec:
        raise DownloadError("Faylda video topilmadi.")
    dst = src.with_name(src.stem + ".tg.mp4")
    size = src.stat().st_size
    ok_codecs = info.vcodec == "h264" and info.acodec in (None, "aac")
    log.info("Video: %s/%s %dx%d, %.1f MB -> %s", info.vcodec, info.acodec, info.width, info.height,
             size / 1048576, "nusxa" if ok_codecs and size <= MAX_BYTES else "qayta kodlash")
    if ok_codecs and size <= MAX_BYTES:
        # Faqat MP4 ga qayta o'raymiz (tez, sifat yo'qolmaydi)
        code, out = await run(
            ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(dst),
        )
    else:
        args = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
                "-map", "0:v:0", "-map", "0:a:0?",
                "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                "-profile:v", "high", "-level", "4.1",
                "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart"]
        long_side = 1920
        if size > MAX_BYTES and info.duration > 0:
            # Fayl limitga sig'ishi uchun bitreytni davomiylikdan hisoblaymiz
            total = MAX_BYTES * 8 * 0.92 / info.duration
            vbit = int(total - 128_000)
            if vbit < 150_000:
                raise DownloadError(f"Video juda uzun: {MAX_MB:.0f} MB ga sig'maydi.")
            long_side = 1280 if vbit > 1_500_000 else 854 if vbit > 600_000 else 640
            args += ["-b:v", str(vbit), "-maxrate", str(int(vbit * 1.2)), "-bufsize", str(vbit * 2)]
        else:
            args += ["-crf", "23"]
        scale = (
            f"scale='if(gt(iw,ih),min({long_side},iw),-2)':'if(gt(iw,ih),-2,min({long_side},ih))',"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        )
        args += ["-vf", scale, str(dst)]
        code, out = await run(*args, timeout=1800)
    if code != 0 or not dst.exists():
        log.warning("ffmpeg xatosi: %s", out[-800:])
        raise DownloadError("Videoni MP4 ga o'tkazib bo'lmadi.")
    if dst.stat().st_size > MAX_BYTES:
        raise DownloadError(f"Video {MAX_MB:.0f} MB dan katta, yuborib bo'lmaydi.")
    final = await probe(dst)
    return Media(dst, "video", final.width or None, final.height or None, int(final.duration) or None)


async def to_photo(src: Path) -> Media:
    """Rasmni Telegram tushunadigan JPG/PNG ga keltiradi."""
    ext = src.suffix.lower()
    if ext == ".gif":
        return await to_h264(src)  # animatsiya -> video
    path = src
    if ext not in (".jpg", ".jpeg", ".png"):
        path = src.with_suffix(".jpg")
        code, _ = await run(ffmpeg_bin(), "-y", "-loglevel", "error", "-i", str(src), "-q:v", "2", str(path))
        if code != 0 or not path.exists():
            return Media(src, "document")
    kind = "photo" if path.stat().st_size <= PHOTO_MAX_BYTES and not PHOTO_AS_FILE else "document"
    return Media(path, kind)


# ---------- yuklovchilar ----------

def _ytdlp_download(url: str, workdir: Path, cookies: str | None) -> list[Path]:
    import yt_dlp

    def short_enough(info, *, incomplete):
        dur = info.get("duration")
        if dur and dur > MAX_MINUTES * 60:
            return f"too long: {dur}"
        return None

    opts = {
        "outtmpl": str(workdir / "%(id)s.%(ext)s"),
        # Avval H.264 (avc1) + AAC (mp4a) ni tanlaymiz; bo'lmasa istalganini olib, keyin o'tkazamiz
        "format": (
            "bv*[vcodec^=avc1][height<=1080]+ba[acodec^=mp4a]/"
            "b[vcodec^=avc1][height<=1080]/"
            "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"
        ),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "playlist_items": "1-10",
        "max_filesize": 1500 * 1024 * 1024,
        "match_filter": short_enough,
        "ffmpeg_location": ffmpeg_bin(),
        "quiet": True,
        "no_warnings": True,
        "logger": _QuietLogger(),
        "noprogress": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    if cookies:
        opts["cookiefile"] = cookies
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info is None:
            raise DownloadError(f"Video juda uzun ({MAX_MINUTES:.0f} daqiqadan oshmasin).")
    return sorted(p for p in workdir.iterdir() if p.suffix.lower() in VIDEO_EXT | IMAGE_EXT and p.is_file())


async def ytdlp(url: str, workdir: Path, cookies: str | None) -> list[Path]:
    out = workdir / "ytdlp"
    out.mkdir()
    try:
        return await asyncio.to_thread(_ytdlp_download, url, out, cookies)
    except DownloadError:
        raise
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "too long" in msg:
            raise DownloadError(f"Video juda uzun ({MAX_MINUTES:.0f} daqiqadan oshmasin).") from e
        raise RuntimeError(msg) from e


async def gallery_dl(url: str, workdir: Path, cookies: str | None) -> list[Path]:
    out = workdir / "gdl"
    out.mkdir()
    args = [sys.executable, "-m", "gallery_dl", "-q", "-D", str(out),
            "-o", "videos=true", "--sleep-request", "0", "--range", "1-20", "--http-timeout", "30"]
    if cookies:
        args += ["--cookies", cookies]
    code, text = await run(*args, url, timeout=600)
    files = sorted(p for p in out.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT | IMAGE_EXT)
    if not files:
        raise RuntimeError(text.strip()[-500:] or f"gallery-dl kodi {code}")
    return files


async def instagram_embed(url: str, workdir: Path, cookies: str | None) -> list[Path]:
    """Login'siz zaxira: ochiq postning embed sahifasidan asl rasm/video havolalarini oladi."""
    m = re.search(r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/([\w-]+)", url)
    if not m:
        raise RuntimeError("embed: shortcode topilmadi")
    import httpx

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    out = workdir / "embed"
    out.mkdir()
    async with httpx.AsyncClient(follow_redirects=True, timeout=30, headers=headers) as client:
        r = await client.get(f"https://www.instagram.com/p/{m.group(1)}/embed/captioned/")
        html = r.text
        # JSON ichidagi havolalar qochirilgan (\/, \u0026) bo'ladi
        text = html
        for _ in range(3):  # JSON ichidagi JSON: ikki marta qochirilgan bo'lishi mumkin
            text = (text.replace("\\\\", "\\").replace("\\/", "/")
                    .replace("\\u0026", "&").replace('\\"', '"'))
        videos = re.findall(r'"video_url"\s*:\s*"(https://[^"]+)"', text)
        images = re.findall(r'"display_url"\s*:\s*"(https://[^"]+)"', text)
        if not images and not videos:
            img = re.search(r'class="EmbeddedMediaImage"[^>]*src="([^"]+)"', html)
            if img:
                images = [img.group(1).replace("&amp;", "&")]
        # Karuselda har element uchun display_url bor; video elementlarda video_url ni afzal ko'ramiz
        if videos and "edge_sidecar_to_children" not in text:
            urls = list(dict.fromkeys(videos))  # bitta video: display_url — faqat muqova
        else:
            urls = list(dict.fromkeys(videos + images))
        if not urls:
            raise RuntimeError(f"embed: media topilmadi (HTTP {r.status_code})")
        files = []
        for i, u in enumerate(urls[:20]):
            resp = await client.get(u)
            if resp.status_code != 200:
                continue
            ctype = resp.headers.get("content-type", "")
            ext = ".mp4" if "video" in ctype or ".mp4" in u else ".jpg"
            path = out / f"{i:02d}{ext}"
            path.write_bytes(resp.content)
            files.append(path)
    if not files:
        raise RuntimeError("embed: fayllarni yuklab bo'lmadi")
    return files


def friendly(err: str, url: str) -> str:
    e = err.lower()
    site = "Instagram" if "instagr" in url else "Pinterest"
    if any(k in e for k in ("login", "cookies", "401", "403", "rate-limit", "rate limit", "checkpoint")):
        return f"{site} kirishni talab qildi. DL_COOKIES (cookies.txt) qo'shish kerak."
    if "private" in e:
        return "Bu yopiq (private) post, yuklab bo'lmaydi."
    if "unavailable" in e or "404" in e or "not found" in e:
        return "Post topilmadi yoki o'chirilgan."
    return f"{site}dan yuklab bo'lmadi."


IG_POST_RE = re.compile(r"instagram\.com/(?:(?!share/)[\w.]+/)?(?:p|reel|reels|tv)/[\w-]+", re.I)


async def resolve(url: str) -> str:
    """pin.it va instagram.com/share/... kabi qisqa havolalarni asl manzilga ochadi."""
    is_share = re.search(r"instagram\.com/share/", url, re.I)
    if not is_share and not re.search(r"//(?:[\w-]+\.)?(?:pin\.it|instagr\.am)/", url, re.I):
        return url
    import httpx
    from urllib.parse import unquote

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=20,
                                     headers={"User-Agent": "Mozilla/5.0"}) as client:
            r = await client.get(url)
            hops = [str(h.url) for h in r.history] + [str(r.url)]
    except Exception as e:  # noqa: BLE001
        log.info("Qisqa havolani ochib bo'lmadi %s: %s", url, e)
        return url
    for hop in hops:
        # Instagram login sahifasiga yuborsa ham, asl post manzili ?next=... ichida bo'ladi
        m = IG_POST_RE.search(unquote(hop))
        if m:
            return "https://www." + m.group(0).replace("/reels/", "/reel/") + "/"
        m = re.search(r"[?&]next=/((?:p|reel|reels|tv)/[\w-]+)", unquote(hop))
        if m:
            return "https://www.instagram.com/" + m.group(1).replace("reels/", "reel/") + "/"
    final = hops[-1]
    m = re.search(r"(https://[^/]*pinterest\.[a-z.]+/pin/[\w-]+)", final)
    if m:
        return m.group(1) + "/"
    if is_share:
        log.info("Instagram share havolasi ochilmadi: %s -> %s", url, final)
    return final


async def fetch(url: str, workdir: Path) -> list[Media]:
    cookies = cookies_file(workdir)
    # Reels/video: yt-dlp birinchi (gallery-dl cookie'siz 401 qaytarib, vaqt yeydi).
    # Post/karusel va Pinterest: gallery-dl birinchi (rasmlarni ham oladi), bo'lmasa yt-dlp.
    video_url = re.search(r"instagram\.com/(?:[\w.]+/)?(?:reel|reels|tv)/", url, re.I)
    order = [ytdlp, gallery_dl] if video_url else [gallery_dl, ytdlp]
    if "instagr" in url:
        # gallery-dl login'siz 401 qaytarsa, embed sahifasidan olamiz (rasmli postlar uchun)
        order.insert(order.index(gallery_dl) + 1, instagram_embed)
    errors = []
    files: list[Path] = []
    for fn in order:
        t = time.monotonic()
        try:
            files = await fn(url, workdir, cookies)
            if files:
                log.info("%s: %d ta fayl, %.1f s", fn.__name__, len(files), time.monotonic() - t)
                break
        except DownloadError:
            raise
        except Exception as e:  # noqa: BLE001
            log.info("%s %s: %s", fn.__name__, url, str(e)[:300])
            errors.append(str(e))
    if not files:
        raise DownloadError(friendly(" ".join(errors), url))

    media = []
    t = time.monotonic()
    for f in files[:20]:
        if f.suffix.lower() in VIDEO_EXT:
            media.append(await to_h264(f))
        else:
            media.append(await to_photo(f))
    log.info("Tayyorlash (ffmpeg): %.1f s", time.monotonic() - t)
    return media


async def fetch_with_timeout(url: str, workdir: Path) -> list[Media]:
    try:
        return await asyncio.wait_for(fetch(url, workdir), TIMEOUT)
    except asyncio.TimeoutError:
        raise DownloadError(f"Yuklash {TIMEOUT / 60:.0f} daqiqadan oshdi, to'xtatildi.") from None


# ---------- Telegram'ga yuborish ----------

def _src(m: Media):
    return m.file_id or FSInputFile(m.path)


async def send(bot: Bot, chat_id: int, media: list[Media], reply_to: int | None) -> list:
    """Yuboradi va yuborilgan xabarlarni qaytaradi (file_id keshi uchun)."""
    sent: list = []
    group = [m for m in media if m.kind in ("photo", "video")]
    docs = [m for m in media if m.kind == "document"]
    if len(group) == 1:
        m = group[0]
        if m.kind == "video":
            sent += _as_list(await bot.send_video(
                chat_id, _src(m), width=m.width, height=m.height, duration=m.duration,
                supports_streaming=True, reply_to_message_id=reply_to,
            ))
        else:
            sent += _as_list(await bot.send_photo(chat_id, _src(m), reply_to_message_id=reply_to))
    else:
        for i in range(0, len(group), 10):  # albomda ko'pi bilan 10 ta
            items = []
            for m in group[i:i + 10]:
                if m.kind == "video":
                    items.append(InputMediaVideo(
                        media=_src(m), width=m.width, height=m.height,
                        duration=m.duration, supports_streaming=True,
                    ))
                else:
                    items.append(InputMediaPhoto(media=_src(m)))
            if len(items) == 1:
                one = group[i]
                sent += await send(bot, chat_id, [one], reply_to)
            else:
                sent += _as_list(await bot.send_media_group(chat_id, items, reply_to_message_id=reply_to if i == 0 else None))
    if len(docs) == 1:
        sent += _as_list(await bot.send_document(chat_id, _src(docs[0]), reply_to_message_id=reply_to))
    elif docs:
        for i in range(0, len(docs), 10):  # hujjatlar albomi (asl sifat)
            chunk = docs[i:i + 10]
            if len(chunk) == 1:
                sent += _as_list(await bot.send_document(chat_id, _src(chunk[0])))
            else:
                sent += _as_list(await bot.send_media_group(
                    chat_id, [InputMediaDocument(media=_src(m)) for m in chunk],
                    reply_to_message_id=reply_to if i == 0 else None,
                ))
    return sent


def _as_list(x) -> list:
    return x if isinstance(x, list) else [x]


# Bir xil havola qayta yuborilsa, Telegram'dagi tayyor fayldan darhol yuboramiz
_cache: dict[str, list[Media]] = {}
CACHE_MAX = 500


def _cached_media(sent: list) -> list[Media]:
    out = []
    for msg in sent:
        if msg.video:
            v = msg.video
            out.append(Media(None, "video", v.width, v.height, v.duration, v.file_id))
        elif msg.photo:
            out.append(Media(None, "photo", file_id=msg.photo[-1].file_id))
        elif msg.document:
            out.append(Media(None, "document", file_id=msg.document.file_id))
    return out


async def deliver(bot: Bot, chat_id: int, url: str, reply_to: int | None) -> None:
    """Havolani yuklab (yoki keshdan) yuboradi. Xatoda DownloadError chiqaradi."""
    t0 = time.monotonic()
    key = await resolve(url)
    if key in _cache:
        await send(bot, chat_id, _cache[key], reply_to)
        log.info("Yuklash %s: keshdan, %.1f s", key, time.monotonic() - t0)
        return
    workdir = Path(tempfile.mkdtemp(prefix="genty-dl-"))
    try:
        media = await fetch_with_timeout(key, workdir)
        t1 = time.monotonic()
        await bot.send_chat_action(chat_id, "upload_video" if any(m.kind == "video" for m in media) else "upload_document")
        sent = await send(bot, chat_id, media, reply_to)
        log.info("Yuklash %s: olish %.1f s, yuborish %.1f s", key, t1 - t0, time.monotonic() - t1)
        cached = _cached_media(sent)
        if len(cached) == len(media):
            if len(_cache) >= CACHE_MAX:
                _cache.pop(next(iter(_cache)))
            _cache[key] = cached
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def handle(message: Message, bot: Bot) -> None:
    urls = list(dict.fromkeys(find_urls(message_text(message))))[:3]
    status = await message.answer("⏳ Yuklanmoqda…")
    try:
        async with _sem:
            for url in urls:
                try:
                    await deliver(bot, message.chat.id, url, message.message_id)
                except DownloadError as e:
                    await message.reply(f"❌ {e}")
                except Exception:  # noqa: BLE001
                    log.exception("Yuklashda xato: %s", url)
                    await message.reply("❌ Yuklab bo'lmadi.")
    finally:
        try:
            await status.delete()
        except Exception:  # noqa: BLE001
            pass



# ---------- AI vositasi (foydalanuvchi havolani gap ichida yuborsa) ----------

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "download_media",
            "description": (
                "Instagram (reel/post/karusel) yoki Pinterest (pin.it ham) havolasidagi "
                "video yoki rasmlarni yuklab, foydalanuvchiga fayl qilib yuboradi. Bunday havolalar "
                "uchun open_page emas, shuni ishlat."
            ),
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Post yoki video havolasi"}},
                "required": ["url"],
            },
        },
    }
]

PROMPT = (
    "\n\nInstagram yoki Pinterest (pin.it) havolasi berilsa, open_page ishlatma: download_media "
    "bilan yuklab yubor. Vosita fayllarni o'zi alohida yuboradi, sen faqat bir qatorda "
    "\"Yuklab yuboryapman\" de."
)


async def run_tool(arguments: str) -> str:
    import json

    import channel  # joriy suhbat konteksti (bot, chat_id)

    try:
        url = json.loads(arguments or "{}").get("url", "")
    except ValueError:
        url = ""
    urls = find_urls(url)
    ctx = channel.current.get(None)
    if not urls or ctx is None:
        return json.dumps({"error": "Instagram yoki Pinterest havolasi kerak"})

    async def job() -> None:
        async with _sem:
            try:
                await deliver(ctx.bot, ctx.chat_id, urls[0], None)
            except DownloadError as e:
                await ctx.bot.send_message(ctx.chat_id, f"❌ {e}")
            except Exception:  # noqa: BLE001
                log.exception("Yuklashda xato: %s", urls[0])
                await ctx.bot.send_message(ctx.chat_id, "❌ Yuklab bo'lmadi.")

    task = asyncio.create_task(job())
    _jobs.add(task)
    task.add_done_callback(_jobs.discard)
    return json.dumps({"ok": True, "status": "Yuklanmoqda, fayl alohida yuboriladi"})


_jobs: set[asyncio.Task] = set()
