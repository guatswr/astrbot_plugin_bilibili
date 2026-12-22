import asyncio
import shutil
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, AsyncIterator
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import Video

from ..bili_client import BiliClient
from .video_delivery import deliver_qq


QUALITY_IDS = {"360P": 16, "480P": 32, "720P": 64, "1080P": 80}


def select_tracks(dash: dict[str, Any], quality: str) -> tuple[list[tuple[int, str]], str]:
    """Return one AVC URL per available quality, highest first, and shared AAC."""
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
    if not videos:
        raise ValueError("No compatible video track")
    by_quality = {}
    for track in sorted(videos, key=lambda t: t.get("bandwidth", 0)):
        by_quality[track["id"]] = track.get("baseUrl") or track["base_url"]
    audio = max(audios, key=lambda t: t.get("bandwidth", 0))
    urls = [(q, by_quality[q]) for q in sorted(by_quality, reverse=True)]
    return urls, audio.get("baseUrl") or audio["base_url"]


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

    def should_forward(self, event: AstrMessageEvent) -> bool:
        return bool(
            self.config.get("enable_video_download", False)
            and self.config.get("enable_video_forward", True)
            and event.get_group_id()
            and event.get_platform_name() == "aiocqhttp"
        )

    async def _comments(self, client: BiliClient, info: dict[str, Any]) -> list[str]:
        try:
            limit = min(10, int(self.config.get("video_hot_comment_count", 3)))
            if limit > 0:
                return await asyncio.wait_for(
                    client.get_hot_comments(int(info["aid"]), limit), timeout=8
                )
        except Exception as exc:
            logger.warning(f"获取热门评论失败 ({type(exc).__name__})")
        return []

    async def send_with_card(
        self, event: AstrMessageEvent, client: BiliClient, bvid: str,
        info: dict[str, Any], card: MessageChain,
    ) -> None:
        forward = self.should_forward(event)
        if not forward:
            await event.send(card)
        if not self.config.get("enable_video_download", False) or not event.get_group_id():
            return

        trace = uuid4().hex[:10]
        async with self.slots, self._temporary_video(client, bvid, info, trace) as video:
            if event.get_platform_name() == "aiocqhttp":
                comments = await self._comments(client, info) if forward else []
                await deliver_qq(event, self.config, card, video, comments, forward, trace)
            elif video:
                try:
                    await event.send(MessageChain(chain=[video]))
                except Exception as exc:
                    logger.warning(f"[{trace}] 发送视频失败 ({type(exc).__name__})")
        logger.debug(f"[{trace}] 视频临时目录已清理")

    @asynccontextmanager
    async def _temporary_video(
        self, client: BiliClient, bvid: str, info: dict[str, Any], trace: str,
    ) -> AsyncIterator[Video | None]:
        with ExitStack() as stack:
            video = None
            try:
                directory = stack.enter_context(TemporaryDirectory(prefix="astrbot-bili-"))
                video = await self._download(client, bvid, info, Path(directory), trace)
            except OverflowError:
                logger.info("视频大小超限，跳过视频")
            except Exception as exc:
                # Avoid logging signed CDN URLs.
                logger.warning(f"下载视频失败 ({type(exc).__name__})")
            yield video

    async def _download(
        self, client: BiliClient, bvid: str, info: dict[str, Any], directory: Path, trace: str,
    ) -> Video | None:
        duration = int(info["duration"])
        limit = int(self.config.get("video_max_duration", 600))
        budget = int(self.config.get("video_max_size_mb", 100)) * 1024 * 1024
        if not 0 < duration <= limit or budget <= 0:
            logger.info("视频时长超限或限制无效，跳过视频")
            return
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            logger.warning("找不到 FFmpeg，跳过视频")
            return
        streams = await asyncio.wait_for(
            client.get_video_streams(bvid, int(info["cid"])), timeout=30
        )
        if streams.get("timelength", 0) > limit * 1000:
            return
        quality = self.config.get("video_quality", "720P")
        videos, audio = select_tracks(streams["dash"], quality)
        if not self.config.get("video_smart_send", True):
            videos = videos[:1]
        headers = {
            "Referer": f"https://www.bilibili.com/video/{bvid}",
            "User-Agent": "Mozilla/5.0",
        }
        async with aiohttp.ClientSession(
            headers=headers, timeout=aiohttp.ClientTimeout(total=180, sock_read=30)
        ) as session:
            remaining = await download_track(
                session, audio, directory / "audio.m4s", budget, client.proxy
            )
            if remaining <= 0:
                raise OverflowError
            for quality_id, video in videos:
                label = next(k for k, v in QUALITY_IDS.items() if v == quality_id)
                logger.info(f"[{trace}] 尝试下载 {label}")
                try:
                    await download_track(
                        session, video, directory / "video.m4s", remaining, client.proxy
                    )
                except OverflowError:
                    continue
                output = await mux_tracks(ffmpeg, directory)
                size = output.stat().st_size
                if size == 0:
                    raise RuntimeError("Empty MP4")
                if size <= budget:
                    logger.info(f"[{trace}] MP4 合并成功 {label} bytes={size}")
                    return Video.fromFileSystem(str(output))
                # FFmpeg must not encounter an existing output on the next attempt.
                output.unlink()
        raise OverflowError
