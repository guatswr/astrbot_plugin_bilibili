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
# （基于 B 站全站热门 / 每周必看 / 入站必刷 343 条公开样本的对数回归斜率校准）
BASE_VIEW_LOG10 = 4.0
BASE_LIKE_RATE = 0.034
LIKE_SCALE_DECAY = 0.70
BASE_COIN_RATE = 0.0086
COIN_SCALE_DECAY = 0.64
BASE_FAV_RATE = 0.016
FAV_SCALE_DECAY = 0.68
BASE_SHARE_RATE = 0.0032
SHARE_SCALE_DECAY = 0.71
BASE_COIN_LIKE_RATE = 0.14
COIN_LIKE_SCALE_DECAY = 0.85

# B 站常见分区 tid 归类（优先按 tid 判定，tname 作为兜底）
MUSIC_REPEAT_TIDS = frozenset(
    {3, 28, 31, 30, 59, 193, 29, 130, 194, 243, 244, 266, 267, 119, 22, 26, 126, 216, 127}
)
KNOWLEDGE_TIDS = frozenset(
    {36, 201, 124, 228, 207, 208, 209, 229, 122, 188, 95, 230, 231, 232, 233}
)
CREATIVE_ACG_TIDS = frozenset({1, 24, 25, 47, 86, 253, 210, 27, 17, 121, 182})

# 分区自适应基线倍率与收藏倾向微调
CATEGORY_PROFILES: dict[str, dict[str, float]] = {
    "general": {
        "like_mul": 1.00,
        "coin_mul": 1.00,
        "fav_mul": 1.00,
        "decay_boost": 1.00,
        "fav_tilt": 0.00,
    },
    "music_repeat": {
        "like_mul": 0.88,
        "coin_mul": 0.92,
        "fav_mul": 1.05,
        "decay_boost": 0.95,
        "fav_tilt": 0.06,
    },
    "knowledge": {
        "like_mul": 0.95,
        "coin_mul": 0.95,
        "fav_mul": 1.08,
        "decay_boost": 1.00,
        "fav_tilt": 0.08,
    },
    "creative_acg": {
        "like_mul": 1.00,
        "coin_mul": 1.08,
        "fav_mul": 1.05,
        "decay_boost": 0.98,
        "fav_tilt": 0.00,
    },
}

