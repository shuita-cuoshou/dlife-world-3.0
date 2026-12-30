# -*- coding: utf-8 -*-
"""抓取壁纸世界 7 个机位的 1920x1080 干净截图（供宣传片 v2 使用）"""
import os, time
from playwright.sync_api import sync_playwright

OUT = r"C:\Users\a\WorkBuddy\2026-12-17-13-27-08\账号运营全链路\数字生命_宣传片_v2\assets\world"
os.makedirs(OUT, exist_ok=True)
CAMS = [(1, "follow"), (2, "wide"), (3, "desk"), (4, "window"), (5, "bowl"), (6, "sofa"), (7, "shelf")]

with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--force-device-scale-factor=1"])
    pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
    pg.goto("http://127.0.0.1:8770/wallpaper?host=1", wait_until="load")
    pg.wait_for_timeout(2500)
    for k, name in CAMS:
        pg.keyboard.press(str(k))
        pg.wait_for_timeout(1700)
        fp = os.path.join(OUT, f"cam_{k}_{name}.jpg")
        pg.screenshot(path=fp, type="jpeg", quality=92)
        print("shot", name, os.path.getsize(fp), flush=True)
    # 也存一张不隐藏角标的宽景做备用
    b.close()
