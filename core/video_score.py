from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

# 贝叶斯平滑先验：相当于注入 1200 次基线播放，防止低播放视频互动率虚高
PRIOR_VIEWS = 1200.0
PRIOR_LIKE_RATE = 0.036
PRIOR_COIN_RATE = 0.0075
PRIOR_FAV_RATE = 0.015
PRIOR_SHARE_RATE = 0.003

# 1 万播放参考量级下的大盘互动基线，以及每高一个数量级（10x 播放）的自然稀释衰减系数
BASE_VIEW_LOG10 = 4.0
BASE_LIKE_RATE = 0.034
LIKE_SCALE_DECAY = 0.69
BASE_COIN_RATE = 0.0086
COIN_SCALE_DECAY = 0.63
BASE_FAV_RATE = 0.016
FAV_SCALE_DECAY = 0.67
BASE_SHARE_RATE = 0.0032
SHARE_SCALE_DECAY = 0.69
BASE_COIN_LIKE_RATE = 0.14
COIN_LIKE_SCALE_DECAY = 0.85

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
    *,
    favorite: Any = None,
    share: Any = None,
) -> VideoRecommendation:
    """根据播放量、互动口碑、官方荣誉与视频时长综合计算视频推荐指数（0–99.9）。

    模型结构：
    1. 量级自适应基线：播放量超过 1 万后，随数量级平滑下调赞/币/藏/转大盘期望比率，
       避免百万/千万级破圈与循环播放视频因自然稀释被低估；
    2. 点赞认可分（0–29）：贝叶斯平滑赞播比相对当前播放量级基线的表现；
    3. 深度认可分（0–34）：投币（币播比+币赞转化）与收藏/转发（可选）软最大融合，
       兼顾原创整活（投币驱动）与音乐/MV/修复/教程（收藏与转发驱动）；
    4. 有效影响力分（0–37）：结合绝对互动体量与播放量级，并由综合口碑质量门控，
       高播放高认可体量获得充分加成，但高播低质标题党无法靠点击量混分；
    5. 官方荣誉加成（0–14）：入站必刷 > 每周必看 > 排行榜 > 热门，多荣誉衰减叠加；
    6. 时长修正系数（0.58–1.0）：低于 120 秒的短视频按时长平滑折扣；
    7. 88 分以上平滑压缩至 99.9，保证头部神作之间仍有区分度。
    """
    v = _safe_non_negative_int(view)
    l = _safe_non_negative_int(like)
    c = _safe_non_negative_int(coin)
    has_fav = favorite is not None
    has_share = share is not None
    has_extra = has_fav or has_share
    f = _safe_non_negative_int(favorite) if has_fav else 0
    s = _safe_non_negative_int(share) if has_share else 0
    s_honor, honor_labels = _compute_honor_bonus(honors)
    dur_factor = _compute_duration_factor(duration)

    if v == 0:
        grade, level, label, comment, tier = _resolve_grade(0.0, 0)
        return VideoRecommendation(
            score=0.0,
            grade=grade,
            level=level,
            label=label,
            comment=comment,
            tier=tier,
            honors=honor_labels,
            like_rate_text="0.0%",
            coin_rate_text="0.0%",
            breakdown={
                "scale": 0.0,
                "like": 0.0,
                "deep": 0.0,
                "honor": round(s_honor, 1),
                "quality": 0.0,
                "duration_factor": round(dur_factor, 3),
            },
        )

    # 1. 量级衰减基线：播放超过 1 万后每高 1 个数量级，大盘互动率自然稀释
    decades = max(0.0, math.log10(v) - BASE_VIEW_LOG10)
    like_base = BASE_LIKE_RATE * (LIKE_SCALE_DECAY**decades)
    coin_base = BASE_COIN_RATE * (COIN_SCALE_DECAY**decades)
    coin_like_base = BASE_COIN_LIKE_RATE * (COIN_LIKE_SCALE_DECAY**decades)

    # 2. 点赞认可分 (0–29)
    r_like = (l + PRIOR_VIEWS * PRIOR_LIKE_RATE) / (v + PRIOR_VIEWS)
    q_like = _hill(r_like / like_base, half_point=0.70, power=1.45)

    # 3. 深度认可分 (0–34)：投币 + 可选收藏/转发软最大融合
    r_coin = (c + PRIOR_VIEWS * PRIOR_COIN_RATE) / (v + PRIOR_VIEWS)
    q_coin_rate = _hill(r_coin / coin_base, half_point=0.70, power=1.35)
    r_coin_like = (c + 10.0) / (l + 100.0)
    q_coin_conv = _hill(r_coin_like / coin_like_base, half_point=0.74, power=1.25)
    q_coin = 0.72 * q_coin_rate + 0.28 * q_coin_conv

    if has_extra:
        fav_base = BASE_FAV_RATE * (FAV_SCALE_DECAY**decades)
        share_base = BASE_SHARE_RATE * (SHARE_SCALE_DECAY**decades)
        q_fav = (
            _hill(
                ((f + PRIOR_VIEWS * PRIOR_FAV_RATE) / (v + PRIOR_VIEWS)) / fav_base,
                half_point=0.70,
                power=1.35,
            )
            if has_fav
            else None
        )
        q_share = (
            _hill(
                ((s + PRIOR_VIEWS * PRIOR_SHARE_RATE) / (v + PRIOR_VIEWS)) / share_base,
                half_point=0.70,
                power=1.20,
            )
            if has_share
            else None
        )
        if q_fav is not None and q_share is not None:
            q_collect = 0.74 * q_fav + 0.26 * q_share
        elif q_fav is not None:
            q_collect = q_fav
        else:
            q_collect = q_share if q_share is not None else q_coin
        q_deep = 0.66 * max(q_coin, q_collect) + 0.34 * min(q_coin, q_collect)
    else:
        q_deep = q_coin

    q_overall = 0.46 * q_like + 0.54 * q_deep
    s_like = 29.0 * q_like
    s_deep = 34.0 * q_deep

    # 4. 有效影响力/体量分 (0–37)：综合绝对互动体量与播放量级，并受口碑质量门控
    if has_extra:
        eng_abs = (
            l
            + 2.5 * c
            + (0.8 * f if has_fav else 0.0)
            + (1.5 * s if has_share else 0.0)
        )
    else:
        eng_abs = l + 3.0 * c
    log_eng = max(0.0, math.log10(max(eng_abs, 1.0)) - 1.0) if eng_abs > 0 else 0.0
    log_view = max(0.0, math.log10(v) - 1.5)
    p_eng = _hill(log_eng, half_point=1.95, power=1.60)
    p_view = _hill(log_view, half_point=2.20, power=1.60)
    raw_scale = 0.65 * p_eng + 0.35 * p_view
    scale_gate = 0.10 + 0.90 * (q_overall**1.35)
    s_scale = 37.0 * raw_scale * scale_gate

    # 5. 短视频时长修正 (0.58–1.0) + 荣誉加成
    raw_score = (s_scale + s_like + s_deep) * dur_factor + s_honor * (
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
    raw_like_pct = l / v * 100.0
    raw_coin_pct = c / v * 100.0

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
            "scale": round(s_scale, 1),
            "like": round(s_like, 1),
            "deep": round(s_deep, 1),
            "honor": round(s_honor, 1),
            "quality": round(q_overall, 3),
            "duration_factor": round(dur_factor, 3),
        },
    )
