"""Run the current company's authorized real batch using the GUI service."""
from pathlib import Path
import argparse, json, sqlite3, sys, os
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from quickdice.storage import Store
from quickdice.batch_manifest import scan
from quickdice.fast_batch import execute,choose_model
from quickdice.ocr.pipeline import atomic_json

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--authorized-real-batch',action='store_true');args=parser.parse_args()
    if not args.authorized_real_batch:raise SystemExit('未授权，不调用云端')
    with sqlite3.connect((ROOT/'data/ui-state.sqlite3').resolve().as_uri()+'?mode=ro',uri=True) as db:
        company=int(json.loads(db.execute("SELECT value FROM ui_preferences WHERE company='' AND key='last_company'").fetchone()[0]))
    print('Loading company configuration',flush=True)
    store=Store(ROOT/'data/quickdice.sqlite3');config=store.config(company)
    print('Scanning configured PDFs',flush=True)
    manifest=scan(config.invoice_root);selected=choose_model(ROOT/'data',company)
    print('Validating model and inventory',flush=True)
    docs=ROOT/'docs/phase2ba4';docs.mkdir(exist_ok=True,parents=True)
    # Conservative cleanup: retained files have not been proven unreferenced.
    inventory=[]
    for folder in ('Sample-Invoices','outputs','docs/phase2ba4'):
        count=total=0
        for directory,dirs,names in os.walk(ROOT/folder,followlinks=False):
            dirs[:]=[d for d in dirs if not (Path(directory)/d).is_symlink() and not (Path(directory)/d).is_junction()]
            for name in names:
                path=Path(directory)/name
                if path.is_symlink():continue
                try:total+=path.stat().st_size;count+=1
                except OSError:pass
        inventory.append(dict(path=str(ROOT/folder),files=count,bytes=total))
        print(json.dumps(inventory[-1]),flush=True)
    atomic_json(docs/'CLEANUP-MANIFEST.json',dict(inventory=inventory,unmeasured=['.work-tmp: 历史目录未确认归属，本次不递归盘点或删除'],delete=[],released_bytes=0,reason='没有确认无引用的产物；保留历史证据。此阶段页面图片在内存处理。'))
    print(json.dumps(dict(event='start',pdfs=manifest['pdf_count'],pages=manifest['page_count'],model=selected['model']),ensure_ascii=False),flush=True)
    result=execute(store=store,company=company,config=config,manifest=manifest,selected=selected,authorized=True,
        actor='用户 Phase 2B-A4 授权全目录 AI 提取及定向复查',progress=lambda a,b:print(json.dumps(dict(processed=a,total=b)),flush=True))
    atomic_json(docs/'RESULT-INDEX.json',result)
    lines=['# Phase 2B-A4 真实七字段导出','',f"实际扫描 {result['pdf_count']} 张 PDF、{result['page_count']} 页；模型 {result['model']}。生成 Excel 不代表财务审核完成，未操作 ERP。",'', '| PDF | 状态 | 行数 | Code / Unit 来源 | 输出 / 原因 |','| --- | --- | ---: | --- | --- |']
    for r in result['files']:
        e=r.get('excel',{});details=e.get('details',[])
        lines.append(f"| {Path(r['source']).name} | {r['status']} | {e.get('rows','—')} | {'; '.join(str(d['row'])+': '+str(d['code'])+' / '+str(d['unit'])+' ('+d['unit_source']+')' for d in details)} | {e.get('output',r.get('error',''))} |")
    lines+=['','## 七字段逐行记录','', '| PDF / SlNo | Code | Description | D | Unit Price | Unit / 来源 | Quantity |','| --- | --- | --- | ---: | --- | --- | --- |']
    for r in result['files']:
        for d in r.get('excel',{}).get('details',[]):
            lines.append(f"| {Path(r['source']).name} / {d['row']} | {d['code'] or ''} | {d['description'].replace('|','/')} | 1 | {d['unit_price']} | {d['unit'] or ''} / {d['unit_source']} | {d['quantity']} |")
    lines+=['','全部成功文件已实际重新打开验证 17 列、表头、十个空列、D=1、数字精度及行数。未复制模板样例。费用未知；调用用量及原始证据见索引 journal。尚未进行 ERP 导入测试。', '', '清理：0 文件、释放 0 字节；没有删除原件、数据库、历史识别或业务文件。']
    (docs/'REAL-EXCEL-RESULTS.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(json.dumps(dict(generated=sum('excel' in r for r in result['files']),total=len(result['files']),index=str(docs/'RESULT-INDEX.json')),ensure_ascii=False),flush=True)

if __name__=='__main__':main()
