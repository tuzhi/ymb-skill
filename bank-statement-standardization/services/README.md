# Python 同步执行接口

Python 只负责确定性配置转换与同步计算；任务、草稿、规则版本、测试记录和发布状态由上层应用持久化。

## YamlRuleService

```python
deserialize(yaml_content: str) -> RoutingRulesSnapshot
serialize(snapshot: RoutingRulesSnapshot) -> str
```

`deserialize` 同时完成 YAML 语法、规则结构、Reader/Handler 引用校验并计算 `version`。
快照是不可变对象，并保留 `source_yaml`，所以 `serialize` 不会丢失注释和原始顺序。正式或草稿由调用场景决定，不写入快照。

## StatementService

```python
StatementService(workspace_path: str | Path)

execute_standardization(
    request: StandardizationRequest,
    rules: RoutingRulesSnapshot,
) -> StandardizationResult

resume_repair(
    parent_run_dir,
    request_id,
    session_id,
    payload,
    rules,
    usage=None,
) -> dict
```

`execute_standardization` 同步执行 Stage 1～4、QC 和 Validator。Run 启动时固定传入的规则快照，
整个 Stage 1 不会因外部 YAML 变化而混用版本。正式任务和草稿测试使用同一个接口；
上层传入正式或草稿的规则快照，并负责记录任务用途。

`resume_repair` 接收隔离 Repair 会话返回的统一 `SkillResult`，校验父 Run、attempt、
request_id、失败文件覆盖和 session 防重，然后幂等启动 Child Run。Repair CSV 的路径、
SHA256、行数及标准字段不在 Service 重复验证，统一由 Child Run 的 Pipeline/Validator 验收。

`workspace_path` 必须是绝对路径，例如 `/data/runner_workspace/{task_id}`。
Service 初始化时建立 `input/`、`runs/`和 `bi_output/`；首次运行的
`InputFile.file_path` 必须位于该 Workspace 的 `input/` 下，Run 产物只写入 `runs/`。

DTO 定义在 `models/`：

- `InputFile(file_name, file_path, file_md5="", open_password=None)`
- `StandardizationRequest(client_name, files, parent_run_id=None, remove_file_ids=())`
- `StandardizationResult(run_id, status, next_action, message, client, rule_snapshot, summary, file_results, stages, qc_client, business_summary, dataset, deliverable, action={})`
- `ServiceError(code, message, details={})`

`StandardizationResult` 的完整目标结构示例见
[`examples/standardization_result.example.json`](examples/standardization_result.example.json)。
示例中的明细数组仅保留代表性记录；正式 Python 返回中的 `dataset`
保持 DataFrame。`to_summary_dict()` 返回不含明细的轻量结果，`write_zip()`
把 DataFrame 逐行编码并直接写入 ZIP，不在内存中构造完整 dict 或 JSON 字符串。

完整结果与仅数据集的 ZIP 读写：

```python
# 完整结果：包含状态、汇总、QC、dataset 等全部公开字段。
result.write_zip("result.zip")
restored = StandardizationResult.read_zip("result.zip")

# 仅数据集：包含六张表，不包含运行状态和汇总。
result.write_dataset("dataset.zip")
dataset = StandardizationResult.read_dataset("dataset.zip")
for transaction in dataset.transactions:
    print(transaction.transaction_id)
```

默认 ZIP 成员名分别为 `standardization_result.json`、`dataset.json`；四个方法均可通过
`member_name` 指定 ZIP 根目录成员名。`read_zip()` 返回 `StandardizationResult`，
`read_dataset()` 返回 `StandardizationDatasetDTO`，不会修改已有 result。
读取直接访问指定成员，不将 ZIP 解压到磁盘；缺失/重复成员或数据集结构不正确会报错。

写入端保持逐行序列化；读取端一次加载完整 JSON，需要相应内存。还原后的数据表底层是
英文键的行记录列表，迭代 `.transactions` 等表时得到行 DTO，不自动恢复原中文 DataFrame、
索引或 dtype。日期保持 ISO 字符串，金额遵循现有 JSON 数值表示，空值保持 `null`/`None`；
保证公开 JSON 数据往返一致，而非原 Python 对象类型逐项复原。

`InputFile.open_password` 只在当前同步调用内存中存在，并转换为相对路径密码映射传给 Stage 1 Reader；不会生成密码提示文件，也不会进入结果 DTO、Run 日志或错误包。
`StandardizationResult.action` 只描述当前 `next_action` 的确定性控制动作；CLI 对宿主仅返回该控制面、失败文件摘要及成功时的 `summary`，完整逐文件结果和 QC 继续保存在 `pipeline_result.json`。
公开控制结果遵循 `harness/protocols/v1/skill-result.template.json`，枚举语义见同目录 `protocol-enums.json`：`status` 只使用 `RUNNING / DONE / ERROR / BLOCKED`，专家行为只由 `next_action` 决定。

