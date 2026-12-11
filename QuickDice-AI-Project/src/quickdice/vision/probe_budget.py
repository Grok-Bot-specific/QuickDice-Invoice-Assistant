"""Shared Decimal reservation across providers, runs, failures and restarts."""
from decimal import Decimal
import uuid
from .config import money
from .ledger import now
SCHEMA='''
CREATE TABLE IF NOT EXISTS probe_groups(id TEXT PRIMARY KEY,company TEXT NOT NULL,cap TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS probe_current(company TEXT PRIMARY KEY,group_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS probe_links(experiment TEXT PRIMARY KEY,group_id TEXT NOT NULL);
'''

def group(store,company,cap,create=False):
    with store.db() as db:
        row=db.execute('SELECT group_id FROM probe_current WHERE company=?',(str(company),)).fetchone()
        if row and not create:return row[0]
        if money(cap)<=0:raise ValueError('测试预算必须大于零')
        ident=uuid.uuid4().hex;db.execute('INSERT INTO probe_groups VALUES (?,?,?,?)',(ident,str(company),str(money(cap)),now()));db.execute('INSERT OR REPLACE INTO probe_current VALUES (?,?)',(str(company),ident));return ident

def link(store,company,ident,group_id):
    with store.db() as db:
        if not db.execute('SELECT 1 FROM probe_groups WHERE id=? AND company=?',(group_id,str(company))).fetchone():raise ValueError('合成批次不属于当前公司')
        db.execute('INSERT INTO probe_links VALUES (?,?)',(ident,group_id))

def hold(store,ident,amount):
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT g.id,g.cap FROM probe_groups g JOIN probe_links l ON l.group_id=g.id WHERE l.experiment=?',(ident,)).fetchone()
        if row:
            others=sum((Decimal(r[0]) for r in db.execute('SELECT e.held FROM experiments e JOIN probe_links l ON l.experiment=e.id WHERE l.group_id=? AND e.id!=?',(row[0],ident))),Decimal(0))
            if others+money(amount)>money(row[1]):raise ValueError('共享批次预算不足，未发送后续测试')
        db.execute('UPDATE experiments SET held=? WHERE id=?',(str(money(amount)),ident))

def status(store,company,group_id):
    with store.db() as db:
        row=db.execute('SELECT cap FROM probe_groups WHERE id=? AND company=?',(group_id,str(company))).fetchone()
        if not row:return None
        used=sum((Decimal(r[0]) for r in db.execute('SELECT e.held FROM experiments e JOIN probe_links l ON l.experiment=e.id WHERE l.group_id=?',(group_id,))),Decimal(0))
        return dict(group=group_id,cap=row[0],held=str(used),remaining=str(max(Decimal(0),money(row[0])-used)))
