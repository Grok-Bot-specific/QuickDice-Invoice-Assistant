"Press Esc then click Update to save the voucher."
import io
import sys
import time

sys.path.insert(0, "scripts")
import keys
import erp_entry as E
from PIL import ImageGrab

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

form = E.find("VAT Purchase Edit Form")
E.activate(form, maximize=True)
keys.chord("esc")
time.sleep(0.6)
E.click(105, 990, 2.5)
E.log("第22步 点击 Update 保存凭证")
for _ in range(6):
    time.sleep(0.6)
    E.handle_dialogs("保存")
ImageGrab.grab(all_screens=True).save("docs/phase2b/shot-saved.png")
print("done")
