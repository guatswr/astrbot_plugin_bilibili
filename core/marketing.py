"""仅根据单条视频的文案估计营销号风格，不推断 UP 主身份。"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class MarketingEstimate:
    """启发式概率，未用人工标注样本校准。无有效证据时不输出数字。"""

    probability: float | None = None
    reasons: tuple[str, ...] = ()

    def format_line(self) -> str:
        if self.probability is None:
            return "营销号风格：线索不足，暂不估计"
        return (
            f"营销号风格：约 {self.probability:.0%}（规则估计，未校准）"
            f" · {'、'.join(self.reasons)}"
        )


def _normalize(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value[:3000]).lower()
    text = re.sub(r"https?://\S+", " ", text)
    return re.sub(r"[\s\u200b-\u200d\ufeff]+", "", text)


def estimate_marketing(
    title: str | None, description: str | None
) -> MarketingEstimate:
    """每类证据只计一次。账号体量、分区、互动率和视频时长均不参与。"""
    heading = _normalize(title)
    text = heading + "\n" + _normalize(description)
    # 引述营销话术的科普、反诈与二创容易误报，保守地不作推断。
    if re.search(r"反诈|防骗|骗局|揭露|揭秘套路|识破|营销号模仿|模仿营销号|反营销号|营销号体", heading):
        return MarketingEstimate()

    signals: dict[str, float] = {}
    if re.search(r"领券|优惠券|专属折扣|限时(?:优惠|秒杀|特价)|满\d+减\d+|返现|折扣码", text):
        signals["促销优惠"] = 1.5
    if re.search(r"到手价|券后|秒杀价|直降\d|捡漏价|\d+(?:\.\d+)?元(?:起|包邮|到手|抢)", text):
        signals["价格招徕"] = 1.2
    if re.search(r"点击.{0,8}(?:购买|下单|抢购)|购买链接|下单链接|立即下单|领券.{0,6}下单|"
                 r"复制.{0,8}口令|购物车.{0,5}(?:下单|抢购)|橱窗.{0,4}下单", text):
        signals["引导下单"] = 1.9
    if re.search(r"(?:私信|加微|加v|加微信|扫码|进群).{0,8}(?:咨询|领课|报价|领福利|赚钱|领取|免费领)|"
                 r"(?:免费领|咨询|报名).{0,6}(?:加微|加v|私信|扫码)", text):
        signals["引导咨询"] = 1.8
    if re.search(r"躺赚|稳赚不赔|零成本暴富|日入[0-9千百万元]+|保底月入|无门槛赚钱", text):
        signals["收益承诺"] = 1.6
    if re.search(r"震惊|万万没想到|全网都在|千万别划走|不看后悔|看完.{0,6}(?:惊呆|沉默|震惊)", heading):
        signals["夸张标题"] = 0.7
    if re.search(r"注意看.{0,8}(?:这个|眼前|男人|女人)|众所周知.{0,10}竟然|"
                 r"事情(?:到底|究竟)是怎么回事|这究竟是怎么回事|让我们一起来看看|"
                 r"这个(?:男人|女人)叫小[帅美]", text):
        signals["模板化解说"] = 1.0
    if re.search(r"(?:网友|全网|众人)(?:直呼|炸锅|沸腾|坐不住了|看傻了)|"
                 r"真相(?:竟然|令人|让人)|结局(?:竟然|让人|令人)|背后原因曝光", heading):
        signals["悬念炒作"] = 0.9
    if re.search(r"看到最后.{0,6}(?:惊喜|真相|答案)|评论区扣[1一]|点赞.{0,5}(?:解锁|看下集)|"
                 r"关注我.{0,5}(?:不迷路|带你了解)|转发.{0,5}(?:好运|发财)", text):
        signals["诱导互动"] = 0.9

    if not signals:
        return MarketingEstimate()
    # 启发式对数几率。单一特征最多给出较弱提示，多类证据相互印证才提高估计。
    log_odds = -3.0 + sum(signals.values())
    if len(signals) >= 3:
        log_odds += 0.7
    probability = min(0.95, 1.0 / (1.0 + math.exp(-log_odds)))
    return MarketingEstimate(round(probability, 3), tuple(signals))
