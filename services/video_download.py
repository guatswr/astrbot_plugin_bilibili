import asyncio
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import Video

from ..bili_client import BiliClient


QUALITY_IDS = {"360P": 16, "480P": 32, "720P": 64, "1080P": 80}


def select_tracks(dash: dict[str, Any], quality: str) -> tuple[str, str]:
    """Choose AVC and AAC tracks compatible with typical chat clients."""
    maximum = QUALITY_IDS[quality]
    videos = [
        track for track in dash["video"]
        if track["id"] in QUALITY_IDS.values() and track["id"] <= maximum
        and track.get("codecs", "").startswith("avc")
    ]
    audios = [
        track for track in dash["audio"]
        if track.get("codecs", "").startswith("mp4a")
    ]
    video = max(videos, key=lambda t: (t["id"], t.get("bandwidth", 0)))
    audio = max(audios, key=lambda t: t.get("bandwidth", 0))
    return (video.get("baseUrl") or video["base_url"],
            audio.get("baseUrl") or audio["base_url"])


async def download_track(
    session: aiohttp.ClientSession, url: str, path: Path, budget: int, proxy: str
) -> int:
    """Enforce the remaining byte budget even without Content-Length."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not (parts.hostname or "").endswith(
        (".bilivideo.com", ".bilivideo.cn", ".bilibili.com")
    ):
        raise ValueError("Unexpected media URL")
    async with session.get(url, proxy=proxy or None, allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError("Media request failed")
        if (response.content_length or 0) > budget:
            raise OverflowError
        with path.open("wb") as output:
            async for chunk in response.content.iter_chunked(256 * 1024):
                budget -= len(chunk)
                if budget < 0:
                    raise OverflowError
                output.write(chunk)
    return budget


async def mux_tracks(ffmpeg: str, directory: Path) -> Path:
    output = directory / "video.mp4"
    process = await asyncio.create_subprocess_exec(
        ffmpeg, "-nostdin", "-v", "error",
        "-protocol_whitelist", "file", "-f", "mov", "-i", str(directory / "video.m4s"),
        "-protocol_whitelist", "file", "-f", "mov", "-i", str(directory / "audio.m4s"),
        "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
        "-movflags", "+faststart", str(output),
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if await asyncio.wait_for(process.wait(), timeout=60):
            raise RuntimeError("FFmpeg failed")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return output


class VideoDownloadService:
    def __init__(self, config: AstrBotConfig) -> None:
        self.config = config
        self.slots = asyncio.Semaphore(2)

    async def send_if_allowed(
        self, event: AstrMessageEvent, client: BiliClient, bvid: str, info: dict[str, Any]
    ) -> None:
        if not self.config.get("enable_video_download", False) or not event.get_group_id():
            return
        try:
            duration = int(info["duration"])
            limit = int(self.config.get("video_max_duration", 600))
            budget = int(self.config.get("video_max_size_mb", 100)) * 1024 * 1024
            if not 0 < duration <= limit or budget <= 0:
                logger.info("视频时长超限或限制无效，仅发送卡片")
                return
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                logger.warning("找不到 FFmpeg，仅发送视频卡片")
                return
            async with self.slots:
                streams = await asyncio.wait_for(
                    client.get_video_streams(bvid, int(info["cid"])), timeout=30
                )
                if streams.get("timelength", 0) > limit * 1000:
                    return
                quality = self.config.get("video_quality", "720P")
                video, audio = select_tracks(streams["dash"], quality)
                headers = {
                    "Referer": f"https://www.bilibili.com/video/{bvid}",
                    "User-Agent": "Mozilla/5.0",
                }
                with TemporaryDirectory(prefix="astrbot-bili-") as temp:
                    directory = Path(temp)
                    async with aiohttp.ClientSession(
                        headers=headers, timeout=aiohttp.ClientTimeout(total=180, sock_read=30)
                    ) as session:
                        remaining = await download_track(
                            session, video, directory / "video.m4s", budget, client.proxy
                        )
                        await download_track(
                            session, audio, directory / "audio.m4s", remaining, client.proxy
                        )
                    output = await mux_tracks(ffmpeg, directory)
                    if not 0 < output.stat().st_size <= budget:
                        raise OverflowError
                    await event.send(MessageChain(chain=[Video.fromFileSystem(str(output))]))
        except OverflowError:
            logger.info("视频大小超限，仅发送卡片")
        except Exception as exc:
            # CDN URLs can contain signed parameters. Avoid logging their contents.
            logger.warning(f"视频下载或发送失败，保留卡片 ({type(exc).__name__})")
