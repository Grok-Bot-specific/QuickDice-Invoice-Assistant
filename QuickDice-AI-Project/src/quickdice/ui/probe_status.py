"""Plain-language projection only; technical audit records remain in the catalog."""
def reason(value):
    return {'missing_key':'尚未保存密钥，请在基础设置中保存。','http_401':'密钥无效或已过期，请更新后重新验证。','http_403':'当前账户没有访问权限。','http_404':'模型不存在或不可访问。','http_429':'平台暂时限流，请稍后手动重试。','http_400':'模型未接受此项测试输入。','model_not_accessible':'当前模型不可访问。','content_check_failed':'响应未通过内容校验。','transport_or_json_failure':'连接超时或响应不可读取，请手动重试。','cancelled':'已取消；已发出的请求可能计费。'}.get(value,'测试未完成，请检查配置后手动重试。')

def summary(tests):
    keys=('accessible','text','image','structured','invoice')
    if any(tests.get(k,{}).get('simulated') for k in keys):return '模拟测试记录 · 尚未完成真实模型验证'
    if all(tests.get(k,{}).get('status')=='passed' for k in keys):return '模型验证成功，可以手动设为默认模型。'
    if any(tests.get(k,{}).get('status') in ('failed','failed_or_interrupted','cancelled') for k in keys):return '部分检查未通过，请查看各项结果后重新验证。'
    return '尚未完成模型验证；只通过部分检查不能设为默认模型。'

def rows(tests,kind):
    result=[]
    for key,label in [('accessible','API 连接'),('text','文字生成'),('image','图片理解'),('structured','JSON 结构化输出'),('pdf','原生 PDF')]:
        data=tests.get(key,{})
        if key=='accessible' and tests.get('credentials',{}).get('status')=='failed':data=tests['credentials']
        state=data.get('status','not_tested')
        text={'passed':'已验证' if key=='pdf' else '成功','failed':'失败','failed_or_interrupted':'失败 / 中断','running':'验证中…','unsupported':'不支持','cancelled':'已取消'}.get(state,'未测试')
        if key=='pdf' and state=='not_tested' and kind=='deepseek':text='不支持（当前适配器）'
        if data.get('simulated') and state=='passed':text='模拟通过 · 未真实验证'
        if data.get('reason') or data.get('error'):text+=' · '+reason(data.get('reason') or data.get('error'))
        result.append((label,text))
    return result
