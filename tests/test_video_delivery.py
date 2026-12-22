from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from aiocqhttp.exceptions import ActionFailed
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Nodes, Video
from astrbot.core.file_token_service import FileTokenService

from astrbot_plugin_bilibili.services import video_delivery as delivery


class DeliveryTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "video.mp4"
        self.path.write_bytes(b"test")
        self.video = Video.fromFileSystem(str(self.path))
        self.event = Mock()
        self.event.send = AsyncMock()
        self.config = {}
        self.base = {"callback_api_base": "http://astrbot:6185/"}
        self.tokens = FileTokenService()
        self.service = patch.multiple(
            delivery, astrbot_config=self.base, file_token_service=self.tokens
        )
        self.service.start()
        self.addCleanup(self.service.stop)

    async def deliver(self, forward: bool = True) -> None:
        await delivery.deliver_qq(
            self.event, self.config, MessageChain().message("card"),
            self.video, ["comment"], forward, "test",
        )

    async def test_callback_registered_and_readable_in_forward(self) -> None:
        await self.deliver()
        nodes = self.event.send.await_args.args[0].chain[0]
        payload = (await nodes.to_dict())["messages"]
        source = payload[1]["data"]["content"][0]["data"]["file"]
        self.assertTrue(source.startswith("http://astrbot:6185/api/file/"))
        path = await self.tokens.handle_file(source.rsplit("/", 1)[1])
        self.assertEqual(Path(path).read_bytes(), b"test")

    async def test_explicit_routes_bypass_global_callback(self) -> None:
        for mode, expected in (("base64", "base64://dGVzdA=="), ("local", self.path.as_uri())):
            self.config["video_transport"] = mode
            await self.deliver(False)
            segment = self.event.send.await_args.args[0].chain[0]
            self.assertEqual((await segment.to_dict())["data"]["file"], expected)

    async def test_media_failure_then_base64_then_card_only(self) -> None:
        error = ActionFailed({"retcode": 1200, "wording": "ENOENT"})
        self.event.send.side_effect = [error, error, None]
        await self.deliver()
        attempts = [c.args[0].chain[0] for c in self.event.send.await_args_list]
        self.assertEqual([len(n.nodes) for n in attempts], [3, 3, 2])
        payload = (await attempts[1].to_dict())["messages"]
        self.assertEqual(payload[1]["data"]["content"][0]["data"]["file"], "base64://dGVzdA==")
        self.assertEqual([n.content[0].text for n in attempts[2].nodes], ["card", "comment"])

    async def test_large_local_enoent_never_resends_same_file(self) -> None:
        self.base.clear()
        self.config["video_base64_max_mb"] = 0
        self.event.send.side_effect = [ActionFailed({"retcode": 1, "message": "ENOENT"}), None]
        await self.deliver()
        first, last = self.event.send.await_args_list
        self.assertEqual(first.args[0].chain[0].nodes[1].content[0].file, self.path.as_uri())
        self.assertIsInstance(last.args[0].chain[0], Nodes)
        self.assertEqual(len(last.args[0].chain[0].nodes), 2)

    async def test_missing_callback_and_base64_limit(self) -> None:
        self.base.clear()
        self.assertEqual(delivery._routes({}, 10, ""), ["base64", "local"])
        self.assertEqual(delivery._routes({}, 9 * 1024**2, ""), ["local"])
        self.config["video_transport"] = "callback"
        await self.deliver()
        self.assertEqual(len(self.event.send.await_args.args[0].chain[0].nodes), 2)

    async def test_unknown_result_never_retries(self) -> None:
        for error in (TimeoutError(), ConnectionError(), ActionFailed({"message": "timeout"})):
            self.event.send.reset_mock()
            self.event.send.side_effect = error
            await self.deliver()
            self.event.send.assert_awaited_once()
