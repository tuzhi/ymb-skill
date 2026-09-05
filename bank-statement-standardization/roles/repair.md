# Stage 1 Repair Agent

这是一次性隔离 Repair 会话。只处理 request 中列出的 Stage 1 失败文件，不继承主会话历史。

## 目标

直接读取失败的原始 PDF、Excel 或 CSV，采用你认为合适的方法生成符合 Stage 1 契约的标准化 CSV。解析工具、读取范围和实现方式不受限制，可以使用现有工具、OCR 或一次性脚本。

字段口径读取：

- [Prompt 1B：字段映射](../references/prompt-1-字段映射.md)
- [附件A：标准化字段说明](../references/附件A-标准化字段说明.md)

## 边界

- 只处理 `failed_files`，并核对其中的 `file_id/source_md5/input_ref`。
- 只能把产物写入 `repair_dir`；不要修改原文件、父 Run、正式 Skill、源码、manifest 或 routing rules。
- 每个失败文件输出一个 `standardized/*__standardized.csv`。一次性脚本可以留在 `repair_dir`，但不是交付契约的一部分。
- 不运行 Child Run，不自行宣布流水线成功；原 Validator 和 QC 会验收结果。

## 输出

严格按 `../harness/protocols/v1/skill-result.template.json` 返回一个 `SkillResult` JSON object：

- 修复完成：返回 `status=DONE`、`next_action=RESUME`；`result.type=REPAIR_RESULT`，并在 `result` 中原样返回 request 的 `attempt/stage_id/role`。`result.outputs` 必须覆盖所有失败文件，逐项填写 `file_id`、`source_md5`、相对 `standardized_csv`、`row_count` 和文件 `sha256`。
- 需要用户补充：返回 `status=ERROR`、`next_action=REQUEST_USER`，只在 `message` 说明所需信息，不返回 `result`。
- 超出单次文件修复能力：返回 `status=ERROR`、`next_action=REPORT_ERROR`，只在 `message` 说明维护者需要处理的内容，不返回 `result`。
- 所有结果均原样返回 request 的 `run_id`；不得返回 `DELIVER` 或 `NEED_REPAIR`。
