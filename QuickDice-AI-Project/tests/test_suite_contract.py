"""跨项目契约测试（P0）：检票、发布依赖录票 scripts/erp_entry.py 的函数，改名 / 删除 / 改参数会让它们在真机上出错。

只分析源代码（AST），不导入 erp_entry、不碰 ERP。检票、发布不在同一上级文件夹时自动跳过。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
ERP_ENTRY = PROJECT / "scripts" / "erp_entry.py"
APPS = {
    "检票": PROJECT.parent / "QuickDice-AI-inspect" / "src" / "quickdice_inspect",
    "发布": PROJECT.parent / "QuickDice-AI is released" / "src" / "quickdice_release",
}
# 变量名 / 属性名是这些时，代表 erp_entry 模块
MODULE_NAMES = {"erp", "erp_mod", "erp_entry_mod"}
MODULE_ATTRS = {"_erp", "erp"}
# 不是录票提供的：发布程序自己装的标记；register_audit.py 里有个普通字典也叫 erp，会用到 .get
OWN_MARKS = {"_release_robust_find", "get"}
# 这些用 getattr 取，缺了不会报错、只会悄悄少一道保护，所以必须点名检查
SAFETY = {
    "discard_form", "dismiss_exception_dialogs", "dismiss_close_app_confirm", "drain_dialogs", "FORM_RELOAD",
    "erp_pids", "read_voucher_no", "read_near", "read_date", "set_date", "set_field", "select_form_tab", "save_voucher",
    "_other_details_active",
}


def _is_module(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id in MODULE_NAMES) or (
        isinstance(node, ast.Attribute) and node.attr in MODULE_ATTRS and isinstance(node.value, ast.Name) and node.value.id == "self")


def _usage(folder: Path):
    """(位置, 名称, 调用节点或 None, 是否可缺省)。"""
    for path in sorted(folder.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        called = {id(n.func): n for n in ast.walk(tree) if isinstance(n, ast.Call)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load) and _is_module(n.value):
                yield f"{path.name}:{n.lineno}", n.attr, called.get(id(n)), False
            elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("getattr", "hasattr")
                  and len(n.args) >= 2 and _is_module(n.args[0]) and isinstance(n.args[1], ast.Constant)):
                yield f"{path.name}:{n.lineno}", n.args[1].value, None, True


@pytest.fixture(scope="module")
def provided():
    """erp_entry 顶层能取到的名字；函数附带参数定义。"""
    names: dict[str, ast.arguments | None] = {}

    def collect(body):
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                names[n.name] = n.args if isinstance(n, ast.FunctionDef) else None
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                names.update({(a.asname or a.name).split(".")[0]: None for a in n.names})
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                    names.update({x.id: None for x in ast.walk(t) if isinstance(x, ast.Name)})
            elif isinstance(n, (ast.If, ast.Try)):
                collect(n.body + n.orelse + [y for h in getattr(n, "handlers", []) for y in h.body])
    collect(ast.parse(ERP_ENTRY.read_text(encoding="utf-8-sig")).body)
    return names


@pytest.fixture(params=sorted(APPS))
def app(request):
    folder = APPS[request.param]
    if not folder.is_dir():
        pytest.skip(f"没有{request.param}项目")
    uses = [u for u in _usage(folder) if u[1] not in OWN_MARKS]
    assert len(uses) > 30, "几乎没扫到调用，多半是变量改名了，请更新 MODULE_NAMES"
    return uses


def test_every_used_function_exists(app, provided):
    missing = sorted({f"{name}（{where}）" for where, name, _call, optional in app if not optional and name not in provided})
    assert not missing, "录票 erp_entry 里找不到：" + "、".join(missing)


def test_safety_functions_exist(provided):
    assert not SAFETY - provided.keys()


def test_call_arguments_still_fit(app, provided):
    bad = []
    for where, name, call, _optional in app:
        spec = provided.get(name)
        if call is None or spec is None or any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
            continue
        pos = [a.arg for a in spec.posonlyargs + spec.args]
        kwonly = {a.arg for a in spec.kwonlyargs}
        given = set(pos[:len(call.args)]) | {k.arg for k in call.keywords}
        required = set(pos[:len(pos) - len(spec.defaults)]) | {a.arg for a, d in zip(spec.kwonlyargs, spec.kw_defaults) if d is None}
        if len(call.args) > len(pos) and not spec.vararg:
            bad.append(f"{where} {name} 参数太多")
        elif not spec.kwarg and {k.arg for k in call.keywords} - set(pos) - kwonly:
            bad.append(f"{where} {name} 没有参数 {sorted({k.arg for k in call.keywords} - set(pos) - kwonly)}")
        elif required - given:
            bad.append(f"{where} {name} 少传 {sorted(required - given)}")
    assert not bad, "\n".join(bad)


def test_tab_name_is_the_only_one_erp_entry_accepts(app):
    """select_form_tab 只认 "Other Details"，传别的不报错也不切页（检票 2026-12-02 因此把到期日期读成凭证日期）。"""
    wrong = [where for where, name, call, _o in app if name == "select_form_tab" and call is not None and len(call.args) > 1
             and not (isinstance(call.args[1], ast.Constant) and str(call.args[1].value).strip().lower() == "other details")]
    assert not wrong, f"传了 erp_entry 不认的页签名：{wrong}"
