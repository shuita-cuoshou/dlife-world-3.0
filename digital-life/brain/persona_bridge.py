#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""persona_bridge.py —— 第三版人格内核（persona_core + emotion_system）与 brain 主干之间的接线扩展

定位：brain.py 主干的扩展模块，不发网络请求、不调大模型，只做四件事：
1. 加载 ``情绪状态引擎/persona_core/core.py`` 的 PersonaCore（情绪/遗忘/人格/优先级裁决/四路同源表达）。
2. 从 ``wallpaper_world/llm_action_map.json`` 的 ``explicit_commands`` 本地确定性识别
   「显式动作指令」（最长词优先），不靠大模型猜。
3. 每轮对话先跑一次人格内核，产出注入当次 system_prompt 的人格/情绪提示块与情绪动作候选。
4. 大模型返回后对最终 rig 做裁决，优先级（AG-J42H7L P0 约定）：
       显式动作指令  >  情绪矩阵/人格裁决建议  >  大模型自选 rig（仅兜底/对照）  >  空（世界层 default）

降级原则：内核加载或任何一轮裁决抛错都不影响大模型主调用——build 返回 None、prepare/decide
由 brain 主干 try 住，退回 12-28 之后的「大模型自报 rig」原链路，并在结果里留 persona_warning。

