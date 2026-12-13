"""Havoladan video va rasmlarni yuklab berish: YouTube, Instagram, Pinterest.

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
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile, InputMediaPhoto, InputMediaVideo, Message

log = logging.getLogger("genty.downloader")

ENABLED = os.getenv("DOWNLOADER", "true").lower() not in ("0", "false", "no", "off")
MAX_MB = float(os.getenv("DL_MAX_MB", "49"))  # Bot API orqali yuborish limiti 50 MB
MAX_MINUTES = float(os.getenv("DL_MAX_MINUTES", "30"))  # bundan uzun videolar yuklanmaydi
PARALLEL = int(os.getenv("DL_PARALLEL", "2"))
# Netscape cookies.txt mazmuni (oddiy matn yoki base64). Instagram/YouTube blok qilsa kerak bo'ladi.
COOKIES = os.getenv("DL_COOKIES", "")

MAX_BYTES = int(MAX_MB * 1024 * 1024)
PHOTO_MAX_BYTES = 10 * 1024 * 1024  # sendPhoto limiti
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".flv", ".3gp", ".ts"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".gif", ".bmp"}

URL_RE = re.compile(
    r"https?://(?:[\w-]+\.)*(?:"
    r"youtube\.com/(?:watch\?|shorts/|live/|embed/)|youtu\.be/|"
    r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/|"
    r"pinterest\.[a-z.]+/pin/|pin\.it/"
    r")[^\s<>\"']+",
    re.I,
)
KEYWORDS = re.compile(r"\b(yukla|yuklab|download|скача|скачай|сохрани)", re.I)

_sem = asyncio.Semaphore(PARALLEL)


class DownloadError(Exception):
    """Foydalanuvchiga ko'rsatiladigan xato matni."""


@dataclass
class Media:
    path: Path
    kind: str  # "video" | "photo" | "document"
    width: int | None = None
    height: int | None = None
    duration: int | None = None


def find_urls(text: str) -> list[str]:
    return [m.group(0).rstrip(").,!?") for m in URL_RE.finditer(text or "")]


def wants_download(message: Message) -> bool:
    """Xabar faqat qo'llab-quvvatlanadigan havola(lar)dan iborat bo'lsa yoki 'yuklab ber' desa."""
    if not ENABLED:
        return False
    text = message.text or ""
    urls = find_urls(text)
    if not urls:
        return False
    rest = URL_RE.sub("", text)
    return not re.sub(r"[\W_]+", "", rest) or bool(KEYWORDS.search(rest))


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


def deno_bin() -> str | None:
    """YouTube uchun yt-dlp JS runtime talab qiladi (deno pip paketi)."""
    path = shutil.which("deno")
    if path:
        return path
    try:
        import deno

        return deno.find_deno_bin()
    except Exception:  # noqa: BLE001
        return None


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
    path.write_text(raw if raw.endswith("\n") else raw + "\n")
    return str(path)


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
    kind = "photo" if path.stat().st_size <= PHOTO_MAX_BYTES else "document"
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
        "noprogress": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    if cookies:
        opts["cookiefile"] = cookies
    deno = deno_bin()
    if deno:
        opts["js_runtimes"] = {"deno": {"path": deno}}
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
            "-o", "videos=true", "--range", "1-20", "--http-timeout", "30"]
    if cookies:
        args += ["--cookies", cookies]
    code, text = await run(*args, url, timeout=600)
    files = sorted(p for p in out.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT | IMAGE_EXT)
    if not files:
        raise RuntimeError(text.strip()[-500:] or f"gallery-dl kodi {code}")
    return files


