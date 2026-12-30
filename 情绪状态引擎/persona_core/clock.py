# -*- coding: utf-8 -*-
"""persona_core/clock.py —— 独立时间线程：按真实墙钟推进人格参数

职责：即使没人说话，也持续按真实经过的秒数推进：
  - 急性情绪脉冲衰减（羞 0.5h 快衰 / 悲伤 120h 慢衰）
  - 情景痕迹幂律遗忘（永不归零，不愉快效价消退更快）
  - 关系依恋按年慢衰、未消解冲突缓慢下降
  - 饱腹/精力/无聊/心情漂移

并发约定：
  - 与对话事件共用 PersonaCore.lock（可重入锁），单写者串行化，不并行写同一状态
  - API 网络调用不在这把锁内完成，因此本线程不会被模型延迟卡住
  - 按墙钟差值计算，不用「循环次数」计数：服务休眠/暂停/重启后一次补齐真实时间
"""
from __future__ import annotations

import threading
import time


class PersonaClock:
    def __init__(self, core, interval: float = 10.0, persist_interval: float = 30.0):
        self.core = core
        self.interval = max(1.0, float(interval))
        self.persist_interval = max(self.interval, float(persist_interval))
        self._stop = threading.Event()
        self._thread = None
        self._last_save = time.time()
        self.ticks = 0
        self.saves = 0
        self.errors = 0
        self.last_error = ""
        self.last_cost_ms = 0.0
        self.last_tick_at = 0.0
        self.started_at = 0.0

    def step(self, now: float | None = None, persist: bool | None = None) -> dict:
        """执行单次时间推进（可供测试直接调用，不启线程）。"""
        now = float(now if now is not None else time.time())
        t0 = time.perf_counter()
        with self.core.lock:
            res = self.core.tick(now)
            do_save = (now - self._last_save >= self.persist_interval) if persist is None else bool(persist)
            if do_save:
                self.core.save()
                self._last_save = now
                self.saves += 1
        self.ticks += 1
        self.last_cost_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        self.last_tick_at = now
        return res

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.step()
            except Exception as e:  # noqa: BLE001
                self.errors += 1
                self.last_error = f"{type(e).__name__}: {e}"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.started_at = time.time()
        self._last_save = self.started_at
        self._thread = threading.Thread(target=self._loop, name="persona-clock", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        try:
            self.core.save()
            self.saves += 1
        except Exception as e:  # noqa: BLE001
            self.errors += 1
            self.last_error = f"final save: {type(e).__name__}: {e}"

    def status(self) -> dict:
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "interval_sec": self.interval,
            "persist_interval_sec": self.persist_interval,
            "ticks": self.ticks,
            "saves": self.saves,
            "errors": self.errors,
            "last_error": self.last_error,
            "last_cost_ms": self.last_cost_ms,
            "last_tick_at": self.last_tick_at,
            "started_at": self.started_at,
        }
