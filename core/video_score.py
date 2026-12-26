from __future__ import annotations

import math
import re
import unicodedata
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .marketing import MarketingEstimate, estimate_marketing

# 贝叶斯平滑先验：相当于注入 1200 次基线播放，防止低播放视频互动率虚高
PRIOR_VIEWS = 1200.0
PRIOR_LIKE_RATE = 0.036
PRIOR_COIN_RATE = 0.0075
PRIOR_FAV_RATE = 0.015
PRIOR_SHARE_RATE = 0.003

# 沿用原 343 条公开样本的基线参数，调整应用区间（未重新拟合）。
# 从千播开始按原斜率的 75% 衰减，千万播放处与旧曲线相交。
BASE_VIEW_LOG10 = 3.0
DECAY_STRENGTH = 0.75
BASE_LIKE_RATE = 0.034
LIKE_SCALE_DECAY = 0.70
BASE_COIN_RATE = 0.0086
COIN_SCALE_DECAY = 0.64
BASE_FAV_RATE = 0.016
FAV_SCALE_DECAY = 0.68
BASE_SHARE_RATE = 0.0032
SHARE_SCALE_DECAY = 0.71
OBSERVATION_VIEWS = 1000
CLASSIC_CUTOFF = 1514736000  # 2018-01-01 00:00:00 UTC+8
LIKE_POINTS = 30.0
DEEP_POINTS = 40.0
SCALE_POINTS = 25.0
DANMAKU_POINTS = 5.0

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

