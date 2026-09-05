---
name: bank-statement-standardization
description: >-
  用确定性 Python 流水线完成银行/支付流水标准化、多文件整合、余额校验、交易打标和交付物生成。
  用户提交 Excel、CSV、PDF 或 zip 流水文件，或要求流水清洗、合并、校验、打标、尽调底表时使用。
  若用户请求中包含客户目录或 zip 路径，调用本 Skill 时必须将该路径原样作为 args 传入；找不到明确路径时请求用户补充。
allowed-tools: Bash
---

# 银行流水标准化

## 执行

Expert 与所有 Skill 角色的逻辑请求统一遵循 `harness/protocols/v1/skill-request.template.json`。正常流水使用 `target=STANDARDIZE`；隔离修复使用 `target=REPAIR`。首次调用为 `RUN`，用户补充或 Repair 完成后为 `RESUME`，必须原样使用上一份 `SkillResult.action`，不得自行构造内部命令。现有平台入口继续把 `STANDARDIZE/RUN.input_ref` 映射为 `$ARGUMENTS`，保持 CLI 兼容。

Skill 触发后根据用户输入目录参数自动执行一次本安装包的平台入口。执行前不读取输入、依赖、源码、manifest、references 或角色 Prompt。

!`{{PLATFORM_COMMAND}} --folder "$ARGUMENTS" --run-root "./runs"`

只读取 stdout 最后一行遵循 `harness/protocols/v1/skill-result.template.json` 的最终 `SkillResult`；枚举语义见同目录 `protocol-enums.json`。命令异常、空返回或结果无效时直接报告并停止，不扫描目录或重试 Pipeline。

## 结果路由

- `DELIVER`：仅将 `[交付]` 后的绝对路径调用一次 `present_files`（宿主无此工具时返回 `artifact_refs`），只使用 `summary` 回复，然后结束。不要读取 `context_ref`、manifest、QC、报告或目录，不写 memory。
- `REQUEST_USER`：只按 `message` 请求用户补充；若含 `action`，保留完整 `SkillResult` 交给上层并停止。
- `REPORT_ERROR`：返回 `message`、`run_id` 和 `context_ref`，停止。
- `NEED_REPAIR`：独立 Skill 不创建 Agent；把紧凑调度结果交给流水标准化专家/上层 Harness 后停止。完整 RepairRequest 已写入 `result.request_ref`，不得在当前会话读取失败文件或修复。
- `RESUME`：仅表示当前隔离角色已经完成；把 `result` 连同上一次保留的 `action` 交给上层继续原 Skill，不直接交付中间文件。
