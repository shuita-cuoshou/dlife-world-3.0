#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""detect_env.py —— 本机硬件 / 运行环境检测（数字生命·大脑模块）

作用：在允许用户下载本地大模型之前，先算清楚这台机器能跑多大的模型。
  - 内存 / 空闲内存、硬盘剩余、CPU、显卡（NVIDIA / AMD / Intel / Apple / 统一内存）
  - Ollama 是否安装、服务是否运行、已装哪些模型
  - 结合 models_catalog.json 给出：本机档位、每个候选模型「能不能跑 / 用 GPU 还是 CPU / 缺什么」

只读检测：不安装任何东西、不下载任何文件、不改系统设置。
"""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys

BRAIN_DIR = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(BRAIN_DIR, "models_catalog.json")
OLLAMA_DEFAULT = "http://127.0.0.1:11434"

# 桌面安全余量（GB）：Windows 本身 + 浏览器 + 微信等常驻占用
OS_RESERVE_GB = 4.0
# 统一内存/核显最多愿意分给模型的份额
UNIFIED_SHARE = 0.5
UNIFIED_CAP_GB = 32.0

INTEGRATED_HINTS = (
    "radeon(tm) graphics", "radeon graphics", "radeon 780m", "radeon 880m", "radeon 8060s",
    "radeon 890m", "radeon 860m", "iris", "uhd graphics", "hd graphics", "vega",
    "apple m", "adreno", "microsoft basic display", "qualcomm",
)
DISCRETE_HINTS = ("geforce", "rtx", "gtx", "quadro", "radeon rx", "radeon pro", "arc a", "arc b", "arc pro")
VIRTUAL_HINTS = ("virtual", "idd", "oray", "todesk", "remote", "parsec", "vmware", "virtualbox", "hyper-v", "citrix")


# ----------------------------------------------------------------------------- 基础数据
def _run(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="ignore")
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:  # noqa: BLE001
        return -1, "", f"{type(e).__name__}: {e}"


def get_cpu_name():
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                name, _ = winreg.QueryValueEx(k, "ProcessorNameString")
                if name and str(name).strip():
                    return str(name).strip()
        except Exception:
            pass
    return (platform.processor() or platform.machine() or "unknown").strip()


def get_ram():
    """返回 (总内存GB, 可用内存GB)。"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(st)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return st.ullTotalPhys / 1024 ** 3, st.ullAvailPhys / 1024 ** 3
        except Exception:
            return 0.0, 0.0
    if sys.platform == "darwin":
        rc, out, _ = _run(["sysctl", "-n", "hw.memsize"])
        total = float(out) / 1024 ** 3 if rc == 0 and out else 0.0
        return total, total * 0.5
    try:
        total_kb = avail_kb = 0
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
        return total_kb / 1024 ** 2, avail_kb / 1024 ** 2
    except Exception:
        return 0.0, 0.0


def _classify_gpu(name):
    low = (name or "").lower()
    if any(k in low for k in VIRTUAL_HINTS):
        return "virtual"
    if any(k in low for k in DISCRETE_HINTS):
        return "discrete"
    if any(k in low for k in INTEGRATED_HINTS):
        return "integrated"
    return "integrated" if ("graphics" in low or "gpu" in low) else "unknown"