# 2026-12-26 相关推荐快照，按种子留出 7/28 组，其余 716 条用于校准。
# 量级归一后口碑质量的 P10、P25、P50、P75、P90，按 n/(n+150)
# 混合各画像与全体的分位点，减轻小分区波动。输入不包含榜单或荣誉。
QUALITY_QUANTILES = {
    "general": (0.200, 0.306, 0.490, 0.711, 0.838),
    "music_repeat": (0.264, 0.395, 0.581, 0.764, 0.878),
    "knowledge": (0.222, 0.330, 0.479, 0.690, 0.809),
    "creative_acg": (0.159, 0.264, 0.436, 0.628, 0.743),
}
# 分位点对应的目标质量。保留绝对质量约束，弱反馈不会仅靠组内排名拿高分。
QUALITY_TARGETS = (0.0, 0.28, 0.48, 0.65, 0.74, 0.82, 0.89, 1.0)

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
MAX_HONOR_WEIGHT = 14.0
MAX_HONOR_BONUS = 4.0
SOFT_CAP_START = 85.0
HIGH_SCORE_SLOPE = 0.75
TOP_SCORE_START = 95.0
MAX_NICHE_BONUS = 4.0
FULL_DURATION_SECS = 120.0
MIN_DURATION_FACTOR = 0.72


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
    marketing: MarketingEstimate = field(default_factory=MarketingEstimate)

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
            "marketing_probability": self.marketing.probability,
            "marketing_reasons": list(self.marketing.reasons),
        }

    def format_summary(self) -> str:
        """生成用于 QQ 合并转发外显预览的单行简评摘要。"""
        if self.details.get("view", OBSERVATION_VIEWS) < OBSERVATION_VIEWS:
            return f"观察中｜{self.comment}"
        return f"{self.level}级 {self.score:.1f}分｜{self.comment}"

    def format_detail(self) -> str:
        """生成面向群聊合并转发节点的可读算法明细。"""
        d = self.details
        cat_name = CATEGORY_LABELS.get(self.category, "通用分区")
        lines = ["亚托莉推荐力 · 算法明细", self.marketing.format_line()]
        if not d or d.get("view", 0) <= 0:
            lines.append("有效播放量为 0，暂无法计算推荐指数。")
            return "\n".join(lines)

        if d["view"] < OBSERVATION_VIEWS:
            lines.append(f"样本不足，暂估 {self.score:.1f} 分，继续观察。")
        else:
            lines.append(f"综合得分：{self.score:.1f} 分（{self.level}级 · {self.label}）")
        lines.append(f"互动率中实测数据权重：{d.get('sample_weight_pct', 0.0):.1f}%")
        profile_line = f"分区画像：{cat_name}"
        if d.get("early_classic_protected"):
            profile_line += "（已启用早期老片点赞保护）"
        lines.append(profile_line)

        bd = self.breakdown
        lines.append("")
        lines.append("【基础分项】")
        lines.append(
            f"• 有效影响力：{bd.get('scale', 0.0):.1f} / {SCALE_POINTS:.1f}"
            f"（校准后口碑 {d.get('calibrated_pct', 0.0):.0f}%）"
        )
        lines.append(
            f"• 点赞认可：{bd.get('like', 0.0):.1f} / {LIKE_POINTS:.1f}"
            f"（赞播比 {d.get('like_rate_pct', 0.0):.1f}%，量级基线 {d.get('like_base_pct', 0.0):.1f}%）"
        )

        deep_parts = [f"币 {d.get('coin_rate_pct', 0.0):.2f}%"]
        if d.get("fav_rate_pct") is not None:
            deep_parts.append(f"藏 {d['fav_rate_pct']:.1f}%")
        if d.get("share_rate_pct") is not None:
            deep_parts.append(f"转 {d['share_rate_pct']:.2f}%")
        lines.append(
            f"• 深度认可：{bd.get('deep', 0.0):.1f} / {DEEP_POINTS:.1f}（{' / '.join(deep_parts)}）"
        )

        mod_lines = [
            f"• 分区分位校准：{bd.get('calibration', 0.0):+.1f}"
            f"（口碑 {d['quality_pct']:.1f}% → {d['calibrated_pct']:.1f}%）"
        ]
        if d.get("creative_format"):
            mod_lines.append(
                f"• 创作形式：{d['creative_format']}（小众补偿 +{bd['niche']:.1f}）"
            )
        if d.get("danmaku_per_k") is not None:
            mod_lines.append(
                f"• 弹幕氛围：+{bd.get('danmaku', 0.0):.1f} / {DANMAKU_POINTS:.1f}"
                f"（每千播 {d['danmaku_per_k']:.1f} 条）"
            )
        if d.get("reach_ratio") is not None:
            bo = bd.get("breakout", 0.0)
            bo_sign = f"{bo:+.1f}" if bo != 0 else "0.0"
            mod_lines.append(
                f"• 破圈修正：{bo_sign}（播放/粉丝 {d['reach_ratio']:.1f}x）"
            )
        if d.get("reply_like_pct") is not None:
            ctv = bd.get("controversy", 0.0) or 0.0
            status = "讨论活跃，情绪未知" if self.controversial else "未触发预警"
            mod_lines.append(
                f"• 讨论修正：{ctv:.1f}（平滑评赞比 {d['reply_like_pct']:.1f}%，{status}）"
            )
        if d.get("honor_effective", 0.0) > 0:
            honor_text = "、".join(self.honors) if self.honors else "官方荣誉"
            mod_lines.append(f"• 官方荣誉：+{d['honor_effective']:.1f}（{honor_text}）")
        dur_secs = d.get("duration_secs")
        dur_factor = bd.get("duration_factor", 1.0)
        if dur_secs is not None and dur_secs > 0:
            mins, secs = divmod(dur_secs, 60)
            dur_str = f"{mins}分{secs:02d}秒" if mins else f"{secs}秒"
            note = "短视频折扣" if dur_factor < 1.0 else "不扣分"
            if d.get("duration_relief", 0.0) >= 0.005:
                note += f"，赞币藏表现减免原折扣的 {d['duration_relief']:.0%}"
            mod_lines.append(f"• 时长系数：×{dur_factor:.3f}（{dur_str}，{note}）")

        if mod_lines:
            lines.append("")
            lines.append("【修正维度】")
            lines.extend(mod_lines)

        base_total = d.get("base_total", 0.0)
        raw_score = d.get("raw_score", self.score)
        honor_eff = d.get("honor_effective", 0.0)
        lines.append("")
        lines.append("【汇总计算】")
        formula = f"修正后小计 {base_total:.2f}"
        if dur_factor < 1.0:
            formula += f" × 时长 {dur_factor:.3f}"
        if honor_eff > 0:
            formula += f" + 荣誉 {honor_eff:.2f}"
        if raw_score > SOFT_CAP_START:
            formula += f" ≈ {raw_score:.2f} → {SOFT_CAP_START:g} 分以上分段压缩"
            if self.score >= TOP_SCORE_START:
                formula += f"（{TOP_SCORE_START:g} 分后平滑收敛）"
        formula += f" → {self.score:.1f} 分（按未取整数据计算）"
        lines.append(formula)
        return "\n".join(lines)


