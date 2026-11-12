#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sutiao_tool.py —— 惠裕贷诉调起诉状生成与校验工具（sutiao-complaint-drafting 技能内置）
用法：
  python3 sutiao_tool.py --init case.json         # 生成待填写的案件要素模板（含字段说明）
  python3 sutiao_tool.py case.json --out 输出目录   # 计算 + 校验 + 生成全部文书
依赖：python-docx、openpyxl（缺失时：pip install python-docx openpyxl --break-system-packages）
口径：日利率=年利率/360、按实际天数计息；罚息=约定利率上浮50%，系统拆为“逾期利息”(1.0r)+“罚息”(0.5r)；
      罚息只对系统逾期本金计收（欠息不计罚息）；约期≤60期、利率≥4%、压降1%/5%/10%最高降1/2/3个百分点；
      经济性测算同《惠裕贷风险化解方案经济性测算模板》V1.0。
场景：案例二（利息后置＋到期后罚息，约期办理时减免一次）；案例一（当前已有罚息且客户要求减免：
      诉调前先减免一次，使起诉金额＝系统金额；约期办理时再减免诉调期间罚息，见 penalty_prewaiver）。
"""
import argparse, calendar, json, os, sys
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

BANK = {"name": "江西裕民银行股份有限公司", "address": "江西省南昌市红谷滩区锦江路99号商联中心",
        "uscc": "91360100MA38WU460Q", "legal_rep": "余红永", "legal_rep_title": "董事长", "type": "股份有限公司"}
POLICY = {"rate_floor": 0.04, "max_periods": 60, "normal_periods": 36,
          "tiers": [(0.10, 0.03), (0.05, 0.02), (0.01, 0.01)], "window": ("2026-07-01", "2026-12-31"), "cap": 0.24}
ECON = {"ftp": 0.032, "p_perform": 0.7, "haircut": 0.8, "p_recover": 0.6, "fee_rate": 0.08,
        "fixed_fees": 0, "collateral_value": 0, "collateral_rate": 0, "guarantor_recovery": 0, "cycle_months": None}
TXT = {
 "penalty": "从逾期之日起，按实际逾期天数对逾期借款本金按照该笔贷款约定的利率加50%计收罚息，直至本息清偿为止。未按约定的用途使用贷款的，从违反合同约定使用贷款之日起，裕民银行有权就违约使用的贷款按照该笔贷款约定的利率加100%计收罚息，直至本息清偿为止。",
 "scope": "包括但不限于主债权本金、利息（含罚息、复利）、违约金、损害赔偿金、债权人实现债权和担保权利的费用、债务人应向债权人支付的其他款项等（统称“被担保债权”）。",
 "liability": "如果主合同项下债务到期或者债权人根据主合同的约定或者法律规定宣布债务提前到期，债务人未按时足额履行，或者债务人违反主合同的其他约定，保证人应在保证范围内承担保证责任。",
 "dispute": "本合同适用中华人民共和国法律法规（为本合同之目，在此不包括香港、澳门特别行政区及台湾地区的法律法规）。本合同项下及与之有关的一切争议，双方首先应协商解决；协商不成的，双方同意将争议提交至裕民银行所在地人民法院诉讼解决。",
}
NUM = "零一二三四五六七八九"

# ---------------- 基础函数 ----------------
def D(s):
    if s in (None, ""): return None
    if isinstance(s, date): return s
    return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()

def r2(x): return float(Decimal(repr(float(x or 0))).quantize(Decimal("0.01"), ROUND_HALF_UP))

def r0(x): return int(Decimal(repr(float(x or 0))).quantize(Decimal("1"), ROUND_HALF_UP))

def yuan(x):
    x = r2(x)
    return (f"{x:.0f}" if abs(x - round(x)) < 1e-9 else f"{x:.2f}") + "元"

def cn(d):
    d = D(d)
    return f"{d.year}年{d.month}月{d.day}日" if d else "____年__月__日"

def pct(r): return f"{float(r) * 100:.4f}".rstrip("0").rstrip(".") + "%"

def ck(flag): return "☑" if flag else "□"

def edate(d, m):
    y = d.year + (d.month - 1 + m) // 12; mo = (d.month - 1 + m) % 12 + 1
    return date(y, mo, min(d.day, calendar.monthrange(y, mo)[1]))

def add_years(d, n): return edate(d, 12 * n)

def cn_int(n):
    """1-999 → 中文数字（第五百零九条、第四百一十条）"""
    n = int(n); h, t, u = n // 100, n // 10 % 10, n % 10; s = ""
    if h: s += NUM[h] + "百"
    if t: s += ("" if (not h and t == 1) else NUM[t]) + "十"
    elif h and u: s += "零"
    if u: s += NUM[u]
    return s or "零"

def ordinal(i): return "被告" + cn_int(i)

# ---------------- 证件校验 ----------------
def id_check(idno):
    s = str(idno or "").strip().upper()
    if len(s) != 18: return False, None, None, "身份证号不是18位"
    w = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    try: c = "10X98765432"[sum(int(a) * b for a, b in zip(s[:17], w)) % 11]
    except ValueError: return False, None, None, "前17位含非数字"
    try: birth = date(int(s[6:10]), int(s[10:12]), int(s[12:14]))
    except ValueError: return False, None, None, "出生日期码无效"
    sex = "男" if int(s[16]) % 2 else "女"
    return c == s[17], birth, sex, ("" if c == s[17] else f"校验位应为{c}")

def uscc_check(code):
    cs = "0123456789ABCDEFGHJKLMNPQRTUWXY"; w = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
    s = str(code or "").strip().upper()
    if len(s) != 18 or any(ch not in cs for ch in s): return False
    v = 31 - sum(cs.index(a) * b for a, b in zip(s[:17], w)) % 31
    return cs[0 if v == 31 else v] == s[17]

# ---------------- 计算 ----------------
FEE = [(1e4, 0), (1e5, .025), (2e5, .02), (5e5, .015), (1e6, .01), (2e6, .009), (5e6, .008), (1e7, .007), (2e7, .006), (float("inf"), .005)]

def court_fee(amount):
    """《诉讼费用交纳办法》第十三条分段累计；调解结案/简易程序减半（第十五、十六条，只减半一次），四舍五入到元"""
    full, lo = 50.0, 1e4
    for hi, rate in FEE[1:]:
        if amount > lo: full += (min(amount, hi) - lo) * rate
        lo = hi
    return r0(full), r0(full / 2)    # 先算足额再减半，各自四舍五入到元（丁辉案：1722.65→减半861）

def act360(p, r, d1, d2): return p * r * (D(d2) - D(d1)).days / 360

def overdue_split(items, r, cutoff, uplift=0.5):
    """系统口径估算：逾期利息=Σ逾期本金×r×逾期天数/360；罚息=Σ逾期本金×r×uplift×逾期天数/360"""
    o = sum(float(i["amount"]) * r * (D(cutoff) - D(i["due"])).days / 360 for i in items if D(i["due"]) < D(cutoff))
    return r2(o), r2(o * uplift)

def expand_principal(pl, P, n):
    ps = pl.get("principal_schedule")
    if isinstance(ps, dict):  # {"monthly":1000,"annual":20000,"annual_every":12}
        every = int(ps.get("annual_every", 12)); lst = []
        for k in range(1, n + 1):
            lst.append(float(ps.get("annual", ps.get("monthly", 0))) if (ps.get("annual") and k % every == 0) else float(ps.get("monthly", 0)))
        lst[-1] = None
    elif isinstance(ps, list): lst = [None if (x in (None, "rest", "余额")) else float(x) for x in ps]
    else: lst = [None] * n                      # 未给则默认到期一次还本
    if len(lst) != n: raise ValueError(f"principal_schedule 长度{len(lst)}≠期数{n}")
    rest = [i for i, x in enumerate(lst) if x is None]
    fixed = sum(x for x in lst if x is not None)
    if len(rest) > 1:
        for i in rest[:-1]: lst[i] = 0.0
    if rest: lst[rest[-1]] = r2(P - fixed)
    return lst

def build_schedule(pl, P, carry=0.0):
    """约期还款计划：还款日=min(起始日日数,28)；末期=起始日+n月-1天；ACT/360逐期计息（或30/360对日口径）；carry=后置的约期起始日前利息类，并入末期"""
    start, n, r = D(pl["start"]), int(pl["periods"]), float(pl["rate"])
    day = min(start.day, 28); dues = []
    for k in range(1, n + 1):
        y = start.year + (start.month - 1 + k) // 12; mo = (start.month - 1 + k) % 12 + 1
        dues.append(date(y, mo, day))
    if pl.get("last_minus_one", True): dues[-1] = edate(start, n) - timedelta(days=1)
    prin = expand_principal(pl, P, n); deferred = pl.get("interest_mode", "monthly") == "deferred"
    rows, bal, prev, acc_tot = [], P, start, 0.0
    for k in range(n):
        days = (dues[k] - prev).days
        if k == 0 and pl.get("first_period_days"): days = int(pl["first_period_days"])
        acc = r2(bal * r / 12) if pl.get("basis") == "30360" else (round(bal * r * days / 360, 6) if deferred else r2(bal * r * days / 360))
        acc_tot += acc
        it = (r2(acc_tot) if k == n - 1 else 0.0) if deferred else acc
        cy = r2(carry) if k == n - 1 else 0.0
        rows.append({"k": k + 1, "due": dues[k], "days": days, "open": r2(bal), "prin": r2(prin[k]),
                     "int": r2(it), "carry": cy, "accrued": acc, "pay": r2(prin[k] + it + cy), "close": r2(bal - prin[k])})
        bal -= prin[k]; prev = dues[k]
    return rows

def pv_template(newP, r, n, m, mode):
    if n <= 0 or newP <= 0: return 0.0
    if mode == "先息后本": return newP * r / 12 * (1 - (1 + m) ** -n) / m + newP * (1 + m) ** -n
    pmt = newP * (r / 12) / (1 - (1 + r / 12) ** -n)
    return pmt * (1 - (1 + m) ** -n) / m

def econ_test(c, rows):
    e = {**ECON, **(c.case.get("econ") or {})}; pl = c.case.get("plan") or {}
    m = e["ftp"] / 12
    has_coll = float(e.get("collateral_value") or 0) > 0
    cycle = e["cycle_months"] or (18 if has_coll else 24)
    recov = float(e["collateral_value"] or 0) * float(e["collateral_rate"] or 0) + float(e["guarantor_recovery"] or 0)
    fees = recov * e["fee_rate"] + float(e["fixed_fees"] or 0); net = max(recov - fees, 0)
    B = net * e["p_recover"] / (1 + m) ** cycle
    t0 = c.paydown + float(pl.get("collected_at_signing", 0) or 0) + c.collect_int
    pv_exact = sum(rw["pay"] / (1 + m) ** rw["k"] for rw in rows) if rows else 0.0
    n = int(pl.get("periods", 0) or 0); rnew = float(pl.get("rate", 0) or 0)
    A = t0 + pv_exact * e["p_perform"] + B * e["haircut"] * (1 - e["p_perform"])
    approx = {k: t0 + pv_template(c.newP, rnew, n, m, k) * e["p_perform"] + B * e["haircut"] * (1 - e["p_perform"]) for k in ("先息后本", "等额本息")}
    cut = max(c.rate - rnew, 0) if rnew else 0
    nominal = c.waive_all + c.newP * cut * n / 12
    return {"params": e, "cycle": cycle, "recov": recov, "fees": fees, "net": net, "B": B, "t0": t0, "pv_exact": pv_exact,
            "A": A, "A_tpl": approx, "delta": A - B, "nominal": nominal, "ratio": (A - B) / nominal if nominal > 0 else 0,
            "max_concession": (c.waive_all + A - B) if A > B else 0, "pass": A >= B}

# ---------------- 案件标准化 ----------------
class Calc: pass

def op_at(c, t):
    """t 日终系统逾期本金：截图时点逾期本金＋其后原计划到期本金（status.upcoming_items）；本金到期日起为全部本金"""
    if t >= c.end: return c.P
    return min(c.P, c.OP_S + sum(a for d, a in c.upcoming if c.S < d <= t))

def _segments(c, d0, d1):
    pts = {d0, d1} | {d for d, _ in c.upcoming if d0 < d < d1}
    if d0 < c.end < d1: pts.add(c.end)
    pts = sorted(pts)
    return [(a, b, (b - a).days, op_at(c, a)) for a, b in zip(pts, pts[1:])]

def sys_accrue(c, d0, d1):
    """系统口径 (d0, d1] 新增：未逾期本金合同利息（结息日后转逾期利息，不计罚息）、逾期本金逾期利息（合同利率）、罚息（上浮部分）"""
    if not d0 or not d1 or d1 <= d0: return 0.0, 0.0, 0.0
    gi = go = gf = 0.0
    for a, b, days, op in _segments(c, d0, d1):
        gi += (c.P - op) * c.rate * days / 360; go += op * c.rate * days / 360; gf += op * c.rate * c.uplift * days / 360
    return r2(gi), r2(go), r2(gf)

def pen_segments(c, d0, d1):
    """罚息分段明细：[{from,to,days,op,pen}]（仅逾期本金>0 的段）"""
    if not d0 or not d1 or d1 <= d0: return []
    return [{"from": a, "to": b, "days": days, "op": op, "pen": r2(op * c.rate * c.uplift * days / 360)}
            for a, b, days, op in _segments(c, d0, d1) if op > 0 and days > 0]

def seg_text(c, segs):
    return "；".join(f"{cn(s['from'] + timedelta(1))}至{cn(s['to'])}共{s['days']}天，逾期本金{yuan(s['op'])}×{pct(c.rate)}×{pct(c.uplift)}×{s['days']}/360={yuan(s['pen'])}" for s in segs)

def case2_gap(c):
    """案例二形态：基准日无逾期本金、本金在诉调期间到期"""
    return c.OP_S == 0 and not c.upcoming and c.cutoff < c.end

def gap_parts(c, book):
    """基准日至约期办理日（系统口径）：未逾期本金按合同利率计息（逐期结息后转逾期利息）；逾期本金按合同利率计逾期利息、按上浮部分计罚息"""
    return sys_accrue(c, c.cutoff, book) if book else (0.0, 0.0, 0.0)

def sensitivity(c, shifts=(-15, 0, 15, 30)):
    out = []
    for s in shifts:
        b = c.book + timedelta(days=s)
        gi, go, gf = gap_parts(c, b)
        out.append({"shift": s, "book": b, "int": r2(c.I + c.O + gi + go), "pen": r2(c.F + c.C + gf)})
    return out

def normalize(case):
    c = Calc(); c.case = case
    c.bank = {**BANK, **(case.get("plaintiff") or {})}
    ln, st = case["loan"], case["status"]; c.loan, c.st = ln, st
    c.gs = case.get("guarantors") or []; c.col = case.get("collateral")
    for p in [case["borrower"], *c.gs, case.get("agent") or {}]:      # 由身份证号补全性别/出生日期
        if p.get("id_no") and p.get("kind", "自然人") == "自然人":
            ok, b, sex, _ = id_check(p["id_no"])
            if b and not p.get("birth"): p["birth"] = b.isoformat()
            if sex and not p.get("gender"): p["gender"] = sex
    c.cutoff = D(st["cutoff"]); c.end = D(ln["end"]); c.start = D(ln["start"])
    c.rate = float(ln["rate"]); c.uplift = float(ln.get("penalty_uplift", 0.5))
    c.P = float(st["principal"])
    c.F = float(st.get("penalty", 0) or 0); c.O = float(st.get("overdue_interest", 0) or 0)
    c.C = float(st.get("compound_interest", 0) or 0); c.X = float(st.get("other_fees", 0) or 0)
    c.I_due = float(st.get("interest_due", 0) or 0)
    # 系统逾期本金（截图时点）与其后原计划到期本金：罚息只对逾期本金计收；逾期本金不再计正常利息
    c.S = c.cutoff
    c.upcoming = sorted((D(x["due"]), float(x["amount"])) for x in (st.get("upcoming_items") or []) if x.get("due"))
    if st.get("overdue_principal") is not None: c.OP_S = float(st["overdue_principal"])
    elif st.get("overdue_items"): c.OP_S = sum(float(i["amount"]) for i in st["overdue_items"] if D(i["due"]) < c.cutoff)
    else: c.OP_S = c.P if c.cutoff >= c.end else 0.0
    acc = st.get("interest_accrued")
    c.settled = D(st.get("interest_settled_through"))           # 上一结息日（其前利息已还或已转欠息/逾期利息）
    c.I_acc_suggest = 0.0; c.covered = D(st.get("interest_paid_through"))
    flat = ln.get("repay_method", "").startswith("按月付息") and not float(st.get("paid_principal", 0) or 0)
    if flat and float(st.get("paid_interest", 0) or 0) > 0:   # 本金未动：由已还利息反推结息截止日
        c.covered = c.start + timedelta(days=round(float(st["paid_interest"]) / (float(ln["amount"]) * c.rate / 360)))
    if c.settled and c.settled < c.cutoff and c.cutoff <= c.end:
        c.I_acc_suggest = r2(act360(c.P - c.OP_S, c.rate, c.settled, c.cutoff))
    elif flat and c.covered and c.covered < c.cutoff and not c.I_due and not c.O:   # 有欠息/逾期利息时须给结息日或系统数，避免重复
        c.I_acc_suggest = r2(act360(c.P, c.rate, c.covered, c.cutoff))
    if acc is None: acc = c.I_acc_suggest if st.get("include_accrued_interest", True) else 0.0
    c.I_acc = float(acc or 0); c.I = r2(c.I_due + c.I_acc)
    c.od_days = int(st.get("overdue_days", 0) or 0)
    # 案例一：当前已有罚息且客户要求减免 → 诉调前先减免一次（起诉金额＝系统金额），约期办理时再减免诉调期间罚息
    pw = case.get("penalty_prewaiver") or {}
    c.pw = bool(pw.get("enabled")); c.pw_done = bool(pw.get("done")); c.pw_amt = 0.0; c.pw_daily = 0.0; c.snap = None
    c.pw_date = D(pw.get("date")); c.pw_settled = bool(pw.get("settled_overdue"))
    c.pw_restore = pw.get("restore_on_default", True) is not False; c.pw_disclose = pw.get("disclose", True) is not False
    if c.pw and not c.pw_done:      # status 为减免前截图：推算减免额，并把起诉基准日滚到减免入账日（预估稿）
        W = max(c.pw_date or c.cutoff, c.cutoff); c.pw_date = W
        gi, go, gf = sys_accrue(c, c.cutoff, W)
        c.snap = {"date": c.cutoff, "F": c.F, "O": c.O, "I": c.I, "OP": c.OP_S, "od": c.od_days, "accr": gf}
        c.pw_amt = r2(c.F + gf); c.pw_daily = op_at(c, W) * c.rate * c.uplift / 360
        cross = sorted({edate(c.settled, k) for k in range(1, 400) if c.settled and c.cutoff < edate(c.settled, k) <= W} | ({c.end} if c.cutoff < c.end <= W else set()))
        if cross:   # 区间内经过结息日：此前应计利息未付即转逾期利息
            gi1, gi2 = sys_accrue(c, c.cutoff, cross[-1])[0], sys_accrue(c, cross[-1], W)[0]
            c.O = r2(c.O + c.I_acc + gi1 + go); c.I_acc = gi2
        else:
            c.O = r2(c.O + go); c.I_acc = r2(c.I_acc + gi)
        c.I = r2(c.I_due + c.I_acc); c.F = 0.0
        if c.I_acc_suggest: c.I_acc_suggest = c.I_acc
        if c.od_days > 0 and (op_at(c, W) > 0 or c.O > 0): c.od_days += (W - c.cutoff).days
        c.cutoff = W
    elif c.pw:                       # 已入账：status 为减免后截图，amount 为实际减免额
        c.pw_amt = r2(float(pw.get("amount") or 0))
    c.T = r2(c.P + c.I + c.F + c.O + c.C + c.X)
    c.fee_full, c.fee_half = court_fee(c.T)
    c.matured = c.cutoff >= c.end
    acc_ = st.get("acceleration") or {}
    c.accelerated = bool(acc_.get("date")) and not c.matured
    c.accel_date = D(acc_.get("date")); c.accel_basis = acc_.get("basis", "合同约定"); c.accel_clause = acc_.get("clause", "")
    c.statement_date = D(st.get("inability_statement_date"))
    c.stage ="逾期前" if c.od_days <= 0 else ("逾期1—89天" if c.od_days < 90 else "不良90+")
    c.stage_clause = {"逾期前": "手册第（十四）项", "逾期1—89天": "手册第（十五）项", "不良90+": "手册第（十八）项"}[c.stage]
    pl = case.get("plan") or {}; c.plan = pl
    c.paydown = float(pl.get("paydown", 0) or 0); c.newP = r2(c.P - c.paydown)
    c.book = D(pl.get("start")) if pl else None
    c.gap_int, c.gap_o, c.gap_f = gap_parts(c, c.book) if c.book else (0.0, 0.0, 0.0)
    c.int_items = r2(c.I + c.O + c.gap_int + c.gap_o)            # 约期办理日系统应收利息类（利息＋逾期利息）
    c.pen_items = r2(c.F + c.C + c.gap_f)                         # 约期办理日系统罚息类（罚息＋复利）
    w = pl.get("waive") or {}; deferred = pl.get("interest_mode") == "deferred"
    c.w_int, c.w_pen = bool(pl) and w.get("interest", True), bool(pl) and w.get("penalty", True)
    c.waive_int = c.int_items if c.w_int else 0.0
    c.waive_pen = c.pen_items if c.w_pen else 0.0
    settle = bool(pl.get("settle_interest_at_booking")) and not c.w_int          # 约期办理当日结清利息类
    c.carry = c.int_items if (pl and not c.w_int and not settle and pl.get("carry_overdue_interest", deferred)) else 0.0
    c.collect_int = c.int_items if (pl and settle) else 0.0
    c.waive_total = r2(c.waive_int + c.waive_pen)                                  # 约期办理时减免（案例一为第二次）
    c.waive_all = r2(c.waive_total + c.pw_amt)                                     # 含诉调前第一次减免
    c.file_date = D((case.get("meta") or {}).get("file_date")) or date.today()
    c.court = (case.get("meta") or {}).get("court", "南昌市红谷滩区人民法院")
    c.mode = (case.get("meta") or {}).get("mode", "诉讼调解")
    c.trigger = c.accel_date if c.accelerated else (c.end if c.matured else None)
    return c

# ---------------- 合规与一致性校验 ----------------
def run_checks(c, rows, ec):
    out = []; add = lambda lv, item, msg, basis="": out.append((lv, item, msg, basis))
    st, ln, pl = c.st, c.loan, c.plan
    if st.get("negative_list"): add("阻断", "负面清单", "命中：" + "、".join(st["negative_list"]) + "，不适用诉调减免，转依法清收", "手册第（四）项")
    if st.get("transferred_to_special_assets"): add("阻断", "特资移交", "已移交特殊资产经营部（含180天内提前移交），按特资制度办理", "手册第（五）项")
    if st.get("written_off"): add("阻断", "已核销", "已核销贷款不走系统约期，按第七部分/特资约定分期办理", "手册第（二十四）项")
    if st.get("related_party"): add("警示", "关联方", "本行关联方不得适用减免", "手册第（四）项")
    add("提示", "所处阶段", f"逾期{c.od_days}天 → {c.stage}，适用{c.stage_clause}；以方案提报日实际逾期天数为准", "手册第（二）项")
    installment = any(k in ln.get("repay_method", "") for k in ("等额", "分期"))
    if not c.matured:
        if c.od_days <= 0 and not c.statement_date: add("阻断", "未到期未逾期", "借据未到期且未逾期：须先取得客户签字按手印的《到期无法还款说明》", "约期还款操作指引")
        if c.od_days > 0 and not c.statement_date: add("提示", "无法还款说明", "借据未到期：按约期还款操作指引仍须收集客户签字按手印的《到期无法还款说明》", "约期还款操作指引")
        if not c.accelerated: add("阻断", "加速到期", "贷款未到期却请求立即清偿全部本金：须写明宣布提前到期（合同条款/民法典第五百七十八条），并在要素式第3项勾选“提前还款（加速到期）”", "民法典第578条")
        else: add("通过", "加速到期", f"已于{cn(c.accel_date)}宣布提前到期（{c.accel_basis}{('，' + c.accel_clause) if c.accel_clause else ''}）")
    # 金额勾稽
    if st.get("total") is not None and abs(float(st["total"]) - c.T) > 0.01: add("阻断", "合计勾稽", f"录入合计{yuan(st['total'])}≠分项之和{yuan(c.T)}")
    F0, O0, d0 = (c.snap["F"], c.snap["O"], c.snap["date"]) if c.snap else (c.F, c.O, c.cutoff)   # 案例一预估稿：按减免前截图复核
    flat = ln.get("repay_method", "").startswith("按月付息") and not float(st.get("paid_principal", 0) or 0)
    if F0 and flat and d0 >= c.end and not c.C and not st.get("overdue_items"):
        expF = r2(act360(c.P, c.rate * c.uplift, c.end, d0)); okF = abs(expF - F0) <= 1
        add("通过" if okF else "提示", "罚息复核", f"本金{cn(c.end)}到期后，逾期本金{yuan(c.P)}×{pct(c.rate)}×{pct(c.uplift)}×{(d0 - c.end).days}/360={yuan(expF)}；系统罚息{yuan(F0)}" +
            ("" if okF else "，差异须查明部分还款、复利或系统已作提前到期处理"), "系统口径（欠息不计罚息）")
    elif F0 and O0 and not c.C and d0 >= c.end:
        ratio = F0 / O0
        add("通过" if abs(F0 - O0 * c.uplift) <= 1 else "提示", "罚息/逾期利息",
            f"罚息÷逾期利息={ratio:.4f}（本金逾期后系统口径应≈{c.uplift}：逾期利息按约定利率、罚息按上浮部分计）", "丁辉案系统数反推")
    if O0 and not F0 and d0 < c.end and not c.OP_S:
        add("提示", "逾期利息口径", f"本金未到期：系统“逾期利息”{yuan(O0)}为已到结息日未付的利息，不计罚息；本金到期后逾期本金才开始计罚息", "案例二系统口径")
    if st.get("overdue_items"):
        eo, ef = overdue_split(st["overdue_items"], c.rate, d0, c.uplift)
        add("通过" if abs(eo - O0) <= 1 and abs(ef - F0) <= 1 else "提示", "罚息复算", f"按逾期明细复算：逾期利息{yuan(eo)}、罚息{yuan(ef)}；系统数：逾期利息{yuan(O0)}、罚息{yuan(F0)}（差异>1元须查明部分还款/复利）")
    base = c.settled or c.covered
    span = f"{cn(base + timedelta(1))}至{cn(c.cutoff)}" if base else "上一结息日次日至基准日"
    if c.I_acc_suggest and c.I_acc == 0:
        add("警示", "应计未结利息", f"{span}应计未结利息{yuan(c.I_acc_suggest)}未列入诉请：该段既不在“暂计至基准日”的利息数内，也不在“自基准日次日起”的口径内，调解确认后即流失", "ACT/360")
    elif c.I_acc: add("提示", "应计未结利息", f"利息{yuan(c.I)}=已结欠息{yuan(c.I_due)}+应计未结{yuan(c.I_acc)}（{span}）", "ACT/360")
    if st.get("paid_interest") and st.get("interest_paid_through") and float(st.get("paid_principal", 0) or 0) == 0 and ln.get("repay_method", "").startswith("按月付息"):
        exp = r2(act360(float(ln["amount"]), c.rate, c.start, st["interest_paid_through"]))
        add("通过" if abs(exp - float(st["paid_interest"])) <= 1 else "警示", "已还利息勾稽",
            f"已还利息{yuan(st['paid_interest'])}按ACT/360对应结息至{cn(c.covered)}；填报“还息至{cn(st['interest_paid_through'])}”对应应还{yuan(exp)}，两者须一致")
    tot_rate = c.rate * (1 + c.uplift)
    add("通过" if tot_rate <= POLICY["cap"] else "警示", "24%上限", f"罚息年化{pct(tot_rate)}{'≤' if tot_rate <= POLICY['cap'] else '>'}24%（调解书惯例：利息罚息总额以年利率24%为限）", "法发〔2017〕22号第二条")
    if st.get("other_litigation"):
        cl = c.case.get("claims") or {}
        add("通过" if (cl.get("preservation") or cl.get("pre_preservation")) else "警示", "他案诉讼/冻结",
            f"{st['other_litigation']}：建议起诉时同步申请诉讼财产保全（或已诉前保全），锁定受偿顺位；要素式“申请诉讼保全”相应勾选", "民事诉讼法财产保全规定")
    if c.pw:   # 案例一：罚息两次减免
        nxt = c.cutoff + timedelta(1); lo, hi = map(D, POLICY["window"])
        if not c.pw_done:
            sn = c.snap
            if c.pw_amt > 0:
                add("阻断", "罚息减免未入账", f"第一次（诉调前）罚息减免拟于{cn(c.pw_date)}入账，测算{yuan(c.pw_amt)}（截至{cn(sn['date'])}系统罚息{yuan(sn['F'])}＋至入账日新增{yuan(sn['accr'])}，每推迟1天增加{yuan(c.pw_daily)}），《罚息减免申请（第一次·诉调前）》可先报批。"
                    f"起诉状、调解条款为按减免后推算的预估稿，不得提交：入账后取带当日时间水印的系统截图，更新 status（罚息为0或入账后新增数）、penalty_prewaiver.done=true、amount=实际减免额后重跑", "8.4请示二（一）；手册第（二十八）项")
            else: add("警示", "诉调前减免", "截图时系统无罚息，无需诉调前减免；删除 penalty_prewaiver，按约期办理时一次减免处理（案例二做法）")
        elif c.pw_amt <= 0:
            add("阻断", "第一次减免金额", "penalty_prewaiver.done=true 但未填实际减免金额 amount（取系统减免流水）")
        elif c.pw_date and c.cutoff < c.pw_date:
            add("阻断", "截图时点", f"基准日{cn(c.cutoff)}早于第一次减免入账日{cn(c.pw_date)}：done=true 时 status 须取减免入账后的系统截图")
        elif c.F >= 0.5 * c.pw_amt:
            add("警示", "截图时点", f"减免后截图仍有罚息{yuan(c.F)}（第一次减免额{yuan(c.pw_amt)}）：核对 status 是否误填减免前截图数")
        else:
            add("通过", "起诉金额＝系统金额", f"第一次减免{yuan(c.pw_amt)}已于{cn(c.pw_date)}入账；起诉状罚息{yuan(c.F)}取减免后系统截图数", "案例一")
            if c.F: add("提示", "减免后新增罚息", f"减免入账后至截图日系统新增罚息{yuan(c.F)}：诉请照列，约期办理时并入第二次减免")
        o_chk, op_chk = (c.snap["O"], c.snap["OP"]) if c.snap else (c.O, op_at(c, c.cutoff))
        if c.pw_settled:
            if o_chk > 0 or op_chk > 0:
                add("警示", "减免前提", f"已标注结清当前逾期本金及利息，但截图仍有逾期本金{yuan(op_chk)}、逾期利息{yuan(o_chk)}，与“结清是减免的前提”不符；按结清后的系统截图填报", "8.4请示二（一）1；手册第（十六）项")
            else:
                add("通过", "减免前提", "已结清当前逾期本金及利息，诉调前罚息减免符合“结清是减免的前提”；随件附结清凭证、罚息试算单、减免测算表", "8.4请示二（一）1；手册第（十六）（十九）（三十二）项")
        else:
            add("警示", "减免前提", "未结清当前逾期本金及利息：诉调前减免是在诉调结论形成前先行减免，与“结清是减免的前提，不得先行减免、后行收款”及“附条件暂缓收取”不一致。"
                "须在审批中单列理由（客户罚息诉求、起诉金额与系统一致）和控制措施（诉调承诺书、调解书违约恢复条款）；不要求起诉金额与系统一致的，可改为约期办理时一次性减免", "8.4请示二（一）1；手册第（十六）（十九）（二十三）项")
        if c.pw_amt > 0:
            if c.pw_restore:
                add("提示", "违约恢复", f"调解条款第三、四项载明：已减免罚息{yuan(c.pw_amt)}以全面履约为条件，违约时恢复主张并一并申请执行；诉调承诺书同步载明。该条款超出诉讼请求，以法院准许为准", "手册第（三十五）项")
            else:
                add("警示", "违约恢复", "调解书未约定违约时恢复已减免的诉调前罚息：该部分成为无条件减免，违约后无法追回", "手册第（二十三）（三十五）项")
            if c.pw_date and not (lo <= c.pw_date <= hi):
                add("警示", "政策时效", f"第一次减免日{cn(c.pw_date)}不在减免政策适用期{cn(lo)}—{cn(hi)}内，须确认政策是否延续", "手册第（三）项")
        if not pl or not c.w_pen:
            add("警示", "第二次减免", "未设置约期办理时减免罚息（plan.waive.penalty=false）：诉调期间新增罚息将使约期办理时系统金额≠调解书金额")
        elif c.book and c.book > c.cutoff:
            add("警示", "第二次减免", f"{cn(nxt)}至约期办理日系统逾期本金继续计收罚息，测算{yuan(c.pen_items)}，每推迟1天增加{yuan(op_at(c, c.book) * c.rate * c.uplift / 360)}：约期办理时按调解书第三项申请第二次减免（工具已生成申请草稿），两次合计{yuan(c.pw_amt + c.pen_items)}", "手册第（十五）（二十三）（二十八）项")
    # 时效、保证期间、主体
    first_due = D(st.get("overdue_since")) or c.trigger
    if first_due:
        lim = add_years(first_due, 3)
        add("通过" if c.file_date <= lim else "阻断", "诉讼时效", f"自{cn(first_due)}起算，届满日{cn(lim)}", "民法典第188条")
    for i, g in enumerate(c.gs, 2):
        nm = g["name"]
        if c.trigger:
            gend = add_years(c.trigger, 3)
            add("通过" if c.file_date <= gend else "阻断", f"保证期间-{nm}", f"主债务履行期届满/提前到期日{cn(c.trigger)}起三年，至{cn(gend)}", "民法典第692条")
        else: add("阻断", f"保证期间-{nm}", "主债务未到期且未宣布提前到期，保证责任尚未触发", "保证合同第六条")
        if g.get("kind", "自然人") == "自然人" and g.get("birth"):
            sd = D((c.case.get("guarantee") or {}).get("sign_date") or ln["sign_date"]); age = sd.year - D(g["birth"]).year - ((sd.month, sd.day) < (D(g["birth"]).month, D(g["birth"]).day))
            add("通过" if age >= 18 else "阻断", f"保证人行为能力-{nm}", f"签约时{age}周岁")
        if g.get("capacity_issue"):
            add("警示", f"保证人现状-{nm}", f"{g['capacity_issue']}：须核实其当前民事行为能力；如已丧失或受限，由监护人（法定代理人）代为参加调解、签署调解协议和担保确认文件；保证人无代偿能力的，考虑由经营主体追加保证或以存货、应收账款质押增信", "民法典第21—23条；手册第（三十四）项")
        if g.get("guarantee_type", "连带责任保证") == "一般保证": add("警示", f"一般保证-{nm}", "一般保证人享有先诉抗辩权，诉请应限定为“强制执行后仍不能履行的部分”")
    for p in [c.case["borrower"], *c.gs, c.case.get("agent") or {}]:
        if p.get("kind", "自然人") == "自然人" and p.get("id_no"):
            ok, b, sex, why = id_check(p["id_no"])
            bad = (not ok) or (p.get("birth") and b and D(p["birth"]) != b) or (p.get("gender") and sex and p["gender"] != sex)
            add("阻断" if bad else "通过", f"身份证-{p.get('name','')}", "号码校验位/出生日期/性别一致" if not bad else f"校验失败：{why or '出生日期或性别与号码不符'}")
        elif p.get("kind", "自然人") == "自然人" and p.get("name") and p is not (c.case.get("agent") or {}):
            add("阻断", f"身份证-{p.get('name','')}", "公民身份号码未填")
        if p.get("kind") == "法人" and p.get("uscc") and not uscc_check(p["uscc"]): add("阻断", f"信用代码-{p.get('name','')}", "统一社会信用代码校验位错误")
    if not uscc_check(c.bank["uscc"]): add("阻断", "原告信用代码", "统一社会信用代码校验位错误")
    add("提示", "诉讼费", f"标的{yuan(c.T)}：受理费{yuan(c.fee_full)}，调解/简易减半{yuan(c.fee_half)}；“人民调解+司法确认”模式不收费；以法院核定为准", "诉讼费用交纳办法第13、15、16条")
    # 约期方案
    if pl:
        r = float(pl.get("rate", 0)); n = int(pl.get("periods", 0))
        if r < POLICY["rate_floor"] - 1e-9:
            add("警示" if pl.get("below_floor_route") else "阻断", "利率下限", f"约期利率{pct(r)}<4%：原则不得执行；确需突破只能走低于最低指导价审批路径（业务部门发起→管理部门审核→财务部→分管行领导审定），且须在调解签约前完成", "手册第（十二）（十四）项")
        else: add("通过", "利率下限", f"约期利率{pct(r)}≥4%")
        cut = c.rate - r; ratio = c.paydown / c.P if c.P else 0
        cap = next((v for th, v in POLICY["tiers"] if ratio >= th - 1e-12), 0.0)
        if cut > 1e-9: add("通过" if cut <= cap + 1e-9 else ("警示" if pl.get("tier_override") else "阻断"), "降价分档", f"即期压降{ratio:.2%}→最高下调{pct(cap)}；实际下调{pct(cut)}（{pct(c.rate)}→{pct(r)}）" + (f"；已注明突破审批：{pl['tier_override']}" if pl.get("tier_override") and cut > cap + 1e-9 else ""), "手册第（十七）（二十五）项；8.4请示二（四）")
        else: add("通过", "降价分档", "未下调利率")
        if n > POLICY["max_periods"]: add("阻断", "约期期限", f"{n}期>60期（系统约期最长五年）", "手册第（二十六）项")
        elif n > POLICY["normal_periods"]: add("提示", "约期期限", f"{n}期>一般3年，须在审批中说明理由", "手册第（二十六）项")
        else: add("通过", "约期期限", f"{n}期")
        sp = sum(x["prin"] for x in rows)
        add("通过" if abs(sp - c.newP) < 0.005 else "阻断", "本金合计", f"还款计划本金合计{yuan(sp)}，约期本金{yuan(c.newP)}")
        if any(x["prin"] < 0 for x in rows): add("阻断", "本金分配", "存在负数期供")
        if pl.get("interest_mode") == "deferred":
            add("警示", "利息后置", "系统按期计息，未付月息逐期转为“逾期利息”（不计罚息），征信与分类按逾期反映；调解书须写明“各期仅付本金不视为违约、利息于末期一并支付”，并先与运营确认约期能否按此录入", "约期还款操作指引；案例二")
        if c.book and c.book > c.cutoff:
            daily_i, daily_f = c.P * c.rate / 360, op_at(c, c.book) * c.rate * c.uplift / 360
            simple = c.cutoff >= c.end or case2_gap(c)
            parts = (f"到期前合同利息{yuan(c.gap_int)}＋到期后逾期利息{yuan(c.gap_o)}" if simple else f"未逾期本金合同利息{yuan(c.gap_int)}＋逾期本金逾期利息{yuan(c.gap_o)}")
            note = "；分期还款：基准日后新到期的期供未录入 status.upcoming_items，罚息按基准日逾期本金测算，可能偏低" if (installment and not c.upcoming and c.cutoff < c.end) else ""
            add("提示", "约期办理日应收利息", f"预计{cn(c.book)}办理约期时，系统应收利息类{yuan(c.int_items)}（基准日利息{yuan(c.I)}＋逾期利息{yuan(c.O)}＋{parts}）；每晚1天约增{yuan(daily_i)}{note}", "ACT/360")
            if c.gap_f and not (c.pw and c.w_pen):      # 案例一由“第二次减免”一项提示
                tail = "：调解书写明附条件暂缓收取，并另报罚息减免申请（工具已生成）" if c.w_pen else "：方案未减免罚息，须约定收取方式，否则约期办理时系统金额与调解书不一致"
                if case2_gap(c):
                    add("警示", "到期后罚息", f"本金{cn(c.end)}到期至约期办理日系统将产生罚息约{yuan(c.gap_f)}（每晚1天约增{yuan(daily_f)}）{tail}", "手册第（十五）（十八）（二十三）（二十八）项")
                else:
                    add("警示", "诉调期间罚息", f"{cn(c.cutoff + timedelta(1))}至约期办理日，系统逾期本金继续计收罚息约{yuan(c.gap_f)}（每晚1天约增{yuan(daily_f)}）{tail}", "手册第（十五）（十八）（二十三）（二十八）项")
            if 0 < c.od_days < 90 and c.od_days + (c.book - c.cutoff).days >= 90:
                d90 = c.cutoff + timedelta(days=90 - c.od_days)
                add("警示", "不良迁徙", f"基准日逾期{c.od_days}天，预计{cn(d90)}逾期满90天，早于约期办理日{cn(c.book)}：届时迁徙为不良（至少次级），约期后保持原分类、观察期内满足条件方可上调关注；可选人民调解+司法确认压缩周期，或先行收回逾期款项", "金融资产风险分类办法；8.4请示二（一）2")
        if c.carry:
            last = rows[-1]; tot_int = sum(x["int"] for x in rows)
            add("提示", "后置利息敞口", f"末期应付{yuan(last['pay'])}＝本金{yuan(last['prin'])}＋约期利息{yuan(tot_int)}＋约期起始日前利息类{yuan(c.carry)}；后置利息合计占本金{(tot_int + c.carry) / c.newP:.1%}", "最大回收原则")
        if not c.w_int and not c.carry and not c.collect_int and c.int_items > float(pl.get("collected_at_signing", 0) or 0) + 0.01:
            add("警示", "欠息处理", f"利息类{yuan(c.int_items)}既未减免也未后置：须在约期办理时结清（plan.settle_interest_at_booking）或改为后置", "手册第（二十三）项")
        if c.collect_int: add("提示", "利息类结清", f"约期办理当日先收取利息类{yuan(c.collect_int)}（测算，以系统数为准），再录入约期；调解书第二项写明结清口径", "约期还款操作指引")
        if c.pen_items > 0.005 and not c.w_pen:
            add("警示", "罚息处理", f"约期办理日系统罚息类{yuan(c.pen_items)}既未减免也未约定收取：约期办理时系统金额与调解书不一致", "手册第（十五）（二十三）项")
        lo, hi = map(D, POLICY["window"]); sd = D(pl.get("start"))
        if c.waive_total and not (lo <= sd <= hi): add("警示", "政策时效", f"约期起始日{cn(sd)}不在减免政策适用期{cn(lo)}—{cn(hi)}内，须确认政策是否延续", "手册第（三）项")
        if c.waive_total: add("提示", "附条件减免", f"拟暂缓收取利息类{yuan(c.waive_int)}、罚息类{yuan(c.waive_pen)}" + (f"（另诉调前第一次减免罚息{yuan(c.pw_amt)}，违约恢复）" if (c.pw and c.pw_amt) else "") + "：全面履约后方予免除，不得先减免后收款；违约则恢复计收", "手册第（二十三）（三十五）项")
        if c.waive_int and c.od_days >= 90: add("警示", "保全会", "不良贷款减免利息（含挂息）可能涉及90天以上利息，建议提交保全会审批", "手册第（二十九）项")
        cls = st.get("classification", "")
        migr = bool(c.book) and 0 < c.od_days < 90 and c.od_days + (c.book - c.cutoff).days >= 90
        tgt = "次级" if (migr and cls in ("正常", "关注", "")) else ("关注" if cls in ("正常", "关注", "") else cls)
        add("提示", "约期后五级分类", f"重组前{cls or '未填'}{'（办理日前逾期满90天，按不良）' if migr else ''}→系统录入“{tgt}”并起算观察期（≥1年且≥2个还款期）；不良类观察期内满足第十四条方可上调关注，约期指引“五级分类：关注”对不良户不适用；分类不得写入调解协议", "金融资产风险分类办法第20—22条；手册第（八）（三十三）项")
        if c.gs:
            gend = add_years(rows[-1]["due"], 3)
            add("提示", "担保延续", f"全部保证人须参加调解并重新签署担保确认文件；系统担保终止日改为{cn(gend)}（约期到期日+3年）", "手册第（三十四）项；约期指引")
        if not ec["recov"]: add("警示", "清收基准参数", "方案B未填押品/保证人代偿或其他资产回收（econ.guarantor_recovery 等），经济性结论不可靠，须按资产核查结果填报")
        add("通过" if ec["pass"] else "阻断", "经济性测算", f"方案A {yuan(ec['A'])} vs 方案B {yuan(ec['B'])}，增量{yuan(ec['delta'])}", "经济性测算模板V1.0")
        add("提示", "审批前置", "方案未经审批，不得向客户承诺利率、期限和减免金额", "手册第（六）项")
    if c.stage == "逾期前" and c.od_days <= 0:
        add("提示", "替代路径", "逾期前且经营正常的，先评估无还本续贷/线上降额续贷（可保持正常类）；诉调重组将认定为重组资产", "手册第（十三）项")
    return out

# ---------------- 文书内容 ----------------
def eth(p):
    e = p.get("ethnicity", "汉") or "汉"
    return e if e.endswith("族") else e + "族"

def party_lines(p, label):
    if p.get("kind") == "法人":
        return [f"{label}：{p['name']}（{p.get('role','')}），住所地{p.get('address','')}，统一社会信用代码：{p.get('uscc','')}。",
                f"法定代表人：{p.get('legal_rep','')}，该公司{p.get('legal_rep_title','')}。"]
    bits = [f"{label}：{p['name']}（{p.get('role','')}）", p.get("gender", ""), f"{cn(p['birth'])}生" if p.get("birth") else "", eth(p),
            f"住{p.get('address','')}", f"公民身份号码：{p.get('id_no','')}", f"联系电话：{p.get('phone','')}"]
    return ["，".join(b for b in bits if b) + "。"]

def articles(c):
    a = [509, 577] + ([578] if c.accel_basis.find("预期违约") >= 0 and c.accelerated else []) + [674, 675, 676]
    types = {g.get("guarantee_type", "连带责任保证") for g in c.gs}
    if c.gs: a += [681, 691]
    if "连带责任保证" in types: a += [688]
    if "一般保证" in types: a += [687]
    if any(g.get("max_amount") for g in c.gs): a += [690]
    if c.col: a += [394, 410]
    return "、".join(f"第{cn_int(x)}条" for x in sorted(set(a)))

def amount_phrase(c, note=""):
    s = f"贷款本金{yuan(c.P)}{note}、利息{yuan(c.I)}、罚息{yuan(c.F)}、逾期利息{yuan(c.O)}"
    if c.C: s += f"、复利{yuan(c.C)}"
    if c.X: s += f"、其他费用{yuan(c.X)}"
    return s + f"，以上合计{yuan(c.T)}"

def pw_note(c, paren=True):
    """案例一：起诉状、调解书披露诉调前已减免的罚息"""
    if not (c.pw and c.pw_disclose and c.pw_amt > 0): return ""
    how = "作附条件减免，以被告按调解协议履行为条件；" if c.pw_restore else "予以减免；"
    s = f"原告已于{cn(c.pw_date)}对截至该日的罚息{yuan(c.pw_amt)}{how}上述罚息为减免后数额"
    return f"（{s}）" if paren else s + "。"

def guar_label(c):
    return {g["name"]: ordinal(i) for i, g in enumerate(c.gs, 2)}

def claims(c):
    b = c.case["borrower"]["name"]; out = []
    note = f"（原告已依约宣布贷款于{cn(c.accel_date)}提前到期）" if c.accelerated else ""
    out.append(f"判令被告一{b}立即向原告偿还{amount_phrase(c, note)}（利息、罚息、逾期利息暂计算至{cn(c.cutoff)}，"
               f"自{cn(c.cutoff + timedelta(1))}起的利息、罚息、逾期利息按照《借款合同》约定的标准计算至实际清偿之日止）；")
    lab = guar_label(c)
    joint = [g for g in c.gs if g.get("guarantee_type", "连带责任保证") == "连带责任保证"]
    if joint:
        names = "、".join(f"{lab[g['name']]}{g['name']}" for g in joint)
        cap = "；".join(f"{g['name']}以最高债权额{yuan(g['max_amount'])}为限" for g in joint if g.get("max_amount"))
        out.append(f"判令{names}对被告一的上述第一项债务承担连带清偿责任{('（' + cap + '）') if cap else ''}；")
    for g in c.gs:
        if g.get("guarantee_type") == "一般保证":
            out.append(f"判令{lab[g['name']]}{g['name']}对被告一的上述第一项债务，在被告一的财产依法强制执行后仍不能履行的部分承担保证责任；")
    if c.col:
        out.append(f"判令原告对{c.col.get('owner_label','被告一')}{c.col.get('owner','')}名下{c.col.get('desc','')}（{c.col.get('cert','')}）折价或者以拍卖、变卖所得价款在上述第一项债务范围内享有优先受偿权；")
    cl = c.case.get("claims") or {}
    if cl.get("realization_costs"): out.append(f"判令被告共同承担原告为实现债权支出的{cl.get('costs_detail','费用')}；")
    who = "各被告共同" if (c.gs or c.col) else "被告一"
    out.append(f"本案案件受理费{('、保全费' if cl.get('preservation') else '')}由{who}承担。")
    return [f"{'一二三四五六七八九'[i]}、{t}" for i, t in enumerate(out)]

def default_text(c):
    st = c.st; parts = []
    if c.od_days > 0:
        what = "还款义务" if (c.matured or any(k in c.loan.get("repay_method", "") for k in ("等额", "分期"))) else "付息义务"
        parts.append(f"被告一自{cn(st.get('overdue_since'))}起未按约定履行{what}，截至{cn(c.cutoff)}已逾期{c.od_days}天，经原告多次催收仍未清偿。")
    if c.statement_date and not c.matured:
        parts.append(f"{cn(c.statement_date)}，被告一{'因资金周转困难' if c.od_days <= 0 else ''}向原告出具《到期无法还款说明》，明确表示无法按约定期限归还贷款本金。")
    return "".join(parts) or "贷款到期后，被告一未按约归还贷款本息。"

def accel_text(c):
    if not c.accelerated: return ""
    basis = "根据《中华人民共和国民法典》第五百七十八条规定" if "预期违约" in c.accel_basis else ""
    if c.accel_clause: basis = (basis + "及" if basis else "根据") + f"《借款合同》{c.accel_clause}约定"
    return f"{basis}，原告于{cn(c.accel_date)}宣布《借款合同》项下贷款提前到期，被告一应立即清偿全部贷款本息。"

def plain_lines(c):
    k, ln, g = c.case, c.loan, c.case.get("guarantee") or {}
    ag = k.get("agent") or {}; cl = ln.get("clauses", {})
    L = [("title", "民事起诉状"),
         ("p", f"原告：{c.bank['name']}，住所地{c.bank['address']}，统一社会信用代码：{c.bank['uscc']}。"),
         ("p", f"法定代表人：{c.bank['legal_rep']}，该公司{c.bank['legal_rep_title']}。")]
    if ag.get("name"):
        bits = [f"委托诉讼代理人：{ag['name']}", ag.get("gender", ""), f"{cn(ag['birth'])}生" if ag.get("birth") else "", eth(ag) if ag.get("ethnicity") else "",
                "系该公司员工", f"公民身份号码：{ag.get('id_no','')}", f"联系电话：{ag.get('phone','')}"]
        L += [("p", "，".join(x for x in bits if x) + "。"), ("p", f"委托代理权限：{ag.get('authority','特别授权')}。")]
    k["borrower"].setdefault("role", "借款人")
    for t in party_lines(k["borrower"], "被告一"): L.append(("p", t))
    for i, gg in enumerate(c.gs, 2):
        gg.setdefault("role", "保证人")
        for t in party_lines(gg, ordinal(i)): L.append(("p", t))
    L.append(("h", "诉讼请求"))
    L += [("p", t) for t in claims(c)]
    L.append(("h", "事实与理由"))
    gnames = "、".join(x["name"] for x in c.gs)
    L.append(("p", f"贷款人：{c.bank['name']}；借款人：{k['borrower']['name']}" + (f"；保证人：{gnames}。" if c.gs else "。")))
    L.append(("p", f"借款合同签订情况：{cn(ln['sign_date'])}，原告与被告一{k['borrower']['name']}签订编号为{ln['contract_no']}的{ln.get('contract_name','《江西裕民银行个人借款合同》')}（以下简称《借款合同》）。"))
    L.append(("p", f"贷款金额：{yuan(ln['amount'])}，原告已于{cn(ln.get('disburse_date', ln['start']))}足额发放{yuan(ln.get('disbursed', ln['amount']))}。（见借款借据/放款通知单）"))
    L.append(("p", f"贷款期限：自{cn(ln['start'])}起至{cn(ln['end'])}止。"))
    L.append(("p", f"约定还款方式：{ln.get('repay_method','按月付息，到期还本')}。（见《借款合同》{cl.get('repay','第一条')}）"))
    L.append(("p", f"贷款执行利率：{ln.get('rate_type','固定利率')}，年利率为{pct(c.rate)}。（见《借款合同》{cl.get('rate','第一条')}）"))
    L.append(("p", f"罚息计收标准：{ln.get('penalty_text', TXT['penalty'])}（见《借款合同》{cl.get('penalty','第八条第二款第五项')}）"))
    if ln.get("compound_text"): L.append(("p", f"复利计收标准：{ln['compound_text']}（见《借款合同》{cl.get('compound','')}）"))
    if c.gs:
        L.append(("p", f"担保合同签订情况：{cn(g.get('sign_date', ln['sign_date']))}，保证人{gnames}{'共同' if len(c.gs) > 1 else ''}与原告签订编号为{g.get('contract_no','')}的{g.get('contract_name','《江西裕民银行保证合同》')}（以下简称《保证合同》），为被告一在《借款合同》项下的全部债务提供保证担保。"))
        L.append(("p", f"保证范围：{g.get('scope', TXT['scope'])}"))
        L.append(("p", f"保证方式：{c.gs[0].get('guarantee_type','连带责任保证')}。"))
        L.append(("p", f"保证期间：{g.get('period','为主债务履行期届满之日起三年')}。"))
        if any(x.get("max_amount") for x in c.gs): L.append(("p", "最高额保证：" + "；".join(f"{x['name']}最高债权额{yuan(x['max_amount'])}" for x in c.gs if x.get("max_amount")) + "。"))
    if c.col: L.append(("p", f"抵押担保情况：{c.col.get('facts','')}"))
    st = c.st
    pp, pi = float(st.get("paid_principal", 0) or 0), float(st.get("paid_interest", 0) or 0)
    if pp or pi: L.append(("p", f"还款情况：被告一已归还本金{yuan(pp)}、利息{yuan(pi)}" + (f"，利息已结清至{cn(c.covered)}" if c.covered else "") + "。"))
    L.append(("p", f"违约情况：{default_text(c)}"))
    if c.accelerated: L.append(("p", f"提前到期：{accel_text(c)}"))
    L.append(("p", f"欠款情况：截至{cn(c.cutoff)}，被告一尚欠{amount_phrase(c)}{pw_note(c)}。（见逾期借据信息表）"))
    if c.gs: L.append(("p", f"保证责任：{'、'.join(guar_label(c)[x['name']] + x['name'] for x in c.gs)}作为保证人，应在保证范围内对被告一的上述债务承担保证责任。"))
    if (k.get("claims") or {}).get("realization_costs"):
        L.append(("p", f"实现债权费用约定：《借款合同》《保证合同》约定，借款人、保证人应承担贷款人为实现债权而实际发生的费用。原告主张{k['claims'].get('costs_detail','')}。"))
    who = "被告一未按约履行还款义务" if c.od_days > 0 or c.matured else "被告一明确表示到期不能归还借款"
    L.append(("p", f"原告认为，原告与被告签订的《借款合同》{'《保证合同》' if c.gs else ''}系各方真实意思表示，合法有效。原告已依约发放贷款，{who}，已构成违约" +
               ("；保证人应依约承担保证责任" if c.gs else "") + f"。为维护原告合法权益，依据《中华人民共和国民法典》{articles(c)}之规定，特诉至贵院，请依法判如所请。"))
    L += [("p0", "此致"), ("p0n", c.court), ("sign", f"具状人：{c.bank['name']}"), ("sign", cn(c.file_date)),
          ("note", f"附：1. 本起诉状副本{1 + len(c.gs)}份；2. 证据清单及证据材料。")]
    return L

def evidence(c):
    ev = ["原告营业执照、法定代表人身份证明书、授权委托书及委托诉讼代理人身份证明——证明原告主体资格及代理权限",
          "被告身份证复印件" + ("、营业执照" if any(g.get("kind") == "法人" for g in c.gs) else "") + "——证明被告主体资格",
          f"《借款合同》（{c.loan['contract_no']}）——证明借款关系及利率、罚息、还款方式、管辖等约定"]
    if c.gs: ev.append(f"《保证合同》（{(c.case.get('guarantee') or {}).get('contract_no','')}）——证明保证关系、保证范围、方式及期间")
    if c.col: ev.append("抵押合同及不动产登记证明——证明抵押权设立")
    ev.append("借款借据/放款通知单——证明原告已足额发放贷款")
    ev.append("逾期借据信息表、贷款交易明细及原还款计划（系统截图，带当日系统时间水印）——证明还款、欠款及逾期情况")
    if c.statement_date: ev.append("《到期无法还款说明》（客户签字按手印）——证明被告一明确表示到期不能还款")
    if c.accelerated: ev.append("提前到期通知书及送达凭证——证明原告已宣布贷款提前到期")
    return [f"{i}. {t}" for i, t in enumerate(ev, 1)]

def element_rows(c):
    k, ln, st = c.case, c.loan, c.st; ag = k.get("agent") or {}; g = k.get("guarantee") or {}; cl = ln.get("clauses", {})
    R = [("sec", "当事人信息"),
         ("row", "原告（法人、非法人组织）", f"名称：{c.bank['name']}\n住所地（主要办事机构所在地）：{c.bank['address']}\n注册地/登记地：{c.bank.get('reg_address', c.bank['address'])}\n"
          f"法定代表人/主要负责人：{c.bank['legal_rep']}    职务：{c.bank['legal_rep_title']}    联系电话：{c.bank.get('phone','')}\n统一社会信用代码：{c.bank['uscc']}\n"
          f"类型：有限责任公司□ 股份有限公司☑ 上市公司□ 其他企业法人□ 事业单位□ 社会团体□ 基金会□ 社会服务机构□ 机关法人□ 农村集体经济组织法人□ 城镇农村的合作经济组织法人□ 基层群众性自治组织法人□ 个人独资企业□ 合伙企业□ 不具有法人资格的专业服务机构□ 国有□（控股□ 参股□） 民营□"),
         ("row", "委托诉讼代理人", f"有{ck(ag.get('name'))}\n姓名：{ag.get('name','')}\n单位：{c.bank['name']}    职务：{ag.get('title','银行员工')}    联系电话：{ag.get('phone','')}\n"
          f"代理权限：一般授权{ck(ag.get('authority') == '一般授权')} 特别授权{ck(ag.get('authority', '特别授权') == '特别授权')}\n无{ck(not ag.get('name'))}"),
         ("row", "送达地址（所填信息除书面特别声明更改外，适用于案件一审、二审、再审所有后续程序）及收件人、电话",
          f"地址：{ag.get('service_address', c.bank['address'])}\n收件人：{ag.get('name','')}\n电话：{ag.get('phone','')}"),
         ("row", "是否接受电子送达", f"是☑  方式：短信{ag.get('phone','')}  微信□  传真□  邮箱□  其他□\n否□")]
    parties = [(k["borrower"], "被告一", "借款人")] + [(x, ordinal(i), x.get("role", "保证人")) for i, x in enumerate(c.gs, 2)]
    for p, lab, role in parties:
        if p.get("kind") == "法人":
            R.append(("row", f"{lab}（法人、非法人组织）", f"名称：{p['name']}（{role}）\n住所地（主要办事机构所在地）：{p.get('address','')}\n法定代表人/主要负责人：{p.get('legal_rep','')}    职务：{p.get('legal_rep_title','')}    联系电话：{p.get('phone','')}\n统一社会信用代码：{p.get('uscc','')}"))
        else:
            R.append(("row", f"{lab}（自然人）", f"姓名：{p['name']}（{role}）\n性别：男{ck(p.get('gender') == '男')} 女{ck(p.get('gender') == '女')}\n出生日期：{cn(p.get('birth'))}    民族：{eth(p)}\n"
                      f"工作单位：{p.get('work_unit','')}    职务：{p.get('job','')}    联系电话：{p.get('phone','')}\n住所地（户籍所在地）：{p.get('address','')}\n经常居住地：{p.get('residence','同上')}\n公民身份号码：{p.get('id_no','')}"))
    comp = f"、复利{yuan(c.C)}" if c.C else ""
    calc_way = (f"按《借款合同》约定，正常利息按年利率{pct(c.rate)}计算；逾期后按约定利率上浮{pct(c.uplift)}即年利率{pct(c.rate * (1 + c.uplift))}计收罚息（系统列示为逾期利息与罚息两项）；"
                f"日利率=年利率/360，按实际天数计息")
    cls = k.get("claims") or {}
    R += [("sec", "诉讼请求和依据"),
          ("row", "1.本金", f"截至{cn(c.cutoff)}止，尚欠本金{yuan(c.P)}（人民币，下同；如外币需特别注明）；"),
          ("row", "2.利息（复利、罚息）", f"截至{cn(c.cutoff)}止，欠利息{yuan(c.I)}、罚息{yuan(c.F)}、逾期利息{yuan(c.O)}{comp}。\n计算方式：{calc_way}。\n是否请求支付至实际清偿之日止：是☑ 否□"),
          ("row", "3.是否要求提前还款或解除合同", f"是{ck(c.accelerated)}  提前还款（加速到期）{ck(c.accelerated)} / 解除合同□\n否{ck(not c.accelerated)}"),
          ("row", "4.是否主张担保权利", (f"是☑\n内容：{g.get('liability_text', TXT['liability'])}（见《保证合同》{g.get('liability_clause','第六条')}）" if c.gs or c.col else "是□\n否☑")),
          ("row", "5.是否主张实现债权的费用", f"是{ck(cls.get('realization_costs'))}  明细：{cls.get('costs_detail','') if cls.get('realization_costs') else ''}\n否{ck(not cls.get('realization_costs'))}"),
          ("row", "6.其他请求", "本案案件受理费由" + ("各被告共同" if (c.gs or c.col) else "被告一") + "承担。"),
          ("row", "7.标的总额", f"{yuan(c.T)}（暂计至{cn(c.cutoff)}）"),
          ("row", "8.请求依据", f"合同约定：{ln['contract_no']}{ln.get('contract_name','《江西裕民银行个人借款合同》')}" + (f"；{g.get('contract_no','')}{g.get('contract_name','《江西裕民银行保证合同》')}" if c.gs else "") +
           f"\n法律规定：《中华人民共和国民法典》{articles(c)}"),
          ("sec", "约定管辖和诉讼保全"),
          ("row", "1.有无仲裁、法院管辖约定", f"有☑  合同条款及内容：《借款合同》{cl.get('dispute','第十一条')}：{ln.get('dispute_text', TXT['dispute'])}\n无□"),
          ("row", "2.是否申请财产保全措施", f"已经诉前保全：是{ck(cls.get('pre_preservation'))} 否{ck(not cls.get('pre_preservation'))}    保全法院：{cls.get('preservation_court','')}    保全时间：{cls.get('preservation_date','')}\n"
           f"申请诉讼保全：是{ck(cls.get('preservation'))} 否{ck(not cls.get('preservation'))}"),
          ("sec", "事实和理由"),
          ("row", "1.合同签订情况（名称、编号、签订时间、地点等）", f"{cn(ln['sign_date'])}，原告与被告一{k['borrower']['name']}签订编号为{ln['contract_no']}的{ln.get('contract_name','《江西裕民银行个人借款合同》')}" + (f"，签订地点：{ln['sign_place']}" if ln.get("sign_place") else "")),
          ("row", "2.签订主体", f"贷款人：{c.bank['name']}\n借款人：{k['borrower']['name']}"),
          ("row", "3.借款金额", f"约定：{yuan(ln['amount'])}\n实际发放：{yuan(ln.get('disbursed', ln['amount']))}"),
          ("row", "4.借款期限", f"是否到期：是{ck(c.matured)} 否{ck(not c.matured)}" + ("（已宣布提前到期）" if c.accelerated else "") + f"\n约定期限：{cn(ln['start'])}起至{cn(ln['end'])}止"),
          ("row", "5.借款利率", f"利率{pct(c.rate)}/年（合同条款：{cl.get('rate','第一条')}）\n逾期上浮☑ {pct(c.uplift)}（合同条款：{cl.get('penalty','第八条第二款第五项')}）  违约（挪用）利率上浮☑ {pct(float(ln.get('misuse_uplift', 1.0)))}（合同条款：{cl.get('penalty','第八条第二款第五项')}）\n"
           f"复利{ck(bool(c.C) or bool(ln.get('compound_text')))}（合同条款：{cl.get('compound','第  条')}）\n罚息（违约金）☑ {pct(c.rate * (1 + c.uplift))}/年（合同条款：{cl.get('penalty','第八条第二款第五项')}）"),
          ("row", "6.借款发放时间", f"{cn(ln.get('disburse_date', ln['start']))}，{yuan(ln.get('disbursed', ln['amount']))}。")]
    rm = ln.get("repay_method", "按月付息，到期还本")
    opts = [("等额本息", "等额本息" in rm), ("等额本金", "等额本金" in rm), ("到期一次性还本付息", "利随本清" in rm or "到期一次性还本付息" in rm),
            ("按月计息、到期一次性还本", "按月" in rm and "到期" in rm and "还本" in rm), ("按季计息、到期一次性还本", "按季" in rm), ("按年计息、到期一次性还本", "按年" in rm)]
    other = not any(f for _, f in opts)
    R.append(("row", "7.还款方式", "\n".join(f"{n}{ck(f)}" for n, f in opts) + f"\n其他{ck(other)}{rm if other else ''}"))
    pp, pi, pf = float(st.get("paid_principal", 0) or 0), float(st.get("paid_interest", 0) or 0), float(st.get("paid_penalty", 0) or 0)
    R.append(("row", "8.还款情况", f"已还本金{yuan(pp)}\n已还利息{yuan(pi)}、罚息{yuan(pf)}" + (f"，还息至{cn(c.covered)}" if c.covered else "")))
    R.append(("row", "9.是否存在逾期还款", (f"是☑  逾期时间：自{cn(st.get('overdue_since'))}起至{cn(c.cutoff)}已逾期{c.od_days}天\n否□" if c.od_days > 0 else "是□  逾期时间：\n否☑")))
    R.append(("row", "10.是否签订物的担保（抵押、质押）合同", f"是{ck(bool(c.col))}  签订时间：{(c.col or {}).get('sign_date','')}\n否{ck(not c.col)}"))
    R.append(("row", "11.担保人、担保物", f"担保人：{'、'.join(x['name'] for x in c.gs) or '无'}\n担保物：{(c.col or {}).get('desc','无')}"))
    mx = [x for x in c.gs if x.get("max_amount")]
    R.append(("row", "12.是否最高额担保（抵押、质押）", f"是{ck(bool(mx))}\n否{ck(not mx)}\n担保债权的确定时间：{g.get('determination_date','')}\n担保额度：{'、'.join(yuan(x['max_amount']) for x in mx)}"))
    R.append(("row", "13.是否办理抵押、质押登记", f"是{ck(bool(c.col))}  正式登记{ck(bool(c.col))}  预告登记□\n否{ck(not c.col)}"))
    if c.gs:
        main = f"保证人{'、'.join(x['name'] for x in c.gs)}{'共同' if len(c.gs) > 1 else ''}与原告签订编号为{g.get('contract_no','')}的{g.get('contract_name','《江西裕民银行保证合同》')}，自愿为被告一本次借款项下全部债务提供{c.gs[0].get('guarantee_type','连带责任保证')}。保证范围{g.get('scope', TXT['scope'])}保证期间{g.get('period','为主债务履行期届满之日起三年')}。"
        R.append(("row", "14.是否签订保证合同", f"是☑  签订时间：{cn(g.get('sign_date', ln['sign_date']))}    保证人：{'、'.join(x['name'] for x in c.gs)}\n主要内容：{main}\n否□"))
        gt = c.gs[0].get("guarantee_type", "连带责任保证")
        R.append(("row", "15.保证方式", f"一般保证{ck(gt == '一般保证')}\n连带责任保证{ck(gt == '连带责任保证')}"))
    else:
        R.append(("row", "14.是否签订保证合同", "是□\n否☑"))
        R.append(("row", "15.保证方式", "一般保证□\n连带责任保证□"))
    R.append(("row", "16.其他担保方式", "是□  形式：    签订时间：\n否☑"))
    extra = [x for x in [default_text(c), accel_text(c), pw_note(c, False)] if x]
    R.append(("row", "17.其他需要说明的内容（可另附页）", "\n".join(extra)))
    R.append(("row", "18.证据清单（可另附页）", "\n".join(evidence(c))))
    return R

def mediation_lines(c, rows):
    k, pl = c.case, c.plan; b = k["borrower"]["name"]; lab = guar_label(c)
    rest_from = rows[0]["due"]; last = rows[-1]["due"]; r = float(pl["rate"])
    deferred = pl.get("interest_mode") == "deferred"; lr = rows[-1]
    ym = lambda d: f"{d.year}年{d.month}月"
    nxt = c.cutoff + timedelta(1)
    s2 = ((f"被告一于签署调解协议时先行归还本金{yuan(c.paydown)}；" if c.paydown else "") +
          f"{'剩余本金' if c.paydown else '上述贷款本金'}{yuan(c.newP)}自{ym(rest_from)}起至{ym(last)}止分{len(rows)}期归还，各期应还本金及应还金额按附表执行（调解书只写还款月份，不写具体日期）。"
          f"自约期起始日（原告系统办理约期还款之日，预计{cn(pl['start'])}）起，以未还本金为基数按年利率{pct(r)}计收利息（日利率=年利率/360，按实际天数计算）")
    if deferred:
        s2 += (f"，约期期间利息不随各期本金支付，于最后一期（{ym(last)}）一并支付" +
               (f"；截至约期起始日的应付利息及逾期利息{yuan(c.carry)}（测算数）亦于最后一期一并支付" if c.carry else "") +
               f"。被告一按附表按期足额支付各期本金的，不因利息后置视为违约。最后一期应付合计{yuan(lr['pay'])}（本金{yuan(lr['prin'])}、约期利息{yuan(lr['int'])}" +
               (f"、约期起始日前利息及逾期利息{yuan(lr['carry'])}" if lr["carry"] else "") + "）。")
    else:
        s2 += "，随每期本金按月支付。"
    if c.collect_int:
        s2 += (f"被告一应于约期起始日结清截至约期起始日的利息及逾期利息（截至{cn(c.cutoff)}为{yuan(r2(c.I + c.O))}，此后按《借款合同》约定利率计算，"
               f"测算至预计约期起始日合计{yuan(c.collect_int)}，以原告系统数为准）。")
    s2 += "任何一期本金未足额支付的，逾期部分按约期利率上浮50%计收罚息。"
    pw_sent = ""
    if c.pw and c.pw_amt:
        pw_sent = (f"原告已于{cn(c.pw_date)}附条件减免的截至该日罚息{yuan(c.pw_amt)}，被告一全部履行完毕的，原告不再主张；未按约履行的，按第四项处理。" if c.pw_restore
                   else f"原告已于{cn(c.pw_date)}减免截至该日的罚息{yuan(c.pw_amt)}。")
    end_txt = "被告一按第二项约定全部履行完毕的，原、被告之间本案债权债务结清。"
    if c.w_int:
        s3 = (f"被告一按第二项约定按期足额履行完毕的，原告同意免除第一项所列利息{yuan(c.I)}、罚息{yuan(c.F)}、逾期利息{yuan(c.O)}" + (f"、复利{yuan(c.C)}" if c.C else "") +
              f"，以及自{cn(nxt)}起至约期起始日前一日按《借款合同》约定计收的利息、罚息、逾期利息（测算约{yuan(c.gap_int + c.gap_o + c.gap_f)}）；全部履行完毕前，上述款项暂缓收取，不予免除。" + pw_sent + end_txt)
    elif c.w_pen and (c.pen_items or c.pw_amt):
        parts = [f"基准日已有罚息{yuan(c.F)}"] if c.F else []
        if c.C: parts.append(f"复利{yuan(c.C)}")
        if c.gap_f:
            span = "本金到期日次日至约期起始日前一日" if case2_gap(c) else f"自{cn(nxt)}起至约期起始日前一日"
            parts.append(f"{span}系统产生的罚息约{yuan(c.gap_f)}（以系统实际产生数为准）")
        pre = (["含宣布提前到期后产生的部分"] if c.accelerated else []) + (["其中" + "、".join(parts)] if parts else [])
        s3 = (f"被告一按第二项约定按期足额履行完毕的，原告同意免除截至约期起始日按《借款合同》约定产生的全部罚息" + (f"（{'；'.join(pre)}）" if pre else "") +
              "；全部履行完毕前，上述罚息暂缓收取，不予免除。" + pw_sent + "利息及逾期利息不予减免，按第二项支付。" + end_txt)
    else:
        s3 = "本方案不涉及息费减免。"
    L = [("title", "诉调还款方案及调解协议条款（建议稿）"),
         ("p", f"案由：金融借款合同纠纷｜原告：{c.bank['name']}｜被告：{b}" + (("、" + "、".join(x['name'] for x in c.gs)) if c.gs else "") + f"｜调解方式：{c.mode}"),
         ("h", "一、债务确认"),
         ("p", f"各方一致确认：截至{cn(c.cutoff)}，被告一{b}尚欠原告{amount_phrase(c)}{pw_note(c)}；自{cn(nxt)}起至实际清偿之日止的利息、罚息、逾期利息按《借款合同》约定计算，"
               f"且总额不超过以本金{yuan(c.P)}为基数自{cn(nxt)}起按年利率24%计算至实际清偿之日之总额。"),
         ("h", "二、约期还款安排"), ("p", s2),
         ("h", "三、附条件暂缓收取与免除"), ("p", s3),
         ("h", "四、违约责任"),
         ("p", f"被告一任何一期未按第二项约定足额还款的，第三项免除条件不成就，剩余全部款项视为到期，原告有权就全部未还本金、第一项确认的利息、罚息、逾期利息，"
               + (f"原告于{cn(c.pw_date)}附条件减免的罚息{yuan(c.pw_amt)}，" if (c.pw and c.pw_restore and c.pw_amt) else "") +
               f"以及自{cn(nxt)}起按《借款合同》约定计算至实际清偿之日止的利息、罚息、逾期利息（总额以年利率24%为限），和案件受理费，一并向人民法院申请强制执行；"
               f"被告已付款项按实现债权的费用、利息、本金的顺序抵充（民法典第五百六十一条）。")]
    n = 5
    if c.gs:
        names = "、".join(f"{lab[x['name']]}{x['name']}" for x in c.gs)
        L += [("h", f"{'一二三四五六七八九'[n-1]}、担保责任"),
              ("p", f"{names}对被告一在本协议第一至第四项项下的全部债务承担连带清偿责任，保证期间延续至约期最后一期还款期限届满之日起三年；保证人承担责任后有权向被告一追偿。")]
        n += 1
    L += [("h", f"{'一二三四五六七八九'[n-1]}、案件受理费"),
          ("p", f"案件受理费{yuan(c.fee_half)}（减半收取）由原告预交；被告一按约全部履行的，原告放弃向被告主张；未按约履行的，原告有权一并申请执行。" if c.mode != "人民调解+司法确认" else "本案采用人民调解+司法确认方式，不产生案件受理费。")]
    n += 1
    notes = ["1. 五级分类、征信报送、内部考核等内容不得写入调解协议或任何承诺文本（手册第（八）项）。",
             "2. 系统约期：业务办理→贷后延续业务→约期还款；逾期利率浮动比填50；期限≤60；按附表逐期录入本金后点“还款计划校验”；影像上传民事调解书；担保合同“延期”至约期到期日+3年。",
             "3. 方案须先经审批再与客户签署；未经审批不得承诺利率、期限和减免金额（手册第（六）项）。"]
    if deferred: notes.append("4. 利息后置：末期利息为按预计约期办理日测算的固定数，办理日每推迟1天，系统应收利息约增" + yuan(c.P * c.rate / 360) + "；调解前与调解员、运营确认办理日或按测算表敏感性预留。")
    if c.gap_f:
        if case2_gap(c): notes.append(f"{len(notes) + 1}. 本金到期后至约期办理日的罚息（测算约{yuan(c.gap_f)}）另报《罚息减免申请》，于约期办理时入账。")
        else: notes.append(f"{len(notes) + 1}. {cn(nxt)}至约期办理日的罚息（测算约{yuan(c.gap_f)}）另报《罚息减免申请{'（第二次·诉调后）' if c.pw else ''}》，于约期办理时入账。")
    if c.collect_int: notes.append(f"{len(notes) + 1}. 约期办理当日先收取利息类（测算{yuan(c.collect_int)}，以系统数为准），再录入约期；每晚1天约增{yuan(c.P * c.rate / 360)}。")
    if c.pw and c.pw_amt:
        notes.append(f"{len(notes) + 1}. 罚息两次减免：第一次（诉调前）{'已于' if c.pw_done else '拟于'}{cn(c.pw_date)}减免截至该日罚息{yuan(c.pw_amt)}，起诉状罚息按减免后系统数列示（{yuan(c.F)}），起诉金额＝系统金额；"
                     f"第二次（诉调后）约期办理时按本协议第三项减免{cn(nxt)}至办理日罚息（测算{yuan(c.pen_items)}）。两次入账后，约期办理时系统应收与调解书一致。")
        notes.append(f"{len(notes) + 1}. 诉调承诺书须载明：诉调未达成或未按调解书履行的，恢复计收已减免罚息；第三、四项的违约恢复内容超出诉讼请求，以法院准许为准。")
    L += [("h", f"{'一二三四五六七八九'[n-1]}、其他"), ("p", "各方就本案无其他争议。"), ("h", "行内注意（不写入调解协议）")] + [("p", t) for t in notes] + [("table", rows)]
    return L

# ---------------- 渲染 ----------------
def _duty(c, d, op):
    installment = any(x in c.loan.get("repay_method", "") for x in ("等额", "分期"))
    return "还款" if (d >= c.end or installment or op) else "付息"

def _int_arrange(c, rows):
    deferred = c.plan.get("interest_mode") == "deferred"
    s = ("，利息后置于最后一期一并支付，末期应付" + yuan(rows[-1]['pay'])) if deferred else ""
    if c.collect_int: s += f"，约期办理当日结清此前利息及逾期利息（测算{yuan(c.collect_int)}）"
    elif c.carry and not deferred: s += f"，约期起始日前利息类{yuan(c.carry)}并入末期支付"
    return s

def waiver_lines(c, rows, sens, ec=None):
    """约期办理时的罚息（息费）减免申请；案例一为第二次（诉调后）"""
    k, ln, pl, st = c.case, c.loan, c.plan, c.st; b = k["borrower"]["name"]
    gs = "、".join(g["name"] for g in c.gs) or "无"; nxt = c.cutoff + timedelta(1)
    daily_f = op_at(c, c.book) * c.rate * c.uplift / 360 if c.book else 0.0
    worst = max(s["pen"] for s in sens) if sens else c.pen_items
    sens_txt = "；".join(f"{'提前' if s['shift'] < 0 else '推迟'}{abs(s['shift'])}天办理约{yuan(s['pen'])}" for s in sens if s["shift"])
    what = "息费" if c.w_int else "罚息"
    if case2_gap(c) and c.book and c.end < c.book:
        days = (c.book - c.end).days
        calc = (f"本笔贷款本金于{cn(c.end)}到期，民事调解书预计于到期后取得，约期预计于{cn(c.book)}办理。到期后至约期办理日共{days}天，逾期本金{yuan(c.P)}按约定利率上浮50%计收罚息："
                f"{yuan(c.P)}×{pct(c.rate)}×50%×{days}/360={yuan(c.gap_f)}")
    else:
        segs = pen_segments(c, c.cutoff, c.book)
        calc = (f"约期预计于{cn(c.book)}（取得民事调解书后）办理。" +
                (f"{cn(nxt)}至约期办理日，系统逾期本金继续按约定利率上浮{pct(c.uplift)}计收罚息：" + seg_text(c, segs) if segs else f"{cn(nxt)}至约期办理日系统无逾期本金，不产生罚息"))
    calc += ((f"；另基准日已有罚息{yuan(c.F)}" if c.F else "") + (f"、复利{yuan(c.C)}" if c.C else "") +
             f"，合计{yuan(c.pen_items)}。约期办理每推迟1天，罚息约增加{yuan(daily_f)}（{sens_txt}）。" +
             (f"另拟附条件减免利息类{yuan(c.waive_int)}（基准日利息{yuan(c.I)}、逾期利息{yuan(c.O)}、基准日至办理日利息{yuan(c.gap_int + c.gap_o)}）；不良贷款减免利息须提交保全会审批。" if c.w_int else ""))
    pw1 = (f"第一次（诉调前）罚息减免：{'已于' if c.pw_done else '拟于'}{cn(c.pw_date)}减免截至该日罚息{yuan(c.pw_amt)}（审批文号【待填】），起诉状罚息按减免后系统数列示。" if (c.pw and c.pw_amt) else "")
    basis = ("《惠裕贷风险化解政策操作手册（试行）》" + ("第（十八）项、" if c.stage == "不良90+" else "") + "第（十五）项：经诉调的，按诉调结论减免欠息（含挂息）、罚息；第（二十三）项：息费减免采用附条件暂缓收取方式约定，客户全面履约后方予免除；第（二十八）项：逐项说明适用条款、减免金额和测算过程。《关于零售经营贷款不良压降催收清收政策的请示》（8.4修订稿）二（四）。")
    if pw1: basis += f"本次为诉调结论（调解书第三项）项下的第二次罚息减免，与第一次合计{yuan(c.pw_amt + c.pen_items)}（测算）。"
    risk = ("1. 负面清单与特资移交状态已核查（【待填核查结论】）。2. 调解书约定罚息附条件暂缓收取，被告违约即恢复计收并申请强制执行。3. 全部保证人参加调解并重新签署担保确认文件（保证人行为能力须核实）。" +
            ("4. 利息及逾期利息不减免、" + ("约期办理当日结清。" if c.collect_int else "后置收取。") if not c.w_int else "4. 利息减免同样附条件暂缓收取。") + "5. 经济性测算：方案A与方案B比较见测算表。" +
            (f"6. 调解书第四项约定违约时恢复主张第一次已减免罚息{yuan(c.pw_amt)}。" if (pw1 and c.pw_restore) else ""))
    return [("title", f"关于{b}贷款诉调期间{what}减免的申请" + ("（第二次·诉调后）" if pw1 else "")),
            ("p0n", "【审批部门】："),
            ("h", "一、基本情况"),
            ("p", f"借款人{b}，借据金额{yuan(ln['amount'])}，余额{yuan(c.P)}，执行年利率{pct(c.rate)}，期限{cn(ln['start'])}至{cn(ln['end'])}，还款方式{ln.get('repay_method','按月付息，到期还本')}；保证人{gs}。"
                  f"借款人自{cn(st.get('overdue_since'))}起未按约{_duty(c, c.cutoff, c.OP_S)}，截至{cn(c.cutoff)}逾期{c.od_days}天，五级分类{st.get('classification','【待填】')}。截至{cn(c.cutoff)}，系统逾期利息{yuan(c.O)}、罚息{yuan(c.F)}。" + pw1),
            ("h", "二、诉调及约期方案"),
            ("p", f"拟以{c.mode}方式达成调解，约期{len(rows)}期（{rows[0]['due'].year}年{rows[0]['due'].month}月至{rows[-1]['due'].year}年{rows[-1]['due'].month}月），年利率{pct(pl['rate'])}，按附表逐月归还本金"
                  + _int_arrange(c, rows) + ("。利息及逾期利息不予减免。" if not c.w_int else "。")),
            ("h", f"三、{what}产生原因及测算"),
            ("p", calc),
            ("h", "四、减免依据"),
            ("p", basis),
            ("h", "五、风险控制"),
            ("p", risk),
            ("h", "六、申请事项"),
            ("p", f"申请对本笔贷款{(cn(nxt) + '至约期办理日') if pw1 else '截至约期办理日'}产生的罚息予以减免：测算{yuan(c.pen_items)}，以约期办理日系统实际产生数为准，上限按推迟30天测算为{yuan(worst)}" + (f"；并对利息类{yuan(c.waive_int)}附条件减免" if c.w_int else "") + "；减免于约期办理时同步入账，以调解书附条件条款为前提。"),
            ("p", "附件：1. 客户还款计划表及测算（含罚息测算）；2. 诉调还款方案及调解条款；3. 校验报告。"),
            ("sign", "申请部门：【待填】  客户经理：【待填】"), ("sign", f"日期：{cn(c.file_date)}")]

def waiver1_lines(c, rows, ec):
    """案例一：诉调前（第一次）罚息减免申请——status 为减免前截图"""
    k, ln, pl, st = c.case, c.loan, c.plan, c.st; b = k["borrower"]["name"]
    gs = "、".join(g["name"] for g in c.gs) or "无"; sn = c.snap or {}
    S = sn.get("date", c.cutoff); W = c.pw_date; nxt = W + timedelta(1)
    ym = lambda d: f"{d.year}年{d.month}月"
    segs = pen_segments(c, S, W)
    calc = f"截至{cn(S)}（系统截图日），系统罚息{yuan(sn.get('F', 0))}"
    if segs: calc += "；" + seg_text(c, segs)
    calc += f"；合计{yuan(c.pw_amt)}（以{cn(W)}入账时系统数为准；入账每推迟1天增加{yuan(c.pw_daily)}）。"
    if st.get("overdue_items"):
        calc += "截图日逐笔复算：" + "；".join(f"{cn(i['due'])}到期本金{yuan(i['amount'])}×{pct(c.rate)}×{pct(c.uplift)}×{(S - D(i['due'])).days}/360={yuan(r2(float(i['amount']) * c.rate * c.uplift * (S - D(i['due'])).days / 360))}"
                                     for i in st["overdue_items"] if D(i["due"]) < S) + "。"
    elif S >= c.end and ln.get("repay_method", "").startswith("按月付息"):
        calc += f"复核：本金{cn(c.end)}到期后至{cn(W)}，{yuan(c.P)}×{pct(c.rate)}×{pct(c.uplift)}×{(W - c.end).days}/360={yuan(act360(c.P, c.rate * c.uplift, c.end, W))}（欠息不计罚息）。"
    basis2 = ("借款人已结清当前逾期本金及利息（结清凭证附后），本次减免符合第（十六）项“结清是减免的前提”。" if c.pw_settled else
              "本次减免是诉调方案的组成部分，在诉调结论形成前先行入账，目的是使起诉状、调解书与系统金额一致；与第（十六）项“结清是减免的前提，不得先行减免、后行收款”及第（二十三）项“附条件暂缓收取”的要求存在差异，特单列报批，并以第五部分措施控制风险。")
    risk = ["负面清单与特资移交状态已核查（【待填核查结论】）。",
            "借款人、保证人签署诉调承诺书，载明：诉调未达成或未按调解书履行的，同意恢复计收本次已减免罚息。",
            ("调解协议第三、四项约定：本次已减免罚息以被告全面履约为条件；任何一期违约的，原告恢复主张该部分罚息并一并申请强制执行（该内容超出诉讼请求，以法院准许为准）。" if c.pw_restore
             else "调解协议未约定违约恢复，本次减免为无条件减免，须审批明确同意。"),
            "诉调未达成（调解不成或撤诉）的，原告恢复主张已减免罚息（变更或增加诉讼请求），转依法清收。",
            "全部保证人参加调解并重新签署担保确认文件（保证人行为能力须核实）。",
            (f"经济性测算：和解回收现值（方案A）{yuan(ec['A'])}，依法清收现值（方案B）{yuan(ec['B'])}，{'和解回收优于司法处置' if ec['pass'] else '和解回收不优于司法处置，须调整方案'}。" if ec and "A" in ec else "经济性测算见测算表。"),
            f"减免政策适用期至{cn(POLICY['window'][1])}（手册第（三）项）。"]
    att = ["罚息试算单（客户还款计划表及测算.xlsx“应收逾期利息与罚息预估”页）", "诉调还款方案及调解条款（建议稿）", "诉调承诺书", "经济性测算"] + (["结清凭证"] if c.pw_settled else [])
    return [("title", f"关于{b}贷款诉调前罚息减免的申请（第一次）"),
            ("p0n", "【审批部门】："),
            ("h", "一、基本情况"),
            ("p", f"借款人{b}，借据金额{yuan(ln['amount'])}，余额{yuan(c.P)}，执行年利率{pct(c.rate)}，期限{cn(ln['start'])}至{cn(ln['end'])}，还款方式{ln.get('repay_method','按月付息，到期还本')}；保证人{gs}。"
                  f"借款人自{cn(st.get('overdue_since'))}起未按约{_duty(c, S, sn.get('OP', c.OP_S))}，截至{cn(S)}逾期{sn.get('od', c.od_days)}天，五级分类{st.get('classification','【待填】')}。"
                  f"截至{cn(S)}（系统截图日），系统本金{yuan(c.P)}（其中逾期本金{yuan(sn.get('OP', c.OP_S))}）、利息{yuan(sn.get('I', c.I))}、逾期利息{yuan(sn.get('O', c.O))}、罚息{yuan(sn.get('F', 0))}。"),
            ("h", "二、诉调方案与减免原因"),
            ("p", f"经协商，借款人、保证人同意以{c.mode}方式约期还款：约期{len(rows)}期（{ym(rows[0]['due'])}至{ym(rows[-1]['due'])}），年利率{pct(pl['rate'])}，按附表逐月归还本金{_int_arrange(c, rows)}（方案及测算见附件）。借款人提出减免罚息的诉求。"
                  f"民事调解书按起诉时的金额确认债务，约期办理时系统应收须与调解书一致，为此拟分两次减免：第一次于提交诉调前减免截至{cn(W)}的罚息，起诉状罚息按减免后系统数列示；"
                  f"第二次于取得调解书、办理约期时，按调解书第三项减免{cn(nxt)}至约期办理日新产生的罚息（测算{yuan(c.pen_items)}，另行申请）。"),
            ("h", "三、罚息测算（罚息试算单）"),
            ("p", calc),
            ("h", "四、减免依据"),
            ("p", "《关于零售经营贷款不良压降催收清收政策的请示》（8.4修订稿）二（一）：经诉调的，按诉调结论减免利息（含挂息）、罚息；客户结清当前逾期本金及利息的，可以全部或者部分减免已产生的罚息，结清是减免的前提，不得先行减免、后行收款；逾期90天以上口径相同。"
                  "《惠裕贷风险化解政策操作手册（试行）》第（十五）（十六）（十九）（二十三）（二十八）项。" + basis2),
            ("h", "五、风险控制"),
            ("p", "".join(f"{i}. {t}" for i, t in enumerate(risk, 1))),
            ("h", "六、申请事项"),
            ("p", f"申请对本笔贷款截至{cn(W)}产生的罚息{yuan(c.pw_amt)}（测算数，以入账当日系统数为准）予以减免，于{cn(W)}入账；入账后取带当日时间水印的系统截图作为起诉状基准日数据。{cn(nxt)}起新产生的罚息，于约期办理时另行申请（第二次）。"),
            ("p", "附件：" + "；".join(f"{i}. {t}" for i, t in enumerate(att, 1)) + "。"),
            ("sign", "申请部门：【待填】  客户经理：【待填】"), ("sign", f"日期：{cn(S)}")]

def _font(run, name="仿宋", size=16, bold=False):
    from docx.shared import Pt
    from docx.oxml.ns import qn
    run.font.name = name; run.font.size = Pt(size); run.bold = bold
    rpr = run._element.get_or_add_rPr(); rf = rpr.find(qn("w:rFonts"))
    if rf is None: rf = rpr.makeelement(qn("w:rFonts"), {}); rpr.append(rf)
    for a in ("w:eastAsia", "w:ascii", "w:hAnsi"): rf.set(qn(a), name)

def _doc():
    from docx import Document
    from docx.shared import Cm
    d = Document(); s = d.sections[0]
    s.page_width, s.page_height = Cm(21), Cm(29.7)
    s.left_margin = s.right_margin = Cm(3.17); s.top_margin = s.bottom_margin = Cm(2.54)
    return d

def _para(d, text, size=16, bold=False, align=None, indent=True, font="仿宋", exact=26, before=0):
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    p = d.add_paragraph(); pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY; pf.line_spacing = Pt(exact); pf.space_after = Pt(0); pf.space_before = Pt(before)
    if indent: pf.first_line_indent = Pt(size * 2)
    if align: p.alignment = {"c": WD_ALIGN_PARAGRAPH.CENTER, "r": WD_ALIGN_PARAGRAPH.RIGHT, "l": WD_ALIGN_PARAGRAPH.LEFT}[align]
    _font(p.add_run(text), font, size, bold); return p

def render_lines(L, path, banner=None):
    d = _doc()
    if banner: _para(d, banner, 12, True, "c", False, exact=20)
    for kind, *v in L:
        if kind == "title": _para(d, v[0], 22, False, "c", False, "黑体", 40)
        elif kind == "h": _para(d, v[0], 16, True, "c", False, before=6)
        elif kind == "p": _para(d, v[0])
        elif kind == "p0": _para(d, v[0])
        elif kind == "p0n": _para(d, v[0], indent=False)
        elif kind == "sign": _para(d, v[0], align="r", indent=False)
        elif kind == "note": _para(d, v[0], 12, indent=False, exact=20, before=12)
        elif kind == "table": _sched_table(d, v[0])
    d.save(path)

def _runs(p, text, size, bold):
    """勾选框单独成 run 并用符号字体，避免与仿宋混排时缺字/叠行"""
    buf = ""
    for ch in text:
        if ch in "☑□":
            if buf: _font(p.add_run(buf), "仿宋", size, bold); buf = ""
            _font(p.add_run(ch), "Segoe UI Symbol", size, bold)
        else: buf += ch
    if buf: _font(p.add_run(buf), "仿宋", size, bold)

def _cell(cell, text, size=10.5, bold=False, align=None):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    cell.text = ""; lines = str(text).split("\n")
    for i, t in enumerate(lines):
        p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
        if align == "c": p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _runs(p, t, size, bold)

def _fix_widths(t, widths):
    from docx.oxml.ns import qn
    t.autofit = False
    tblPr = t._tbl.tblPr; lay = tblPr.find(qn("w:tblLayout"))
    if lay is None: lay = tblPr.makeelement(qn("w:tblLayout"), {}); tblPr.append(lay)
    lay.set(qn("w:type"), "fixed")
    for gc, w in zip(t._tbl.tblGrid.findall(qn("w:gridCol")), widths): gc.set(qn("w:w"), str(int(w.twips)))
    for row in t.rows:
        tcs = row._tr.findall(qn("w:tc"))
        if len(tcs) == len(widths):
            for cell, w in zip(row.cells, widths): cell.width = w

def _sched_table(d, rows):
    _para(d, "附表：客户还款计划表（诉调还款方案）", 12, True, "c", False, exact=20, before=8)
    t = d.add_table(rows=1, cols=6); t.style = "Table Grid"
    for c_, h in zip(t.rows[0].cells, ["期次", "还款月份", "应还本金", "应付利息", "应还合计", "期末本金"]): _cell(c_, h, 9, True, "c")
    for r in rows:
        cs = t.add_row().cells
        for c_, v in zip(cs, [r["k"], f"{r['due'].year}年{r['due'].month}月", f"{r['prin']:.2f}", f"{r['int'] + r.get('carry', 0):.2f}", f"{r['pay']:.2f}", f"{r['close']:.2f}"]): _cell(c_, v, 9, False, "c")
    cs = t.add_row().cells
    for c_, v in zip(cs, ["合计", "", f"{sum(x['prin'] for x in rows):.2f}", f"{sum(x['int'] + x.get('carry', 0) for x in rows):.2f}", f"{sum(x['pay'] for x in rows):.2f}", ""]): _cell(c_, v, 9, True, "c")
    from docx.shared import Cm
    _fix_widths(t, [Cm(1.3), Cm(2.6), Cm(2.6), Cm(2.4), Cm(2.8), Cm(2.96)])
    carry = rows[-1].get("carry", 0)
    note = "注：应付利息按计划还款日、ACT/360测算，实际以系统约期计息为准；调解书仅约定还款月份及各期金额。"
    if carry: note += f"末期应付利息含约期起始日前利息及逾期利息{carry:.2f}元（按预计办理日测算）。"
    _para(d, note, 9, indent=False, exact=14, before=4)

FORM_NOTE = ("说明：为了方便您更好地参加诉讼，保护您的合法权利，请填写本表。\n1.起诉时需向人民法院提交证明您身份的材料，如身份证复印件、营业执照复印件等。\n"
             "2.本表所列内容是您提起诉讼以及人民法院查明案件事实所需，请务必如实填写。\n3.本表所涉内容系针对一般金融借款合同纠纷案件，有些内容可能与您的案件无关，您认为与案件无关的项目可以填“无”或不填；对于本表中勾选项可以在对应项打“√”；您认为另有重要内容需要列明的，可以在本表尾部或者另附页填写。\n"
             "★特别提示★\n《中华人民共和国民事诉讼法》第十三条第一款规定：“民事诉讼应当遵循诚信原则。”\n如果诉讼参加人违反上述规定，进行虚假诉讼、恶意诉讼，人民法院将视违法情形依法追究责任。")

def render_element(c, path, banner=None):
    from docx.shared import Cm
    from docx.oxml.ns import qn
    d = _doc()
    if banner: _para(d, banner, 12, True, "c", False, exact=20)
    _para(d, "民事起诉状", 22, False, "c", False, "黑体", 36); _para(d, "（金融借款合同纠纷）", 16, False, "c", False)
    t = d.add_table(rows=0, cols=2); t.style = "Table Grid"
    r = t.add_row().cells; m = r[0].merge(r[1]); _cell(m, FORM_NOTE, 10)
    for item in element_rows(c):
        cells = t.add_row().cells
        if item[0] == "sec":
            m = cells[0].merge(cells[1]); _cell(m, item[1], 11, True, "c")
            tcPr = m._tc.get_or_add_tcPr(); sh = tcPr.makeelement(qn("w:shd"), {qn("w:val"): "clear", qn("w:fill"): "E7E6E6"}); tcPr.append(sh)
        else:
            _cell(cells[0], item[1], 10.5, True); _cell(cells[1], item[2], 10.5)
    _fix_widths(t, [Cm(4.2), Cm(10.46)])
    _para(d, f"具状人（签字、盖章）：{c.bank['name']}", 14, align="r", indent=False, before=12)
    _para(d, f"日期：{cn(c.file_date)}", 14, align="r", indent=False)
    d.save(path)

def render_xlsx(c, rows, ec, path, sens=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Border, Side
    wb = Workbook(); ws = wb.active; ws.title = "还款计划表（系统录入）"
    bold, blue = Font(bold=True), Font(color="0000FF"); thin = Side(style="thin", color="999999"); bd = Border(thin, thin, thin, thin)
    pl = c.plan; deferred = pl.get("interest_mode") == "deferred"; b30 = pl.get("basis") == "30360"
    ws["A1"] = f"{c.case['borrower']['name']}客户还款计划表（诉调还款方案）"; ws["A1"].font = Font(bold=True, size=13)
    ws.append(["约期本金", c.newP, "期数", int(pl["periods"]), "年利率", float(pl["rate"])])
    ws.append(["起始日（出账日）", D(pl["start"]), "还款日", "=MIN(DAY(B3),28)", "计息方式", ("30/360对日" if b30 else "ACT/360") + ("·利息后置" if deferred else "·按月付息")])
    ws.append(["期次", "还款日", "计息天数", "期初本金", "应还本金", "应还利息", "应还合计", "期末本金", "当期计提利息", "约期起始日前利息类（后置）"])
    for c_ in ws[4]: c_.font = bold; c_.fill = PatternFill("solid", fgColor="DDEBF7")
    n = len(rows); last = 4 + n
    for i, rw in enumerate(rows):
        r = 5 + i
        days = (f"=B{r}-$B$3" if i == 0 else f"=B{r}-B{r-1}") if not (i == 0 and pl.get("first_period_days")) else int(pl["first_period_days"])
        acc = f"=ROUND(D{r}*$F$2/12,2)" if b30 else (f"=ROUND(C{r}*D{r}*$F$2/360,6)" if deferred else f"=ROUND(C{r}*D{r}*$F$2/360,2)")
        intr = (f"=IF(A{r}=$D$2,ROUND(SUM($I$5:I{r}),2),0)" if deferred else f"=I{r}")
        carry = ("='应收逾期利息与罚息预估'!B13" if (i == n - 1 and c.carry) else 0)
        ws.append([rw["k"], rw["due"], days, "=$B$2" if i == 0 else f"=H{r-1}", rw["prin"], intr, f"=E{r}+F{r}+J{r}", f"=D{r}-E{r}", acc, carry])
        ws[f"E{r}"].font = blue
    ws.append(["合计", "", "", "", f"=SUM(E5:E{last})", f"=SUM(F5:F{last})", f"=SUM(G5:G{last})", "", f"=SUM(I5:I{last})", f"=SUM(J5:J{last})"])
    ws.append(["本金校验", f'=IF(ABS(E{last+1}-B2)<0.005,"本金合计=约期本金，可录入系统","本金合计≠约期本金，请调整")'])
    for row in ws.iter_rows(min_row=4, max_row=last + 1):
        for c_ in row: c_.border = bd
    for r in range(3, last + 1): ws[f"B{r}"].number_format = "yyyy-mm-dd"
    for col in "DEFGHIJ":
        for r in range(5, last + 2): ws[f"{col}{r}"].number_format = "#,##0.00"
    ws["F2"].number_format = "0.00%"; ws["B2"].number_format = "#,##0.00"
    for col, w in zip("ABCDEFGHIJ", [16, 12, 9, 14, 13, 12, 14, 14, 13, 16]): ws.column_dimensions[col].width = w
    # 应收逾期利息与罚息预估（公式联动）
    ws5 = wb.create_sheet("应收逾期利息与罚息预估")
    simple = c.cutoff >= c.end or case2_gap(c); matured = c.cutoff >= c.end
    op_b = op_at(c, c.book) if c.book else c.P
    treat = "后置" if c.carry else ("办理日结清" if c.collect_int else ("附条件减免" if c.w_int else "待定"))
    segs = _segments(c, c.cutoff, c.book) if (c.book and c.book > c.cutoff) else []
    if simple:
        l11, f11 = "到期前合同利息（基准日→到期日）", "=IF(MIN(B7,B6)>B5,B2*B3*(MIN(B7,B6)-B5)/360,0)"
        l12 = "逾期本金逾期利息（基准日→办理日）" if matured else "到期后逾期利息（到期日→办理日）"
        f12 = "=IF(B7>MAX(B5,B6),B2*B3*(B7-MAX(B5,B6))/360,0)"
        l14, f14 = ("诉调期间罚息（拟申请减免）" if matured else "到期后罚息（拟申请减免）"), "=ROUND(B12*B4,2)"
    else:                                   # 分期逾期等：按逐段系统逾期本金计算（分段表见下方，数据行自第26行起）
        s0, s1 = 26, 26 + max(len(segs), 1) - 1
        l11, f11 = "未逾期本金合同利息（基准日→办理日）", f"=SUM(E{s0}:E{s1})"
        l12, f12 = "逾期本金逾期利息（基准日→办理日）", f"=SUM(F{s0}:F{s1})"
        l14, f14 = "诉调期间罚息（拟申请减免）", f"=ROUND(SUM(G{s0}:G{s1}),2)"
    o_desc = "系统数（含到期前欠息及到期后逾期本金利息）" if matured else "系统数（本金到期前为已到期未付月息）"
    rowsdef = [("项目", "数值", "说明"),
               ("本金", c.P, "系统本金余额"), ("合同年利率", c.rate, "原合同执行利率"), ("罚息上浮比例", c.uplift, "合同约定"),
               ("基准日", c.cutoff, "系统截图日" + ("（第一次罚息减免入账日，预估）" if c.snap else "")), ("本金到期日", c.end, "原借据到期日"),
               ("预计约期办理日", c.book, "调解书到手后系统办理日，可改" + ("" if simple else "（分段表按原办理日划分，改日期须重跑工具）")),
               ("基准日利息（含应计未结）", c.I, "系统数" + ("（推算）" if c.snap else "")), ("基准日逾期利息", c.O, o_desc + ("（推算）" if c.snap else "")),
               ("基准日罚息＋复利", c.F + c.C, "系统数" + ("（第一次减免后）" if c.pw else "")),
               (l11, f11, "逐期结息后转为逾期利息"),
               (l12, f12, "逾期本金按合同利率"),
               (f"办理日系统应收利息类（{treat}）", "=ROUND(B8+B9+B11+B12,2)",
                {"后置": "并入末期一并支付", "办理日结清": "约期办理当日收取", "附条件减免": "调解书第三项附条件免除", "待定": "须明确处理方式"}[treat]),
               (l14, f14, "逾期本金按上浮部分"),
               ("办理日罚息类合计", "=ROUND(B10+B14,2)", "罚息减免申请金额" + ("（第二次·诉调后）" if c.pw else "")),
               ("每推迟1天：利息类增加", "=B2*B3/360", ""),
               ("每推迟1天：罚息增加", "=B2*B3*B4/360" if abs(op_b - c.P) < 0.005 else (0 if op_b <= 0 else f"={op_b:.2f}*B3*B4/360"), "" if op_b > 0 else "办理日前无逾期本金")]
    for row in rowsdef: ws5.append(list(row))
    ws5.append([]); ws5.append(["办理日敏感性", "办理日", "应收利息类", "罚息类"])
    for i_, s in enumerate((-15, 0, 15, 30)):
        r = ws5.max_row + 1
        lab = f"{'提前' if s < 0 else '推迟' if s > 0 else '基准'}{abs(s) if s else ''}{'天' if s else ''}"
        if simple:
            ws5.append([lab, f"=B7+({s})",
                        f"=ROUND(B8+B9+IF(MIN(B{r},B6)>B5,B2*B3*(MIN(B{r},B6)-B5)/360,0)+IF(B{r}>MAX(B5,B6),B2*B3*(B{r}-MAX(B5,B6))/360,0),2)",
                        f"=ROUND(B10+IF(B{r}>MAX(B5,B6),B2*B3*(B{r}-MAX(B5,B6))/360,0)*B4,2)"])
        else:
            sv = (sens or [])[i_] if sens and i_ < len(sens) else {"book": c.book, "int": c.int_items, "pen": c.pen_items}
            ws5.append([lab + "（工具逐段计算）", sv["book"], sv["int"], sv["pen"]])
        ws5[f"B{r}"].number_format = "yyyy-mm-dd"
        for col in "CD": ws5[f"{col}{r}"].number_format = "#,##0.00"
    if not simple:
        ws5.append([]); ws5.append(["分段起日", "分段止日", "天数", "系统逾期本金", "未逾期本金利息", "逾期本金逾期利息", "罚息"])
        for j, (a_, b_, dd, op) in enumerate(segs or [(c.cutoff, c.cutoff, 0, 0.0)]):
            r = ws5.max_row + 1
            ws5.append(["=B5" if j == 0 else a_, "=B7" if j == len(segs) - 1 else b_, f"=B{r}-A{r}", op,
                        f"=($B$2-D{r})*$B$3*C{r}/360", f"=D{r}*$B$3*C{r}/360", f"=F{r}*$B$4"])
            for col in "AB": ws5[f"{col}{r}"].number_format = "yyyy-mm-dd"
            for col in "DEFG": ws5[f"{col}{r}"].number_format = "#,##0.00"
    if c.pw:   # 案例一：罚息试算单（两次减免）
        ws5.append([]); ws5.append(["罚息试算单（两次减免）", "数值", "说明"])
        dates, nums = [], []
        if c.snap:
            sn = c.snap; seg1 = _segments(c, sn["date"], c.pw_date)
            ws5.append(["减免前系统截图日", sn["date"], "系统截图（带当日时间水印）"]); rS = ws5.max_row; dates.append(rS)
            ws5.append(["减免前系统罚息", sn["F"], "系统数"]); rF = ws5.max_row; nums.append(rF)
            ws5.append(["第一次减免入账日（计划）", c.pw_date, "改日期须重跑工具"]); rW = ws5.max_row; dates.append(rW)
            fnew = (f"=ROUND({seg1[0][3] if seg1 else 0}*B3*B4*(B{rW}-B{rS})/360,2)" if len(seg1) <= 1 else sn["accr"])
            ws5.append(["截图日次日至入账日新增罚息", fnew, "逾期本金×利率×上浮比例×天数/360"]); rN = ws5.max_row; nums.append(rN)
            ws5.append(["第一次减免额（诉调前，测算）", f"=ROUND(B{rF}+B{rN},2)", "以入账当日系统数为准"]); r1 = ws5.max_row; nums.append(r1)
            ws5.append(["入账每推迟1天增加", c.pw_daily, ""]); nums.append(ws5.max_row)
        else:
            ws5.append(["第一次减免入账日", c.pw_date, "实际入账日"]); dates.append(ws5.max_row)
            ws5.append(["第一次减免额（诉调前，实际）", c.pw_amt, "系统减免流水"]); r1 = ws5.max_row; nums.append(r1)
        ws5.append(["起诉基准日系统罚息（减免后）", c.F, "＝起诉状罚息"]); nums.append(ws5.max_row)
        ws5.append(["第二次减免额（诉调后，约期办理时）", "=B15", "基准日罚息＋诉调期间罚息，以办理日系统数为准"]); r2_ = ws5.max_row; nums.append(r2_)
        ws5.append(["两次减免合计", f"=B{r1}+B{r2_}", ""]); nums.append(ws5.max_row)
        for r in dates: ws5[f"B{r}"].number_format = "yyyy-mm-dd"
        for r in nums: ws5[f"B{r}"].number_format = "#,##0.00"
    for r in (5, 6, 7): ws5[f"B{r}"].number_format = "yyyy-mm-dd"
    for r in (2, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17): ws5[f"B{r}"].number_format = "#,##0.00"
    ws5["B3"].number_format = "0.00%"; ws5["B4"].number_format = "0%"
    for r in (7,): ws5[f"B{r}"].font = blue
    ws5.column_dimensions["A"].width = 32; ws5.column_dimensions["B"].width = 16; ws5.column_dimensions["C"].width = 16; ws5.column_dimensions["D"].width = 30
    ws4 = wb.create_sheet("经济性测算"); p = ec["params"]
    for row in [["项目", "取值", "口径"], ["FTP（年化）", p["ftp"], "参数表"], ["方案履约概率（诉调）", p["p_perform"], "建议值0.7"], ["违约后追偿折让", p["haircut"], "0.8"],
                ["回收实现概率", p["p_recover"], "0.6"], ["处置费用率", p["fee_rate"], "8%"], ["处置周期（月）", ec["cycle"], "有押品18/无押品24"],
                ["押品预计变现+保证人及其他回收", ec["recov"], ""], ["处置费用合计", ec["fees"], ""], ["方案B 依法清收现值", ec["B"], "净回收×概率÷(1+FTP/12)^周期"],
                ["即期回收（T0）", ec["t0"], "压降本金+签约时收取息费"], ["约期现金流现值（逐期精确）", ec["pv_exact"], "Σ当期还款÷(1+FTP/12)^k"],
                ["方案A 化解方案现值（精确）", ec["A"], "T0+现值×履约概率+B×折让×(1−履约概率)"],
                ["方案A（模板近似·先息后本）", ec["A_tpl"]["先息后本"], "模板仅支持先息后本/等额本息"], ["方案A（模板近似·等额本息）", ec["A_tpl"]["等额本息"], ""],
                ["经济性增量 A−B", ec["delta"], "≥0 方具备经济性"], ["名义让利", ec["nominal"], "减免合计+降息利息差"], ["让利产出比", ec["ratio"], ""],
                ["最大可让利空间", ec["max_concession"], ""], ["结论", "具备经济性" if ec["pass"] else "不具备经济性：调增即期回收/压缩减免/提高利率", ""]]:
        ws4.append(row)
    ws4.column_dimensions["A"].width = 30; ws4.column_dimensions["B"].width = 18; ws4.column_dimensions["C"].width = 44
    for r in range(2, ws4.max_row + 1):
        if isinstance(ws4[f"B{r}"].value, float): ws4[f"B{r}"].number_format = "#,##0.00" if ws4[f"B{r}"].value > 1 else "0.00%"
    wb.save(path)

def report(c, rows, ec, chk, sens=None):
    lines = [f"# {c.case['borrower']['name']} 诉调诉状校验报告", "",
             f"- 基准日 {cn(c.cutoff)}｜{c.stage}（{c.stage_clause}）｜{'已到期' if c.matured else '未到期'}" + (f"｜{cn(c.accel_date)}宣布提前到期" if c.accelerated else ""),
             f"- 诉请：{amount_phrase(c)}", f"- 受理费 {yuan(c.fee_full)}，减半 {yuan(c.fee_half)}"]
    if rows:
        lines += [f"- 约期：本金{yuan(c.newP)}，{len(rows)}期，年利率{pct(c.plan['rate'])}，{rows[0]['due']}～{rows[-1]['due']}，约期利息合计{yuan(sum(x['int'] for x in rows))}，末期应还{yuan(rows[-1]['pay'])}",
                  f"- 约期办理日（预计{c.book}）系统应收利息类 {yuan(c.int_items)}，罚息类 {yuan(c.pen_items)}；拟减免 {yuan(c.waive_total)}，后置 {yuan(c.carry)}",
                  f"- 经济性：A {yuan(ec['A'])}｜B {yuan(ec['B'])}｜增量 {yuan(ec['delta'])}｜{'通过' if ec['pass'] else '不通过'}"]
        if sens: lines += ["- 办理日敏感性：" + "；".join(f"{s['book']} 利息类{yuan(s['int'])} 罚息类{yuan(s['pen'])}" for s in sens)]
        if c.pw and c.pw_amt:
            first = (f"拟于{cn(c.pw_date)}减免{yuan(c.pw_amt)}（截至{cn(c.snap['date'])}系统罚息{yuan(c.snap['F'])}＋至入账日新增{yuan(c.snap['accr'])}，每推迟1天增加{yuan(c.pw_daily)}）"
                     if c.snap else f"已于{cn(c.pw_date)}减免{yuan(c.pw_amt)}")
            lines += [f"- 罚息两次减免：第一次（诉调前）{first}；第二次（诉调后，约期办理时）{yuan(c.pen_items)}；合计{yuan(c.pw_amt + c.pen_items)}"]
            treat = "后置并入末期" if c.carry else ("约期办理当日收取" if c.collect_int else ("附条件减免" if c.w_int else "未明确"))
            after = yuan(c.carry) if c.carry else ("0元" if (c.collect_int or c.w_int) else yuan(c.int_items))
            lines += ["", "**金额落地对照（起诉状/调解书 ↔ 系统）**", "", "| 项目 | 起诉状/调解书 | 系统动作 | 动作后系统数 |", "|---|---|---|---|",
                      f"| 基准日罚息 | {yuan(c.F)}（截至{cn(c.pw_date)}的罚息{yuan(c.pw_amt)}已附条件减免） | 第一次减免入账（{cn(c.pw_date)}，诉调前） | {yuan(c.F)} |",
                      f"| 基准日利息＋逾期利息 | {yuan(r2(c.I + c.O))}（第一项确认） | 保留，约期办理时处理 | {yuan(r2(c.I + c.O))} |",
                      f"| 诉调期间罚息 | 第三项附条件免除（测算{yuan(c.gap_f)}） | 第二次减免入账（约期办理时，含基准日罚息共{yuan(c.pen_items)}） | 0元 |",
                      f"| 约期办理日利息类 | {yuan(c.int_items)}，{treat} | {treat} | {after} |",
                      f"| 约期本金 | {yuan(c.newP)}（附表各月本金） | 按附表逐期录入、还款计划校验 | {yuan(c.newP)} |"]
    lines += ["", "| 结论 | 项目 | 说明 | 依据 |", "|---|---|---|---|"] + [f"| {a} | {b} | {m} | {d_} |" for a, b, m, d_ in chk]
    return "\n".join(lines)

TEMPLATE = {
 "_说明": "按借款合同、保证合同、放款通知单、系统贷后截图（带时间水印）、身份证、到期无法还款说明填写；金额取系统数；日期YYYY-MM-DD；不适用的键删除或置空",
 "meta": {"court": "南昌市红谷滩区人民法院", "file_date": "2026-07-17", "mode": "诉讼调解（或：人民调解+司法确认）"},
 "agent": {"name": "代理人姓名", "gender": "", "birth": "", "ethnicity": "汉", "id_no": "", "phone": "", "title": "银行员工", "authority": "特别授权", "service_address": "南昌市红谷滩区锦江路99号商联中心"},
 "borrower": {"name": "借款人", "kind": "自然人", "ethnicity": "汉", "id_no": "", "phone": "", "address": "", "residence": "同上", "work_unit": ""},
 "guarantors": [{"name": "保证人1", "kind": "自然人", "guarantee_type": "连带责任保证", "ethnicity": "汉", "id_no": "", "phone": "", "address": "", "capacity_issue": ""}],
 "loan": {"contract_no": "裕民银行PHCX4惠借字第YYYYMMDD-001号", "contract_name": "《江西裕民银行个人借款合同》", "sign_date": "", "amount": 0, "disbursed": 0, "disburse_date": "",
          "start": "", "end": "", "rate": 0.06, "rate_type": "固定利率", "repay_method": "按月付息，到期还本", "penalty_uplift": 0.5, "misuse_uplift": 1.0,
          "clauses": {"rate": "第一条", "repay": "第一条", "penalty": "第八条第二款第五项", "dispute": "第十一条"}},
 "guarantee": {"contract_no": "裕民银行PHCX4保字第YYYYMMDD-001号", "contract_name": "《江西裕民银行保证合同》", "sign_date": "", "period": "为主债务履行期届满之日起三年", "liability_clause": "第六条"},
 "collateral": None,
 "status": {"cutoff": "", "principal": 0, "interest_due": 0, "interest_accrued": None, "include_accrued_interest": True, "penalty": 0, "overdue_interest": 0, "compound_interest": 0, "other_fees": 0,
            "paid_principal": 0, "paid_interest": 0, "paid_penalty": 0, "interest_paid_through": "", "interest_settled_through": "", "overdue_since": "", "overdue_days": 0, "classification": "正常", "other_litigation": "",
            "inability_statement_date": "", "acceleration": {"date": "", "basis": "预期违约+合同约定（或：合同约定）", "clause": "第X条"},
            "negative_list": [], "transferred_to_special_assets": False, "written_off": False, "related_party": False, "overdue_items": [],
            "overdue_principal": None, "upcoming_items": []},
 "claims": {"realization_costs": False, "costs_detail": "", "preservation": False, "pre_preservation": False},
 "penalty_prewaiver": {"_说明": "案例一：当前已有罚息且客户要求减免时启用。done=false：status 填减免前截图，工具推算减免额、出第一次减免申请与预估稿；入账后 status 改填减免后截图、done=true、amount=实际减免额，重跑出正式稿",
                       "enabled": False, "date": "", "done": False, "amount": None, "settled_overdue": False, "restore_on_default": True, "disclose": True},
 "plan": {"start": "", "periods": 36, "rate": 0.06, "paydown": 0, "collected_at_signing": 0, "principal_schedule": {"monthly": 1000, "annual": 20000, "annual_every": 12},
          "interest_mode": "monthly（利息后置填 deferred）", "carry_overdue_interest": True, "settle_interest_at_booking": False, "basis": "act360", "first_period_days": None, "below_floor_route": False,
          "waive": {"interest": True, "penalty": True}},
 "econ": {"guarantor_recovery": 0, "collateral_value": 0, "collateral_rate": 0, "fixed_fees": 0}
}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("case", nargs="?"); ap.add_argument("--out", default="."); ap.add_argument("--init")
    a = ap.parse_args()
    if a.init:
        json.dump(TEMPLATE, open(a.init, "w", encoding="utf-8"), ensure_ascii=False, indent=2); print("已生成模板", a.init); return
    case = json.load(open(a.case, encoding="utf-8"))
    need = [("borrower", "name"), ("loan", "contract_no"), ("loan", "sign_date"), ("loan", "amount"), ("loan", "start"), ("loan", "end"), ("loan", "rate"),
            ("status", "cutoff"), ("status", "principal")] + ([("plan", "start"), ("plan", "periods"), ("plan", "rate")] if case.get("plan") else [])
    miss = [f"{a_}.{b_}" for a_, b_ in need if (case.get(a_) or {}).get(b_) in (None, "", 0)]
    if miss: sys.exit("缺少必填要素：" + "、".join(miss))
    c = normalize(case)
    rows = build_schedule(c.plan, c.newP, c.carry) if c.plan else []
    ec = econ_test(c, rows) if c.plan else {"pass": True}
    sens = sensitivity(c) if (c.plan and c.book and c.book > c.cutoff) else []
    chk = run_checks(c, rows, ec)
    os.makedirs(a.out, exist_ok=True); nm = case["borrower"]["name"].replace("*", "某"); bn = (case.get("meta") or {}).get("banner")
    draft = f"【预估稿·第一次罚息减免未入账】金额按{cn(c.pw_date)}减免后推算，入账后取系统截图重跑方可提交" if (c.pw and not c.pw_done and c.pw_amt > 0) else None
    bnd = "　".join(x for x in [bn, draft] if x) or None
    render_lines(plain_lines(c), os.path.join(a.out, f"{nm}_民事起诉状.docx"), bnd)
    render_element(c, os.path.join(a.out, f"{nm}_民事起诉状（要素式）.docx"), bnd)
    if rows:
        render_lines(mediation_lines(c, rows), os.path.join(a.out, f"{nm}_诉调还款方案及调解条款（建议稿）.docx"), bnd)
        render_xlsx(c, rows, ec, os.path.join(a.out, f"{nm}_客户还款计划表及测算.xlsx"), sens)
        if c.pw and not c.pw_done and c.pw_amt > 0:
            render_lines(waiver1_lines(c, rows, ec), os.path.join(a.out, f"{nm}_罚息减免申请（第一次·诉调前）.docx"), bn)
        if c.waive_total > 0:
            sfx = "（第二次·诉调后）" if (c.pw and c.pw_amt) else "（草稿）"
            render_lines(waiver_lines(c, rows, sens, ec), os.path.join(a.out, f"{nm}_{'息费' if c.w_int else '罚息'}减免申请{sfx}.docx"), bnd)
    md = report(c, rows, ec, chk, sens); open(os.path.join(a.out, f"{nm}_校验报告.md"), "w", encoding="utf-8").write(md); print(md)
    blocks = [x for x in chk if x[0] == "阻断"]
    if blocks: print(f"\n⚠ 存在{len(blocks)}项“阻断”，修正前不得提交。"); sys.exit(2)
if __name__ == "__main__":
    main()
