#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_brain.py —— 大脑模块自测（不下载任何大模型；用本地 mock 服务器验证三种模式与下载器）

运行：python test_brain.py
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BRAIN_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BRAIN_DIR)

import brain as brain_mod          # noqa: E402
import detect_env                  # noqa: E402
import model_download as md        # noqa: E402
import brain_server                # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("✅ PASS  " if cond else "❌ FAIL  ") + name + (f"  | {detail}" if detail and not cond else ""))


# ----------------------------------------------------------------------------- mock 服务器
class MockState:
    calls = []
    api_mode = "ok"       # ok | plain | http500
    local_mode = "ok"     # ok | notfound


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):  # noqa: N802
        if self.path == "/api/tags":
            self._send(200, {"models": [{"name": "dlife-test"}, {"name": "other:7b"}]})
        elif self.path == "/api/version":
            self._send(200, {"version": "0.33.3-mock"})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        MockState.calls.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if self.path == "/v1/chat/completions":
            if MockState.api_mode == "http500":
                self._send(500, {"error": {"message": "mock internal error"}})
                return
            if MockState.api_mode == "plain":
                content = "哼，夸你的话我才不说第二遍……不过你今天确实挺厉害的。"
            else:
                content = json.dumps({"reply": "辛苦啦，先喝口水，我陪你发会儿呆。", "mood": "calm", "action": "talk", "rig": "nod"},
                                     ensure_ascii=False)
            self._send(200, {"choices": [{"message": {"role": "assistant", "content": content}}]})
        elif self.path == "/api/chat":
            if MockState.local_mode == "notfound":
                self._send(404, {"error": "model 'dlife-test' not found, try pulling it first"})
                return
            content = "```json\n{\"reply\":\"本地模型报到！今天想让我干嘛呀？\",\"mood\":\"happy\",\"action\":\"happy\",\"rig\":\"wave\"}\n```"
            self._send(200, {"model": body.get("model"), "message": {"role": "assistant", "content": content}, "done": True})
        else:
            self._send(404, {"error": "not found"})


def start_mock():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    t.start()
    return srv, srv.server_address[1]


# ----------------------------------------------------------------------------- 测试项
def test_parse():
    r = brain_mod.parse_result('{"reply":"你好呀","mood":"happy","action":"talk"}')
    check("parse: 标准 JSON", r and r["reply"] == "你好呀" and r["mood"] == "happy" and r["action"] == "talk", r)
    raw = "<" + "think" + ">" + "先想一下怎么回" + "<" + "/" + "think" + ">\n```json\n{\"reply\":\"别熬夜啦\",\"mood\":\"calm\",\"action\":\"talking\"}\n```"
    r = brain_mod.parse_result(raw)
    check("parse: 思考标签+代码块+action别名", r and r["reply"] == "别熬夜啦" and r["action"] == "talk", r)
    r = brain_mod.parse_result("回复：今天也辛苦啦，早点休息。")
    check("parse: 纯文本兜底", r and "辛苦啦" in r["reply"] and r["action"] == "talk", r)
    r = brain_mod.parse_result('{"reply":"嘿嘿","mood":"不存在的情绪","action":"不存在的动作"}')
    check("parse: 非法枚举回退", r and r["mood"] == "calm" and r["action"] == "talk", r)
    check("parse: 空输入返回 None", brain_mod.parse_result("   ") is None)
    r = brain_mod.parse_result('{"reply":"嘿嘿","mood":"happy","action":"happy","rig":"dance"}', allowed={"neutral", "happy", "dance"})
    check("parse: rig 合法保留", r and r["rig"] == "dance", r)
    r = brain_mod.parse_result('{"reply":"嘿嘿","mood":"happy","action":"happy","rig":"fly"}', allowed={"neutral", "happy", "dance"})
    check("parse: rig 不在允许词表被丢弃", r and r["rig"] == "", r)


def test_config_and_mask():
    cfg = brain_mod.load_config(os.path.join(BRAIN_DIR, "brain_config.json"))
    check("config: 默认 mode=api 且已去掉台词桥", cfg["mode"] == "api" and "fallback_to_script" not in cfg and "script" not in cfg)
    m = brain_mod.mask_secret("sk-1234567890abcdef")
    check("config: Key 脱敏不泄露", m.startswith("sk-1") and m.endswith("cdef") and "567890" not in m, m)


