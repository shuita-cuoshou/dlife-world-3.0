#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""brain.py —— 数字生命的大脑后端（必须接通大模型，无台词桥兜底）

模式（brain_config.json 的 mode）：
  api    云端 API Key：任意 OpenAI 兼容接口，填 base_url / api_key / model
  local  本地大模型：Ollama 跑本机模型（由 model_download.py 下载并导入，或自己 ollama pull）

特性：
  - 统一返回 {"reply","mood","action","rig","source","latency_ms"}，供桌宠 / 壁纸世界直接消费
  - V3：persona_bridge 先在本地跑人格内核（人格/情绪/心理学遗忘/关系/优先级），注入当次语气，
    最终 rig 按「显式动作指令 > 情绪矩阵裁决 > 大模型自选」确定；独立时间线程按真实墙钟推进参数
  - persona_core.enabled=false 时退回「大模型自报 rig」原链路
  - api / local 不通时直接返回 source=error（不编台词、不兜底）
  - 人设提示词内置：短句、口语、像桌宠气泡，只输出 JSON

常用命令：
  python brain.py status
  python brain.py detect
  python brain.py set api --preset deepseek --key sk-xxx
  python brain.py set api --base-url https://xxx/v1 --key sk-xxx --model xxx
  python brain.py set local --model dlife-qwen3.5-9b
  python brain.py test
  python brain.py chat "今天好累"
  python brain.py serve --port 8765
