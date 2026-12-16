"""SDK 对外错误文案。仅用于展示，不参与异常分类、重试或流程决策。"""

import re

from runtime.models.skill_result import ReasonCode


# 对外摘要只解释业务原因；原始异常继续保留在运行诊断中。
FAILURE_MESSAGES = {
    ReasonCode.INPUT_PASSWORD_REQUIRED: "文件需要密码，请提供密码",
    ReasonCode.INPUT_PASSWORD_INVALID: "文件密码不正确，请重新提供",
    ReasonCode.INPUT_SOURCE_INVALID: "文件格式不支持或无可解析内容",
    ReasonCode.ZERO_TRANSACTION_STATEMENT: "本期无交易记录",
    ReasonCode.ROUTE_UNMATCHED: "未匹配流水模板",
    ReasonCode.ROUTE_AMBIGUOUS: "匹配到多个流水模板，无法唯一识别",
    ReasonCode.READER_FAILED: "文件读取失败",
    ReasonCode.TRANSFORM_FAILED: "流水数据转换失败",
    ReasonCode.MAPPING_FAILED: "流水字段映射失败",
    ReasonCode.VALIDATION_FAILED: "流水数据校验未通过",
}


# 仅用于对外文件摘要。按异常起始文本匹配，忽略后附路径、工作表名等动态内容。
_FILE_ERROR_PREFIXES = {
    "Workbook is encrypted": "工作簿已加密，请填写文件打开密码",
    "Record not found": "未找到预期的文件记录，请核对文件格式和密码设置",
    "'Book' object has no attribute 'properties'": "读取工作簿属性失败，请联系技术支持",
    "Failed to verify password": "密码验证失败，请核对文件打开密码",
    "The file could not be decrypted with this password": "无法用当前密码解密，请核对文件打开密码",
    "Unencrypted document": "文件未加密，请清空密码后重试",
    "Unsupported encryption method": "暂不支持此加密方式，请提供可直接打开的文件",
    "Unsupported EncryptionInfo version": "暂不支持此加密版本，请提供可直接打开的文件",
    "Unsupported file format": "暂不支持此文件格式，请上传银行原始导出文件",
    "Unrecognized file format": "无法识别文件格式，请检查文件和扩展名",
    "File size is 0 bytes": "文件为空，请重新导出并上传",
    "Can't determine file's BIFF version": "无法识别工作簿版本，请重新导出 Excel 文件",
    "Can't find workbook in OLE2 compound document": "文件中找不到工作簿，请检查是否为有效的 Excel 文件",
    "Unsupported format, or corrupt file": "文件格式不受支持或文件已损坏，请重新导出",
    "File contains no valid workbook part": "未找到有效的工作簿内容，请重新导出 Excel 文件",
    "File is not a zip file": "文件内部格式不正确，请检查文件是否完整、扩展名是否正确",
    "Bad CRC-32 for file": "文件完整性校验失败，请重新下载并上传",
    "No /Root object!": "缺少 PDF 根对象，请检查是否为完整的 PDF 文件",
    "Catalog not found!": "未找到 PDF 文档目录，请重新导出",
    "Unexpected EOF": "文件意外结束，请检查是否下载完整",
}


DEFAULT_FILE_ERROR = "文件处理失败，请查看诊断信息"
XLS_RECORD_MISSING = "未找到预期的加密记录，请确认此文件是否需要密码，并核对密码对应的文件"


def file_error_message(raw: str, filename: str) -> str:
    """已知异常优先，保留原有中文提示，未识别的英文异常不对外透传。"""
    text = raw.strip()
    if filename.lower().endswith(".xls") and text.startswith("Record not found"):
        return XLS_RECORD_MISSING
    for prefix, message in _FILE_ERROR_PREFIXES.items():
        if text.startswith(prefix):
            return message
    if re.search(r"[一-鿿]", text):
        return raw
    return DEFAULT_FILE_ERROR
