"use client";

import { useState, useEffect, useMemo } from "react";
import { bookDate, openingDate, dailyMoments, snapshotPoints } from "@/lib/portfolio-comparison";
import { type PortfolioHistory } from "@/lib/portfolio-history";
import { formatNumber } from "@/lib/format";
import { type RiskData, type Snapshot, type NavHistoryPoint, type DepositRecord } from "@/lib/api";
import { pnlColor, pnlSign, SectionTitle } from "./PortfolioUI";

// ══════════════════════════════════════════
// Risk: leverage stress test + withdrawal sustainability
// ══════════════════════════════════════════

const covColor = (c: number | null | undefined) =>
  c == null ? "" : c < 1.3 ? "text-red-600 dark:text-red-400"
    : c < 1.5 ? "text-amber-600 dark:text-amber-400" : "text-green-600 dark:text-green-400";
const covBg = (c: number | null | undefined) =>
  c == null ? "" : c < 1.3 ? "bg-red-50 dark:bg-red-900/30"
    : c < 1.5 ? "bg-amber-50 dark:bg-amber-900/20" : "";

export function RiskAlertBanner({ risk, locale, onGoRisk }: {
  risk: Partial<RiskData> | null; locale: string; onGoRisk: () => void;
}) {
  const zh = locale === "zh";
  if (!risk || risk.worst_coverage == null || risk.worst_coverage >= 1.5) return null;
  const danger = risk.worst_coverage < 1.3;
  const worst = (risk.brokers || []).filter((b) => b.coverage != null)
    .sort((a, b) => (a.coverage as number) - (b.coverage as number))[0];
  return (
    <div className={`mb-3 rounded-lg border px-4 py-2 text-sm ${danger
      ? "border-red-300 dark:border-red-700 bg-red-50 dark:bg-red-900/20"
      : "border-amber-300 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20"}`}>
      <button onClick={onGoRisk} className="w-full text-left flex items-center gap-2">
        <span>{danger ? "🚨" : "⚠️"}</span>
        <span className={`font-medium ${danger ? "text-red-800 dark:text-red-300" : "text-amber-800 dark:text-amber-300"}`}>
          {zh
            ? `保证金预警：「${worst?.broker}」维持担保比例 ${(risk.worst_coverage * 100).toFixed(0)}%${danger ? "，已逼近强平区间" : "，安全垫偏薄"}`
            : `Margin alert: "${worst?.broker}" coverage ${(risk.worst_coverage * 100).toFixed(0)}%${danger ? " — approaching liquidation zone" : " — cushion is thin"}`}
        </span>
        <span className="ml-auto text-xs underline">{zh ? "查看风险面板 →" : "View risk panel →"}</span>
      </button>
    </div>
  );
}