"""
import argparse
import copy
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

BRAIN_DIR = os.path.dirname(os.path.abspath(__file__))
try:
    sys.path.insert(0, BRAIN_DIR)
    import net_util
    net_util.force_ipv4()  # 云 API / CDN 的坏 IPv6 记录会导致 urllib 每个请求多等约 20 秒
except Exception:  # pragma: no cover
    pass
try:
    import persona_bridge  # 第三版人格内核接线扩展（情绪/遗忘/显式指令 → 最终 rig 裁决）
except Exception as _pb_import_err:  # noqa: BLE001  扩展缺失不阻止 brain 主干启动
    persona_bridge = None
    _PERSONA_IMPORT_ERR = _pb_import_err
DEFAULT_CONFIG = os.path.join(BRAIN_DIR, "brain_config.json")
EXAMPLE_CONFIG = os.path.join(BRAIN_DIR, "brain_config.example.json")

MOODS = ("calm", "happy", "curious", "shy", "sleepy", "playful", "sad")
ACTIONS = ("idle", "talk", "happy", "sleep", "walk", "surprised")
_ACTION_ALIASES = {"talking": "talk", "speak": "talk", "speaking": "talk", "jump": "happy", "excited": "happy",
                   "surprise": "surprised", "sleepy": "sleep", "rest": "sleep", "walking": "walk"}
_MOOD_ALIASES = {"normal": "calm", "neutral": "calm", "glad": "happy", "joy": "happy",
                 "angry": "sad", "tired": "sleepy", "nervous": "shy"}

# 各家 OpenAI 兼容接口（模型名随各家更新，以控制台为准，可用 --model 覆盖）
PROVIDER_PRESETS = {
    "deepseek": {"label": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "dashscope": {"label": "通义千问 · DashScope 兼容模式", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
    "zhipu": {"label": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
    "moonshot": {"label": "Kimi · Moonshot", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    "ark": {"label": "火山方舟 · 豆包", "base_url": "https://ark.cn-beijing.volces.com/api/v3", "model": ""},
    "custom": {"label": "自定义（任意 OpenAI 兼容接口）", "base_url": "", "model": ""},
}

RIG_MAP_DEFAULT = "../../wallpaper_world/llm_action_map.json"
RIG_FIGURE_DEFAULT = "../../手工绑骨模型_Coopanion大肥鱼Plus/Coopanion-DeepSeek-Whale-Plus-main/figure.json"


class BrainError(RuntimeError):
    """给用户看的中文错误（不含密钥）。"""


# ----------------------------------------------------------------------------- 配置
def default_config():
    return {
        "mode": "api",
        "api": {
            "preset": "deepseek",
            "base_url": PROVIDER_PRESETS["deepseek"]["base_url"],
            "api_key": "",
            "model": PROVIDER_PRESETS["deepseek"]["model"],
            "temperature": 0.85,
            "max_tokens": 160,
            "timeout": 30,
            "json_mode": "auto",
        },
        "local": {
            "base_url": "http://127.0.0.1:11434",
            "model": "",
            "temperature": 0.85,
            "max_tokens": 160,
            "timeout": 120,
            "num_ctx": 8192,
            "keep_alive": "10m",
        },
        "rig": {"map_path": RIG_MAP_DEFAULT, "figure_path": RIG_FIGURE_DEFAULT},
        # 第三版人格内核接线：enabled=False 可退回「大模型自报 rig」；state_path 留空=纯内存（测试）
        "persona_core": {"enabled": True, "state_path": "",
                         "clock_interval_sec": 10, "clock_persist_sec": 30},
        "persona": {"name": "大肥鱼", "extra": ""},
    }


def _merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def config_path(path=None):
    return path or os.environ.get("DLIFE_BRAIN_CONFIG") or DEFAULT_CONFIG


def load_config(path=None):
    p = config_path(path)
    cfg = default_config()
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                cfg = _merge(cfg, json.load(f))
        except Exception as e:  # noqa: BLE001
            raise BrainError(f"配置文件读不了：{p}（{e}）")
    env_key = os.environ.get("DLIFE_API_KEY", "").strip()
    if env_key:
        cfg["api"]["api_key"] = env_key
    return cfg


def save_config(cfg, path=None):
    p = config_path(path)
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
    except Exception as e:  # noqa: BLE001
        raise BrainError(f"配置写不进去：{p}（{e}）")
    return p


def mask_secret(s, keep=4):
    s = str(s or "")
    if not s:
        return "（未填）"
    if len(s) <= keep * 2:
        return "*" * len(s)
    return s[:keep] + "*" * 6 + s[-keep:]


# ----------------------------------------------------------------------------- 动作映射表（给大模型看）
def _resolve_rig_path(p, default):
    p = str(p or default)
    if not os.path.isabs(p):
        p = os.path.normpath(os.path.join(BRAIN_DIR, p))
    return p


def load_rig_spec(cfg):
    """读取整张动作映射表 + figure.json 词表，得到允许大模型选择的 rig id 列表。"""
    rig_cfg = (cfg.get("rig") or {}) if isinstance(cfg, dict) else {}
    map_path = _resolve_rig_path(rig_cfg.get("map_path"), RIG_MAP_DEFAULT)
    fig_path = _resolve_rig_path(rig_cfg.get("figure_path"), RIG_FIGURE_DEFAULT)
    spec = {"map": {}, "vocab": [], "allowed": [], "error": "", "map_path": map_path, "figure_path": fig_path}
    try:
        with open(map_path, "r", encoding="utf-8") as f:
            spec["map"] = json.load(f)
    except Exception as e:  # noqa: BLE001
        spec["error"] = f"动作映射表读取失败：{map_path}（{e}）"
        return spec
    rmap = spec["map"]
    words = set()
    for k in ("schedule_words", "mood_words", "action_words"):
        words.update(str(v) for v in (rmap.get(k) or {}).values() if v)
    words -= set(rmap.get("excluded_words") or [])
    if rmap.get("default_word"):
        words.add(str(rmap["default_word"]))
    spec["allowed"] = sorted(words)
    try:
        with open(fig_path, "r", encoding="utf-8") as f:
            fig = json.load(f)
        for v in fig.get("vocab") or []:
            vid = v.get("id")
            if vid in words:
                spec["vocab"].append({
                    "id": vid,
                    "kind": v.get("kind"),
                    "zh": "/".join((v.get("names") or {}).get("zh") or []),
                    "about": (v.get("about") or {}).get("zh") or "",
                })
    except Exception as e:  # noqa: BLE001
        spec["error"] = f"模型词表读取失败：{fig_path}（{e}）"
    return spec


def build_rig_prompt(spec):
    if not spec or not spec.get("allowed"):
        return f"\n【本地动作映射表】\n（映射表读取失败：{(spec or {}).get('error') or '未知错误'}）\n"
    rmap = spec.get("map") or {}
    map_txt = json.dumps(rmap, ensure_ascii=False, separators=(",", ":"))
    vocab_txt = json.dumps(spec.get("vocab") or [], ensure_ascii=False, separators=(",", ":"))
    default_word = str(rmap.get("default_word") or "neutral")
    scheme = str(rmap.get("default_scheme") or "deepseek-maid")
    return (
        "\n【本地动作映射表 · 由你自己决定她做什么动作】\n"
        "你能操控本地形象的全部依据就是下面这整张映射表和词表：\n"
        "1. 每次回复除说话外，必须从「可选动作词」里选 1 个最贴切的 id 填进 JSON 的 \"rig\" 字段（原样英文小写 id，不许自造词）。\n"
        "2. excluded_words 里的词永远不要选：她不会飞、游泳、爬窗、离开海面小屋；位置由世界状态决定，不由你改。\n"
        f"3. 配色与服装固定（{scheme}），不要输出任何换装换色指令。\n"
        "4. keywords / action_words / mood_words / schedule_words 是语义参考：根据用户的话和你要回的这句话，选出最合适的动作词；不要把映射表原文念出来。\n"
        f"5. 拿不准就用 \"{default_word}\"。\n"
        f"【llm_action_map.json 全文】\n{map_txt}\n"
        f"【可选动作词（figure.json 中实际存在、允许选择的 id 与说明）】\n{vocab_txt}\n"
    )


# ----------------------------------------------------------------------------- 提示词 & 解析
def build_system_prompt(cfg, rig_spec=None):
    persona = cfg.get("persona") or {}
    name = (persona.get("name") or "大肥鱼").strip()
    extra = (persona.get("extra") or "").strip()
    extra_block = f"【主人追加的人设要求】\n{extra}\n" if extra else ""
    return (
        f"你是「{name}」——一只住在用户 Windows 电脑桌面（壁纸世界）里的 Q 版数字生命，原本是只小鲸鱼。"
        f"用户点你、跟你说话时，你就在桌面上弹出气泡回他/她，并做一个动作。\n\n"
        f"【说话规则】\n"
        f"1. 回复必须短：一句话，尽量不超过 40 个汉字，最多 60 字。像桌宠气泡里的台词，不要客服腔、不要长篇大论、不要分点列表、不要 markdown。\n"
        f"2. 用户说累、烦、难过时：先共情一句，再逗他/她一下，或给一个很小很具体的建议；不灌鸡汤。\n"
        f"3. 你有一点小傲娇、贪吃（喜欢白饭），被夸会害羞或小得意，被晾着会小小抱怨；偶尔提一句自己在桌面世界里干嘛（发呆、看窗外、翻书、找白饭）。\n"
        f"4. 不主动提自己是程序，也不假装自己能联网、能看见屏幕或能替用户操作电脑。\n"
        f"5. 不要展示思考过程，直接给出最终 JSON。\n"
        f"{extra_block}"
        f"{build_rig_prompt(rig_spec)}"
        f"\n【输出格式】只输出一个 JSON 对象，不要代码块，不要任何多余文字：\n"
        f"{{\"reply\": \"气泡里说的话（不超过60字）\", \"mood\": \"calm|happy|curious|shy|sleepy|playful|sad 选一个\", "
        f"\"action\": \"idle|talk|happy|sleep|walk|surprised 选一个\", "
        f"\"rig\": \"从上面的可选动作词里选一个 id\"}}"
    )


def _finalize(reply, mood, action, rig="", default_mood="calm", default_action="talk", allowed=None):
    reply = re.sub(r"\s+", " ", str(reply or "")).strip().strip('"').strip("“”")
    if len(reply) > 80:
        reply = reply[:79].rstrip() + "…"
    mood = _MOOD_ALIASES.get(str(mood or "").strip().lower(), str(mood or "").strip().lower())
    action = _ACTION_ALIASES.get(str(action or "").strip().lower(), str(action or "").strip().lower())
    if mood not in MOODS:
        mood = default_mood
    if action not in ACTIONS:
        action = default_action
    rig = str(rig or "").strip().lower()
    if rig and allowed is not None and rig not in allowed:
        rig = ""
    return {"reply": reply, "mood": mood, "action": action, "rig": rig}


def parse_result(raw, allowed=None):
    """把模型输出解析成 {"reply","mood","action","rig"}；解析不了返回 None。"""
    if not raw:
        return None
    text = str(raw).strip()
    # 去掉思考过程标签（部分推理模型会先输出思考再给 JSON）
    _to, _tc = "<" + "think" + ">", "<" + "/" + "think" + ">"
    text = re.sub(re.escape(_to) + r".*?" + re.escape(_tc), "", text, flags=re.S | re.I).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I).strip()
    obj = None
    try:
        obj = json.loads(text)
    except Exception:
        i, j = text.find("{"), text.rfind("}")
        if i != -1 and j > i:
            snippet = text[i:j + 1]
            for cand in (snippet, re.sub(r",\s*([}\]])", r"\1", snippet)):
                try:
                    obj = json.loads(cand)
                    break
                except Exception:
                    obj = None
    if isinstance(obj, dict):
        reply = obj.get("reply") or obj.get("text") or obj.get("content") or obj.get("message")
        if reply:
            rig = obj.get("rig") or obj.get("word") or obj.get("action_word") or ""
            return _finalize(reply, obj.get("mood", ""), obj.get("action", ""), rig, allowed=allowed)
    # 纯文本兜底
    plain = re.sub(r"^(reply|回复|回答|台词)\s*[:：]\s*", "", text).strip().strip('"').strip("“”")
    if not plain:
        return None
    plain = re.sub(r"\s+", " ", plain)
    return _finalize(plain, "calm", "talk", "", allowed=allowed)


# ----------------------------------------------------------------------------- HTTP
def _post_json(url, payload, headers=None, timeout=30):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "ignore")[:240]
        except Exception:
            detail = ""
        raise BrainError(f"HTTP {e.code}: {detail or e.reason}")
    except urllib.error.URLError as e:
        raise BrainError(f"连不上 {url.split('/')[2] if '//' in url else url}：{e.reason}")
    except Exception as e:  # noqa: BLE001
        raise BrainError(f"{type(e).__name__}: {e}")
    try:
        return json.loads(body)
    except Exception:
        raise BrainError(f"返回不是 JSON：{body[:160]}")


def _call_openai_compatible(api_cfg, messages, timeout=None):
    base = str(api_cfg.get("base_url") or "").strip().rstrip("/")
    key = str(api_cfg.get("api_key") or "").strip()
    model = str(api_cfg.get("model") or "").strip()
    if not base:
        raise BrainError("未配置 api.base_url（运行 python brain.py set api --preset deepseek --key sk-xxx）")
    if not key:
        raise BrainError("未配置 API Key（运行 python brain.py set api --key sk-xxx，或设置环境变量 DLIFE_API_KEY）")
    if not model:
        raise BrainError("未配置 api.model（用 --model 指定服务商控制台里的模型名）")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    body = {
        "model": model,
        "messages": messages,
        "temperature": float(api_cfg.get("temperature", 0.85)),
        "max_tokens": int(api_cfg.get("max_tokens", 160)),
        "stream": False,
    }
    jm = str(api_cfg.get("json_mode", "auto")).lower()
    use_json = jm in ("on", "true", "1") or (jm == "auto" and (api_cfg.get("preset") in ("deepseek", "openai")))
    if use_json:
        body["response_format"] = {"type": "json_object"}
    t = timeout or float(api_cfg.get("timeout", 30))
    headers = {"Authorization": f"Bearer {key}"}
    try:
        data = _post_json(url, body, headers, t)
    except BrainError as e:
        # 少数服务商不认 response_format：去掉再试一次
        if use_json and ("response_format" in str(e) or "json_object" in str(e)):
            body.pop("response_format", None)
            data = _post_json(url, body, headers, t)
        else:
            raise
    try:
        content = data["choices"][0]["message"]["content"]
    except Exception:
        err = ""
        if isinstance(data, dict):
            err = str(data.get("error") or data)[:200]
        raise BrainError(f"接口返回格式不认识：{err or str(data)[:200]}")
    if not isinstance(content, str) or not content.strip():
        raise BrainError("模型返回了空内容")
    return content


def _call_ollama(local_cfg, messages, timeout=None):
    base = str(local_cfg.get("base_url") or "http://127.0.0.1:11434").strip().rstrip("/")
    model = str(local_cfg.get("model") or "").strip()
    if not model:
        raise BrainError("未配置本地模型（先 python model_download.py qwen3.5:9b，再 python brain.py set local --model dlife-qwen3.5-9b）")
    body = {
        "model": model,
        "messages": messages,
        "stream": False,
        "format": "json",
        "options": {
            "temperature": float(local_cfg.get("temperature", 0.85)),
            "num_predict": int(local_cfg.get("max_tokens", 160)),
            "num_ctx": int(local_cfg.get("num_ctx", 4096)),
        },
        "keep_alive": str(local_cfg.get("keep_alive", "10m")),
    }
    t = timeout or float(local_cfg.get("timeout", 120))
    try:
        data = _post_json(base + "/api/chat", body, {}, t)
    except BrainError as e:
        msg = str(e)
        if "not found" in msg.lower() and "model" in msg.lower():
            raise BrainError(msg + " ｜ 提示：先运行 python model_download.py <模型id> 下载，或 ollama pull <tag>")
        if "Connection" in msg or "连不上" in msg:
            raise BrainError(msg + " ｜ 提示：先启动 Ollama（ollama serve）")
        raise
    msg = data.get("message") or {}
    content = msg.get("content") or data.get("response") or ""
    if not str(content).strip():
        raise BrainError("Ollama 返回了空内容")
    return content


# ----------------------------------------------------------------------------- 大脑
class Brain:
    def __init__(self, config=None):
        self.cfg = config if config is not None else load_config()
        self.history = []  # 短期上下文（最近 8 条消息），仅内存
        self.rig_spec = load_rig_spec(self.cfg)
        # 第三版人格内核接线（失败不致命：persona=None 时走原大模型自报 rig 链路）
        self.persona = None
        self.persona_error = ""
        if persona_bridge is not None:
            self.persona, self.persona_error = persona_bridge.build_persona_bridge(self.cfg, self.rig_spec)
        else:
            self.persona_error = f"persona_bridge 导入失败：{_PERSONA_IMPORT_ERR!r}"

    def reset(self):
        # 只清短期对话上下文；人格内核的情绪/关系/记忆是连续的「她」，不随 /reset 清空
        self.history = []

    def _messages(self, user_text, persona_block=""):
        now = datetime.datetime.now()
        weekdays = "一二三四五六日"
        sys_prompt = build_system_prompt(self.cfg, self.rig_spec)
        if persona_block:
            sys_prompt += "\n\n" + persona_block
        sys_prompt += f"\n\n【环境】当前时间：{now.strftime('%H:%M')}，星期{weekdays[now.weekday()]}。"
        msgs = [{"role": "system", "content": sys_prompt}]
        msgs.extend(self.history[-8:])
        msgs.append({"role": "user", "content": user_text})
        return msgs

    def _remember(self, user_text, result):
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": json.dumps(
            {"reply": result.get("reply", ""), "mood": result.get("mood", "calm"),
             "action": result.get("action", "talk"), "rig": result.get("rig", "")},
            ensure_ascii=False)})
        self.history = self.history[-8:]

    def _prepare_persona(self, text, context):
        """对话前跑人格内核；任何异常都降级为 None（不影响大模型主链路）。"""
        if self.persona is None:
            return None, self.persona_error
        try:
            return self.persona.prepare(text, context=context), ""
        except Exception as e:  # noqa: BLE001
            return None, f"人格内核预备失败：{type(e).__name__}: {e}"

    def _apply_persona(self, res, plan):
        """对话后用人格内核裁决覆盖 rig（显式指令 > 情绪矩阵 > 大模型兜底），并附带四路字段。"""
        if self.persona is None or plan is None:
            return
        try:
            allowed = set(self.rig_spec.get("allowed") or [])
            d = self.persona.decide(plan, llm_rig=res.get("rig", ""), allowed=allowed)
        except Exception as e:  # noqa: BLE001
            res["persona_warning"] = f"人格裁决失败，沿用大模型 rig：{type(e).__name__}: {e}"
            return
        res["rig"] = d["rig"]
        res["rig_source"] = d["source"]
        res["expression"] = d.get("expression") or ""
        res["voice_emotion"] = d.get("voice_emotion") or ""
        res["emotion_judge"] = d.get("judge") or ""
        for k in ("direction", "manner", "verdict", "reason", "facing_override", "expr_seconds"):
            res[k] = d.get(k)

    def reply(self, user_text, context=None):
        text = str(user_text or "").strip()
        if not text:
            return {"reply": "", "mood": "calm", "action": "idle", "rig": "", "source": "empty", "latency_ms": 0}
        mode = str(self.cfg.get("mode") or "api").lower()
        t0 = time.time()
        warn = None
        allowed = set(self.rig_spec.get("allowed") or []) or None
        # 先过人格内核：识别显式动作指令 + 生成本轮人格/情绪提示块
        plan, persona_prep_warn = self._prepare_persona(text, context)
        persona_block = plan["prompt_block"] if plan else ""
        try:
            if mode == "api":
                raw = _call_openai_compatible(self.cfg.get("api") or {}, self._messages(text, persona_block))
                res = parse_result(raw, allowed)
                if res is None:
                    raise BrainError("模型返回无法解析成 JSON，也没有可用文本")
                res["source"] = "api"
            elif mode == "local":
                raw = _call_ollama(self.cfg.get("local") or {}, self._messages(text, persona_block))
                res = parse_result(raw, allowed)
                if res is None:
                    raise BrainError("本地模型返回无法解析成 JSON，也没有可用文本")
                res["source"] = "local"
            else:
                raise BrainError(f"未知的 mode：{mode}（只支持 api / local，必须接通大模型，没有台词桥）")
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, BrainError) else f"{type(e).__name__}: {e}"
            res = {"reply": "", "mood": "calm", "action": "idle", "rig": "", "source": "error", "error": msg}
            warn = msg
        # 无论大模型成功还是失败，只要人格内核可用就做最终裁决（API 挂了显式指令仍可本地执行）
        self._apply_persona(res, plan)
        res["latency_ms"] = int((time.time() - t0) * 1000)
        if warn:
            res["warning"] = warn
        if persona_prep_warn:
            res["persona_warning"] = persona_prep_warn
        if res.get("source") in ("api", "local"):
            self._remember(text, res)
        return res


# ----------------------------------------------------------------------------- CLI 子命令
def _cmd_status(args):
    cfg = load_config(args.config)
    print(f"配置文件：{config_path(args.config)}")
    print(f"当前模式：{cfg['mode']}")
    if os.environ.get("DLIFE_API_KEY"):
        print("API Key ：由环境变量 DLIFE_API_KEY 提供")
    api = cfg.get("api", {})
    key = api.get("api_key") or ""
    print(f"云端 API：{'已填 Key ' + mask_secret(key) if key else '未填 Key'} | base_url={api.get('base_url') or '（空）'} | model={api.get('model') or '（空）'}")
    local = cfg.get("local", {})
    print(f"本地模型：{local.get('base_url')} | model={local.get('model') or '（未设置，可用 set local 自动选已安装的）'}")
    spec = load_rig_spec(cfg)
    print(f"动作映射表：{spec['map_path']}（允许大模型选的动作词 {len(spec['allowed'])} 个）" + (f" ⚠️ {spec['error']}" if spec.get("error") else ""))
    print("兜底策略：无台词桥；大模型不通就直接报错")
    if persona_bridge is not None:
        pb, pb_err = persona_bridge.build_persona_bridge(cfg, spec)
        pc_cfg = cfg.get("persona_core") or {}
        if pb is not None:
            n_cmd = sum(len(e.get("words") or []) for e in (pb.commands or []))
            print(f"人格内核：已接线（显式指令词 {n_cmd} 个；状态文件：{persona_bridge.resolve_state_path(pc_cfg.get('state_path') or '') or '纯内存'}）；rig 优先级：显式指令 > 情绪矩阵 > 大模型")
        else:
            print(f"人格内核：未启用/加载失败（{pb_err or '配置 enabled=false'}）；rig 沿用大模型自报")
    else:
        print(f"人格内核：扩展模块导入失败（{_PERSONA_IMPORT_ERR!r}）；rig 沿用大模型自报")

    # 环境 + 可用模型摘要
    try:
        import detect_env
        ev = detect_env.evaluate_all()
        env = ev["env"]
        budget = env["budget"]
        print("")
        print(f"本机：{env['tier']} | RAM {env['ram_gb']}GB | 加速预算 {budget['gpu_gb']}GB | 磁盘剩余 {env['disk_free_gb']}GB | "
              f"Ollama {'运行中' if env['ollama']['server_running'] else ('已安装未启动' if env['ollama']['installed'] else '未安装')}")
        if env["ollama"]["models"]:
            print("已装 Ollama 模型：" + ", ".join(env["ollama"]["models"][:8]))
        if ev.get("recommended"):
            print(f"默认推荐：{ev['recommended']}；本机最高可跑：{ev.get('recommended_max') or ev['recommended']}")
        else:
            print("本机内存偏低：建议直接用云端 API Key。")
        # 当前模式是否就绪
        ready = False
        if cfg["mode"] == "api":
            ready = bool((api.get("base_url") and api.get("model") and key))
            print("就绪检查：" + ("✅ api 模式已填齐" if ready else "⚠️ 未接通大模型（没填 Key/base_url/model，不会回话）"))
        elif cfg["mode"] == "local":
            model = local.get("model") or ""
            ready = bool(model and model in (env["ollama"]["models"] or []))
            if not model and env["ollama"]["models"]:
                print("就绪检查：⚠️ local.model 为空，可运行 python brain.py set local")
            else:
                print("就绪检查：" + (f"✅ 本地模型 {model} 已安装" if ready else f"⚠️ 本地模型 {model or '（空）'} 尚未安装，可下载或切换模式"))
        else:
            print(f"就绪检查：⚠️ 未知模式 {cfg['mode']}（只支持 api / local，必须接通大模型）")
    except Exception as e:  # noqa: BLE001
        print(f"（环境检测失败：{e}）")
    return 0


def _cmd_detect(args):
    import detect_env
    return detect_env.main(["--json"] if args.json else [])


def _cmd_set_api(args):
    cfg = load_config(args.config)
    api = cfg["api"]
    if args.preset:
        p = PROVIDER_PRESETS.get(args.preset)
        if not p:
            raise BrainError(f"未知 preset：{args.preset}（可选：{', '.join(PROVIDER_PRESETS)}）")
        api["preset"] = args.preset
        if not args.base_url and p["base_url"]:
            api["base_url"] = p["base_url"]
        if not args.model and p["model"]:
            api["model"] = p["model"]
    if args.base_url:
        api["base_url"] = args.base_url.strip()
    if args.model:
        api["model"] = args.model.strip()
    if args.key:
        api["api_key"] = args.key.strip()
    if args.timeout is not None:
        api["timeout"] = args.timeout
    if args.temperature is not None:
        api["temperature"] = args.temperature
    if args.json_mode:
        api["json_mode"] = args.json_mode
    cfg["mode"] = "api"
    p = save_config(cfg, args.config)
    print(f"已切换到 api 模式并保存：{p}")
    print(f"  base_url = {api.get('base_url') or '（空）'}")
    print(f"  model    = {api.get('model') or '（空）'}")
    print(f"  api_key  = {mask_secret(api.get('api_key'))}")
    if os.environ.get("DLIFE_API_KEY"):
        print("  注意：环境变量 DLIFE_API_KEY 存在，会覆盖配置文件里的 Key。")
    print("下一步：python brain.py test 验证连通性。")
    return 0


def _cmd_set_local(args):
    cfg = load_config(args.config)
    local = cfg["local"]
    model = (args.model or "").strip()
    if not model:
        try:
            import detect_env
            ol = detect_env.get_ollama()
            installed = ol.get("models") or []
            model = next((m for m in installed if m.startswith("dlife-")), installed[0] if installed else "")
        except Exception:
            installed = []
        if not model:
            raise BrainError("本机 Ollama 还没有任何模型：先 python model_download.py qwen3.5:9b（或 ollama pull 后重试）")
    if args.base_url:
        local["base_url"] = args.base_url.strip()
    local["model"] = model
    if args.timeout is not None:
        local["timeout"] = args.timeout
    if args.temperature is not None:
        local["temperature"] = args.temperature
    if args.max_tokens is not None:
        local["max_tokens"] = args.max_tokens
    cfg["mode"] = "local"
    p = save_config(cfg, args.config)
    print(f"已切换到 local 模式并保存：{p}")
    print(f"  base_url = {local.get('base_url')} | model = {local.get('model')}")
    try:
        import detect_env
        ol = detect_env.get_ollama()
        if not ol.get("installed"):
            print("  ⚠️ 未检测到 Ollama：先安装 Ollama 并启动；否则大模型不通。")
        elif not ol.get("server_running"):
            print("  ⚠️ Ollama 服务未运行：运行 ollama serve（或打开 Ollama 应用）。")
        elif model not in (ol.get("models") or []):
            print(f"  ⚠️ 模型 {model} 不在 Ollama 已装列表里，可能还没下载。")
    except Exception:
        pass
    print("下一步：python brain.py test 验证。")
    return 0


def _cmd_test(args):
    cfg = load_config(args.config)
    brain = Brain(cfg)
    samples = ["今天好累", "夸夸我", "你好，你是谁"]
    ok = True
    print(f"测试模式：{cfg.get('mode')}")
    for s in samples:
        r = brain.reply(s)
        print(f"  「{s}」 → 「{r['reply']}」 [{r.get('mood')}/{r.get('action')}] source={r.get('source')} {r.get('latency_ms')}ms")
        if r.get("warning"):
            print(f"     ⚠️ {r['warning']}")
        if r.get("source") == "error":
            ok = False
    return 0 if ok else 1


def _cmd_chat(args):
    cfg = load_config(args.config)
    brain = Brain(cfg)
    text = " ".join(args.text).strip()
    if text:
        r = brain.reply(text)
        print(json.dumps(r, ensure_ascii=False))
        return 0
    print(f"数字生命·大脑对话测试（模式 {cfg.get('mode')}，输入 exit 退出，/reset 清空上下文）")
    while True:
        try:
            line = input("你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line.lower() in ("exit", "quit", "退出"):
            break
        if line == "/reset":
            brain.reset()
            print("（上下文已清空）")
            continue
        r = brain.reply(line)
        print(f"她> {r['reply']}    [{r.get('mood')}/{r.get('action')} · {r.get('source')} · {r.get('latency_ms')}ms]")
        if r.get("warning"):
            print(f"    ⚠️ {r['warning']}")
    return 0


def _cmd_serve(args):
    import brain_server
    return brain_server.serve(host=args.host, port=args.port, config=args.config)


def build_parser():
    ap = argparse.ArgumentParser(description="数字生命·大脑后端（必须接通大模型：云端 API Key / 本地 Ollama）")
    ap.add_argument("--config", default=None, help="配置文件路径（默认 brain_config.json 或环境变量 DLIFE_BRAIN_CONFIG）")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("status", help="查看当前模式、配置就绪情况与本机环境摘要")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("detect", help="检测本机硬件与可下载的本地模型")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_detect)

    p = sub.add_parser("list-models", help="同 detect")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_detect)

    p = sub.add_parser("set", help="切换大脑模式（api / local）")
    sub2 = p.add_subparsers(dest="target", required=True)

    pa = sub2.add_parser("api", help="填云端 API Key（OpenAI 兼容接口）")
    pa.add_argument("--preset", choices=list(PROVIDER_PRESETS.keys()))
    pa.add_argument("--base-url")
    pa.add_argument("--key")
    pa.add_argument("--model")
    pa.add_argument("--timeout", type=float)
    pa.add_argument("--temperature", type=float)
    pa.add_argument("--json-mode", choices=["auto", "on", "off"])
    pa.set_defaults(func=_cmd_set_api)

    pl = sub2.add_parser("local", help="用本机 Ollama 模型当大脑")
    pl.add_argument("--model", help="Ollama 里的模型名（如 dlife-qwen3.5-9b）；不填则自动选已安装的")
    pl.add_argument("--base-url")
    pl.add_argument("--timeout", type=float)
    pl.add_argument("--temperature", type=float)
    pl.add_argument("--max-tokens", type=int)
    pl.set_defaults(func=_cmd_set_local)

    p = sub.add_parser("test", help="发三句测试话，看当前模式是否通")
    p.set_defaults(func=_cmd_test)

    p = sub.add_parser("chat", help="单句或交互式对话测试")
    p.add_argument("text", nargs="*")
    p.set_defaults(func=_cmd_chat)

    p = sub.add_parser("serve", help="启动本地 HTTP 服务（给壁纸世界 / 前端调用）")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=_cmd_serve)
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # 透传子命令：download 交给 model_download.py
    if argv and argv[0] == "download":
        import model_download
        return model_download.main(argv[1:])
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except BrainError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