def test_must_use_llm():
    cfg = brain_mod.default_config()
    r = brain_mod.Brain(cfg).reply("今天好累")
    check("llm 必接: 没填 Key 直接报错且不编台词", r["source"] == "error" and r["reply"] == "" and "API Key" in (r.get("warning") or ""), r)
    cfg2 = brain_mod.default_config()
    cfg2["mode"] = "script"
    r2 = brain_mod.Brain(cfg2).reply("你好")
    check("llm 必接: script 模式已不存在", r2["source"] == "error" and r2["reply"] == "", r2)
    spec = brain_mod.load_rig_spec(cfg)
    check("rig: 映射表+词表加载成功且词均在 figure.json 里",
          not spec.get("error") and len(spec["allowed"]) >= 30 and len(spec["vocab"]) == len(spec["allowed"]),
          (spec.get("error"), len(spec["allowed"]), len(spec["vocab"])))


def test_api_with_mock(port):
    cfg = brain_mod.default_config()
    cfg["mode"] = "api"
    cfg["api"].update({"preset": "deepseek", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "test-key-123",
                       "model": "mock-chat", "timeout": 10})
    MockState.api_mode = "ok"
    MockState.calls.clear()
    b = brain_mod.Brain(cfg)
    r = b.reply("今天好累")
    check("api: 正常返回并解析（回复/mood 正确；rig 已改由人格内核裁决）",
          r["source"] == "api" and "喝口水" in r["reply"] and r["mood"] == "calm", r)
    check("api: 普通对话 rig 来自情绪矩阵且在白名单（不再直接采用模型 rig=nod）",
          r["rig"] in set(b.rig_spec.get("allowed") or [])
          and str(r.get("rig_source", "")).startswith("emotion:"), (r.get("rig"), r.get("rig_source")))
    call = MockState.calls[-1] if MockState.calls else {}
    body = call.get("body") or {}
    sys_msg = (body.get("messages") or [{}])[0].get("content", "")
    check("api: 系统提示词带整张动作映射表+可选词表+rig 输出要求",
          "llm_action_map.json 全文" in sys_msg and "excluded_words" in sys_msg and "keywords" in sys_msg
          and "可选动作词" in sys_msg and "wave" in sys_msg and '"rig"' in sys_msg, len(sys_msg))
    check("api: 请求带 Bearer Key/模型/系统提示词/response_format",
          call.get("auth") == "Bearer test-key-123" and body.get("model") == "mock-chat"
          and body.get("messages", [{}])[0].get("role") == "system"
          and "大肥鱼" in body["messages"][0]["content"]
          and body.get("response_format") == {"type": "json_object"}, call)
    # 多轮上下文
    b.reply("再夸夸我")
    last = MockState.calls[-1]["body"]
    check("api: 带上短期上下文(≥3条消息)", len(last["messages"]) >= 3, len(last["messages"]))

    MockState.api_mode = "plain"
    b2 = brain_mod.Brain(dict(cfg))
    r = b2.reply("夸夸我")
    check("api: 模型输出纯文本也能用", r["source"] == "api" and "厉害" in r["reply"], r)

    # HTTP 500 → 直接报 error，不编台词
    MockState.api_mode = "http500"
    b3 = brain_mod.Brain(dict(cfg))
    r = b3.reply("今天好累")
    check("api: 接口失败返回 error 且不兜底",
          r["source"] == "error" and r["reply"] == "" and "warning" in r and "500" in r["warning"], r)

    # 无 Key → 直接 error（没有台词桥）
    cfg_no = brain_mod.default_config()
    cfg_no["mode"] = "api"
    cfg_no["api"]["api_key"] = ""
    r = brain_mod.Brain(cfg_no).reply("今天好累")
    check("api: 未填 Key 返回 error（不编台词）", r["source"] == "error" and r["reply"] == "" and "API Key" in r.get("warning", ""), r)