def _safe_non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _hill(value: float, half_point: float, power: float = 1.25) -> float:
    """平滑单调递增的 Hill 饱和函数，输出范围 [0, 1)。"""
    if value <= 0.0:
        return 0.0
    vp = value**power
    return vp / (vp + half_point**power)


def _smoothstep(value: float, start: float, end: float) -> float:
    """在两端平滑过渡，避免单次互动引起整项加减分。"""
    t = min(1.0, max(0.0, (value - start) / (end - start)))
    return t * t * (3.0 - 2.0 * t)


def _calibrate_quality(
    quality: float, category: str, sample_weight: float, discussion_penalty: float
) -> float:
    """在分位点间线性插值。小样本和高评赞比、低认可的作品少补分。"""
    anchors = (0.0, *QUALITY_QUANTILES[category], 0.90, 1.0)
    for i, upper in enumerate(anchors[1:]):
        if quality <= upper:
            ratio = (quality - anchors[i]) / (upper - anchors[i])
            lo, hi = QUALITY_TARGETS[i : i + 2]
            target = lo + ratio * (hi - lo)
            delta = min(0.18, max(-0.04, target - quality))
            if delta > 0:
                delta *= 1.0 - _smoothstep(-discussion_penalty, 0.0, 5.0)
            return quality + sample_weight * delta
    return quality


def _resolve_category(tid: Any = None, tname: Any = None) -> str:
    """将 B 站分区 tid / tname 映射到四类内容互动特征画像。"""
    try:
        tid_int = int(tid) if tid is not None else None
    except (TypeError, ValueError, OverflowError):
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
    bonus = MAX_HONOR_BONUS * min(1.0, (primary + extra) / MAX_HONOR_WEIGHT)
    labels = [desc for _, desc in scored[:3]]
    return bonus, labels


def _resolve_grade(score: float) -> tuple[str, int, str, str, str]:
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
            "亚托莉想先看看开头～",
            "tier-d",
        )

    return grade, level, label, comment, tier


def _creative_format(tid: Any, tname: Any, title: str | None) -> str:
    """识别作品形式，不改变原分区基线。跨区仅匹配较明确的创作标记。"""
    heading = title[:300] if isinstance(title, str) else ""
    text = unicodedata.normalize("NFKC", heading).lower()
    section = str(tname or "").lower()
    channel = _safe_non_negative_int(tid)
    if channel == 26 or "音mad" in section or re.search(r"音\s*mad|otomad|ytpmv", text):
        return "音MAD"
    if re.search(r"mmd|mikumikudance", text) and not re.search(r"非mmd|不是mmd", text):
        return "MMD"
    if "手书" in text or "手書" in text or "手绘动画" in text:
        return "手书"
    if channel == 24 or "mad·amv" in section or re.search(
        r"(?:【|\[|「|/|^)(?:amv|mad)(?![a-z])", text
    ):
        return "MAD/AMV"
    if channel == 25 or "mmd·3d" in section:
        return "3D创作"
    if channel == 47 or "同人·手书" in section:
        return "同人创作"
    if re.search(r"同人编曲|同人音乐", text):
        return "同人曲"
    if re.search(r"原创编曲|自作arr|自作曲", text):
        return "原创编曲"
    # “东方”也可能出现在媒体、学校或其他作品名称中，不单独作为依据。
    if re.search(r"(?:东方|東方)(?:卫视|财富|甄选|少年|航空|明珠|不败)", text):
        return ""
    if re.search(
        r"(?:东方|東方)(?:project|手绘|动画|同人|编曲|漫画|自作|风?arrange|"
        r"mv|pv|vocal|synthv|组曲|交响|华灯宴|jazz|sfm|无限螺旋)|"
        r"touhou|幻想乡|博丽灵梦|雾雨魔理沙|琪露诺", text
    ):
        return "东方同人"
    if channel in MUSIC_REPEAT_TIDS and re.search(
        r"(?:【|\[|「)(?:东方|東方)(?:[】\]」/|· ]|.{0,8}(?:钢琴|吉他|演奏))", text
    ):
        return "东方同人曲"
    return ""