状态文件：persona_core 自己的情绪/关系/记忆快照，路径取 brain_config.json 的
``persona_core.state_path``（相对路径相对本文件解析）；留空 = 纯内存，测试用，不落盘。
"""
from __future__ import annotations

import importlib.util
import json
import os

BRAIN_DIR = os.path.dirname(os.path.abspath(__file__))
# digital-life/brain/ → 账号运营全链路/情绪状态引擎/persona_core/core.py
PERSONA_CORE_DIR = os.path.normpath(os.path.join(
    BRAIN_DIR, "..", "..", "情绪状态引擎", "persona_core"))
PERSONA_CORE_PATH = os.path.join(PERSONA_CORE_DIR, "core.py")
PERSONA_CLOCK_PATH = os.path.join(PERSONA_CORE_DIR, "clock.py")
PERSONA_CONSTRAINTS_PATH = os.path.join(PERSONA_CORE_DIR, "constraints.py")
ACTION_CONSTRAINTS_JSON = os.path.normpath(os.path.join(
    BRAIN_DIR, "..", "..", "wallpaper_world", "action_constraints.json"))

# 注入大模型的提示块标记，测试用它确认人格提示确实进了 system message
PROMPT_MARKER = "【人格内核 · 本地裁决"

# 世界层需要同步给内核的需求键（world_sim 是需求唯一权威，内核只读引用，不反向覆盖）
NEED_KEYS = ("satiety", "energy", "mood", "boredom")


def resolve_state_path(state_path: str) -> str | None:
    """配置里的相对状态路径按 BRAIN_DIR 解析；空串/None → None（纯内存）。"""
    p = str(state_path or "").strip()
    if not p:
        return None
    if not os.path.isabs(p):
        p = os.path.normpath(os.path.join(BRAIN_DIR, p))
    return p


def load_persona_core_class(path: str = PERSONA_CORE_PATH):
    """按文件路径加载带中文目录的 persona_core/core.py，返回 PersonaCore 类。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"persona_core 不存在：{path}")
    spec = importlib.util.spec_from_file_location("dlife_persona_core_wired", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为 persona_core 创建模块规格：{path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "PersonaCore"):
        raise ImportError(f"{path} 里没有 PersonaCore")
    return mod.PersonaCore


def load_clock_class(path: str = PERSONA_CLOCK_PATH):
    """按路径加载独立时间线程 PersonaClock。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"persona clock 不存在：{path}")
    spec = importlib.util.spec_from_file_location("dlife_persona_clock_wired", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.PersonaClock


def load_constraints_class(path: str = PERSONA_CONSTRAINTS_PATH):
    """按路径加载意图×约束裁决器 ActionConstraints。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"constraints 不存在：{path}")
    spec = importlib.util.spec_from_file_location("dlife_persona_constraints_wired", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.ActionConstraints


class PersonaBridge:
    """一轮对话的人格预备 → 最终 rig 裁决；一个 Brain 持有一个实例（状态跨轮连续）。"""

    def __init__(self, core, explicit_commands: list, excluded: set | None = None,
                 constraints=None, allowed_rig: set | None = None):
        self.core = core
        self.commands = list(explicit_commands or [])
        self.excluded = set(excluded or [])
        self.allowed_rig = set(allowed_rig or [])
        self.constraints = constraints
        self._clock = None

    # ------------------------------------------------------------------ 显式指令检测
    def detect_explicit_rig(self, text: str) -> str:
        """在用户原话里匹配 explicit_commands；多条命中时取命中词最长者（更具体）。

        返回合法 rig 词；无命中返回 ""。do 本身在 excluded 里的条目忽略。
        """
        t = str(text or "")
        if not t:
            return ""
        best_len, best_do = 0, ""
        for entry in self.commands:
            do = str((entry or {}).get("do") or "").strip().lower()
            if not do or do in self.excluded:
                continue
            for raw_w in (entry.get("words") or []):
                w = str(raw_w or "")
                if w and w in t and len(w) > best_len:
                    best_len, best_do = len(w), do
        return best_do

    # ------------------------------------------------------------------ 对话前预备
    def prepare(self, user_text: str, context: dict | None = None) -> dict:
        """跑人格内核裁决，返回 {explicit_rig, core, prompt_block}。

        context 可选：
          schedule_act : 世界当前日程动作（eat/sleep/work/...），供内核 P1 裁决
          needs        : world_sim 的权威需求快照（同步给内核，避免双份需求漂移）
        """
        context = context or {}
        explicit = self.detect_explicit_rig(user_text)
        # begin_turn 在内核锁内一次性完成：世界需求单向同步 → 时间衰减 → 情绪识别 →
        # 优先级裁决 → 四路表现 → 提示词；与时间线程共用同一把锁，避免并发互相覆盖。
        # 落盘延后到 decide()（大模型返回后），保证网络 I/O 不在锁内。
        core_result = self.core.begin_turn(str(user_text or ""), context=context, explicit_rig=explicit)
        return {
            "explicit_rig": explicit,
            "core": core_result,
            "prompt_block": self.build_prompt_block(core_result),
            "redline_pressed": bool(context.get("redline_pressed")),
        }

    @staticmethod
    def build_prompt_block(core_result: dict) -> str:
        """把内核稳定人格 + 当次动态状态拼成注入块；去掉内核自带的输出格式行，

        输出 JSON 契约仍以 brain 主干 system prompt 为准，避免两套 mood/action 枚举冲突。
        """
        stable = str(core_result.get("prompt_stable") or "").strip()
        dyn_lines = [
            line for line in str(core_result.get("prompt_dynamic") or "").splitlines()
            if line.strip() and not line.startswith("【输出】")
        ]
        parts = [PROMPT_MARKER + "；只影响本次语气/表情/动作，不要向用户复述这些内部词）】"]
        if stable:
            parts.append(stable)
        if dyn_lines:
            parts.append("\n".join(dyn_lines))
        return "\n".join(parts)

    # ------------------------------------------------------------------ 对话后裁决
    def decide(self, plan: dict, llm_rig: str = "", allowed: set | None = None) -> dict:
        """最终裁决：意图层提动作/方向/幅度，约束层按 P0–P6 做否决/调制/放行。"""
        allowed = set(allowed or self.allowed_rig or [])
        core_r = (plan or {}).get("core") or {}
        explicit = str((plan or {}).get("explicit_rig") or "").strip().lower()
        if self.constraints is not None:
            v = self.constraints.apply(
                explicit, core_r,
                needs=core_r.get("needs") or getattr(self.core, "needs", {}),
                relation=core_r.get("relation") or getattr(self.core, "relation", {}),
                redline_pressed=bool((plan or {}).get("redline_pressed")),
            )
            if not v.get("rig") and allowed:
                lr = str(llm_rig or "").strip().lower()
                if lr in allowed:
                    v["rig"] = lr
                    v["source"] = "llm"
            if v.get("rig") and allowed and v["rig"] not in allowed:
                v["rig"] = ""
                v["source"] = "default"
            return self._verdict(v, core_r)

        # 降级：无约束表时走原「显式 > 情绪矩阵 > 大模型兜底」逻辑
        def _ok(w: str) -> bool:
            w = str(w or "").strip().lower()
            return bool(w) and (not allowed or w in allowed)

        if _ok(explicit):
            return self._verdict({"rig": explicit, "source": "explicit"}, core_r)
        for w in (core_r.get("rig") or []):
            w = str(w or "").strip().lower()
            if _ok(w):
                return self._verdict({"rig": w, "source": "emotion:" + (str(core_r.get("judge") or "") or "matrix")}, core_r)
        lr = str(llm_rig or "").strip().lower()
        if _ok(lr):
            return self._verdict({"rig": lr, "source": "llm"}, core_r)
        return self._verdict({"rig": "", "source": "default"}, core_r)

    def _verdict(self, v: dict, core_r: dict) -> dict:
        # API 已返回（无论成功或报错），此刻在锁内落盘：本轮情绪/关系/显式指令状态不丢
        try:
            self.core.save()
        except Exception:  # noqa: BLE001
            pass
        return {
            "rig": str(v.get("rig") or ""),
            "source": str(v.get("source") or "default"),
            "expression": str(v.get("expression") or core_r.get("expression") or ""),
            "voice_emotion": str(v.get("voice_emotion") or core_r.get("voice_emotion") or ""),
            "judge": str(core_r.get("judge") or ""),
            "direction": str(v.get("direction") or "neutral"),
            "manner": str(v.get("manner") or "normal"),
            "verdict": str(v.get("verdict") or "allow"),
            "reason": str(v.get("reason") or ""),
            "facing_override": v.get("facing_override"),
            "expr_seconds": v.get("expr_seconds"),
        }

    # ------------------------------------------------------------------ 独立时间线程
    def start_clock(self, interval: float = 10.0, persist_interval: float = 30.0) -> dict:
        """启动独立时间线程：没人说话时也按真实墙钟推进情绪衰减、遗忘与需求漂移。"""
        if self._clock is None:
            self._clock = load_clock_class()(self.core, interval=interval, persist_interval=persist_interval)
        self._clock.start()
        return self._clock.status()

    def stop_clock(self) -> dict | None:
        if self._clock is None:
            return None
        self._clock.stop()
        return self._clock.status()

    def clock_status(self) -> dict | None:
        return self._clock.status() if self._clock else None


def build_persona_bridge(cfg: dict, rig_spec: dict):
    """Brain 工厂：返回 (bridge|None, error_str)。任何失败都不抛，由 Brain 决定降级。

    cfg.persona_core.enabled=false 时显式关闭（返回 None, ""）。
    """
    pc_cfg = ((cfg or {}).get("persona_core") or {})
    if pc_cfg.get("enabled") is False:
        return None, ""
    try:
        PersonaCore = load_persona_core_class()
        state_path = resolve_state_path(pc_cfg.get("state_path") or "")
        core = PersonaCore(state_path=state_path)
        rmap = (rig_spec or {}).get("map") or {}
        commands = rmap.get("explicit_commands") or []
        excluded = set(rmap.get("excluded_words") or [])
        allowed_rig = set((rig_spec or {}).get("allowed") or [])
        with open(ACTION_CONSTRAINTS_JSON, "r", encoding="utf-8") as f:
            ccfg = json.load(f)
        constraints = load_constraints_class()(ccfg, allowed_rig)
        bridge = PersonaBridge(core, commands, excluded, constraints=constraints, allowed_rig=allowed_rig)
        return bridge, ""
    except Exception as e:  # noqa: BLE001  接线模块任何故障都不得拖垮 brain 主干
        return None, f"{type(e).__name__}: {e}"
