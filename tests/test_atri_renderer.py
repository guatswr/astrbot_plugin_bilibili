from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from astrbot_plugin_bilibili.core.constant import LOGO_PATH
from astrbot_plugin_bilibili.core.models import RenderPayload
from astrbot_plugin_bilibili.core.utils import image_to_base64
from astrbot_plugin_bilibili.services.renderer import Renderer


class AtriRendererTests(IsolatedAsyncioTestCase):
    async def test_live_query_uses_session_bot_before_page_logo(self) -> None:
        platform = Mock()
        platform.meta.return_value = SimpleNamespace(name="aiocqhttp")
        platform.bot.call_action = AsyncMock(return_value={"user_id": 123})
        star = Mock()
        star.context.get_platform_inst.return_value = platform
        star.html_render = AsyncMock(return_value=None)
        renderer = Renderer(star, True, "atri")
        await renderer.render_dynamic(
            RenderPayload(), umo="qq:GroupMessage:100", attempts=1
        )
        star.context.get_platform_inst.assert_called_once_with("qq")
        data = star.html_render.await_args.kwargs["data"]
        self.assertIn("nk=123&", data["bot_avatar"])
        star.logo_service.get_active_path.assert_not_called()

        star.context.get_platform_inst.return_value = None
        star.logo_service.get_active_path.return_value = LOGO_PATH
        await renderer.render_dynamic(
            RenderPayload(), platform_id="other", attempts=1
        )
        data = star.html_render.await_args.kwargs["data"]
        self.assertEqual(data["bot_avatar"], image_to_base64(LOGO_PATH))
        star.logo_service.get_active_path.assert_called_once_with()