# 分区中文名称映射
CATEGORY_LABELS: dict[str, str] = {
    "general": "通用分区",
    "music_repeat": "音乐/循环向",
    "knowledge": "知识/教程向",
    "creative_acg": "动画/二创向",
}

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
    """基于多维互动、量级校准、分区特征、争议检测与官方荣誉计算的视频推荐指数。"""

    score: float
    grade: str
    level: int
    label: str
    comment: str
    tier: str
    honors: list[str] = field(default_factory=list)
    like_rate_text: str = "0.0%"
    coin_rate_text: str = "0.0%"
    controversial: bool = False
    category: str = "general"
    breakdown: dict[str, float] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)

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
            "controversial": self.controversial,
            "category": self.category,
            "breakdown": dict(self.breakdown),
        }

    def format_summary(self) -> str:
        """生成用于 QQ 合并转发外显预览的单行简评摘要。"""
        return f"{self.level}级 {self.score:.1f}分｜{self.comment}"

    def format_detail(self) -> str:
        """生成面向群聊合并转发节点的可读算法明细。"""
        d = self.details
        cat_name = CATEGORY_LABELS.get(self.category, "通用分区")
        lines = [
            f"亚托莉推荐力 · 算法明细",
            f"综合得分：{self.score:.1f} 分（{self.level}级 · {self.label}）",
        ]
        if not d or d.get("view", 0) <= 0:
            lines.append("有效播放量为 0，暂无法计算推荐指数。")
            return "\n".join(lines)

        profile_line = f"分区画像：{cat_name}"
        if d.get("early_classic_protected"):
            profile_line += "（已启用早期老片点赞保护）"
        lines.append(profile_line)

        bd = self.breakdown
        lines.append("")
        lines.append("【基础分项】")
        lines.append(
            f"• 有效影响力：{bd.get('scale', 0.0):.1f} / 36.5"
            f"（口碑质量 {d.get('quality_pct', 0.0):.0f}%）"
        )
        lines.append(
            f"• 点赞认可：{bd.get('like', 0.0):.1f} / 29.0"
            f"（赞播比 {d.get('like_rate_pct', 0.0):.1f}%，量级基线 {d.get('like_base_pct', 0.0):.1f}%）"
        )

        deep_parts = [f"币 {d.get('coin_rate_pct', 0.0):.2f}%"]
        if d.get("fav_rate_pct") is not None:
            deep_parts.append(f"藏 {d['fav_rate_pct']:.1f}%")
        if d.get("share_rate_pct") is not None:
            deep_parts.append(f"转 {d['share_rate_pct']:.2f}%")
        lines.append(
            f"• 深度认可：{bd.get('deep', 0.0):.1f} / 33.5（{' / '.join(deep_parts)}）"
        )

        mod_lines: list[str] = []
        if d.get("danmaku_per_k") is not None:
            mod_lines.append(
                f"• 弹幕氛围：+{bd.get('danmaku', 0.0):.1f} / 3.5"
                f"（每千播 {d['danmaku_per_k']:.1f} 条）"
            )
        if d.get("reach_ratio") is not None:
            bo = bd.get("breakout", 0.0)
            bo_sign = f"{bo:+.1f}" if bo != 0 else "0.0"
            mod_lines.append(
                f"• 破圈修正：{bo_sign}（播放/粉丝 {d['reach_ratio']:.1f}x）"
            )
        if d.get("reply_like_pct") is not None:
            ctv = bd.get("controversy", 0.0)
            status = "争议预警" if self.controversial else "正常"
            mod_lines.append(
                f"• 争议检测：{ctv:.1f}（评赞比 {d['reply_like_pct']:.1f}%，{status}）"
            )
        if bd.get("honor", 0.0) > 0:
            honor_text = "、".join(self.honors) if self.honors else "官方荣誉"
            mod_lines.append(f"• 官方荣誉：+{bd['honor']:.1f}（{honor_text}）")
        dur_secs = d.get("duration_secs")
        dur_factor = bd.get("duration_factor", 1.0)
        if dur_secs is not None and dur_secs > 0:
            mins, secs = divmod(dur_secs, 60)
            dur_str = f"{mins}分{secs:02d}秒" if mins else f"{secs}秒"
            note = "短视频折扣" if dur_factor < 1.0 else "不扣分"
            mod_lines.append(f"• 时长系数：×{dur_factor:.2f}（{dur_str}，{note}）")

        if mod_lines:
            lines.append("")
            lines.append("【修正维度】")
            lines.extend(mod_lines)

        base_total = d.get("base_total", 0.0)
        raw_score = d.get("raw_score", self.score)
        honor_eff = d.get("honor_effective", 0.0)
        lines.append("")
        lines.append("【汇总计算】")
        if dur_factor < 1.0 and honor_eff > 0:
            formula = (
                f"基础合计 {base_total:.1f} × 时长 {dur_factor:.2f} "
                f"+ 荣誉 {honor_eff:.1f} = {raw_score:.1f}"
            )
        elif dur_factor < 1.0:
            formula = f"基础合计 {base_total:.1f} × 时长 {dur_factor:.2f} = {raw_score:.1f}"
        elif honor_eff > 0:
            formula = f"基础合计 {base_total:.1f} + 荣誉 {honor_eff:.1f} = {raw_score:.1f}"
        else:
            formula = f"基础合计 = {raw_score:.1f}"

        if raw_score > SOFT_CAP_START:
            formula += f" → 88分以上平滑压缩 → {self.score:.1f} 分"
        else:
            formula += " 分"
        lines.append(formula)
        return "\n".join(lines)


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


