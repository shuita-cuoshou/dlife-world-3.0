#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""model_download.py —— 本地大模型快速下载器（内置“测速选源 + 多线程分片 + 断点续传 + 实时进度条 + 校验 + 导入 Ollama”）

为什么需要它：Ollama 官方仓库国内下载慢且只有单连接；ModelScope 国内直连快（实测约 10MB/s 单线程），
但 Ollama 自己不会去 ModelScope 拉。本脚本把两边接起来：
  1) 先 detect_env 检测本机配置，够格才允许下载（不够就拒绝并推荐更小模型）
  2) 对同一模型在 ModelScope / hf-mirror 之间自动测速，挑最快的源
  3) 多线程分片下载（默认 4MB/片、12 连接），断点续传，实时进度条（百分比/大小/速度/剩余时间/连接数）
  4) 下载完做 sha256 校验
  5) 生成 Modelfile 并 `ollama create` 导入为本机模型（如 dlife-qwen3.5-9b），默认清理 GGUF 省硬盘
  6) 两个源都不可用时，兜底走 `ollama pull`（输出它自带进度）

用法：
  python model_download.py --list                      # 看模型目录 + 本机能不能跑
  python model_download.py qwen3.5:9b --dry-run        # 只检测配置、测速、给出下载计划，不下载
  python model_download.py qwen3.5:9b                  # 真正下载 + 校验 + 导入 Ollama
  python model_download.py qwen3.5:9b --threads 12 --chunk-mb 4 --progress-json
  python model_download.py qwen3.5:27b --force         # 配置不够仍强行下载（不推荐）
  python model_download.py qwen3.5:9b --via ollama     # 兜底：直接 ollama pull
  python model_download.py qwen3.5:9b --import-only    # GGUF 已下好，只补做导入
