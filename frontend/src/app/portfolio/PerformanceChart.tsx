"use client";

import React, { useState, useEffect, useMemo } from "react";
import { annualAmounts, bookDate, openingDate, benchmarkWindow, benchmarkSeries, dateAxis, onOrBefore } from "@/lib/portfolio-comparison";
import { type PortfolioHistory } from "@/lib/portfolio-history";
import { formatNumber } from "@/lib/format";
import { type AnnualRecord, type Snapshot, type NavHistoryPoint, type BenchmarkPoint, type BenchmarkResponse } from "@/lib/api";
import { pnlColor, pnlSign, pctStr, SectionTitle } from "./PortfolioUI";

// ══════════════════════════════════════════
// Performance Chart (SVG line chart)
// ══════════════════════════════════════════

const W = 800, H = 240, PAD = { t: 15, r: 15, b: 25, l: 60 };
const cw = W - PAD.l - PAD.r, ch = H - PAD.t - PAD.b;

const benchColors: Record<string, string> = { "CSI 300": "#ef4444", "S&P 500": "#22c55e", "Nasdaq 100": "#8b5cf6", "Hang Seng": "#f59e0b" };

// Rebuild paths only when the observations, view or comparison change.
// Pointer movement only looks up a date and renders the tooltip.
function buildIndexedChart(
  filteredNav: NavHistoryPoint[], snapshots: Snapshot[],
  benchData: Record<string, BenchmarkPoint[]>, locale: string, liveLast?: boolean,
) {
  // Portfolio indexed return — a stitched, seamless series:
  // before T0 the legacy NAV/Capital ratio, from T0 the TWR unit NAV.
  // The inception seed equals NAV/Capital on T0, so the segments meet
  // at the same value and the curve stays continuous.
  const rangeStart = filteredNav[0].date;
  const twrPts = snapshots.filter(
    (s) => s.unit_nav != null && s.unit_nav > 0 && s.date >= rangeStart,
  );
  const t0 = twrPts[0]?.date ?? "";
  const legacy = filteredNav
    .filter(p => (!t0 || p.date < t0) && p.capital_invested > 0 && p.net_asset_value > 0)
    .map(p => ({ date: p.date, val: p.net_asset_value / p.capital_invested }));
  const series = [...legacy, ...twrPts.map(s => ({ date: s.date, val: s.unit_nav! }))];
  if (series.length < 2) return null;
  const portIndexed = series.map(p => ({ date: p.date, indexed: p.val / series[0].val * 100 }));
  const portLabel = locale === "zh"
    ? (twrPts.length > 0 ? "组合净值 (TWR)" : "组合")
    : (twrPts.length > 0 ? "Portfolio (TWR)" : "Portfolio");
  const lastUnitNav = series[series.length - 1].val;
  const windowRet = portIndexed[portIndexed.length - 1].indexed - 100;

  // Build indexed benchmark returns (filter to date range)
  const startDate = portIndexed[0].date;
  const endDate = portIndexed[portIndexed.length - 1].date;
  const benchIndexed: Record<string, { date: string; indexed: number }[]> = {};
  for (const [name, points] of Object.entries(benchData)) {
    const values = benchmarkSeries(points, startDate, endDate);
    if (values.length) {
      benchIndexed[name] = values.map(p => ({date: p.date, indexed: p.val / values[0].val * 100}));
    }
  }

  // Compute Y range across all series
  const allIndexed = [...portIndexed.map((p) => p.indexed)];
  for (const pts of Object.values(benchIndexed)) allIndexed.push(...pts.map((p) => p.indexed));
  const yMin = Math.min(...allIndexed) * 0.98;
  const yMax = Math.max(...allIndexed) * 1.02;
  const yRange = yMax - yMin || 1;

  const axis = dateAxis(portIndexed, PAD.l, cw);
  const toX = (i: number) => axis.x(portIndexed[i].date);
  const toY = (v: number) => PAD.t + (1 - (v - yMin) / yRange) * ch;
  const line = (pts: typeof portIndexed) => pts.map((p, i) =>
    `${i === 0 ? "M" : "L"}${axis.x(p.date).toFixed(1)},${toY(p.indexed).toFixed(1)}`
  ).join(" ");
  const portPath = line(portIndexed);
  const paths = Object.entries(benchIndexed).map(([name, points]) => ({name, path: line(points)}));

  const yTicks = 5;
  const yLabels = Array.from({ length: yTicks + 1 }, (_, i) => yMin + (yRange * i) / yTicks);
  const xCount = Math.min(6, portIndexed.length);
  const xLabels = Array.from({ length: xCount }, (_, i) => {
    const idx = Math.round((i / (xCount - 1)) * (portIndexed.length - 1));
    return { x: toX(idx), label: portIndexed[idx]?.date.slice(2, 10) };
  });

  // Alpha
  const alphas: string[] = [];
  const official = portIndexed
    .filter(p => !liveLast || p.date !== snapshots[snapshots.length - 1]?.date)
    .map(p => ({ date: p.date, val: p.indexed }));
  for (const name of Object.keys(benchIndexed)) {
    const match = benchmarkWindow(official, benchData[name]);
    if (!match) continue;
    const alpha = match.diff;
    alphas.push("vs " + name + " " + (alpha > 0 ? "+" : "") + alpha.toFixed(1) + " pp (" + match.date + ")");
  }

  return { portIndexed, portLabel, lastUnitNav, windowRet, startDate, endDate, benchIndexed, yMin, yMax, axis, toX, toY, portPath, paths, yLabels, xLabels, alphas };
}

