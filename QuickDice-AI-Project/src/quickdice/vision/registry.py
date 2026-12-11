"""Official endpoint metadata; registration never implies an implemented adapter."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderInfo:
    id: str
    name: str
    website: str
    base_url: str
    docs: str
    adapter: str='candidate'
    custom_endpoint: bool=False


PROVIDERS=(
    ProviderInfo('gemini','Google Gemini','https://ai.google.dev/','https://generativelanguage.googleapis.com/v1beta','https://ai.google.dev/api/models','vision'),
    ProviderInfo('deepseek','DeepSeek','https://www.deepseek.com/','https://api.deepseek.com','https://api-docs.deepseek.com/guides/vision/','vision'),
    ProviderInfo('openai','OpenAI','https://openai.com/','https://api.openai.com/v1','https://developers.openai.com/api/reference/resources/models/methods/list'),
    ProviderInfo('anthropic','Anthropic','https://www.anthropic.com/','https://api.anthropic.com','https://platform.claude.com/docs/en/api/overview'),
    ProviderInfo('openrouter','OpenRouter','https://openrouter.ai/','https://openrouter.ai/api/v1','https://openrouter.ai/docs/quickstart'),
    ProviderInfo('groq','Groq','https://groq.com/','https://api.groq.com/openai/v1','https://console.groq.com/docs/overview'),
    ProviderInfo('together','Together AI','https://www.together.ai/','https://api.together.ai/v1','https://docs.together.ai/docs/inference/openai-compatibility'),
    ProviderInfo('fireworks','Fireworks AI','https://fireworks.ai/','https://api.fireworks.ai/inference/v1','https://docs.fireworks.ai/tools-sdks/openai-compatibility'),
    ProviderInfo('xai','xAI','https://x.ai/','https://api.x.ai/v1','https://docs.x.ai/developers/quickstart'),
    ProviderInfo('azure','Azure OpenAI','https://azure.microsoft.com/products/ai-services/openai-service','','https://learn.microsoft.com/en-us/azure/ai-foundry/openai/how-to/switching-endpoints','candidate',True),
    ProviderInfo('compatible','自定义 OpenAI-Compatible','','','','candidate',True),
)
REGISTRY={p.id:p for p in PROVIDERS}


def info(kind):
    return REGISTRY.get(kind,ProviderInfo(kind,'自定义平台','','','','candidate',True))


# 客户版只列「文档支持图片输入 + 结构化输出」的平台。
# adapter 表示本程序是否已实现调用：vision=已接入；openai_compatible=走 OpenAI 兼容接口；none=仅登记。
VISION_CAPABLE = {
    'gemini': 'vision',
    'deepseek': 'vision',
    'openai': 'openai_compatible',
    'anthropic': 'openai_compatible',
    'xai': 'openai_compatible',
    'openrouter': 'openai_compatible',
    'together': 'openai_compatible',
    'fireworks': 'openai_compatible',
    'azure': 'openai_compatible',
    'compatible': 'openai_compatible',
}

# 只做纯文本、或不支持图片/结构化输出的平台，客户版不展示
TEXT_ONLY = {'groq'}


def vision_platforms():
    """返回可支持「文字 + 图片 + 结构化输出」的平台，已接入的排前面。"""
    rows = [p for p in PROVIDERS if p.id in VISION_CAPABLE]
    order = {'vision': 0, 'openai_compatible': 1}
    return sorted(rows, key=lambda p: (order.get(VISION_CAPABLE[p.id], 9), p.name))
