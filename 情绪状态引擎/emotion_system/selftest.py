# -*- coding: utf-8 -*-
"""情绪识别与遗忘系统 · 全量自检（确定性时间，不依赖真实等待）"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from system import EmotionMemorySystem, build_validator, clamp  # noqa: E402

FAILS = []
CHECKS = 0


def check(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILS.append(f"{name} :: {detail}")


def new(now=1_800_000_000.0):
    return EmotionMemorySystem(now=now)


def set_pulse(s, name, value, now):
    s.params[name]["pulse"] = float(value)
    s.params[name]["last_updated"] = now
    s.params[name]["last_rehearsed"] = now


def main():
    t0 = 1_800_000_000.0
    s = new(t0)
    expressions, allowed_rig = build_validator()

    # 1) 参数结构与引擎词表对齐
    check("参数总数 19+3+5",
          len([p for p in s.params.values() if p["group"] == "fuzzy"]) == 19
          and len([p for p in s.params.values() if p["group"] == "core"]) == 3
          and len([p for p in s.params.values() if p["group"] == "long_term"]) == 5)
    check("19模糊词与引擎一致", set(s.psych["fuzzy_19"]) == set(s.engine.FUZZY_WORDS))
    check("11语气杠杆", len(s.matrix["tone_levers_11"]) == 11)

    # 2) 一次对话识别：多参数 + 11 杠杆 + tone_text + 四路输出
    o1 = s.observe("我好喜欢你呀，今天也太开心了", now=t0 + 2)
    check("多参数同时激活", len(o1["activated"]) >= 2, o1["activated"])
    check("11杠杆齐全", set(o1["tone"].keys()) == set(s.matrix["tone_levers_11"]), o1["tone"])
    check("tone_text 非空", bool(o1["tone_text"]), o1["tone_text"])
    check("prompt 含说话方式", "说话方式" in o1["prompt"])
    check("avatar 表情合法", o1["avatar"]["expression"] in expressions, o1["avatar"])
    check("avatar rig 合法", all(w in allowed_rig for w in o1["avatar"]["rig_words"]), o1["avatar"])

    # 3) 快衰 vs 慢衰（1 小时后）
    s2 = new(t0)
    set_pulse(s2, "羞", 80, t0)
    set_pulse(s2, "害怕", 80, t0)
    set_pulse(s2, "失落", 80, t0)
    s2.decay(t0 + 3600)
    shy_after, fear_after, loss_after = (s2.effective(s2.params[k]) for k in ("羞", "害怕", "失落"))
    check("快衰 1h 后大幅下降", shy_after < 25 and fear_after < 30, (shy_after, fear_after))
    check("慢衰 1h 后仍保留", loss_after > 75, loss_after)
    check("悲伤半衰最长(120h)", loss_after > fear_after * 2.5, (loss_after, fear_after))

    # 4) Ebbinghaus 先快后慢（同一负性痕迹）
    s3 = new(t0)
    tr = {"text": "测试", "param": "失落", "valence": -0.7, "arousal": 0.3,
          "intensity0": 100.0, "created_at": t0,
          "tau_hours": 6.0, "residual": 0.08}
    a0 = s3.trace_accessibility(tr, t0)
    a1 = s3.trace_accessibility(tr, t0 + 3600)
    a24 = s3.trace_accessibility(tr, t0 + 24 * 3600)
    a25 = s3.trace_accessibility(tr, t0 + 25 * 3600)
    check("第1小时衰减 > 第24~25小时", (a0 - a1) > (a24 - a25) * 3,
          (round(a0 - a1, 4), round(a24 - a25, 4)))

    # 5) FAB：同强度愉快痕迹比不愉快痕迹消退更慢
    tr_pos = dict(tr, valence=0.8)
    check("FAB 正性保留更久", s3.trace_accessibility(tr_pos, t0 + 72 * 3600)
          > s3.trace_accessibility(tr, t0 + 72 * 3600),
          (s3.trace_accessibility(tr_pos, t0 + 72 * 3600), s3.trace_accessibility(tr, t0 + 72 * 3600)))

    # 6) 遗忘≠删除 + 永久参数不衰减 + 依恋慢衰
    s4 = new(t0)
    set_pulse(s4, "在意", 60, t0)
    s4.commit_fact("她答应过每天陪我说两句话", "commitment", 10.0)
    s4.params["red_line"]["baseline"] = 30.0
    s4.params["threat_imprint"]["baseline"] = 25.0
    s4.params["attachment"]["baseline"] = 40.0
    s4.observe("我有点难过", now=t0 + 2)
    baseline_commit = s4.effective(s4.params["commitment"])
    baseline_red = s4.effective(s4.params["red_line"])
    baseline_threat = s4.effective(s4.params["threat_imprint"])
    baseline_att = s4.effective(s4.params["attachment"])
    s4.decay(t0 + 100 * 24 * 3600)
    check("100天后痕迹仍在（遗忘≠删除）", len(s4.traces) > 0)
    check("痕迹可及性不低于 residual",
          all(s4.trace_accessibility(t, t0 + 100 * 24 * 3600) >= 0.079 for t in s4.traces))
    check("永久参数100天不变",
          s4.effective(s4.params["commitment"]) == baseline_commit
          and s4.effective(s4.params["red_line"]) == baseline_red
          and s4.effective(s4.params["threat_imprint"]) == baseline_threat)
    check("依恋按年慢衰（100天变化<10%）",
          abs(s4.effective(s4.params["attachment"]) - baseline_att) / baseline_att < 0.10,
          (baseline_att, s4.effective(s4.params["attachment"])))

    # 7) 再巩固：间隔重提延长半衰；同轮反刍不巩固
    s5 = new(t0)
    set_pulse(s5, "失落", 70, t0)
    s5.observe("我今天有点失落", now=t0 + 2)
    m1 = s5.params["失落"]["multiplier"]
    s5.observe("还是有点失落", now=t0 + 60)  # 1 分钟内，反刍
    m2 = s5.params["失落"]["multiplier"]
    check("同轮反刍不延长半衰", abs(m2 - m1) < 1e-9, (m1, m2))
    traced = [t["param"] for t in s5.traces]
    m1s = {k: s5.params[k]["multiplier"] for k in traced}
    s5.observe("我今天又想起那天有点失落", now=t0 + 24 * 3600)  # 24h 后，间隔重提同一件事
    m3s = {k: s5.params[k]["multiplier"] for k in traced}
    check("间隔重提延长半衰（再巩固）", any(m3s[k] > m1s[k] for k in traced), (m1s, m3s))

    # 8) 持久化往返一致
    with tempfile.TemporaryDirectory() as td:
        fp = os.path.join(td, "state.json")
        s6 = EmotionMemorySystem(state_path=fp, now=t0)
        s6.observe("你好呀", now=t0 + 1)
        s7 = EmotionMemorySystem(state_path=fp, now=t0 + 100)
        check("save/load 参数往返一致",
              abs(s7.effective(s7.params["失落"]) - s6.effective(s6.params["失落"])) < 1e-6)
        check("save/load 记录轮次一致", s7.turn == s6.turn)

    # 9) 多轮情绪与语气确实变化
    s8 = new(t0)
    a = s8.observe("我好喜欢你呀", now=t0 + 1)
    b = s8.observe("今天好累，心里挺难过的", now=t0 + 600)
    c = s8.observe("跳个舞吧", now=t0 + 1200)
    check("多轮主导情绪不同",
          a["avatar"]["source"] != b["avatar"]["source"] or a["top_params"][0]["name"] != b["top_params"][0]["name"],
          (a["avatar"]["source"], b["avatar"]["source"]))
    check("多轮语气杠杆不同", a["tone"] != b["tone"] != c["tone"])
    check("多轮 avatar 均合法",
          all(o["avatar"]["expression"] in expressions
              and all(w in allowed_rig for w in o["avatar"]["rig_words"])
              for o in (a, b, c)))

    print(f"共 {CHECKS} 项检查", flush=True)
    if FAILS:
        for f in FAILS:
            print("FAIL:", f)
        sys.exit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