def _creative_support(
    view: int, like_rate: float, coin_rate: float, fav_rate: float, quality: float
) -> float:
    """按平滑赞、币、藏率中最弱的一项连续放宽折扣，避免单项虚高。"""
    weakest = min(like_rate / 0.05, coin_rate / 0.01, fav_rate / 0.02)
    return (
        _smoothstep(view, OBSERVATION_VIEWS, 3500)
        * _smoothstep(weakest, 0.45, 1.0)
        * _smoothstep(quality, 0.65, 0.85)
    )


def _compress_score(raw: float) -> float:
    """85 分以上每原始分折算 0.75 分，达到 95 分后以相同初始斜率趋近 100。"""
    if raw <= SOFT_CAP_START:
        return raw
    scaled = SOFT_CAP_START + HIGH_SCORE_SLOPE * (raw - SOFT_CAP_START)
    if scaled <= TOP_SCORE_START:
        return scaled
    room = 100.0 - TOP_SCORE_START
    return 100.0 - room * math.exp(-(scaled - TOP_SCORE_START) / room)


def _select_comment(
    *,
    bvid: str,
    fallback: str,
    score: float,
    view: int,
    duration: int | None,
    controversial: bool,
    classic: bool,
    lifts: dict[str, float],
    like_lift: float,
    danmaku: float,
    breakout: float,
    creative_format: str,
    support: float,
) -> str:
    """先处理证据不足的情况，再从同量级表现突出的信号中选择简评。"""
    if view < OBSERVATION_VIEWS:
        return "样本还少，亚托莉再观察一下～"
    # 只在相同信号的文案之间选择，BV 号不参与打分。
    variant = zlib.crc32(bvid.encode("utf-8"))

    def pick(*texts: str) -> str:
        return texts[variant % len(texts)]

    if controversial:
        return pick("评论区好热闹，先看看大家怎么说～", "评论区挺热闹，亚托莉先去翻翻～")
    if score >= TOP_SCORE_START:
        return pick("高性能的亚托莉，郑重推荐！", "这期亚托莉想和你一起再看一遍！")
    if classic and score >= 70:
        return pick("这么多年前的作品，今天也值得看呢！", "好多年前的老片，来一起补课吧～")
    if creative_format and score >= 70 and support >= 0.5:
        if view < 50_000 and score >= 82:
            return pick(
                f"挖到宝了！这期{creative_format}值得收藏～",
                f"小众{creative_format}，这次可别错过啦！",
                f"这期{creative_format}，亚托莉想安利给你！",
            )
        if duration and duration < 60:
            return pick(
                f"{duration}秒的{creative_format}，再循环一次吧！",
                "短短一段，硬币和收藏都不少呢！",
            )
        if creative_format == "音MAD":
            return pick("音MAD时间！亚托莉想开循环啦～", "这支音MAD收到了好多硬币呢！")
        if creative_format in {"MMD", "3D创作"}:
            return pick("想暂停看看每个动作呢～", "这期的画面，亚托莉想慢慢看～")
        if creative_format.startswith("东方"):
            return pick("幻想乡来信！要一起拆开吗？", "今天去幻想乡逛一圈吧～")
        if creative_format in {"同人曲", "原创编曲"}:
            return pick("耳机准备好了吗？来听听这首～", "这首曲子，亚托莉先收藏啦！")
        return pick(f"这期{creative_format}，亚托莉先收藏啦！", "点赞、投币、收藏，大家都很捧场呢！")
    if view <= 50_000 and score >= 82:
        return "还没多少人看，亚托莉挖到宝了！"
    if duration and duration <= 60 and score >= 70:
        return "这么短也能收获这么多喜欢呀！"
    strongest = max(lifts, key=lifts.__getitem__)
    if score < 58:
        if lifts.get("favorite", 0.0) >= 1.0 and lifts["coin"] < 0.5:
            return pick("收藏不少，投币的手倒是很克制～", "收藏夹很忙，硬币罐倒是很安静呢。")
        if lifts.get("share", 0.0) >= 1.0 and like_lift < 0.7:
            return pick("分享挺积极，点赞倒是少了点。", "分享率挺亮眼，点赞率却不高呢。")
        if like_lift >= 1.0 and lifts["coin"] < 0.5:
            return pick("收到不少赞，硬币却没跟上呢。", "点赞挺踊跃，投币还在犹豫呀～")
        if lifts["coin"] >= 1.0 and like_lift < 0.7:
            return pick("赞不多，倒有一群人愿意投币呢！", "硬币的声音比点赞更响呀～")
        if view >= 1_000_000 and score < 45:
            return pick("看的人多，回应却有点少呢。", "播放量很亮眼，互动就安静多啦。")
        if score < 45 and max(like_lift, lifts[strongest]) < 0.5:
            return pick(
                "互动有点冷清，先看开头试试？",
                "大家看得挺安静，亚托莉先观望～",
                "回应还不多，挑感兴趣的部分看吧。",
                "赞和硬币都不多，先瞄一眼吧～",
            )
        if duration and duration <= 60:
            return pick("短短一条，喜欢这题材就点开吧～", "一分钟内，试试看合不合口味？")
        if duration and duration >= 1200:
            return pick("这期有点长，先挑一段看看吧。", "长视频呀，留点空闲再点开吧。")
        return pick(fallback, "这次让你的好奇心做主吧！", "先看一小段再决定吧～")

    if danmaku >= 3.5:
        return "弹幕好多，亚托莉要看花眼啦！"
    if breakout >= 2.0:
        return "播放量远超粉丝数，出圈啦！"

    if like_lift >= 2.0 and like_lift > 1.5 * lifts[strongest]:
        return pick("点赞键今天可忙坏啦！", "这么多人点赞，亚托莉也想看看！")
    if lifts[strongest] < 2.0:
        return fallback
    if strongest == "favorite":
        return pick(
            "收藏夹里要给它留个位子啦！",
            "这么多人收藏，记得回来重看哦～",
            "收藏键好忙，看来大家都想留着～",
            "又一条让收藏夹变胖的视频呢！",
        )
    if strongest == "share":
        return pick("原来大家看完都想分享呀！", "适合拉上朋友一起看呢～")
    return pick(
        "听，硬币落下的声音！",
        "大家的硬币都投到这里啦！",
        "投币这么踊跃，亚托莉也好奇啦！",
        "这么多硬币，亚托莉都数不过来啦！",
    )


