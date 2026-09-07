# BI 返回样本

`bi_analysis_result.example.json` 对应当前 `BiAnalysisResult`，不添加接口尚未定义的 code/data 包装。

全部金额、日期、评分和业务标识均为虚构演示数据，不来源于客户报文。对手名称使用稳定脱敏别名；文件路径为占位路径，不代表已生成报告，不包含账号、身份证、联系方式或真实本机路径。

图表由项目 `build_chart_bundle` 和 `render_echarts` 实际生成，包含 9 张图：月度现金流、余额、流入组成、借贷趋势、收入用途、支出用途、流入对手、流出对手、未来现金推演。分析摘要中的年销售额和质量评分为演示设定，不是完整流水分析引擎的验证结果。

前端读取 `chart_data.charts`，为每张图创建实例，然后调用 `instance.setOption(chart.option)`。

- `option.xAxis/yAxis`：坐标轴类型、名称、分类。
- `option.series[].data`：序列数值；金额单位为元。
- 横向条形图的纵轴为脱敏对手名称；饼图没有坐标轴。
- `artifacts.bi_report_path` 是文件路径字段，不是可直接下载的 HTTP 地址。
- `error: null` 表示成功样本没有错误。

本样本仅展示脱敏后的返回形式，不表示服务已实现自动脱敏。
