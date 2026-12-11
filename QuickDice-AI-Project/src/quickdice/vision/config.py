from dataclasses import asdict,dataclass,fields
from decimal import Decimal,InvalidOperation
from datetime import date
import hashlib,json,re


def money(text):
    try:value=Decimal(str(text))
    except InvalidOperation:raise ValueError('预算与单价必须为有效 USD 数值') from None
    if not value.is_finite() or value<0:raise ValueError('预算与单价不能为负数或非有限数值')
    return value


@dataclass
class VisionConfig:
    provider:str='gemini'
    model:str='gemini-2.5-flash'
    cloud_enabled:bool=False
    allow_pages:bool=False
    include_ocr:bool=False
    max_calls:int=2  # Includes countTokens AND generateContent HTTP requests.
    batch_budget_usd:str='1.00'
    max_output_tokens:int=8192
    input_usd_per_million:str=''
    output_usd_per_million:str=''
    pricing_model:str=''
    pricing_checked_on:str=''
    pricing_source:str=''
    data_terms_ack:bool=False
    billing_terms:str='unknown'
    failure_policy:str='pause'
    profile:str=''  # Windows Credential Manager profile ID; old Gemini settings remain valid

    def validate(self,for_call=False):
        if self.provider not in ('gemini','deepseek'):raise ValueError('该视觉 Provider 尚未实现；不会自动切换服务')
        if not re.fullmatch(r'[a-zA-Z0-9._-]{1,120}',self.model):raise ValueError('模型名称无效')
        if self.profile and not re.fullmatch(r'[a-zA-Z0-9._-]{1,120}',self.profile):raise ValueError('凭据配置标识无效')
        for name in ('cloud_enabled','allow_pages','include_ocr','data_terms_ack'):
            if type(getattr(self,name)) is not bool:raise ValueError('配置开关类型错误')
        if type(self.max_calls) is not int or not 1<=self.max_calls<=20:raise ValueError('单票 HTTP 调用上限为 1–20，完整识别至少需 2 次')
        if type(self.max_output_tokens) is not int or not 256<=self.max_output_tokens<=32768:raise ValueError('输出 token 上限为 256–32768')
        money(self.batch_budget_usd)
        if self.failure_policy not in ('pause','local_only'):raise ValueError('失败策略无效')
        if self.billing_terms not in ('unknown','paid','unpaid'):raise ValueError('服务数据条款类型无效')
        if for_call:
            if not(self.cloud_enabled and self.allow_pages and self.data_terms_ack):raise ValueError('云端、页面传输和数据条款均需明确授权')
            if self.billing_terms!='paid':raise ValueError('真实财务文件要求核实 Paid Services 数据条款；免费/未知服务不发送')
            if money(self.batch_budget_usd)<=0:raise ValueError('批次预算必须大于零')
            if self.pricing_model!=self.model or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',self.pricing_checked_on):raise ValueError('请核对该模型的价格、来源与核对日期')
            date.fromisoformat(self.pricing_checked_on)
            from urllib.parse import urlsplit
            official='ai.google.dev' if self.provider=='gemini' else 'api-docs.deepseek.com'
            url=urlsplit(self.pricing_source)
            if url.scheme!='https' or url.hostname!=official or url.username or url.password:raise ValueError('请填写已核对的平台官方价格页面')
            if money(self.input_usd_per_million)<=0 or money(self.output_usd_per_million)<=0:raise ValueError('请填写正的模型 USD 单价；不默认免费额度')
        return self

    def public(self):return asdict(self)
    def fingerprint(self):return hashlib.sha256(json.dumps(self.public(),sort_keys=True).encode()).hexdigest()

    @classmethod
    def load(cls,value):
        allowed={f.name for f in fields(cls)}
        if set(value)-allowed:raise ValueError('AI 配置含未知字段；API Key 不能写入配置')
        return cls(**value).validate()
