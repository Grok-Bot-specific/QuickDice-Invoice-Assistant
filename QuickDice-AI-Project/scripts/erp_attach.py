"Attach the PDF end-to-end: menu, file dialog, save document, close viewer."
import io
import json
import sys
import time

sys.path.insert(0, "scripts")
import keys
import erp_entry as E
from pywinauto import Desktop
from PIL import ImageGrab

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

number = sys.argv[1]
data = json.loads(E.DATA.read_text(encoding="utf-8"))
entry = data[number]
pdf = entry["source_pdf"]

form = E.find("VAT Purchase Edit Form")
E.activate(form, maximize=True)
keys.chord("esc")
time.sleep(0.6)

before = {w.handle for w in Desktop(backend="win32").windows()}
E.click(1160, 990, 1.8)
popup = None
best = 0
for w in Desktop(backend="win32").windows():
    try:
        if w.handle in before or not w.is_visible():
            continue
        cls = w.class_name()
        r = w.rectangle()
    except Exception:
        continue
    if "WindowsForms10.Window" in cls and 40 < r.height() < 400:
        area = r.width() * r.height()
        if area > best:
            popup, best = w, area
if popup is None:
    raise RuntimeError("attach menu missing")
r = popup.rectangle()
print("attach menu", r)
E.click(r.left + 150, int(r.top + r.height() * 0.25), 3.0)
E.log("第18步 Attach → Attachments")

dialog = None
for _ in range(40):
    for w in E.windows():
        try:
            if w.class_name() != "#32770":
                continue
        except Exception:
            continue
        for child in w.descendants():
            try:
                if child.class_name() == "Edit" and child.control_id() == 1148:
                    dialog = w
                    break
            except Exception:
                continue
        if dialog is not None:
            break
    if dialog is not None:
        break
    time.sleep(0.5)

if dialog is None:
    print("no file dialog; windows:", [w.window_text() for w in E.windows() if "Document" in (w.window_text() or "")])
    ImageGrab.grab(all_screens=True).save("docs/phase2b/shot-attach-fail.png")
    raise SystemExit(2)

edit = button = None
for child in dialog.descendants():
    try:
        if child.class_name() == "Edit" and child.control_id() == 1148:
            edit = child
        if child.class_name() == "Button" and child.control_id() == 1:
            button = child
    except Exception:
        continue
edit.set_focus()
time.sleep(0.4)
E.paste(pdf)
keys.chord("ctrl", "v", pause=0.2)
time.sleep(1.2)
written = edit.window_text()
if not written.strip():
    raise RuntimeError("filename box empty")
E.log("第19步 文件名(N) = ..." + written[-42:])
button.click_input()
time.sleep(3.5)

viewer = E.wait_for("Document Viewer", 30)
if viewer is None:
    raise RuntimeError("Document Viewer missing")
E.activate(viewer, maximize=True)
E.click(235, 992, 2.5)
E.log("第20步 Document Viewer → Save Document")
for _ in range(30):
    time.sleep(0.6)
    if E.handle_dialogs("附件"):
        break

viewer = E.find("Document Viewer")
if viewer is not None:
    E.activate(viewer, maximize=True)
    E.click(535, 992, 2.5)
    E.log("第21步 Close 关闭 Document Viewer")
E.handle_dialogs("附件窗口")
ImageGrab.grab(all_screens=True).save("docs/phase2b/shot-after-attach.png")
form = E.find("VAT Purchase Edit Form")
print("form back:", form.handle if form else None)
