#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""world_sim.py —— 海面小屋 · 世界模拟器（她真的住在这里）

不是循环动画，是一个持续的、会存档的世界：
  - 固定世界：3400×1080 的「海面小屋」，5 个点位（书桌 / 飘窗 / 饭盆 / 懒人沙发 / 书架）
  - 她的作息：按真实时间执行日程（schedule.json 可覆盖内置日程）
  - 需求系统：饱腹、精力、心情、无聊随时间变化；饿了去吃饭盆里的白饭、困了回沙发睡、
    无聊了去听唱片；饭盆空了会失望地跑去飘窗
  - 物体状态：台灯 / 饭盆（白饭）/ 唱片机 / 窗外天气（按天固定，雨天画雨）
  - 持久化：world_state.json（关掉服务再开，她还在原来的地方，继续过日子）
  - 互动：interact(text) 调大脑（必接云端 API / 本地模型，无台词桥兜底）；brain 内的第三版
    人格内核按「显式动作指令 > 情绪矩阵 > 大模型」裁决 rig，气泡 + 动作 + 心情，
    并让“摄像机”自动推近她 5 秒

被 world_server.py 调用；也可以单独跑：python world_sim.py 看状态快照
"""
import copy
import inspect
import json
import os
import random
import sys
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(ROOT, "world_state.json")
SCHEDULE_PATH = os.path.join(ROOT, "schedule.json")

# 优先用同目录的 brain/（发布包/独立仓库），没有就退回旧工作区的 ../digital-life/brain
_brain_cands = [os.path.join(ROOT, "brain"), os.path.normpath(os.path.join(ROOT, "..", "digital-life", "brain"))]
BRAIN_DIR = next((p for p in _brain_cands if os.path.isdir(p)), _brain_cands[-1])
if BRAIN_DIR not in sys.path:
    sys.path.insert(0, BRAIN_DIR)
try:
    import brain as brain_mod
except Exception as _e:  # noqa: BLE001
    brain_mod = None
    _BRAIN_ERR = _e

# ----------------------------------------------------------------------------- 世界常量
WORLD_W = 3400
WORLD_H = 1080
FLOOR_Y = 930

ZONES = {
    "desk":   {"x": 470,  "name": "书桌"},
    "window": {"x": 1120, "name": "飘窗"},
    "bowl":   {"x": 1780, "name": "饭盆"},
    "sofa":   {"x": 2480, "name": "懒人沙发"},
    "shelf":  {"x": 3040, "name": "书架"},
}

# 内置日程（真实时间；被 schedule.json 覆盖）
BUILTIN_SCHEDULE = [
    {"start": "07:00", "end": "09:00", "zone": "window", "label": "看日出和海", "act": "look"},
    {"start": "09:00", "end": "11:30", "zone": "desk",   "label": "在书桌上看书", "act": "work"},
    {"start": "11:30", "end": "12:30", "zone": "bowl",   "label": "午饭：白饭", "act": "eat"},
    {"start": "12:30", "end": "14:00", "zone": "window", "label": "飘窗上发呆", "act": "look"},
    {"start": "14:00", "end": "16:30", "zone": "desk",   "label": "写写画画", "act": "work"},
    {"start": "16:30", "end": "18:00", "zone": "sofa",   "label": "听唱片", "act": "music"},
    {"start": "18:00", "end": "19:00", "zone": "bowl",   "label": "晚饭：白饭", "act": "eat"},
    {"start": "19:00", "end": "22:30", "zone": "sofa",   "label": "窝在沙发上", "act": "idle"},
    {"start": "22:30", "end": "07:00", "zone": "sofa",   "label": "睡觉", "act": "sleep"},
]

ACT_CLIP = {"work": "work", "think": "think", "look": "look_around", "idle": "idle_breath",
            "eat": "eat_rice", "sleep": "sleep_loop", "music": "dance", "dance": "dance"}
ACTION_TO_CLIP = {"happy": "pat_happy", "surprised": "startle", "sleep": "sleep_loop",
                  "idle": "idle_breath", "talk": "bubble", "walk": "look_around"}

# 大模型 → 人工绑骨模型（Coopanion-DeepSeek-Whale-Plus）动作/表情映射表
RIG_MAP_PATH = os.path.join(ROOT, "llm_action_map.json")
try:
    with open(RIG_MAP_PATH, "r", encoding="utf-8") as _f:
        RIG_MAP = json.load(_f)
except Exception:  # noqa: BLE001
    RIG_MAP = {}
ALLOWED_RIG_WORDS = (
    set((RIG_MAP.get("schedule_words") or {}).values())
    | set((RIG_MAP.get("mood_words") or {}).values())
    | set((RIG_MAP.get("action_words") or {}).values())
) - set(RIG_MAP.get("excluded_words") or [])
if RIG_MAP.get("default_word"):
    ALLOWED_RIG_WORDS.add(RIG_MAP["default_word"])


def resolve_rig_word(rig="", schedule_act=""):
    """互动时的动作词直接由大模型给出（rig 字段），本地不再做关键词/台词推断；
    仅日程待机时用 schedule_words 表把日程动作映射成基础姿态。"""
    rid = str(rig or "").strip().lower()
    if rid and rid in ALLOWED_RIG_WORDS:
        return rid, "llm"
    if schedule_act:
        w = (RIG_MAP.get("schedule_words") or {}).get(str(schedule_act).lower())
        if w and w in ALLOWED_RIG_WORDS:
            return w, f"schedule:{schedule_act}"
    return RIG_MAP.get("default_word", "neutral"), "default"


def _clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def _hhmm_to_min(s):
    try:
        h, m = str(s).split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return 0


def local_clock():
    lt = time.localtime()
    return lt.tm_hour * 60 + lt.tm_min + lt.tm_sec / 60.0, time.strftime("%Y-%m-%d", lt)


def _in_block(clock, start_m, end_m):
    if start_m <= end_m:
        return start_m <= clock < end_m
    return clock >= start_m or clock < end_m  # 跨午夜


def load_schedule():
    """读取 schedule.json（若存在）否则用内置日程。格式见 schedule.example.json。"""
    if os.path.exists(SCHEDULE_PATH):
        try:
            data = json.load(open(SCHEDULE_PATH, "r", encoding="utf-8"))
            blocks = data.get("blocks") if isinstance(data, dict) else data
            out = []
            for b in blocks or []:
                if not b.get("start") or not b.get("end") or b.get("zone") not in ZONES:
                    continue
                out.append({"start": b["start"], "end": b["end"], "zone": b["zone"],
                            "label": str(b.get("label") or ZONES[b["zone"]]["name"]),
                            "act": b.get("act") or _infer_act(b["zone"], str(b.get("label") or ""))})
            if out:
                return out, "schedule.json"
        except Exception as e:  # noqa: BLE001
            print(f"[world] schedule.json 读取失败，改用内置日程：{e}")
    return [dict(b) for b in BUILTIN_SCHEDULE], "builtin"


def _infer_act(zone, label):
    if "睡" in label:
        return "sleep"
    if any(k in label for k in ("唱片", "听", "音乐")):
        return "music"
    return {"desk": "work", "window": "look", "bowl": "eat", "sofa": "idle", "shelf": "think"}.get(zone, "idle")


def block_at(clock, schedule):
    for b in schedule:
        if _in_block(clock, _hhmm_to_min(b["start"]), _hhmm_to_min(b["end"])):
            return b
    return schedule[0]


def _is_night(clock):
    return clock >= 19.5 * 60 or clock < 6 * 60


def _weather_for_day(day):
    r = random.Random("dlife-weather-" + day)
    return r.choice(["clear", "clear", "clear", "cloudy", "rain"])


class World:
    def __init__(self, reset=False):
        self.lock = threading.RLock()
        self.schedule, self.schedule_source = load_schedule()
        self.brain = None
        self._brain_err = None
        if brain_mod is not None:
            try:
                self.brain = brain_mod.Brain(brain_mod.load_config())
            except Exception as e:  # noqa: BLE001
                self._brain_err = e
        else:
            self._brain_err = _BRAIN_ERR
        self.state = self._load(reset)
        self._last_save = 0.0
        self._hungry_nag_at = 0.0
        self.save(force=True)

    # ------------------------------------------------------------------ state 初始化 / 恢复
    def _fresh_state(self):
        now = time.time()
        clock, day = local_clock()
        blk = block_at(clock, self.schedule)
        zone = blk["zone"]
        act = blk.get("act") or "idle"
        return {
            "version": 1,
            "created_at": now,
            "now": now,
            "tick": 0,
            "day": day,
            "clock_min": round(clock, 2),
            "weather": _weather_for_day(day),
            "pet": {
                "x": ZONES[zone]["x"], "target_x": ZONES[zone]["x"], "facing": 1,
                "zone": zone, "act": act, "label": blk["label"],
                "clip": ACT_CLIP.get(act, "idle_breath"), "clip_since": now, "mood": "calm",
                "rig": {"word": resolve_rig_word(schedule_act=act)[0], "at": now,
                        "source": "schedule", "scheme": RIG_MAP.get("default_scheme", "deepseek-maid")},
                "rig_until": 0.0,
            },
            "needs": {"satiety": 0.62, "energy": 0.72, "mood": 0.68, "boredom": 0.35},
            "objects": {"lamp_on": _is_night(clock), "bowl_full": True, "record_playing": act == "music",
                        "bowl_refill_at": 0.0},
            "bubble": {"text": "", "until": 0.0, "source": ""},
            "focus_until": 0.0,
            "interactions_total": 0,
            "schedule_source": self.schedule_source,
            "memory": [{"t": now, "text": "她搬进了海面小屋。"}],
            "last_event": "她搬进了海面小屋。",
        }

    def _load(self, reset):
        if not reset and os.path.exists(STATE_PATH):
            try:
                old = json.load(open(STATE_PATH, "r", encoding="utf-8"))
                if isinstance(old, dict) and old.get("pet") and old.get("needs"):
                    return self._resume(old)
            except Exception as e:  # noqa: BLE001
                print(f"[world] 存档损坏，重新开始：{e}")
        return self._fresh_state()

    def _resume(self, old):
        st = copy.deepcopy(self._fresh_state())
        now = time.time()
        clock, day = local_clock()
        # 保留“她”的位置与需求（跨重启连续）
        for k in ("pet", "needs", "objects", "interactions_total", "memory", "created_at", "tick"):
            if k in old:
                st[k] = old[k]
        pet = st["pet"]
        pet.setdefault("x", ZONES["window"]["x"])
        pet["target_x"] = ZONES[pet.get("zone", "window")]["x"] if pet.get("zone") in ZONES else ZONES["window"]["x"]
        st["objects"].setdefault("bowl_refill_at", 0.0)
        st["objects"].setdefault("lamp_on", False)
        st["objects"].setdefault("record_playing", False)
        # 时间过去了：需求按离线小时数粗略漂移（最多按 8 小时算）
        gap_h = min(max(0.0, (now - float(old.get("now", now))) / 3600.0), 8.0)
        if gap_h > 0.01:
            n = st["needs"]
            n["satiety"] = _clamp(n.get("satiety", 0.5) - 0.085 * gap_h)
            n["boredom"] = _clamp(n.get("boredom", 0.4) + 0.12 * gap_h)
            n["energy"] = _clamp(n.get("energy", 0.6) + (0.30 if _is_night(clock) else -0.06) * gap_h)
            st["memory"].append({"t": now, "text": f"你离开了 {gap_h:.2f} 小时，她自己在小屋里过。"})
        st["memory"] = (st.get("memory") or [])[-40:]
        st["bubble"] = {"text": "", "until": 0.0, "source": ""}
        st["focus_until"] = 0.0
        st["now"] = now
        st["day"] = day
        st["clock_min"] = round(clock, 2)
        st["weather"] = _weather_for_day(day)
        st["schedule_source"] = self.schedule_source
        return st

    # ------------------------------------------------------------------ helpers
    def log(self, text, now=None):
        now = now or time.time()
        clock, _ = local_clock()
        hh, mm = int(clock // 60), int(clock % 60)
        entry = {"t": now, "text": f"{hh:02d}:{mm:02d} {text}"}
        self.state["memory"].append(entry)
        self.state["memory"] = self.state["memory"][-40:]
        self.state["last_event"] = entry["text"]

    def _set_pet(self, clip, now, label=None):
        pet = self.state["pet"]
        if pet.get("clip") != clip:
            pet["clip"] = clip
            pet["clip_since"] = now
        if label:
            pet["label"] = label

    def save(self, force=False):
        with self.lock:
            if not force and time.time() - self._last_save < 2.0:
                return
            self._last_save = time.time()
            tmp = STATE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, STATE_PATH)

    # ------------------------------------------------------------------ tick
    def tick(self, dt=0.5):
        with self.lock:
            now = time.time()
            s = self.state
            clock, day = local_clock()
            if s.get("day") != day:
                s["weather"] = _weather_for_day(day)
            s["day"] = day
            s["clock_min"] = round(clock, 2)
            s["now"] = now
            s["tick"] = int(s.get("tick", 0)) + 1
            pet, n, obj = s["pet"], s["needs"], s["objects"]
            dt_h = dt / 3600.0

            # ---- 需求漂移 ----
            sleeping = (pet.get("act") == "sleep") or (pet.get("clip") == "sleep_loop")
            n["satiety"] = _clamp(n.get("satiety", 0.5) - (0.03 if sleeping else 0.085) * dt_h)
            n["boredom"] = _clamp(n.get("boredom", 0.4) + (0.01 if sleeping else 0.13) * dt_h)
            n["energy"] = _clamp(n.get("energy", 0.6) + (0.34 if sleeping else -0.075) * dt_h)
            mood_delta = 0.0
            if obj.get("record_playing"):
                mood_delta += 0.05 * dt_h
            if n["satiety"] < 0.2:
                mood_delta -= 0.06 * dt_h
            n["mood"] = _clamp(n.get("mood", 0.6) + mood_delta)

            # ---- 饭盆自动补饭（隔一段时间会“又出现一碗白饭”） ----
            if not obj.get("bowl_full", True) and obj.get("bowl_refill_at") and now >= obj["bowl_refill_at"]:
                obj["bowl_full"] = True
                obj["bowl_refill_at"] = 0.0
                self.log("饭盆里又多了一碗白饭（是谁偷偷添的？）", now)

            # ---- 互动中：停在原地回应，不执行日程 ----
            interacting = now < float(s.get("focus_until", 0) or 0)
            if interacting:
                self._tick_movement(pet, now, dt, allow_move=False)
                # 保持互动设定的 clip
                return

            # ---- 选当前要做的事 ----
            blk = block_at(clock, self.schedule)
            target_zone = blk["zone"]
            act = blk.get("act") or _infer_act(blk["zone"], blk["label"])
            label = blk["label"]
            reason = "日程"

            # 需求覆盖（优先级：困 > 饿 > 无聊）
            # 回滞：已经在睡就睡到精力回到 0.55，避免在 0.2 阈值附近反复 睡↔无聊 抖动
            if (n["energy"] < 0.2 and act != "sleep") or (sleeping and n["energy"] < 0.55):
                target_zone, act, label, reason = "sofa", "sleep", "太困了，先睡一会儿", "困"
            elif n["satiety"] < 0.24 and act != "eat":
                if obj.get("bowl_full", True):
                    target_zone, act, label, reason = "bowl", "eat", "肚子饿，去吃白饭", "饿"
                else:
                    target_zone, act, label, reason = "window", "look", "饭盆空了……只能看海解馋", "饿·没饭"
            elif n["boredom"] > 0.88 and reason == "日程" and act not in ("sleep", "music", "dance"):
                target_zone, act, label, reason = "sofa", "music", "好无聊，去放张唱片", "无聊"

            # 实际吃饭前先确认饭盆有饭
            if act == "eat" and pet.get("zone") == "bowl" and abs(pet["x"] - ZONES["bowl"]["x"]) < 10 \
                    and not obj.get("bowl_full", True):
                target_zone, act, label = "window", "look", "没饭了，去飘窗吹吹风"

            pet["target_x"] = ZONES[target_zone]["x"]
            arrived = abs(pet["x"] - pet["target_x"]) <= 8

            # ---- 到达行为 / 状态效果 ----
            if act == "eat" and arrived:
                if not pet.get("_ate_flag"):
                    pet["_ate_flag"] = True
                    if obj.get("bowl_full", True):
                        n["satiety"] = _clamp(n["satiety"] + 0.5)
                        n["mood"] = _clamp(n["mood"] + 0.08)
                        obj["bowl_full"] = False
                        obj["bowl_refill_at"] = now + 2.5 * 3600
                        self.log("吃了一碗白饭，饱了。", now)
                    else:
                        self.log("饭盆空了……她有点失落。", now)
            elif act != "eat":
                pet["_ate_flag"] = False

            # ---- 场景物体 ----
            obj["record_playing"] = (act in ("music", "dance") and arrived)
            # 听唱片真的能解闷，否则无聊值一旦过 0.88 就永远停在「放唱片」
            if obj["record_playing"]:
                n["boredom"] = _clamp(n["boredom"] - 0.45 * dt_h)
            want_lamp = (act != "sleep") and (_is_night(clock) or act in ("work", "think") or (clock >= 17 * 60 and arrived))
            obj["lamp_on"] = bool(want_lamp)

            # ---- 行为切换日志（只在（区域/动作）意义上变化时记） ----
            prev_key = pet.get("_act_key")
            new_key = f"{target_zone}/{act}"
            if new_key != prev_key and arrived:
                pet["_act_key"] = new_key
                zone_change = prev_key is None or prev_key.split("/")[0] != target_zone
                if zone_change:
                    self.log(f"走到{ZONES[target_zone]['name']}：{label}", now)
                elif reason != "日程":
                    self.log(f"{label}", now)

            # ---- 移动 + 动作 ----
            self._tick_movement(pet, now, dt, target_zone=target_zone, act=act, label=label, arrived=arrived)
            pet["zone"] = target_zone if arrived else pet.get("zone")
            if arrived:
                pet["zone"] = target_zone
                pet["act"] = act
                clip = ACT_CLIP.get(act, "idle_breath")
                # 吃饭吃完后仍坐在饭盆边消化一会儿
                self._set_pet(clip, now, label)
                # 互动表情/动作过期后，日程动作接管骨骼模型
                if now >= pet.get("rig_until", 0.0):
                    w, src = resolve_rig_word(schedule_act=act)
                    if pet.get("rig", {}).get("word") != w:
                        pet["rig"] = {"word": w, "at": now, "source": src,
                                      "scheme": RIG_MAP.get("default_scheme", "deepseek-maid")}
            else:
                pet["act"] = "walk"
                self._set_pet("walk", now, f"正在走去{ZONES[target_zone]['name']}…")

            if time.time() - self._last_save > 2.0:
                self.save()

    def _tick_movement(self, pet, now, dt, target_zone=None, act=None, label=None, arrived=None, allow_move=True):
        tx = float(pet.get("target_x", pet["x"]))
        x = float(pet.get("x", tx))
        dist = tx - x
        if allow_move and abs(dist) > 8:
            step = min(abs(dist), 250.0 * dt)
            pet["x"] = round(x + (step if dist > 0 else -step), 2)
            pet["facing"] = 1 if dist > 0 else -1
            if pet.get("clip") != "walk":
                pet["clip"] = "walk"
                pet["clip_since"] = now
        elif allow_move and abs(dist) <= 8:
            pet["x"] = round(tx, 2)

    # ------------------------------------------------------------------ 对外：互动
    def _brain_context(self):
        """把世界权威状态喂给 brain 内的人格内核（需求以世界为准，内核不反向写）。"""
        ctx = {"needs": dict(self.state.get("needs") or {})}
        try:
            clock, _ = local_clock()
            blk = block_at(clock, self.schedule)
            if blk.get("act"):
                ctx["schedule_act"] = str(blk["act"])
        except Exception:  # noqa: BLE001
            pass
        return ctx

    def _call_brain(self, text):
        """兼容新版 Brain.reply(text, context=...) 与旧版/自测 FakeBrain 的单参 reply(text)。"""
        fn = getattr(self.brain, "reply", None)
        try:
            params = inspect.signature(fn).parameters
            accepts_ctx = "context" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            accepts_ctx = False
        if accepts_ctx:
            return fn(text, context=self._brain_context())
        return fn(text)

    def interact(self, text):
        text = str(text or "").strip()[:200]
        if not text:
            return {"ok": False, "error": "text required"}
        reply, mood, action, ocall_rig, source, warning = "", "calm", "talk", "", "error", None
        brain_rig_source, expression, voice_emotion, emotion_judge = "", "", "", ""
        direction, manner, constraint_verdict, constraint_reason = "", "", "", ""
        facing_override, expr_seconds = None, None
        if self.brain is not None:
            try:
                r = self._call_brain(text)
                reply = str(r.get("reply") or "").strip()
                mood = r.get("mood") or "calm"
                action = r.get("action") or "talk"
                ocall_rig = str(r.get("rig") or "").strip().lower()
                source = r.get("source") or "error"
                warning = r.get("warning") or r.get("error")
                brain_rig_source = str(r.get("rig_source") or "").strip()
                expression = str(r.get("expression") or "").strip()
                voice_emotion = str(r.get("voice_emotion") or "").strip()
                emotion_judge = str(r.get("emotion_judge") or "").strip()
                direction = str(r.get("direction") or "").strip()
                manner = str(r.get("manner") or "").strip()
                constraint_verdict = str(r.get("verdict") or "").strip()
                constraint_reason = str(r.get("reason") or "").strip()
                fo = r.get("facing_override")
                facing_override = int(fo) if fo in (-1, 1) else None
                es = r.get("expr_seconds")
                expr_seconds = float(es) if isinstance(es, (int, float)) and es > 0 else None
            except Exception as e:  # noqa: BLE001
                source = "error"
                warning = f"大脑出错：{e}"
        else:
            source = "error"
            warning = "brain 模块未加载"
        if not reply:
            # 没有大模型就不编台词：直接把接通失败的原因摆出来
            reply = "（大模型没接通：" + str(warning or "未配置") + "）"
        if len(reply) > 64:
            reply = reply[:63] + "…"
        clip = ACTION_TO_CLIP.get(str(action).lower(), "bubble")
        rig_word, rig_src = resolve_rig_word(rig=ocall_rig)
        # brain 人格内核给出的来源（explicit/emotion:xx/llm）比世界层通用标记 "llm" 更精确；
        # 只有该词通过世界白名单校验（rig_src=="llm"）时才采用，否则保留 default/schedule 判定。
        if rig_src == "llm" and brain_rig_source:
            rig_src = brain_rig_source
        now = time.time()
        with self.lock:
            s = self.state
            pet = s["pet"]
            pet["clip"] = clip
            pet["clip_since"] = now
            pet["mood"] = mood
            rig_info = {"word": rig_word, "at": now, "source": rig_src,
                        "scheme": RIG_MAP.get("default_scheme", "deepseek-maid")}
            if expression:
                rig_info["expression"] = expression
            if voice_emotion:
                rig_info["voice_emotion"] = voice_emotion
            if direction:
                rig_info["direction"] = direction
            if manner:
                rig_info["manner"] = manner
            if constraint_verdict:
                rig_info["verdict"] = constraint_verdict
            if constraint_reason:
                rig_info["reason"] = constraint_reason
            if facing_override is not None:
                rig_info["facing_override"] = facing_override
                pet["facing"] = facing_override
            if expr_seconds is not None:
                rig_info["expr_seconds"] = expr_seconds
            pet["rig"] = rig_info
            pet["rig_until"] = now + 6.0
            pet["label"] = "在听你说话"
            pet["act"] = "interact"
            s["bubble"] = {"text": reply, "until": now + 6.0, "source": source, "mood": mood}
            s["focus_until"] = now + 5.6
            s["interactions_total"] = int(s.get("interactions_total", 0)) + 1
            n = s["needs"]
            if mood == "happy":
                n["mood"] = _clamp(n["mood"] + 0.06)
                n["boredom"] = _clamp(n["boredom"] - 0.14)
            elif mood == "sad":
                n["mood"] = _clamp(n["mood"] - 0.03)
            else:
                n["mood"] = _clamp(n["mood"] + 0.02)
                n["boredom"] = _clamp(n["boredom"] - 0.1)
            self.log(f"你：「{text[:18]}」 → 她回了：「{reply[:26]}」", now)
            self.save(force=True)
        return {"ok": True, "reply": reply, "mood": mood, "action": action, "source": source,
                "warning": warning, "rig_word": rig_word, "rig_source": rig_src,
                "expression": expression, "voice_emotion": voice_emotion, "emotion_judge": emotion_judge,
                "direction": direction, "manner": manner, "verdict": constraint_verdict,
                "reason": constraint_reason, "facing_override": facing_override,
                "expr_seconds": expr_seconds}

    def feed(self, refill=True):
        """给饭盆添饭（测试/控制台用）。"""
        with self.lock:
            self.state["objects"]["bowl_full"] = bool(refill)
            self.state["objects"]["bowl_refill_at"] = 0.0
            self.log("饭盆被添满了白饭。" if refill else "饭盆被清空了。")
            self.save(force=True)
        return {"ok": True, "bowl_full": self.state["objects"]["bowl_full"]}

    def public_state(self):
        with self.lock:
            s = copy.deepcopy(self.state)
            s["now"] = time.time()
            s["schedule_source"] = self.schedule_source
            return s


if __name__ == "__main__":
    w = World(reset="--reset" in sys.argv)
    print(json.dumps(w.public_state(), ensure_ascii=False, indent=1)[:2600])
