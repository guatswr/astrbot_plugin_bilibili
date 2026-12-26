import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from aiocqhttp.exceptions import ActionFailed
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image, Nodes, Video

from astrbot_plugin_bilibili import bili_client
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
            videos, audio = media.select_tracks(dash, quality)
            self.assertEqual((videos[0][1], audio), (str(expected), "sound"))
        dash["video"][2]["codecs"] = "hev1"
        self.assertEqual(media.select_tracks(dash, "720P"), ([(32, "32"), (16, "16")], "sound"))

    async def test_smart_send_reuses_audio_and_retries_until_exact_limit(self) -> None:
        self.config["video_max_size_mb"] = 1
        budget = 1024 * 1024
        sizes = iter([budget + 1, budget])

        async def mux(_, directory):
            path = directory / "video.mp4"
            with path.open("xb") as output:
                output.truncate(next(sizes))
            return path

        with patch.object(media.shutil, "which", return_value="ffmpeg"), patch.object(
            media, "download_track", side_effect=[900000, OverflowError, 0, 1]
        ) as download, patch.object(media, "mux_tracks", side_effect=mux):
            await self.service.send_with_card(
                self.event, self.client, "BVtest", self.info, MessageChain().message("card")
            )
        calls = download.await_args_list
        self.assertEqual([c.args[1] for c in calls], ["sound", "64", "32", "16"])
        self.assertEqual([c.args[3] for c in calls], [budget, 900000, 900000, 900000])
        self.assertEqual(self.event.send.await_count, 2)
        self.assertIsInstance(self.event.send.await_args.args[0].chain[0], Video)

    async def test_size_limit_with_and_without_smart_send(self) -> None:
        self.event.get_platform_name.return_value = "aiocqhttp"
        self.info["aid"] = 42
        self.client.get_hot_comments = AsyncMock(return_value=["top"])
        for enabled, attempts in ((False, 1), (True, 3)):
            self.config["video_smart_send"] = enabled
            self.event.send.reset_mock()
            with patch.object(media.shutil, "which", return_value="ffmpeg"), patch.object(
                media, "download_track", side_effect=[100] + [OverflowError] * 3
            ) as download:
                await self.service.send_with_card(
                    self.event, self.client, "BVtest", self.info, MessageChain().message("card")
                )
            self.assertEqual(download.await_count, 1 + attempts)
            self.event.send.assert_awaited_once()
            nodes = self.event.send.await_args.args[0].chain[0].nodes
            self.assertEqual([n.content[0].text for n in nodes], ["card", "top"])

    async def test_skip_before_request(self) -> None:
        for enabled, group, duration in (
            (False, "group", 10), (True, "", 10), (True, "group", 31), (True, "group", 0)
        ):
            self.config["enable_video_download"] = enabled
            self.event.get_group_id.return_value = group
            self.info["duration"] = duration
            await self.service.send_with_card(
                self.event, self.client, "BVtest", self.info, MessageChain().message("card")
            )
        self.client.get_video_streams.assert_not_awaited()
        self.assertEqual(self.event.send.await_count, 4)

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

    async def test_forward_miniapp_and_link_use_one_message(self) -> None:
        plugin = Main.__new__(Main)
        plugin.video_download = self.service
        plugin.bili_client = self.client
        plugin.logo_service = SimpleNamespace(get_active_path=lambda: LOGO_PATH)
        plugin.renderer = SimpleNamespace(render_dynamic=AsyncMock(return_value=LOGO_PATH))
        self.event.get_platform_name.return_value = "aiocqhttp"
        self.event.get_self_id.return_value = "100"
        extras = {}
        self.event.get_extra.side_effect = extras.get
        self.event.set_extra.side_effect = extras.__setitem__
        self.info.update(aid=42, title="限时优惠，到手价", desc="点击链接购买",
                         owner={"name": "UP"}, pic="cover",
                         stat={"view": 1, "like": 1, "coin": 1})
        self.client.get_video_info = AsyncMock(
            return_value={"info": self.info, "online": {"total": 1}}
        )
        self.client.get_hot_comments = AsyncMock(return_value=["first", "second"])
        messages = []

        async def download(client, bvid, info, directory, trace):
            path = directory / "video.mp4"
            path.write_bytes(b"video")
            return Video.fromFileSystem(str(path))

        async def send(chain):
            messages.extend((await chain.chain[0].to_dict())["messages"])

        self.event.send.side_effect = send
        with patch.object(self.service, "_download", side_effect=download):
            await plugin._send_miniapp_info_and_card(
                self.event, "Video", "https://www.bilibili.com/video/BVtest"
            )
            await plugin._send_video_card(self.event, "BVtest")
        self.event.send.assert_awaited_once()
        self.client.get_hot_comments.assert_awaited_once_with(42, 3)
        parts = [m["data"]["content"] for m in messages]
        self.assertEqual([p[0]["type"] for p in parts], ["image", "video"] + ["text"] * 4)
        self.assertIn("BVtest", parts[0][1]["data"]["text"])
        summary, first, second, detail = [p[0]["data"]["text"] for p in parts[2:]]
        card = plugin.renderer.render_dynamic.await_args.args[0]
        self.assertEqual(summary, "观察中｜" + card.recommendation["comment"])
        self.assertGreater(card.recommendation["marketing_probability"], 0.65)
        self.assertIn("营销号风格", card.text)
        self.assertIn("引导下单", detail)
        self.assertEqual((first, second), ("first", "second"))
        self.assertIn("亚托莉推荐力", detail)
        self.assertIn(card.recommendation["score_text"], detail)

    async def test_over_limit_still_forwards_card_on_comment_failure(self) -> None:
        self.event.get_platform_name.return_value = "aiocqhttp"
        self.client.get_hot_comments = AsyncMock(side_effect=TimeoutError)
        self.info.update(duration=31, aid=42)
        await self.service.send_with_card(
            self.event, self.client, "BVtest", self.info, MessageChain().message("card")
        )
        self.client.get_video_streams.assert_not_awaited()
        forward = self.event.send.await_args.args[0].chain[0]
        self.assertIsInstance(forward, Nodes)
        self.assertEqual(len(forward.nodes), 1)

    async def test_hot_comments_rank_and_deduplicate(self) -> None:
        top = {"rpid": 1, "content": {"message": "top"}, "like": 100}
        other = {"rpid": 2, "content": {"message": "other"}, "like": 1}
        data = {"hots": [top], "replies": [other, top]}
        client = bili_client.BiliClient.__new__(bili_client.BiliClient)
        client.credential = None
        with patch.object(client, "_apply_proxy"), patch.object(
            bili_client.comment, "get_comments", return_value=data
        ):
            lines = await client.get_hot_comments(42, 3)
        self.assertEqual([line.splitlines()[-1] for line in lines], ["top", "other"])

    async def test_forward_rejection_sends_card_and_comments_separately(self) -> None:
        self.event.get_platform_name.return_value = "aiocqhttp"
        self.event.send.side_effect = [ActionFailed({"retcode": 100}), None, None]
        self.client.get_hot_comments = AsyncMock(return_value=["top"])
        self.info.update(duration=31, aid=42)
        card = MessageChain().message("card")
        await self.service.send_with_card(self.event, self.client, "BVtest", self.info, card)
        calls = self.event.send.await_args_list
        self.assertIsInstance(calls[0].args[0].chain[0], Nodes)
        self.assertIs(calls[1].args[0], card)
        self.assertIn("top", calls[2].args[0].chain[0].text)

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
