# -*- coding: utf-8 -*-
"""墙钟预算：每文件/每页开始前检查，超时只降级、绝不抛异常。"""
from __future__ import annotations

import time


class Deadline:
    def __init__(self, seconds: float):
        self.t0 = time.monotonic()
        self.limit = float(seconds or 0)

    def remaining(self) -> float:
        if self.limit <= 0:
            return float("inf")
        return max(0.0, self.limit - (time.monotonic() - self.t0))

    def expired(self) -> bool:
        return self.limit > 0 and self.remaining() <= 0

    def elapsed(self) -> float:
        return time.monotonic() - self.t0
