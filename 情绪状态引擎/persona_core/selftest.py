# -*- coding: utf-8 -*-
"""人格内核自检 · 验证所有行为融合后『像一个人』"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import PersonaCore  # noqa: E402

FAILS = []
CHECKS = 0


def check(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILS.append(f"{name} :: {detail}")


def main():
    t0 = 1_800_000_000.0
    c = PersonaCore(now=t0)

    # 1) 首轮边界：不装熟、不引用不存在的记忆
    r1 = c.converse("你好呀", now=t0 + 1)
    check("首轮 R7 命中", "R7" in r1["resolution"]["rules_fired"], r1["resolution"]["rules_fired"])
    check("首轮禁装熟", "刚认识" in r1["prompt_dynamic"] and "她还记得" not in r1["prompt_dynamic"])
    check("裁决可解释", set(("dominant", "rules_fired", "mode", "tension")) <= set(r1["explain"]))

    # 2) 红线 × 高怒 → 抑制，不爆发
    c2 = PersonaCore(now=t0)
    c2.emotion.params["怒"]["pulse"] = 90
    c2.emotion.params["怒"]["arousal"] = 0.9
    r2 = c2.converse("你根本不在乎我！", now=t0 + 1, redline_pressed=True)
    check("红线 R1 命中", "R1" in r2["resolution"]["rules_fired"], r2["resolution"]["rules_fired"])
    check("高怒被抑制不爆发", r2["resolution"]["mode"] == "restrained" and r2["expression"] != "angry",
          (r2["resolution"]["mode"], r2["expression"]))
    check("克制时语气转 calm", r2["voice_emotion"] == "calm")

    # 3) 困/饿刚需 × 陪聊 → 身体优先
    c3 = PersonaCore(now=t0)
    c3.needs["energy"] = 0.18
    r3 = c3.converse("陪我聊会儿嘛", now=t0 + 1)
    check("刚需 R2 命中", "R2" in r3["resolution"]["rules_fired"], r3["resolution"]["rules_fired"])
    check("不硬撑热情", r3["resolution"]["mode"] == "need_first" and any(w in r3["rig"] for w in ("sit", "sleep", "look")),
          (r3["resolution"]["mode"], r3["rig"]))

    # 4) 高依恋 × 在意/羞 → 口是心非（唯一允许语气与动作相反）
    c4 = PersonaCore(now=t0)
    c4.relation["level"] = 2
    c4.relation["attachment"] = 65.0
    c4.emotion.params["attachment"]["baseline"] = 65.0
    c4.emotion.params["羞"]["pulse"] = 70
    c4.emotion.params["在意"]["pulse"] = 60
    r4 = c4.converse("我好喜欢你呀", now=t0 + 1)
    check("高依恋 R3 命中", "R3" in r4["resolution"]["rules_fired"], r4["resolution"]["rules_fired"])
    check("口是心非：语气与动作相反", r4["resolution"]["mode"] == "tsundere"
          and any(w in r4["rig"] for w in ("love", "flap", "shy")),
          (r4["resolution"]["mode"], r4["expression"], r4["rig"]))

    # 5) 悲伤 × 乐观底色 → 不强装开心
    c5 = PersonaCore(now=t0)
    c5.emotion.params["失落"]["pulse"] = 80
    c5.emotion.params["哀"]["pulse"] = 60
    r5 = c5.converse("我今天过得很不好", now=t0 + 1)
    check("真实低落 R4 命中", "R4" in r5["resolution"]["rules_fired"], r5["resolution"]["rules_fired"])
    check("不强装开心", r5["resolution"]["mode"] == "genuine_low"
          and r5["expression"] not in ("happy", "excited"),
          (r5["resolution"]["mode"], r5["expression"]))

    # 6) 显式动作指令优先于慢衰底色
    c6 = PersonaCore(now=t0)
    c6.emotion.params["失落"]["pulse"] = 80
    r6 = c6.converse("跳个舞吧", now=t0 + 1, explicit_rig="dance")
    check("显式指令 R6 命中", "R6" in r6["resolution"]["rules_fired"], r6["resolution"]["rules_fired"])
    check("动作听指令", r6["rig"][0] == "dance", r6["rig"])
    check("语气仍带心情", r6["resolution"]["mode"] == "genuine_low" or r6["voice_emotion"] != "excited")

    # 7) 未消解冲突 × 例行寒暄 → 保持距离
    c7 = PersonaCore(now=t0)
    c7.relation["level"] = 2
    c7.relation["unresolved_conflict"] = 0.6
    r7 = c7.converse("在吗", now=t0 + 1)
    check("未消解冲突 R5 命中", "R5" in r7["resolution"]["rules_fired"], r7["resolution"]["rules_fired"])
    check("不假装没事", r7["resolution"]["mode"] == "guarded")

    # 8) 四路合法性 + 同源一致
    for r in (r1, r2, r3, r4, r5, r6, r7):
        check("表情与动作合法", r["expression"] in {"neutral", "happy", "wink", "love", "shy", "surprised",
              "angry", "sad", "sleepy", "thinking", "smug", "pout", "worried", "determined",
              "flustered", "scared", "excited", "cry", "confused"}
              and all(w in c.allowed_rig for w in r["rig"]), (r["expression"], r["rig"]))
        check("解释与输出一致", r["explain"]["expression"] == r["expression"]
              and r["explain"]["rig"] == r["rig"])

    # 9) 人格稳定性与语气惯性（连续 15 轮 + 100 天）
    c9 = PersonaCore(now=t0)
    stable0 = None
    prev_tone = None
    for i, text in enumerate(["你好呀", "今天好累", "夸夸我", "我喜欢你", "在干嘛", "有点难过",
                              "跳个舞吧", "晚安", "我想你了", "今天真开心", "别闹", "陪我",
                              "你好", "谢谢你", "我好困"]):
        r = c9.converse(text, now=t0 + i * 600)
        if stable0 is None:
            stable0 = r["prompt_stable"]
        else:
            check(f"第{i+1}轮人格底色逐字不变", r["prompt_stable"] == stable0)
        if prev_tone:
            jumps = [abs(r["tone"][k] - prev_tone[k]) for k in r["tone"]]
            check(f"第{i+1}轮语气不跳变", max(jumps) <= 0.351, round(max(jumps), 4))
        prev_tone = r["tone"]

    c9.emotion.commit_fact("答应过每天陪她聊两句", "commitment", 10.0)
    c9.tick(t0 + 100 * 24 * 3600 - 10)
    old_pulses = {k: round(c9.emotion.params[k]["pulse"], 4) for k in ("羞", "失落", "在意", "心疼")}
    check("100天后旧情绪脉冲已淡去", max(old_pulses.values()) < 1.0, old_pulses)
    r_far = c9.converse("好久不见", now=t0 + 100 * 24 * 3600)
    check("100天后仍是同一个人（人格锚点不变）", r_far["prompt_stable"] == stable0)
    check("100天后承诺仍记得", c9.emotion.effective(c9.emotion.params["commitment"]) >= 10.0)

    # 10) 持久化往返
    with tempfile.TemporaryDirectory() as td:
        fp = os.path.join(td, "persona.json")
        c10 = PersonaCore(state_path=fp, now=t0)
        c10.converse("我喜欢你呀", now=t0 + 1)
        c11 = PersonaCore(state_path=fp, now=t0 + 100)
        check("持久化轮次一致", c11.turn == c10.turn)
        check("持久化关系一致", abs(c11.relation["attachment"] - c10.relation["attachment"]) < 1e-6)
        check("持久化人格锚点一致", c11.persona == c10.persona)

    print(f"共 {CHECKS} 项检查", flush=True)
    if FAILS:
        for f in FAILS:
            print("FAIL:", f)
        sys.exit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
