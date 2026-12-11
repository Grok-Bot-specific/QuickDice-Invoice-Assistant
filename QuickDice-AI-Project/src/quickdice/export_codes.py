"""Production reservations, separate from DRY_RUN. Never recycle history."""
import json
from hashlib import sha256
from .sequence_rules import parts,now

SCHEMA='''
CREATE TABLE IF NOT EXISTS export_code_reservations(
 company_id INTEGER NOT NULL,document TEXT NOT NULL,revision TEXT NOT NULL,row_number INTEGER NOT NULL,
 group_name TEXT NOT NULL,rule_version INTEGER NOT NULL,code TEXT NOT NULL,created TEXT NOT NULL,
 PRIMARY KEY(company_id,document,revision,row_number),UNIQUE(company_id,code));
CREATE TABLE IF NOT EXISTS export_sequence_offsets(
 company_id INTEGER NOT NULL,group_name TEXT NOT NULL,rule_version INTEGER NOT NULL,next_offset INTEGER NOT NULL,
 PRIMARY KEY(company_id,group_name,rule_version));
CREATE TABLE IF NOT EXISTS export_printed_codes(company_id INTEGER NOT NULL,code TEXT NOT NULL,document TEXT NOT NULL,
 PRIMARY KEY(company_id,code,document));
'''

def reserve(store,company,document,candidate,details,group=None):
    revision=sha256(json.dumps(candidate,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    assigned={}
    with store.connection() as con:
        con.executescript(SCHEMA);con.execute('BEGIN IMMEDIATE')
        if not con.execute('SELECT 1 FROM companies WHERE id=?',(company,)).fetchone():raise ValueError('公司不存在')
        old=con.execute('SELECT * FROM export_code_reservations WHERE company_id=? AND document=?',(company,document)).fetchall()
        if any(r['revision']!=revision for r in old):raise ValueError('此原件已有不同版本的正式编码预约；历史保留，需处理版本变更')
        for item in details:
            if item['code_source']=='printed':
                if con.execute('SELECT 1 FROM export_code_reservations WHERE company_id=? AND code=?',(company,item['code'])).fetchone():raise ValueError('票面 Code 与历史生成编码冲突')
                con.execute('INSERT OR IGNORE INTO export_printed_codes VALUES (?,?,?)',(company,item['code'],document))
        rule=con.execute('SELECT s.*,h.version FROM stock_rules s JOIN stock_rule_heads h ON h.company_id=s.company_id AND h.name=s.name WHERE s.company_id=? AND s.name=?',(company,group)).fetchone() if group else None
        for item in details:
            if item['code_source']!='absent':continue
            existing=next((r for r in old if r['row_number']==item['row']),None)
            if existing:
                if existing['group_name']!=group:raise ValueError('已有预约分组变化；禁止自动重编号')
                if not rule or rule['enabled']:raise ValueError('已有预约的分组规则已停用；历史保留')
                assigned[item['row']]=existing['code'];continue
            if not rule or rule['enabled']:continue
            p=parts(rule['start_code']);target=con.execute('SELECT enabled FROM stock_rules WHERE company_id=? AND name=?',(company,rule['replacement'])).fetchone()
            if not p or not target or not target[0]:raise ValueError('已禁用分组的生成规则无效')
            for other in con.execute('SELECT name,start_code FROM stock_rules WHERE company_id=? AND enabled=0',(company,)):
                if other['name']!=group and parts(other['start_code']) and parts(other['start_code'])[0]==p[0]:raise ValueError('分组编号范围冲突')
            con.execute('INSERT OR IGNORE INTO export_sequence_offsets VALUES (?,?,?,0)',(company,group,rule['version']))
            offset=con.execute('SELECT next_offset FROM export_sequence_offsets WHERE company_id=? AND group_name=? AND rule_version=?',(company,group,rule['version'])).fetchone()[0]
            code=p[0]+str(p[2]+offset).zfill(p[1])
            if con.execute('SELECT 1 FROM export_code_reservations WHERE company_id=? AND code=? UNION ALL SELECT 1 FROM export_printed_codes WHERE company_id=? AND code=? UNION ALL SELECT 1 FROM review_code_adoptions WHERE company_id=? AND code=?',(company,code,company,code,company,code)).fetchone():raise ValueError('正式编号已占用；请配置新的未来起点')
            con.execute('INSERT INTO export_code_reservations VALUES (?,?,?,?,?,?,?,?)',(company,document,revision,item['row'],group,rule['version'],code,now()))
            con.execute('UPDATE export_sequence_offsets SET next_offset=next_offset+1 WHERE company_id=? AND group_name=? AND rule_version=?',(company,group,rule['version']))
            assigned[item['row']]=code
    return assigned
