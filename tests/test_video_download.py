import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from astrbot.api.message_components import Image, Video

from astrbot_plugin_bilibili.core.constant import LOGO_PATH
from astrbot_plugin_bilibili.main import Main
from astrbot_plugin_bilibili.services import video_download as media


def tracks() -> dict:
    return {
        "video": [
            {"id": q, "codecs": "avc1", "baseUrl": str(q)}
            for q in (16, 32, 64, 80)
        ],
        "audio": [{"codecs": "mp4a", "base_url": "sound"}],
    }


class VideoTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.config = {"enable_video_download": True, "video_max_duration": 30}
        self.service = media.VideoDownloadService(self.config)
        self.event = Mock()
        self.event.send = AsyncMock()
        self.event.get_group_id.return_value = "group"
        self.client = SimpleNamespace(
            get_video_streams=AsyncMock(return_value={"dash": tracks()}), proxy=""
        )
        self.info = {"duration": 30, "cid": 1}

    def test_quality_ceiling(self) -> None:
        dash = tracks()
        for quality, expected in zip(("360P", "480P", "720P", "1080P"), (16, 32, 64, 80)):
            self.assertEqual(media.select_tracks(dash, quality), (str(expected), "sound"))
        dash["video"][2]["codecs"] = "hev1"
        self.assertEqual(media.select_tracks(dash, "720P"), ("32", "sound"))

    async def test_skip_before_request(self) -> None:
        for enabled, group, duration in (
            (False, "group", 10), (True, "", 10), (True, "group", 31), (True, "group", 0)
        ):
            self.config["enable_video_download"] = enabled
            self.event.get_group_id.return_value = group
            self.info["duration"] = duration
            await self.service.send_if_allowed(self.event, self.client, "BVtest", self.info)
        self.client.get_video_streams.assert_not_awaited()
        self.event.send.assert_not_awaited()

    async def test_card_first_and_cleanup_at_duration_limit(self) -> None:
        plugin = Main.__new__(Main)
        plugin.video_download = self.service
        plugin.bili_client = self.client
        plugin.logo_service = SimpleNamespace(get_active_path=lambda: LOGO_PATH)
        plugin.renderer = SimpleNamespace(render_dynamic=AsyncMock(return_value=LOGO_PATH))
        self.info.update(title="Video", owner={"name": "UP"}, pic="cover",
                         stat={"view": 1, "like": 1, "coin": 1})
        self.client.get_video_info = AsyncMock(
            return_value={"info": self.info, "online": {"total": 1}}
        )
        seen = []

        async def send(chain):
            component = chain.chain[0]
            seen.append(component)
            if isinstance(component, Video):
                seen.append(Path(component.path).is_file())
                raise RuntimeError("simulated adapter failure")

        async def mux(_, directory):
            path = directory / "video.mp4"
            path.write_bytes(b"test")
            return path

        self.event.send.side_effect = send
        with patch.object(media.shutil, "which", return_value="ffmpeg"), patch.object(
            media, "download_track", return_value=123
        ) as download, patch.object(media, "mux_tracks", side_effect=mux):
            await plugin._send_video_card(self.event, "BVtest")
        self.assertIsInstance(seen[0], Image)
        self.assertIsInstance(seen[1], Video)
        self.assertTrue(seen[2])
        self.assertFalse(Path(seen[1].path).parent.exists())
        self.assertEqual(download.await_args.args[3], 123)

    async def test_stream_byte_limit_without_content_length(self) -> None:
        async def chunks(_):
            yield b"abc"
            yield b"de"

        session = MagicMock()
        response = session.get.return_value.__aenter__.return_value
        response.status = 200
        response.content_length = None
        response.content.iter_chunked = chunks
        with TemporaryDirectory() as temp:
            path = Path(temp) / "track"
            with self.assertRaises(OverflowError):
                await media.download_track(session, "https://test.bilivideo.com/a", path, 4, "")
            self.assertEqual(path.read_bytes(), b"abc")

    @skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    async def test_real_mux(self) -> None:
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:d=1",
                "-f", "lavfi", "-i", "sine=d=1", "-map", "0:v", "-c:v", "mpeg4",
                "-f", "mp4", str(directory / "video.m4s"), "-map", "1:a", "-c:a",
                "aac", "-f", "mp4", str(directory / "audio.m4s"),
            ], check=True, timeout=15)
            output = await media.mux_tracks("ffmpeg", directory)
            streams = subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                "-of", "csv=p=0", str(output),
            ], text=True, timeout=15)
            self.assertEqual(set(streams.split()), {"video", "audio"})
