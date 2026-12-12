# -*- coding: utf-8 -*-
"""墙钟预算：每文件/每页开始前检查，超时只降级、绝不抛异常。"""
from __future__ import annotations

import time


class Deadline:
    def __init__(self, seconds: float):
        self.t0 = time.monotonic()
        self.limit = float(seconds or 0)
        self.credited = 0.0

    def credit(self, seconds: float) -> None:
        """把某段**不占本预算**的耗时（目前只有 OCR 兜底）加回预算。

        为什么需要它：OCR 有自己的硬预算（`--ocr-budget × --ocr-max-files`），
        如果它同时消耗整轮的交互预算，就会出现"OCR 跑完 → 整轮 deadline 已到 →
        所有问题被判 `skipped_deadline` 而弃权"这种**因加固而崩坏**的结果（本机实测踩到过）。
        把 OCR 的耗时加回预算，等于让 OCR 对交互预算是免费的，
        总时长上界仍是 `limit + ocr 预算上限`，依然有界。
        """
        try:
            self.credited += max(0.0, float(seconds))
        except (TypeError, ValueError):
            pass

    def remaining(self) -> float:
        if self.limit <= 0:
            return float("inf")
        return max(0.0, self.limit + self.credited - (time.monotonic() - self.t0))

    def expired(self) -> bool:
        return self.limit > 0 and self.remaining() <= 0

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def billable_elapsed(self) -> float:
        """扣除被 credit 掉的部分后的耗时（即真正花在"受预算约束工作"上的时间）。"""
        return max(0.0, self.elapsed() - self.credited)
