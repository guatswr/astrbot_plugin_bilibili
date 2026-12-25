import asyncio
import base64
from pathlib import Path
from urllib.parse import urlsplit

from aiocqhttp.exceptions import ActionFailed
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import Node, Nodes, Plain, Video
from astrbot.core import astrbot_config, file_token_service


class _OneBotVideo(Video):
    """Keep explicit file, callback and Base64 sources intact in both serializers."""

    def toDict(self) -> dict:
        return {"type": "video", "data": {"file": self.file}}

    async def to_dict(self) -> dict:
        return self.toDict()


def _encode(path: Path) -> str:
    return "base64://" + base64.b64encode(path.read_bytes()).decode("ascii")


def _callback_base() -> str:
    base = str(astrbot_config.get("callback_api_base") or "").strip().rstrip("/")
    try:
        parsed = urlsplit(base)
        if (parsed.scheme in ("http", "https") and parsed.hostname
                and not parsed.username and not parsed.query and not parsed.fragment):
            return base
    except ValueError:
        pass
    return ""


def _routes(config: AstrBotConfig, size: int, base: str) -> list[str]:
    mode = config.get("video_transport", "auto")
    limit = max(0, min(32, int(config.get("video_base64_max_mb", 8))))
    inline = size <= limit * 1024 * 1024
    if mode == "auto":
        if base:
            return ["callback", "base64"] if inline else ["callback"]
        return ["base64", "local"] if inline else ["local"]
    if (mode == "callback" and not base) or (mode == "base64" and not inline):
        return []
    return [mode] if mode in ("local", "callback", "base64") else []


async def _source(route: str, base: str, path: Path) -> _OneBotVideo:
    if route == "callback":
        token = await file_token_service.register_file(str(path))
        return _OneBotVideo(file=f"{base}/api/file/{token}")
    if route == "base64":
        return _OneBotVideo(file=await asyncio.to_thread(_encode, path))
    return _OneBotVideo(file=path.as_uri())


async def _send(event: AstrMessageEvent, chain: MessageChain, trace: str) -> str:
    """Only an explicit rejection permits another send."""
    action = "send_group_forward_msg" if isinstance(chain.chain[0], Nodes) else "send_group_msg"
    try:
        await event.send(chain)
        return "sent"
    except ActionFailed as exc:
        result = exc.result
        code = result.get("retcode")
        detail = " ".join(str(result.get(k, "")) for k in ("message", "wording", "msg")).lower()
        if any(s in detail for s in ("timeout", "timed out", "超时")):
            status = "unknown"
        elif any(s in detail for s in (
            "enoent", "no such file", "file not found", "文件不存在",
            "下载失败", "failed to download", "econnrefused", "base64",
            "视频文件", "无法读取文件", "视频上传失败",
        )):
            status = "media"
        else:
            status = "rejected"
        logger.warning(f"[{trace}] {action} retcode={code if isinstance(code, int) else '-'} {status}")
        return status
    except Exception as exc:
        logger.warning(f"[{trace}] {action} 结果未知，停止重试 ({type(exc).__name__})")
        return "unknown"


async def deliver_qq(
    event: AstrMessageEvent, config: AstrBotConfig, card: MessageChain,
    video: Video | None, comments: list[str], forward: bool, trace: str,
    score_summary: str = "", score_detail: str = "",
) -> None:
    """The caller already sent the card in standalone mode."""
    author = str(event.get_self_id())
    card_node = Node(name="Bilibili", uin=author, content=card.chain)
    tail_nodes: list[Node] = []
    if score_summary:
        tail_nodes.append(Node(name="推荐力", uin=author, content=[Plain(score_summary)]))
    tail_nodes.extend(Node(name="热门评论", uin=author, content=[Plain(c)]) for c in comments)
    if score_detail:
        tail_nodes.append(Node(name="推荐算法明细", uin=author, content=[Plain(score_detail)]))
    if video:
        path = Path(video.path)
        base = _callback_base()
        routes = _routes(config, path.stat().st_size, base)
        if not routes:
            logger.warning(f"[{trace}] 回调不可用或超过 Base64 上限，跳过视频")
        for route in routes:
            try:
                source = await _source(route, base, path)
            except Exception as exc:
                logger.warning(f"[{trace}] {route} 准备失败 ({type(exc).__name__})")
                continue
            logger.info(f"[{trace}] 发送视频 transport={route} forward={forward} 热评={len(comments)}")
            if forward:
                item = Node(name="视频", uin=author, content=[source])
                chain = MessageChain(chain=[Nodes([card_node, item, *tail_nodes])])
            else:
                chain = MessageChain(chain=[source])
            status = await _send(event, chain, trace)
            if status in ("sent", "unknown"):
                return
            if status != "media":
                break
    if not forward:
        return
    logger.info(f"[{trace}] 合并发送卡片和热评，不附带视频")
    status = await _send(event, MessageChain(chain=[Nodes([card_node, *tail_nodes])]), trace)
    if status in ("sent", "unknown"):
        return
    logger.info(f"[{trace}] 合并转发被拒，分开发送卡片和热评")
    if await _send(event, card, trace) == "sent" and comments:
        await _send(event, MessageChain().message("热门评论\n" + "\n\n".join(comments)), trace)
