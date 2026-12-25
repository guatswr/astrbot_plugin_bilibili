from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

# 贝叶斯平滑先验：相当于注入 1000 次全站均值播放，防止低播放视频互动率虚高
PRIOR_VIEWS = 1000.0
PRIOR_LIKE_RATE = 0.04
PRIOR_COIN_RATE = 0.008

# 荣誉类型对应的基础加分（按 B 站 honor_reply.honor 的 type 字段）
HONOR_TYPE_SCORES = {
    1: 14.0,  # 入站必刷
    2: 11.0,  # 每周必看
    3: 9.5,   # 全站排行榜
    4: 6.5,   # 热门
    7: 5.5,   # 热门收录
}
MAX_HONOR_BONUS = 14.0
SOFT_CAP_START = 88.0
SOFT_CAP_SCALE = 14.0
FULL_DURATION_SECS = 120.0
MIN_DURATION_FACTOR = 0.58


@dataclass(frozen=True)
class VideoRecommendation:
    """基于播放、点赞、投币与官方荣誉计算的视频推荐指数。"""

    score: float
    grade: str
    level: int
    label: str
    comment: str
    tier: str
    honors: list[str] = field(default_factory=list)
    like_rate_text: str = "0.0%"
    coin_rate_text: str = "0.0%"
    breakdown: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "score_text": f"{self.score:.1f}",
            "grade": self.grade,
            "level": self.level,
            "label": self.label,
            "comment": self.comment,
            "tier": self.tier,
            "honors": list(self.honors),
            "like_rate_text": self.like_rate_text,
            "coin_rate_text": self.coin_rate_text,
            "breakdown": dict(self.breakdown),
        }


def _safe_non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _hill(value: float, half_point: float, power: float = 1.25) -> float:
    """平滑单调递增的 Hill 饱和函数，输出范围 [0, 1)。"""
    if value <= 0.0:
        return 0.0
    vp = value**power
    return vp / (vp + half_point**power)


def extract_video_honors(info: dict[str, Any] | None) -> list[dict[str, Any]]:
    """从 B 站视频详情 dict 中安全提取荣誉条目。"""
    if not isinstance(info, dict):
        return []
    honor_reply = info.get("honor_reply")
    if not isinstance(honor_reply, dict):
        return []
    raw_honors = honor_reply.get("honor")
    if not isinstance(raw_honors, list):
        return []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw_honors:
        if not isinstance(entry, dict):
            continue
        desc = str(entry.get("desc") or "").strip()
        if not desc or desc in seen:
            continue
        seen.add(desc)
        items.append({"type": entry.get("type"), "desc": desc})
    return items


def _score_single_honor(item: Any) -> tuple[float, str]:
    if isinstance(item, dict):
        desc = str(item.get("desc") or "").strip()
        honor_type = item.get("type")
        if isinstance(honor_type, int) and honor_type in HONOR_TYPE_SCORES:
            return HONOR_TYPE_SCORES[honor_type], desc
    else:
        desc = str(item or "").strip()

    if not desc:
        return 0.0, ""
    if "入站必刷" in desc:
        return 14.0, desc
    if "每周必看" in desc:
        return 11.0, desc
    if "排行榜" in desc:
        return 9.5, desc
    if "热门" in desc:
        return 6.5, desc
    return 5.0, desc


def _compute_honor_bonus(honors: Iterable[Any] | None) -> tuple[float, list[str]]:
    if not honors:
        return 0.0, []
    scored: list[tuple[float, str]] = []
    seen: set[str] = set()
    for item in honors:
        pts, desc = _score_single_honor(item)
        if not desc or desc in seen:
            continue
        seen.add(desc)
        scored.append((pts, desc))
    if not scored:
        return 0.0, []

    scored.sort(key=lambda pair: pair[0], reverse=True)
    primary = scored[0][0]
    extra = sum(pts * 0.25 for pts, _ in scored[1:])
    bonus = min(MAX_HONOR_BONUS, primary + extra)
    labels = [desc for _, desc in scored[:3]]
    return bonus, labels


def _resolve_grade(score: float, view: int) -> tuple[str, int, str, str, str]:
    if score >= 90.0:
        return "S+", 1, "高性能必看", "不看会后悔的程度！", "tier-s-plus"
    if score >= 82.0:
        return "S", 1, "强烈推荐", "这期质量相当高呢！", "tier-s"
    if score >= 70.0:
        return "A", 2, "口碑佳作", "值得花时间好好看～", "tier-a"
    if score >= 58.0:
        return "B", 3, "值得一看", "当作轻松消遣很不错", "tier-b"
    if view < 1000 and score >= 45.0:
        return "C", 4, "新片观察中", "还在收集更多样本…", "tier-c"
    if score >= 45.0:
        return "C", 4, "按需观看", "合眼缘的话可以看看", "tier-c"
    return "D", 5, "谨慎食用", "亚托莉觉得不太划算…", "tier-d"


