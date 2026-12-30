# -*- coding: utf-8 -*-
"""selftest_v31.py —— 意图层 × 约束层（否决/调制/放行）与端到端传递自检"""
from __future__ import annotations

import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WORLD = os.path.normpath(os.path.join(HERE, "..", "..", "wallpaper_world"))
BRAIN = os.path.normpath(os.path.join(HERE, "..", "..", "digital-life", "brain"))
sys.path.insert(0, HERE)
from constraints import ActionConstraints  # noqa: E402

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


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ccfg = json.load(open(os.path.join(WORLD, "action_constraints.json"), encoding="utf-8"))
    rmap = json.load(open(os.path.join(WORLD, "llm_action_map.json"), encoding="utf-8"))
    allowed = (set(rmap["schedule_words"].values()) | set(rmap["mood_words"].values())
               | set(rmap["action_words"].values()) | {x["do"] for x in rmap["keywords"]}
               | {x["do"] for x in rmap.get("explicit_commands", [])} | {rmap["default_word"]}) - set(rmap["excluded_words"])
    ac = ActionConstraints(ccfg, allowed)

    print("1) 约束表词法合法", flush=True)
    used = set(ccfg["high_arousal_motions"])
    for r in ccfg["veto_rules"]:
        used |= set(r.get("block") or [])
        used.add(r.get("fallback"))
    for r in ccfg["modulate_rules"]:
        used |= set((r.get("soft_map") or {}).values())
    bad = sorted(w for w in used if w and w not in allowed)
    check("所有约束词在白名单内", not bad, bad)

    core = {"rig": ["sit", "look"], "expression": "sad", "voice_emotion": "sad", "judge": "哀",
            "top_params": [{"name": "哀", "value": 20.0}], "needs": {"satiety": 0.6, "energy": 0.7},
            "relation": {"unresolved_conflict": 0.0}, "resolution": {"mode": "natural", "rules_fired": []}}

    print("2) 否决 Veto", flush=True)
    v1 = ac.apply("dance", core, redline_pressed=True)
    check("红线否决跳舞 → sit + away", v1["verdict"] == "veto" and v1["rig"] == "sit"
          and v1["direction"] == "away" and v1["source"] == "veto:V1", v1)
    v2 = ac.apply("dance", core, needs={"energy": 0.1, "satiety": 0.6})
    check("困到阈值否决跳舞 → sleep", v2["verdict"] == "veto" and v2["rig"] == "sleep"
          and v2["source"] == "veto:V2", v2)
    sad = dict(core, top_params=[{"name": "哀", "value": 65.0}])
    v3 = ac.apply("dance", sad)
    check("深哀否决跳舞 → sit", v3["verdict"] == "veto" and v3["rig"] == "sit"
          and v3["source"] == "veto:V3", v3)

    print("3) 调制 Modulate", flush=True)
    m1 = ac.apply("dance", core)
    check("低心情显式跳舞 → 降级 flap + gentle + neutral + 保留 sad 表情",
          m1["verdict"] == "modulate" and m1["rig"] == "flap" and m1["manner"] == "gentle"
          and m1["direction"] == "neutral" and m1["expression"] == "sad", m1)
    check("neutral 朝向跟随世界 facing_override=None", m1["facing_override"] is None, m1)
    ts = dict(core, resolution={"mode": "tsundere", "rules_fired": ["R3"]},
              top_params=[{"name": "在意", "value": 40.0}])
    m2 = ac.apply("wave", ts)
    check("傲娇 → 动作靠近 facing_override=1", m2["direction"] == "toward_user"
          and m2["facing_override"] == 1, m2)

    print("4) 放行 Allow", flush=True)
    ok = ac.apply("wave", dict(core, judge="喜", top_params=[{"name": "喜", "value": 30.0}],
                               resolution={"mode": "natural", "rules_fired": []}))
    check("状态相容显式招手 → wave / allow", ok["verdict"] == "allow" and ok["rig"] == "wave"
          and ok["source"] == "explicit", ok)

    print("5) 端到端：PersonaBridge → brain.reply → world_sim.interact", flush=True)
    pb = load_mod("pb_v31", os.path.join(BRAIN, "persona_bridge.py"))
    bm = load_mod("brain_v31", os.path.join(BRAIN, "brain.py"))
    cfg = bm.load_config()
    cfg["persona_core"]["state_path"] = ""
    bridge, err = pb.build_persona_bridge(cfg, bm.load_rig_spec(cfg))
    check("桥接构建成功（含约束层）", bridge is not None and bridge.constraints is not None, err)
    bm._call_openai_compatible = lambda a, m, timeout=None: json.dumps({"reply": "嗯，我在呢～"}, ensure_ascii=False)
    b = bm.Brain(cfg)
    r = b.reply("跳个舞吧", context={"needs": {"energy": 0.7, "satiety": 0.6}, "schedule_act": "idle"})
    check("brain 返回四路 + 约束字段", all(k in r for k in ("rig", "expression", "direction", "manner", "verdict", "facing_override")), r)
    check("rig 仍在白名单", r["rig"] in allowed, r["rig"])

    ws = load_mod("ws_v31", os.path.join(WORLD, "world_sim.py"))
    w = ws.World(reset=True)
    w.brain = b
    out = w.interact("跳个舞吧")
    check("interact 传递 direction/manner/verdict", all(k in out for k in ("direction", "manner", "verdict")), out)
    st = w.public_state()
    rig = st["pet"]["rig"]
    check("pet.rig 含方向/幅度/表情时长", bool(rig.get("direction")) and bool(rig.get("manner"))
          and rig.get("expr_seconds", 0) > 0, rig)

    print(f"\nSELFTEST V3.1: {PASS} passed, {FAIL} failed", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
