# 惠裕贷诉调起诉状写作（sutiao-complaint-drafting）

为惠裕贷逾期、不良（含未到期出具无法还款说明）贷款起草诉调用民事起诉状（普通版＋要素式，含／不含保证人），并联动诉调＋约期还款方案、调解条款、罚息减免申请（含诉调前、诉调后两次减免）、受理费、经济性测算与政策校验。

## 项目内使用

在 `ymb-skill` 项目根目录执行（Python 3.11）：

```bash
python3.11 -m venv venv  # 已有虚拟环境时跳过
venv/bin/python -m pip install -e ./sutiao-complaint-drafting
venv/bin/python sutiao-complaint-drafting/scripts/sutiao_tool.py \
  sutiao-complaint-drafting/assets/case_example.json \
  --out ./outputs/sutiao/example
```

生成待填写的案件要素模板：

```bash
venv/bin/python sutiao-complaint-drafting/scripts/sutiao_tool.py \
  --init ./outputs/sutiao/customer_case.json
```

`--init` 的父目录需已存在；填写后将 JSON 路径作为第一个参数运行。Windows 使用 `venv\Scripts\python.exe`。

## 安装（WorkBuddy）

- 界面：技能 → 添加技能 → 上传技能 → 选择 `sutiao-complaint-drafting.zip`（打包本模块目录，保留顶层目录）。
- 手动：解压后把整个 `sutiao-complaint-drafting` 文件夹放进 `~/.workbuddy/skills/`（Windows：`%USERPROFILE%\.workbuddy\skills\`），重启 WorkBuddy。

## 目录

- `SKILL.md`：写作规范、政策口径、系统录入要点、自检清单
- `pyproject.toml`：模块依赖声明
- `scripts/sutiao_tool.py`：生成起诉状（两版）、调解条款、还款计划表及测算、校验报告
- `assets/case_example.json`：虚构示例（不良、分期部分逾期已加速、两名保证人）
- `assets/case_example_interest_deferred.json`：虚构示例（案例二：利息后置＋到期后罚息减免）
- `assets/case_example_case1_step1.json`、`case_example_case1_step2.json`：虚构示例（案例一：当前已有罚息，诉调前、诉调后两次减免；第一步减免入账前，第二步入账后）

## 试跑

```bash
python3 -m pip install -e .
python3 scripts/sutiao_tool.py assets/case_example.json --out ./outputs/example
```

校验报告出现“阻断”时退出码为 2，修正前不得提交。

案例一须先运行 `case_example_case1_step1.json`，减免入账并取得更新后的系统数据后再运行 `case_example_case1_step2.json`，两个阶段使用不同输出目录。第一步因减免未入账会产生预估稿和阻断，退出码 2 属于预期行为；其余校验项仍须逐条检查。

## 导入来源与适用范围

本模块导入自用户提供的《诉调诉状撰写 skill.zip》内的 `sutiao-complaint-drafting.zip`，保留原始生成脚本及 4 份虚构案例；外层真实客户资料和历史生成结果未纳入模块。业务规则与固定机构信息沿用原包，其中政策窗口为 2026-07-01 至 2026-12-31，正式使用前按实际合同、系统数据和有效政策复核。模块接入和示例试跑不代表已核验政策或法律适用性。
