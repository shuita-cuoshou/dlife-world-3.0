#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wall_host.py — 把「海面小屋」的摄像机画面挂进 Windows 桌面壁纸层，并把鼠标点击映射成她的操作。

做三件事：
  1. 用本机 Chromium（无边框 app 模式）打开 http://127.0.0.1:8770/wallpaper?host=1，
     把它 SetParent 到 Progman 下、排在桌面图标层(SHELLDLL_DefView) 之下、系统壁纸层(WorkerW) 之上
     → 桌面图标、窗口、任务栏一切照常，画面只在桌面“底下”铺满（Win11 24H2+ 层级）。
  2. 装 WH_MOUSE_LL 低级鼠标钩子（不动你的鼠标、不抢焦点）：
     · 鼠标在别的地方（窗口/任务栏/对话框里）→ 完全放行；
     · 点在桌面上且落在桌面图标上 → 放行（图标照常打开/选中）；
     · 点在桌面空白处、且正好点中她的轮廓（和壁纸页 hitPet 同一套相机/轮廓算法）→ 吞掉这次点击并弹对话窗；
     · 其余一律放行。
  3. 弹窗是独立的置顶小窗（能正常打字、能点快捷键）：
     「添一碗白饭」「今天好累」「夸夸我」「你在干嘛呀」或直接打字回车 → 调 /api/feed、/api/interact。

用法：
  python wall_host.py            # 启动（会自动确保 world_server 在跑）
  python wall_host.py --stop     # 停掉上次启动的壁纸宿主
  python wall_host.py --no-adopt # 只开窗口不挂进桌面（调试）

退出：右键托盘图标 → 退出壁纸。
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

# ---- DPI 感知：必须在建窗口之前设置；之后屏幕/鼠标坐标都是物理像素 ----
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent
PORT = 8770
BASE = "http://127.0.0.1:%d" % PORT
DEBUG_PORT = 9225
PIDFILE = ROOT / ".wall_host.json"
LOGFILE = ROOT / "wall_chrome.log"

USER32 = ctypes.WinDLL("user32", use_last_error=True)
K32 = ctypes.WinDLL("kernel32", use_last_error=True)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _arg(fn, args, res=None):
    fn.argtypes = args
    if res is not None:
        fn.restype = res
    return fn


