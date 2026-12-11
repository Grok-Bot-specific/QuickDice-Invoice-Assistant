"""Batch cloud recognition primitives. No network call is made by scanning or planning.

This module is deliberately not wired to the application yet. A future UI must bind
explicit human approval to the immutable manifest and implement resumable orchestration.
"""
from pathlib import Path
import hashlib,json,re


def fingerprint(company,manifest,providers):
    """Bind consent to company, root, exact files/pages and receiving models."""
    payload=dict(company=str(company),root=str(Path(manifest['root']).resolve()),
        files=[dict(relative_path=r['relative_path'],sha256=r['sha256'],pages=r['pages'],status=r.get('status','pending')) for r in manifest['files']],
        providers=[dict(provider=p['provider'],profile=p['profile'],model=p['model']) for p in providers])
    return hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()


def validate_scope(company,manifest,providers,consent):
    if not manifest.get('complete') or manifest.get('directory_errors'):raise ValueError('扫描不完整，不能授权整批传输')
    if not manifest.get('files'):raise ValueError('批次没有 PDF')
    if any((not r.get('sha256') or not r.get('pages')) and r.get('status')!='failed' for r in manifest['files']):raise ValueError('部分 PDF 范围不完整，必须记录为失败')
    for row in manifest['files']:
        if row.get('sha256') is not None and not re.fullmatch(r'[a-f0-9]{64}',row['sha256']):raise ValueError('PDF 哈希无效')
        if row.get('pages') is not None and (type(row['pages']) is not int or row['pages']<1):raise ValueError('PDF 页数无效')
    if not consent or consent.get('approved') is not True or not isinstance(consent.get('actor'),str) or not consent['actor'].strip():raise ValueError('缺少用户明确的整批传输授权')
    if consent.get('fingerprint')!=fingerprint(company,manifest,providers):raise ValueError('公司、文件、页面或接收模型已改变，需要重新授权')
    if {p['provider'] for p in providers}!={'gemini','deepseek'} or len(providers)!=2:raise ValueError('需明确指定两个平台及模型')
    if any(not isinstance(p.get(k),str) or not p[k].strip() for p in providers for k in ('profile','model')):raise ValueError('平台配置与模型必须明确')
    return True