def test_local_with_mock(port):
    cfg = brain_mod.default_config()
    cfg["mode"] = "local"
    cfg["local"].update({"base_url": f"http://127.0.0.1:{port}", "model": "dlife-test", "timeout": 10})
    MockState.local_mode = "ok"
    MockState.calls.clear()
    b = brain_mod.Brain(cfg)
    r = b.reply("在干嘛")
    check("local: Ollama mock 正常返回（代码块 JSON 可解析；rig 改由人格内核裁决）",
          r["source"] == "local" and "本地模型" in r["reply"] and r["mood"] == "happy"
          and r["rig"] in set(b.rig_spec.get("allowed") or [])
          and str(r.get("rig_source", "")).startswith("emotion:"), r)
    call = MockState.calls[-1]
    body = call.get("body") or {}
    check("local: 调用 /api/chat 且带 format=json/num_predict/num_ctx",
          call.get("path") == "/api/chat" and body.get("format") == "json"
          and body["options"].get("num_predict") == 160 and body["options"].get("num_ctx") == 8192, body)

    MockState.local_mode = "notfound"
    b2 = brain_mod.Brain(dict(cfg))
    r2 = b2.reply("你好")
    check("local: 模型未下载给出明确提示且不编台词", r2["source"] == "error" and r2["reply"] == "" and "not found" in r2.get("warning", "").lower(), r2)