def _compute_duration_factor(
    secs: int | None, category: str, deep: float, relief: float
) -> float:
    """短视频衰减系数：不足 2 分钟的视频按平滑曲线下调得分，未知或 >=120 秒不扣分。"""
    if not secs or secs >= FULL_DURATION_SECS:
        return 1.0
    # 短篇创作、循环音乐和深度认可较高的作品少扣分。
    discount = (1.0 - MIN_DURATION_FACTOR) * (1.0 - (secs / FULL_DURATION_SECS) ** 0.55)
    if category in {"music_repeat", "creative_acg"}:
        discount *= 0.75
    discount *= 1.0 - 0.35 * _smoothstep(deep, 0.60, 0.95)
    return 1.0 - discount * (1.0 - relief)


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
    pubdate: Any = None,
    bvid: str = "",
    title: str | None = None,
    description: str | None = None,
) -> VideoRecommendation:
    """按同量级互动、有效影响力和弹幕打分，再修正破圈、讨论、时长与荣誉。

    pubdate 为投稿时间（Unix 秒）。缺失时不推断年代。bvid 只用于稳定选择简评。
    title 与分区共同识别创作形式。营销估计与推荐分独立。
    """
    # 营销判断与创作形式独立，营销概率不参与评分。
    marketing = estimate_marketing(title, description)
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
    sample_weight = v / (v + PRIOR_VIEWS)

    if v == 0:
        grade, level, _, _, tier = _resolve_grade(0.0)
        return VideoRecommendation(
            score=0.0,
            marketing=marketing,
            grade=grade,
            level=level,
            label="暂未评分",
            comment="还没有播放数据，再等等吧～",
            tier=tier,
            honors=honor_labels,
            like_rate_text="0.0%",
            coin_rate_text="0.0%",
            controversial=False,
            category=category,
            breakdown={
                "scale": 0.0,
                "calibration": 0.0,
                "niche": 0.0,
                "like": 0.0,
                "deep": 0.0,
                "danmaku": 0.0,
                "breakout": 0.0,
                "controversy": 0.0,
                "honor": 0.0,
                "quality": 0.0,
                "duration_factor": 1.0,
            },
            details={"view": 0},
        )

    # 1. 量级与分区自适应基线
    decades = DECAY_STRENGTH * max(0.0, math.log10(v) - BASE_VIEW_LOG10)
    like_base = (
        BASE_LIKE_RATE
        * profile["like_mul"]
        * ((LIKE_SCALE_DECAY * profile["decay_boost"]) ** decades)
    )
    coin_base = BASE_COIN_RATE * profile["coin_mul"] * (COIN_SCALE_DECAY**decades)

    # 2. 贝叶斯平滑点赞与深度认可质量
    r_like = (l + PRIOR_VIEWS * PRIOR_LIKE_RATE) / (v + PRIOR_VIEWS)
    q_like_raw = _hill(r_like / like_base, half_point=0.70, power=1.45)

    r_coin = (c + PRIOR_VIEWS * PRIOR_COIN_RATE) / (v + PRIOR_VIEWS)
    # 只以播放为分母，避免点赞增加反而稀释投币得分。
    lifts = {"coin": r_coin / coin_base}
    q_coin = _hill(lifts["coin"], half_point=0.70, power=1.35)
    r_fav = 0.0
    if has_extra:
        fav_base = BASE_FAV_RATE * profile["fav_mul"] * (FAV_SCALE_DECAY**decades)
        share_base = BASE_SHARE_RATE * (SHARE_SCALE_DECAY**decades)
        q_fav = q_share = None
        if has_fav:
            r_fav = (f + PRIOR_VIEWS * PRIOR_FAV_RATE) / (v + PRIOR_VIEWS)
            lifts["favorite"] = r_fav / fav_base
            q_fav = _hill(lifts["favorite"], half_point=0.70, power=1.35)
        if has_share:
            r_share = (s + PRIOR_VIEWS * PRIOR_SHARE_RATE) / (v + PRIOR_VIEWS)
            lifts["share"] = r_share / share_base
            q_share = _hill(lifts["share"], half_point=0.70, power=1.20)
        if q_fav is not None and q_share is not None:
            q_collect = 0.60 * q_fav + 0.40 * q_share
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

    # 仅给已确认的老片设置点赞下限。点赞增长超过下限后自然接管。
    is_classic = 0 < _safe_non_negative_int(pubdate) < CLASSIC_CUTOFF
    q_like = max(q_like_raw, 0.85 * q_deep) if is_classic else q_like_raw
    early_classic_protected = q_like > q_like_raw
    s_like = LIKE_POINTS * q_like
    s_deep = DEEP_POINTS * q_deep
    q_overall = (s_like + s_deep) / (LIKE_POINTS + DEEP_POINTS)

    # 3. 影响力以有效样本积累为主，保留少量对数体量差异。
    eng_abs = l + 2.5 * c + 0.8 * f + 1.5 * s
    log_eng = math.log10(max(eng_abs, 10.0)) - 1.0
    p_eng = _hill(log_eng, half_point=1.95, power=1.60)
    raw_scale = 0.65 * _hill(v, 3500.0) + 0.35 * p_eng

    # 4. 样本少时逐渐引入弹幕和破圈奖励。
    s_danmaku = 0.0
    if d:
        dm_strength = _hill(d / v, half_point=0.0065, power=1.35)
        s_danmaku = DANMAKU_POINTS * dm_strength * q_overall**1.2 * sample_weight

    # 5. 播放/粉丝比与质量都连续变化，大号低触达且反馈弱时才扣分。
    s_breakout = 0.0
    reach = v / max(fol, 500) if fol else None
    if fol and reach is not None:
        exposure = _smoothstep(v, 500, 4000)
        if reach > 2.5:
            boost = _hill(math.log10(reach / 2.5), half_point=1.0, power=1.3)
            s_breakout = 3.5 * exposure * boost * _smoothstep(q_overall, 0.50, 0.85)
        elif reach < 0.25:
            audience = _smoothstep(fol, 50_000, 150_000)
            weak = 1.0 - _smoothstep(q_overall, 0.20, 0.50)
            s_breakout = -3.5 * exposure * audience * (1.0 - reach / 0.25) * weak

    # 6. 高评赞比只表示讨论密集，不推断情绪。播放量、评论数共同控制置信度。
    s_controversy = 0.0
    reply_ratio = r / max(l, 20) if r is not None else None
    if r and reply_ratio is not None:
        support = _smoothstep(v, 2000, 10_000) * _smoothstep(r, 30, 180)
        excess = _hill(reply_ratio - 0.20, half_point=0.35, power=1.2)
        weak = 1.0 - _smoothstep(q_overall, 0.27, 0.62)
        s_controversy = -10.0 * support * excess * weak
    controversial = s_controversy <= -3.5

    # 7. 经校准的质量同时决定口碑与影响力，原始互动仍用于讨论、破圈等修正。
    calibrated = _calibrate_quality(q_overall, category, sample_weight, s_controversy)
    calibration = (calibrated - q_overall) * (LIKE_POINTS + DEEP_POINTS)
    scale_gate = 0.05 + 0.95 * calibrated**1.60
    s_scale = SCALE_POINTS * raw_scale * scale_gate

    # 8. 给赞、币、藏都强的小众创作补偿部分影响力差额，万播至十万播逐渐退出。
    creative_format = _creative_format(tid, tname, title)
    support = _creative_support(v, r_like, r_coin, r_fav, q_overall)
    s_niche = 0.0
    if creative_format:
        scarcity = 1.0 - _smoothstep(math.log10(v), 4.0, 5.0)
        gap = min(MAX_NICHE_BONUS, (SCALE_POINTS - s_scale) * 0.5)
        s_niche = gap * support * scarcity

    # 9. 充分获得赞、币、藏的二创最多减半时长折扣，其他短片最多减免 20%。
    duration_secs = _safe_non_negative_int(duration) or None
    relief = support * (0.50 if creative_format else 0.20)
    dur_factor = _compute_duration_factor(duration_secs, category, q_deep, relief)
    base_total = max(
        0.0,
        s_scale + s_like + s_deep + calibration + s_niche
        + s_danmaku + s_breakout + s_controversy,
    )
    # 保留原荣誉相对权重，按样本量和原始口碑折算。
    honor_effective = s_honor * sample_weight * q_overall
    raw_score = base_total * dur_factor + honor_effective
    score = _compress_score(raw_score)
    score = round(min(99.9, max(0.0, score)), 1)

    grade, level, label, comment, tier = _resolve_grade(score)
    raw_like_pct = l / v * 100.0
    raw_coin_pct = c / v * 100.0

    if v < OBSERVATION_VIEWS:
        label = "暂估·观察中"
    elif controversial:
        label = "讨论活跃"
    comment = _select_comment(
        bvid=bvid,
        fallback=comment,
        score=score,
        view=v,
        duration=duration_secs,
        controversial=controversial,
        classic=is_classic,
        lifts=lifts,
        like_lift=r_like / like_base,
        danmaku=s_danmaku,
        breakout=s_breakout,
        creative_format=creative_format,
        support=support,
    )

    return VideoRecommendation(
        score=score,
        marketing=marketing,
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
            "calibration": round(calibration, 1),
            "niche": round(s_niche, 1),
            "like": round(s_like, 1),
            "deep": round(s_deep, 1),
            "danmaku": round(s_danmaku, 1),
            "breakout": round(s_breakout, 1),
            "controversy": round(s_controversy, 1),
            "honor": round(honor_effective, 1),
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
            "reach_ratio": round(reach, 2) if reach is not None else None,
            "reply_like_pct": (
                round(reply_ratio * 100.0, 2) if reply_ratio is not None else None
            ),
            "sample_weight_pct": round(sample_weight * 100.0, 1),
            "quality_pct": round(q_overall * 100.0, 1),
            "calibrated_pct": round(calibrated * 100.0, 1),
            "duration_secs": duration_secs,
            "creative_format": creative_format,
            "duration_relief": relief if dur_factor < 1.0 else 0.0,
            "base_total": round(base_total, 2),
            "honor_effective": round(honor_effective, 2),
            "raw_score": raw_score,
            "early_classic_protected": early_classic_protected,
        },
    )
