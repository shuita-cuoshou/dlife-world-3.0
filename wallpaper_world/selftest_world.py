# -*- coding: utf-8 -*-
"""selftest_world.py —— 世界模拟器逻辑自测（独立进程、临时存档，不动线上 world_state.json）

用可拨动的假时钟跑一遍她的一天：午饭吃白饭 → 走到书桌干活 → 深夜回沙发睡觉 → 下午听唱片 →
 饿了自己找饭 → 互动回话 → 重启后续档。验证“她是真的在世界里过日子”，而不是循环动画。
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import world_sim as ws  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   | {detail}"))


def main():
    tmp = tempfile.mkdtemp(prefix="dlife_world_test_")
    ws.STATE_PATH = os.path.join(tmp, "world_state.json")
    ws.SCHEDULE_PATH = os.path.join(tmp, "no_schedule.json")
    holder = {"t": 1797940000.0, "clock": 11 * 60 + 40}
    real_time = time.time
    ws.time.time = lambda: holder["t"]
    ws.local_clock = lambda: (holder["clock"], "2026-12-22")

    def run(w, seconds, step=0.5):
        n = int(seconds / step)
        for _ in range(n):
            holder["t"] += step
            w.tick(step)

    w = ws.World(reset=True)
    s = w.public_state()
    check("初始：日程 11:40 在饭盆前准备吃午饭", s["pet"]["zone"] == "bowl" and s["pet"]["act"] == "eat", s["pet"])
    check("初始：天气/时钟/存档字段齐全", "weather" in s and s["clock_min"] == 700 and os.path.exists(ws.STATE_PATH))

    # 1) 午饭：吃白饭
    sat0 = s["needs"]["satiety"]
    run(w, 2.0)
    s = w.public_state()
    check("午饭：satiety 上升（+0.5）", s["needs"]["satiety"] > sat0 + 0.3, (sat0, s["needs"]["satiety"]))
    check("午饭：吃完后饭盆空了，并记录日志", s["objects"]["bowl_full"] is False and any("白饭" in m["text"] for m in s["memory"]), s["memory"][-3:])

    # 2) 14:10 书桌时间：从饭盆走到书桌（1780 → 470）
    holder["clock"] = 14 * 60 + 10
    run(w, 1.0)
    s = w.public_state()
    check("去书桌：开始走路（clip walk，facing=-1）", s["pet"]["clip"] == "walk" and s["pet"]["facing"] == -1, s["pet"])
    run(w, 7.0)
    s = w.public_state()
    check("到书桌：zone=desk 且 clip=work", s["pet"]["zone"] == "desk" and s["pet"]["act"] == "work" and s["pet"]["clip"] == "work", s["pet"])
    check("到书桌：台灯亮、唱片机停", s["objects"]["lamp_on"] is True and s["objects"]["record_playing"] is False, s["objects"])

    # 3) 23:00 睡觉
    holder["clock"] = 22 * 60 + 55
    run(w, 16.0)
    s = w.public_state()
    check("睡觉：22:55 已回沙发睡着（sleep_loop）", s["pet"]["zone"] == "sofa" and s["pet"]["act"] == "sleep" and s["pet"]["clip"] == "sleep_loop", s["pet"])
    check("睡觉：台灯关、唱片停", s["objects"]["lamp_on"] is False and s["objects"]["record_playing"] is False, s["objects"])

    # 4) 16:40 听唱片（第二天下午的日程）
    holder["clock"] = 16 * 60 + 40
    run(w, 1.0)
    s = w.public_state()
    check("16:40 听唱片：唱片机开始转（record_playing）或正在走过去", (s["pet"]["target_x"] == ws.ZONES["sofa"]["x"]) or s["objects"]["record_playing"], s["pet"])
    run(w, 5.0)
    s = w.public_state()
    check("到沙发：clip=dance 且 record_playing=True", s["objects"]["record_playing"] is True and s["pet"]["clip"] == "dance", (s["pet"], s["objects"]))

    # 5) 饿了自动找饭：设 satiety=0.1，回到书桌时间
    holder["clock"] = 14 * 60 + 10
    s = w.public_state()
    s["objects"]["bowl_full"] = True
    s["objects"]["bowl_refill_at"] = 0.0
    with w.lock:
        w.state["needs"]["satiety"] = 0.10
        w.state["objects"]["bowl_full"] = True
        w.state["pet"]["x"] = ws.ZONES["desk"]["x"]
        w.state["pet"]["target_x"] = ws.ZONES["desk"]["x"]
    run(w, 8.0)
    s = w.public_state()
    check("饿了：放下书桌的活，跑去饭盆吃饭并把饭吃完",
          s["pet"]["zone"] == "bowl" and s["needs"]["satiety"] > 0.4, (s["pet"]["zone"], s["needs"]["satiety"]))

    # 6) 互动：大模型给什么 rig 就做什么动作（本地不再做关键词/台词推断）
    class FakeBrain:
        def reply(self, text):
            return {"reply": "辛苦啦，先喝口水。", "mood": "calm", "action": "talk", "rig": "wave",
                    "source": "api", "latency_ms": 1}

    w.brain = FakeBrain()
    r = w.interact("今天好累")
    check("互动：返回 ok 且回话来自大模型", r.get("ok") and r.get("source") == "api" and r.get("reply") == "辛苦啦，先喝口水。", r)
    check("互动：动作词直接采用大模型给的 rig", r.get("rig_word") == "wave" and r.get("rig_source") == "llm", r)
    s = w.public_state()
    check("互动：气泡写入世界状态、镜头聚焦 5 秒、互动计数+1",
          s["bubble"]["text"] == r["reply"] and s["focus_until"] > holder["t"] and s["interactions_total"] == 1, s["bubble"])
    check("互动：动作切到 bubble（对应 action=talk）", s["pet"]["clip"] == "bubble", s["pet"]["clip"])

    # 6.1) 新版带 context 的 Brain：世界把权威需求/日程传进去，人格裁决来源与表情透传到世界状态
    class CtxBrain:
        def __init__(self):
            self.seen_ctx = None

        def reply(self, text, context=None):
            self.seen_ctx = context
            return {"reply": "来啦，给你转个圈。", "mood": "happy", "action": "talk", "rig": "spin",
                    "rig_source": "explicit", "expression": "excited", "voice_emotion": "excited",
                    "emotion_judge": "喜", "source": "api", "latency_ms": 1}

    cb = CtxBrain()
    w.brain = cb
    r_ctx = w.interact("转个圈")
    check("互动：context 传入当前需求与日程动作（世界为需求权威）",
          isinstance(cb.seen_ctx, dict) and isinstance(cb.seen_ctx.get("needs"), dict)
          and "satiety" in cb.seen_ctx["needs"] and bool(cb.seen_ctx.get("schedule_act")), cb.seen_ctx)
    check("互动：人格裁决 rig/来源/表情透传（spin + explicit）",
          r_ctx.get("rig_word") == "spin" and r_ctx.get("rig_source") == "explicit"
          and r_ctx.get("expression") == "excited", r_ctx)
    s = w.public_state()
    check("互动：pet.rig 记录裁决来源与表情字段",
          s["pet"]["rig"].get("word") == "spin" and s["pet"]["rig"].get("source") == "explicit"
          and s["pet"]["rig"].get("expression") == "excited"
          and s["pet"]["rig"].get("voice_emotion") == "excited", s["pet"]["rig"])

    w.brain = None
    r_err = w.interact("你好")
    check("互动：大模型不通时不编台词，直接报未接通", r_err.get("source") == "error" and "大模型没接通" in r_err.get("reply", ""), r_err)

    # 7) 存档续档
    saved_pet_x = s["pet"]["x"]
    w.save(force=True)
    w2 = ws.World(reset=False)
    s2 = w2.public_state()
    check("续档：重启后位置/需求/互动计数/记忆保留", abs(s2["pet"]["x"] - saved_pet_x) < 0.01 and s2["interactions_total"] == 3 and len(s2["memory"]) > 3, s2["pet"])

    # 8) 离线 3 小时后的漂移
    holder["t"] += 3 * 3600
    w3 = ws.World(reset=False)
    s3 = w3.public_state()
    check("离线漂移：3 小时后饱腹/无聊变化且有离线记录",
          s3["needs"]["satiety"] < s["needs"]["satiety"] and any("你离开了" in m["text"] for m in s3["memory"]), s3["needs"])

    ws.time.time = real_time
    print(f"\n结果：PASS {len(PASS)} 项，FAIL {len(FAIL)} 项")
    if FAIL:
        print("失败：" + "；".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