def friendly(err: str, url: str) -> str:
    e = err.lower()
    site = "Instagram" if "instagram" in url else "YouTube" if "youtu" in url else "Pinterest"
    if "sign in to confirm" in e or "not a bot" in e:
        return "YouTube serverni bot deb blokladi. DL_COOKIES (cookies.txt) qo'shish kerak."
    if any(k in e for k in ("login", "cookies", "401", "403", "rate-limit", "rate limit", "checkpoint")):
        return f"{site} kirishni talab qildi. DL_COOKIES (cookies.txt) qo'shish kerak."
    if "private" in e:
        return "Bu yopiq (private) post, yuklab bo'lmaydi."
    if "unavailable" in e or "404" in e or "not found" in e:
        return "Post topilmadi yoki o'chirilgan."
    return f"{site}dan yuklab bo'lmadi."


async def fetch(url: str, workdir: Path) -> list[Media]:
    cookies = cookies_file(workdir)
    is_yt = "youtu" in url
    is_reel = bool(re.search(r"instagram\.com/(?:[\w.]+/)?(?:reels?|tv)/", url))
    # YouTube va Reels — avval yt-dlp; post/karusel va Pinterest — avval gallery-dl (rasmlarni ham oladi)
    order = [ytdlp] if is_yt else [ytdlp, gallery_dl] if is_reel else [gallery_dl, ytdlp]
    errors = []
    files: list[Path] = []
    for fn in order:
        try:
            files = await fn(url, workdir, cookies)
            if files:
                break
        except DownloadError:
            raise
        except Exception as e:  # noqa: BLE001
            log.info("%s %s: %s", fn.__name__, url, str(e)[:300])
            errors.append(str(e))
    if not files:
        raise DownloadError(friendly(" ".join(errors), url))

    media = []
    for f in files[:20]:
        if f.suffix.lower() in VIDEO_EXT:
            media.append(await to_h264(f))
        else:
            media.append(await to_photo(f))
    return media


# ---------- Telegram'ga yuborish ----------

async def send(bot: Bot, chat_id: int, media: list[Media], reply_to: int | None) -> None:
    group = [m for m in media if m.kind in ("photo", "video")]
    docs = [m for m in media if m.kind == "document"]
    if len(group) == 1:
        m = group[0]
        if m.kind == "video":
            await bot.send_video(
                chat_id, FSInputFile(m.path), width=m.width, height=m.height, duration=m.duration,
                supports_streaming=True, reply_to_message_id=reply_to,
            )
        else:
            await bot.send_photo(chat_id, FSInputFile(m.path), reply_to_message_id=reply_to)
    else:
        for i in range(0, len(group), 10):  # albomda ko'pi bilan 10 ta
            items = []
            for m in group[i:i + 10]:
                if m.kind == "video":
                    items.append(InputMediaVideo(
                        media=FSInputFile(m.path), width=m.width, height=m.height,
                        duration=m.duration, supports_streaming=True,
                    ))
                else:
                    items.append(InputMediaPhoto(media=FSInputFile(m.path)))
            if len(items) == 1:
                one = group[i]
                await send(bot, chat_id, [one], reply_to)
            else:
                await bot.send_media_group(chat_id, items, reply_to_message_id=reply_to if i == 0 else None)
    for m in docs:
        await bot.send_document(chat_id, FSInputFile(m.path), reply_to_message_id=reply_to)


async def handle(message: Message, bot: Bot) -> None:
    urls = list(dict.fromkeys(find_urls(message.text or "")))[:3]
    status = await message.answer("⏳ Yuklanmoqda…")
    try:
        async with _sem:
            for url in urls:
                workdir = Path(tempfile.mkdtemp(prefix="genty-dl-"))
                try:
                    media = await fetch(url, workdir)
                    await bot.send_chat_action(message.chat.id, "upload_video")
                    await send(bot, message.chat.id, media, message.message_id)
                except DownloadError as e:
                    await message.reply(f"❌ {e}")
                except Exception:  # noqa: BLE001
                    log.exception("Yuklashda xato: %s", url)
                    await message.reply("❌ Yuklab bo'lmadi.")
                finally:
                    shutil.rmtree(workdir, ignore_errors=True)
    finally:
        try:
            await status.delete()
        except Exception:  # noqa: BLE001
            pass

