"""Đóng gói bản cập nhật (chỉ mã .py) cho nút "Kiểm tra cập nhật".

python tools/phat_hanh.py [thư_mục_ra]
-> ghiam2text_<version>.zip + in sha256 và giá trị JSON cần ghi vào Config key "release"
   (sau khi tải zip lên Drive thư mục GhiAm2Text_Jobs và có drive_id).
"""
import hashlib
import json
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tu_dong import APP_FILES  # noqa: E402

ver = re.search(r'^APP_VERSION = "([^"]+)"', open(os.path.join(ROOT, "ghiam2text.py"), encoding="utf-8").read(),
                re.M).group(1)
out_dir = sys.argv[1] if len(sys.argv) > 1 else ROOT
path = os.path.join(out_dir, f"ghiam2text_{ver}.zip")
with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
    for n in APP_FILES:
        src = os.path.join(ROOT, n)
        compile(open(src, encoding="utf-8").read(), n, "exec")
        z.write(src, n)
sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
print(path)
print(json.dumps({"version": ver, "min_launcher": 1, "drive_id": "<drive_id>", "sha256": sha,
                  "notes": ""}, ensure_ascii=False))
