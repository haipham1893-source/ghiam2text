# -*- coding: utf-8 -*-
"""
Vỏ chạy GhiAm2Text.exe. Vỏ chứa sẵn mọi thư viện (Whisper, giao diện, robot...),
còn mã phần mềm nằm ở APP\\app\\*.py để nút "Cập nhật phiên bản" chỉ cần thay mấy file .py nhỏ.
Bản cập nhật lỗi không mở được thì tự quay về bản trước (APP\\app\\_truoc_cap_nhat).
"""
import os
import runpy
import shutil
import subprocess
import sys
import traceback

LAUNCHER_VERSION = 1


def _keep_imports():
    """Không bao giờ chạy: chỉ để PyInstaller gom đủ thư viện vào vỏ."""
    import faster_whisper, ctranslate2, av, numpy, openpyxl, customtkinter, pystray, PIL  # noqa
    import keyring, playwright.sync_api, tkinter, tkinter.ttk, tkinter.filedialog, tkinter.messagebox  # noqa
    import winsound, wave, zipfile, hashlib, difflib, uuid, ctypes, json, urllib.request, urllib.error  # noqa
    import argparse, base64, collections, datetime, importlib, io, queue, socket, tempfile, threading, csv, webbrowser, re  # noqa
    import openpyxl.styles, openpyxl.utils, logging, email, http.client, ssl, unicodedata, math, random  # noqa


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def main():
    d = app_dir()
    code = os.path.join(d, "app")
    bundled = os.path.join(getattr(sys, "_MEIPASS", d), "app_goc")
    if not os.path.exists(os.path.join(code, "ghiam2text.py")) and os.path.isdir(bundled):
        os.makedirs(code, exist_ok=True)
        for n in os.listdir(bundled):
            shutil.copy2(os.path.join(bundled, n), os.path.join(code, n))
    os.environ["GHIAM_LAUNCHER"] = str(LAUNCHER_VERSION)
    sys.path.insert(0, code)
    try:
        runpy.run_path(os.path.join(code, "ghiam2text.py"), run_name="__main__")
    except SystemExit:
        raise
    except Exception:
        err = traceback.format_exc()
        try:
            with open(os.path.join(d, "loi_khoi_dong.txt"), "w", encoding="utf-8") as f:
                f.write(err)
        except Exception:
            pass
        bak = os.path.join(code, "_truoc_cap_nhat")
        if os.path.isdir(bak) and os.listdir(bak) and not os.environ.get("GHIAM_ROLLED"):
            for n in os.listdir(bak):
                shutil.copy2(os.path.join(bak, n), os.path.join(code, n))
            shutil.rmtree(bak, ignore_errors=True)
            env = dict(os.environ, GHIAM_ROLLED="1")
            subprocess.Popen([sys.executable] + sys.argv[1:], env=env)
            return
        try:
            import tkinter.messagebox as mb
            mb.showerror("GhiAm2Text", "Phần mềm lỗi khi mở:\n\n" + err[-800:])
        except Exception:
            pass


if __name__ == "__main__":
    main()