def _resolve_category(tid: Any = None, tname: Any = None) -> str:
    """将 B 站分区 tid / tname 映射到四类内容互动特征画像。"""
    try:
        tid_int = int(tid) if tid is not None else None
    except (TypeError, ValueError):
        tid_int = None

    if tid_int in MUSIC_REPEAT_TIDS:
        return "music_repeat"
    if tid_int in KNOWLEDGE_TIDS:
        return "knowledge"
    if tid_int in CREATIVE_ACG_TIDS:
        return "creative_acg"

    tn = str(tname or "").strip()
    if tn:
        if any(
            kw in tn
            for kw in ("音乐", "翻唱", "演奏", "MV", "VOCALOID", "鬼畜", "音MAD")
        ):
            return "music_repeat"
        if any(
            kw in tn
            for kw in ("知识", "科普", "社科", "人文", "科技", "数码", "软件", "教程", "野生技术")
        ):
            return "knowledge"
        if any(
            kw in tn for kw in ("动画", "MAD", "AMV", "手书", "MMD", "单机", "影视杂谈")
        ):
            return "creative_acg"
    return "general"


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


def _resolve_grade(
    score: float, view: int, *, controversial: bool = False
) -> tuple[str, int, str, str, str]:
    if score >= 90.0:
        grade, level, label, comment, tier = (
            "S+",
            1,
            "高性能必看",
            "不看会后悔的程度！",
            "tier-s-plus",
        )
    elif score >= 82.0:
        grade, level, label, comment, tier = (
            "S",
            1,
            "强烈推荐",
            "这期质量相当高呢！",
            "tier-s",
        )
    elif score >= 70.0:
        grade, level, label, comment, tier = (
            "A",
            2,
            "口碑佳作",
            "值得花时间好好看～",
            "tier-a",
        )
    elif score >= 58.0:
        grade, level, label, comment, tier = (
            "B",
            3,
            "值得一看",
            "当作轻松消遣很不错",
            "tier-b",
        )
    elif view < 1000 and score >= 45.0:
        grade, level, label, comment, tier = (
            "C",
            4,
            "新片观察中",
            "还在收集更多样本…",
            "tier-c",
        )
    elif score >= 45.0:
        grade, level, label, comment, tier = (
            "C",
            4,
            "按需观看",
            "合眼缘的话可以看看",
            "tier-c",
        )
    else:
        grade, level, label, comment, tier = (
            "D",
            5,
            "谨慎食用",
            "亚托莉觉得不太划算…",
            "tier-d",
        )

    if controversial:
        comment = "评论区好像吵得很凶，吃瓜慎入…"
        if score < 58.0:
            label = "争议较大"
    return grade, level, label, comment, tier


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
    reply: Any = None,
    danmaku: Any = None,
    follower: Any = None,
    tid: Any = None,
    tname: Any = None,
) -> VideoRecommendation:
    """综合播放量、多维互动、分区特征、破圈度、争议检测与官方荣誉计算推荐指数（0–99.9）。

    模型结构：
    1. 量级与分区自适应基线：按真实样本斜率随播放量级衰减期望互动率，并按分区画像微调；
    2. 点赞认可分（0–29）：贝叶斯平滑赞播比相对同量级基线的表现，兼容 2018 年前无点赞键的老视频；
    3. 深度认可分（0–33.5）：投币与收藏/转发软最大融合，兼顾原创整活与音乐/MV/干货教程；
    4. 质量门控有效影响力分（0–35.5）：结合绝对互动体量与播放量级，高播低质标题党无法混分；
    5. 弹幕氛围正向加分（0–3.5）：受口碑质量门控，仅做正向加分，绝不误伤安静向视频；
    6. 破圈度修正（-3.5 ~ +3.5）：基于播放/粉丝比，温和鼓励小 UP 破圈爆款、降权大号低质水视频；
    7. 争议/挨骂检测（-12 ~ 0）：仅在“高评论/点赞比 + 低正反馈”同时满足时触发，不误杀打卡神作；
    8. 官方荣誉加成（0–14）+ `<120s` 短视频平滑衰减 + 88 分以上软上限压缩至 99.9。
    """
    v = _safe_non_negative_int(view)
    l = _safe_non_negative_int(like)
    c = _safe_non_negative_int(coin)
    has_fav = favorite is not None
    has_share = share is not None
    has_extra = has_fav or has_share
    f = _safe_non_negative_int(favorite) if has_fav else 0
    s = _safe_non_negative_int(share) if has_share else 0
    r = _safe_non_negative_int(reply) if reply is not None else None
    d = _safe_non_negative_int(danmaku) if danmaku is not None else None
    fol = _safe_non_negative_int(follower) if follower is not None else None

    category = _resolve_category(tid, tname)
    profile = CATEGORY_PROFILES[category]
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
            controversial=False,
            category=category,
            breakdown={
                "scale": 0.0,
                "like": 0.0,
                "deep": 0.0,
                "danmaku": 0.0,
                "breakout": 0.0,
                "controversy": 0.0,
                "honor": round(s_honor, 1),
                "quality": 0.0,
                "duration_factor": round(dur_factor, 3),
            },
            details={"view": 0},
        )

    # 1. 量级与分区自适应基线
    decades = max(0.0, math.log10(v) - BASE_VIEW_LOG10)
    like_base = (
        BASE_LIKE_RATE
        * profile["like_mul"]
        * ((LIKE_SCALE_DECAY * profile["decay_boost"]) ** decades)
    )
    coin_base = BASE_COIN_RATE * profile["coin_mul"] * (COIN_SCALE_DECAY**decades)
    coin_like_base = BASE_COIN_LIKE_RATE * (COIN_LIKE_SCALE_DECAY**decades)

    # 2. 贝叶斯平滑点赞与深度认可质量
    r_like = (l + PRIOR_VIEWS * PRIOR_LIKE_RATE) / (v + PRIOR_VIEWS)
    q_like_raw = _hill(r_like / like_base, half_point=0.70, power=1.45)

    r_coin = (c + PRIOR_VIEWS * PRIOR_COIN_RATE) / (v + PRIOR_VIEWS)
    q_coin_rate = _hill(r_coin / coin_base, half_point=0.70, power=1.35)
    r_coin_like = (c + 10.0) / (l + 100.0)
    q_coin_conv = _hill(r_coin_like / coin_like_base, half_point=0.74, power=1.25)
    q_coin = 0.72 * q_coin_rate + 0.28 * q_coin_conv

    if has_extra:
        fav_base = BASE_FAV_RATE * profile["fav_mul"] * (FAV_SCALE_DECAY**decades)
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

        hi_weight = 0.66 + profile["fav_tilt"] if q_collect >= q_coin else 0.66
        q_deep = hi_weight * max(q_coin, q_collect) + (1.0 - hi_weight) * min(
            q_coin, q_collect
        )
    else:
        q_deep = q_coin

    # 早期老视频保护：2018 年前 B 站无点赞键，常出现投币/收藏远超点赞，不因此拉低老神作
    early_classic_protected = False
    if c > l * 0.55 or (has_fav and f > l * 1.1):
        q_like = max(q_like_raw, 0.85 * q_deep)
        early_classic_protected = q_like > q_like_raw + 1e-6
    else:
        q_like = q_like_raw

    q_overall = 0.45 * q_like + 0.55 * q_deep
    s_like = 29.0 * q_like
    s_deep = 33.5 * q_deep

    # 3. 质量门控的有效影响力/体量分 (0–36.5)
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
    s_scale = 36.5 * raw_scale * scale_gate

    # 4. 弹幕氛围正向加分 (0–3.5)，受口碑质量门控，绝不扣分
    s_danmaku = 0.0
    if d is not None and d > 0 and v >= 1000:
        dm_strength = _hill(d / v, half_point=0.0065, power=1.35)
        s_danmaku = 3.5 * dm_strength * (q_overall**1.2)

    # 5. 破圈度修正 (-3.5 ~ +3.5)：基于播放/粉丝比
    s_breakout = 0.0
    if fol is not None and fol > 0 and v >= 2000:
        reach = v / max(fol, 500.0)
        if reach > 2.5 and q_overall >= 0.58:
            boost_raw = _hill(math.log10(reach / 2.0), half_point=1.0, power=1.3)
            s_breakout = 3.5 * boost_raw * min(1.0, (q_overall - 0.50) / 0.35)
        elif fol >= 100_000 and reach < 0.25 and q_overall < 0.50:
            flop_raw = (0.25 - reach) / 0.25
            s_breakout = -3.5 * flop_raw * min(1.0, (0.50 - q_overall) / 0.30)

    # 6. 争议/挨骂检测 (-12 ~ 0)：高评论/点赞比 且 正反馈偏弱时才触发，避免误杀打卡神作
    s_controversy = 0.0
    controversial = False
    if r is not None and r >= 80 and v >= 5000:
        rl_ratio = r / max(l, 20)
        if rl_ratio > 0.22 and q_overall < 0.62:
            excess = _hill(rl_ratio - 0.20, half_point=0.35, power=1.2)
            low_approval = min(1.0, (0.62 - q_overall) / 0.35)
            s_controversy = -12.0 * excess * low_approval
            if s_controversy <= -3.5:
                controversial = True

    # 7. 时长衰减 + 荣誉加成 + 88 分以上平滑压缩
    base_total = max(
        0.0, s_scale + s_like + s_deep + s_danmaku + s_breakout + s_controversy
    )
    honor_effective = s_honor * (0.5 + 0.5 * dur_factor)
    raw_score = base_total * dur_factor + honor_effective
    if raw_score > SOFT_CAP_START:
        score = SOFT_CAP_START + (100.0 - SOFT_CAP_START) * (
            1.0 - math.exp(-(raw_score - SOFT_CAP_START) / SOFT_CAP_SCALE)
        )
    else:
        score = raw_score
    score = round(min(99.9, max(0.0, score)), 1)

    grade, level, label, comment, tier = _resolve_grade(
        score, v, controversial=controversial
    )
    raw_like_pct = l / v * 100.0
    raw_coin_pct = c / v * 100.0
    try:
        duration_secs = int(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_secs = None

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
        controversial=controversial,
        category=category,
        breakdown={
            "scale": round(s_scale, 1),
            "like": round(s_like, 1),
            "deep": round(s_deep, 1),
            "danmaku": round(s_danmaku, 1),
            "breakout": round(s_breakout, 1),
            "controversy": round(s_controversy, 1),
            "honor": round(s_honor, 1),
            "quality": round(q_overall, 3),
            "duration_factor": round(dur_factor, 3),
        },
        details={
            "view": v,
            "like_rate_pct": round(raw_like_pct, 2),
            "like_base_pct": round(like_base * 100.0, 2),
            "coin_rate_pct": round(raw_coin_pct, 2),
            "fav_rate_pct": round(f / v * 100.0, 2) if has_fav else None,
            "share_rate_pct": round(s / v * 100.0, 2) if has_share else None,
            "danmaku_per_k": round(d / v * 1000.0, 2) if d is not None else None,
            "reach_ratio": round(v / max(fol, 500.0), 2)
            if (fol is not None and fol > 0)
            else None,
            "reply_like_pct": round(r / max(l, 1) * 100.0, 2) if r is not None else None,
            "quality_pct": round(q_overall * 100.0, 1),
            "duration_secs": duration_secs,
            "base_total": round(base_total, 2),
            "honor_effective": round(honor_effective, 2),
            "raw_score": round(raw_score, 2),
            "early_classic_protected": early_classic_protected,
        },
    )
