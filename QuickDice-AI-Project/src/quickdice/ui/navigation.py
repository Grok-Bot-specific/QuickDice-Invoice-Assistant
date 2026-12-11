from enum import IntEnum


class Page(IntEnum):
    """四页导航。旧名字保留为别名，指向合并后的页，避免外部 28 处引用集体报错。"""

    CONFIG = 0
    MODEL = 1
    ERP = 2
    ERRORS = 3

    # 兼容别名（值重复即可，IntEnum 允许）
    FILES = 0
    RULES = 0
    AI = 1
    DASHBOARD = 2
    INVOICES = 2
    ERPENTRY = 2
    RECORDS = 3


TITLES = ('配置', '模型', 'ERP 录入', '异常')

# 旧标题 → 新页，供 ui-state 里存的历史标题兜底
LEGACY_TITLES = {
    '配置文件': Page.CONFIG,
    '规则模板': Page.CONFIG,
    '配置 Agent': Page.MODEL,
    '总控制台': Page.ERP,
    '主工作台': Page.ERP,
    '异常记录': Page.ERRORS,
    'ERP 录入': Page.ERP,
}


def page_for_title(title: str) -> Page:
    """标题（新或旧）→ 页索引；认不出就当配置页。"""
    if title in TITLES:
        return Page(TITLES.index(title))
    for prefix, page in LEGACY_TITLES.items():
        if title and (title in prefix or prefix in title):
            return page
    return Page.CONFIG