## BiAnalysisService

BI 接口位于 `../../bank-statement-bi-analysis/services/`：

```python
BiAnalysisService(workspace_path: str | Path)

execute_analysis(request: BiAnalysisRequest) -> BiAnalysisResult
```

DTO 定义：

- `BiAnalysisRequest(bi_run_id, statement_run_id, standardized_file_path, client_name, whitelist_path="", loans_path="", new_loan=None)`
- `AIAnalysisSummaryDTO(effective_inflow, effective_outflow, annual_sales_median, attention_counterparty_count, night_sensitive_expense_count, data_quality_score, data_quality_grade)`
- `BiAnalysisResult(bi_run_id, statement_run_id, status, artifacts, ai_analysis_summary, chart_data, error)`，其中 `ai_analysis_summary` 为 `AIAnalysisSummaryDTO`，字段名统一使用英文

BI Service 使用与标准化相同的 `workspace_path`：文件路径输入只能位于
`runs/`，报告固定写入 `bi_output/`。直接传递 `StandardizationResult.dataset`
时不回读 Excel，但 BI 报告仍只写入当前任务的 `bi_output/`。

当前 BI V4 引擎先生成统一 `ChartBundle`，再分别渲染 Excel 原生图表和 ECharts 5 JSON，
两个出口不重复计算业务数据。`chart_data` 包含 `schema_version`、`strategy_version`、
`source_statement_run_id`、`currency`、`charts`、`omitted_charts` 和 `warnings`；每张图结构为
`{"chart_id": "...", "title": "...", "option": {...}}`，`option` 可直接传给 ECharts 5。
正常且具备月度分析数据的报告返回九张图，缺少某类数据时在 `omitted_charts` 中明确原因。
`chart_data` 可能包含对手名称和金额，上层日志不得在 INFO 级别打印完整内容。

## 调用示例

```python
from services import (
    InputFile,
    StandardizationRequest,
    StatementService,
    YamlRuleService,
)

rules = YamlRuleService.deserialize(production_yaml)
workspace = "/data/runner_workspace/task-20260812-001"
service = StatementService(workspace)
result = service.execute_standardization(
    StandardizationRequest(
        client_name="客户甲",
        files=(InputFile(
            "流水.xlsx",
            f"{workspace}/input/流水.xlsx",
            "md5:...",
            "密码",
        ),),
    ),
    rules,
)
```

## 每个输入文件的账户身份

`file_results[]` 中的 `owner_name`（本方名称）、`owner_account`（本方账户）
与 `file_id` 平级。字段来自该输入对应的标准化产物，成功整合后使用身份补全结果，
不通过文件名关联。去重前提取，因此文件交易全部被去重也保留其主体。
每个字段仅在非空候选唯一时返回字符串；缺失、冲突或内部虚拟账号返回 `null`。
掩码账号按原文保留，不补造数字。多账号文件的 `owner_account` 为 `null`，不可当成单账户文件。
旧报文可能没有这两个字段，读取方应按可选字段处理。


## 对外状态与消息

上游默认展示顶层和 `file_results[]` 各自的 `status/message`。
顶层 `message` 汇总任务结果；文件 `message` 优先说明解析异常，否则概括硬 QC 阻断或软 QC 提示条数。
文件新增 `message`、`reason_code` 两个可选兼容字段；程序分支仍使用 `reason_code/next_action`，不要解析中文文案。
`qc_file.rules`、`qc_client.customer_rules` 保留完整规则、级别、是否通过和原始说明，不拼接到摘要。
失败或待处理文件没有 QC 记录时，`qc_file.status=RUNNING` 表示尚无完成的检查结果，不能视作 PASS。
CLI 失败列表透传相同文件摘要；Repair 调度不覆盖摘要为内部错误。
旧的 `error`、`stages`、`summary.warnings` 保留兼容，供诊断或明细展示，不作为另一份顶层结论。


`file_results` 的 Python 类型为 `list[FileResultDTO]`，通过 `from services import FileResultDTO` 导入。
Python 访问方式改为 `result.file_results[0].message`（不再使用字典下标）；
`to_summary_dict()` 与 `write_zip()` 仍输出原来的 JSON 对象数组，`read_zip()` 恢复为 DTO。
旧报文缺少 `message/reason_code` 时默认空字符串，缺少本方名称/账号时为 `None`；未知扩展字段忽略。
Java 使用 `List<StandardizationResult.FileResultDTO>`，读 ZIP 后可直接访问 `.message`、`.owner_account`。
`route`、`qc_file` 本次保留映射结构；`write_dataset/read_dataset` 的六张表及其格式不变。
