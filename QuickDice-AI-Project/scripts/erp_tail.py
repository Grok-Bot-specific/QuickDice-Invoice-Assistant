"Dismiss dialogs, go Back, attach the PDF, save the document, then save the voucher."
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

for _ in range(3):
    E.handle_dialogs("上传成功")

inv = E.find("Inventory List to Upload")
if inv is not None:
    E.activate(inv, maximize=True)
    E.click(47, 986, 2.0)
    E.log("第17步 Back 返回表单")
    E.handle_dialogs("返回")

form = None
for _ in range(40):
    form = E.find("VAT Purchase Edit Form")
    if form is not None:
        break
    time.sleep(0.5)
if form is None:
    raise RuntimeError("form missing after back")
E.activate(form, maximize=True)
time.sleep(1.0)

code = entry["lines"][0]["code"]
texts = []
for child in form.descendants():
    try:
        texts.append(child.window_text())
    except Exception:
        continue
E.log("第17步 表单内编码 %s %s" % (code, "已读到" if code in " ".join(texts) else "未读到"))
ImageGrab.grab(all_screens=True).save("docs/phase2b/shot-back-form.png")

E.click(1163, 986, 1.4)
E.click(1100, 890, 2.5)
E.log("第18步 Attach → Attachments")
time.sleep(1.5)

pdf = entry["source_pdf"]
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
    raise RuntimeError("PDF file dialog missing")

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
time.sleep(3.0)

viewer = E.wait_for("Document Viewer", 25)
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

form = None
for _ in range(50):
    form = E.find("VAT Purchase Edit Form")
    if form is not None:
        break
    time.sleep(0.5)
if form is None:
    raise RuntimeError("form missing before save")
E.activate(form, maximize=True)
time.sleep(1.0)
ImageGrab.grab(all_screens=True).save("docs/phase2b/shot-before-save.png")
E.log("第22步 准备保存，等待确认")
