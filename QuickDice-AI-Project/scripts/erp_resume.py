"Continue a GAMMA-style entry from the open Inventory List window."
import json
import sys
import time

sys.path.insert(0, "scripts")
import erp_entry as E

number = sys.argv[1]
data = json.loads(E.DATA.read_text(encoding="utf-8"))
entry = data[number]

inv = E.wait_for("Inventory List to Upload", 20)
if inv is None:
    raise RuntimeError("inventory window missing")
E.activate(inv, maximize=True)

group = entry["lines"][0]["stock_group"]
E.set_group(inv, group)
E.log(f"第14步 Stock Group = {group}")

rows = []
for index, line in enumerate(entry["lines"], 1):
    rows.append("\t".join([str(index), line["code"], line["description"],
                           str(line["uom"]), str(line["unit_price"]),
                           "", "", "", "", "", "", "", "", "", "", "",
                           str(float(line["quantity"]))]))
E.paste("\r\n".join(rows))
E.activate(inv, maximize=True)
E.click(184, 986, 2.0)
E.log(f"第15步 Paste from Excel，{len(entry['lines'])} 行")
E.handle_dialogs("粘贴")

if not E.open_menu((390, 986), "", 4, 4, 3.0):
    raise RuntimeError("Upload Items 菜单未弹出")
E.log("第16步 Upload Items → Upload Items to VAT Purchase Voucher")
if not E.handle_dialogs("上传凭证"):
    E.log("第16步 未见上传成功弹窗")
    raise RuntimeError("上传未确认成功")

E.activate(inv, maximize=True)
E.click(47, 986, 2.0)
E.log("第17步 Back 返回表单")
E.handle_dialogs("返回")

form = E.wait_for("VAT Purchase Edit Form", 25)
if form is None:
    raise RuntimeError("form missing after inventory")
E.activate(form, maximize=True)

code = entry["lines"][0]["code"]
texts = []
for child in form.descendants():
    try:
        texts.append(child.window_text())
    except Exception:
        continue
if code not in " ".join(texts):
    E.log(f"第17步 警告：表单内未读到商品编码 {code}")

E.click(1163, 986, 1.2)
E.click(1100, 890, 2.0)
E.log("第18步 Attach → Attachments")
time.sleep(1.2)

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
    raise RuntimeError("PDF 文件对话框未出现")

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
import keys
keys.chord("ctrl", "v", pause=0.2)
time.sleep(1.2)
written = edit.window_text()
if not written.strip():
    raise RuntimeError("文件名框为空，附件未定位")
E.log(f"第19步 文件名(N) = ...{written[-42:]}")
button.click_input()
time.sleep(2.5)

viewer = E.wait_for("Document Viewer", 25)
if viewer is None:
    raise RuntimeError("Document Viewer 未打开")
E.activate(viewer, maximize=True)
E.click(235, 992, 2.0)
E.log("第20步 Document Viewer → Save Document")
if not E.handle_dialogs("附件"):
    for _ in range(20):
        time.sleep(0.5)
        if E.handle_dialogs("附件"):
            break

viewer = E.find("Document Viewer")
if viewer is not None:
    E.activate(viewer, maximize=True)
    E.click(535, 992, 2.0)
    E.log("第21步 Close 关闭 Document Viewer")
E.handle_dialogs("附件窗口")

form = None
for _ in range(40):
    form = E.find("VAT Purchase Edit Form")
    if form is not None:
        break
    time.sleep(0.5)
if form is None:
    raise RuntimeError("form missing before save")
E.activate(form, maximize=True)
E.click(116, 986, 2.5)
E.log("第22步 点击 Save 保存凭证")
E.handle_dialogs("保存")
time.sleep(2.0)
