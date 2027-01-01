"use client";

import { useState, useEffect, useMemo } from "react";
import { annualChartWindow, bookDate, openingDate, dailyMoments, snapshotPoints } from "@/lib/portfolio-comparison";
import { type PortfolioHistory } from "@/lib/portfolio-history";
import { formatNumber } from "@/lib/format";
import { type AnnualRecord, type Snapshot, type NavHistoryPoint } from "@/lib/api";
import { pnlColor, pnlSign, SectionTitle } from "./PortfolioUI";
import { PerformanceChart } from "./PerformanceChart";
import { AnnualPerformance } from "./AnnualPerformance";

// ══════════════════════════════════════════
// Performance & Risk Analytics
// ══════════════════════════════════════════

export function PerformanceSection({ locale, history, liveUnitNav, liveNetAssets, liveCapital, records = [] }: {
  locale: string; history: PortfolioHistory;
  records?: AnnualRecord[];
  /** Intraday unit-NAV estimate + live net assets from the summary payload.
      When today has no official snapshot yet, the performance chart gets a
      synthetic "today" point (盘中估值) — replaced by the real snapshot at
      the next 06:10 run. Heatmap/risk keep official snapshots only. */
  liveUnitNav?: number | null; liveNetAssets?: number | null; liveCapital: number;
}) {
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [navHistory, setNavHistory] = useState<NavHistoryPoint[]>([]);
  const [loading, setLoading] = useState(true);
  const [range, setRange] = useState("YTD");
  const selected = range === "YTD" ? records[0] : records.find(row => String(row.year) === range);

  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    history.full()
      .then(h => { if (active) { setSnapshots(h.snapshots); setNavHistory(h.navHistory); } })
      .catch(() => { if (active) setFailed(true); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [history]);

  if (loading) return <div className="text-center py-4 text-gray-500 text-sm">{locale === "zh" ? "加载中..." : "Loading..."}</div>;

  if (failed) return <p role="status">{locale === "zh" ? "无法加载快照或历史净值，请检查本机后端。" : "Could not load snapshots or NAV history. Check the local backend."}</p>;
  // Extend navHistory with recent snapshots (after last nav_history date)
  const navSorted = (() => {
    const sorted = [...navHistory];
    const lastNavDate = sorted.length > 0 ? sorted[sorted.length - 1].date : "";
    const lastCap = sorted.length > 0 ? sorted[sorted.length - 1].capital_invested : 0;
    const snapAfterNav = snapshots
      .filter((s) => s.date > lastNavDate && s.net_assets != null && s.net_assets > 0);
    for (const s of snapAfterNav) {
      const cap = s.capital ?? lastCap;
      sorted.push({
        date: s.date,
        net_asset_value: s.net_assets!,
        capital_invested: cap,
        pnl: s.net_assets! - cap,
        equity_nav: cap > 0 ? s.net_assets! / cap : 1,
        benchmark_value: null,
      });
    }
    return sorted;
  })();


  // Live estimates only extend the chart beyond the last priced close.
  // Keep the official point intact even during a same-day refresh.
  const today = bookDate();
  const lastSnap = snapshots[snapshots.length - 1];
  const lastSnapVal = lastSnap
    ? (lastSnap.unit_nav != null && lastSnap.unit_nav > 0 ? lastSnap.unit_nav
       : (lastSnap.capital && lastSnap.capital > 0 && lastSnap.net_assets != null
          ? lastSnap.net_assets / lastSnap.capital : null))
    : null;
  const hasLive = !!(liveUnitNav && liveNetAssets && lastSnap && today > lastSnap.date && lastSnapVal != null
    && (selected?.status === "live" || Math.abs(liveUnitNav - lastSnapVal) >= 0.0001 || liveCapital !== lastSnap.capital));
  const chartSnapshots = hasLive
    ? [...snapshots,
       { ...lastSnap, date: today, unit_nav: liveUnitNav!, net_assets: liveNetAssets!, capital: liveCapital }]
    : snapshots;
  const chartNav = hasLive
    ? (() => {
        const base = navSorted[navSorted.length - 1]?.date === today
          ? navSorted.slice(0, -1) : navSorted;
        const cap = liveCapital;
        return [...base, {
          date: today,
          net_asset_value: liveNetAssets!,
          capital_invested: cap,
          pnl: liveNetAssets! - cap,
          equity_nav: cap > 0 ? liveNetAssets! / cap : 1,
          benchmark_value: null,
        }];
      })()
    : navSorted;

  const chart = selected && (selected.status === "live" || selected.status === "closed")
    ? annualChartWindow(selected, chartSnapshots, chartNav, hasLive)
    : { snapshots: chartSnapshots, navHistory: chartNav, liveLast: hasLive };

  // Flow-adjusted return index: TWR unit NAV after T0, NAV/Capital ratio
  // before — the same splice as MonthlyHeatmap. Raw net_assets would count
  // every living-expense withdrawal as a loss day, inflating vol/drawdown
  // and depressing Sharpe.
  const riskPts = snapshotPoints(snapshots).filter(
    (p): p is typeof p & { na: number } => p.na != null && p.na > 0,
  );

  // Full-history flow-adjusted index: nav_history's NAV/Capital ratio
  // (weekly-ish, from 2023-12) chains seamlessly into the snapshot-era
  // series — same construction the TWR seed used. Long-horizon stats
  // (CAGR, max drawdown, Calmar) come from this; higher-frequency stats
  // (vol, Sharpe, win rate) stay on the daily-snapshot era only, since
  // mixing weekly and daily intervals would corrupt them.
  const firstSnapDate = riskPts[0]?.date || "9999";
  const fullPts = [
    ...navHistory
      .filter((n) => n.capital_invested > 0 && n.net_asset_value > 0 && n.date < firstSnapDate)
      .map((n) => ({ date: n.date, val: n.net_asset_value / n.capital_invested, na: n.net_asset_value })),
    ...riskPts,
  ];

  let longCagr: number | null = null, cumRet: number | null = null;
  if (fullPts.length > 1) {
    const a = fullPts[0], b = fullPts[fullPts.length - 1];
    const days = (new Date(b.date).getTime() - new Date(a.date).getTime()) / 86400000;
    cumRet = (b.val / a.val - 1) * 100;
    if (days > 90) longCagr = (Math.pow(b.val / a.val, 365 / days) - 1) * 100;
  }

  // Max drawdown over the full index; ¥ loss scales by NAV at the peak
  let maxDrawdown = 0, peak = 0, ddStart = "", ddEnd = "", peakNa = 0, ddPeakNa = 0;
  let ddCurStart = "";
  for (const p of fullPts) {
    if (p.val > peak) { peak = p.val; ddCurStart = p.date; peakNa = p.na; }
    const dd = (peak - p.val) / peak;
    if (dd > maxDrawdown) {
      maxDrawdown = dd;
      ddStart = ddCurStart;
      ddEnd = p.date;
      ddPeakNa = peakNa;
    }
  }
  const pnlLost = maxDrawdown * ddPeakNa;

  // Daily-era stats (higher-moment metrics need uniform intervals)
  const { returns: dailyReturns, mean: avgReturn, variance } = dailyMoments(riskPts);
  const dailyVol = Math.sqrt(variance);
  const annualVol = dailyVol * Math.sqrt(252);
  const annualReturn = avgReturn * 252; // arithmetic — feeds Sharpe only
  const riskFreeRate = 0.015; // 1.5% CNY
  const sharpe = annualVol > 0 ? (annualReturn - riskFreeRate) / annualVol : 0;
  const calmar = maxDrawdown > 0 && longCagr != null ? (longCagr / 100) / maxDrawdown : 0;
  const winDays = dailyReturns.filter((r) => r > 0).length;
  const lossDays = dailyReturns.filter((r) => r < 0).length;
  const winRate = dailyReturns.length > 0 ? (winDays / dailyReturns.length) * 100 : 0;

  // Time ranges for labelling
  const fullStart = fullPts[0]?.date || "";
  const lastDate = fullPts[fullPts.length - 1]?.date || "";
  const dailyStart = riskPts[0]?.date || "";
  const fullYears = fullStart && lastDate
    ? (new Date(lastDate).getTime() - new Date(fullStart).getTime()) / 86400000 / 365 : 0;

  const riskNote = [
    `* 全部收益基于份额净值（TWR，已剔除出入金影响）：${fullStart} 前段来自周频 NAV/Capital 净值，${dailyStart} 起为每日快照`,
    `* 年化收益/最大回撤/卡玛用全历史（${fullYears.toFixed(1)}年）复合口径；波动率/夏普/胜率只用日频段（${dailyStart} 起），周频数据混入会失真`,
    `* 最大回撤 ${(maxDrawdown * 100).toFixed(2)}%（${ddStart} → ${ddEnd}），按峰值净资产折算亏损 ¥${formatNumber(Math.abs(pnlLost), 0)}`,
    `* Sharpe >1 = 每承担1单位波动获得>1单位超额收益（rf=1.5% CNY，日频算术年化口径）`,
    `* Calmar = 长期复合年化 ÷ 最大回撤，衡量单位最大亏损换来的收益，>1 良好 >3 优秀`,
  ].join("\n");

  return (
    <>
      <AnnualPerformance records={records} locale={locale} selected={selected?.year}
        onSelect={year => setRange(year === records[0]?.year ? "YTD" : String(year))} />
      <PerformanceChart history={history} {...chart} locale={locale} range={range} setRange={setRange}
        annual={selected?.status === "closed" || selected?.status === "live" ? selected : undefined} />
      <MonthlyHeatmap snapshots={snapshots} navHistory={navHistory} locale={locale} />

      {/* Risk Analytics */}
      <SectionTitle note={riskNote}>
        {locale === "zh" ? "风险指标" : "Risk Analytics"}
      </SectionTitle>
      <div className="grid grid-cols-3 md:grid-cols-7 gap-3 mb-6">
        {[
          { label: locale === "zh" ? "年化收益" : "Ann. Return (CAGR)",
            value: longCagr != null ? `${longCagr.toFixed(1)}%` : "—",
            sub: cumRet != null ? `${fullStart} 起 · ${locale === "zh" ? "累计" : "cum."} ${cumRet >= 0 ? "+" : ""}${cumRet.toFixed(0)}%` : undefined,
            color: pnlColor(longCagr || 0) },
          { label: locale === "zh" ? "年化波动率" : "Ann. Volatility", value: `${(annualVol * 100).toFixed(2)}%`,
            sub: `${locale === "zh" ? "日频段" : "daily era"} σ=${(dailyVol * 100).toFixed(2)}%/d` },
          { label: locale === "zh" ? "最大回撤" : "Max Drawdown", value: `${(maxDrawdown * 100).toFixed(2)}%`,
            sub: ddStart && ddEnd ? `¥${formatNumber(Math.abs(pnlLost), 0)} · ${ddStart.slice(2, 7)}→${ddEnd.slice(2, 7)}` : undefined,
            color: "text-red-600 dark:text-red-400" },
          { label: locale === "zh" ? "夏普比率" : "Sharpe Ratio", value: sharpe.toFixed(2),
            sub: `rf=1.5% · ${locale === "zh" ? `日频段自 ${dailyStart.slice(2)}` : `since ${dailyStart}`}` },
          { label: locale === "zh" ? "胜率" : "Win Rate", value: `${winRate.toFixed(0)}%`,
            sub: `${winDays}W / ${lossDays}L (daily)` },
          { label: locale === "zh" ? "卡玛比率" : "Calmar Ratio", value: calmar ? calmar.toFixed(2) : "—",
            sub: locale === "zh" ? `${longCagr != null ? longCagr.toFixed(1) : "—"}% ÷ ${(maxDrawdown * 100).toFixed(1)}%` : `CAGR ÷ MDD` },
          { label: locale === "zh" ? "样本" : "Sample",
            value: locale === "zh" ? `${fullYears.toFixed(1)}年` : `${fullYears.toFixed(1)}y`,
            sub: locale === "zh" ? `${riskPts.length} 个日频点` : `${riskPts.length} daily pts` },
        ].map((m) => (
          <div key={m.label} className="p-2 rounded-lg bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
            <div className="text-[9px] text-gray-400 uppercase">{m.label}</div>
            <div className={`text-base font-mono font-semibold ${m.color || ""}`}>{m.value}</div>
            {m.sub && <div className="text-[10px] text-gray-400 font-mono">{m.sub}</div>}
          </div>
        ))}
      </div>
    </>
  );
}

/** Monthly returns heatmap — years × months grid from the TWR/ratio series.
 *  The single most professional-feeling component per tracker reviews
 *  (Sharesight/Snowball both ship it); grows richer every month. */
function MonthlyHeatmap({ snapshots, navHistory = [], locale }: {
  snapshots: Snapshot[]; navHistory?: NavHistoryPoint[]; locale: string;
}) {
  const zh = locale === "zh";
  const cells = useMemo(() => {
    const snapPts = snapshotPoints(snapshots);
    // Prepend the weekly NAV/Capital ratio history so 2024/2025 show up too
    const firstSnap = snapPts[0]?.date || "9999";
    const pts = [
      ...navHistory
        .filter((n) => n.capital_invested > 0 && n.net_asset_value > 0 && n.date < firstSnap)
        .map((n) => ({ date: n.date, val: n.net_asset_value / n.capital_invested })),
      ...snapPts,
    ];
    if (pts.length < 2) return null;
    // Last value per month, in date order
    const monthEnd = new Map<string, number>();
    for (const p of pts) monthEnd.set(p.date.slice(0, 7), p.val);
    const months = [...monthEnd.keys()].sort();
    const out: { ym: string; ret: number; from: string; to: string }[] = [];
    let from = pts[0].date;
    const dates = new Map(pts.map(p => [p.date.slice(0, 7), p.date]));
    let prev = pts[0].val;
    for (const ym of months) {
      const v = monthEnd.get(ym)!;
      const to = dates.get(ym)!;
      if (to !== from) out.push({ ym, from, to, ret: (v / prev - 1) * 100 });
      from = to;
      prev = v;
    }
    return out;
  }, [snapshots, navHistory]);

  if (!cells || cells.length === 0) return null;

  const years = [...new Set(cells.map((c) => c.ym.slice(0, 4)))].sort().reverse();
  const annual = (y: string) => {
    const months = cells.filter(c => c.ym.startsWith(y));
    const from = months[0].from, to = months[months.length - 1].to;
    const full = from === openingDate(Number(y)) && to === openingDate(Number(y) + 1);
    const total = 100 * (months.reduce((factor, c) => factor * (1 + c.ret / 100), 1) - 1);
    return <td title={`${from} → ${to}`} className="px-2 text-right whitespace-nowrap font-semibold">
      {pnlSign(total, 1)}{!full && "*"}
    </td>;
  };
  const byYm = new Map(cells.map((c) => [c.ym, c.ret]));
  const maxAbs = Math.max(...cells.map((c) => Math.abs(c.ret)), 1);
  const cellStyle = (ret: number | undefined) => {
    if (ret == null) return {};
    const alpha = Math.min(0.85, 0.15 + (Math.abs(ret) / maxAbs) * 0.6);
    // CN convention: red = gain, green = loss (matches pnlColor)
    return { backgroundColor: ret >= 0 ? `rgba(239,68,68,${alpha})` : `rgba(34,197,94,${alpha})` };
  };

  return (
    <div className="mt-4 mb-2">
      <div className="text-[10px] text-gray-500 uppercase tracking-wider mb-0.5">
        {zh ? "月度收益与年度复合收益 (%)" : "Monthly and compounded returns (%)"}
      </div>
      <div className="text-[9px] text-gray-400 mb-2">
        {zh
          ? "按收盘日归月，累计列为各月收益连乘。* 表示区间不足完整年度，含本年迄今。启用份额净值前按净资产与本金的比值估算。"
          : "By closing date. Compounded total. * Partial period, including YTD. Pre-unit history uses approximate NAV / capital."}
      </div>
      <div className="overflow-x-auto">
        <table className="whitespace-nowrap text-[11px] font-mono border-collapse">
          <thead>
            <tr>
              <th className="pr-2 text-gray-400 font-normal" />
              <th className="px-2 font-medium">{zh ? "累计" : "Total"}</th>
              {Array.from({ length: 12 }, (_, i) => (
                <th key={i} className="px-1 py-0.5 text-gray-400 font-normal text-center w-12">{i + 1}{zh ? "月" : ""}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {years.map((y) => (
              <tr key={y}>
                <td className="pr-2 text-gray-500">{y}</td>
                {annual(y)}
                {Array.from({ length: 12 }, (_, i) => {
                  const ym = `${y}-${String(i + 1).padStart(2, "0")}`;
                  const ret = byYm.get(ym);
                  return (
                    <td key={ym} className="px-1 py-1 text-center rounded" style={cellStyle(ret)}>
                      <span className={ret != null ? "text-gray-900 dark:text-white" : "text-gray-200 dark:text-gray-800"}>
                        {ret != null ? `${ret >= 0 ? "+" : ""}${ret.toFixed(1)}` : "·"}
                      </span>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
