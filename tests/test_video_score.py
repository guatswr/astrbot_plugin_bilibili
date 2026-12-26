import sys
from pathlib import Path
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_bilibili.core.video_score import (
    QUALITY_QUANTILES,
    VideoRecommendation,
    _calibrate_quality,
    _compress_score,
    evaluate_video_recommendation,
    extract_video_honors,
)


class VideoScoreTests(TestCase):
    def test_low_view_video_is_smoothed_against_inflated_ratios(self) -> None:
        fresh = evaluate_video_recommendation(view=50, like=20, coin=10)
        self.assertLess(fresh.score, 65.0)
        self.assertIn(fresh.grade, {"C", "B"})

    def test_clickbait_scores_lower_than_quality_and_masterpiece(self) -> None:
        clickbait = evaluate_video_recommendation(view=100_000, like=800, coin=60)
        daily = evaluate_video_recommendation(view=30_000, like=1_350, coin=240)
        quality = evaluate_video_recommendation(view=120_000, like=8_400, coin=2_400)
        gem = evaluate_video_recommendation(view=20_000, like=3_000, coin=1_500)
        masterpiece = evaluate_video_recommendation(
            view=2_000_000,
            like=240_000,
            coin=140_000,
            honors=[
                {"type": 2, "desc": "第280期每周必看"},
                {"type": 3, "desc": "全站排行榜最高第3名"},
            ],
        )

        self.assertLess(clickbait.score, daily.score)
        self.assertLess(daily.score, quality.score)
        self.assertLess(quality.score, gem.score)
        self.assertLess(gem.score, masterpiece.score)
        self.assertEqual(clickbait.grade, "D")
        self.assertEqual(clickbait.level, 5)
        self.assertEqual(quality.grade, "S")
        self.assertEqual(masterpiece.grade, "S+")
        self.assertEqual(masterpiece.level, 1)
        self.assertLessEqual(masterpiece.score, 99.9)

    def test_honors_boost_score_with_cap_and_deduplication(self) -> None:
        base = evaluate_video_recommendation(view=200_000, like=12_000, coin=4_000)
        with_hot = evaluate_video_recommendation(
            view=200_000, like=12_000, coin=4_000, honors=["热门", "热门"]
        )
        with_hall = evaluate_video_recommendation(
            view=200_000,
            like=12_000,
            coin=4_000,
            honors=["入站必刷", "第100期每周必看", "全站排行榜最高第1名"],
        )

        self.assertGreater(with_hot.score, base.score)
        self.assertGreater(with_hall.score, with_hot.score)
        self.assertEqual(with_hot.honors, ["热门"])
        self.assertLessEqual(with_hall.details["honor_effective"], 4.0)
        single = evaluate_video_recommendation(200_000, 12_000, 4_000, ["入站必刷"])
        self.assertEqual(single.score, with_hall.score)

    def test_short_duration_penalizes_score_smoothly(self) -> None:
        short_10s = evaluate_video_recommendation(
            view=300_000, like=36_000, coin=18_000, duration=10
        )
        short_45s = evaluate_video_recommendation(
            view=300_000, like=36_000, coin=18_000, duration=45
        )
        full_180s = evaluate_video_recommendation(
            view=300_000, like=36_000, coin=18_000, duration=180
        )
        unknown = evaluate_video_recommendation(
            view=300_000, like=36_000, coin=18_000, duration=None
        )

        self.assertLess(short_10s.score, short_45s.score)
        self.assertLess(short_45s.score, full_180s.score)
        self.assertEqual(full_180s.score, unknown.score)
        self.assertEqual(full_180s.breakdown["duration_factor"], 1.0)
        self.assertTrue(0.72 < short_10s.breakdown["duration_factor"] < 0.90)
        music = evaluate_video_recommendation(300_000, 36_000, 18_000, duration=10, tid=3)
        self.assertGreater(
            music.breakdown["duration_factor"], short_10s.breakdown["duration_factor"]
        )

    def test_mega_view_classic_accounts_for_rate_dilution_and_collection(self) -> None:
        bad_apple = evaluate_video_recommendation(
            view=9_709_957,
            like=339_957,
            coin=57_161,
            favorite=300_669,
            share=56_526,
            duration=233,
        )
        bad_apple_basic = evaluate_video_recommendation(
            view=9_709_957,
            like=339_957,
            coin=57_161,
            duration=233,
        )
        mega_moderate = evaluate_video_recommendation(
            view=9_000_000,
            like=150_000,
            coin=20_000,
            favorite=100_000,
            share=15_000,
            duration=300,
        )

        self.assertGreaterEqual(bad_apple.score, 82.0)
        self.assertEqual(bad_apple.level, 1)
        self.assertGreaterEqual(bad_apple_basic.score, 75.0)
        self.assertLessEqual(bad_apple_basic.level, 2)
        self.assertGreaterEqual(mega_moderate.score, 65.0)
        self.assertLessEqual(mega_moderate.level, 3)

    def test_mega_view_clickbait_is_still_penalized(self) -> None:
        clickbait_1m = evaluate_video_recommendation(
            view=1_000_000,
            like=8_000,
            coin=500,
            favorite=2_000,
            share=500,
            duration=300,
        )
        clickbait_10m = evaluate_video_recommendation(
            view=10_000_000,
            like=30_000,
            coin=1_000,
            favorite=5_000,
            share=1_000,
            duration=300,
        )

        self.assertLess(clickbait_1m.score, 40.0)
        self.assertEqual(clickbait_1m.level, 5)
        self.assertLess(clickbait_10m.score, 30.0)
        self.assertEqual(clickbait_10m.level, 5)

    def test_collection_heavy_video_benefits_from_favorites(self) -> None:
        low_fav = evaluate_video_recommendation(
            view=50_000, like=2_000, coin=300, favorite=200, share=50, duration=400
        )
        high_fav = evaluate_video_recommendation(
            view=50_000, like=2_000, coin=300, favorite=3_000, share=400, duration=400
        )
        self.assertGreater(high_fav.score, low_fav.score + 8.0)

    def test_zero_view_returns_zero_score(self) -> None:
        empty = evaluate_video_recommendation(view=0, like=0, coin=0)
        self.assertEqual(empty.score, 0.0)
        self.assertEqual(empty.level, 5)

    def test_controversy_detection_penalizes_ragebait_without_flagging_landmarks(
        self,
    ) -> None:
        ragebait = evaluate_video_recommendation(
            view=200_000,
            like=2_500,
            coin=120,
            favorite=400,
            share=800,
            reply=3_200,
            danmaku=2_000,
            duration=300,
        )
        landmark = evaluate_video_recommendation(
            view=16_742_478,
            like=752_777,
            coin=273_223,
            favorite=696_336,
            share=147_243,
            reply=657_157,
            danmaku=197_075,
            tid=47,
            duration=219,
        )

        self.assertTrue(ragebait.controversial)
        self.assertEqual(ragebait.label, "讨论活跃")
        self.assertIn("评论区", ragebait.comment)
        self.assertLess(ragebait.breakdown["controversy"], -3.5)
        self.assertLess(ragebait.score, 30.0)

        self.assertFalse(landmark.controversial)
        self.assertEqual(landmark.breakdown["controversy"], 0.0)
        self.assertGreaterEqual(landmark.score, 82.0)

    def test_breakout_and_big_creator_flop_adjustments(self) -> None:
        small_up_hit = evaluate_video_recommendation(
            view=80_000,
            like=5_200,
            coin=1_600,
            favorite=3_200,
            share=600,
            follower=2_000,
            tid=201,
            duration=480,
        )
        same_video_big_up = evaluate_video_recommendation(
            view=80_000,
            like=5_200,
            coin=1_600,
            favorite=3_200,
            share=600,
            follower=500_000,
            tid=201,
            duration=480,
        )
        big_up_flop = evaluate_video_recommendation(
            view=80_000,
            like=1_200,
            coin=150,
            favorite=300,
            share=60,
            follower=2_000_000,
            duration=300,
        )

        self.assertGreater(small_up_hit.breakdown["breakout"], 1.0)
        self.assertEqual(same_video_big_up.breakdown["breakout"], 0.0)
        self.assertGreater(small_up_hit.score, same_video_big_up.score)
        self.assertLess(big_up_flop.breakdown["breakout"], 0.0)

    def test_pre_2018_classic_and_danmaku_positive_only_bonus(self) -> None:
        old_classic = evaluate_video_recommendation(
            view=9_146_188,
            like=119_583,
            coin=225_799,
            favorite=248_576,
            share=37_686,
            reply=21_810,
            danmaku=121_697,
            tid=126,
            pubdate=1_300_000_000,
            duration=344,
        )
        quiet = evaluate_video_recommendation(
            view=50_000, like=4_000, coin=1_000, favorite=1_500, danmaku=0, duration=300
        )
        lively = evaluate_video_recommendation(
            view=50_000,
            like=4_000,
            coin=1_000,
            favorite=1_500,
            danmaku=600,
            duration=300,
        )

        self.assertEqual(old_classic.category, "music_repeat")
        self.assertGreaterEqual(old_classic.score, 82.0)
        self.assertEqual(quiet.breakdown["danmaku"], 0.0)
        self.assertGreater(lively.breakdown["danmaku"], 1.5)
        self.assertGreater(lively.score, quiet.score)

    def test_format_detail_includes_breakdown_and_formula(self) -> None:
        rec = evaluate_video_recommendation(
            view=9_710_053,
            like=339_963,
            coin=57_163,
            favorite=300_668,
            share=56_528,
            reply=17_495,
            danmaku=15_600,
            follower=8_284,
            tid=193,
            duration=233,
        )
        detail = rec.format_detail()
        summary = rec.format_summary()
        self.assertEqual(summary, "1级 86.8分｜播放量远超粉丝数，出圈啦！")
        self.assertIn("亚托莉推荐力 · 算法明细", detail)
        self.assertIn("音乐/循环向", detail)
        self.assertIn("【基础分项】", detail)
        self.assertIn("【修正维度】", detail)
        self.assertIn("【汇总计算】", detail)
        self.assertIn("86.8", detail)
        self.assertIn("分区分位校准", detail)
        self.assertIn("85 分以上分段压缩", detail)
        self.assertIn("实测数据权重", detail)
        for maximum in ("25.0", "30.0", "40.0", "5.0"):
            self.assertIn(f" / {maximum}", detail)

        zero_detail = evaluate_video_recommendation(view=0, like=0, coin=0).format_detail()
        self.assertIn("有效播放量为 0", zero_detail)

    def test_only_verified_early_videos_get_like_protection(self) -> None:
        stats = dict(view=100_000, like=999, coin=550, favorite=1000, share=300)
        classic = evaluate_video_recommendation(**stats, pubdate=1_514_735_999)
        self.assertTrue(classic.details["early_classic_protected"])
        for date in (None, 0, "invalid", 1_514_736_000, 1_700_000_000):
            recent = evaluate_video_recommendation(**stats, pubdate=date)
            self.assertFalse(recent.details["early_classic_protected"])
            self.assertLess(recent.score, classic.score)

    def test_positive_feedback_never_lowers_score(self) -> None:
        for date in (None, 1_300_000_000):
            stats = dict(view=100_000, like=1000, coin=550, favorite=1100, share=300,
                         reply=500, follower=500, duration=30, pubdate=date)
            for key in ("like", "coin", "favorite", "share", "danmaku"):
                values = [0, 1, 300, 549, 550, 551, 999, 1000, 1001, 1100, 1101, 5000]
                scores = [
                    evaluate_video_recommendation(**{**stats, key: n}).score
                    for n in values
                ]
                self.assertEqual(scores, sorted(scores), (date, key))

    def test_feedback_boundaries_are_smooth(self) -> None:
        for date in (None, 1_300_000_000):
            scores = [
                evaluate_video_recommendation(
                    100_000, likes, 550, favorite=1000, share=300, pubdate=date
                ).score
                for likes in (999, 1000)
            ]
            self.assertTrue(0 <= scores[1] - scores[0] < 0.2)
        scores = [
            evaluate_video_recommendation(
                v, 50, 5, favorite=10, share=5, reply=r
            ).score
            for v in (4999, 5000) for r in (79, 80)
        ]
        self.assertLess(max(scores) - min(scores), 0.3)

    def test_gem_can_beat_popular_video_and_scale_gap_is_limited(self) -> None:
        gem = evaluate_video_recommendation(30_000, 5000, 2000, favorite=3000, share=300)
        self.assertIn("挖到宝", gem.comment)
        scores = [
            evaluate_video_recommendation(
                v, v // 25, v // 100, favorite=v // 50, share=v // 250
            ).score
            for v in (10_000, 10_000_000)
        ]
        self.assertGreater(gem.score, max(scores))
        self.assertTrue(0 < scores[1] - scores[0] < 22)

    def test_observation_avoids_negative_verdict(self) -> None:
        for v in (0, 1, 50, 999):
            result = evaluate_video_recommendation(v, 0, 0)
            self.assertTrue(result.format_summary().startswith("观察中｜"))
            self.assertNotIn("谨慎食用", result.format_detail())
            self.assertNotIn("不太划算", result.comment)

    def test_comment_uses_strongest_signal_and_stable_bvid(self) -> None:
        for coin, favorite, share, word in (
            (3000, 800, 400, "硬币"),
            (500, 8000, 100, "收藏"),
            (500, 800, 4000, "分享"),
        ):
            stats = dict(view=100_000, like=4000, coin=coin, favorite=favorite, share=share)
            first = evaluate_video_recommendation(**stats, bvid="BVtest4")
            again = evaluate_video_recommendation(**stats, bvid="BVtest4")
            other = evaluate_video_recommendation(**stats, bvid="BVtest1")
            self.assertIn(word, first.comment)
            self.assertEqual(first.comment, again.comment)
            self.assertNotEqual(first.comment, other.comment)
            self.assertEqual(first.score, other.score)

    def test_short_video_details_and_comment_match_score(self) -> None:
        rec = evaluate_video_recommendation(
            100_000, 8000, 2000, favorite=4000, share=800, duration=30
        )
        self.assertIn("短", rec.comment)
        detail = rec.format_detail()
        self.assertIn(f"× 时长 {rec.breakdown['duration_factor']:.3f}", detail)
        self.assertIn(f"→ {rec.score:.1f} 分", detail)

    def test_classic_and_lively_video_comments(self) -> None:
        stats = dict(view=100_000, like=8000, coin=2000, favorite=4000, share=800)
        classic = evaluate_video_recommendation(**stats, pubdate=1_300_000_000)
        lively = evaluate_video_recommendation(**stats, danmaku=4000)
        self.assertIn("年前", classic.comment)
        self.assertIn("弹幕", lively.comment)

    def test_calibration_is_bounded_continuous_and_monotone(self) -> None:
        for category, anchors in QUALITY_QUANTILES.items():
            self.assertEqual(sorted(set(anchors)), list(anchors))
            self.assertLess(anchors[-1], 0.90)
            for weight, penalty in ((1.0, 0.0), (0.5, -2.5), (1.0, -6.0)):
                values = [
                    _calibrate_quality(i / 1000, category, weight, penalty)
                    for i in range(1001)
                ]
                self.assertEqual(values[0], 0)
                self.assertEqual(values[-1], 1)
                self.assertEqual(values, sorted(values))
                self.assertLess(max(b - a for a, b in zip(values, values[1:])), 0.004)
            self.assertEqual(_calibrate_quality(0.4, category, 0.0, 0.0), 0.4)
            self.assertEqual(_calibrate_quality(0.4, category, 1.0, -5.0), 0.4)

    def test_calibration_explains_the_full_change_in_subtotal(self) -> None:
        result = evaluate_video_recommendation(
            100_000, 1200, 100, favorite=600, share=100, danmaku=250, follower=8000
        )
        parts = result.breakdown
        self.assertGreater(parts["calibration"], 0)
        self.assertEqual(result.grade, "C")
        total = sum(parts[k] for k in (
            "like", "deep", "scale", "calibration", "danmaku", "breakout", "controversy"
        ))
        self.assertAlmostEqual(result.details["base_total"], total, delta=0.35)

    def test_lower_grade_comment_explains_the_strongest_signal(self) -> None:
        for likes, favorites, shares, word in (
            (1500, 1200, 100, "收藏"),
            (4000, 100, 50, "赞"),
            (400, 50, 500, "分享"),
        ):
            rec = evaluate_video_recommendation(
                100_000, likes, 50, favorite=favorites, share=shares, bvid="BVtest"
            )
            self.assertLess(rec.score, 58)
            self.assertIn(word, rec.comment)
            self.assertIn(rec.comment, rec.format_summary())
            self.assertEqual(rec.comment, rec.to_dict()["comment"])

    def test_cross_category_creations_need_support_and_do_not_stack(self) -> None:
        stats = dict(
            view=10_000, like=1300, coin=330, favorite=800, share=170,
            tid=59, duration=20, bvid="BVtest",
        )
        plain = evaluate_video_recommendation(**stats, title="东方卫视")
        self.assertEqual(plain.breakdown["niche"], 0.0)
        for title, kind in (
            ("【東方ＭＭＤ】星光", "MMD"),
            ("【音 MAD】星光", "音MAD"),
            ("【东方Project】手书", "手书"),
            ("【东方|钢琴】星光", "东方同人曲"),
            ("【原创编曲】夜", "原创编曲"),
        ):
            rec = evaluate_video_recommendation(**stats, title=title)
            self.assertEqual(rec.category, plain.category)
            self.assertEqual(rec.details["creative_format"], kind)
            self.assertIn(kind, rec.comment)
            self.assertGreater(rec.score, plain.score)
            self.assertEqual(rec.breakdown["niche"], 4.0)
            self.assertEqual(rec.details["duration_relief"], 0.5)
            self.assertIn("小众补偿 +4.0", rec.format_detail())
            self.assertIn("50%", rec.format_detail())
        for options in (dict(coin=0), dict(favorite=None), dict(like=0), dict(view=900)):
            args = {**stats, **options}
            rec = evaluate_video_recommendation(**args, title="【东方MMD】手书")
            self.assertEqual(rec.breakdown["niche"], 0.0)
            self.assertEqual(rec.details["duration_relief"], 0.0)
            self.assertEqual(rec.score, evaluate_video_recommendation(**args).score)

    def test_creative_bonus_fades_with_exposure_and_preserves_duration_order(self) -> None:
        def video(views: int, seconds: int) -> VideoRecommendation:
            return evaluate_video_recommendation(
                views, views // 8, views // 30, tid=26, duration=seconds,
                favorite=views // 12, share=views // 60,
            )

        bonuses = [video(v, 60).breakdown["niche"] for v in (10_000, 30_000, 100_000)]
        self.assertTrue(bonuses[0] > bonuses[1] > bonuses[2] == 0.0)
        videos = [video(10_000, t) for t in (5, 30, 59, 60, 119, 120, 180)]
        self.assertEqual([v.score for v in videos], sorted(v.score for v in videos))
        self.assertEqual(videos[-1].details["duration_relief"], 0.0)
        self.assertEqual(videos[-1].score, videos[-2].score)
        for v in (1000, 3500, 10_000, 100_000):
            self.assertLess(abs(video(v + 1, 30).score - video(v, 30).score), 0.3)

    def test_high_score_curve_is_continuous_and_preserves_top_order(self) -> None:
        self.assertEqual(_compress_score(85), 85.0)
        self.assertAlmostEqual(_compress_score(85 + 10 / 0.75), 95.0)
        self.assertGreater(_compress_score(99), 95.0)
        points = [_compress_score(i / 100) for i in range(8400, 10801)]
        self.assertTrue(all(0 < b - a < 0.011 for a, b in zip(points, points[1:])))
        self.assertLess(points[-1], 100.0)

    def test_marketing_is_a_separate_content_estimate(self) -> None:
        stats = dict(view=5000, like=400, coin=100, favorite=90, share=40, tid=26)
        base = evaluate_video_recommendation(**stats)
        promo = evaluate_video_recommendation(
            **stats, title="限时优惠！券后价39元", description="点击链接立即下单"
        )
        self.assertEqual((promo.score, promo.comment), (base.score, base.comment))
        self.assertEqual(promo.breakdown, base.breakdown)
        self.assertGreaterEqual(promo.marketing.probability, 0.65)
        self.assertIn("引导下单", promo.to_dict()["marketing_reasons"])
        self.assertEqual(promo.marketing.probability, promo.to_dict()["marketing_probability"])
        self.assertIn("未校准", promo.format_detail())
        self.assertNotIn("39元", promo.format_detail())

    def test_marketing_does_not_punish_credits_or_low_views(self) -> None:
        for title, desc in (
            (None, None),
            ("【东方ＭＭＤ】配布", "模型借物表，动作来源 https://example.com/领券"),
            ("【音MAD】合作", "求三连，禁止转载。商务合作请联系邮箱"),
            ("反诈提醒，躺赚骗局", "进群领取返现，立即下单"),
        ):
            rec = evaluate_video_recommendation(40, 0, 0, title=title, description=desc)
            self.assertIsNone(rec.marketing.probability)
            self.assertIn("线索不足", rec.format_detail())

    def test_marketing_deduplicates_and_requires_multiple_signals(self) -> None:
        one = evaluate_video_recommendation(0, 0, 0, title="领券")
        repeats = evaluate_video_recommendation(5000, 80, 3, title="领 券" * 10)
        self.assertEqual(one.marketing, repeats.marketing)
        self.assertLess(one.marketing.probability, 0.65)
        self.assertIn("促销优惠", one.format_detail())
        templated = evaluate_video_recommendation(
            80_000, 400, 2, title="震惊！网友直呼不可能",
            description="注意看这个男人，关注我不迷路",
        )
        self.assertGreater(templated.marketing.probability, 0.65)

    def test_extract_video_honors_handles_missing_and_invalid_shapes(self) -> None:
        self.assertEqual(extract_video_honors(None), [])
        self.assertEqual(extract_video_honors({}), [])
        self.assertEqual(extract_video_honors({"honor_reply": None}), [])
        self.assertEqual(
            extract_video_honors(
                {
                    "honor_reply": {
                        "honor": [
                            {"type": 4, "desc": "热门"},
                            {"type": 4, "desc": "热门"},
                            {"type": 2, "desc": "第280期每周必看"},
                            {"type": 1, "desc": ""},
                            "invalid",
                        ]
                    }
                }
            ),
            [
                {"type": 4, "desc": "热门"},
                {"type": 2, "desc": "第280期每周必看"},
            ],
        )
