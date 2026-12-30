# -*- coding: utf-8 -*-
"""test_v3.py —— V3 端到端自检：本地参数 / 时间线程 / 并发 / 重启恢复 / 记忆边界"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time

BRAIN_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(BRAIN_DIR, "..", ".."))
sys.path.insert(0, BRAIN_DIR)
import brain as brain_mod  # noqa: E402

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


def main():
    print("1) 全部参数在本地 JSON", flush=True)
    local_files = [
        "情绪状态引擎/persona_core/persona.json",
        "情绪状态引擎/persona_core/priority.json",
        "情绪状态引擎/emotion_system/psychology.json",
        "wallpaper_world/emotion_matrix.json",
        "wallpaper_world/llm_action_map.json",
        "digital-life/brain/brain_config.json",
    ]
    for rel in local_files:
        p = os.path.join(ROOT, rel)
        ok = os.path.isfile(p)
        if ok:
            try:
                json.load(open(p, "r", encoding="utf-8"))
            except Exception:
                ok = False
        check(rel, ok)

    fd, state = tempfile.mkstemp(prefix="v3_state_", suffix=".json")
    os.close(fd)
    os.remove(state)

    cfg = brain_mod.load_config()
    cfg["persona_core"]["state_path"] = state
    cfg["api"]["api_key"] = "mock-for-selftest"
    orig_call = brain_mod._call_openai_compatible
    brain_mod._call_openai_compatible = lambda api_cfg, messages, timeout=None: json.dumps(
        {"reply": "嗯，我在呢～"}, ensure_ascii=False)

    try:
        print("2) 时间线程 + 并发事件", flush=True)
        b = brain_mod.Brain(cfg)
        bridge = b.persona
        check("persona_bridge 已接线", bridge is not None, b.persona_error)
        cstat = bridge.start_clock(interval=1.0, persist_interval=1.0)
        check("时间线程已启动", cstat["running"])
        time.sleep(1.15)  # 让时间线程真实推进至少一次，与随后的对话线程重叠

        texts = ["我好喜欢你呀", "跳个舞吧", "今天好累", "你好呀", "招招手吧"]
        errs = []
        sources, expressions, voices = set(), set(), set()

        def worker(idx):
            try:
                for j in range(10):
                    r = b.reply(texts[(idx + j) % len(texts)],
                                context={"needs": {"satiety": 0.6, "energy": 0.7}, "schedule_act": "idle"})
                    if r.get("source") != "api":
                        errs.append(("source", r.get("source"), r.get("error")))
                    sources.add(str(r.get("rig_source") or ""))
                    expressions.add(str(r.get("expression") or ""))
                    voices.add(str(r.get("voice_emotion") or ""))
                    if not r.get("rig"):
                        errs.append(("empty rig", texts[(idx + j) % len(texts)]))
            except Exception as e:  # noqa: BLE001
                errs.append((idx, repr(e)))

        ths = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        t0 = time.perf_counter()
        for th in ths:
            th.start()
        for th in ths:
            th.join(timeout=30)
        elapsed = (time.perf_counter() - t0) * 1000.0
        cend = bridge.stop_clock()

        check("4线程×10轮并发零异常", not errs, errs[:3])
        check("40 轮全部计数", bridge.core.turn == 40, bridge.core.turn)
        check("状态文件原子可解析", isinstance(json.load(open(state, encoding="utf-8")).get("emotion"), dict))
        check("时间线程有 tick 记录", cend and cend["ticks"] >= 1, cend)
        check("rig 来源为内核裁决", all(s.startswith(("explicit", "emotion:", "modulate:", "veto:")) for s in sources if s), sources)
        check("显式指令产生 explicit 来源", "explicit" in sources, sources)
        check("四路字段非空", bool(expressions - {""}) and bool(voices - {""}), (expressions, voices))
        check("50 轮本地并发在 3 秒内", elapsed < 3000, f"{elapsed:.0f}ms")

        print("3) 服务重启恢复", flush=True)
        b2 = brain_mod.Brain(cfg)
        c2 = b2.persona.core
        check("重启后 turn 一致", c2.turn == bridge.core.turn, (c2.turn, bridge.core.turn))
        check("重启后关系与需求一致", abs(c2.relation["trust"] - bridge.core.relation["trust"]) < 1e-6)
        check("重启后情绪参数一致", abs(c2.emotion.effective(c2.emotion.params["羞"])
                                   - bridge.core.emotion.effective(bridge.core.emotion.params["羞"])) < 0.5)
        check("重启后短期上下文不跨进程（记忆框架未启用）", len(b2.history) == 0)

        print("4) 记忆边界", flush=True)
        for i in range(15):
            b2.reply(f"第{i}句测试", context={"needs": {}, "schedule_act": "idle"})
        check("短期上下文封顶 8 条消息", len(b2.history) == 8, len(b2.history))
        check("内核无长期对话记忆检索接口", not hasattr(c2, "recall") and not hasattr(b2, "memory"))
    finally:
        brain_mod._call_openai_compatible = orig_call
        try:
            os.remove(state)
        except OSError:
            pass

    print(f"\nV3 SELFTEST: {PASS} passed, {FAIL} failed", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
