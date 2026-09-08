import java.io.IOException;
import java.math.BigDecimal;
import java.util.List;

/**
 * 对应 Python StandardizationDatasetDTO：六张表及所有行类型收在同一个文件。
 * 金额用 BigDecimal；账号和日期时间保留原字符串（不猜测时区、不丢前导零）。
 * 可空数值使用包装类型，避免把 null 误当成 0。
 */
public class StandardizationDataset {
    public List<TransactionDTO> transactions;       // 交易明细
    public List<DailyBalanceDTO> daily_balances;    // 每日余额
    public List<AccountDTO> accounts;              // 账户汇总
    public List<BalanceCheckDTO> balance_checks;   // 余额校验
    public List<TagSummaryDTO> tag_summaries;       // 标签汇总
    public List<ReviewItemDTO> review_items;        // 人工复核事项

    /** 六张表必须存在；空表为 []，而非 null；表内不得出现 null 行。 */
    void validate() throws IOException {
        List<?>[] tables = {transactions, daily_balances, accounts,
                balance_checks, tag_summaries, review_items};
        for (List<?> table : tables) {
            if (table == null || table.stream().anyMatch(java.util.Objects::isNull)) {
                throw new IOException("dataset 必须包含六张数组表，且每行必须是对象");
            }
        }
    }

    /** 标准交易明细，与 Python TransactionDTO 的 31 个字段一一对应。 */
    public static class TransactionDTO {
        public String transaction_id;             // 交易唯一编号
        public String client_name;                // 客户名称
        public String account_type;               // 账户类型
        public String owner_name;                 // 本方名称
        public String owner_account;              // 本方账户
        public String bank_name;                  // 开户行
        public String transaction_time;           // 交易时间，原始/ISO 字符串
        public String counterparty_name;          // 对手名称
        public String counterparty_account;       // 对手账户
        public BigDecimal income_amount;          // 收入金额
        public BigDecimal expense_amount;         // 支出金额
        public BigDecimal transaction_amount;     // 交易金额
        public BigDecimal analysis_income_amount; // 分析收入金额
        public BigDecimal analysis_expense_amount;// 分析支出金额
        public BigDecimal analysis_transaction_amount; // 分析交易金额
        public BigDecimal balance;                // 账户余额
        public BigDecimal virtual_balance;        // 虚拟账户余额
        public String bank_memo;                  // 银行备注
        public String account_memo;               // 账户方附言
        public String transaction_status;         // 交易状态
        public String reversal_transaction_id;    // 关联冲正交易编号
        public String direction;                  // 收支方向
        public String level_1_tag;                // 一级标签
        public String level_2_tag;                // 二级标签
        public String level_3_tag;                // 三级标签
        public String tag_source;                 // 标签来源
        public Double tag_confidence;             // 标签置信度
        public String matched_keyword;            // 命中关键词
        public String transaction_channel;        // 交易渠道
        public String source_file_name;           // 来源文件名
        public Object source_row_number;          // JSON 整数或字符串，如 2 或 "Sheet1!2"
    }

    /** 某日单个账户的余额。 */
    public static class AccountBalanceDTO {
        public String account;
        public BigDecimal balance;
    }

    public static class DailyBalanceDTO {
        public String date;
        public List<AccountBalanceDTO> accounts = List.of();
        public BigDecimal total_balance;
    }

    public static class AccountDTO {
        public String owner_name;
        public String account_type;
        public String bank_name;
        public String owner_account;
        public Long transaction_count;
        public BigDecimal total_inflow;
        public BigDecimal total_outflow;
        public String opening_date;
        public String closing_date;
        public String source_files;
    }

    public static class BalanceCheckDTO {
        public String account;
        public Long transaction_count;
        public String status;
        public Long balance_breakpoint_count;
        public Double breakpoint_rate;
        public Boolean suspected_incomplete_parse;
        public List<String> breakpoint_examples;
        public BigDecimal closing_balance;
    }

    public static class TagSummaryDTO {
        public String direction;
        public String level_1_tag;
        public String level_2_tag;
        public String level_3_tag;
        public Long transaction_count;
        public BigDecimal total_inflow;
        public BigDecimal total_outflow;
    }

    public static class ReviewItemDTO {
        public String item_type;
        public String reason;
        public String evidence_transaction_id;
        public String recommended_action;
    }
}