def get_gpus():
    """返回 [{"name","kind","vram_gb","unified","source"}]。"""
    gpus = []
    # 1) NVIDIA 独显：nvidia-smi 最准
    smi = shutil.which("nvidia-smi")
    if smi:
        rc, out, _ = _run([smi, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"], 12)
        if rc == 0:
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 3:
                    try:
                        total_gb = float(parts[1]) / 1024
                    except ValueError:
                        total_gb = 0.0
                    gpus.append({"name": parts[0], "kind": "discrete", "vram_gb": round(total_gb, 1),
                                 "unified": False, "source": "nvidia-smi"})
    # 2) 系统显卡列表（Windows CIM / 其他系统跳过）
    if sys.platform == "win32" and not any(g["source"] == "nvidia-smi" for g in gpus):
        ps = ("Get-CimInstance Win32_VideoController | "
              "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress")
        rc, out, _ = _run(["powershell", "-NoProfile", "-Command", ps], 20)
        items = []
        if rc == 0 and out:
            try:
                data = json.loads(out)
                items = data if isinstance(data, list) else [data]
            except Exception:
                items = []
        if not items:
            rc, out, _ = _run(["wmic", "path", "win32_VideoController", "get", "Name,AdapterRAM", "/format:csv"], 15)
            for line in out.splitlines()[2:]:
                cols = [c.strip() for c in line.split(",")]
                if len(cols) >= 3 and cols[2]:
                    try:
                        items.append({"Name": cols[2], "AdapterRAM": int(cols[1] or 0)})
                    except ValueError:
                        items.append({"Name": cols[2], "AdapterRAM": 0})
        for it in items:
            name = str(it.get("Name") or "").strip()
            if not name:
                continue
            kind = _classify_gpu(name)
            if kind == "virtual":
                continue
            vram = None
            raw_ram = it.get("AdapterRAM") or 0
            try:
                raw_ram = int(raw_ram)
            except Exception:
                raw_ram = 0
            # AdapterRAM 是 uint32，>3.5GB 会截断/失真；只对小于 3.5GB 的独显当真
            if kind == "discrete" and 0 < raw_ram < 3800 * 1024 * 1024:
                vram = round(raw_ram / 1024 ** 3, 1)
            gpus.append({"name": name, "kind": kind, "vram_gb": vram,
                         "unified": kind == "integrated", "source": "cim"})
    elif sys.platform == "linux" and not gpus:
        rc, out, _ = _run(["bash", "-lc", "lspci 2>/dev/null | grep -i -E 'vga|3d|display'"], 10)
        if rc == 0:
            for line in out.splitlines():
                name = line.split(":", 2)[-1].strip() or line.strip()
                kind = _classify_gpu(name)
                if kind != "virtual":
                    gpus.append({"name": name, "kind": kind, "vram_gb": None,
                                 "unified": kind == "integrated", "source": "lspci"})
    elif sys.platform == "darwin":
        rc, out, _ = _run(["sysctl", "-n", "machdep.cpu.brand_string"], 8)
        chip = out or platform.processor() or "Apple Silicon"
        gpus.append({"name": chip, "kind": "integrated", "vram_gb": None,
                     "unified": True, "source": "sysctl"})
    return gpus


def get_disk_free_gb(path=None):
    try:
        p = path or os.path.expanduser("~")
        return round(shutil.disk_usage(p).free / 1024 ** 3, 1)
    except Exception:
        return 0.0


def find_ollama():
    p = shutil.which("ollama")
    if p:
        return p
    cands = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
        os.path.expandvars(r"%ProgramFiles%\Ollama\ollama.exe"),
        "/usr/local/bin/ollama", "/opt/homebrew/bin/ollama",
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def _http_get_json(url, timeout=2.5):
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:
        return None


def get_ollama():
    exe = find_ollama()
    info = {"installed": bool(exe), "path": exe or "", "version": "", "server_running": False,
            "base_url": OLLAMA_DEFAULT, "models": []}
    if exe:
        rc, out, err = _run([exe, "--version"], 10)
        txt = (out or err or "").strip().splitlines()
        if txt:
            info["version"] = txt[-1].replace("ollama version is", "").strip()
    v = _http_get_json(OLLAMA_DEFAULT + "/api/version")
    if v and v.get("version"):
        info["server_running"] = True
        info["version"] = info["version"] or str(v["version"])
        tags = _http_get_json(OLLAMA_DEFAULT + "/api/tags")
        if tags and isinstance(tags.get("models"), list):
            info["models"] = [m.get("name", "") for m in tags["models"] if m.get("name")]
    return info


# ----------------------------------------------------------------------------- 预算与评估
def compute_budget(ram_gb, gpus):
    """把内存/显存折算成两个上限：gpu_gb（加速可用）与 cpu_gb（纯内存）。"""
    discrete_vram = [g["vram_gb"] for g in gpus if g["kind"] == "discrete" and g.get("vram_gb")]
    unified = any(g.get("unified") or g["kind"] == "integrated" for g in gpus)

    gpu_budget = max(discrete_vram) if discrete_vram else 0.0
    if unified:
        shared = min(max(ram_gb - 8.0, 0.0) * UNIFIED_SHARE, UNIFIED_CAP_GB)
        gpu_budget = max(gpu_budget, shared)
    cpu_budget = max(ram_gb - OS_RESERVE_GB, 0.0)
    return {
        "gpu_gb": round(gpu_budget, 1),
        "cpu_gb": round(cpu_budget, 1),
        "unified_memory": unified,
        "has_accel": gpu_budget > 0,
    }


def _tier_of(budget):
    best = max(budget["cpu_gb"], budget["gpu_gb"])
    if budget["gpu_gb"] >= 18 or best >= 32:
        return "高配"
    if budget["gpu_gb"] >= 8 or best >= 18:
        return "主流"
    if budget["gpu_gb"] >= 4 or best >= 9:
        return "入门"
    return "低配"


def detect():
    ram_gb, ram_free_gb = get_ram()
    gpus = get_gpus()
    budget = compute_budget(ram_gb, gpus)
    disk_free = get_disk_free_gb()
    ollama = get_ollama()
    tier = _tier_of(budget)
    return {
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "cpu": get_cpu_name(),
        "cpu_threads": os.cpu_count() or 0,
        "ram_gb": round(ram_gb, 1),
        "ram_free_gb": round(ram_free_gb, 1),
        "disk_free_gb": disk_free,
        "gpus": gpus,
        "budget": budget,
        "tier": tier,
        "ollama": ollama,
    }


def need_memory_gb(model):
    """跑起来大约需要的内存/显存：权重 * 1.10（KV cache 等）+ 2GB 余量。"""
    return round(float(model.get("size_gb", 0)) * 1.10 + 2.0, 2)


def need_disk_gb(model):
    """下载 + 校验 + 导入需要的硬盘：权重 * 1.25 + 1GB。"""
    return round(float(model.get("size_gb", 0)) * 1.25 + 1.0, 2)


def evaluate_model(model, env):
    """返回该模型在这台机器上的可行性。"""
    need_mem = need_memory_gb(model)
    need_disk = need_disk_gb(model)
    ram_gb = float(env.get("ram_gb", 0))
    ram_free = float(env.get("ram_free_gb", ram_gb))
    budget = env.get("budget", {})

    mem_mode, mem_reason = None, ""
    if env.get("ollama", {}).get("server_running") and model.get("ollama_name") in env["ollama"].get("models", []):
        mem_mode, mem_reason = "installed", "已下载并导入 Ollama"

    if not mem_mode:
        if budget.get("gpu_gb", 0) >= need_mem:
            mem_mode = "gpu"
            mem_reason = f"显存/共享内存预算 {budget['gpu_gb']}GB ≥ 需要 {need_mem}GB，可加速运行"
        elif budget.get("cpu_gb", 0) >= need_mem:
            mem_mode = "cpu"
            mem_reason = f"只能走 CPU/内存（预算 {budget['cpu_gb']}GB ≥ {need_mem}GB），会比较慢"
        else:
            mem_reason = f"内存/显存不够：需要约 {need_mem}GB，本机可用预算 GPU {budget.get('gpu_gb', 0)}GB / CPU {budget.get('cpu_gb', 0)}GB"

    min_ram = float(model.get("min_ram_gb", 0))
    reasons = []
    if ram_gb and ram_gb < min_ram:
        reasons.append(f"总内存 {ram_gb}GB 低于最低要求 {min_ram}GB")
    if not mem_mode:
        reasons.append(mem_reason)
    min_disk = need_disk
    disk_ok = (not env.get("disk_free_gb")) or env["disk_free_gb"] >= min_disk
    if not disk_ok:
        reasons.append(f"硬盘剩余 {env.get('disk_free_gb')}GB < 需要 {min_disk}GB")

    feasible = bool(mem_mode) and not reasons
    speed = {"gpu": "快（GPU/核显加速）", "cpu": "慢（纯 CPU 应急）", "installed": "已安装"}.get(mem_mode, "—")
    return {
        "id": model.get("id"),
        "name": model.get("name"),
        "size_gb": model.get("size_gb"),
        "need_mem_gb": need_mem,
        "need_disk_gb": need_disk,
        "tier": model.get("tier", ""),
        "feasible": feasible,
        "mode": mem_mode,
        "speed": speed,
        "reason": "；".join(reasons) if reasons else mem_reason,
    }


def load_catalog(path=None):
    with open(path or CATALOG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def evaluate_all(env=None, catalog=None):
    env = env or detect()
    catalog = catalog or load_catalog()
    rows = [evaluate_model(m, env) for m in catalog.get("models", [])]
    by_id = {r["id"]: r for r in rows}

    # 默认推荐：优先带 recommended 标记的 9B，否则取「可跑且档位最高」的
    rec = "qwen3.5:9b" if by_id.get("qwen3.5:9b", {}).get("feasible") else None
    if not rec:
        order = ["qwen3.5:4b", "qwen3.5:2b", "qwen3.5:0.8b"]
        rec = next((i for i in order if by_id.get(i, {}).get("feasible")), None)
    # 本机最高可跑（只认能加速/已装的型号，纯 CPU 慢速不当作“最高可跑”）
    max_order = ["qwen3.5:27b", "qwen3.5:9b", "qwen3.5:4b", "qwen3.5:2b", "qwen3.5:0.8b"]
    max_id = None
    for i in max_order:
        r = by_id.get(i)
        if r and r["feasible"] and r["mode"] in ("gpu", "installed"):
            max_id = i
            break
    if not max_id:
        max_id = rec
    return {"env": env, "rows": rows, "recommended": rec, "recommended_max": max_id,
            "models": {m["id"]: m for m in (catalog.get("models") or [])}}


# ----------------------------------------------------------------------------- 展示
def disp_width(s):
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(s))


def pad(s, width):
    s = str(s)
    return s + " " * max(0, width - disp_width(s))


def print_env_report(env=None, eval_result=None, file=None):
    file = file or sys.stdout
    env = env or (eval_result or {}).get("env") or detect()
    ev = eval_result or evaluate_all(env)
    budget = env["budget"]
    gpus = env.get("gpus") or []
    gpu_txt = "；".join(
        f"{g['name']}" + (f"（{g['vram_gb']}GB 显存）" if g.get("vram_gb") else
                           ("（核显/统一内存）" if g.get("unified") or g["kind"] == "integrated" else ""))
        for g in gpus) or "未检测到可用显卡"
    print(f"本机环境：{env['os']} | RAM {env['ram_gb']}GB（可用 {env['ram_free_gb']}GB）| CPU {env['cpu_threads']} 线程", file=file)
    print(f"显卡    ：{gpu_txt}", file=file)
    print(f"可用预算：加速 {budget['gpu_gb']}GB / 纯内存 {budget['cpu_gb']}GB | 硬盘剩余 {env['disk_free_gb']}GB | 档位：{env['tier']}", file=file)
    ol = env.get("ollama", {})
    if ol.get("installed"):
        state = "服务运行中" if ol.get("server_running") else "服务未启动（ollama serve）"
        print(f"Ollama  ：已安装 {ol.get('version') or ''}（{state}；已导入模型 {len(ol.get('models') or [])} 个）", file=file)
    else:
        print("Ollama  ：未安装（仅用云端 API 不需要；要用本地模型需装 Ollama）", file=file)
    print("", file=file)
    header = f"{pad('模型 id', 16)}{pad('体积', 9)}{pad('档位', 14)}{pad('本机', 22)}说明"
    print(header, file=file)
    print("-" * min(110, disp_width(header) + 5), file=file)
    for r in ev["rows"]:
        if r["feasible"]:
            mark = "✅ " + ("已装" if r["mode"] == "installed" else ("可加速" if r["mode"] == "gpu" else "可跑(CPU慢)"))
        else:
            mark = "❌ 不可用"
        print(f"{pad(r['id'], 16)}{pad(str(r['size_gb']) + 'GB', 9)}{pad(r['tier'], 14)}{pad(mark, 22)}{r['name']}", file=file)
        if not r["feasible"]:
            print(f"{' ' * 16}└ {r['reason']}", file=file)
    print("", file=file)
    if ev.get("recommended"):
        note = f"默认推荐：{ev['recommended']}"
        if ev.get("recommended_max") and ev["recommended_max"] != ev["recommended"]:
            note += f"；本机最高可跑：{ev['recommended_max']}（更聪明但更占资源）"
        print(note, file=file)
    else:
        print("本机内存偏低，建议先用云端 API Key；本地仅可试 qwen3.5:0.8b（加 --force 强制下载）。", file=file)


def main(argv=None):
    ap = argparse.ArgumentParser(description="检测本机能否本地跑大模型（只读）")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args(argv)
    ev = evaluate_all()
    if args.json:
        print(json.dumps({"env": ev["env"], "recommended": ev["recommended"],
                          "recommended_max": ev["recommended_max"], "rows": ev["rows"]},
                         ensure_ascii=False, indent=2))
    else:
        print_env_report(ev["env"], ev)
    return 0


if __name__ == "__main__":
    sys.exit(main())
