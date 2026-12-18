"""Проверка песочницы Chromium внутри контейнера (см. README, раздел «Песочница»)."""
import os
import re
import time
from playwright.sync_api import sync_playwright
from app.config import load_settings
from app.core.browser import launch_browser

def procs():
    out = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            args = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode()
            status = open(f"/proc/{pid}/status").read()
            userns = os.readlink(f"/proc/{pid}/ns/user")
            pidns = os.readlink(f"/proc/{pid}/ns/pid")
        except OSError:
            continue
        if "chrom" in args and "playwright/driver" not in args:
            seccomp = re.search(r"Seccomp:\s*(\d+)", status).group(1)
            ptype = (re.search(r"--type=(\S+)", args) or [None, "browser"])[1]
            out.append((pid, ptype, "--no-sandbox" in args, seccomp, userns, pidns))
    return out

s = load_settings()
print("chromium_sandbox setting:", s.chromium_sandbox, "channel:", s.browser_channel)
print("self userns:", os.readlink("/proc/self/ns/user"), "uid:", os.getuid())
with sync_playwright() as p:
    b = launch_browser(p, s)
    print("launched", b.version)
    page = b.new_page()
    page.set_content("<h1>hi</h1>")
    print("rendered:", page.inner_text("h1"))
    for pid, ptype, nosb, sc, uns, pns in procs():
        print(f"PROC pid={pid} type={ptype} no-sandbox-flag={nosb} Seccomp={sc} {uns} {pns}")
    try:
        page.goto("chrome://sandbox")
        time.sleep(1)
        print("chrome://sandbox:\n" + page.inner_text("body")[:1200])
    except Exception as e:
        print("chrome://sandbox unavailable:", str(e).splitlines()[0])
    b.close()
