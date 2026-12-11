"Close every Document Viewer, then save the voucher and report dialogs."
import io
import sys
import time

sys.path.insert(0, "scripts")
import keys
import erp_entry as E
from PIL import ImageGrab

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

for attempt in range(6):
    viewer = E.find("Document Viewer")
    if viewer is None:
        break
    E.activate(viewer, maximize=True)
    E.click(535, 992, 2.0)
    print("closed viewer", viewer.handle)
    E.handle_dialogs("关闭查看器")
    time.sleep(1.0)

form = None
for _ in range(30):
    form = E.find("VAT Purchase Edit Form")
    if form is not None:
        break
    time.sleep(0.5)
if form is None:
    raise RuntimeError("form missing")
E.activate(form, maximize=True)
time.sleep(1.0)
ImageGrab.grab(all_screens=True).save("docs/phase2b/shot-pre-save.png")
print("form ready", form.handle)