def _compute_duration_factor(duration: Any) -> float:
    """短视频衰减系数：不足 2 分钟的视频按平滑曲线下调得分，未知或 >=120 秒不扣分。"""
    if duration is None:
        return 1.0
    try:
        secs = int(duration)
    except (TypeError, ValueError):
        return 1.0
    if secs <= 0 or secs >= FULL_DURATION_SECS:
        return 1.0
    return MIN_DURATION_FACTOR + (1.0 - MIN_DURATION_FACTOR) * (
        (secs / FULL_DURATION_SECS) ** 0.55
    )


def evaluate_video_recommendation(
    view: Any,
    like: Any,
    coin: Any,
    honors: Sequence[Any] | None = None,
    duration: Any = None,
) -> VideoRecommendation:
    """根据播放量、点赞量、投币量、荣誉与视频时长综合计算视频推荐指数（0–99.9）。

    模型结构：
    1. 热度规模分（0–24）：对数 Hill 曲线衡量播放量级；
    2. 点赞认可分（0–35）：贝叶斯平滑后的赞播比，抑制极低播放量虚高；
    3. 投币含金量（0–37）：平滑币播比（25）+ 币赞转化比（12），突出硬核认可；
    4. 官方荣誉加成（0–14）：入站必刷 > 每周必看 > 排行榜 > 热门，多荣誉衰减叠加；
    5. 时长修正系数（0.58–1.0）：低于 120 秒的短视频按时长平滑折扣；
    6. 88 分以上平滑压缩至 99.9，保证头部神作之间仍有区分度。
    """
    v = _safe_non_negative_int(view)
    l = _safe_non_negative_int(like)
    c = _safe_non_negative_int(coin)

    # 1. 热度规模分 (0–24)
    log_scale = max(0.0, math.log10(max(v, 1)) - 1.0) if v > 0 else 0.0
    s_view = 24.0 * _hill(log_scale, half_point=2.0, power=1.6)

    # 2. 点赞认可分 (0–35)
    r_like = (l + PRIOR_VIEWS * PRIOR_LIKE_RATE) / (v + PRIOR_VIEWS)
    s_like = 35.0 * _hill(r_like, half_point=0.030, power=1.25)

    # 3. 投币含金量分 (0–37)
    r_coin = (c + PRIOR_VIEWS * PRIOR_COIN_RATE) / (v + PRIOR_VIEWS)
    s_coin_rate = 25.0 * _hill(r_coin, half_point=0.0085, power=1.15)
    r_coin_like = (c + 10.0) / (l + 100.0)
    s_coin_conv = 12.0 * _hill(r_coin_like, half_point=0.14, power=1.15)
    s_coin = s_coin_rate + s_coin_conv

    # 4. 荣誉加成 (0–14)
    s_honor, honor_labels = _compute_honor_bonus(honors)

    # 5. 短视频时长修正 (0.58–1.0)
    dur_factor = _compute_duration_factor(duration)
    raw_score = (s_view + s_like + s_coin) * dur_factor + s_honor * (
        0.5 + 0.5 * dur_factor
    )
    if raw_score > SOFT_CAP_START:
        score = SOFT_CAP_START + (100.0 - SOFT_CAP_START) * (
            1.0 - math.exp(-(raw_score - SOFT_CAP_START) / SOFT_CAP_SCALE)
        )
    else:
        score = raw_score
    score = round(min(99.9, max(0.0, score)), 1)

    grade, level, label, comment, tier = _resolve_grade(score, v)
    raw_like_pct = (l / v * 100.0) if v > 0 else 0.0
    raw_coin_pct = (c / v * 100.0) if v > 0 else 0.0

    return VideoRecommendation(
        score=score,
        grade=grade,
        level=level,
        label=label,
        comment=comment,
        tier=tier,
        honors=honor_labels,
        like_rate_text=f"{raw_like_pct:.1f}%",
        coin_rate_text=f"{raw_coin_pct:.1f}%",
        breakdown={
            "view": round(s_view, 1),
            "like": round(s_like, 1),
            "coin": round(s_coin, 1),
            "honor": round(s_honor, 1),
            "duration_factor": round(dur_factor, 3),
        },
    )
