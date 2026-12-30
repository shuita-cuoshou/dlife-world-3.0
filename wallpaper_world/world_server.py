#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""world_server.py —— 世界服务（静态页 + 世界状态 API + 互动接口）

启动：python world_server.py            # http://127.0.0.1:8770
页面：
  /world       观察窗（全景 / 摄像机切换 / 需求面板 / 事件日志 / 对话）
  /wallpaper   壁纸视图（纯摄像机画面 + 点她互动）
接口：
  GET  /api/state               世界完整状态（含 now）
  POST /api/interact {"text"}   → 她回话（走 brain：云端 Key / 本地模型 / 台词桥兜底）
  POST /api/feed {"refill":true} 添饭 / 清空（测试用）
"""
import argparse
import json
import mimetypes
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from world_sim import World, ZONES, WORLD_W, FLOOR_Y  # noqa: E402

MAX_BODY = 16 * 1024
PAGES = {"/": "world.html", "/world": "world.html", "/wallpaper": "wallpaper.html"}
STATIC_EXT = (".html", ".js", ".css", ".json", ".png", ".jpg", ".svg", ".ico")
# 别人人工绑好骨头的完整模型包（只读别名，绝不修改包内文件）
WHALE_RIG_ROOT = os.path.normpath(os.path.join(
    ROOT, "..", "手工绑骨模型_Coopanion大肥鱼Plus", "Coopanion-DeepSeek-Whale-Plus-main"))
WHALE_RIG_EXT = (".js", ".json", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".css")


def _origin_ok(origin):
    if not origin:
        return True
    o = origin.lower()
    return (o in ("null", "file://") or o.startswith("http://127.0.0.1") or o.startswith("http://localhost")
            or o.startswith("https://127.0.0.1") or o.startswith("https://localhost"))


class Handler(BaseHTTPRequestHandler):
    server_version = "dlife-world/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        if getattr(self.server, "verbose", False):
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

    def _bytes(self, code, body, ctype, cache="no-cache"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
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
            raise ValueError("body too large")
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
        world = self.server.world
        if path == "/api/state":
            self._json(200, world.public_state())
            return
        if path == "/api/health":
            self._json(200, {"ok": True, "service": "dlife-world", "canvas": [WORLD_W, 1080],
                             "zones": {k: v["x"] for k, v in ZONES.items()}, "floor_y": FLOOR_Y})
            return
        if path == "/api/persona":
            bridge = getattr(getattr(world, "brain", None), "persona", None)
            if bridge is None:
                self._json(200, {"ok": True, "enabled": False, "error": getattr(world.brain, "persona_error", "brain not loaded")
                                 if getattr(world, "brain", None) else "brain not loaded"})
            else:
                st = bridge.core.status()
                st["ok"] = True
                st["enabled"] = True
                st["clock"] = bridge.clock_status()
                st["explicit_commands"] = len(bridge.commands)
                self._json(200, st)
            return
        if path in PAGES:
            fp = os.path.join(ROOT, PAGES[path])
            if not os.path.exists(fp):
                self._json(404, {"ok": False, "error": f"missing {PAGES[path]}"})
                return
            data = open(fp, "rb").read()
            self._bytes(200, data, "text/html; charset=utf-8")
            return
        # 人工绑骨模型包（只读别名 → ../手工绑骨模型_Coopanion大肥鱼Plus/Coopanion-DeepSeek-Whale-Plus-main）
        if path.startswith("/whale-rig/"):
            rel = path[len("/whale-rig/"):]
            fp = os.path.normpath(os.path.join(WHALE_RIG_ROOT, rel))
            if (not os.path.isdir(WHALE_RIG_ROOT)) or (not fp.startswith(WHALE_RIG_ROOT)) \
                    or (not os.path.isfile(fp)) or (not fp.lower().endswith(WHALE_RIG_EXT)):
                self._json(404, {"ok": False, "error": "whale-rig asset not found"})
                return
            ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
            if fp.endswith(".js"):
                ctype = "application/javascript; charset=utf-8"
            elif fp.endswith(".json"):
                ctype = "application/json; charset=utf-8"
            self._bytes(200, open(fp, "rb").read(), ctype, cache="public, max-age=3600")
            return
        # 大肥鱼帧素材（只读别名 → 同目录 assets/，没有就退回旧工作区的 ../数字生命_EP01/assets）
        if path.startswith("/dlife-assets/"):
            _bases = [os.path.join(ROOT, "assets"), os.path.normpath(os.path.join(ROOT, "..", "数字生命_EP01", "assets"))]
            base = next((b for b in _bases if os.path.isdir(b)), _bases[-1])
            fp = os.path.normpath(os.path.join(base, path[len("/dlife-assets/"):]))
            # 发布包里的帧是 WebP（更小）；页面仍按 .png 请求时自动回退到同名 .webp
            if (not os.path.isfile(fp)) and fp.lower().endswith(".png"):
                alt = fp[:-4] + ".webp"
                if os.path.isfile(alt):
                    fp = alt
            if (not fp.startswith(base)) or (not os.path.isfile(fp)) or (not fp.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))):
                self._json(404, {"ok": False, "error": "asset not found"})
                return
            ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
            self._bytes(200, open(fp, "rb").read(), ctype, cache="public, max-age=86400")
            return
        # 静态文件（限本目录内，防目录穿越）
        rel = path.lstrip("/")
        fp = os.path.normpath(os.path.join(ROOT, rel))
        if (not fp.startswith(ROOT)) or (not os.path.isfile(fp)) or (not fp.lower().endswith(STATIC_EXT)):
            self._json(404, {"ok": False, "error": "not found"})
            return
        ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
        if fp.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        if fp.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        self._bytes(200, open(fp, "rb").read(), ctype)

    def do_POST(self):  # noqa: N802
        origin = self.headers.get("Origin")
        if origin and not _origin_ok(origin):
            self._json(403, {"ok": False, "error": "origin not allowed"})
            return
        path = self.path.split("?", 1)[0]
        world = self.server.world
        try:
            data = self._read_json()
        except Exception as e:  # noqa: BLE001
            self._json(400, {"ok": False, "error": f"bad json: {e}"})
            return
        if path == "/api/interact":
            text = str(data.get("text") or "").strip()[:200]
            if not text:
                self._json(400, {"ok": False, "error": "text required"})
                return
            res = world.interact(text)
            self._json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/feed":
            res = world.feed(bool(data.get("refill", True)))
            self._json(200, res)
            return
        self._json(404, {"ok": False, "error": "not found"})


def make_server(host="127.0.0.1", port=8770, reset=False, verbose=False):
    world = World(reset=reset)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    httpd.world = world
    httpd.verbose = verbose
    Handler.verbose = verbose
    return httpd, world


def serve(host="127.0.0.1", port=8770, reset=False, verbose=False):
    httpd, world = make_server(host, port, reset, verbose)
    stop = threading.Event()
    # V3 独立时间线程：按真实墙钟推进人格参数（情绪衰减/遗忘/需求漂移），与对话事件共用内核锁
    bridge = getattr(getattr(world, "brain", None), "persona", None)
    pc_cfg = (getattr(getattr(world, "brain", None), "cfg", None) or {}).get("persona_core") or {}
    if bridge is not None:
        try:
            cstat = bridge.start_clock(
                interval=float(pc_cfg.get("clock_interval_sec", 10)),
                persist_interval=float(pc_cfg.get("clock_persist_sec", 30)),
            )
            print(f"[persona] 时间线程已启动：每 {cstat['interval_sec']}s 推进参数，每 {cstat['persist_interval_sec']}s 原子落盘", flush=True)
        except Exception as e:  # noqa: BLE001
            print("[persona] 时间线程启动失败：", e, flush=True)

    def loop():
        last = time.time()
        while not stop.is_set():
            time.sleep(0.5)
            now = time.time()
            try:
                world.tick(min(now - last, 2.0))
                last = now
            except Exception as e:  # noqa: BLE001
                print("[world] tick error:", e, flush=True)

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    real_port = httpd.server_address[1]
    print(f"海面小屋已开张：http://{host}:{real_port}/world  （壁纸视图：http://{host}:{real_port}/wallpaper）", flush=True)
    print("按 Ctrl+C 停止（状态已自动存档到 world_state.json）。", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        stop.set()
        if bridge is not None:
            try:
                bridge.stop_clock()
            except Exception:
                pass
        try:
            world.save(force=True)
        except Exception:
            pass
        httpd.server_close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="数字生命 · 海面小屋 世界服务")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--reset", action="store_true", help="清空世界存档，从新的一天开始")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    return serve(args.host, args.port, args.reset, args.verbose)


if __name__ == "__main__":
    sys.exit(main())
