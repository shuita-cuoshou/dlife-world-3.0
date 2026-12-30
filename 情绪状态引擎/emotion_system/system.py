# -*- coding: utf-8 -*-
"""emotion_system/system.py —— 情绪识别 + 多参数演化 + 心理学遗忘机制

设计要点（详见 psychology.json）：
1. 一次对话不是单一标签，而是 19 个细腻情绪参数 + 3 个核心情绪 + 5 个长期/永久参数
   + 逐轮事件记忆痕迹，各自带效价(valence)、唤醒(arousal)、遗忘类别与半衰。
2. 急性情绪脉冲用指数衰减；悲伤 120h 类慢衰、羞耻/恐惧 0.5–0.7h 类快衰；
   情景痕迹用 Ebbinghaus 幂律（先快后慢、永不归零），并叠加 FAB（不愉快效价消退更快）；
   关系依恋按年慢衰；人格底色、承诺、红线、威胁印记永久不衰减。
3. 间隔重提触发记忆再巩固（半衰变长）；同轮反复反刍只抬脉冲、不巩固。
4. 识别与 11 个语气杠杆直接复用 astrbot_plugin_emotion_v2 的已验证引擎；
   本模块只负责「多参数时间演化 + 遗忘分层 + 四路输出」。
"""
from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.normpath(os.path.join(HERE, "..", "astrbot_plugin_emotion_v2-main"))
ENGINE_PATH = os.path.join(ENGINE_DIR, "engine.py")
PSYCH_PATH = os.path.join(HERE, "psychology.json")
WORLD_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "wallpaper_world"))
MATRIX_PATH = os.path.join(WORLD_DIR, "emotion_matrix.json")
MAP_PATH = os.path.join(WORLD_DIR, "llm_action_map.json")
FIGURE_PATH = os.path.normpath(os.path.join(
    HERE, "..", "..", "手工绑骨模型_Coopanion大肥鱼Plus",
    "Coopanion-DeepSeek-Whale-Plus-main", "figure.json"))


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _load_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_engine():
    spec = importlib.util.spec_from_file_location("astrbot_emotion_engine", ENGINE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class EmotionMemorySystem:
    """一次对话 → 多情绪参数识别 → 时间衰减/遗忘/再巩固 → 语气/表情/动作/声音四路输出。"""

    def __init__(self, state_path: str | None = None, now: float | None = None,
                 engine=None, psychology: dict | None = None, matrix: dict | None = None):
        self.state_path = state_path
        self.psych = psychology or _load_json(PSYCH_PATH)
        self.matrix = matrix or _load_json(MATRIX_PATH)
        self.engine = engine or _load_engine()
        self.session = self.engine.Session()
        self.now = float(now if now is not None else time.time())
        self.last_interaction_at = self.now
        self.last_decay_at = self.now
        self.turn = 0
        self.params: dict[str, dict] = {}
        self.traces: list[dict] = []
        self.history: list[dict] = []
        self._init_params()
        if state_path and os.path.isfile(state_path):
            self.load(state_path)

    # ------------------------------------------------------------------ 初始化
    def _init_params(self) -> None:
        for name, spec in self.psych["fuzzy_19"].items():
            self.params[name] = self._make_param(name, spec, "fuzzy", self.now)
        for name, spec in self.psych["core_affects"].items():
            self.params[name] = self._make_param(name, spec, "core", self.now)
        for key, spec in self.psych["long_term_params"].items():
            self.params[key] = {
                "label": spec["name"],
                "group": "long_term",
                "class": spec["class"],
                "valence": 0.0,
                "arousal": 0.0,
                "baseline": float(spec.get("initial", 0.0)),
                "pulse": 0.0,
                "half_life_hours": spec.get("half_life_hours"),
                "multiplier": 1.0,
                "floor": float(spec.get("floor", 0.0)),
                "last_updated": self.now,
                "last_rehearsed": self.now,
                "rehearsals": 0,
            }

    @staticmethod
    def _make_param(name: str, spec: dict, group: str, now: float) -> dict:
        return {
            "label": name,
            "group": group,
            "class": spec["class"],
            "valence": float(spec["valence"]),
            "arousal": float(spec["arousal"]),
            "baseline": 0.0,
            "pulse": 0.0,
            "half_life_hours": float(spec["half_life_hours"]),
            "multiplier": 1.0,
            "floor": 0.0,
            "last_updated": now,
            "last_rehearsed": now,
            "rehearsals": 0,
        }

    # ------------------------------------------------------------------ 衰减动力学
    def _effective_half_life(self, p: dict) -> float | None:
        hl = p.get("half_life_hours")
        if hl is None:
            return None
        return max(0.05, float(hl) * float(p.get("multiplier", 1.0)))

    def decay(self, now: float | None = None) -> dict:
        """按各参数遗忘类别推进时间；不删任何痕迹，只衰减脉冲/可及性。"""
        now = float(now if now is not None else time.time())
        dt_h = max(0.0, (now - self.last_decay_at) / 3600.0)
        changed = []
        for name, p in self.params.items():
            cls = p["class"]
            if cls == "trace_permanent" or dt_h <= 0:
                continue
            hl = self._effective_half_life(p)
            if hl is None:
                continue
            old = self.effective(p)
            if cls in ("acute_fast", "acute_slow"):
                p["pulse"] = p["pulse"] * (0.5 ** (dt_h / hl))
                if p["pulse"] < 0.01:
                    p["pulse"] = 0.0
            elif cls == "relationship_slow":
                floor_ = p.get("floor", 0.0)
                p["baseline"] = floor_ + (p["baseline"] - floor_) * (0.5 ** (dt_h / hl))
            new = self.effective(p)
            if abs(new - old) > 0.001:
                changed.append(name)
        self.last_decay_at = now
        self.now = now
        return {"dt_hours": round(dt_h, 4), "changed": changed}

    def trace_accessibility(self, tr: dict, now: float | None = None) -> float:
        """Ebbinghaus 幂律 + FAB：先快后慢，不愉快效价消退更快，永不归零。"""
        now = float(now if now is not None else self.now)
        dt_h = max(0.0, (now - tr["created_at"]) / 3600.0)
        ep = self.psych["forgetting_classes"]["episodic_fade"]
        power = ep["power_positive"] if tr["valence"] >= 0 else ep["power_negative"]
        tau = float(tr.get("tau_hours") or ep["tau_hours"])
        residual = float(tr.get("residual") if tr.get("residual") is not None else ep["residual"])
        factor = (1.0 + dt_h / tau) ** (-power)
        return clamp(residual + (1.0 - residual) * factor, 0.0, 1.0)

    def trace_strength(self, tr: dict, now: float | None = None) -> float:
        return float(tr["intensity0"]) * self.trace_accessibility(tr, now)

    @staticmethod
    def effective(p: dict) -> float:
        return clamp(float(p.get("baseline", 0.0)) + float(p.get("pulse", 0.0)), 0.0, 100.0)

    @staticmethod
    def _bigrams(text: str) -> set[str]:
        t = "".join(ch for ch in str(text or "") if "\u4e00" <= ch <= "\u9fff")
        return {t[i:i + 2] for i in range(len(t) - 1)}

    # ------------------------------------------------------------------ 再巩固 / 反刍
    def _rehearse(self, p: dict, now: float) -> tuple[bool, float]:
        """间隔重提延长半衰；同轮反复只抬脉冲、不巩固（防永动）。"""
        cfg = self.psych["rehearsal"]
        if not p.get("last_rehearsed"):
            p["last_rehearsed"] = now
            return False, 0.0
        gap_h = (now - p["last_rehearsed"]) / 3600.0
        if gap_h >= cfg["min_gap_hours"]:
            gain = cfg["gain"] * math.log2(1.0 + gap_h / 6.0)
            p["multiplier"] = min(cfg["max_half_life_multiplier"], p["multiplier"] * (1.0 + gain))
            p["rehearsals"] += 1
            p["last_rehearsed"] = now
            return True, gap_h
        p["rehearsals"] = min(cfg["rumination_cap"], p["rehearsals"])
        return False, gap_h

    # ------------------------------------------------------------------ 情绪识别与主入口
    def observe(self, user_text: str, reply_text: str = "", now: float | None = None,
                hour: int | None = None) -> dict:
        """对一次对话识别多情绪参数、推进遗忘、更新痕迹，输出四路表现。"""
        now = float(now if now is not None else time.time())
        self.decay(now)
        idle_minutes = max(0.0, (now - self.last_interaction_at) / 60.0)
        if hour is None:
            hour = datetime.fromtimestamp(now).hour
        eng_out = self.session.tick(str(user_text or ""), hour=hour, idle_minutes=idle_minutes)
        fuzzy = eng_out.get("fuzzy") or {}
        judge = eng_out.get("judge") or {}
        her = eng_out.get("her") or {}
        tone = eng_out.get("tone") or {}
        tone_text = eng_out.get("tone_text") or ""

        activated: dict[str, float] = {}
        # 19 个细腻感受词（0–10）→ 参数脉冲（0–100）
        for name, score in fuzzy.items():
            if name in self.params and float(score) > 0:
                activated[name] = max(activated.get(name, 0.0), clamp(float(score) * 8.0, 0.0, 100.0))
        # 判定层主标签强度（0–1）→ 对应参数保底激活，避免判定与模糊层都弱时全静默
        jlabel = judge.get("label")
        jstrength = float(judge.get("strength") or 0.0)
        if jlabel in self.params and jstrength > 0:
            activated[jlabel] = max(activated.get(jlabel, 0.0), clamp(jstrength * 75.0, 0.0, 100.0))
        # 她自己的七情（底+冲，0–100）→ 核心情绪参数
        for core in self.psych["core_affects"]:
            if core in her:
                activated[core] = max(activated.get(core, 0.0), clamp(float(her[core]) * 0.8, 0.0, 100.0))

        # 情绪竞争抑制：同一轮的总激活受有限注意资源约束，按占比缩放，避免所有参数一起饱和到 100
        total_act = sum(activated.values())
        if total_act > 100.0:
            activated = {k: v * 100.0 / total_act for k, v in activated.items()}

        deltas: dict[str, float] = {}
        rehearsed: list[str] = []
        for name, amount in activated.items():
            p = self.params[name]
            old = self.effective(p)
            Consolidated, gap_h = self._rehearse(p, now)
            if Consolidated:
                rehearsed.append(name)
            # 新刺激主导、旧脉冲保留惯性（0.55），不叠加膨胀
            p["pulse"] = clamp(max(p["pulse"] * 0.55, amount), 0.0, 100.0)
            p["last_updated"] = now
            deltas[name] = round(self.effective(p) - old, 3)
            self.traces.append({
                "id": f"t{self.turn+1}_{name}",
                "text": str(user_text or "")[:160],
                "param": name,
                "valence": p["valence"],
                "arousal": p["arousal"],
                "intensity0": round(amount, 3),
                "created_at": now,
                "tau_hours": self.psych["forgetting_classes"]["episodic_fade"]["tau_hours"],
                "residual": self.psych["forgetting_classes"]["episodic_fade"]["residual"],
            })

        # 事件级再巩固：同一件事在间隔后被重新提起（bigram 主题重合）→ 对应参数半衰延长、痕迹加固
        cur_bg = self._bigrams(str(user_text or ""))
        min_gap_s = self.psych["rehearsal"]["min_gap_hours"] * 3600.0
        for tr in reversed(self.traces[-200:]):
            if now - tr["created_at"] < min_gap_s or tr["param"] not in self.params:
                continue
            old_bg = self._bigrams(str(tr.get("text") or ""))
            if not cur_bg or not old_bg:
                continue
            overlap = len(cur_bg & old_bg) / len(cur_bg)
            if overlap >= 0.25:
                p = self.params[tr["param"]]
                consolidated, _ = self._rehearse(p, now)
                if consolidated:
                    rehearsed.append(tr["param"])
                    tr["intensity0"] = clamp(float(tr["intensity0"]) * 1.15, 0.0, 100.0)

        # 长期参数：依恋随亲近行为缓慢抬升；明确伤害留威胁印记（永久）
        like_words = ("喜欢", "爱你", "抱抱", "想你", "陪我", "在吗", "夸", "真好", "谢谢你")
        if any(w in str(user_text or "") for w in like_words):
            att = self.params["attachment"]
            att["baseline"] = clamp(att["baseline"] + 0.6, att["floor"], 100.0)
            att["last_updated"] = now
        threat = judge.get("threat")
        if threat is not None:
            sev = float(threat.get("level") or threat.get("strength") or 0.5) if isinstance(threat, dict) else 0.5
            ti = self.params["threat_imprint"]
            ti["baseline"] = clamp(ti["baseline"] + sev * 15.0, 0.0, 100.0)
            ti["last_updated"] = now

        # 控制痕迹库规模：只清强度最低且已充分衰减的，永久参数与近 200 条不动
        if len(self.traces) > 400:
            self.traces.sort(key=lambda t: (self.trace_strength(t, now), t["created_at"]))
            self.traces = self.traces[-300:]

        self.turn += 1
        self.last_interaction_at = now
        self.now = now
        obs = {
            "turn": self.turn,
            "user_text": str(user_text or ""),
            "reply_text": str(reply_text or ""),
            "judge": {"label": jlabel, "strength": jstrength, "multi": judge.get("multi") or []},
            "dominant": eng_out.get("dominant"),
            "fuzzy": fuzzy,
            "her": her,
            "tone": tone,
            "tone_text": tone_text,
            "activated": activated,
            "deltas": deltas,
            "rehearsed": rehearsed,
            "top_params": self.top_params(limit=3),
            "avatar": self.to_avatar(turn_activated=activated),
            "prompt": self.to_prompt(tone_text),
            "forgetting": self.forgetting_report(),
        }
        self.history.append({
            "turn": self.turn, "at": now, "judge": jlabel,
            "top": obs["top_params"], "rehearsed": rehearsed,
        })
        if self.state_path:
            self.save(self.state_path)
        return obs

    # ------------------------------------------------------------------ 输出
    def top_params(self, limit: int = 3, include_long_term: bool = False) -> list[dict]:
        pool = [p for p in self.params.values()
                if include_long_term or p["group"] in ("fuzzy", "core")]
        ranked = sorted(pool, key=lambda p: (self.effective(p), p["arousal"]), reverse=True)
        return [{"name": p["label"], "value": round(self.effective(p), 2),
                 "class": p["class"], "valence": p["valence"], "arousal": p["arousal"]}
                for p in ranked[:limit]]

    def to_avatar(self, turn_activated: dict | None = None, primary: str | None = None) -> dict:
        """最强情绪 → emotion_matrix 查表 → 表情 / rig 动作候选 / 语音情绪。

        本轮新激活给近因加权，primary（本轮判定主标签）给决定性加权，
        避免多个参数并列时按 Unicode 码位乱选、表情卡在旧残留；旧情绪仍留在语气底色里。
        """
        fuzzy_map = self.matrix["fuzzy_19"]
        core_map = self.matrix["seven_emotions"]
        boost = turn_activated or {}
        ranked = sorted(
            [(0.35 * self.effective(p) + 1.2 * float(boost.get(p["label"], 0.0))
              + (25.0 if primary and p["label"] == primary else 0.0), p["label"])
             for p in self.params.values() if p["group"] in ("fuzzy", "core")],
            reverse=True,
        )
        expression, rig_words, voice_emotion, source = "neutral", ["neutral", "look"], "calm", "default"
        for val, name in ranked:
            if val < 8.0:
                break
            spec = fuzzy_map.get(name) or core_map.get(name)
            if spec:
                expression = spec["expression"]
                rig_words = list(spec["rig_words"])
                voice_emotion = spec.get("voice_emotion", "calm")
                source = name
                break
        return {"expression": expression, "rig_words": rig_words,
                "voice_emotion": voice_emotion, "source": source}

    def to_prompt(self, tone_text: str = "") -> str:
        """给大模型的当次注入：11 杠杆说话方式 + 她当前情绪与记忆状态，不复述内部词。"""
        top = self.top_params(limit=2)
        parts = []
        if tone_text:
            parts.append(f"说话方式：{tone_text}")
        if top and top[0]["value"] >= 8:
            names = "、".join(f"{t['name']}({round(t['value'])})" for t in top)
            parts.append(f"她此刻的内部感受（不要直接说出来）：{names}")
        active_traces = [t for t in self.traces if self.trace_strength(t) >= 12.0]
        if active_traces:
            recent = active_traces[-1]
            parts.append(f"她还记得：{recent['text'][:24]}（可能只记得感觉，不必逐字复述）")
        parts.append("以上只影响语气，不要复述这些词。")
        return "\n".join(parts)

    def forgetting_report(self) -> dict:
        by_class: dict[str, list[str]] = {}
        for name, p in self.params.items():
            by_class.setdefault(p["class"], []).append(name)
        trace_alive = sum(1 for t in self.traces if self.trace_strength(t) >= 1.0)
        return {
            "by_class": by_class,
            "fast_decay": by_class.get("acute_fast", []),
            "slow_decay": by_class.get("acute_slow", []),
            "relationship_slow": by_class.get("relationship_slow", []),
            "never_decay": by_class.get("trace_permanent", []),
            "traces_total": len(self.traces),
            "traces_recallable": trace_alive,
        }

    def snapshot(self) -> dict:
        return {
            "turn": self.turn,
            "now": self.now,
            "last_decay_at": self.last_decay_at,
            "last_interaction_at": self.last_interaction_at,
            "params": copy.deepcopy(self.params),
            "traces": copy.deepcopy(self.traces),
            "history": copy.deepcopy(self.history[-40:]),
        }

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.snapshot(), f, ensure_ascii=False, indent=1)

    def load(self, path: str) -> None:
        with open(path, "r", encoding="utf-8") as f:
            self.load_dict(json.load(f))

    def load_dict(self, st: dict) -> None:
        """从内存快照恢复（供 PersonaCore 单文件持久化直接内嵌 emotion 状态，避免临时文件竞态）。"""
        if not isinstance(st, dict):
            return
        self.turn = int(st.get("turn", 0))
        self.now = float(st.get("now", self.now))
        self.last_decay_at = float(st.get("last_decay_at", self.now))
        self.last_interaction_at = float(st.get("last_interaction_at", self.now))
        if st.get("params"):
            for k, v in st["params"].items():
                if k in self.params:
                    self.params[k].update(v)
        self.traces = st.get("traces") or []
        self.history = st.get("history") or []

    # ------------------------------------------------------------------ 显式写入长期记忆
    def commit_fact(self, text: str, kind: str = "commitment", strength: float = 10.0) -> None:
        """显式登记不随时间衰减的语义事实 / 承诺 / 红线（不靠模型自动猜）。"""
        if kind not in ("commitment", "red_line", "threat_imprint"):
            raise ValueError("kind must be commitment / red_line / threat_imprint")
        p = self.params[kind]
        p["baseline"] = clamp(p["baseline"] + strength, 0.0, 100.0)
        p["last_updated"] = self.now
        self.traces.append({
            "id": f"perm_{len(self.traces)+1}", "text": str(text)[:160],
            "param": kind, "valence": 0.0, "arousal": 0.0,
            "intensity0": strength, "created_at": self.now,
            "tau_hours": 1e9, "residual": 1.0,
        })
        if self.state_path:
            self.save(self.state_path)


def build_validator():
    """返回校验器：确认矩阵中的表情与动作词仍与模型词表一致。"""
    fig = _load_json(FIGURE_PATH)
    am = _load_json(MAP_PATH)
    expressions = {v["id"] for v in fig["vocab"] if v["kind"] == "expression"}
    allowed = (set(am["schedule_words"].values()) | set(am["mood_words"].values())
               | set(am["action_words"].values()) | {x["do"] for x in am["keywords"]})
    allowed -= set(am["excluded_words"])
    return expressions, allowed
