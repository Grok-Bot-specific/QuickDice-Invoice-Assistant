"Refresh the register with F5 and Show Records, then screenshot."
import io
import sys
import time

sys.path.insert(0, "scripts")
import keys
import erp_entry as E
from PIL import ImageGrab

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

reg = None
for attempt in range(5):
    for w in E.windows():
        try:
            title = w.window_text()
        except Exception:
            continue
        if "QuickDice" in title and "VAT Purchase Register" in title:
            reg = w
    if reg is not None:
        break
    time.sleep(1.0)
print("reg", reg.handle if reg else None)
E.activate(reg, maximize=True)
keys.tap("f5")
time.sleep(2.0)
E.handle_dialogs("刷新")
E.click(600, 252, 4.0)
E.handle_dialogs("检索")
ImageGrab.grab(all_screens=True).save("docs/phase2b/shot-reg-refresh.png")
print("done")
