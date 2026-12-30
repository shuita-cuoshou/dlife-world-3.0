#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""brain_server.py —— 大脑本地 HTTP 服务（给壁纸世界 / 桌宠页面调用）

只监听 127.0.0.1（本机），默认端口 8765。接口：
  GET  /health                     存活检查
  GET  /status                     当前模式 / 是否就绪
  GET  /models                     本机配置评估 + 模型目录可行性
  POST /reply   {"text": "今天好累"}  → {"ok", "reply", "mood", "action", "source", "latency_ms", ...}
  POST /reset                      清空短期对话上下文

CORS 只放行 file://（Origin: null）与 localhost / 127.0.0.1 页面；其他网页的请求返回 403，
防止随便哪个网站都能读你的本地接口。配置修改请走 CLI（python brain.py set ...）。
"""
import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import brain as brain_mod

MAX_BODY = 32 * 1024


def _origin_ok(origin):
    if not origin:
        return True  # 非浏览器请求（curl / 脚本 / 本机进程）
    o = origin.lower()
    return (o in ("null", "file://") or o.startswith("http://127.0.0.1") or o.startswith("http://localhost")
            or o.startswith("https://127.0.0.1") or o.startswith("https://localhost"))


class Handler(BaseHTTPRequestHandler):
    server_version = "dlife-brain/1.0"
    protocol_version = "HTTP/1.1"
    verbose = False

    def log_message(self, fmt, *args):  # noqa: A003
        if self.verbose:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---- helpers
    def _cors(self):
        origin = self.headers.get("Origin")
        if origin and _origin_ok(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > MAX_BODY:
            raise ValueError("请求体过大")
        raw = self.rfile.read(n) if n > 0 else b"{}"
        return json.loads(raw.decode("utf-8", "ignore") or "{}")

    # ---- verbs
    def do_OPTIONS(self):  # noqa: N802
        origin = self.headers.get("Origin")
        if origin and not _origin_ok(origin):
            self._json(403, {"ok": False, "error": "origin not allowed"})
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/health"):
            self._json(200, {"ok": True, "service": "dlife-brain",
                             "endpoints": ["GET /status", "GET /models", "POST /reply", "POST /reset"]})
            return
        if path == "/status":
            cfg = self.server.state["brain"].cfg
            api = cfg.get("api") or {}
            local = cfg.get("local") or {}
            mode = str(cfg.get("mode") or "api")
            api_ready = bool(api.get("base_url") and api.get("model") and api.get("api_key"))
            brain_obj = self.server.state["brain"]
            self._json(200, {
                "ok": True, "mode": mode,
                "persona_name": (cfg.get("persona") or {}).get("name", "大肥鱼"),
                "api_ready": api_ready,
                "api_model": api.get("model") or "",
                "api_key_set": bool(api.get("api_key")),
                "local_model": local.get("model") or "",
                "rig_allowed": len(brain_obj.rig_spec.get("allowed") or []),
                "rig_map_error": brain_obj.rig_spec.get("error") or "",
                "history_messages": len(brain_obj.history),
            })
            return
        if path == "/models":
            try:
                import detect_env
                ev = detect_env.evaluate_all()
                env = ev["env"]
                self._json(200, {
                    "ok": True,
                    "tier": env["tier"], "ram_gb": env["ram_gb"], "disk_free_gb": env["disk_free_gb"],
                    "gpus": env["gpus"], "budget": env["budget"],
                    "ollama": env["ollama"],
                    "recommended": ev.get("recommended"), "recommended_max": ev.get("recommended_max"),
                    "models": ev["rows"],
                })
            except Exception as e:  # noqa: BLE001
                self._json(500, {"ok": False, "error": str(e)})
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        origin = self.headers.get("Origin")
        if origin and not _origin_ok(origin):
            self._json(403, {"ok": False, "error": "origin not allowed"})
            return
        path = self.path.split("?", 1)[0]
        try:
            data = self._read_json()
        except Exception as e:  # noqa: BLE001
            self._json(400, {"ok": False, "error": f"bad json: {e}"})
            return
        if path == "/reply":
            text = str(data.get("text") or "").strip()[:500]
            if not text:
                self._json(400, {"ok": False, "error": "text required"})
                return
            with self.server.state["lock"]:
                res = self.server.state["brain"].reply(text)
            ok = res.get("source") != "error"
            out = {"ok": ok}
            out.update(res)
            self._json(200 if ok else 502, out)
            return
        if path == "/reset":
            with self.server.state["lock"]:
                self.server.state["brain"].reset()
            self._json(200, {"ok": True})
            return
        self._json(404, {"ok": False, "error": "not found"})


def make_server(host="127.0.0.1", port=8765, config=None, verbose=False):
    cfg = brain_mod.load_config(config)
    Handler.verbose = verbose
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    httpd.state = {"brain": brain_mod.Brain(cfg), "lock": threading.Lock()}
    return httpd


def serve(host="127.0.0.1", port=8765, config=None, verbose=False):
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("⚠️ 警告：正在监听非本机地址，局域网内其他设备也能调用你的大脑接口。", flush=True)
    cfg = brain_mod.load_config(config)
    httpd = make_server(host, port, config, verbose)
    real_port = httpd.server_address[1]
    print(f"数字生命·大脑服务已启动：http://{host}:{real_port}  （模式：{cfg.get('mode')}）", flush=True)
    print("接口：GET /status  GET /models  POST /reply {\"text\":\"...\"}  POST /reset", flush=True)
    print("按 Ctrl+C 停止。", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        httpd.server_close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="大脑本地 HTTP 服务（给壁纸世界/前端调用）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--config", default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    return serve(args.host, args.port, args.config, args.verbose)


if __name__ == "__main__":
    sys.exit(main())