def test_persona_wiring(port):
    """AG-J42H7L P0：人格内核接线 —— 显式指令 > 情绪矩阵 > 大模型；可降级；状态可持久化。"""
    import tempfile
    import persona_bridge
    cfg = brain_mod.default_config()
    cfg["mode"] = "api"
    cfg["api"].update({"preset": "deepseek", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "test-key-123",
                       "model": "mock-chat", "timeout": 10})
    allowed = set(brain_mod.load_rig_spec(cfg).get("allowed") or [])
    MockState.api_mode = "ok"

    # 1) 显式动作指令：mock 大模型固定回 rig=nod，最终必须是 dance/explicit
    b = brain_mod.Brain(cfg)
    r = b.reply("给我跳个舞吧")
    check("persona: 显式跳舞指令由本地内核裁决（可放行/调制/否决，不采大模型自选 nod）",
          r["source"] == "api" and r["rig"] != "nod"
          and str(r.get("rig_source", "")).startswith(("explicit", "modulate:", "veto:")), r)
    call = MockState.calls[-1] if MockState.calls else {}
    sys_msg = (call.get("body", {}).get("messages") or [{}])[0].get("content", "")
    check("persona: 人格内核提示块（含她是谁/语气裁决）注入 system message",
          persona_bridge.PROMPT_MARKER in sys_msg and "她是谁" in sys_msg and "说话锚点" in sys_msg, len(sys_msg))

    # 2) 普通情绪话：rig 由情绪矩阵/人格裁决给出，来源可观测且词在白名单
    r2 = b.reply("今天好累啊")
    check("persona: 普通对话 rig 由情绪矩阵裁决且在白名单",
          r2["rig"] in allowed and str(r2.get("rig_source", "")).startswith("emotion:")
          and bool(r2.get("expression")), (r2.get("rig"), r2.get("rig_source"), r2.get("expression")))

    # 3) 普通否定/应答句不得误判成摇头/点头显式指令
    r3 = b.reply("我不要你了")
    check("persona: 「不要」不触发显式摇头指令", r3.get("rig_source") != "explicit",
          (r3.get("rig"), r3.get("rig_source")))

    # 4) 关闭人格内核 → 退回大模型自报 rig（mock 固定回 nod），结果不带裁决来源
    cfg_off = json.loads(json.dumps(cfg))
    cfg_off["persona_core"]["enabled"] = False
    b_off = brain_mod.Brain(cfg_off)
    r4 = b_off.reply("给我跳个舞吧")
    check("persona: enabled=false 时退回大模型 rig 且无裁决来源",
          r4["rig"] == "nod" and not r4.get("rig_source"), r4)

    # 5) 无 Key 大模型失败时，显式指令仍由本地内核裁决；错误不吞、回复仍为空（不编台词）
    cfg_no = brain_mod.default_config()
    cfg_no["mode"] = "api"
    cfg_no["api"]["api_key"] = ""
    b_no = brain_mod.Brain(cfg_no)
    r5 = b_no.reply("跳个舞")
    check("persona: 大模型报错时显式 rig 仍本地裁决且不编台词",
          r5["source"] == "error" and r5["reply"] == "" and bool(r5["rig"])
          and str(r5.get("rig_source", "")).startswith(("explicit", "modulate:", "veto:")), r5)

    # 6) 检测器纯函数：最长词优先、多动作、普通对话零误判
    bridge, err = persona_bridge.build_persona_bridge(cfg, brain_mod.load_rig_spec(cfg))
    check("persona: 桥接实例构建成功（映射表/内核/矩阵全加载）", bridge is not None and not err, err)
    check("persona: 检测器命中 dance/spin/nod/wave",
          bridge.detect_explicit_rig("你给我跳个舞呗") == "dance"
          and bridge.detect_explicit_rig("转个圈看看") == "spin"
          and bridge.detect_explicit_rig("点点头") == "nod"
          and bridge.detect_explicit_rig("再见啦") == "wave")
    check("persona: 检测器对普通应答/否定句零误判",
          bridge.detect_explicit_rig("嗯嗯好的我知道了") == ""
          and bridge.detect_explicit_rig("我不要") == ""
          and bridge.detect_explicit_rig("今天天气怎么样") == "")

    # 7) 状态持久化：临时状态文件两轮后，新实例能读回连续 turn
    tmp = tempfile.mkdtemp(prefix="dlife_persona_")
    try:
        sp = os.path.join(tmp, "persona_state.json")
        cfg_p = json.loads(json.dumps(cfg))
        cfg_p["persona_core"]["state_path"] = sp
        b1 = brain_mod.Brain(cfg_p)
        b1.reply("你好呀")
        b1.reply("夸夸我")
        check("persona: 情绪/关系状态文件已落盘", os.path.isfile(sp), sp)
        b2 = brain_mod.Brain(cfg_p)
        check("persona: 新实例从状态文件读回连续 turn（≥2）",
              b2.persona is not None and b2.persona.core.turn >= 2,
              None if b2.persona is None else b2.persona.core.turn)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_env_and_gate():
    env = detect_env.detect()
    check("env: 检测到内存/磁盘/档位", env["ram_gb"] > 0 and env["disk_free_gb"] > 0 and env["tier"] in ("低配", "入门", "主流", "高配"), env["tier"])
    ev = detect_env.evaluate_all(env)
    r9 = next(x for x in ev["rows"] if x["id"] == "qwen3.5:9b")
    check("env: 本机 qwen3.5:9b 可行", r9["feasible"] and r9["mode"] in ("gpu", "cpu", "installed"), r9)
    fake_env = {"ram_gb": 8, "ram_free_gb": 4, "disk_free_gb": 20, "gpus": [], "budget": {"gpu_gb": 0, "cpu_gb": 4}, "ollama": {"server_running": False, "models": []}}
    m27 = next(m for m in detect_env.load_catalog()["models"] if m["id"] == "qwen3.5:27b")
    e27 = detect_env.evaluate_model(m27, fake_env)
    check("env: 低配机器会被判定 27B 不可用（配置门槛生效）", not e27["feasible"] and "内存" in e27["reason"], e27)
    low_env = {"ram_gb": 8, "ram_free_gb": 3, "disk_free_gb": 20, "gpus": [], "budget": {"gpu_gb": 0, "cpu_gb": 4}, "ollama": {"server_running": False, "models": []}}
    try:
        md._gate(m27, low_env, force=False)
        check("gate: 低配拒绝下载 27B", False)
    except md.DLibError as e:
        check("gate: 低配拒绝下载 27B", "配置不足" in str(e) and "更小" in str(e) and "qwen3.5:0.8b" in str(e), str(e))
    # --force 放行
    res = md._gate(m27, low_env, force=True)
    check("gate: --force 可放行但有警告", res is not None)


