# -*- coding: utf-8 -*-
"""persona_core/core.py —— 把人格、需求、情绪、记忆、关系、语气、表情、动作、声音合成「一个人」

一个人 = 稳定自我（persona.json）+ 连续状态（情绪/遗忘/需求/关系）
       + 优先级裁决与冲突融合（priority.json）+ 一致表达（四路同源）+ 时间连续性。

流水线（每轮）：perceive → update_drives → arbitrate → regulate → compose_prompt → express → explain
无对话时由 tick() 推进作息、需求漂移与情绪衰减，保证「她一直在过日子」。
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
EMOTION_DIR = os.path.normpath(os.path.join(HERE, "..", "emotion_system"))
WORLD_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "wallpaper_world"))
sys.path.insert(0, EMOTION_DIR)
from system import EmotionMemorySystem, clamp  # noqa: E402

PERSONA_PATH = os.path.join(HERE, "persona.json")
PRIORITY_PATH = os.path.join(HERE, "priority.json")
MATRIX_PATH = os.path.join(WORLD_DIR, "emotion_matrix.json")
MAP_PATH = os.path.join(WORLD_DIR, "llm_action_map.json")


def _load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


class PersonaCore:
    """统一人格内核：所有功能按优先级融合，最终只表现为一个连贯的她。"""

    def __init__(self, state_path: str | None = None, now: float | None = None,
                 emotion_system=None, persona: dict | None = None,
                 priority: dict | None = None, matrix: dict | None = None):
        self.state_path = state_path
        self.lock = threading.RLock()  # 时间线程与事件线程共用这一把可重入锁：单写者串行化
        self._state_mtime = 0.0
        self.persona = persona or _load(PERSONA_PATH)
        self.priority = priority or _load(PRIORITY_PATH)
        self.matrix = matrix or _load(MATRIX_PATH)
        rig_map = _load(MAP_PATH)
        self.allowed_rig = (set(rig_map["schedule_words"].values())
                            | set(rig_map["mood_words"].values())
                            | set(rig_map["action_words"].values())
                            | {x["do"] for x in rig_map["keywords"]}) - set(rig_map["excluded_words"])
        self.expressions = {"expression", "rig_words", "voice_emotion", "source"}
        self.now = float(now if now is not None else time.time())
        self.emotion = emotion_system or EmotionMemorySystem(now=self.now)
        self.needs = {"satiety": 0.62, "energy": 0.72, "mood": 0.68, "boredom": 0.35}
        self.relation = {"level": 0, "attachment": 20.0, "trust": 20.0, "unresolved_conflict": 0.0}
        self.schedule_act = "idle"
        self.turn = 0
        self.last_tone: dict = {}
        self.last_resolution: dict = {}
        self.trace_log: list[dict] = []
        if state_path and os.path.isfile(state_path):
            self.load(state_path)

    def _refresh_if_external(self) -> None:
        """跨进程安全：若状态文件被命令行等其他进程写过，先重载再改，避免互相覆盖。"""
        if not self.state_path or not os.path.isfile(self.state_path):
            return
        try:
            mt = os.stat(self.state_path).st_mtime_ns
        except OSError:
            return
        if mt > self._state_mtime:
            self.load(self.state_path)

    # ------------------------------------------------------------------ 时间推进（活着的她）
    def tick(self, now: float | None = None, schedule_act: str | None = None,
             dt_hours: float | None = None) -> dict:
        """推进时间：需求漂移 + 情绪衰减/遗忘 + 日程行为覆盖（线程安全，按墙钟真实差值）。"""
        with self.lock:
            self._refresh_if_external()
            now = float(now if now is not None else time.time())
            dt = float(dt_hours if dt_hours is not None else max(0.0, (now - self.now) / 3600.0))
            self.emotion.decay(now)
            # 生理需求随时间变化；作息/吃饭由世界日程驱动
            self.needs["satiety"] = clamp(self.needs["satiety"] - dt * 0.045, 0.0, 1.0)
            if schedule_act == "sleep":
                self.needs["energy"] = clamp(self.needs["energy"] + dt * 0.12, 0.0, 1.0)
            elif schedule_act == "eat":
                self.needs["satiety"] = clamp(self.needs["satiety"] + dt * 0.35, 0.0, 1.0)
            else:
                self.needs["energy"] = clamp(self.needs["energy"] - dt * 0.035, 0.0, 1.0)
            self.needs["boredom"] = clamp(self.needs["boredom"] + dt * 0.03, 0.0, 1.0)
            # 心情受情绪底色缓慢牵引（不是每轮重置）
            top = self.emotion.top_params(limit=1)
            if top:
                target = 0.5 + 0.4 * top[0]["valence"]
                self.needs["mood"] = clamp(self.needs["mood"] + (target - self.needs["mood"]) * min(0.3, dt * 0.05), 0.0, 1.0)
            if schedule_act:
                self.schedule_act = schedule_act
            # 关系依恋随 emotion_system 同步，未消解冲突随长时间与修复行为缓慢下降
            self.relation["attachment"] = self.emotion.effective(self.emotion.params["attachment"])
            self.relation["unresolved_conflict"] = max(0.0, self.relation["unresolved_conflict"] - dt * 0.01)
            self.now = now
            return {"dt_hours": round(dt, 4), "needs": dict(self.needs),
                    "schedule_act": self.schedule_act, "relation": dict(self.relation)}

    # ------------------------------------------------------------------ 裁决
    def _level_candidates(self, obs: dict, ctx: dict) -> list[dict]:
        drives = self.persona["drives"]
        cands = []
        # P0 红线
        cands.append({"level": "P0", "active": bool(ctx["redline_pressed"]),
                      "strength": 100.0 if ctx["redline_pressed"] else 0.0, "name": "安全与红线"})
        # P1 生理刚需（阈值以下才算激活）
        need_pressure = max(
            (drives[k]["weight"] * (1.0 - self.needs[k] / drives[k]["threshold"]))
            for k in ("satiety", "energy") if self.needs[k] < drives[k]["threshold"]
        ) if any(self.needs[k] < drives[k]["threshold"] for k in ("satiety", "energy")) else 0.0
        cands.append({"level": "P1", "active": need_pressure > 0,
                      "strength": need_pressure * 100.0, "name": "生理与作息刚需"})
        # P2 人格底色永远在场（作为约束而非冲动）
        cands.append({"level": "P2", "active": True, "strength": 50.0, "name": "人格底色一致性"})
        # P3 关系边界
        rel_pressure = 0.0
        if self.relation["level"] == 0:
            rel_pressure = 60.0
        if self.relation["unresolved_conflict"] > 0.2:
            rel_pressure = max(rel_pressure, 55.0 * self.relation["unresolved_conflict"])
        cands.append({"level": "P3", "active": rel_pressure > 0,
                      "strength": rel_pressure, "name": "关系阶段与边界"})
        # P4 情绪
        emo_strength = max((x["value"] for x in obs["top_params"]), default=0.0)
        cands.append({"level": "P4", "active": emo_strength >= 8.0,
                      "strength": emo_strength, "name": "当下情绪与张力"})
        # P5 社交协作（有人在说话就在场）
        cands.append({"level": "P5", "active": bool(obs["user_text"]),
                      "strength": 30.0 if obs["user_text"] else 0.0, "name": "社交礼貌与协作"})
        # P6 自主念头
        cands.append({"level": "P6", "active": self.needs["boredom"] > drives["boredom"]["threshold"],
                      "strength": (self.needs["boredom"] - drives["boredom"]["threshold"]) * 100.0,
                      "name": "自主主动性与临时念头"})
        return cands

    def _match_rule(self, rule: dict, obs: dict, ctx: dict) -> bool:
        w = rule.get("when") or {}
        top = obs["top_params"]
        top_names = {x["name"] for x in top}
        top_max = top[0]["value"] if top else 0.0
        if "emotion_any" in w and not (top_names & set(w["emotion_any"])):
            return False
        if "value_gte" in w and top_max < w["value_gte"]:
            return False
        if "arousal_gte" in w:
            arousal = max((x["arousal"] for x in top), default=0.0)
            if arousal < w["arousal_gte"]:
                return False
        if w.get("redline_pressed") and not ctx["redline_pressed"]:
            return False
        if "need_below" in w and not any(self.needs.get(k, 1.0) < v for k, v in w["need_below"].items()):
            return False
        if w.get("attachment_gte") and self.relation["attachment"] < w["attachment_gte"]:
            return False
        if "emotion_any" in w and w.get("attachment_gte"):
            # R3 需同时满足：高依恋 + 亲昵/在意类情绪出现在激活集里
            active_names = set(obs["activated"].keys()) | {obs["judge"]["label"]}
            if not (active_names & set(w["emotion_any"])):
                return False
        if w.get("unresolved_conflict") and self.relation["unresolved_conflict"] <= 0.2:
            return False
        if w.get("judge_neutral") and obs["judge"]["label"] not in ("平静", "", None):
            return False
        if w.get("explicit_rig_command") and not ctx["explicit_rig"]:
            return False
        if "relation_level" in w and self.relation["level"] != w["relation_level"]:
            return False
        return True

    def _arbitrate(self, obs: dict, ctx: dict) -> dict:
        cands = self._level_candidates(obs, ctx)
        active = [c for c in cands if c["active"]]
        dominant = max(active, key=lambda c: (int(c["level"][1:]), c["strength"]))
        fired = []
        face = None
        rig_prefer: list[str] = []
        tone_parts: list[str] = []
        tension = "无"
        mode = "natural"
        memory_refs = True
        for rule in self.priority["conflict_rules"]:
            if not self._match_rule(rule, obs, ctx):
                continue
            fired.append(rule["id"])
            then = rule["then"]
            mode = then.get("mode", mode)
            if "face" in then:
                face = then["face"]
            if "rig_prefer" in then:
                rig_prefer = [w for w in then["rig_prefer"] if w in self.allowed_rig]
            if "tone" in then:
                tone_parts.append(then["tone"])
            if "memory_refs" in then:
                memory_refs = then["memory_refs"]
            if rule.get("tension") and rule["tension"] != "无":
                tension = rule["tension"]
        # 没有规则命中时，若 P1/P3/P0 激活也记下张力来源
        if tension == "无" and dominant["level"] in ("P0", "P1", "P3"):
            tension = f"{dominant['name']}约束了表达"
        return {
            "dominant_level": dominant["level"], "dominant_name": dominant["name"],
            "candidates": cands, "rules_fired": fired, "mode": mode,
            "face": face, "rig_prefer": rig_prefer,
            "tone_directive": "；".join(tone_parts), "tension": tension,
            "memory_refs": memory_refs,
        }

    # ------------------------------------------------------------------ 稳定→动态提示词
    def _compose_prompt(self, obs: dict, res: dict) -> tuple[str, str]:
        idn = self.persona["identity"]
        v = self.persona["voice_anchor"]
        big5 = self.persona["big_five"]
        stable = (
            f"【她是谁】{idn['name']}：{idn['role']}。{idn['self_concept']}\n"
            f"【人格底色】开放性{big5['openness']} 尽责{big5['conscientiousness']} "
            f"外向{big5['extraversion']} 宜人{big5['agreeableness']} 情绪敏感{big5['neuroticism']}；"
            f"依恋风格：{self.persona['attachment']['style']}。\n"
            f"【说话锚点】{v['tone']}；句长{v['sentence_len'][0]}–{v['sentence_len'][1]}字；"
            f"习惯：{'、'.join(v['habits'])}；禁止：{'、'.join(v['forbidden'])}。\n"
            f"【不可越过的红线】{'；'.join(self.persona['values_and_redlines']['redlines'])}\n"
        )
        dyn = []
        lvl = self.relation["level"]
        rel_txt = ("刚认识，不必装熟、不引用过往共同经历" if lvl == 0
                   else f"关系等级 {lvl}，依恋度 {round(self.relation['attachment'])}")
        if self.relation["unresolved_conflict"] > 0.2:
            rel_txt += "；仍有未消解的小别扭，不假装没发生"
        dyn.append(f"【此刻关系】{rel_txt}")
        dyn.append(f"【生活状态】{self.schedule_act}；饱腹{self.needs['satiety']:.2f} "
                   f"精力{self.needs['energy']:.2f} 心情{self.needs['mood']:.2f} 无聊{self.needs['boredom']:.2f}")
        if obs["tone_text"]:
            dyn.append(f"【说话方式（只影响本次语气）】{obs['tone_text']}")
        if res["tone_directive"]:
            dyn.append(f"【本次裁决约束】{res['tone_directive']}；内在张力：{res['tension']}（不要直接说出来）")
        if res["memory_refs"] and obs["prompt"].find("她还记得：") >= 0:
            for line in obs["prompt"].splitlines():
                if line.startswith("她还记得："):
                    dyn.append(f"【记忆】{line}")
                    break
        dyn.append("【输出】只输出 JSON：{\"reply\":\"≤60字的气泡台词\",\"mood\":\"calm|happy|sad|shy|angry|sleepy\",\"action\":\"talk|eat|sleep|work|idle\",\"rig\":\"从允许动作词选1个\"}；不复述内部状态词。")
        return stable, "\n".join(dyn)

    # ------------------------------------------------------------------ 情绪调节与惯性
    def _regulate(self, res: dict, obs: dict, explicit_rig: str) -> tuple[str, list[str], str, dict]:
        judge_label = obs["judge"]["label"]
        primary = judge_label if (judge_label in self.matrix["fuzzy_19"] or judge_label in self.matrix["seven_emotions"]) else None
        avatar = self.emotion.to_avatar(turn_activated=obs["activated"], primary=primary)
        face = res["face"] or avatar["expression"]
        rig = res["rig_prefer"] or avatar["rig_words"]
        voice = avatar["voice_emotion"]
        if res["mode"] in ("restrained", "guarded", "need_first"):
            voice = "calm"
        # R6 显式动作指令优先于情绪动作建议
        if explicit_rig:
            rig = [explicit_rig] + [w for w in rig if w != explicit_rig]
        # 语气惯性：单轮 11 杠杆跳变受限，不做情绪过山车
        max_jump = float(self.priority["regulation"]["inertia"].get("tone_max_jump", 0.35))
        blended = {}
        for k, val in obs["tone"].items():
            prev = self.last_tone.get(k, val)
            blended[k] = round(clamp(val, prev - max_jump, prev + max_jump), 4)
        return face, rig[:3], voice, blended

    # ------------------------------------------------------------------ 主入口
    def converse(self, user_text: str, reply_text: str = "", now: float | None = None,
                 explicit_rig: str = "", redline_pressed: bool = False,
                 schedule_act: str | None = None, persist: bool = True) -> dict:
        """一次对话 → 统一人格裁决 → 一致的四路表现 + 可解释轨迹（线程安全）。"""
        with self.lock:
            self._refresh_if_external()
            now = float(now if now is not None else time.time())
            self.tick(now, schedule_act=schedule_act)
            obs = self.emotion.observe(user_text, reply_text=reply_text, now=now)
            ctx = {
                "redline_pressed": redline_pressed,
                "explicit_rig": explicit_rig if explicit_rig in self.allowed_rig else "",
            }
            res = self._arbitrate(obs, ctx)
            face, rig, voice, tone = self._regulate(res, obs, ctx["explicit_rig"])

            # 关系随对话演化：亲近抬依恋与关系等级，未消解冲突随和解下降
            if any(w in str(user_text) for w in ("喜欢", "爱你", "抱抱", "夸", "真好", "想你")):
                self.relation["attachment"] = self.emotion.effective(self.emotion.params["attachment"])
                self.relation["trust"] = clamp(self.relation["trust"] + 0.5, 0.0, 100.0)
                if self.relation["attachment"] >= 35 and self.relation["level"] < 1:
                    self.relation["level"] = 1
            if res["mode"] in ("guarded", "restrained"):
                self.relation["unresolved_conflict"] = clamp(self.relation["unresolved_conflict"] + 0.15, 0.0, 1.0)
            if any(w in str(user_text) for w in ("对不起", "和好", "别生气", "没事了")):
                self.relation["unresolved_conflict"] = max(0.0, self.relation["unresolved_conflict"] - 0.5)

            stable, dynamic = self._compose_prompt(obs, res)
            result = {
                "turn": self.turn + 1,
                "judge": obs["judge"]["label"],
                "top_params": obs["top_params"],
                "resolution": res,
                "expression": face,
                "rig": rig,
                "voice_emotion": voice,
                "tone": tone,
                "tone_text": obs["tone_text"],
                "prompt_stable": stable,
                "prompt_dynamic": dynamic,
                "prompt": stable + "\n" + dynamic,
                "needs": dict(self.needs),
                "relation": dict(self.relation),
                "explain": self.explain(res, obs, face, rig),
            }
            self.last_tone = tone
            self.last_resolution = res
            self.turn += 1
            self.trace_log.append(result["explain"])
            if persist and self.state_path:
                self.save(self.state_path)
            return result

    def begin_turn(self, user_text: str, context: dict | None = None,
                   explicit_rig: str = "", redline_pressed: bool = False,
                   now: float | None = None) -> dict:
        """锁内完成「世界状态同步 → 情绪识别 → 优先级裁决 → 四路表现 → 提示词」。

        调用方必须在锁外执行耗时的网络 API 请求，再调用 commit_turn 落盘。
        这样时间线程每 10s 的 tick 与对话事件不会互相覆盖，也不会被 API 延迟阻塞。
        """
        ctx = dict(context or {})
        with self.lock:
            # 世界是需求的权威来源：只从世界 → 内核单向同步，内核不反向写世界
            needs = ctx.get("needs") or {}
            for k in ("satiety", "energy", "mood", "boredom"):
                if k in needs:
                    try:
                        self.needs[k] = clamp(float(needs[k]), 0.0, 1.0)
                    except (TypeError, ValueError):
                        pass
            out = self.converse(user_text, now=now, explicit_rig=explicit_rig,
                                redline_pressed=redline_pressed,
                                schedule_act=ctx.get("schedule_act"), persist=False)
            out["rig_source"] = (
                "explicit" if (explicit_rig and out["rig"] and out["rig"][0] == explicit_rig)
                else f"mode:{out['resolution']['mode']}"
            )
            out["rig_word"] = out["rig"][0] if out["rig"] else "neutral"
            return out

    def commit_turn(self, decision: dict, reply_text: str = "", source: str = "api") -> dict:
        """锁外 API 返回后，补记台词并原子落盘；API 失败也要落盘已发生的情绪变化。"""
        with self.lock:
            decision["reply"] = reply_text
            decision["source"] = source
            if decision.get("explain"):
                decision["explain"]["reply"] = reply_text[:80]
                decision["explain"]["source"] = source
            self.save()
            return decision

    def status(self) -> dict:
        with self.lock:
            self._refresh_if_external()
            return {
                "turn": self.turn,
                "now": self.now,
                "needs": dict(self.needs),
                "relation": dict(self.relation),
                "schedule_act": self.schedule_act,
                "top_params": self.emotion.top_params(limit=5),
                "last_explain": copy.deepcopy(self.trace_log[-1]) if self.trace_log else None,
                "state_path": self.state_path,
            }

    @staticmethod
    def explain(res: dict, obs: dict, face: str, rig: list[str]) -> dict:
        return {
            "dominant": f"{res['dominant_level']} {res['dominant_name']}",
            "rules_fired": res["rules_fired"],
            "mode": res["mode"],
            "tension": res["tension"],
            "expression": face,
            "rig": rig,
            "judge": obs["judge"]["label"],
            "top_emotions": [(x["name"], x["value"]) for x in obs["top_params"][:3]],
        }

    # ------------------------------------------------------------------ 持久化
    def snapshot(self) -> dict:
        return {
            "turn": self.turn, "now": self.now,
            "needs": copy.deepcopy(self.needs),
            "relation": copy.deepcopy(self.relation),
            "schedule_act": self.schedule_act,
            "last_tone": copy.deepcopy(self.last_tone),
            "last_resolution": copy.deepcopy(self.last_resolution),
            "emotion": self.emotion.snapshot(),
            "trace_log": copy.deepcopy(self.trace_log[-60:]),
        }

    @staticmethod
    def _atomic_write_json(path: str, data: dict) -> None:
        """临时文件 + fsync + os.replace：服务被强杀也不会留下半截 JSON。"""
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".persona_tmp_", suffix=".json", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def save(self, path: str | None = None) -> None:
        path = path or self.state_path
        if not path:
            return
        with self.lock:
            self._atomic_write_json(path, self.snapshot())
            try:
                self._state_mtime = os.stat(path).st_mtime_ns
            except OSError:
                pass

    def load(self, path: str) -> None:
        with self.lock:
            with open(path, "r", encoding="utf-8") as f:
                st = json.load(f)
            self.turn = int(st.get("turn", 0))
            self.now = float(st.get("now", self.now))
            self.needs.update(st.get("needs") or {})
            self.relation.update(st.get("relation") or {})
            self.schedule_act = st.get("schedule_act", self.schedule_act)
            self.last_tone = st.get("last_tone") or {}
            self.last_resolution = st.get("last_resolution") or {}
            self.trace_log = st.get("trace_log") or []
            if st.get("emotion"):
                self.emotion.load_dict(st["emotion"])
            try:
                self._state_mtime = os.stat(path).st_mtime_ns
            except OSError:
                pass
