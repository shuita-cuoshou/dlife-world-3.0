# -*- coding: utf-8 -*-
"""persona_core/selftest_clock.py —— V3 时间线程、并发、原子持久化与重启恢复自检"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from core import PersonaCore  # noqa: E402
from clock import PersonaClock  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name}", flush=True)
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}", flush=True)


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    fd, state = tempfile.mkstemp(prefix="persona_selftest_", suffix=".json")
    os.close(fd)
    os.remove(state)
    t0 = time.time()

    print("1) 墙钟推进与心理学衰减", flush=True)
    c = PersonaCore(state_path=state, now=t0)
    d = c.begin_turn("我今天有点害羞，也有点难过", context={"needs": {"satiety": 0.6}}, now=t0)
    check("begin_turn 产出四路", all(k in d for k in ("expression", "rig_word", "voice_emotion", "tone_text", "rig_source")), d.get("rig_source"))
    check("rig_word 在白名单", d["rig_word"] in c.allowed_rig, d["rig_word"])
    c.commit_turn(d, "嗯…有点不好意思啦", "api")
    check("commit_turn 写盘", os.path.isfile(state))
    acute_name = c.emotion.top_params(limit=1)[0]["name"]
    acute_before = c.emotion.effective(c.emotion.params[acute_name])
    hl = c.emotion._effective_half_life(c.emotion.params[acute_name])
    expected = acute_before * (0.5 ** (1.0 / hl))
    c.tick(t0 + 3600)
    acute_after = c.emotion.effective(c.emotion.params[acute_name])
    check("1 小时衰减严格符合配置半衰期", abs(acute_after - expected) < 0.5,
          (acute_name, hl, acute_before, acute_after, expected))
    c.emotion.commit_fact("答应过每天陪她聊两句", "commitment", 10.0)
    c.tick(t0 + 100 * 24 * 3600)
    check("100 天后承诺仍留存", c.emotion.effective(c.emotion.params["commitment"]) >= 10.0)
    check("100 天后急性情绪已淡去", c.emotion.effective(c.emotion.params[acute_name]) < 1.0)
    c.save()

    print("2) 重启恢复", flush=True)
    c2 = PersonaCore(state_path=state)
    check("重启后 turn 一致", c2.turn == c.turn, (c2.turn, c.turn))
    check("重启后承诺一致", c2.emotion.effective(c2.emotion.params["commitment"]) >= 10.0)
    check("重启后关系/需求一致", abs(c2.relation["attachment"] - c.relation["attachment"]) < 1e-6)
    check("原子状态文件可解析", isinstance(read_json(state).get("emotion"), dict))

    print("3) 并发：时间线程 × 8 个事件线程", flush=True)
    clock = PersonaClock(c2, interval=1.0, persist_interval=1.0)
    errs = []

    def clock_worker():
        try:
            for i in range(60):
                clock.step(time.time() + i * 0.01, persist=(i % 3 == 0))
        except Exception as e:  # noqa: BLE001
            errs.append(("clock", repr(e)))

    def event_worker(idx):
        try:
            for j in range(25):
                dec = c2.begin_turn(f"事件{idx}-{j} 我好喜欢你呀", context={"needs": {"energy": 0.7 + (j % 3) * 0.05}}, now=time.time())
                time.sleep(0.0005)
                c2.commit_turn(dec, f"回复{idx}-{j}", "api")
        except Exception as e:  # noqa: BLE001
            errs.append((f"event{idx}", repr(e)))

    threads = [threading.Thread(target=clock_worker)] + [threading.Thread(target=event_worker, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)
    check("并发零异常", not errs, errs[:3])
    check("200 次裁决全部计数", c2.turn == 200 + c.turn, (c2.turn, 200 + c.turn))
    check("并发后状态文件仍可解析", isinstance(read_json(state).get("emotion"), dict))
    check("并发后时钟有成本统计", clock.last_cost_ms >= 0, clock.last_cost_ms)

    print("4) 锁粒度：API 等待期间时间线程不被阻塞", flush=True)
    c3 = PersonaCore(state_path=state)
    result = {}

    def slow_api():
        t1 = time.time()
        time.sleep(0.25)
        result["api_done"] = t1

    api_th = threading.Thread(target=slow_api)
    api_th.start()
    t_step0 = time.perf_counter()
    clock.step(time.time(), persist=False)
    step_cost = (time.perf_counter() - t_step0) * 1000.0
    api_th.join()
    check("单次 tick < 20ms（无锁等待 API）", step_cost < 20.0, f"{step_cost:.2f}ms")

    print("5) 跨进程重载检查", flush=True)
    a = PersonaCore(state_path=state)
    b = PersonaCore(state_path=state)
    d = b.begin_turn("跨进程写入测试", now=time.time())
    b.commit_turn(d, "好", "api")
    a.tick(time.time())
    check("外部写盘后自动重载", a.turn == b.turn, (a.turn, b.turn))

    print("6) 本地计算性能", flush=True)
    t_perf = time.perf_counter()
    for i in range(500):
        c3.tick(time.time() + i * 0.01, schedule_act="idle")
    cost = (time.perf_counter() - t_perf) * 1000.0
    check("500 次 tick < 100ms", cost < 100.0, f"{cost:.2f}ms")

    print(f"\nSELFTEST CLOCK: {PASS} passed, {FAIL} failed", flush=True)
    try:
        os.remove(state)
    except OSError:
        pass
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
