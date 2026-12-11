"""Official DeepSeek Chat Completions image transport; no redirects or fallback hosts."""
import http.client,json,ssl,re
from .gemini import VisionError

class DeepSeekProvider:
    name='deepseek'
    def post(self,model,body,key):
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,120}',model):raise VisionError('invalid_endpoint')
        encoded=json.dumps(dict(body,model=model),ensure_ascii=False).encode('utf-8')
        if len(encoded)>19_000_000:raise VisionError('request_too_large')
        conn=http.client.HTTPSConnection('api.deepseek.com',timeout=60,context=ssl.create_default_context())
        try:
            conn.request('POST','/chat/completions',encoded,{'Authorization':'Bearer '+key,'Content-Type':'application/json'})
            response=conn.getresponse();raw=response.read(12_000_001)
            if response.status!=200:raise VisionError('http_'+str(response.status))
            if len(raw)>12_000_000:raise VisionError('response_too_large')
            text=raw.decode('utf-8')
            if key and key in text:raise VisionError('response_contains_credential')
            return json.loads(text)
        except VisionError:raise
        except Exception:raise VisionError('transport_or_json_failure') from None
        finally:conn.close()
    def generate(self,model,body,key):
        response=self.post(model,body,key);text,usage,finished=unpack(response)
        if not finished:raise VisionError('incomplete_or_invalid_model_output')
        try:payload=json.loads(text)
        except (TypeError,ValueError):raise VisionError('incomplete_or_invalid_model_output') from None
        usage=dict(usage,_raw_response=response,_raw_text=text)
        return payload,usage

def from_gemini(body,model):
    """Reuse the canonical image/text parts, never silently substitute PDF-as-text."""
    content=[]
    for entry in body['contents']:
        for part in entry['parts']:
            if 'text' in part:content.append(dict(type='text',text=part['text']))
            elif 'inlineData' in part:
                data=part['inlineData'];mime=data['mimeType']
                if mime not in ('image/png','image/jpeg','image/webp','image/gif'):raise ValueError('DeepSeek 适配仅支持图片；PDF 原生输入未验证')
                content.append(dict(type='image_url',image_url=dict(url=f"data:{mime};base64,{data['data']}",detail='original')))
            else:raise ValueError('不支持的视觉输入；未发送')
    generation=body.get('generationConfig',{});structured=generation.get('responseMimeType')=='application/json'
    if structured:content.append(dict(type='text',text='Return JSON only, matching this JSON schema exactly. Missing/unreadable values must be null. '+json.dumps(generation.get('responseJsonSchema',{}))))
    result=dict(model=model,messages=[dict(role='user',content=content)],max_tokens=generation.get('maxOutputTokens',8192),stream=False,thinking={'type':'disabled'},temperature=0)
    if structured:result['response_format']={'type':'json_object'}
    return result

def unpack(response):
    try:
        choice=response['choices'][0];text=choice['message']['content']
        if not isinstance(text,str):raise ValueError()
        original=response.get('usage') or {};usage=dict(original)
        for old,new in [('prompt_tokens','promptTokenCount'),('completion_tokens','candidatesTokenCount'),('total_tokens','totalTokenCount')]:
            if old in original:usage[new]=original[old]
        # completion_tokens already includes reasoning; do not double charge it.
        return text,usage,choice.get('finish_reason')=='stop'
    except (KeyError,IndexError,TypeError,ValueError):raise VisionError('incomplete_or_invalid_model_output') from None