_arg(USER32.FindWindowW, [wt.LPCWSTR, wt.LPCWSTR], wt.HWND)
_arg(USER32.FindWindowExW, [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR], wt.HWND)
_arg(USER32.GetWindow, [wt.HWND, wt.UINT], wt.HWND)
_arg(USER32.GetClassNameW, [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int)
_arg(USER32.GetWindowTextW, [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int)
_arg(USER32.GetWindowThreadProcessId, [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD)
_arg(USER32.WindowFromPoint, [wt.POINT], wt.HWND)
_arg(USER32.SetParent, [wt.HWND, wt.HWND], wt.HWND)
_arg(USER32.SetWindowPos, [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT], wt.BOOL)
_arg(USER32.GetWindowLongW, [wt.HWND, ctypes.c_int], ctypes.c_long)
_arg(USER32.SetWindowLongW, [wt.HWND, ctypes.c_int, ctypes.c_long], ctypes.c_long)
_arg(USER32.SetLayeredWindowAttributes, [wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD], wt.BOOL)
_arg(USER32.ShowWindow, [wt.HWND, ctypes.c_int], wt.BOOL)
_arg(USER32.IsWindowVisible, [wt.HWND], wt.BOOL)
_arg(USER32.IsWindow, [wt.HWND], wt.BOOL)
_arg(USER32.SendMessageTimeoutW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.c_void_p], wt.BOOL)
_arg(USER32.SendMessageW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], ctypes.c_ssize_t)
_arg(USER32.EnumWindows, [WNDENUMPROC, wt.LPARAM], wt.BOOL)
_arg(USER32.EnumChildWindows, [wt.HWND, WNDENUMPROC, wt.LPARAM], wt.BOOL)
_arg(USER32.GetAncestor, [wt.HWND, wt.UINT], wt.HWND)
_arg(USER32.GetForegroundWindow, [], wt.HWND)
_arg(USER32.SetForegroundWindow, [wt.HWND], wt.BOOL)
_arg(USER32.BringWindowToTop, [wt.HWND], wt.BOOL)
_arg(USER32.AttachThreadInput, [wt.DWORD, wt.DWORD, wt.BOOL], wt.BOOL)
_arg(USER32.SetWindowsHookExW, [ctypes.c_int, ctypes.c_void_p, wt.HINSTANCE, wt.DWORD], wt.HANDLE)
_arg(USER32.CallNextHookEx, [wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM], ctypes.c_ssize_t)
_arg(USER32.UnhookWindowsHookEx, [wt.HANDLE], wt.BOOL)
_arg(K32.GetCurrentThreadId, [], wt.DWORD)
_arg(K32.OpenProcess, [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE)
_arg(K32.VirtualAllocEx, [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, wt.DWORD], ctypes.c_void_p)
_arg(K32.WriteProcessMemory, [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p], wt.BOOL)
_arg(K32.ReadProcessMemory, [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p], wt.BOOL)


def log(*a):
    print("[wall_host %s]" % time.strftime("%H:%M:%S"), *a, flush=True)


def get_class(h):
    buf = ctypes.create_unicode_buffer(256)
    USER32.GetClassNameW(h, buf, 256)
    return buf.value


def get_title(h):
    buf = ctypes.create_unicode_buffer(512)
    USER32.GetWindowTextW(h, buf, 512)
    return buf.value


def desktop_layers():
    """返回 (Progman, SHELLDLL_DefView, WorkerW, 桌面图标 SysListView32)。
    Win11 24H2+：Progman 直接包含 SHELLDLL_DefView 与它在 Z 序下方的 WorkerW（壁纸层）。
    Win10~23H2：SHELLDLL_DefView 在某个顶层 WorkerW 里，另有一个底层 WorkerW 当壁纸层。
    """
    prog = USER32.FindWindowW("Progman", None)
    if not prog:
        return None
    defview = USER32.FindWindowExW(prog, None, "SHELLDLL_DefView", None)
    worker = USER32.FindWindowExW(prog, None, "WorkerW", None)
    if not defview:
        # 老结构：顶层 WorkerW 夹着 SHELLDLL_DefView
        hits = []

        def cb(h, l):
            if get_class(h) == "WorkerW":
                sv = USER32.FindWindowExW(h, None, "SHELLDLL_DefView", None)
                if sv:
                    hits.append((h, sv))
            return True

        USER32.EnumWindows(WNDENUMPROC(cb), 0)
        if hits:
            worker = USER32.FindWindowW("WorkerW", None)
            defview = hits[0][1]
    if not worker:
        for _ in range(4):
            USER32.SendMessageTimeoutW(prog, 0x052C, 0, 0, 0x2, 1200, None)
            time.sleep(0.25)
            worker = USER32.FindWindowExW(prog, None, "WorkerW", None)
            if worker:
                break
    lv = None
    if defview:
        lv = USER32.FindWindowExW(defview, None, "SysListView32", None)
    return prog, defview, worker, lv


def print_zorder(prog):
    out = []
    ch = USER32.GetWindow(prog, 5)  # GW_CHILD
    while ch:
        out.append("%s:%s%s" % (hex(ch), get_class(ch), "" if USER32.IsWindowVisible(ch) else "(隐)"))
        ch = USER32.GetWindow(ch, 2)  # GW_HWNDNEXT
    return " > ".join(out)


# ---------------------------------------------------------------- 图标命中（LVM_HITTEST，跨进程）
class LVHITTESTINFO(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("flags", wt.UINT), ("iItem", ctypes.c_int),
                ("iGroup", ctypes.c_int), ("iSubItem", ctypes.c_int)]


class IconHit:
    """问桌面图标列表：这个坐标是不是落在某个图标上。是 → 这次点击必须放行给资源管理器。"""

    def __init__(self, lv):
        self.lv = lv
        self.hp = None
        self.addr = None

    def _init(self):
        self.hp = None
        self.addr = None
        if not self.lv or not USER32.IsWindow(self.lv):
            return
        pid = wt.DWORD()
        USER32.GetWindowThreadProcessId(self.lv, ctypes.byref(pid))
        if not pid.value:
            return
        hp = K32.OpenProcess(0x0008 | 0x0010 | 0x0020 | 0x0400, False, pid.value)  # VM_OP|VM_READ|VM_WRITE|QUERY_INFO
        if not hp:
            return
        addr = K32.VirtualAllocEx(hp, None, ctypes.sizeof(LVHITTESTINFO), 0x1000 | 0x2000, 0x04)
        if not addr:
            K32.CloseHandle(hp)
            return
        self.hp, self.addr = hp, addr

    def hit(self, x, y):
        if not self.hp:
            self._init()
        if not self.hp:
            return False
        if not USER32.IsWindow(self.lv):
            return False
        info = LVHITTESTINFO()
        info.pt = wt.POINT(int(x), int(y))
        K32.WriteProcessMemory(self.hp, self.addr, ctypes.byref(info), ctypes.sizeof(info), None)
        USER32.SendMessageW(self.lv, 0x1012, 0, self.addr)  # LVM_HITTEST
        K32.ReadProcessMemory(self.hp, self.addr, ctypes.byref(info), ctypes.sizeof(info), None)
        # iItem>=0 命中图标；<0 是空白。注意不同 DPI 下 lv 用物理像素，这里已按进程 DPI 感知坐标传入
        return info.iItem >= 0


# ---------------------------------------------------------------- 世界状态 + 点击命中（复刻 world_core.js 的相机）
class World:
    VW, VH = 1920, 1080
    W, CY, FLOOR, PET_H = 3400.0, 540.0, 930.0, 520.0

    def __init__(self):
        self.state = None
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self.stop.is_set():
            try:
                with urllib.request.urlopen(BASE + "/api/state", timeout=1.2) as r:
                    st = json.loads(r.read().decode("utf-8"))
                with self.lock:
                    self.state = st
            except Exception:
                pass
            self.stop.wait(0.35)

    def get(self):
        with self.lock:
            return self.state

    @staticmethod
    def camera(st, now):
        pet = st.get("pet") or {}
        try:
            px = float(pet.get("x", 1120))
        except Exception:
            px = 1120.0
        try:
            fu = float(st.get("focus_until") or 0)
        except Exception:
            fu = 0.0
        z = 1.17 if fu > now else 1.04
        lo = World.VW / (2 * z)
        hi = World.W - World.VW / (2 * z)
        cx = min(max(px, lo), hi)
        return cx, World.CY, z, px

    @staticmethod
    def view_transform():
        sw, sh = USER32.GetSystemMetrics(0), USER32.GetSystemMetrics(1)
        k = max(sw / World.VW, sh / World.VH)  # 和 wallpaper.html 的 fitCanvas() 一致
        left = (sw - World.VW * k) / 2.0
        top = (sh - World.VH * k) / 2.0
        return sw, sh, k, left, top

    def hit(self, x, y):
        st = self.get()
        if not st:
            return False
        _sw, _sh, k, left, top = self.view_transform()
        sx = (x - left) / k
        sy = (y - top) / k
        cx, cy, z, px = self.camera(st, time.time())
        wx = (sx - self.VW / 2) / z + cx
        wy = (sy - self.VH / 2) / z + cy
        dx = abs(wx - px)
        tp = self.FLOOR + 14 - self.PET_H
        if wy < tp + 200:
            return (dx < 172) and (wy > tp + 8)
        if wy <= self.FLOOR + 18:
            return dx < 136 + (wy - (tp + 200)) * 0.09
        return False

    def pet_screen(self):
        """她头部中心在屏幕上的物理像素坐标（用于给弹窗定位）。"""
        st = self.get()
        if not st:
            return None
        sw, sh, k, left, top = self.view_transform()
        cx, cy, z, px = self.camera(st, time.time())
        tp = self.FLOOR + 14 - self.PET_H
        wx, wy = px, tp + 130
        sx = self.VW / 2 + (wx - cx) * z
        sy = self.VH / 2 + (wy - cy) * z
        return left + sx * k, top + sy * k


def http_json(path, payload=None, timeout=70):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def ensure_server():
    try:
        with urllib.request.urlopen(BASE + "/api/health", timeout=1.5) as r:
            if json.loads(r.read().decode("utf-8")).get("ok"):
                return True
    except Exception:
        pass
    log("world_server 未在运行，正在启动 …")
    lf = open(ROOT / "server.log", "ab")
    subprocess.Popen([sys.executable, str(ROOT / "world_server.py"), "--port", str(PORT)],
                     cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT,
                     creationflags=0x08000000)  # CREATE_NO_WINDOW
    for _ in range(30):
        time.sleep(0.3)
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=1.5) as r:
                if json.loads(r.read().decode("utf-8")).get("ok"):
                    return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------- 鼠标低级钩子
class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


LowLevelMouseProc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class MouseHook:
    WH_MOUSE_LL = 14
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202

    def __init__(self, on_down):
        self.on_down = on_down
        self.swallow_up = False
        self.hook = None
        self._proc = LowLevelMouseProc(self._callback)

    def install(self):
        self.hook = USER32.SetWindowsHookExW(self.WH_MOUSE_LL, self._proc, None, 0)
        if not self.hook:
            raise OSError("SetWindowsHookEx(WH_MOUSE_LL) 失败: %s" % ctypes.get_last_error())
        return self.hook

    def uninstall(self):
        if self.hook:
            USER32.UnhookWindowsHookEx(self.hook)
            self.hook = None

    def _callback(self, nCode, wParam, lParam):
        try:
            if nCode == 0:
                info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (info.flags & 0x01):  # 非脚本注入
                    if wParam == self.WM_LBUTTONDOWN:
                        if self.on_down(info.pt.x, info.pt.y):
                            self.swallow_up = True
                            return 1
                    elif wParam == self.WM_LBUTTONUP and self.swallow_up:
                        self.swallow_up = False
                        return 1
        except Exception as e:  # 钩子里绝不能抛
            try:
                log("hook error:", repr(e))
            except Exception:
                pass
        return USER32.CallNextHookEx(self.hook, nCode, wParam, lParam)


# ---------------------------------------------------------------- Chromium 壁纸窗口
def find_chromium():
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "ms-playwright"
    cands = sorted(base.glob("chromium-*/chrome-win64/chrome.exe"))
    if cands:
        return str(cands[-1])
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(p):
            return p
    return None


class WallWindow:
    def __init__(self):
        self.proc = None
        self.hwnd = None

    def start(self, adopt=True):
        chrome = find_chromium()
        if not chrome:
            raise RuntimeError("找不到 Chromium/Edge（ms-playwright/chromium-*）")
        sw, sh = USER32.GetSystemMetrics(0), USER32.GetSystemMetrics(1)
        profile = ROOT / ".wall_profile"
        profile.mkdir(exist_ok=True)
        args = [
            chrome,
            "--app=%s/wallpaper?host=1" % BASE,
            "--user-data-dir=%s" % profile,
            "--remote-debugging-port=%d" % DEBUG_PORT,
            "--remote-allow-origins=*",
            "--window-size=%d,%d" % (sw, sh),
            "--window-position=-3200,-3200",  # 先在屏幕外出现，挂进桌面后再挪到 0,0
            "--force-device-scale-factor=1",
            "--high-dpi-support=1",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-features=CalculateNativeWinOcclusion",
            "--autoplay-policy=no-user-gesture-required",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-infobars",
        ]
        lf = open(LOGFILE, "ab")
        self.proc = subprocess.Popen(args, stdout=lf, stderr=subprocess.STDOUT,
                                     creationflags=0x08000000)  # CREATE_NO_WINDOW（仅无控制台，GUI 照常）
        hwnd = self._wait_window(timeout=15)
        if not hwnd:
            raise RuntimeError("Chromium 窗口没有出现（见 %s）" % LOGFILE)
        self.hwnd = hwnd
        log("Chromium 窗口:", hex(hwnd), "pid", self.proc.pid, "title", get_title(hwnd))
        if adopt:
            self.adopt()
        return hwnd

    def _wait_window(self, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = []

            def cb(h, l):
                p = wt.DWORD()
                USER32.GetWindowThreadProcessId(h, ctypes.byref(p))
                if p.value == self.proc.pid and get_class(h) == "Chrome_WidgetWin_1":
                    t = get_title(h)
                    if "壁纸" in t or USER32.IsWindowVisible(h):
                        found.append(h)
                return True

            USER32.EnumWindows(WNDENUMPROC(cb), 0)
            if found:
                # 优先标题含“壁纸”的
                found.sort(key=lambda h: 0 if "壁纸" in get_title(h) else 1)
                return found[0]
            time.sleep(0.2)
        return None

    def adopt(self):
        layers = desktop_layers()
        if not layers or not layers[0]:
            raise RuntimeError("找不到桌面 Progman 窗口")
        prog, defview, worker, lv = layers
        hwnd = self.hwnd
        sw, sh = USER32.GetSystemMetrics(0), USER32.GetSystemMetrics(1)
        GWL_STYLE, GWL_EXSTYLE = -16, -20
        # 壁纸层：Win11 24H2+ 里 WorkerW 是 Progman 的子窗口、排在 SHELLDLL_DefView 下面。
        # 把窗口挂成 WorkerW 的子窗口 → 天然位于桌面图标层之下；不设 WS_EX_LAYERED（Chrome 自己用 DirectComposition）。
        target = worker or prog
        style = USER32.GetWindowLongW(hwnd, GWL_STYLE)
        style = (style & ~(0x00CF0000 | 0x80000000)) | 0x40000000 | 0x10000000 | 0x02000000 | 0x04000000
        USER32.SetWindowLongW(hwnd, GWL_STYLE, style)
        ex = USER32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ex = ex & ~(0x00040000 | 0x00000100 | 0x00000200 | 0x00000001 | 0x00080000)
        USER32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
        USER32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        r = USER32.SetParent(hwnd, target)
        err = ctypes.get_last_error()
        log("SetParent(%s -> %s) = %s err=%s" % (hex(hwnd), get_class(target), hex(r) if r else None, err))
        # 挂进壁纸层后铺满屏幕（HWND_TOP=0，在 WorkerW 子窗口里排最上）
        USER32.SetWindowPos(hwnd, 0, 0, 0, sw, sh, 0x0020 | 0x0040 | 0x0004)
        time.sleep(0.45)
        # Chrome 的 --app 窗口内部仍按“自定义边框”预留标题栏/边框（实测 左7 上30 右7 下7）。
        # 把外层窗口反向补偿一下，让 RenderWidget 视口恰好等于屏幕 (0,0,sw,sh)。
        render = USER32.FindWindowExW(hwnd, None, "Chrome_RenderWidgetHostHWND", None)
        if render:
            def _rect(hh):
                r = wt.RECT()
                USER32.GetWindowRect(hh, ctypes.byref(r))
                return r
            wr, rr = _rect(hwnd), _rect(render)
            il, it = rr.left - wr.left, rr.top - wr.top
            ir, ib = wr.right - rr.right, wr.bottom - rr.bottom
            log("Chrome 内部留白 L/T/R/B = %d/%d/%d/%d" % (il, it, ir, ib))
            if 0 <= il < 60 and 0 <= it < 80 and 0 <= ir < 60 and 0 <= ib < 60 and (il or it or ir or ib):
                USER32.SetWindowPos(hwnd, 0, -il, -it, sw + il + ir, sh + it + ib, 0x0004 | 0x0020 | 0x0010)
                time.sleep(0.35)
                rr2 = _rect(render)
                log("补偿后 RenderWidget 屏幕矩形: (%d,%d) %dx%d" % (rr2.left, rr2.top, rr2.right - rr2.left, rr2.bottom - rr2.top))
        log("Progman 子窗口 Z 序:", print_zorder(prog))

        def child_list(h):
            out = []
            ch = USER32.GetWindow(h, 5)
            while ch:
                out.append(get_class(ch))
                ch = USER32.GetWindow(ch, 2)
            return out
        log("WorkerW 子窗口:", child_list(target))
        return True

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.proc = None
        self.hwnd = None


# ---------------------------------------------------------------- UI（Qt）
def run_ui(host_cls, args):
    from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QObject
    from PyQt5.QtGui import QIcon, QFont
    from PyQt5.QtWidgets import (QApplication, QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel,
                                 QLineEdit, QPushButton, QSystemTrayIcon, QMenu, QAction)

    class Bridge(QObject):
        interact_done = pyqtSignal(bool, dict)
        feed_done = pyqtSignal(bool, dict)

    class AskDialog(QWidget):
        def __init__(self, host):
            super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            self.host = host
            self.busy = False
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setWindowTitle("跟她说句话")
            # 这台机器是 2560x1600 @200% 缩放；Qt 在该进程里把 DPR 当 1，所以自己按系统 DPI 放大 UI
            dpr = float(QApplication.primaryScreen().devicePixelRatio() or 1.0)
            try:
                ui = max(1.0, float(USER32.GetDpiForSystem()) / 96.0) / dpr
            except Exception:
                ui = 1.0

            def px(n):
                return int(round(n * ui))

            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            card = QFrame()
            card.setObjectName("card")
            outer.addWidget(card)
            v = QVBoxLayout(card)
            v.setContentsMargins(px(20), px(16), px(16), px(14))
            v.setSpacing(px(9))
            self.title = QLabel("想跟她说点什么？")
            self.title.setObjectName("title")
            row = QHBoxLayout()
            row.setSpacing(px(8))
            self.inp = QLineEdit()
            self.inp.setObjectName("inp")
            self.inp.setPlaceholderText("打字，回车发送 · Esc 收起")
            self.inp.setMaxLength(120)
            self.btn = QPushButton("发送")
            self.btn.setObjectName("send")
            self.btn.setCursor(Qt.PointingHandCursor)
            row.addWidget(self.inp, 1)
            row.addWidget(self.btn)
            v.addWidget(self.title)
            v.addLayout(row)
            chips = QHBoxLayout()
            chips.setSpacing(px(7))
            for text, kind in (("添一碗白饭", "feed"), ("今天好累", "say"), ("夸夸我", "say"), ("你在干嘛呀", "say")):
                b = QPushButton(text)
                b.setObjectName("chip")
                b.setCursor(Qt.PointingHandCursor)
                if kind == "feed":
                    b.clicked.connect(lambda _=False: self.do_feed())
                else:
                    b.clicked.connect(lambda _=False, t=text: self.send_text(t))
                chips.addWidget(b)
            chips.addStretch(1)
            v.addLayout(chips)
            self.reply = QLabel("")
            self.reply.setObjectName("reply")
            self.reply.setWordWrap(True)
            self.reply.hide()
            v.addWidget(self.reply)
            self.setStyleSheet(
                "#card { background: rgba(9,16,26,238); border: 1px solid rgba(251,191,36,150); border-radius: %dpx; }"
                "#title { color:#f8fafc; font: 800 %dpx 'Microsoft YaHei UI','Microsoft YaHei'; }"
                "#inp { background: rgba(15,23,42,235); border: 1px solid rgba(148,163,184,90); border-radius: %dpx;"
                " padding: %dpx %dpx; color:#f8fafc; font: 600 %dpx 'Microsoft YaHei UI','Microsoft YaHei'; }"
                "#inp:focus { border: 1px solid rgba(251,191,36,190); }"
                "#send { background:#fbbf24; color:#1a1204; border:0; border-radius:%dpx; padding: %dpx %dpx; font: 800 %dpx 'Microsoft YaHei UI'; }"
                "#send:disabled { background: rgba(251,191,36,90); }"
                "#chip { background: rgba(30,41,59,225); color:#dbe6f3; border: 1px solid rgba(148,163,184,80);"
                " border-radius: %dpx; padding: %dpx %dpx; font: 600 %dpx 'Microsoft YaHei UI'; }"
                "#chip:hover { border-color: rgba(251,191,36,170); }"
                "#reply { color:#fde68a; font: 700 %dpx 'Microsoft YaHei UI'; padding-top: %dpx; }"
                % (px(18), px(17), px(10), px(8), px(12), px(15), px(10), px(8), px(18), px(15),
                   px(99), px(5), px(12), px(13), px(15), px(2))
            )
            self.setFixedWidth(px(520))
            self.btn.clicked.connect(lambda: self.send_text(self.inp.text()))
            self.inp.returnPressed.connect(lambda: self.send_text(self.inp.text()))
            self.host.bridge.interact_done.connect(self.on_reply)
            self.host.bridge.feed_done.connect(self.on_feed)

        # ---- helpers
        def set_busy(self, busy):
            self.busy = bool(busy)
            self.inp.setEnabled(not busy)
            self.btn.setEnabled(not busy)

        def contains_screen(self, x, y):
            dpr = float(self.devicePixelRatioF() or 1.0)
            g = self.frameGeometry()
            return g.left() * dpr <= x <= (g.right() + 1) * dpr and g.top() * dpr <= y <= (g.bottom() + 1) * dpr

        def popup(self, anchor=None):
            self.set_busy(False)
            self.reply.hide()
            self.reply.setText("")
            self.inp.clear()
            self.adjustSize()
            sw, sh = USER32.GetSystemMetrics(0), USER32.GetSystemMetrics(1)
            dpr = float(QApplication.primaryScreen().devicePixelRatio() or 1.0)
            if anchor is None:
                anchor = self.host.world.pet_screen() or (sw / 2, sh / 2)
            w_phys, h_phys = self.width() * dpr, self.height() * dpr
            left = anchor[0] - w_phys / 2
            top = anchor[1] - h_phys - 16
            if top < 12:
                top = min(sh - h_phys - 12, anchor[1] + 420 * dpr)
            left = min(max(left, 12), max(12, sw - w_phys - 12))
            self.move(int(left / dpr), int(top / dpr))
            self.show()
            log("dialog shown=%s rect=%s anchor=%s" % (self.isVisible(), self.frameGeometry().getRect(), anchor))
            self.raise_()
            self.activateWindow()
            self.host.force_foreground(int(self.winId()))
            QTimer.singleShot(70, lambda: self.inp.setFocus(Qt.OtherFocusReason))

        def send_text(self, text):
            log("send_text", repr(text))
            text = (text or "").strip()
            if not text or self.busy:
                return
            self.set_busy(True)
            self.reply.setText("她正在想…")
            self.reply.show()
            self.adjustSize()
            self.host.world_interact(text)

        def do_feed(self):
            log("do_feed")
            if self.busy:
                return
            self.set_busy(True)
            self.reply.setText("给她舀一碗白饭…")
            self.reply.show()
            self.host.world_feed()

        def on_reply(self, ok, d):
            log("on_reply", ok, str(d)[:80])
            self.set_busy(False)
            if ok:
                self.reply.setText("她：" + str(d.get("reply", "")))
                QTimer.singleShot(1800, self.finish_close)
            else:
                self.reply.setText("没发出去：" + str(d.get("error", "")))

        def on_feed(self, ok, d):
            log("on_feed", ok, str(d)[:80])
            self.set_busy(False)
            self.reply.setText("白饭添好了 ✓" if ok else ("没添上：" + str(d.get("error", ""))))
            QTimer.singleShot(1100, self.finish_close)

        def finish_close(self):
            log("dialog finish_close busy=%s visible=%s" % (self.busy, self.isVisible()))
            if not self.busy:
                self.hide()

        def hideEvent(self, ev):
            log("dialog hideEvent")
            super().hideEvent(ev)

        def keyPressEvent(self, ev):
            if ev.key() == Qt.Key_Escape:
                self.hide()
            else:
                super().keyPressEvent(ev)

    class Host(QObject):
        def __init__(self, app):
            super().__init__()
            self.app = app
            self.world = World()
            self.bridge = Bridge()
            self.layers = desktop_layers()
            self.icons = IconHit(self.layers[3] if self.layers else None)
            self.wall = WallWindow()
            self.dialog = AskDialog(self)
            self.hook = None
            # 托盘
            icon_cands = [ROOT / "assets" / "desktop" / "icons" / "dafeiyu_icon.png",
                          ROOT.parent / "数字生命_EP01" / "assets" / "desktop" / "icons" / "dafeiyu_icon.png"]
            icon = next((p for p in icon_cands if p.exists()), icon_cands[-1])
            self.tray = QSystemTrayIcon(QIcon(str(icon)) if icon.exists() else QIcon(), self)
            self.tray.setToolTip("海面小屋 · 壁纸宿主")
            menu = QMenu()
            a1 = QAction("和她说句话", menu)
            a1.triggered.connect(lambda: self.open_dialog())
            a2 = QAction("添一碗白饭", menu)
            a2.triggered.connect(self.world_feed)
            a3 = QAction("打开观察窗", menu)
            a3.triggered.connect(lambda: webbrowser.open(BASE + "/world"))
            a4 = QAction("退出壁纸", menu)
            a4.triggered.connect(self.quit)
            menu.addAction(a1)
            menu.addAction(a2)
            menu.addAction(a3)
            menu.addSeparator()
            menu.addAction(a4)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.show()

        def _tray_activated(self, reason):
            if reason == QSystemTrayIcon.DoubleClick:
                self.open_dialog()

        def start(self, adopt=True):
            self.world.start()
            self.hook = MouseHook(self.handle_click)
            self.hook.install()
            log("鼠标钩子已安装")
            self.wall.start(adopt=adopt)
            PIDFILE.write_text(json.dumps({
                "host_pid": os.getpid(), "chrome_pid": self.wall.proc.pid if self.wall.proc else None,
                "hwnd": self.wall.hwnd, "port": PORT, "debug_port": DEBUG_PORT,
            }), encoding="utf-8")
            log("ready")
            if getattr(args, "demo_dialog", False):
                QTimer.singleShot(1200, self.open_dialog)
            if getattr(args, "demo_say", ""):
                QTimer.singleShot(1500, lambda: self.dialog.send_text(args.demo_say))

        def force_foreground(self, hwnd):
            try:
                fg = USER32.GetForegroundWindow()
                t_fg = USER32.GetWindowThreadProcessId(fg, None)
                t_me = K32.GetCurrentThreadId()
                USER32.AttachThreadInput(t_me, t_fg, True)
                USER32.ShowWindow(hwnd, 5)
                USER32.SetForegroundWindow(hwnd)
                USER32.BringWindowToTop(hwnd)
                USER32.AttachThreadInput(t_me, t_fg, False)
            except Exception:
                pass

        def open_dialog(self, x=None, y=None):
            log("open_dialog", x, y)
            anchor = None if x is None else (x, y)
            # 用她此刻的屏幕坐标定位（比点击坐标更稳：点可能落在她身体边缘）
            self.dialog.popup(anchor or self.world.pet_screen())

        def world_interact(self, text):
            def work():
                try:
                    d = http_json("/api/interact", {"text": text}, timeout=70)
                    ok = bool(d.get("ok", True))
                except Exception as e:
                    ok, d = False, {"error": str(e)}
                self.bridge.interact_done.emit(ok, d)

            threading.Thread(target=work, daemon=True).start()

        def world_feed(self):
            def work():
                try:
                    d = http_json("/api/feed", {"refill": True}, timeout=8)
                    ok = bool(d.get("ok", True))
                except Exception as e:
                    ok, d = False, {"error": str(e)}
                self.bridge.feed_done.emit(ok, d)

            threading.Thread(target=work, daemon=True).start()

        def is_desktop(self, h):
            if self.layers is None:
                self.layers = desktop_layers()
            prog, defview, worker, lv = self.layers
            if not prog:
                return False
            if h == lv or h == defview:
                return True
            return USER32.GetAncestor(h, 2) == prog

        def handle_click(self, x, y):
            dlg = self.dialog
            if dlg.isVisible():
                if dlg.contains_screen(x, y):
                    return False  # 对话框内部：正常交给 Qt 处理
                QTimer.singleShot(0, dlg.hide)
                return False  # 点外面：收起对话框，这次点击照常给桌面/软件
            h = USER32.WindowFromPoint(wt.POINT(int(x), int(y)))
            if not h:
                return False
            if not self.is_desktop(h):
                return False
            if self.icons.hit(x, y):
                return False  # 桌面图标 → 放行
            if self.world.hit(x, y):
                QTimer.singleShot(0, lambda: self.open_dialog(x, y))
                return True  # 吞掉点击（不碰图标/窗口）
            return False

        def quit(self):
            try:
                if self.hook:
                    self.hook.uninstall()
            except Exception:
                pass
            try:
                self.wall.stop()
            except Exception:
                pass
            try:
                if PIDFILE.exists():
                    PIDFILE.unlink()
            except Exception:
                pass
            self.tray.hide()
            self.app.quit()

    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    host = Host(app)
    try:
        host.start(adopt=not args.no_adopt)
    except Exception as e:
        log("启动失败:", repr(e))
        host.quit()
        return 2
    log("壁纸宿主运行中：点她说话 · 右键托盘可退出")
    return app.exec_()


def stop_previous():
    if not PIDFILE.exists():
        return False
    try:
        d = json.loads(PIDFILE.read_text(encoding="utf-8"))
    except Exception:
        return False
    cpid = d.get("chrome_pid")
    if cpid:
        subprocess.run(["taskkill", "/PID", str(cpid), "/F"], capture_output=True)
    hpid = d.get("host_pid")
    if hpid and hpid != os.getpid():
        subprocess.run(["taskkill", "/PID", str(hpid), "/F"], capture_output=True)
    try:
        PIDFILE.unlink()
    except Exception:
        pass
    return True


def main():
    ap = argparse.ArgumentParser(description="海面小屋 · 桌面壁纸宿主（壁纸层 + 点击映射）")
    ap.add_argument("--stop", action="store_true", help="停掉上次启动的壁纸宿主")
    ap.add_argument("--no-adopt", action="store_true", help="调试：只开窗口，不挂进桌面壁纸层")
    ap.add_argument("--demo-dialog", action="store_true", help="调试：启动 1.2 秒后自动弹出对话窗")
    ap.add_argument("--demo-say", default="", help="调试：启动 1.5 秒后自动发送这句话（验证对话链路）")
    args = ap.parse_args()
    if args.stop:
        ok = stop_previous()
        print("已停止上一次的壁纸宿主" if ok else "没有找到运行中的壁纸宿主（.wall_host.json 不存在）")
        return 0
    if not ensure_server():
        print("world_server 启动失败，先手动运行: python world_server.py")
        return 1
    return run_ui(None, args)


if __name__ == "__main__":
    sys.exit(main())