export function RiskStressSection({ locale, risk }: { locale: string; risk: Partial<RiskData> | null }) {
  const zh = locale === "zh";
  if (risk?.nav == null) return <p role="alert">{zh ? "风险数据不可用，请刷新。" : "Risk data unavailable. Refresh."}</p>;

  const finBrokers = (risk.brokers || []).filter((b) => b.financing > 0);
  const fxCols = [-0.10, -0.05, 0.0, 0.05];
  const eqRows = [0.0, -0.10, -0.20, -0.30, -0.40];
  const cell = (e: number, f: number) => (risk.grid || []).find((g) => g.equity_shock === e && g.fx_shock === f);
  const note = zh
    ? [
      "* 维持担保比例 = (持仓市值 + 正现金) / 场内融资，与国内券商两融口径一致；盈透/富途实际维持保证金按品种逐仓计算，此处为组合级近似，阈值仅作参考（<150% 警示 / <130% 危险）。",
      "* 压力网格：股票冲击同时作用于所有市场；汇率冲击 = 所有外币兑人民币同向变动（日元融资与日股资产自然对冲已计入）。",
      "* 场外借款计入净资产与负债率，但不参与券商担保比例（不会被强平，但要还）。",
      "* 持仓按最新缓存价估值（EOD 级别近似）。",
    ].join("\n")
    : "* Coverage = (MV + positive cash) / in-broker financing. Brokers compute true maintenance margin per position — treat thresholds (<150% warn / <130% danger) as indicative.\n* Grid: equity shock hits all markets; FX shock moves all foreign currencies vs CNY together.\n* Off-exchange borrowing counts toward NAV/debt but not broker coverage.";
  return (
    <>
      <SectionTitle note={note}>{zh ? "杠杆与压力测试" : "Leverage & Stress Test"}</SectionTitle>
      <div className="grid grid-cols-3 md:grid-cols-6 gap-3 mb-4">
        {[
          { label: zh ? "净资产" : "NAV", value: `¥${formatNumber(risk.nav, 0)}` },
          { label: zh ? "总负债" : "Total Debt", value: `¥${formatNumber(risk.debt || 0, 0)}`,
            sub: zh ? `场外 ${formatNumber(risk.off_exchange || 0, 0)} + 融资 ${formatNumber((risk.debt || 0) - (risk.off_exchange || 0), 0)}` : `off-exch + margin` },
          { label: zh ? "负债/净资产" : "Debt / NAV", value: risk.debt_to_nav != null ? `${(risk.debt_to_nav * 100).toFixed(1)}%` : "—" },
          { label: zh ? "总资产/净资产" : "Gross / NAV", value: risk.gross_to_nav != null ? `${risk.gross_to_nav.toFixed(2)}×` : "—",
            sub: zh ? "杠杆倍数" : "gross leverage" },
          { label: zh ? "最差担保比例" : "Worst Coverage", value: risk.worst_coverage != null ? `${(risk.worst_coverage * 100).toFixed(0)}%` : "—",
            color: covColor(risk.worst_coverage), sub: finBrokers.length ? finBrokers.sort((a, b) => (a.coverage ?? 99) - (b.coverage ?? 99))[0].broker : undefined },
          { label: zh ? "外币净敞口" : "FX Net Exposure",
            value: `${((risk.currency_exposure || []).filter((c) => c.ccy !== "CNY").reduce((s, c) => s + (c.pct_nav || 0), 0)).toFixed(0)}%`,
            sub: (risk.currency_exposure || []).filter((c) => c.ccy !== "CNY").map((c) => `${c.ccy} ${c.pct_nav}%`).join(" · ") },
        ].map((m) => (
          <div key={m.label} className="p-2 rounded-lg bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
            <div className="text-[9px] text-gray-400 uppercase">{m.label}</div>
            <div className={`text-base font-mono font-semibold ${m.color || ""}`}>{m.value}</div>
            {m.sub && <div className="text-[10px] text-gray-400 font-mono truncate">{m.sub}</div>}
          </div>
        ))}
      </div>

      {/* Per-broker margin detail */}
      {finBrokers.length > 0 && (
        <div className="mb-4 overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-[10px] text-gray-400 uppercase border-b border-gray-200 dark:border-gray-800">
                <th className="text-left py-1.5">{zh ? "融资账户" : "Account"}</th>
                <th className="text-right">{zh ? "持仓市值" : "MV"}</th>
                <th className="text-right">{zh ? "正现金" : "Cash+"}</th>
                <th className="text-right">{zh ? "融资" : "Financing"}</th>
                <th className="text-right">{zh ? "担保比例" : "Coverage"}</th>
                <th className="text-right">{zh ? "距150%" : "To 150%"}</th>
                <th className="text-right">{zh ? "距130%" : "To 130%"}</th>
              </tr>
            </thead>
            <tbody>
              {finBrokers.map((b) => (
                <tr key={b.broker} className="border-b border-gray-100 dark:border-gray-800/50 font-mono">
                  <td className="py-1.5 font-sans">{b.broker}</td>
                  <td className="text-right">¥{formatNumber(b.mv, 0)}</td>
                  <td className="text-right">¥{formatNumber(b.pos_cash, 0)}</td>
                  <td className="text-right">¥{formatNumber(b.financing, 0)}</td>
                  <td className={`text-right font-semibold ${covColor(b.coverage)}`}>{b.coverage != null ? `${(b.coverage * 100).toFixed(0)}%` : "—"}</td>
                  <td className="text-right">{b.drop_to_150 != null ? `${(b.drop_to_150 * 100).toFixed(0)}%` : "—"}</td>
                  <td className="text-right">{b.drop_to_130 != null ? `${(b.drop_to_130 * 100).toFixed(0)}%` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Stress grid */}
      <div className="mb-6 overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-[10px] text-gray-400 uppercase border-b border-gray-200 dark:border-gray-800">
              <th className="text-left py-1.5">{zh ? "股票 \\ 汇率" : "Equity \\ FX"}</th>
              {fxCols.map((f) => (
                <th key={f} className="text-right">{zh ? "外币" : "FX"} {f > 0 ? "+" : ""}{(f * 100).toFixed(0)}%</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {eqRows.map((e) => (
              <tr key={e} className="border-b border-gray-100 dark:border-gray-800/50">
                <td className="py-1.5 font-mono">{zh ? "股票" : "Eq"} {e === 0 ? "0" : `${(e * 100).toFixed(0)}`}%</td>
                {fxCols.map((f) => {
                  const g = cell(e, f);
                  return (
                    <td key={f} className={`text-right font-mono px-1 py-1 align-top ${covBg(g?.worst_coverage)}`}>
                      {g ? (
                        <>
                          <div className={pnlColor(g.nav_pct || 0)}>{(g.nav_pct || 0) > 0 ? "+" : ""}{g.nav_pct}%</div>
                          {Object.entries(g.coverages || {}).map(([b, c]) => (
                            <div key={b} className={`text-[10px] ${covColor(c)}`}>
                              {b.replace(/U\d+$/, "")} {(c * 100).toFixed(0)}%
                            </div>
                          ))}
                        </>
                      ) : "—"}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        <div className="text-[10px] text-gray-400 mt-1">
          {zh ? "单元格：净资产变动% + 各融资账户在该情景下的担保比例（黄底 = 有账户 <150%，红底 = 有账户 <130%）" : "Cell: NAV change % + each financing account's coverage under that scenario (amber bg = any account <150%, red = <130%)"}
        </div>
      </div>
    </>
  );
}

export function SustainabilitySection({ locale, history }: { locale: string; history: PortfolioHistory }) {
  const zh = locale === "zh";
  const T0 = "2026-07-04"; // flow discipline start — outflows recorded from here
  const [flows, setFlows] = useState<DepositRecord[]>([]);
  const [snaps, setSnaps] = useState<Snapshot[]>([]);
  const [navHist, setNavHist] = useState<NavHistoryPoint[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    Promise.all([history.flows(), history.full()])
      .then(([f, h]) => {
        if (active) { setFlows(f); setSnaps(h.snapshots); setNavHist(h.navHistory); }
      })
      .catch(() => { if (active) setFailed(true); })
      .finally(() => { if (active) setLoaded(true); });
    return () => { active = false; };
  }, [history]);

  // Monthly Capital deltas — under 方案A every consumption withdrawal cuts
  // Capital directly, so historical Capital declines mirror spending even
  // before T0's explicit flow records. Positive deltas = injections; only
  // negative ones estimate consumption.
  const capMonthly = useMemo(() => {
    const eom: Record<string, number> = {};
    const put = (date: string, cap: number | null | undefined) => {
      if (cap == null || cap <= 0) return;
      const m = date.slice(0, 7);
      eom[m] = cap; // rows arrive date-asc per source; last write wins as EOM
    };
    navHist
      .forEach((n) => put(n.date, n.capital_invested));
    snaps
      .forEach((s) => put(s.date, s.capital));
    const months = Object.keys(eom).sort();
    const deltas: { month: string; delta: number }[] = [];
    for (let i = 1; i < months.length; i++) {
      deltas.push({ month: months[i], delta: eom[months[i]] - eom[months[i - 1]] });
    }
    const recent = deltas.slice(-12);
    const draws = recent.filter((d) => d.delta < 0).map((d) => -d.delta);
    const avgDraw = draws.length ? draws.reduce((s, v) => s + v, 0) / draws.length : null;
    return { recent, avgDraw };
  }, [navHist, snaps]);

  // Observed consumption: recorded outflows since T0, grouped by month
  const outByMonth = useMemo(() => {
    const m: Record<string, number> = {};
    for (const f of flows) {
      const d = f.deposit_date || f.created_at?.slice(0, 10) || "";
      if (d >= T0 && f.amount_cny < 0) m[d.slice(0, 7)] = (m[d.slice(0, 7)] || 0) + (-f.amount_cny);
    }
    return m;
  }, [flows]);
  const observedMonthly = useMemo(() => {
    const total = Object.values(outByMonth).reduce((s, v) => s + v, 0);
    if (total <= 0) return null;
    const days = Math.max(15, (Date.now() - new Date(T0).getTime()) / 86400000);
    return total / (days / 30.44);
  }, [outByMonth]);

  // Realized TWR stats (same splice as risk metrics) as reference
  const realized = useMemo(() => {
    const pts = snapshotPoints(snaps.filter(s => s.net_assets != null && s.net_assets > 0));
    if (pts.length < 10) return null;
    const { returns, variance: varc } = dailyMoments(pts);
    if (returns.length < 2) return null;
    // Short windows are shown as-is (cumulative YTD) — annualizing months
    // of equity returns just extrapolates the streak, which is meaningless
    // for anything that isn't a yield. Only the multi-year span gets
    // annualized (CAGR). YTD baseline = last point of the previous year
    // when available (resets every Jan 1), else the year's first point.
    const curYear = bookDate().slice(0, 4);
    let baseIdx = 0;
    for (let i = 0; i < pts.length && pts[i].date.slice(0, 4) < curYear; i++) baseIdx = i;
    if (pts[baseIdx].date < openingDate(Number(curYear))) return null;
    const cumRecent = (pts[pts.length - 1].val / pts[baseIdx].val - 1) * 100;
    const cumStart = pts[baseIdx].date;
    let longRun: number | null = null;
    const hist = navHist
      .filter((n) => n.capital_invested > 0 && n.net_asset_value > 0);
    if (hist.length > 0) {
      const r0 = hist[0].net_asset_value / hist[0].capital_invested;
      const last = pts[pts.length - 1];
      const days = (new Date(last.date).getTime() - new Date(hist[0].date).getTime()) / 86400000;
      if (days > 365 && r0 > 0) {
        longRun = (Math.pow(last.val / r0, 365 / days) - 1) * 100;
      }
    }
    return {
      cumRecent, cumStart, vol: Math.sqrt(varc) * Math.sqrt(252) * 100,
      longRun, longRunStart: hist[0]?.date,
    };
  }, [snaps, navHist]);
  const nav = useMemo(() => {
    const s = snaps;
    for (let i = s.length - 1; i >= 0; i--) if (s[i].net_assets) return s[i].net_assets as number;
    return null;
  }, [snaps]);

  // Assumptions (all hand-editable — this is a what-if calculator).
  // Spend splits in two: base living costs (grow with inflation, forever)
  // vs the mortgage payment — fixed nominal and gone after its term, so
  // inflating it or extending it past payoff would distort everything.
  const [navStr, setNavStr] = useState("");
  const [spendStr, setSpendStr] = useState("");   // base, ex-mortgage
  const [mortStr, setMortStr] = useState("9000");
  const [mortYearsStr, setMortYearsStr] = useState("9");
  const [retStr, setRetStr] = useState("8");
  const [volStr, setVolStr] = useState("25");
  const [inflStr, setInflStr] = useState("3");
  useEffect(() => {
    if (nav && !navStr) setNavStr(String(Math.round(nav)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nav]);
  const navVal = parseFloat(navStr) || 0;
  const spend = parseFloat(spendStr) || 0;        // base living costs
  const mort = parseFloat(mortStr) || 0;
  const mortMonths = Math.max(0, Math.round((parseFloat(mortYearsStr) || 0) * 12));
  useEffect(() => {
    if (!spendStr) {
      const est = observedMonthly || capMonthly.avgDraw;
      if (est) setSpendStr(String(Math.max(0, Math.round((est - mort) / 100) * 100)));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [observedMonthly, capMonthly.avgDraw]);
  const ret = parseFloat(retStr) || 0;
  const vol = parseFloat(volStr) || 0;
  const infl = parseFloat(inflStr) || 0;
  const totalSpend = spend + mort;

  const mc = useMemo(() => {
    const nav = navVal;
    if (!nav || !(totalSpend > 0)) return null;
    const mu = ret / 100, sig = vol / 100, inf = infl / 100;
    const PATHS = 500, MONTHS = 480; // 40 years
    let surv30 = 0;
    const dep: number[] = [];
    const navAtPayoff: number[] = []; // per-path NAV when the mortgage ends
    // deterministic-ish seed not needed; Box-Muller on Math.random
    for (let p = 0; p < PATHS; p++) {
      let v = nav, sp = spend, dead = MONTHS + 1;
      for (let m = 1; m <= MONTHS; m++) {
        const u1 = Math.random() || 1e-9, u2 = Math.random();
        const z = Math.sqrt(-2 * Math.log(u1)) * Math.cos(2 * Math.PI * u2);
        v = v * Math.exp((mu - sig * sig / 2) / 12 + sig * Math.sqrt(1 / 12) * z)
          - sp - (m <= mortMonths ? mort : 0);
        sp *= Math.pow(1 + inf, 1 / 12); // base inflates; mortgage stays fixed
        if (m === mortMonths) navAtPayoff.push(Math.max(0, v));
        if (v <= 0) { dead = m; break; }
      }
      if (dead > 360) surv30++;
      if (dead < mortMonths) navAtPayoff.push(0); // depleted before payoff
      dep.push(dead);
    }
    dep.sort((a, b) => a - b);
    navAtPayoff.sort((a, b) => a - b);
    const med = dep[Math.floor(PATHS / 2)];
    const p10 = dep[Math.floor(PATHS * 0.1)];
    return {
      surv30: (surv30 / PATHS) * 100,
      medYears: med > MONTHS ? null : med / 12,
      p10Years: p10 > MONTHS ? null : p10 / 12,
      medNavAtPayoff: mortMonths > 0 && navAtPayoff.length
        ? navAtPayoff[Math.floor(navAtPayoff.length / 2)] : null,
    };
  }, [navVal, spend, mort, mortMonths, ret, vol, infl, totalSpend]);

  const wdRate = navVal && totalSpend > 0 ? (totalSpend * 12) / navVal * 100 : null;
  // Post-mortgage rate at the payoff point: inflated base spend over the
  // simulated MEDIAN NAV at that time — dividing by today's NAV would
  // pretend nine years of withdrawals never happened
  const baseAtPayoff = spend * Math.pow(1 + infl / 100, mortMonths / 12);
  const wdRateAfter = mc?.medNavAtPayoff != null && mc.medNavAtPayoff > 0 && spend > 0
    ? (baseAtPayoff * 12) / mc.medNavAtPayoff * 100 : null;
  // Static runway honours the mortgage step-down (zero return, zero inflation)
  const staticRunway = (() => {
    if (!navVal || !(totalSpend > 0)) return null;
    let v = navVal, m = 0;
    while (v > 0 && m < 1200) {
      m += 1;
      v -= spend + (m <= mortMonths ? mort : 0);
    }
    return m >= 1200 ? null : m / 12;
  })();

  if (failed) return <p role="status">{zh ? "现金流或净值历史加载失败，暂不计算。" : "Cash flow or NAV history unavailable."}</p>;
  if (!loaded) return <div className="text-center py-8 text-gray-500 text-sm">{zh ? "加载中..." : "Loading..."}</div>;

  const note = zh
    ? [
      `* 支取率经验参考：≤4% 长期稳健（Trinity 研究），4–6% 需盯紧收益，>6% 在消耗本金。`,
      `* 月支出默认取 T0(${T0}) 起已记录出金的月均值——出金纪律执行越久越准；也可手动改。`,
      `* 蒙特卡洛：500 条路径 × 40 年，月度对数正态收益，支出随通胀增长。假设可调，结果是量级参考不是预言。`,
      realized ? `* 实测参考：${realized.longRun != null ? `长期年化 ${realized.longRun.toFixed(1)}%（净值自 ${realized.longRunStart || ""} 复合年化）；` : ""}今年以来累计 ${realized.cumRecent >= 0 ? "+" : ""}${realized.cumRecent.toFixed(1)}%（基准 ${realized.cumStart || ""}，每年1月1日重置）——短窗口刻意不年化：把几个月股票收益年化等于假设势头延续一年，只有利率型收入才能这么算。波动实测 ${realized.vol.toFixed(1)}%（日频）。长期假设建议以长期年化打折使用。` : "",
    ].filter(Boolean).join("\n")
    : "* ≤4% withdrawal = sustainable (Trinity study); >6% is eating principal.\n* Monthly spend defaults to recorded outflows since T0; editable.\n* Monte Carlo: 500 paths × 40y, lognormal monthly returns, inflation-growing spend.";

  return (
    <>
      <SectionTitle note={note}>{zh ? "支取可持续性" : "Withdrawal Sustainability"}</SectionTitle>
      <div className="text-[10px] text-gray-400 mb-2 leading-relaxed">
        {zh
          ? "这是一个 what-if 测算器：下面五个假设都可以手动改，改完结果实时重算。"
          : "A what-if calculator: all five assumptions below are editable; results recompute live."}
      </div>
      {/* Assumptions */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mb-2">
        {[
          { label: zh ? "净资产 ¥" : "NAV ¥", v: navStr, set: setNavStr,
            sub: nav ? (zh ? `当前实际 ¥${formatNumber(nav, 0)}` : `actual ¥${formatNumber(nav, 0)}`) : undefined },
          { label: zh ? "基础月支出 ¥（不含房贷）" : "Base monthly spend ¥ (ex-mortgage)", v: spendStr, set: setSpendStr, spendFill: true,
            placeholder: zh ? "手动输入，如 10000" : "e.g. 10000",
            sub: zh ? "随通胀逐年增长；点下方按钮自动减房贷填入" : "grows with inflation; buttons auto-subtract mortgage" },
          { label: zh ? "房贷月供 ¥" : "Mortgage ¥/mo", v: mortStr, set: setMortStr,
            sub: zh ? "固定名义金额，不随通胀" : "fixed nominal, no inflation" },
          { label: zh ? "房贷剩余年限" : "Mortgage years left", v: mortYearsStr, set: setMortYearsStr,
            sub: zh ? `到期后月支出降为基础支出` : "spend steps down at payoff" },
          { label: zh ? "预期年化收益 %" : "Expected return %", v: retStr, set: setRetStr,
            sub: realized ? (zh
              ? `实测：${realized.longRun != null ? `长期年化 ${realized.longRun.toFixed(1)}%（自${realized.longRunStart?.slice(0, 7) || ""}）· ` : ""}今年以来累计 ${realized.cumRecent >= 0 ? "+" : ""}${realized.cumRecent.toFixed(1)}%（自${realized.cumStart?.slice(5) || ""}，未年化）`
              : `realized: ${realized.longRun != null ? `long-run CAGR ${realized.longRun.toFixed(1)}% · ` : ""}YTD ${pnlSign(realized.cumRecent, 1)}% since ${realized.cumStart} (not annualized)`) : undefined },
          { label: zh ? "年化波动 %" : "Volatility %", v: volStr, set: setVolStr,
            sub: realized ? (zh ? `实测 ${realized.vol.toFixed(1)}%` : `realized ${realized.vol.toFixed(1)}%`) : undefined },
          { label: zh ? "通胀 %" : "Inflation %", v: inflStr, set: setInflStr,
            sub: zh ? "支出逐年按此增长" : "spend grows at this rate" },
        ].map((f) => (
          <div key={f.label}>
            <div className="text-[10px] text-gray-500 mb-1">{f.label}</div>
            <input className="w-full px-2 py-1.5 text-sm rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 font-mono"
              inputMode="decimal" value={f.v} placeholder={f.placeholder} onChange={(e) => f.set(e.target.value)} />
            {f.sub && <div className="text-[9px] text-gray-400 mt-0.5">{f.sub}</div>}
            {f.spendFill && (
              <div className="flex flex-wrap gap-1 mt-0.5">
                {observedMonthly && (
                  <button onClick={() => setSpendStr(String(Math.max(0, Math.round((observedMonthly - mort) / 100) * 100)))}
                    className="text-[9px] px-1 py-0.5 rounded border border-gray-300 dark:border-gray-700 text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20">
                    {zh ? `出金实测 ¥${formatNumber(observedMonthly, 0)}` : `flows ¥${formatNumber(observedMonthly, 0)}`}
                  </button>
                )}
                {capMonthly.avgDraw && (
                  <button onClick={() => setSpendStr(String(Math.max(0, Math.round((capMonthly.avgDraw! - mort) / 100) * 100)))}
                    className="text-[9px] px-1 py-0.5 rounded border border-gray-300 dark:border-gray-700 text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20">
                    {zh ? `Capital估算 ¥${formatNumber(capMonthly.avgDraw, 0)}` : `capital est. ¥${formatNumber(capMonthly.avgDraw, 0)}`}
                  </button>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
      {/* Results */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
        {[
          (() => {
            // At payoff the "% rate" stops being readable once the pot is
            // nearly gone (100%+ = under a year of spend left) — switch to
            // "years of spend remaining", which is what it really means
            const medNav = mc?.medNavAtPayoff;
            const yearsLeft = medNav != null && medNav > 0 && baseAtPayoff > 0
              ? medNav / (baseAtPayoff * 12) : null;
            const afterTxt = medNav === 0 ? (zh ? "已耗尽" : "depleted")
              : yearsLeft != null && yearsLeft < 3
                ? (zh ? `仅剩≈${yearsLeft.toFixed(1)}年支出` : `≈${yearsLeft.toFixed(1)}y of spend left`)
                : wdRateAfter != null ? `${wdRateAfter.toFixed(1)}%` : "—";
            return {
              label: zh ? "年支取率（当前 → 房贷结清时）" : "Withdrawal Rate (now → at payoff)",
              value: wdRate != null ? `${wdRate.toFixed(1)}% → ${afterTxt}` : "—",
              color: wdRate == null ? "" : wdRate <= 4 ? "text-green-600 dark:text-green-400" : wdRate <= 6 ? "text-amber-600 dark:text-amber-400" : "text-red-600 dark:text-red-400",
              sub: medNav != null && medNav > 0
                ? (zh
                  ? `结清时中位净资产 ¥${formatNumber(medNav, 0)}${wdRateAfter != null ? `，支取率 ${wdRateAfter.toFixed(1)}%` : ""}，基础支出含通胀 ¥${formatNumber(baseAtPayoff, 0)}/月`
                  : `median NAV at payoff ¥${formatNumber(medNav, 0)}${wdRateAfter != null ? `, rate ${wdRateAfter.toFixed(1)}%` : ""}`)
                : (zh ? `含房贷 ¥${formatNumber(totalSpend, 0)}/月` : `incl. mortgage ¥${formatNumber(totalSpend, 0)}/mo`),
            };
          })(),
          { label: zh ? "静态跑道" : "Static Runway",
            value: staticRunway != null ? (zh ? `${staticRunway.toFixed(1)} 年` : `${staticRunway.toFixed(1)}y`) : "—",
            color: "",
            sub: zh ? "假设组合零收益还能花几年" : "years of spend at zero return" },
          { label: zh ? "30年存活率" : "Survives 30y",
            value: mc ? `${mc.surv30.toFixed(0)}%` : "—",
            color: !mc ? "" : mc.surv30 >= 90 ? "text-green-600 dark:text-green-400" : mc.surv30 >= 70 ? "text-amber-600 dark:text-amber-400" : "text-red-600 dark:text-red-400",
            sub: zh ? "模拟中 30 年后没花光的概率" : "P(not depleted after 30y)" },
          { label: zh ? "耗尽年限（中位 / 悲观）" : "Depletion (median / p10)",
            value: mc ? `${mc.medYears ? mc.medYears.toFixed(0) + (zh ? "年" : "y") : (zh ? ">40年" : ">40y")} / ${mc.p10Years ? mc.p10Years.toFixed(0) + (zh ? "年" : "y") : (zh ? ">40年" : ">40y")}` : "—",
            color: "",
            sub: zh ? "一般情况 / 最差10%的情况" : "typical / worst-10% case" },
        ].map((m) => (
          <div key={m.label} className="p-2 rounded-lg bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
            <div className="text-[9px] text-gray-400 uppercase">{m.label}</div>
            <div className={`text-base font-mono font-semibold ${m.color || ""}`}>{m.value}</div>
            {m.sub && <div className="text-[10px] text-gray-400">{m.sub}</div>}
          </div>
        ))}
      </div>
      {/* Plain-language explanations */}
      <div className="mb-4 p-3 rounded-lg bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800 text-[11px] text-gray-600 dark:text-gray-400 leading-relaxed space-y-1">
        <div className="text-[10px] text-gray-400 uppercase mb-1">{zh ? "指标说明" : "How to read these"}</div>
        {zh ? (
          <>
            <div><b>年支取率</b>：每年花掉组合的百分之几。经验法则（Trinity 研究）：≤4% 时组合大概率永续；4–6% 要靠收益撑着；&gt;6% 是在消耗本金。箭头后是<b>房贷结清那一刻</b>的状态——分母用模拟路径在那个时点的<b>中位净资产</b>（不是今天的），分子用通胀调整后的基础支出。当结清时余额不足 3 年支出时，百分比失去意义（100% = 只够一年），直接改显“仅剩≈N年支出”。</div>
            <div><b>房贷的建模方式</b>：月供是固定名义金额（不随通胀涨），且只扣到剩余年限结束——之后所有路径的月支出自动降为基础支出。房贷对应的房产不在组合净资产内，所以只在现金流层面建模，不进资产负债。</div>
            <div><b>静态跑道</b>：最保守的底线——假设从今天起组合收益为零，现有净资产 ÷ 年支出 = 还能撑几年。真实结果几乎必然好于它，它回答的是“最差也有多少年”。</div>
            <div><b>30年存活率</b>：用你设定的收益/波动假设，随机模拟 500 种可能的未来（每月收益有好有坏），看其中多少比例到 30 年后钱还没花光。≥90% 绿色 = 稳；&lt;70% 红色 = 危险。</div>
            <div><b>耗尽年限</b>：这 500 种未来按耗尽时间排序——中位数 = 一半情况比它好一半比它差；悲观(P10) = 运气最差的 10% 情况（比如开局就遇到大熊市）也能撑这么久。&gt;40年 表示模拟期内没耗尽。</div>
            <div><b>为什么波动率重要</b>：同样 8% 年化，波动越大越危险——下跌年份里你照常支取，卖在低点的份额永远回不来（序列风险）。这就是模拟比“平均收益算术题”悲观的原因。</div>
          </>
        ) : (
          <>
            <div><b>Withdrawal rate</b>: annual spend as % of NAV. Rule of thumb (Trinity study): ≤4% is likely perpetual; &gt;6% eats principal.</div>
            <div><b>Static runway</b>: worst-case floor — years of spending if returns were zero from today.</div>
            <div><b>Survives 30y</b>: of 500 simulated futures under your assumptions, the share still solvent after 30 years.</div>
            <div><b>Depletion</b>: median = typical case; p10 = the unlucky-decile case (e.g. a bear market up front). &gt;40y = never depleted in-simulation.</div>
            <div><b>Why volatility matters</b>: withdrawing through drawdowns sells at lows permanently (sequence risk) — that&apos;s why simulation is gloomier than average-return arithmetic.</div>
          </>
        )}
      </div>
      {/* Historical capital trend (consumption mirror) */}
      {capMonthly.recent.length > 0 && (
        <div className="mb-3 text-xs">
          <div className="text-[10px] text-gray-400 uppercase mb-1">
            {zh ? "Capital 月度变化（近12个月）——负值≈当月净支取，是 T0 前消费的镜像" : "Monthly capital deltas (last 12mo) — negatives ≈ net withdrawals"}
          </div>
          <div className="flex flex-wrap gap-2 font-mono">
            {capMonthly.recent.map((d) => (
              <span key={d.month} className={`px-2 py-1 rounded border ${d.delta < 0
                ? "bg-red-50 dark:bg-red-900/10 border-red-200 dark:border-red-900 text-red-700 dark:text-red-400"
                : "bg-gray-50 dark:bg-gray-900 border-gray-200 dark:border-gray-800 text-gray-500"}`}>
                {d.month}: {d.delta >= 0 ? "+" : ""}{formatNumber(d.delta, 0)}
              </span>
            ))}
          </div>
          {capMonthly.avgDraw && (
            <div className="text-[10px] text-gray-400 mt-1">
              {zh ? `支取月份的月均支取 ≈ ¥${formatNumber(capMonthly.avgDraw, 0)}（可点上方按钮填入月支出）` : `avg monthly draw ≈ ¥${formatNumber(capMonthly.avgDraw, 0)}`}
            </div>
          )}
        </div>
      )}
      {/* Recent recorded outflows */}
      {Object.keys(outByMonth).length > 0 && (
        <div className="mb-6 text-xs">
          <div className="text-[10px] text-gray-400 uppercase mb-1">{zh ? "已记录出金（月度，T0 起）" : "Recorded outflows (monthly, since T0)"}</div>
          <div className="flex flex-wrap gap-2 font-mono">
            {Object.entries(outByMonth).sort().map(([m, v]) => (
              <span key={m} className="px-2 py-1 rounded bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
                {m}: ¥{formatNumber(v, 0)}
              </span>
            ))}
          </div>
        </div>
      )}
    </>
  );
}
