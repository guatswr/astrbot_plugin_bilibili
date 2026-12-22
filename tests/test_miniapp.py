from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from astrbot_plugin_bilibili.main import Main
from astrbot_plugin_bilibili.services.video_download import VideoDownloadService


class MiniappTests(IsolatedAsyncioTestCase):
    async def test_short_link_sends_details_and_video_card(self) -> None:
        plugin = Main.__new__(Main)
        plugin.video_download = VideoDownloadService({})
        url = "https://www.bilibili.com/video/BV1Test"
        plugin.bili_client = SimpleNamespace(b23_to_bv=AsyncMock(return_value=url))
        plugin._send_video_card = AsyncMock()
        event = SimpleNamespace(send=AsyncMock())

        await plugin._send_miniapp_info_and_card(event, "Video", "https://b23.tv/abc")

        event.send.assert_awaited_once()
        plugin._send_video_card.assert_awaited_once_with(event, "BV1Test")
