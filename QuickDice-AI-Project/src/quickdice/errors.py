"""Error taxonomy. Recovery policies describe simulation only."""
from dataclasses import dataclass
from enum import StrEnum


class ErrorCode(StrEnum):
    SQL_CONNECTION = "SQL_CONNECTION"
    DOTNET_TIMEOUT = "DOTNET_TIMEOUT"
    REGISTER_LOAD = "REGISTER_LOAD"
    EXCEL_SLNO = "EXCEL_SLNO"
    STOCK_CONFLICT = "STOCK_CONFLICT"
    ITEM_CODE_CHANGED = "ITEM_CODE_CHANGED"
    DESCRIPTION_CHANGED = "DESCRIPTION_CHANGED"
    DUPLICATE_INVOICE = "DUPLICATE_INVOICE"
    PDF_ATTACHMENT = "PDF_ATTACHMENT"
    SAVE_UNCLEAR = "SAVE_UNCLEAR"
    PDF_READ = "PDF_READ"
    CONFIGURATION = "CONFIGURATION"
    UNKNOWN = "UNKNOWN"


ERROR_LABELS = {
    ErrorCode.SQL_CONNECTION: "SQL Server 无法连接",
    ErrorCode.DOTNET_TIMEOUT: ".NET Framework 超时",
    ErrorCode.REGISTER_LOAD: "VAT Purchase Register 加载失败",
    ErrorCode.EXCEL_SLNO: "Excel SlNo 类型错误",
    ErrorCode.STOCK_CONFLICT: "Stock Group 上传冲突",
    ErrorCode.ITEM_CODE_CHANGED: "Item Code 被替换或清空",
    ErrorCode.DESCRIPTION_CHANGED: "Description 被历史记录覆盖",
    ErrorCode.DUPLICATE_INVOICE: "重复发票",
    ErrorCode.PDF_ATTACHMENT: "PDF 附件上传失败",
    ErrorCode.SAVE_UNCLEAR: "保存状态不明确",
    ErrorCode.PDF_READ: "PDF 无法读取",
    ErrorCode.CONFIGURATION: "本地配置/导出错误",
    ErrorCode.UNKNOWN: "未分类异常",
}


@dataclass(frozen=True)
class RecoveryRule:
    code: str
    strategy: str = "pause"
    max_retries: int = 0
    enabled: bool = True

    def validate(self) -> None:
        ErrorCode(self.code)
        if self.strategy not in {"pause", "manual", "retry_simulated"}:
            raise ValueError("不支持的模拟恢复策略")
        if not 0 <= self.max_retries <= 3:
            raise ValueError("模拟重试次数须介于 0–3")
        if self.code in {ErrorCode.SAVE_UNCLEAR, ErrorCode.DUPLICATE_INVOICE, ErrorCode.UNKNOWN}:
            if self.strategy == "retry_simulated":
                raise ValueError("保存状态不明确、重复发票及未知异常必须暂停并人工复核")


def default_rule(code: str) -> RecoveryRule:
    retryable = {ErrorCode.SQL_CONNECTION, ErrorCode.DOTNET_TIMEOUT, ErrorCode.REGISTER_LOAD,
                 ErrorCode.PDF_ATTACHMENT}
    return RecoveryRule(code, "retry_simulated" if code in retryable else "pause",
                        1 if code in retryable else 0)


def classify_error(message: str) -> ErrorCode:
    value = message.casefold()
    patterns = [
        (ErrorCode.SQL_CONNECTION, ("sql server", "database connection", "数据库连接")),
        (ErrorCode.DOTNET_TIMEOUT, (".net", "framework timeout")),
        (ErrorCode.REGISTER_LOAD, ("register",)),
        (ErrorCode.EXCEL_SLNO, ("slno",)),
        (ErrorCode.STOCK_CONFLICT, ("stock group",)),
        (ErrorCode.ITEM_CODE_CHANGED, ("item code",)),
        (ErrorCode.DESCRIPTION_CHANGED, ("description",)),
        (ErrorCode.DUPLICATE_INVOICE, ("duplicate", "重复发票")),
        (ErrorCode.PDF_ATTACHMENT, ("attachment", "附件")),
        (ErrorCode.SAVE_UNCLEAR, ("save", "保存状态")),
    ]
    for code, tokens in patterns:
        if any(token in value for token in tokens):
            return code
    return ErrorCode.UNKNOWN