export function PerformanceChart({ history, navHistory, snapshots = [], locale, liveLast, range, setRange, annual }: {
  annual?: AnnualRecord;
  history: PortfolioHistory; navHistory: NavHistoryPoint[]; snapshots?: Snapshot[]; locale: string;
  range: string; setRange: (range: string) => void;
  /** True when the last point is the intraday estimate, not an official snapshot. */
  liveLast?: boolean;
}) {
  // "twr" = indexed unit-NAV view (what the hero links to); "nav" = ¥ NAV/Capital.
  // Both prefs persist — the benchmark toggle resetting on every visit is
  // exactly how the TWR curve used to "disappear"
  const [view, setViewRaw] = useState<"twr" | "nav">(() =>
    (typeof window !== "undefined" && localStorage.getItem("vs_perf_view") === "nav") ? "nav" : "twr");
  const setView = (v: "twr" | "nav") => { setViewRaw(v); try { localStorage.setItem("vs_perf_view", v); } catch { /* ignore */ } };
  const [showBenchmarks, setShowBenchmarksRaw] = useState<boolean>(() =>
    typeof window !== "undefined" && localStorage.getItem("vs_perf_bench") === "1");
  const setShowBenchmarks = (b: boolean) => { setShowBenchmarksRaw(b); try { localStorage.setItem("vs_perf_bench", b ? "1" : "0"); } catch { /* ignore */ } };
  const [benchmark, setBenchmark] = useState<{key: string; data: BenchmarkResponse} | null>(null);
  const earliest = navHistory[0]?.date;
  const offset = liveLast ? 2 : 1;
  const asOf = snapshots.at(-offset)?.date ?? navHistory.at(-offset)?.date;
  const key = `${earliest}/${asOf}`;
  const response = showBenchmarks && benchmark?.key === key ? benchmark.data : undefined;
  const benchData = response?.series;
  const benchLoading = view === "twr" && showBenchmarks && !!earliest && !!asOf && !response;
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const svgRef = React.useRef<SVGSVGElement>(null);

  const rangeOptions = ["YTD", "1Y", "2Y", "3Y", "All"];
  const pillCls = (active: boolean) => `whitespace-nowrap px-2 py-0.5 text-[10px] rounded-full border cursor-pointer select-none transition-colors ${active ? "bg-blue-600 text-white border-blue-600" : "bg-white dark:bg-gray-900 text-gray-500 border-gray-300 dark:border-gray-700 hover:border-blue-400"}`;

  useEffect(() => {
    if (!benchLoading || !earliest || !asOf) return;
    const ac = new AbortController();
    history.benchmarks(earliest, asOf).then(data => {
      if (!ac.signal.aborted) setBenchmark({ key, data });
    }).catch(() => {
      if (!ac.signal.aborted) setBenchmark({ key, data: { series: {}, delays: {} } });
    });
    return () => ac.abort();
  }, [benchLoading, earliest, asOf, key, history]);

  const filteredNav = useMemo(() => {
    // Annual rows already bound both ends, including the legacy first year.
    if (annual) return view === "nav" && annual.dietz_start ? annualAmounts(navHistory, annual.dietz_start) : navHistory;
    if (range === "All") return navHistory;
    const now = new Date(bookDate());
    let cutoff: Date;
    if (range === "YTD") {
      const start = openingDate(Number(bookDate().slice(0, 4)));
      if (snapshots.some(s => s.date < start && s.unit_nav) && !snapshots.some(s => s.date === start && s.unit_nav)) return [];
      cutoff = new Date(start);
    }
    else if (range === "1Y") cutoff = new Date(now.getTime() - 365 * 86400000);
    else if (range === "2Y") cutoff = new Date(now.getTime() - 730 * 86400000);
    else cutoff = new Date(now.getTime() - 1095 * 86400000);
    const start = cutoff.toISOString().slice(0, 10);
    return navHistory.filter(p => p.date >= start);
  }, [navHistory, range, snapshots, view, annual]);

  const indexed = useMemo(() => view === "twr" && filteredNav.length >= 2
    ? buildIndexedChart(filteredNav, snapshots, benchData ?? {}, locale, liveLast)
    : null, [view, filteredNav, snapshots, benchData, locale, liveLast]);

  if (filteredNav.length < 2 || (view === "twr" && !indexed)) return <div className="p-4 text-sm text-gray-500">
    {annual?.opening_only
      ? (locale === "zh" ? "年初基准已确认，等待首个交易日。" : "Opening NAV confirmed. Waiting for the first session.")
      : (locale === "zh" ? "区间内净值点不足" : "Not enough observations")}
    <button className="ml-3 text-blue-600" onClick={() => setRange("All")}>{locale === "zh" ? "查看全部" : "Show all"}</button>
  </div>;

  const lastNav = filteredNav[filteredNav.length - 1].net_asset_value;
  const lastCap = filteredNav[filteredNav.length - 1].capital_invested;
  const lastPnl = annual?.net_pnl ?? filteredNav[filteredNav.length - 1].pnl;

  if (indexed) {
    const { portIndexed, portLabel, lastUnitNav, windowRet, startDate, endDate, benchIndexed, yMin, yMax, axis, toX, toY, portPath, paths, yLabels, xLabels, alphas } = indexed;
    const benchLag = Object.entries(response?.delays ?? {});
    const benchMissing = showBenchmarks && !benchLoading && alphas.length < 4 && portIndexed.length - (liveLast ? 1 : 0) >= 2;
    return (
      <>
        <SectionTitle
          note={(locale === "zh"
            ? "起点为 100。份额净值启用前使用净资产与本金的比值估算。基准统一折算人民币，价格指数不含股息。"
            : "* Unit-NAV curve (base=100): TWR unit NAV from T0, NAV/Capital ratio before — flow-adjusted\n* Benchmarks (toggle) converted to CNY to match the portfolio's denomination; price indices, ex-dividends")
            + (liveLast
              ? (locale === "zh" ? "\n* 空心点为实时估算，超额收益只比较正式收盘净值" : "\n* The hollow point is a live estimate. Excess returns use official closes only.")
              : "")}>
          {locale === "zh" ? "业绩走势" : "Performance"}
        </SectionTitle>
        <div className="flex flex-wrap items-center gap-2 mb-3">
          <span className={pillCls(true)}>{locale === "zh" ? "净值 (TWR)" : "Unit NAV (TWR)"}</span>
          <span className={pillCls(false)} onClick={() => setView("nav")}>{locale === "zh" ? "金额 ¥" : "NAV ¥"}</span>
          <span className="text-gray-300 dark:text-gray-700">|</span>
          {rangeOptions.map((r) => <button key={r} onClick={() => setRange(r)} className={pillCls(range === r)}>{r}</button>)}
          <span className="text-gray-300 dark:text-gray-700">|</span>
          <label className="flex items-center gap-1 text-[10px] text-gray-500 cursor-pointer select-none">
            <input type="checkbox" checked={showBenchmarks} onChange={(e) => setShowBenchmarks(e.target.checked)} className="w-3 h-3" />
            {locale === "zh" ? "比较基准" : "Benchmarks"}{benchLoading ? " ..." : ""}
          </label>
        </div>
        <div className="text-xs text-gray-500 mb-2">
          {locale === "zh" ? "区间收益" : "Return"} <b>{pctStr(windowRet)}</b> · {startDate} → {endDate}
          {lastUnitNav != null && <span className="ml-2">{locale === "zh" ? "单位净值" : "Unit NAV"} {lastUnitNav.toFixed(4)}</span>}
        </div>
        {(benchLag.length > 0 || benchMissing) && (
          <div className="text-[10px] text-amber-600 dark:text-amber-500 mb-2"
            title={locale === "zh"
              ? "组合与基准按共同收盘日比较，排除盘中估算。缺少期初价格或共同收盘日时暂不计算超额收益。"
              : "Excess returns use official closes only. They require a starting price and a later shared close."}>
            ⚠ {locale === "zh" ? "基准提示 · " : "Benchmarks · "}
            {benchLag.map(([name, b]) => locale === "zh"
              ? `${name} 至 ${b.last.slice(5)}（缺 ${b.sessions} 个交易日）`
              : `${name} to ${b.last.slice(5)} (missing ${b.sessions} trading day${b.sessions === 1 ? "" : "s"})`
            ).join(locale === "zh" ? "、" : ", ")}
            {benchMissing && (benchLag.length ? (locale === "zh" ? "；" : "; ") : "")}
            {benchMissing && (locale === "zh" ? "部分基准暂无可比区间" : "Some benchmarks lack a comparable period")}
          </div>
        )}
        <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 p-4 mb-2">
          <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} className="w-full cursor-crosshair" style={{ maxHeight: 300 }}
            onMouseMove={(e) => {
              const svg = svgRef.current; if (!svg) return;
              const rect = svg.getBoundingClientRect();
              const svgX = ((e.clientX - rect.left) / rect.width) * W;
              setHoverIdx(axis.nearest(svgX));
            }}
            onMouseLeave={() => setHoverIdx(null)}>
            {yLabels.map((v) => (
              <g key={v}>
                <line x1={PAD.l} y1={toY(v)} x2={W - PAD.r} y2={toY(v)} stroke="#e5e7eb" strokeWidth="0.3" strokeDasharray="3,3" opacity="0.5" />
                <text x={PAD.l - 5} y={toY(v) + 3} textAnchor="end" fill="#9ca3af" fontSize="8" fontFamily="monospace">{v.toFixed(0)}</text>
              </g>
            ))}
            {/* 100 baseline */}
            {yMin < 100 && yMax > 100 && (
              <line x1={PAD.l} y1={toY(100)} x2={W - PAD.r} y2={toY(100)} stroke="#9ca3af" strokeWidth="0.5" strokeDasharray="4,3" opacity="0.6" />
            )}
            {xLabels.map(({ x, label }) => (
              <text key={label} x={x} y={H - 5} textAnchor="middle" fill="#9ca3af" fontSize="8" fontFamily="monospace">{label}</text>
            ))}
            {/* Benchmark lines */}
            {paths.map(({name, path}) => (
              <path key={name} d={path} fill="none" stroke={benchColors[name] || "#8b949e"} strokeWidth="1.5" strokeDasharray="4,3" />
            ))}
            {/* Portfolio line; hollow end-dot = intraday estimate, solid = official snapshot */}
            <path d={portPath} fill="none" stroke="#3b82f6" strokeWidth="2.5" />
            {liveLast
              ? <circle cx={toX(portIndexed.length - 1)} cy={toY(portIndexed[portIndexed.length - 1].indexed)} r="3.5" fill="var(--background, #fff)" stroke="#3b82f6" strokeWidth="2" />
              : <circle cx={toX(portIndexed.length - 1)} cy={toY(portIndexed[portIndexed.length - 1].indexed)} r="3" fill="#3b82f6" />}
            {/* Hover crosshair + tooltip */}
            {hoverIdx != null && hoverIdx < portIndexed.length && (() => {
              const hp = portIndexed[hoverIdx];
              const hx = toX(hoverIdx);
              const portVal = hp.indexed;
              // Build benchmark values at this date
              const benchVals: { name: string; val: number; color: string }[] = [];
              for (const [name, pts] of Object.entries(benchIndexed)) {
                const closest = pts[onOrBefore(pts, hp.date)];
                if (!closest) continue;
                benchVals.push({ name, val: closest.indexed, color: benchColors[name] || "#8b949e" });
              }
              const tipW = 160;
              const tipH = 16 + 11 * (1 + benchVals.length);
              const tipX = hx < W / 2 ? hx + 8 : hx - tipW - 8;
              return (
                <g>
                  <line x1={hx} y1={PAD.t} x2={hx} y2={H - PAD.b} stroke="#6b7280" strokeWidth="0.8" strokeDasharray="3,2" />
                  <circle cx={hx} cy={toY(portVal)} r="3" fill="#3b82f6" stroke="white" strokeWidth="1" />
                  {benchVals.map((b) => (
                    <circle key={b.name} cx={hx} cy={toY(b.val)} r="2.5" fill={b.color} stroke="white" strokeWidth="1" />
                  ))}
                  <rect x={tipX} y={PAD.t + 2} width={tipW} height={tipH} rx="4" fill="rgba(17,24,39,0.9)" />
                  <text x={tipX + 6} y={PAD.t + 14} fill="#d1d5db" fontSize="8" fontFamily="monospace">{hp.date}</text>
                  <text x={tipX + 6} y={PAD.t + 25} fill="#93c5fd" fontSize="8" fontFamily="monospace">
                    Portfolio {(portVal - 100) >= 0 ? "+" : ""}{(portVal - 100).toFixed(1)}%
                  </text>
                  {benchVals.map((b, i) => (
                    <text key={b.name} x={tipX + 6} y={PAD.t + 36 + i * 11} fill={b.color} fontSize="8" fontFamily="monospace">
                      {b.name} {(b.val - 100) >= 0 ? "+" : ""}{(b.val - 100).toFixed(1)}%
                    </text>
                  ))}
                </g>
              );
            })()}
          </svg>
          {/* Legend */}
          <div className="flex flex-wrap gap-4 mt-2 text-xs font-mono">
            <span className="flex items-center gap-1.5"><span className="w-4 h-0.5 bg-blue-500 inline-block" /> {portLabel} {windowRet > 0 ? "+" : ""}{windowRet.toFixed(1)}%</span>
            {Object.entries(benchIndexed).map(([name, pts]) => (
              <span key={name} className="flex items-center gap-1.5">
                <span className="w-4 h-0.5 inline-block" style={{ borderTop: `1.5px dashed ${benchColors[name]}`, height: 0 }} />
                {name} {((pts[pts.length - 1].indexed - 100) > 0 ? "+" : "")}{(pts[pts.length - 1].indexed - 100).toFixed(1)}%
              </span>
            ))}
          </div>
          {alphas.length > 0 && (
            <div className="text-[10px] font-mono text-gray-400 mt-1">
              {locale === "zh" ? "超额收益（共同收盘日）" : "Excess return at shared close"}: {alphas.join(" · ")}
            </div>
          )}
        </div>
      </>
    );
  }

  // ── Absolute NAV mode (no benchmarks) ──
  const capitalLabel = annual ? (locale === "zh" ? "期初净资产 + 净入金" : "Opening NAV + net flows") : "Capital";
  const navVals = filteredNav.map((p) => p.net_asset_value);
  const capVals = filteredNav.map((p) => p.capital_invested);
  const allVals = [...navVals, ...capVals];
  const yMin = Math.min(...allVals) * 0.98;
  const yMax = Math.max(...allVals) * 1.02;
  const yRange = yMax - yMin || 1;

  const toX = (i: number) => PAD.l + (i / (filteredNav.length - 1)) * cw;
  const toY = (v: number) => PAD.t + (1 - (v - yMin) / yRange) * ch;

  const navPath = filteredNav.map((_, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(navVals[i]).toFixed(1)}`).join(" ");
  const capPath = filteredNav.map((_, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(capVals[i]).toFixed(1)}`).join(" ");

  const pnlFillPath = [
    ...filteredNav.map((_, i) => `${i === 0 ? "M" : "L"}${toX(i).toFixed(1)},${toY(navVals[i]).toFixed(1)}`),
    ...filteredNav.map((_, i) => `L${toX(filteredNav.length - 1 - i).toFixed(1)},${toY(capVals[filteredNav.length - 1 - i]).toFixed(1)}`),
    "Z"
  ].join(" ");

  const yTicks = 5;
  const yLabels = Array.from({ length: yTicks + 1 }, (_, i) => yMin + (yRange * i) / yTicks);
  const xCount = Math.min(6, filteredNav.length);
  const xLabels = Array.from({ length: xCount }, (_, i) => {
    const idx = Math.round((i / (xCount - 1)) * (filteredNav.length - 1));
    return { x: toX(idx), label: filteredNav[idx]?.date.slice(2, 10) };
  });

  return (
    <>
      <SectionTitle
        note={annual ? (locale === "zh"
          ? `自 ${annual.dietz_start} 起，虚线表示期初净资产加期间净入金，阴影表示期间净盈亏。`
          : `Since ${annual.dietz_start}, the dashed line tracks opening NAV plus net flows. Shading shows period P&L.`)
          : locale === "zh"
          ? "* Portfolio NAV = 净资产值 (资产总值 − 杠杆)。Net P&L = NAV − Capital\n* Capital = 实收资本 = 期初冻结值 + 累计净入金流水（出金全额扣减，含已消费利润的累计盈亏保留在 Net P&L 中）\n* 阴影区域 = Net P&L (NAV 与 Capital 之间差值)"
          : "* Portfolio NAV = Net Asset Value (Total Assets − Leverage). Net P&L = NAV − Capital\n* Capital = paid-in capital: frozen opening value + net recorded flows (withdrawals deduct in full, so Net P&L keeps lifetime profit incl. consumed)\n* Shaded area = Net P&L (gap between NAV and Capital)"}>
        {locale === "zh" ? "业绩走势" : "Performance"}
      </SectionTitle>

      <div className="flex flex-wrap items-center gap-2 mb-3">
        <span className={pillCls(false)} onClick={() => setView("twr")}>{locale === "zh" ? "净值 (TWR)" : "Unit NAV (TWR)"}</span>
        <span className={pillCls(true)}>{locale === "zh" ? "金额 ¥" : "NAV ¥"}</span>
        <span className="text-gray-300 dark:text-gray-700">|</span>
        {rangeOptions.map((r) => <button key={r} onClick={() => setRange(r)} className={pillCls(range === r)}>{r}</button>)}
      </div>

      <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 p-4 mb-2">
        <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} className="w-full cursor-crosshair" style={{ maxHeight: 300 }}
          onMouseMove={(e) => {
            const svg = svgRef.current; if (!svg) return;
            const rect = svg.getBoundingClientRect();
            const svgX = ((e.clientX - rect.left) / rect.width) * W;
            const idx = Math.round(((svgX - PAD.l) / cw) * (filteredNav.length - 1));
            setHoverIdx(Math.max(0, Math.min(filteredNav.length - 1, idx)));
          }}
          onMouseLeave={() => setHoverIdx(null)}>
          {yLabels.map((v) => (
            <g key={v}>
              <line x1={PAD.l} y1={toY(v)} x2={W - PAD.r} y2={toY(v)} stroke="#e5e7eb" strokeWidth="0.3" strokeDasharray="3,3" opacity="0.5" />
              <text x={PAD.l - 5} y={toY(v) + 3} textAnchor="end" fill="#9ca3af" fontSize="8" fontFamily="monospace">
                {v >= 1000000 ? `${(v / 1000000).toFixed(1)}M` : v >= 1000 ? `${(v / 1000).toFixed(0)}K` : v.toFixed(0)}
              </text>
            </g>
          ))}
          {xLabels.map(({ x, label }) => (
            <text key={label} x={x} y={H - 5} textAnchor="middle" fill="#9ca3af" fontSize="8" fontFamily="monospace">{label}</text>
          ))}
          <path d={pnlFillPath} fill={lastPnl >= 0 ? "rgba(239,68,68,0.08)" : "rgba(34,197,94,0.08)"} />
          <path d={capPath} fill="none" stroke="#9ca3af" strokeWidth="1" strokeDasharray="4,3" opacity="0.7" />
          <path d={navPath} fill="none" stroke="#3b82f6" strokeWidth="2" />
          <circle cx={toX(filteredNav.length - 1)} cy={toY(lastNav)} r="3" fill="#3b82f6" />
          <circle cx={toX(filteredNav.length - 1)} cy={toY(lastCap)} r="2.5" fill="#9ca3af" />
          {/* Hover crosshair + tooltip */}
          {hoverIdx != null && hoverIdx < filteredNav.length && (() => {
            const hp = filteredNav[hoverIdx];
            const hx = toX(hoverIdx);
            const hNav = hp.net_asset_value;
            const hCap = hp.capital_invested;
            const hPnl = hNav - hCap;
            const hPct = hCap > 0 ? (hPnl / hCap) * 100 : 0;
            const tipX = hx < W / 2 ? hx + 8 : hx - 155;
            return (
              <g>
                <line x1={hx} y1={PAD.t} x2={hx} y2={H - PAD.b} stroke="#6b7280" strokeWidth="0.8" strokeDasharray="3,2" />
                <circle cx={hx} cy={toY(hNav)} r="3" fill="#3b82f6" stroke="white" strokeWidth="1" />
                <circle cx={hx} cy={toY(hCap)} r="2.5" fill="#9ca3af" stroke="white" strokeWidth="1" />
                <rect x={tipX} y={PAD.t + 2} width="148" height="52" rx="4" fill="rgba(17,24,39,0.9)" />
                <text x={tipX + 6} y={PAD.t + 14} fill="#d1d5db" fontSize="8" fontFamily="monospace">{hp.date}</text>
                <text x={tipX + 6} y={PAD.t + 25} fill="#93c5fd" fontSize="8" fontFamily="monospace">NAV ¥{formatNumber(hNav)}</text>
                <text x={tipX + 6} y={PAD.t + 36} fill="#d1d5db" fontSize="8" fontFamily="monospace">{annual ? "Base" : "Capital"} ¥{formatNumber(hCap)}</text>
                <text x={tipX + 6} y={PAD.t + 47} fill={hPnl >= 0 ? "#fca5a5" : "#86efac"} fontSize="8" fontFamily="monospace">
                  P&L ¥{pnlSign(hPnl)} {!annual && `(${pctStr(hPct)})`}
                </text>
              </g>
            );
          })()}
        </svg>

        <div className="flex flex-wrap gap-4 mt-2 text-xs font-mono">
          <span className="flex items-center gap-1.5"><span className="w-4 h-0.5 bg-blue-500 inline-block" /> Portfolio NAV: ¥{formatNumber(lastNav)}</span>
          <span className="flex items-center gap-1.5">
            <span className="w-4 h-0.5 bg-gray-400 inline-block" style={{ borderTop: "1.5px dashed #9ca3af", height: 0 }} /> {capitalLabel} ¥{formatNumber(lastCap)}
          </span>
          <span className={`${pnlColor(lastPnl)}`}>
            Net P&L ¥{pnlSign(lastPnl)} ({annual ? `Dietz ${pctStr(annual.dietz)}` : lastCap > 0 ? pctStr((lastPnl / lastCap) * 100) : "—"})
          </span>
        </div>
      </div>
    </>
  );
}
