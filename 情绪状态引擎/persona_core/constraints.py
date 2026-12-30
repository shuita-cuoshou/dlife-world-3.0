# -*- coding: utf-8 -*-
"""persona_core/constraints.py —— 意图层（灵活）× 约束层（限制）裁决器

意图层给出「做什么 + 朝哪 + 多大动作 + 什么表情」；
约束层按 P0–P6 与情绪/关系/需求做三档处理：
  veto     否决高唤醒/亲昵动作，换相容动作（红线、困饿到阈值、深哀）
  modulate 允许执行显式指令，但降级幅度、改朝向、保留情绪表情
  allow    状态相容，按原意图执行
所有 rig 词都经白名单校验；纯函数、零第三方依赖、可单测。
"""
from __future__ import annotations

import copy


LOW_MOOD_LABELS = {"哀", "失落", "委屈", "自责", "不安", "眷", "忧", "倦", "害怕", "羞"}


class ActionConstraints:
    def __init__(self, cfg: dict, allowed_rig: set[str]):
        self.cfg = cfg or {}
        self.allowed = set(allowed_rig or [])
        self.veto = self.cfg.get("veto_rules") or []
        self.modulate = self.cfg.get("modulate_rules") or []
        self.directions = self.cfg.get("directions") or {}
        self.manners = self.cfg.get("manners") or {}

    def _ok(self, w: str) -> str:
        w = str(w or "").strip().lower()
        return w if w and w in self.allowed else ""

    @staticmethod
    def _emotion_value(core_r: dict, label: str) -> float:
        for x in core_r.get("top_params") or []:
            if x.get("name") == label:
                return float(x.get("value") or 0.0)
        return 0.0

    def _match_when(self, when: dict, core_r: dict, needs: dict, relation: dict,
                    explicit: str, redline: bool) -> bool:
        if when.get("redline_pressed") and not redline:
            return False
        nb = when.get("need_below") or {}
        if nb and not any(float(needs.get(k, 1.0)) < float(v) for k, v in nb.items()):
            return False
        eg = when.get("emotion_gte") or {}
        if eg and not any(self._emotion_value(core_r, k) >= float(v) for k, v in eg.items()):
            return False
        if when.get("explicit_and_low_mood"):
            judge = str(core_r.get("judge") or "")
            low = any(self._emotion_value(core_r, k) >= 12.0 for k in LOW_MOOD_LABELS)
            low = low or (judge in LOW_MOOD_LABELS) or (float(needs.get("energy", 1.0)) < 0.35)
            if not (explicit and low):
                return False
        if when.get("tsundere"):
            mode = str(((core_r.get("resolution") or {}).get("mode") or ""))
            fired = (core_r.get("resolution") or {}).get("rules_fired") or []
            if "tsundere" not in mode and "R3" not in fired:
                return False
        if when.get("unresolved_conflict"):
            if float((relation or {}).get("unresolved_conflict", 0.0)) <= 0.2:
                return False
        return True

    def apply(self, explicit: str, core_r: dict, needs: dict | None = None,
              relation: dict | None = None, redline_pressed: bool = False) -> dict:
        needs = dict(needs or core_r.get("needs") or {})
        relation = dict(relation or core_r.get("relation") or {})
        explicit = self._ok(explicit)
        cand = explicit or next((self._ok(w) for w in (core_r.get("rig") or [])), "")
        face = str(core_r.get("expression") or "neutral")
        voice = str(core_r.get("voice_emotion") or "calm")
        judge = str(core_r.get("judge") or "")
        out = {
            "rig": cand, "expression": face, "voice_emotion": voice, "judge": judge,
            "direction": "neutral", "manner": "normal", "facing_override": None,
            "expr_seconds": None, "verdict": "allow", "source": "constraint:allow",
            "reason": "状态相容，按原意图执行", "explicit": explicit,
        }

        # 1) 否决：红线 / 生理刚需 / 深哀，禁止高唤醒，换相容动作
        for rule in self.veto:
            if not self._match_when(rule.get("when") or {}, core_r, needs, relation, explicit, redline_pressed):
                continue
            block = set(rule.get("block") or [])
            if cand and cand not in block:
                continue
            fallback = self._ok(rule.get("fallback")) or self._ok("sit") or "neutral"
            out.update({
                "rig": fallback, "direction": rule.get("direction") or "neutral",
                "verdict": "veto", "source": "veto:" + str(rule.get("id")),
                "reason": rule.get("reason") or "约束否决",
            })
            return self._finalize(out)

        # 2) 调制：允许指令但降级幅度、改朝向、保留情绪表情
        for rule in self.modulate:
            if not self._match_when(rule.get("when") or {}, core_r, needs, relation, explicit, redline_pressed):
                continue
            soft = rule.get("soft_map") or {}
            rig = self._ok(soft.get(cand)) if explicit and cand in soft else cand
            out.update({
                "rig": rig or cand, "manner": rule.get("manner") or "gentle",
                "direction": rule.get("direction") or "away",
                "expr_seconds": rule.get("expr_seconds"),
                "verdict": "modulate", "source": "modulate:" + str(rule.get("id")),
                "reason": rule.get("reason") or "按情绪调制",
            })
            return self._finalize(out)

        # 3) 放行：显式指令若与情绪一致，给正常幅度
        if explicit:
            out["source"] = "explicit"
            out["reason"] = "显式动作指令，状态相容"
        elif cand:
            out["source"] = "emotion:" + (judge or "matrix")
            out["reason"] = "情绪矩阵与人格裁决"
        return self._finalize(out)

    def _finalize(self, out: dict) -> dict:
        d = copy.deepcopy(out)
        ddir = self.directions.get(d["direction"]) or {}
        d["facing_override"] = ddir.get("facing_override")
        scale = float((self.manners.get(d["manner"]) or {}).get("expr_scale", 1.0))
        if d["expr_seconds"] is not None:
            d["expr_seconds"] = round(float(d["expr_seconds"]) * scale, 2)
        else:
            d["expr_seconds"] = round(2.8 * scale, 2)
        return d
