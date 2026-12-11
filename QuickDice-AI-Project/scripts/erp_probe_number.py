"Open a new bill and report the auto voucher number."
import io
import sys
import time

sys.path.insert(0, "scripts")
import keys
import erp_entry as E

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

reg = None
for w in E.windows():
    try:
        if "QuickDice ERP Soluti" in w.window_text():
            reg = w
    except Exception:
        continue
E.activate(reg, maximize=True)
E.click(950, 957, 3.0)
E.handle_dialogs("新建")
form = E.wait_for("VAT Purchase Edit Form", 60)
if form is None:
    raise SystemExit("no form")
E.activate(form, maximize=True)
time.sleep(2.0)
print("voucher no:", repr(E.read_near(form, 150, 114)))
print("invoice no:", repr(E.read_near(form, 150, 174)))