"""
import argparse
import collections
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

BRAIN_DIR = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(BRAIN_DIR, "models_catalog.json")


def _default_models_dir():
    """GGUF 暂存目录：放在纯 ASCII 的用户目录（避免中文路径导致个别 Ollama 版本导入失败）。"""
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return os.path.join(os.environ["LOCALAPPDATA"], "dlife", "models")
    return os.path.join(os.path.expanduser("~"), ".dlife", "models")


DEFAULT_MODELS_DIR = _default_models_dir()
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) dlife-brain/1.0"
OLLAMA_BASE = "http://127.0.0.1:11434"

sys.path.insert(0, BRAIN_DIR)
try:
    import detect_env
except Exception:  # pragma: no cover
    detect_env = None
try:
    import net_util
    net_util.force_ipv4()  # 避免坏 IPv6 记录把每个请求拖慢 20 秒（CDN 实测）
except Exception:  # pragma: no cover
    pass


class DLibError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- 小工具
def human_bytes(n):
    """十进制单位（1GB = 1e9B），与模型目录里标注的 GB 口径一致。"""
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{n:.2f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1000.0


def fmt_eta(sec):
    try:
        sec = int(max(0, round(sec)))
    except Exception:
        return "--:--"
    if sec < 3600:
        return f"{sec // 60:02d}:{sec % 60:02d}"
    return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


def load_catalog():
    with open(CATALOG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def find_model(model_id, catalog=None):
    catalog = catalog or load_catalog()
    for m in catalog.get("models", []):
        if m["id"] == model_id or m.get("ollama_tag") == model_id or m.get("ollama_name") == model_id:
            return m
    raise DLibError(f"模型目录里没有：{model_id}（用 --list 看可选项）")


def _get_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception as e:  # noqa: BLE001
        raise DLibError(f"请求失败 {url.split('/')[2]}：{e}")


def _http_get_text(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read().decode("utf-8", "ignore")
    except Exception:
        return ""


# ----------------------------------------------------------------------------- 进度
class Progress:
    """实时进度条：Tk 终端用 \r 单行刷新；非终端每 2 秒一行；--progress-json 输出 JSON 行。"""

    def __init__(self, total, label="下载", json_mode=False, stream=None, min_interval_tty=0.5, min_interval_pipe=2.0):
        self.total = max(1, int(total))
        self.done = 0
        self.label = label
        self.json_mode = json_mode
        self.stream = stream or sys.stdout
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.min_interval = min_interval_tty if self.tty else min_interval_pipe
        self._last = 0.0
        self._t0 = time.time()
        self._samples = collections.deque(maxlen=40)
        self._active = ""
        self._printed_any = False
        self._finished = False

    def update(self, done, active="", force=False):
        self.done = max(0, min(int(done), self.total))
        now = time.time()
        if not force and (now - self._last) < self.min_interval:
            return
        self._last = now
        self._samples.append((now, self.done))
        while len(self._samples) > 2 and now - self._samples[0][0] > 3.0:
            self._samples.popleft()
        if len(self._samples) >= 2 and self._samples[-1][0] > self._samples[0][0]:
            t0, d0 = self._samples[0]
            speed = (self.done - d0) / (now - t0)
        else:
            speed = self.done / max(now - self._t0, 1e-6)
        eta = (self.total - self.done) / speed if speed > 1 else float("inf")
        pct = self.done * 100.0 / self.total
        if self.json_mode:
            ev = {"event": "progress", "label": self.label, "done": self.done, "total": self.total,
                  "pct": round(pct, 2), "speed_bps": int(speed), "eta_s": int(eta) if eta != float("inf") else None,
                  "active": active}
            print(json.dumps(ev, ensure_ascii=False), flush=True)
            return
        width = 28
        filled = int(width * self.done / self.total)
        bar = "#" * filled + "-" * (width - filled)
        line = (f"{self.label} [{bar}] {pct:5.1f}%  {human_bytes(self.done)}/{human_bytes(self.total)}  "
                f"{human_bytes(speed)}/s  ETA {fmt_eta(eta)}")
        if active:
            line += f"  {active}"
        if self.tty:
            self.stream.write("\r" + line + " " * 4)
            if force:
                self.stream.write("\n")
            self.stream.flush()
        else:
            self.stream.write(line + "\n")
            self.stream.flush()
        self._printed_any = True

    def finish(self, newline=True):
        if self._finished:
            return
        self._finished = True
        self.update(self.total, force=True)
        if newline and self.tty and not self.json_mode:
            self.stream.write("\n")
            self.stream.flush()

    def log(self, msg):
        """进度条模式下打印不影响进度条的文字。"""
        if self.tty and not self.json_mode and self._printed_any:
            self.stream.write("\r" + " " * 110 + "\r" + msg + "\n")
        else:
            print(msg, flush=True)
        self.stream.flush()


# ----------------------------------------------------------------------------- 源解析 / 测速
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def resolve_direct_url(resolve_url, timeout=15):
    """把 model scope / hf-mirror 的 resolve 链接解析成最终可用的 CDN 直链（支持多跳）。"""
    opener = urllib.request.build_opener(NoRedirect)
    url = resolve_url
    for _ in range(6):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.geturl()
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.headers else None
            if e.code in (301, 302, 303, 307, 308) and loc:
                from urllib.parse import urljoin
                url = urljoin(url, loc)
                continue
            raise DLibError(f"HTTP {e.code}：{e.reason}")
        except Exception as e:  # noqa: BLE001
            raise DLibError(f"{type(e).__name__}: {e}")
    raise DLibError("重定向次数过多")


class Source:
    """一个下载源（带直链缓存，失效可刷新）。"""

    def __init__(self, name, resolve_url, kind):
        self.name = name
        self.resolve_url = resolve_url
        self.kind = kind
        self._direct = None
        self._at = 0.0
        self._lock = threading.Lock()

    def direct(self, refresh=False, timeout=15):
        with self._lock:
            if refresh or not self._direct or (time.time() - self._at) > 240:
                self._direct = resolve_direct_url(self.resolve_url, timeout)
                self._at = time.time()
            return self._direct


def modelscope_file_meta(repo, filename, timeout=15):
    """ModelScope API 给到精确的 Size 与 Sha256。"""
    url = f"https://www.modelscope.cn/api/v1/models/{repo}/repo/files?Revision=master"
    data = _get_json(url, timeout)
    files = (data.get("Data") or {}).get("Files") or []
    for f in files:
        if f.get("Name") == filename:
            return {"size": int(f.get("Size") or 0), "sha256": (f.get("Sha256") or "").lower() or None}
    raise DLibError(f"ModelScope 仓库 {repo} 里找不到文件 {filename}")


def build_sources(model):
    src = model.get("source") or {}
    out = []
    if src.get("modelscope"):
        ms = src["modelscope"]
        out.append(Source("ModelScope", f"https://www.modelscope.cn/models/{ms['repo']}/resolve/master/{ms['file']}",
                          "modelscope"))
    if src.get("hf_mirror"):
        hf = src["hf_mirror"]
        out.append(Source("hf-mirror", f"https://hf-mirror.com/{hf['repo']}/resolve/main/{hf['file']}", "hf-mirror"))
    return out


def probe_source(source, sample_bytes=4 * 1024 * 1024, timeout=12):
    """对单源测速：解析直链 → Range 拉 4MB 计时（样本太小会被 TLS 握手/首包时间带偏）。"""
    res = {"name": source.name, "kind": source.kind, "ok": False, "speed_bps": 0, "total": None,
           "sha256": None, "error": ""}
    t0 = time.time()
    try:
        direct = source.direct(refresh=True, timeout=min(timeout, 12))
        req = urllib.request.Request(direct, headers={"User-Agent": UA, "Range": f"bytes=0-{sample_bytes - 1}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            cr = r.headers.get("Content-Range") or ""
            m = re.search(r"/(\d+)$", cr)
            if m:
                res["total"] = int(m.group(1))
            etag = (r.headers.get("ETag") or "").strip().strip('"').lower()
            if re.fullmatch(r"[0-9a-f]{64}", etag):
                res["sha256"] = etag
            n, status = 0, getattr(r, "status", 200)
            while n < sample_bytes:
                buf = r.read(min(65536, sample_bytes - n))
                if not buf:
                    break
                n += len(buf)
        dt = max(time.time() - t0, 1e-6)
        if n <= 0:
            raise DLibError("收到 0 字节")
        res["ok"] = True
        res["speed_bps"] = int(n / dt)
        res["status"] = status
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"[:160]
    return res


def choose_source(model, via="auto", probe_timeout=12, threads_probe=3, log=print):
    """测速并挑最快源。返回 (picked_source, meta, probes)。"""
    sources = build_sources(model)
    if via != "auto":
        sources = [s for s in sources if s.name.lower().replace("-", "") == via.lower().replace("-", "")]
        if not sources:
            if via == "ollama":
                return None, None, []
            raise DLibError(f"该模型没有 {via} 源")
    if not sources:
        return None, None, []
    probes = [None] * len(sources)
    ths = []
    for i, s in enumerate(sources):
        t = threading.Thread(target=lambda i=i, s=s: probes.__setitem__(i, probe_source(s, timeout=probe_timeout)))
        t.start()
        ths.append(t)
    for t in ths:
        t.join()

    log("测速选源：")
    best = None
    best_i = -1
    for i, p in enumerate(probes):
        if p["ok"]:
            log(f"  {p['name']:<12} {human_bytes(p['speed_bps'])}/s  ✅")
            if best is None or p["speed_bps"] > best["speed_bps"]:
                best, best_i = p, i
        else:
            log(f"  {p['name']:<12} 不可用（{p['error'][:70]}）")
    if best is None:
        return None, None, probes

    picked = sources[best_i]
    meta = {"size": best.get("total") or int(float(model["size_gb"]) * 1e9),
            "sha256": best.get("sha256")}
    # ModelScope 能拿到权威的 size/sha256，补齐/纠正
    if picked.kind == "modelscope":
        try:
            m = modelscope_file_meta(model["source"]["modelscope"]["repo"], model["source"]["modelscope"]["file"])
            meta.update({"size": m["size"], "sha256": m["sha256"]})
        except Exception as e:  # noqa: BLE001
            log(f"  （ModelScope 元数据接口失败：{e}；用测速时的值）")
    return picked, meta, probes


# ----------------------------------------------------------------------------- 多线程分片下载核心
def plan_chunks(total, chunk_size, done=None):
    done = set(done or ())
    n = (int(total) + chunk_size - 1) // chunk_size
    return [i for i in range(n) if i not in done], n


def load_state(part_path, total, chunk_size, sha256):
    state_path = part_path + ".json"
    if not os.path.exists(state_path):
        return None
    try:
        st = json.load(open(state_path, "r", encoding="utf-8"))
        if int(st.get("size", -1)) != int(total) or int(st.get("chunk_size", -1)) != int(chunk_size):
            return None
        if sha256 and st.get("sha256") and st["sha256"] != sha256:
            return None
        if not os.path.exists(part_path) or os.path.getsize(part_path) != int(total):
            return None
        return st
    except Exception:
        return None


def save_state(part_path, state):
    tmp = part_path + ".json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, part_path + ".json")


def _verify_sha256(part_path, expected, label="校验", json_mode=False):
    if not expected:
        print(f"{label}：源站未提供 sha256，跳过内容校验（只校验大小）", flush=True)
        return True
    total = os.path.getsize(part_path)
    h = hashlib.sha256()
    done = 0
    t0 = time.time()
    prog = Progress(total, label=label, json_mode=json_mode)
    with open(part_path, "rb") as f:
        while True:
            buf = f.read(4 * 1024 * 1024)
            if not buf:
                break
            h.update(buf)
            done += len(buf)
            prog.update(done)
    prog.finish()
    got = h.hexdigest()
    ok = got.lower() == expected.lower()
    sp = total / max(time.time() - t0, 1e-6)
    print(f"sha256：{got[:16]}… {'✅ 一致' if ok else '❌ 不一致（期望 ' + expected[:16] + '…）'}  读盘 {human_bytes(sp)}/s",
          flush=True)
    return ok


def _single_stream_download(source, part_path, total, prog, stop_event):
    """服务器不支持 Range 时的兜底：单流顺序重下（覆盖已有内容）。"""
    direct = source.direct(refresh=True, timeout=20)
    req = urllib.request.Request(direct, headers={"User-Agent": UA})
    done = 0
    with urllib.request.urlopen(req, timeout=60) as r, open(part_path, "wb") as f:
        while True:
            buf = r.read(512 * 1024)
            if not buf:
                break
            f.write(buf)
            done += len(buf)
            prog.update(done)
            if stop_event.is_set():
                raise DLibError("已中止")
    if total and done != total:
        raise DLibError(f"单流下载长度不对：{done} != {total}")
    return done


def download_fast(source, out_path, total, sha256=None, threads=12, chunk_mb=4, json_mode=False,
                  resume=True, allow_single_fallback=True):
    """核心：多线程分片下载到 out_path（先写 .part，校验通过后改名）。返回 (ok, final_path, sha_ok)。"""
    total = int(total)
    chunk_size = max(256 * 1024, int(chunk_mb * 1024 * 1024))
    part_path = out_path + ".part"
    state_path = part_path + ".json"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # 已存在完整文件：直接校验
    if os.path.exists(out_path) and os.path.getsize(out_path) == total:
        if not sha256 or _verify_sha256(out_path, sha256, label="已有文件校验", json_mode=json_mode):
            return True, out_path, True
        print("已有文件校验不通过，重新下载。", flush=True)

    st = load_state(part_path, total, chunk_size, sha256) if resume else None
    if st:
        done_chunks = set(int(x) for x in st.get("done", []))
        done_bytes = sum(min(chunk_size, total - i * chunk_size) for i in done_chunks)
        print(f"断点续传：发现上次进度 {len(done_chunks)}/{(total + chunk_size - 1) // chunk_size} 片（{human_bytes(done_bytes)}），继续。", flush=True)
    else:
        done_chunks = set()
        done_bytes = 0
        try:
            if os.path.exists(part_path):
                os.remove(part_path)
            if os.path.exists(state_path):
                os.remove(state_path)
        except OSError:
            pass
        with open(part_path, "wb") as f:
            f.truncate(total)

    pending, n_chunks = plan_chunks(total, chunk_size, done_chunks)
    print(f"开始下载：{human_bytes(total)} · {n_chunks} 片 × {chunk_mb}MB · {threads} 线程 · 源 {source.name}", flush=True)

    if not pending:
        ok = _verify_sha256(part_path, sha256, json_mode=json_mode)
        if ok:
            os.replace(part_path, out_path)
            try:
                os.remove(state_path)
            except OSError:
                pass
            return True, out_path, True
        for p in (part_path, state_path):
            try:
                os.remove(p)
            except OSError:
                pass
        raise DLibError("分片记录显示已完成，但 sha256 不匹配：已删除损坏文件，请重新运行下载。")

    q = queue.Queue()
    for i in pending:
        q.put(i)
    lock = threading.Lock()
    stop_event = threading.Event()
    prog = Progress(total, label="下载", json_mode=json_mode)
    prog.update(done_bytes, active=f"conn {min(threads, len(pending))}/{threads}", force=True)
    counters = {"active": 0, "done_bytes": done_bytes, "done_chunks": done_chunks, "err": None, "last_save": time.time()}
    state_holder = {"size": total, "sha256": sha256, "chunk_size": chunk_size, "done": sorted(done_chunks)}

    def worker():
        while not stop_event.is_set():
            try:
                idx = q.get_nowait()
            except queue.Empty:
                return
            start = idx * chunk_size
            end = min(total, start + chunk_size) - 1
            want = end - start + 1
            with lock:
                counters["active"] += 1
            ok = False
            last_err = None
            try:
                for attempt in range(4):
                    if stop_event.is_set():
                        return
                    try:
                        direct = source.direct(refresh=(attempt > 0), timeout=20)
                        req = urllib.request.Request(direct, headers={"User-Agent": UA,
                                                                     "Range": f"bytes={start}-{end}"})
                        with urllib.request.urlopen(req, timeout=40) as r:
                            status = getattr(r, "status", 200)
                            if status == 200 and start > 0:
                                raise DLibError("RANGE_IGNORED")
                            buf = bytearray()
                            while len(buf) < want:
                                seg = r.read(min(256 * 1024, want - len(buf)))
                                if not seg:
                                    break
                                buf.extend(seg)
                        if len(buf) != want:
                            raise DLibError(f"分片长度不足 {len(buf)}/{want}")
                        with open(part_path, "r+b") as f:
                            f.seek(start)
                            f.write(buf)
                        ok = True
                        break
                    except DLibError as de:
                        if str(de) == "RANGE_IGNORED":
                            raise
                        last_err = de
                    except Exception as e:  # noqa: BLE001
                        last_err = e
                    time.sleep(0.5 * (attempt + 1))
                if not ok:
                    raise DLibError(f"分片 {idx} 重试 4 次仍失败：{last_err}")
                with lock:
                    counters["done_bytes"] += want
                    counters["done_chunks"].add(idx)
                    if time.time() - counters["last_save"] > 1.0:
                        state_holder["done"] = sorted(counters["done_chunks"])
                        counters["last_save"] = time.time()
                        try:
                            save_state(part_path, state_holder)
                        except Exception:
                            pass
                q.task_done()
            except DLibError as de:
                if str(de) == "RANGE_IGNORED":
                    stop_event.set()
                    with lock:
                        counters["range_ignored"] = True
                    return
                with lock:
                    if counters["err"] is None:
                        counters["err"] = str(de)
                stop_event.set()
                return
            finally:
                with lock:
                    counters["active"] -= 1

    # 不支持 Range 的兜底（通过 probe 结果/异常触发）
    worker_threads = []
    if allow_single_fallback:
        pass
    for _ in range(max(1, min(threads, len(pending)))):
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        worker_threads.append(t)

    # 主循环：刷新进度条
    while any(t.is_alive() for t in worker_threads):
        with lock:
            db = counters["done_bytes"]
            act = counters["active"]
            err = counters["err"]
            ignored = counters.get("range_ignored", False)
        prog.update(db, active=f"conn {act}/{threads}")
        if err or ignored:
            break
        time.sleep(0.25)
    stop_event.set()
    # 等所有线程退出（已经在读的会很快结束）
    deadline = time.time() + 5
    for t in worker_threads:
        t.join(timeout=max(0.1, deadline - time.time()))

    with lock:
        db = counters["done_bytes"]
        err = counters["err"]
        ignored = counters.get("range_ignored", False)
        state_holder["done"] = sorted(counters["done_chunks"])
    try:
        save_state(part_path, state_holder)
    except Exception:
        pass

    if ignored and allow_single_fallback:
        prog.finish()
        print("该源不支持 Range 分片，改为单流下载…", flush=True)
        prog2 = Progress(total, label="下载(单流)", json_mode=json_mode)
        _single_stream_download(source, part_path, total, prog2, threading.Event())
        prog2.finish()
    elif err:
        prog.finish()
        # 保留 .part 与 .json 以便下次断点续传
        raise DLibError(f"下载中断：{err}（已保留断点，可重新运行同一命令续传）")
    else:
        if db < total:
            prog.finish()
            raise DLibError(f"下载未完成：{human_bytes(db)} / {human_bytes(total)}（已保留断点，可续传）")
        prog.finish()

    if not _verify_sha256(part_path, sha256, json_mode=json_mode):
        for p in (part_path, state_path):
            try:
                os.remove(p)
            except OSError:
                pass
        raise DLibError("sha256 校验失败（文件损坏或源站文件变了），已清理损坏分片，请重新运行下载。")

    os.replace(part_path, out_path)
    try:
        os.remove(state_path)
    except OSError:
        pass
    print(f"下载完成并校验通过：{out_path}", flush=True)
    return True, out_path, True


# ----------------------------------------------------------------------------- Ollama 导入 / 兜底
def ollama_server_ok(timeout=2):
    return bool(_http_get_text(OLLAMA_BASE + "/api/version", timeout).strip())


def ollama_tags():
    txt = _http_get_text(OLLAMA_BASE + "/api/tags", 4)
    try:
        return [m["name"] for m in json.loads(txt).get("models", []) if m.get("name")]
    except Exception:
        return []


def ensure_ollama_server(wait_sec=12):
    if ollama_server_ok():
        return True
    exe = detect_env.find_ollama() if detect_env else shutil.which("ollama")
    if not exe:
        return False
    print("Ollama 服务未运行，正在拉起：ollama serve …", flush=True)
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([exe, "serve"], **kwargs)
    except Exception as e:  # noqa: BLE001
        print(f"拉起失败：{e}")
        return False
    t0 = time.time()
    while time.time() - t0 < wait_sec:
        time.sleep(0.6)
        if ollama_server_ok(timeout=1.5):
            print("Ollama 服务已就绪。", flush=True)
            return True
    print("Ollama 服务仍未就绪（请手动打开 Ollama 应用或运行 ollama serve）。", flush=True)
    return False


def import_gguf_to_ollama(ollama_name, gguf_path, keep_gguf=False, timeout=1800):
    exe = detect_env.find_ollama() if detect_env else shutil.which("ollama")
    if not exe:
        print("未找到 Ollama：GGUF 已下载好，装好 Ollama 后运行 --import-only 再导入。", flush=True)
        return False
    if not ensure_ollama_server():
        print(f"GGUF 已保留在：{gguf_path}；Ollama 就绪后运行 --import-only 导入。", flush=True)
        return False
    model_dir = os.path.dirname(gguf_path)
    gguf_name = os.path.basename(gguf_path)
    modelfile = os.path.join(model_dir, "Modelfile")
    abs_gguf = os.path.abspath(gguf_path).replace("\\", "/")
    with open(modelfile, "w", encoding="utf-8") as f:
        f.write(f'FROM "{abs_gguf}"\nPARAMETER temperature 0.85\nPARAMETER num_ctx 4096\n')
    print(f"导入 Ollama：ollama create {ollama_name} -f Modelfile（本地组装，不联网）…", flush=True)
    t0 = time.time()
    proc = subprocess.Popen([exe, "create", ollama_name, "-f", "Modelfile"], cwd=model_dir,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="ignore", bufsize=1)
    last_lines = []
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            if re.search(r"gathering|using existing layer|writing new layer|creating new layer|verifying|writing manifest|success", line, re.I) \
                    or "\r" in line or "%" in line:
                if last_lines and line == last_lines[-1]:
                    continue
                last_lines.append(line)
                if len(last_lines) > 6:
                    last_lines.pop(0)
                sys.stdout.write("\r import: " + line[:100].ljust(100))
                sys.stdout.flush()
            else:
                last_lines.append(line)
        sys.stdout.write("\n")
        proc.wait(timeout=timeout)
    except Exception as e:  # noqa: BLE001
        proc.kill()
        print(f"导入过程异常：{e}")
        return False
    dt = time.time() - t0
    tags = ollama_tags()
    if proc.returncode == 0 and ollama_name in tags:
        print(f"✅ 已导入 Ollama 模型：{ollama_name}（{dt:.1f}s）")
        if not keep_gguf:
            freed = 0
            try:
                freed = os.path.getsize(gguf_path)
            except OSError:
                pass
            for p in (gguf_path, modelfile):
                try:
                    os.remove(p)
                except OSError:
                    pass
            try:
                os.rmdir(model_dir)
            except OSError:
                pass
            print(f"已清理临时 GGUF（Ollama 内部已保存权重，省出 {human_bytes(freed)} 空间）。")
        return True
    print(f"导入失败（退出码 {proc.returncode}）：" + " | ".join(last_lines[-3:]))
    print(f"GGUF 与 Modelfile 保留在 {model_dir}，排查后可用 --import-only 重试。")
    return False


def ollama_pull_fallback(tag):
    exe = detect_env.find_ollama() if detect_env else shutil.which("ollama")
    if not exe:
        raise DLibError("没有可用的 Ollama，无法走 ollama pull 兜底")
    if not ensure_ollama_server():
        raise DLibError("Ollama 服务未就绪，无法 pull")
    print(f"走 Ollama 官方兜底：ollama pull {tag}（速度取决于官方源，进度为 Ollama 自带输出）", flush=True)
    proc = subprocess.Popen([exe, "pull", tag], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="ignore", bufsize=1)
    t0 = time.time()
    buf = ""
    last_beat = time.time()
    for chunk in iter(lambda: proc.stdout.read(256), ""):
        if not chunk:
            break
        buf += chunk
        while "\n" in buf or "\r" in buf:
            parts = re.split(r"[\r\n]", buf, maxsplit=1)
            line = parts[0]
            buf = parts[1] if len(parts) > 1 else ""
            if line.strip():
                sys.stdout.write("\r" + line.strip()[:110].ljust(110))
                sys.stdout.flush()
                last_beat = time.time()
        if time.time() - last_beat > 10:
            sys.stdout.write(f"\r pull 进行中… 已用时 {int(time.time() - t0)}s")
            sys.stdout.flush()
            last_beat = time.time()
    sys.stdout.write("\n")
    rc = proc.wait()
    if rc != 0:
        raise DLibError(f"ollama pull 失败（退出码 {rc}）")
    print(f"✅ ollama pull 完成：{tag}（{time.time() - t0:.0f}s）")
    return True


# ----------------------------------------------------------------------------- 命令入口
def cmd_list():
    catalog = load_catalog()
    env = detect_env.detect() if detect_env else {}
    rows = [detect_env.evaluate_model(m, env) for m in catalog["models"]] if env else []
    print(f"{'模型 id':<16}{'体积':<9}{'档位':<14}{'本机':<20}{'说明'}")
    print("-" * 100)
    for r, m in zip(rows, catalog["models"]):
        if r["mode"] == "installed":
            mark = "已安装"
        elif r["feasible"]:
            mark = "✅ 可加速" if r["mode"] == "gpu" else "🟡 CPU慢速"
        else:
            mark = "❌ 不可用"
        print(f"{r['id']:<16}{str(r['size_gb']) + 'GB':<9}{r['tier']:<14}{mark:<20}{m['summary']}")
    if env:
        print(f"\n本机档位：{env['tier']} | 加速预算 {env['budget']['gpu_gb']}GB | 内存 {env['ram_gb']}GB | 磁盘剩余 {env['disk_free_gb']}GB")
    print("下载：python model_download.py <模型id>   ｜   只测速看计划：加 --dry-run")
    return 0


def _gate(model, env, force):
    ev = detect_env.evaluate_model(model, env) if (detect_env and env) else None
    if ev and ev["mode"] == "installed":
        return ev, True
    if ev and ev["feasible"]:
        return ev, True
    reason = (ev or {}).get("reason") or "环境检测不可用"
    if force:
        print(f"⚠️ --force：本机检测不满足要求（{reason}），仍继续下载。", flush=True)
        return ev, True
    catalog = load_catalog()
    smaller = []
    for m in catalog["models"]:
        r = detect_env.evaluate_model(m, env)
        if r["feasible"] and m["size_gb"] < model["size_gb"]:
            smaller.append(m["id"])
    tip = f" 可改下更小的：{', '.join(smaller[:3])}" if smaller else " 本机内存偏低，建议改用云端 API Key（python brain.py set api）"
    raise DLibError(f"本机配置不足，已拒绝下载 {model['id']}：{reason}。{tip}（确定要试可加 --force，不推荐）")


def _plan_print(model, chosen, meta, env, dest_dir, args):
    need_disk = detect_env.need_disk_gb(model) if detect_env else model["size_gb"] * 1.25 + 1
    print("")
    print("下载计划：")
    print(f"  模型      ：{model['id']}（{model['name']}）")
    print(f"  下载源    ：{chosen.name if chosen else 'Ollama 官方（ollama pull 兜底）'}")
    print(f"  文件大小  ：{human_bytes(meta['size']) if meta else str(model['size_gb']) + 'GB'}")
    if meta and meta.get("sha256"):
        print(f"  sha256    ：{meta['sha256'][:20]}…（下载后校验）")
    print(f"  保存位置  ：{dest_dir}")
    print(f"  线程/分片 ：{args.threads} 线程 × {args.chunk_mb}MB 分片 · 断点续传 · 实时进度条")
    if env:
        print(f"  硬盘检查  ：剩余 {env['disk_free_gb']}GB，需约 {need_disk}GB → {'✅ 够' if env['disk_free_gb'] >= need_disk else '❌ 不够'}")
    print(f"  导入 Ollama：{'跳过（--no-import）' if args.no_import else '完成后 ollama create ' + model['ollama_name'] + '（默认清理 GGUF）'}")
    print(f"  完成后    ：python brain.py set local --model {model['ollama_name']} && python brain.py test")


def run_for_model(model_id, args):
    catalog = load_catalog()
    model = find_model(model_id, catalog)
    env = detect_env.detect() if detect_env else None
    if env:
        ev, ok = _gate(model, env, args.force)
        if ev and ev["mode"] == "installed" and not args.force:
            print(f"✅ {model['id']} 已在本机 Ollama 里（{model['ollama_name']}），无需下载。")
            print(f"   切换到本地大脑：python brain.py set local --model {model['ollama_name']}")
            return 0
        need_disk = detect_env.need_disk_gb(model)
        if env["disk_free_gb"] < need_disk and not args.dry_run:
            raise DLibError(f"硬盘剩余 {env['disk_free_gb']}GB，不够下载+导入（约需 {need_disk}GB）。先清理空间或换 --models-dir。")

    dest_dir = os.path.join(args.models_dir, model["ollama_name"])
    gguf_name = model["source"]["modelscope"]["file"] if model.get("source", {}).get("modelscope") else \
        model["source"]["hf_mirror"]["file"]
    gguf_path = os.path.join(dest_dir, gguf_name)

    if args.import_only:
        if not os.path.exists(gguf_path):
            raise DLibError(f"找不到已下载的 GGUF：{gguf_path}")
        return 0 if import_gguf_to_ollama(model["ollama_name"], gguf_path, args.keep_gguf) else 1

    # 直接指定走 Ollama 官方兜底
    if args.via == "ollama":
        if args.dry_run or args.probe:
            _plan_print(model, None, None, env, dest_dir, args)
            return 0
        ollama_pull_fallback(model["ollama_tag"])
        print(f"下一步：python brain.py set local --model {model['ollama_tag']}")
        return 0

    # 选源（dry-run/probe 也测速）
    chosen, meta, probes = choose_source(model, via=args.via, probe_timeout=args.probe_timeout)
    if chosen is None:
        if args.via != "auto":
            raise DLibError(f"指定的源 {args.via} 不可用，可去掉 --via 让它自动选源或改 --via ollama")
        # 所有 CDN 源都不可用 → 兜底 ollama pull
        print("国内源都不可用，将走 ollama pull 兜底。", flush=True)
        if args.dry_run or args.probe:
            _plan_print(model, None, None, env, dest_dir, args)
            return 0
        try:
            ollama_pull_fallback(model["ollama_tag"])
        except DLibError as e:
            raise DLibError(f"{e}；也可以稍后重试国内源")
        print(f"下一步：python brain.py set local --model {model['ollama_tag']}")
        return 0

    if meta is None and chosen is not None:
        meta = {"size": int(float(model["size_gb"]) * 1e9), "sha256": None}

    if args.probe:
        if meta:
            print(f"最快源：{chosen.name} · {human_bytes(meta['size'])} · sha256 {'有' if meta.get('sha256') else '无'}")
        return 0

    _plan_print(model, chosen, meta, env, gguf_path, args)
    if args.dry_run:
        print("\n--dry-run：只完成了配置检测与测速，没有下载任何文件。")
        return 0

    # 开始下载（默认--yes 直接下；这是用户显式执行下载命令的行为）
    t0 = time.time()
    download_fast(chosen, gguf_path, meta["size"], sha256=meta.get("sha256"),
                  threads=args.threads, chunk_mb=args.chunk_mb, json_mode=args.progress_json,
                  resume=not args.no_resume)
    print(f"下载耗时：{fmt_eta(time.time() - t0)}", flush=True)

    if args.no_import:
        print(f"已下载（未导入）：{gguf_path}\n稍后导入：python model_download.py {model['id']} --import-only")
        return 0

    ok = import_gguf_to_ollama(model["ollama_name"], gguf_path, keep_gguf=args.keep_gguf)
    if not ok:
        print("（下载已完成但导入未成功；GGUF 已保留，可修正后 --import-only 重试）")
        return 1
    print("")
    print(f"下一步：python brain.py set local --model {model['ollama_name']}")
    print("然后  ：python brain.py test")
    return 0


def build_parser():
    ap = argparse.ArgumentParser(description="本地大模型快速下载器（测速选源/多线程/断点续传/进度条/校验/导入 Ollama）")
    ap.add_argument("model_id", nargs="?", help="模型 id，如 qwen3.5:9b（--list 查看全部）")
    ap.add_argument("--list", action="store_true", help="列出模型目录与本机可行性")
    ap.add_argument("--probe", action="store_true", help="只测速选源，不下载")
    ap.add_argument("--dry-run", action="store_true", help="检测配置 + 测速 + 打印下载计划，不下载")
    ap.add_argument("--threads", type=int, default=12, help="下载线程数（默认 12）")
    ap.add_argument("--chunk-mb", type=int, default=4, help="分片大小 MB（默认 4）")
    ap.add_argument("--via", choices=["auto", "modelscope", "hf-mirror", "ollama"], default="auto")
    ap.add_argument("--force", action="store_true", help="配置检测不够也强制下载（不推荐）")
    ap.add_argument("--keep-gguf", action="store_true", help="导入 Ollama 后保留 GGUF 原文件")
    ap.add_argument("--models-dir", default=DEFAULT_MODELS_DIR,
                    help=f"GGUF 暂存目录（默认 {DEFAULT_MODELS_DIR}；导入成功后自动清理）")
    ap.add_argument("--no-import", action="store_true", help="只下载，不导入 Ollama")
    ap.add_argument("--import-only", action="store_true", help="GGUF 已下载，只补做导入")
    ap.add_argument("--no-resume", action="store_true", help="忽略断点重新下载")
    ap.add_argument("--progress-json", action="store_true", help="进度以 JSON 行输出（给界面/壁纸用）")
    ap.add_argument("--probe-timeout", type=float, default=12, help="单源测速超时秒（默认 12）")
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        if args.list or not args.model_id:
            return cmd_list()
        return run_for_model(args.model_id.strip(), args)
    except DLibError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已取消（已下载的分片会保留，可续传）。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
