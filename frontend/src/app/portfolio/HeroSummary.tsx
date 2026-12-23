"use client";

import React, { useState, useEffect } from "react";
import { bookDate, openingDate, benchmarkWindow, benchmarkSeries, dateAxis, onOrBefore, usableCloses, expectedClose, snapshotPoints } from "@/lib/portfolio-comparison";
import { type PortfolioHistory } from "@/lib/portfolio-history";
import { type FxImpact, type BenchmarkPoint } from "@/lib/api";
import { pnlColor } from "./PortfolioUI";

export function HeroSummary({ history, locale, year, partial, pricedDate, onGoPerformance, unitNav, unitNavEst, unitNavDate, ytdMwr }: {
  history: PortfolioHistory; locale: string; year: number; partial?: boolean; pricedDate?: string | null; onGoPerformance: () => void;
  unitNav?: number | null; unitNavEst?: number | null; unitNavDate?: string | null; ytdMwr?: number | null;
}) {
  const zh = locale === "zh";
  const [snapshots, setSnapshots] = useState<{ date: string; val: number }[]>([]);
  const [benchData, setBenchData] = useState<Record<string, BenchmarkPoint[]>>({});
  const [benchName, setBenchName] = useState<string>(() =>
    (typeof window !== "undefined" && localStorage.getItem("vs_hero_bench")) || "CSI 300");
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [fxImpact, setFxImpact] = useState<FxImpact | null>(null);
  const [comparisonRevision, setComparisonRevision] = useState("");
  const [benchLoaded, setBenchLoaded] = useState(false);
  const [historyError, setHistoryError] = useState(false);
  const heroSvgRef = React.useRef<SVGSVGElement>(null);
  const requestedRevision = `${unitNavDate ?? ""}|${unitNav ?? ""}|${pricedDate ?? ""}`;

  useEffect(() => {
    const ac = new AbortController();
    const revision = requestedRevision;
    const loadComparison = async () => {
      const ytdStart = openingDate(year);
      const snaps = await history.recent();
      if (ac.signal.aborted) return;
      const pts = snapshotPoints(snaps).filter(p => p.date >= ytdStart);
      const nextBenchData = pts.length >= 2
        ? await history.benchmarks(pts[0].date).catch(() => ({}))
        : {};
      if (ac.signal.aborted) return;

      // Commit the portfolio and benchmark series together.  Updating them
      // separately can briefly pair a new NAV snapshot with the previous
      // benchmark comparison and show a stale beating/trailing figure.
      setHistoryError(false);
      setSnapshots(pts);
      setBenchData(nextBenchData);
      setBenchLoaded(true);
      setComparisonRevision(revision);
    };
    loadComparison().catch((e: unknown) => {
      // Preserve the last internally consistent pair on transient failures;
      // its comparison remains hidden because its revision no longer matches.
      if (ac.signal.aborted || (e instanceof DOMException && e.name === "AbortError")) return;
      setHistoryError(true);
    });
    history.impact().then(r => {
      if (!ac.signal.aborted) setFxImpact(r.fx_pp != null ? r as FxImpact : null);
    }).catch(() => { if (!ac.signal.aborted) setFxImpact(null); });
    return () => ac.abort();
  }, [year, requestedRevision, history]);

  if (historyError) return <p role="status" className="mb-3 text-sm text-amber-700">{zh ? "净值快照加载失败，请检查本机后端。" : "Could not load NAV snapshots. Check the local backend."}</p>;
  if (!snapshots.length) return benchLoaded ? <p className="mb-3 text-sm text-gray-500">{zh ? "本期暂无有效净值快照。" : "No valid NAV snapshots for this period."}</p> : null;
  const official = snapshots;
  const lastOfficial = official[official.length - 1];
  const officialNav = unitNav ?? lastOfficial.val;
  const today = bookDate();
  const liveEst = unitNavEst != null && unitNavEst > 0 && today > lastOfficial.date
    && Math.abs(unitNavEst - officialNav) >= 0.0001 ? unitNavEst : null;
  const series = liveEst != null ? [...official, { date: today, val: liveEst }] : official;
  if (series.length < 2) return series.length === 1 ? (
    <div className="mb-3 rounded-xl border border-slate-200 dark:border-slate-700 px-4 py-3 text-sm">
      <b>{year} · {partial ? (zh ? "首条可用净值" : "First available NAV") : (zh ? "期初净值" : "Opening NAV")} {series[0].val.toFixed(4)}</b>
      <div className="text-xs text-gray-500 mt-1">{series[0].date} · {zh ? "等待下一期净值，暂不比较收益" : "Waiting for the next valuation"}</div>
    </div>
  ) : null;

  const benchLabels: Record<string, string> = zh
    ? { "CSI 300": "沪深300", "S&P 500": "标普500", "Nasdaq 100": "纳指100", "Hang Seng": "恒生" }
    : { "CSI 300": "CSI 300", "S&P 500": "S&P 500", "Nasdaq 100": "NDX 100", "Hang Seng": "HSI" };
  const benchRaw = usableCloses(benchData[benchName] || []);
  const bench = benchmarkSeries(benchRaw, series[0].date, series[series.length - 1].date);

  const portRet = (series[series.length - 1].val / series[0].val - 1) * 100;
  const comparison = benchmarkWindow(official, benchRaw);
  const diff = comparison?.diff ?? null;
  const benchEndDate = benchRaw[benchRaw.length - 1]?.date;
  const comparisonEnd = comparison?.date;

  // Indexed to 100 for the mini chart
  const norm = (pts: { val: number }[]) => pts.map((p) => (p.val / pts[0].val) * 100);
  const pv = norm(series);
  const bv = bench.length >= 2 ? norm(bench) : [];
  const all = [...pv, ...bv];
  const _lo = Math.min(...all), _hi = Math.max(...all);
  const _pad = (_hi - _lo) * 0.08 || 1;
  const yMin = _lo - _pad, yMax = _hi + _pad, yr = yMax - yMin;
  const W = 800, H = 220, PAD = 6;
  // Time-based x axis: both series positioned by DATE, not index — the two
  // calendars differ (snapshots skip Sun/Mon, indices have their own
  // holidays), index-scaling made the crosshair dots visibly misaligned
  const { x: Xd, nearest } = dateAxis(series, PAD, W - 2 * PAD);
  const Y = (v: number) => H - PAD - ((v - yMin) / yr) * (H - 2 * PAD);
  // Sparse series (short YTD window) render as smooth beziers instead of
  // jagged segments; crosshair anchors to data points so it's unaffected
  const smooth = series.length < 40;
  const segPath = (pts: { date: string }[], vals: number[]) => {
    if (!pts.length) return "";
    let d = `M${Xd(pts[0].date).toFixed(1)},${Y(vals[0]).toFixed(1)}`;
    for (let i = 1; i < pts.length; i++) {
      const x1 = Xd(pts[i].date), y1 = Y(vals[i]);
      if (smooth) {
        const mx = ((Xd(pts[i - 1].date) + x1) / 2).toFixed(1);
        d += ` C${mx},${Y(vals[i - 1]).toFixed(1)} ${mx},${y1.toFixed(1)} ${x1.toFixed(1)},${y1.toFixed(1)}`;
      } else {
        d += ` L${x1.toFixed(1)},${y1.toFixed(1)}`;
      }
    }
    return d;
  };
  const line = segPath(series, pv);
  const areaPath = `${line} L${Xd(series[series.length - 1].date).toFixed(1)},${H - PAD} L${Xd(series[0].date).toFixed(1)},${H - PAD} Z`;
  const hoverPt = hoverIdx != null && hoverIdx >= 0 && hoverIdx < series.length ? hoverIdx : null;
  // Nearest benchmark value on/before the hovered date (different trading calendars)
  const benchIdxFor = (date: string) => onOrBefore(bench, date);

  // Snapshot dates have already been normalized to closing dates.
  const portPricedIso = pricedDate ?? lastOfficial.date;
  const expected = expectedClose(today);
  const waiting = portPricedIso < expected && Number(today.slice(0, 4)) === year;

  // Benchmark freshness, said out loud. The comparison above truncates the
  // portfolio to the benchmark's last close, so a feed that quietly stops
  // updating freezes the entire line — that is how NDX sat on 08-28 for five
  // days in Sep 2026 while the portfolio kept snapshotting. A healthy
  // benchmark's last close matches the portfolio's own priced date; more than
  // a few days behind means the feed is lagging (or that market is on
  // holiday). Past its staleness cap the backend drops the series outright,
  // which lands here as "unavailable" rather than as a stale line.
  const benchLagDays = benchEndDate && portPricedIso
    ? Math.round((Date.parse(portPricedIso) - Date.parse(benchEndDate)) / 86400000)
    : 0;
  const benchStale = benchLagDays > 0;
  const benchUnavailable = benchLoaded && comparison == null;

  return (
    <div onClick={onGoPerformance}
      className="mb-4 p-4 rounded-xl bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 cursor-pointer hover:border-blue-300 dark:hover:border-blue-700 transition-colors">
      <div className="grid grid-cols-1 sm:grid-cols-[224px_minmax(0,1fr)] gap-3 sm:gap-5">
      <div className="flex flex-col sm:justify-between gap-2 sm:gap-0">
        <div>
          <div className="text-[11px] text-gray-500">
            {partial && (zh ? "非完整年度 · " : "Partial period · ")}{zh ? `${year} · 净值收益 TWR（自 ${series[0].date}）` : `${year} TWR · since ${series[0].date}`}
          </div>
          <div className={`text-2xl sm:text-3xl font-semibold leading-tight ${pnlColor(portRet)}`}>
            {portRet >= 0 ? "+" : ""}{portRet.toFixed(1)}%
            {liveEst != null && (
              <span
                className="ml-1.5 align-middle text-[10px] font-medium text-violet-600 dark:text-violet-400 bg-violet-50 dark:bg-violet-950/50 px-1.5 py-0.5 rounded-full"
                title={zh
                  ? "含实时估算（各市场最新可得行情），随刷新变动；官方净值以每日快照为准"
                  : "Includes the live estimate (latest available prices per market, moves with refresh); official unit NAV is the daily snapshot"}>
                {zh ? "实时" : "live"}
              </span>
            )}
          </div>
          {diff != null && comparisonRevision === requestedRevision && (
            <div className="text-xs text-gray-500 dark:text-gray-400 mt-0.5"
              title={zh
                ? `组合及基准均以人民币计算，自 ${series[0].date} 至 ${comparisonEnd} 收盘`
                : `Portfolio and benchmark in CNY, from ${series[0].date} through the ${comparisonEnd} close`}>
              {zh
                ? `${diff >= 0 ? "跑赢" : "跑输"}${benchLabels[benchName]} ${Math.abs(diff).toFixed(1)}pp（同窗口·¥口径·截至${comparisonEnd?.slice(5)}收）`
                : `${diff >= 0 ? "beating" : "trailing"} ${benchLabels[benchName]} by ${Math.abs(diff).toFixed(1)}pp (same window to ${comparisonEnd?.slice(5)} close, CNY)`}
            </div>
          )}
          <div className="mt-1 text-[11px] text-gray-500 dark:text-gray-400 tabular-nums">
            {zh ? "组合收盘 " : "NAV close "}{portPricedIso.slice(5)} · {benchLabels[benchName]} {benchEndDate?.slice(5) ?? "—"}
          </div>
          {waiting && <div role="status" className="mt-1 text-[11px] text-amber-700 dark:text-amber-400">
            {zh ? `尚无 ${expected.slice(5)} 收盘快照，请核对定时任务。`
              : `Awaiting ${expected.slice(5)} NAV. Check the scheduled snapshot.`}
          </div>}
          {(benchUnavailable || benchStale) && (
            <div className="text-[10px] text-amber-600 dark:text-amber-500 mt-0.5"
              title={benchUnavailable
                ? (zh ? "缺少起点行情或共同收盘日，暂时无法计算差额"
                      : "A starting price or shared closing date is missing for this benchmark")
                : (zh ? `该基准最后收盘为 ${benchEndDate}，比组合的定价日 ${portPricedIso} 落后 ${benchLagDays} 天；差额取最近的共同收盘日（也可能是该市场休市）`
                      : `This benchmark last closed ${benchEndDate}, ${benchLagDays} days behind the portfolio's ${portPricedIso} pricing date; the comparison uses the last shared close (that market may also be on holiday)`)}>
              {benchUnavailable
                ? (zh ? `⚠ ${benchLabels[benchName]} 基准数据暂不可用` : `⚠ ${benchLabels[benchName]} benchmark unavailable`)
                : (zh ? `⚠ ${benchLabels[benchName]} 数据延迟 ${benchLagDays} 天 · 最新收盘 ${benchEndDate?.slice(5)}`
                      : `⚠ ${benchLabels[benchName]} feed ${benchLagDays}d behind · last close ${benchEndDate?.slice(5)}`)}
            </div>
          )}
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-0.5 sm:block sm:space-y-1 sm:border-t sm:border-gray-100 sm:dark:border-gray-800 sm:pt-2 sm:mt-2">
          <div className="flex gap-1.5 sm:gap-0 sm:justify-between text-[11px] text-gray-500 dark:text-gray-400"
            title={unitNavDate ? (zh ? `官方净值，定价日 ${portPricedIso}，快照日 ${unitNavDate}` : `NAV priced on ${portPricedIso}, recorded on ${unitNavDate}`) : undefined}>
            <span>
              {zh ? "单位净值" : "Unit NAV"}
            </span>
            <span className="font-mono">{officialNav.toFixed(4)}</span>
          </div>
          {liveEst != null && (
            <div className="flex gap-1.5 sm:gap-0 sm:justify-between text-[11px] text-gray-500 dark:text-gray-400">
              <span>{zh ? "实时估算" : "Live est."}</span>
              <span className={`font-mono ${pnlColor(liveEst - officialNav)}`}>{liveEst.toFixed(4)}</span>
            </div>
          )}
          {ytdMwr != null && (
            <div className="flex gap-1.5 sm:gap-0 sm:justify-between text-[11px] text-gray-500 dark:text-gray-400">
              <span>{zh ? "资金加权" : "Money-wtd"}</span>
              <span className="font-mono">{ytdMwr >= 0 ? "+" : ""}{ytdMwr.toFixed(2)}%</span>
            </div>
          )}
          {fxImpact && (
            <div className="flex gap-1.5 sm:gap-0 sm:justify-between text-[11px] text-gray-500 dark:text-gray-400"
              title={zh
                ? `剔除汇率后本币收益约 ${fxImpact.local_pct >= 0 ? "+" : ""}${fxImpact.local_pct.toFixed(1)}%。按币种净敞口（资产−同币种融资）计算；2026-07 前历史无分币种负债记录、仅按持仓估算，外币融资期影响略被高估`
                : `Currency-hedged return ≈ ${fxImpact.local_pct >= 0 ? "+" : ""}${fxImpact.local_pct.toFixed(1)}%. Net exposure (assets − same-currency loans); pre-2026-07 history is equity-only and slightly overstates FX drag`}>
              <span>{zh ? "汇率影响" : "FX impact"}</span>
              <span className={`font-mono ${pnlColor(fxImpact.fx_pp)}`}>{fxImpact.fx_pp >= 0 ? "+" : ""}{fxImpact.fx_pp.toFixed(1)}pp</span>
            </div>
          )}
          <div className="hidden sm:block text-[10px] text-gray-400 pt-0.5">{zh ? "详情 →" : "details →"}</div>
        </div>
      </div>
      <div className="min-w-0">
      <div className="flex items-center justify-end gap-2 mb-1" onClick={(e) => e.stopPropagation()}>
        {Object.keys(benchLabels).map((name) => (
          <button key={name}
            onClick={() => { setBenchName(name); try { localStorage.setItem("vs_hero_bench", name); } catch {} }}
            className={`px-1.5 py-0.5 text-[10px] rounded-full border transition-colors ${benchName === name ? "bg-blue-600 text-white border-blue-600" : "bg-white dark:bg-gray-900 text-gray-400 border-gray-200 dark:border-gray-700 hover:border-blue-400"}`}>
            {benchLabels[name]}
          </button>
        ))}
      </div>
      <svg ref={heroSvgRef} viewBox={`0 0 ${W} ${H}`} className="w-full h-32 sm:h-36" preserveAspectRatio="none"
        onMouseMove={(e) => {
          const rect = heroSvgRef.current?.getBoundingClientRect();
          if (!rect) return;
          const frac = (e.clientX - rect.left) / rect.width;
          setHoverIdx(nearest(frac * W));
        }}
        onMouseLeave={() => setHoverIdx(null)}>
        <defs>
          <linearGradient id="heroFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#3b82f6" stopOpacity="0.18" />
            <stop offset="100%" stopColor="#3b82f6" stopOpacity="0.02" />
          </linearGradient>
        </defs>
        <path d={areaPath} fill="url(#heroFill)" />
        {bv.length >= 2 && <path d={segPath(bench, bv)} fill="none" stroke="#9ca3af" strokeWidth="1.5" strokeDasharray="4 3" />}
        <path d={line} fill="none" stroke="#3b82f6" strokeWidth="2" vectorEffect="non-scaling-stroke" />
        {hoverPt != null && (() => {
          const x = Xd(series[hoverPt].date);
          const bIdx = benchIdxFor(series[hoverPt].date);
          return (
            <g>
              <line x1={x} y1={PAD} x2={x} y2={H - PAD} stroke="#9ca3af" strokeWidth="1" strokeDasharray="3 3" />
              <circle cx={x} cy={Y(pv[hoverPt])} r="3.5" fill="#3b82f6" />
              {bIdx >= 0 && <circle cx={Xd(bench[bIdx].date)} cy={Y(bv[bIdx])} r="3" fill="#9ca3af" />}
            </g>
          );
        })()}
      </svg>
      {hoverPt != null && (() => {
        const pRet = pv[hoverPt] - 100;
        const bIdx = benchIdxFor(series[hoverPt].date);
        const bRet = bIdx >= 0 ? bv[bIdx] - 100 : null;
        return (
          <div className="flex items-center gap-3 text-[11px] font-mono mt-1">
            <span className="text-gray-400">{series[hoverPt].date}</span>
            <span className={pnlColor(pRet)}>{zh ? "组合" : "Port"} {pRet >= 0 ? "+" : ""}{pRet.toFixed(1)}%</span>
            <span className="text-gray-500">{zh ? "净值" : "NAV"} {series[hoverPt].val.toFixed(4)}</span>
            {bRet != null && <span className="text-gray-400">{benchLabels[benchName]} {bRet >= 0 ? "+" : ""}{bRet.toFixed(1)}%</span>}
          </div>
        );
      })()}
      <div className="flex justify-between text-[10px] text-gray-400 font-mono mt-0.5">
        <span>{series[0].date}{zh ? (series[0].date === openingDate(year) ? "（上年收盘）" : "（区间起点）") : ""}</span>
        <span>{series[series.length - 1].date}</span>
      </div>
      </div>
      </div>
    </div>
  );
}
