"""Small REST adapter. Fixed Google host, TLS, no redirects, no retries or key logging."""
import http.client,json,ssl
from typing import Protocol
from .schema import output_schema


class VisionError(RuntimeError):pass


class VisualProvider(Protocol):
    def count(self,model,body,key):...
    def generate(self,model,body,key):...


GENERATE_TIMEOUT=180


class GeminiProvider:
    name='gemini'
    def post(self,model,operation,body,key):
        # The model name is also validated by configuration before reaching transport.
        import re
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,120}',model) or operation not in ('countTokens','generateContent'):raise VisionError('invalid_endpoint')
        # R-120（2026-12-07 实测）：gemini-3.x 默认先思考再整包返回，读 70 号大票要约 100s；
        # 45s 超时在服务器还没回第一个字节时就断开，报 transport_or_json_failure（模型测试第 45.6s 失败）。
        # 识别请求放宽到 180s，数 token 仍 45s。
        timeout=GENERATE_TIMEOUT if operation=='generateContent' else 45
        conn=http.client.HTTPSConnection('generativelanguage.googleapis.com',timeout=timeout,context=ssl.create_default_context())
        try:
            encoded=json.dumps(body,ensure_ascii=False).encode('utf-8')
            if len(encoded)>19_000_000:raise VisionError('request_too_large')
            conn.request('POST',f'/v1beta/models/{model}:{operation}',encoded,{'x-goog-api-key':key,'Content-Type':'application/json'})
            response=conn.getresponse();raw=response.read(12_000_001)
            if response.status!=200:
                # 429/503 的响应体里带着"是每分钟限流还是每日配额耗尽、还剩多久"，
                # 原来整段丢掉，上层只能看到 http_429，无法判断该退避重试还是该停手
                # （2026-11-20 实测：免费层 20 请求/天用尽，代码却按可重试处理）。
                detail=''
                if response.status in (429,503):
                    try:
                        body=json.loads(raw.decode('utf-8','replace'))
                        detail=str((body.get('error') or {}).get('message') or '')[:500]
                    except Exception:
                        detail=''
                    if key and key in detail:detail=''
                error=VisionError('http_'+str(response.status))
                error.detail=detail
                raise error
            if len(raw)>12_000_000:raise VisionError('response_too_large')
            text=raw.decode('utf-8')
            if key and key in text:raise VisionError('response_contains_credential')
            return json.loads(text)
        except VisionError:raise
        except Exception:raise VisionError('transport_or_json_failure') from None
        finally:conn.close()

    def count(self,model,body,key):
        response=self.post(model,'countTokens',{'generateContentRequest':dict(body,model='models/'+model)},key)
        count=response.get('totalTokens')
        if type(count) is not int or count<1:raise VisionError('invalid_token_count')
        return count

    def generate(self,model,body,key):
        response=self.post(model,'generateContent',body,key)
        try:
            candidate=response['candidates'][0]
            if candidate.get('finishReason')!='STOP':raise ValueError()
            parts=candidate['content']['parts']
            text=''.join(p.get('text','') for p in parts if not p.get('thought'))
            return json.loads(text),dict(response.get('usageMetadata',{}),_raw_response=response,_raw_text=text)
        except (KeyError,IndexError,TypeError,ValueError):raise VisionError('incomplete_or_invalid_model_output') from None


def body_for(parts,config):
    from .schema import PROMPT
    generation=dict(responseMimeType='application/json',responseJsonSchema=output_schema(),candidateCount=1,
        maxOutputTokens=config.max_output_tokens,temperature=0)
    # Exact support must be verified for new model families before paid experiments.
    if config.model.startswith('gemini-2.5-flash'):generation['thinkingConfig']={'thinkingBudget':0}
    return dict(contents=[dict(role='user',parts=[{'text':PROMPT},*parts])],generationConfig=generation)