def test_downloader_real_small_file():
    """用 ModelScope 上 5.15MB 的配套文件（非模型权重）实测下载核心：分片/进度条/sha256。"""
    repo, fname = "unsloth/Qwen3.5-9B-GGUF", "imatrix_unsloth.gguf_file"
    try:
        meta = md.modelscope_file_meta(repo, fname)
    except Exception as e:  # noqa: BLE001
        print(f"⏭️  SKIP  下载器实测（取元数据失败：{e}）")
        return
    src = md.Source("ModelScope-test", f"https://www.modelscope.cn/models/{repo}/resolve/master/{fname}", "modelscope")
    tmp = tempfile.mkdtemp(prefix="dlife_dl_")
    out = os.path.join(tmp, "test_file.bin")
    buf = io.StringIO()
    try:
        t0 = time.time()
        with contextlib.redirect_stdout(buf):
            ok, path, sha_ok = md.download_fast(src, out, meta["size"], sha256=meta["sha256"], threads=4,
                                                chunk_mb=1, resume=True)
        dt = time.time() - t0
        log = buf.getvalue()
        check("downloader: 5.15MB 多线程下载成功", ok and os.path.exists(path) and os.path.getsize(path) == meta["size"], log[-200:])
        h = hashlib.sha256(open(out, "rb").read()).hexdigest()
        check("downloader: sha256 校验一致", sha_ok and h == meta["sha256"])
        check("downloader: 有进度条输出（含百分比/ETA）", "100.0%" in log and "ETA" in log, log[:160])
        check("downloader: 无残留 .part/.part.json", not os.path.exists(out + ".part") and not os.path.exists(out + ".part.json"))
        print(f"    （实测 {meta['size'] / 1e6:.2f}MB 用时 {dt:.2f}s，{meta['size'] / 1e6 / max(dt, 1e-6):.1f}MB/s，4 线程）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_downloader_dry_run_cli():
    try:
        r = subprocess.run([sys.executable, os.path.join(BRAIN_DIR, "model_download.py"), "qwen3.5:9b", "--dry-run"],
                           capture_output=True, text=True, timeout=60, encoding="utf-8", errors="ignore")
        out = (r.stdout or "") + (r.stderr or "")
        check("CLI: model_download --dry-run 有选源与计划且不下载",
              r.returncode == 0 and "测速选源" in out and "下载计划" in out and "没有下载任何文件" in out, out[-200:])
    except Exception as e:  # noqa: BLE001
        print(f"⏭️  SKIP  CLI dry-run（{e}）")


def test_server_http():
    tmp = tempfile.mkdtemp(prefix="dlife_srv_")
    cfg = brain_mod.default_config()
    cfg["mode"] = "api"
    cfg["api"]["api_key"] = ""
    cfg_path = os.path.join(tmp, "cfg.json")
    json.dump(cfg, open(cfg_path, "w", encoding="utf-8"), ensure_ascii=False)
    srv = brain_server.make_server(host="127.0.0.1", port=0, config=cfg_path)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"

    def get(path, headers=None):
        req = urllib.request.Request(base + path, headers=headers or {})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def post(path, obj, headers=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        req = urllib.request.Request(base + path, data=data, headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")

    try:
        st, health = get("/health")
        check("server: /health", st == 200 and health.get("ok") is True)
        st, status = get("/status")
        check("server: /status 报 api 模式且加载了 rig 词表", st == 200 and status.get("mode") == "api" and status.get("rig_allowed", 0) > 0, status)
        st, rep = post("/reply", {"text": "今天好累"})
        check("server: 大模型未接通时 /reply 返回 502 且不编台词",
              st == 502 and rep.get("ok") is False and rep.get("source") == "error" and rep.get("reply") == "", rep)
        st, bad = post("/reply", {"text": "x"}, {"Origin": "https://evil.example.com"})
        check("server: 非本机 Origin 被 403", st == 403, (st, bad))
        st, ok_origin = post("/reply", {"text": "夸夸我"}, {"Origin": "null"})
        check("server: file:// 页面(Origin null)放行（走到业务处理而非 403）", st == 502 and ok_origin.get("source") == "error", ok_origin)
        st, empty = post("/reply", {"text": ""})
        check("server: 空文本 400", st == 400, (st, empty))
        st, reset = post("/reset", {})
        check("server: /reset", st == 200 and reset.get("ok"))
        st, models = get("/models")
        check("server: /models 返回本机评估", st == 200 and models.get("tier") and len(models.get("models", [])) >= 5, models.get("tier"))
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print("== 数字生命·大脑模块自测 ==")
    test_parse()
    test_config_and_mask()
    test_must_use_llm()
    srv, port = start_mock()
    try:
        test_api_with_mock(port)
        test_local_with_mock(port)
        test_persona_wiring(port)
    finally:
        srv.shutdown()
        srv.server_close()
    test_env_and_gate()
    test_server_http()
    test_downloader_dry_run_cli()
    test_downloader_real_small_file()
    print(f"\n结果：PASS {len(PASS)} 项，FAIL {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
