"use client";

import Link from "next/link";
import Navbar from "@/components/Navbar";
import PortfolioPreview from "@/components/PortfolioPreview";
import React, { useState, useEffect, useCallback, useMemo } from "react";
import { bookDate, openingDate, dailyStats, dailyCoverage, weeklyResult } from "@/lib/portfolio-comparison";
import { createPortfolioHistory } from "@/lib/portfolio-history";
import { needsQuoteRecovery, scheduleQuoteRecovery } from "@/lib/portfolio-recovery";
import { formatNumber } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { useSettings } from "@/lib/settings";
import { useAuth } from "@/lib/auth-context";
import {
  getPortfolioStatus,
  getPortfolioHoldings,
  getClosedTrades,
  getSnapshots,
  getNavHistory,
  getBenchmarks,
  getFxImpact,
  getIbkrRecon,
  getDividends,
  type DividendLedger,
  type IbkrRecon,
  getAllFlows,
  type PortfolioData,
  type PortfolioHolding,
  type ClosedTrade,
  type Snapshot,
  downloadPortfolioExcel,
  listPortfolios,
  switchPortfolio,
  type PortfolioInfo,
} from "@/lib/api";
import { IbkrReconBanner } from "./IbkrReconBanner";
import { pnlColor, pnlSign, pctStr, mktLabel, mktColor, sortMarkets } from "./PortfolioUI";
import { HeroSummary } from "./HeroSummary";
import { HoldingsTable, CashTable } from "./Holdings";
import { RiskAlertBanner, RiskStressSection, SustainabilitySection } from "./RiskSection";
import { PerformanceSection } from "./PerformanceSection";
import { ReturnAttribution } from "./ReturnAttribution";
import { PnlJournal, ClosedTradesSection, DividendJournal } from "./Journals";
import { OnboardingCard, SetupTipsBanner } from "./Onboarding";
import { DataPanel } from "./DataPanel";
import { EventsSection } from "./EventsSection";

function netReturnCaption(summary: PortfolioData["summary"], zh: boolean) {
  const { ytd_mwr: rate, ytd_mwr_start: start } = summary;
  if (summary.report_year == null) return zh ? "需重启新版后端" : "Updated backend required";
  if (summary.year_gap) return zh ? "缺少年初快照" : "Opening NAV missing";
  if (summary.stale_price_count) return (zh ? "报价缺失或过期 · " : "Missing or stale quotes · ") + summary.stale_price_count;
  if (summary.ytd_net_pnl == null) return zh ? "缺少有效期初净值" : "Opening NAV unavailable";
  if (rate == null || !Number.isFinite(rate) || !start) return zh ? "资金加权收益率暂不可用" : "Money-weighted return unavailable";
  const period = zh ? "自 " + start + " 收盘" : "Since " + start + " close";
  return pctStr(rate) + (zh ? " 资金加权 (Dietz)" : " money-wtd. (Dietz)") + "\n" + period;
}

function KpiCard({ label, value, sub, subColor }: {
  label: string; value: string; sub?: string; subColor?: string;
}) {
  return (
    <div className="flex-1 min-w-[130px] p-3 rounded-lg bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
      <div className="text-[10px] text-gray-500 dark:text-gray-400 uppercase tracking-wider mb-0.5">{label}</div>
      <div className="text-base sm:text-lg break-words font-semibold font-mono text-gray-900 dark:text-white leading-tight">{value}</div>
      {sub && <div className={`text-xs font-mono mt-0.5 whitespace-pre-line ${subColor || "text-gray-500"}`}>{sub}</div>}
    </div>
  );
}

// ══════════════════════════════════════════
// FX Banner
// ══════════════════════════════════════════

function FxBanner({ fx }: { fx: Record<string, number> }) {
  const pairs: [string, string, number][] = [["USD/CNY", "USD", 4], ["HKD/CNY", "HKD", 4], ["JPY/CNY", "JPY", 5]];
  return (
    <span className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] font-mono text-gray-500">
      {pairs.map(([label, cur, dec]) => (
        <span key={cur}>{label} <span className="text-gray-600 dark:text-gray-400">{fx[cur] ? fx[cur].toFixed(dec as number) : "—"}</span></span>
      ))}
    </span>
  );
}

// ══════════════════════════════════════════
// Per-market P&L Strip
// ══════════════════════════════════════════

function AllocationBar({ title, items }: {
  title: string;
  items: { label: string; value: number; color: string }[];
}) {
  const total = items.reduce((s, i) => s + i.value, 0);
  if (total <= 0) return null;
  return (
    <div className="flex-1 min-w-[200px]">
      <div className="text-[10px] text-gray-500 uppercase tracking-wider mb-1">{title}</div>
      <div className="flex rounded overflow-hidden h-5 mb-1.5">
        {items.map((it) => {
          const pct = (it.value / total) * 100;
          if (pct < 0.5) return null;
          return (
            <div key={it.label} style={{ width: `${pct}%`, backgroundColor: it.color }}
              className="relative group flex items-center justify-center text-white text-[8px] font-semibold overflow-hidden">
              {pct >= 12 && <span className="truncate px-0.5">{it.label} {pct.toFixed(0)}%</span>}
              <div className="absolute bottom-full mb-1 left-1/2 -translate-x-1/2 hidden group-hover:block z-50 bg-gray-900 text-white rounded px-2 py-1 text-[10px] whitespace-nowrap shadow-lg">
                {it.label}: ¥{formatNumber(it.value)} ({pct.toFixed(1)}%)
              </div>
            </div>
          );
        })}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0 text-[10px] font-mono text-gray-500">
        {items.map((it) => (
          <span key={it.label} className="flex items-center gap-1">
            <span className="w-2 h-2 rounded-sm" style={{ backgroundColor: it.color }} />
            {it.label} {((it.value / total) * 100).toFixed(0)}%
          </span>
        ))}
      </div>
    </div>
  );
}

export default function PortfolioPage() {
  const { t, locale } = useI18n();
  const { fmpApiKey } = useSettings();
  const { user, loading: authLoading } = useAuth();

  // On production, require login for portfolio
  const [isLocal, setIsLocal] = useState(false);
  useEffect(() => {
    const h = window.location.hostname;
    setIsLocal(h === "localhost" || h === "127.0.0.1");
  }, []);
  const needsLogin = !authLoading && !user && !isLocal;
  const canLoad = isLocal || !!user;

  const requestId = React.useRef(0);
  const retryAfter = React.useRef(0);
  const [available, setAvailable] = useState<boolean | null>(null);
  const [data, setData] = useState<PortfolioData | null>(null);
  const history = useMemo(() => data && createPortfolioHistory({
    getSnapshots, getNavHistory, getFxImpact, getBenchmarks, getAllFlows,
  }), [data]);
  const hasBook = !!data && (data.holdings.length > 0 || data.summary.has_records);
  const year = data?.summary.report_year ?? Number(bookDate().slice(0, 4));
  const updated = data?.summary.valued_at?.slice(0, 16).replace("T", " ");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [panelOpen, setPanelOpen] = useState(false);
  const [panelInitialTab, setPanelInitialTab] = useState<"edit" | "close" | "cash" | "flows" | "settings">("edit");
  const [reconRevision, setReconRevision] = useState(0);
  const [ibkrRecon, setIbkrRecon] = useState<IbkrRecon | null>(null);
  const riskData = data?.risk ?? (hasBook ? {} : null);
  const [panelEditHolding, setPanelEditHolding] = useState<PortfolioHolding | null>(null);
  const [panelTradeTarget, setPanelTradeTarget] = useState<PortfolioHolding | null>(null);
  const [panelTradeDir, setPanelTradeDir] = useState<"buy" | "sell" | null>(null);
  const [panelFlowDir, setPanelFlowDir] = useState<"in" | "out" | null>(null);
  const [fabOpen, setFabOpen] = useState(false);
  const openTrade = (h: PortfolioHolding | null, dir: "buy" | "sell") => {
    setPanelTradeTarget(h); setPanelTradeDir(dir); setPanelInitialTab("close"); setPanelOpen(true); setFabOpen(false);
  };
  const openFlow = (dir: "in" | "out") => {
    setPanelFlowDir(dir); setPanelInitialTab("flows"); setPanelOpen(true); setFabOpen(false);
  };
  const [portfolios, setPortfolios] = useState<PortfolioInfo[]>([]);
  const activePortfolio = portfolios.find((p) => p.active)?.name || "";
  useEffect(() => {
    let active = true;
    setIbkrRecon(null);
    if (!canLoad || !hasBook || !portfolios.length) return;
    getIbkrRecon().then((r) => {
      if (active && (r.unavailable || r.diffs)) setIbkrRecon(r as IbkrRecon);
    }).catch(() => {
      if (active) setIbkrRecon({unavailable: true, reason: "api_error"} as IbkrRecon);
    });
    return () => { active = false; };
  }, [canLoad, hasBook, activePortfolio, portfolios.length, reconRevision]);
  const [refreshKey, setRefreshKey] = useState(0);
  const [pageTab, setPageTab] = useState<"overview" | "holdings" | "performance" | "risk" | "trades" | "events">("overview");


  const load = useCallback(async (signal?: AbortSignal) => {
    const id = ++requestId.current;
    try { setLoading(true); setError(null);
      const pList = await listPortfolios(signal);
      const status = await getPortfolioStatus(signal);
      if (signal?.aborted || id !== requestId.current) return;
      setAvailable(status.available);
      setPortfolios(pList);
      if (!status.available) { setData(null); return; }
      const fresh = await getPortfolioHoldings(signal);
      if (signal?.aborted || id !== requestId.current) return;
      setData(fresh);
      setRefreshKey(k => k + 1);
    } catch (e: unknown) {
      if (signal?.aborted || id !== requestId.current) return;
      setData(null);
      setError(e instanceof Error ? e.message : "Failed to load");
    }
    finally { if (!signal?.aborted && id === requestId.current) setLoading(false); }
  }, []);

  // Silent refresh — only re-fetch holdings without full loading state (used by DataPanel after edits)
  const silentRefresh = useCallback(async () => {
    const id = ++requestId.current;
    try {
      const next = await getPortfolioHoldings();
      if (id !== requestId.current) return;
      setData(next);
      setError(null);
      setRefreshKey(k => k + 1);
    } catch (err) {
      if (id === requestId.current) {
        setData(null);
        setError(err instanceof Error ? err.message : "Refresh failed");
      }
    } finally { if (id === requestId.current) setLoading(false); }
  }, []);

  useEffect(() => {
    if (!canLoad) return;
    const ac = new AbortController();
    load(ac.signal);
    return () => ac.abort();
  }, [load, canLoad]);

  const degraded = !!data && needsQuoteRecovery(data.summary, data.holdings.length);
  useEffect(() => {
    if (!canLoad || !hasBook || !degraded || loading || panelOpen) return;
    const id = requestId.current;
    return scheduleQuoteRecovery(async signal => {
      if (id !== requestId.current) return true;
      const next = await getPortfolioHoldings(signal);
      if (signal.aborted || id !== requestId.current) return true;
      setData(next);
      return !needsQuoteRecovery(next.summary, next.holdings.length);
    });
  }, [activePortfolio, canLoad, hasBook, degraded, loading, panelOpen]);

  useEffect(() => {
    if (!hasBook || panelOpen) return;
    let prev = bookDate();
    const check = () => {
      if (document.hidden) return;
      const next = bookDate();
      const hour = new Date(Date.now() + 2*3600000).getUTCHours();
      const settled = data?.summary.year_gap && next.endsWith("-01-01") && hour < 3
        && !loading && Date.now() >= retryAfter.current;
      if (next !== prev || Number(next.slice(0, 4)) !== year || settled) {
        prev = next;
        retryAfter.current = Date.now() + 5 * 60000;
        void load();
      }
    };
    const timer = window.setInterval(check, 60000);
    document.addEventListener("visibilitychange", check);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", check); };
  }, [year, hasBook, panelOpen, load, loading, data?.summary.year_gap]);

  const handleSwitchPortfolio = useCallback(async (name: string) => {
    if (name === activePortfolio || loading || panelOpen) return;
    ++requestId.current;
    setLoading(true);
    setData(null);
    setIbkrRecon(null);
    setAllClosedTrades([]);
    setRealizedPnl(null);
    setDividendLedger(null);
    setRecentCloses([]);
    setPanelEditHolding(null);
    setPanelTradeTarget(null);
    setFabOpen(false);
    try {
      const key = portfolios.find(p => p.name === name)?.key;
      if (!key) throw new Error("无法确认账本，请刷新");
      await switchPortfolio(name, key);
      setPortfolios(prev => prev.map(p => ({...p, active: p.key === key})));
      await silentRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Switch failed");
      setLoading(false);
    }
  }, [activePortfolio, loading, panelOpen, portfolios, silentRefresh]);

  // ── Derived async state: snapshots + closed trades (single fetch on data change) ──
  const [allClosedTrades, setAllClosedTrades] = useState<ClosedTrade[]>([]);
  const [realizedPnl, setRealizedPnl] = useState<number | null>(null);
  const [dividendLedger, setDividendLedger] = useState<Partial<DividendLedger> | null>(null);
  const [recentCloses, setRecentCloses] = useState<Snapshot[]>([]);
  const closedCount = allClosedTrades.length;
  useEffect(() => {
    if (!canLoad || !hasBook) return;
    let current = true;
    getDividends().then(d => { if (current) setDividendLedger(d); })
      .catch(() => { if (current) setDividendLedger(null); });
    return () => { current = false; };
  }, [refreshKey, canLoad, hasBook]);

  useEffect(() => {
    if (!history || !hasBook || !canLoad) return;
    const ac = new AbortController();
    const cancelled = () => ac.signal.aborted;

    const fetchDerived = async () => {
      const [snaps, trades] = await Promise.all([
        history.recent().catch(() => []), getClosedTrades(ac.signal).catch(() => null),
      ]);
      if (cancelled()) return;

      // ── Closed trades ──
      setAllClosedTrades(trades ?? []);
      setRealizedPnl(trades?.every(t => t.realized_pnl_cny != null)
        ? trades.reduce((s, t) => s + t.realized_pnl_cny!, 0) : null);

      setRecentCloses(snaps);
    };
    void fetchDerived();
    return () => ac.abort();
  }, [history, hasBook, canLoad]);

  const { weeklyPnl, weeklyPct } = useMemo(
    () => weeklyResult(recentCloses, data?.summary, bookDate()), [data, recentCloses],
  );

  // YTD per-market — unrealized P&L from holdings + realized P&L from closed trades
  const ytdByMkt = useMemo(() => {
    if (!data || data.summary.ytd_missing || data.summary.year_gap) return [];
    const map: Record<string, { pnl: number; cost: number }> = {};
    for (const h of data.holdings) {
      if (h.ytd_pnl_cny == null) continue;
      if (!map[h.market]) map[h.market] = { pnl: 0, cost: 0 };
      map[h.market].pnl += h.ytd_pnl_cny;
      map[h.market].cost += h.market_value_cny - h.ytd_pnl_cny;
    }
    // Add YTD realized P&L from closed trades (by market)
    const ytdRealized = data.ytd_realized_by_market;
    if (ytdRealized) {
      for (const [mkt, rpl] of Object.entries(ytdRealized)) {
        if (!map[mkt]) map[mkt] = { pnl: 0, cost: 0 };
        map[mkt].pnl += rpl;
      }
    }
    return sortMarkets(Object.keys(map)).map((m) => ({
      market: m, pnl: map[m].pnl, pct: map[m].cost > 0 && !ytdRealized?.[m] ? (map[m].pnl / map[m].cost) * 100 : undefined,
    }));
  }, [data]);

  // Preserve missing markets and label partial amounts. Never calculate a
  // portfolio-wide percentage on an incomplete subset of positions.
  const dailyRows = useMemo(() => [...(data?.holdings ?? []), ...(data?.daily_closed ?? [])], [data]);
  const dayByMkt = useMemo(() => {
    const groups = new Map<string, typeof dailyRows>();
    for (const row of dailyRows) {
      if (!groups.has(row.market)) groups.set(row.market, []);
      groups.get(row.market)!.push(row);
    }
    return sortMarkets([...groups.keys()]).map(market => ({market, ...dailyStats(groups.get(market)!)}));
  }, [dailyRows]);
  const daily = dailyStats(dailyRows);
  const dailyStatus = dailyCoverage(daily.covered, daily.total, locale === "zh");

  // Allocation data
  const allocByMkt = useMemo(() => {
    if (!data) return [];
    const map: Record<string, number> = {};
    for (const h of data.holdings) { map[h.market] = (map[h.market] || 0) + h.market_value_cny; }
    return sortMarkets(Object.keys(map)).map((m) => ({ label: mktLabel(m, locale), value: map[m], color: mktColor(m) }));
  }, [data, locale]);

  const allocByCur = useMemo(() => {
    if (!data) return [];
    const curColors: Record<string, string> = { CNY: "#3b82f6", USD: "#10b981", HKD: "#f59e0b", JPY: "#ef4444" };
    const map: Record<string, number> = {};
    for (const h of data.holdings) { map[h.currency] = (map[h.currency] || 0) + h.market_value_cny; }
    return Object.entries(map).sort((a, b) => b[1] - a[1]).map(([c, v]) => ({ label: c, value: v, color: curColors[c] || "#6b7280" }));
  }, [data]);

  const allocBySector = useMemo(() => {
    if (!data) return [];
    const sectorColors: Record<string, string> = {
      "Consumer Cyclical": "#3b82f6", "Consumer Defensive": "#6366f1", "Technology": "#10b981",
      "Financial Services": "#f59e0b", "Industrials": "#8b5cf6", "Basic Materials": "#ef4444",
      "Energy": "#f97316", "Communication Services": "#ec4899", "Healthcare": "#14b8a6",
      "Real Estate": "#a855f7", "Utilities": "#64748b",
    };
    const map: Record<string, number> = {};
    for (const h of data.holdings) {
      const s = h.sector || (locale === "zh" ? "未分类" : "Other");
      map[s] = (map[s] || 0) + h.market_value_cny;
    }
    return Object.entries(map).sort((a, b) => b[1] - a[1]).map(([s, v], i) => ({
      label: s, value: v, color: sectorColors[s] || ["#6b7280", "#94a3b8", "#78716c", "#a1a1aa"][i % 4],
    }));
  }, [data, locale]);

  // Net Assets breakdown: Stock / ETF / Cash — percentages of net_assets, sum = 100%
  const netAssetsSub = useMemo(() => {
    if (!data) return "";
    const na = data.summary.net_assets;
    if (!na || na <= 0) return "";
    const stockVal = data.holdings.filter((h) => !["ETF", "基金"].includes(h.sector)).reduce((s, h) => s + h.market_value_cny, 0);
    const etfVal = data.holdings.filter((h) => ["ETF", "基金"].includes(h.sector)).reduce((s, h) => s + h.market_value_cny, 0);
    // Cash = net_assets - stock - etf (ensures sum = 100%)
    const cashVal = na - stockVal - etfVal;
    const parts: string[] = [];
    const pct = (v: number) => `${(v / na * 100).toFixed(0)}%`;
    if (stockVal > 0) parts.push(`Stock ${pct(stockVal)}`);
    if (etfVal > 0) parts.push(`ETF ${pct(etfVal)}`);
    parts.push(`Cash ${pct(cashVal)}`);
    return parts.join(" · ");
  }, [data]);

  if (needsLogin) {
    // Product preview instead of a bare lock — visitors see what the
    // tracker does (sample data) before being asked to register
    return (
      <>
        <Navbar />
        <PortfolioPreview />
      </>
    );
  }

  return (
    <>
      <Navbar />
      <main className="max-w-[1400px] mx-auto px-4 py-4">
        {/* Header */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 mb-3">
          <h2 className="text-xl font-bold text-gray-900 dark:text-white m-0">{locale === "zh" ? "投资组合" : "Portfolio Tracker"}</h2>
          {portfolios.length > 1 && (
            <select disabled={loading || panelOpen} value={activePortfolio}
              onChange={(e) => handleSwitchPortfolio(e.target.value)}
              className="text-[11px] px-2 py-0.5 rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 text-gray-700 dark:text-gray-300 cursor-pointer">
              {portfolios.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
            </select>
          )}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 order-last w-full xl:order-none xl:w-auto text-[11px] text-slate-500">
            {updated && <span>{updated} · {locale === "zh" ? "北京时间 · 人民币" : "Beijing · CNY"}</span>}
            {data?.fx && <FxBanner fx={data.fx} />}
          </div>
          <div className="ml-auto flex flex-wrap gap-1.5 whitespace-nowrap">
            <button disabled={!data || loading} onClick={() => { setPanelEditHolding(null); setPanelOpen(true); }} className="px-3 py-1 text-xs border border-gray-300 dark:border-gray-700 rounded hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors">
              {locale === "zh" ? "管理" : "Manage"}
            </button>
            {data && hasBook && (
              <button onClick={async () => { try { await downloadPortfolioExcel(); } catch { alert("Export failed"); } }}
                className="px-3 py-1 text-xs border border-gray-300 dark:border-gray-700 rounded hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors"
                title={locale === "zh" ? "导出Excel" : "Export Excel"}>
                📥 Excel
              </button>
            )}
            <Link href="/portfolio/guide"
              className="px-2 py-1 text-xs border border-gray-300 dark:border-gray-700 rounded hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors text-gray-600 dark:text-gray-300"
              title={locale === "zh" ? "记账指南" : "Accounting guide"}>
              📖
            </Link>
            <button onClick={() => load()} disabled={loading} className="px-3 py-1 text-xs bg-blue-600 text-white rounded hover:bg-blue-700 disabled:opacity-50 transition-colors">
              {loading ? "..." : (locale === "zh" ? "刷新" : "Refresh")}
            </button>
          </div>
        </div>
        {/* Tab Navigation */}
        {data && hasBook && (
          <div className="flex overflow-x-auto gap-0 border-b border-gray-200 dark:border-gray-700 mb-3">
            {([
              { key: "overview", zh: "概览", en: "Overview" },
              { key: "holdings", zh: "持仓", en: "Holdings" },
              { key: "performance", zh: "表现", en: "Performance" },
              { key: "risk", zh: "风险", en: "Risk" },
              { key: "trades", zh: "日志", en: "Journals" },
              { key: "events", zh: "动态", en: "Events" },
            ] as const).map((tab) => (
              <button key={tab.key}
                onClick={() => setPageTab(tab.key)}
                className={`whitespace-nowrap flex-1 sm:flex-none px-2 sm:px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
                  pageTab === tab.key
                    ? "border-blue-600 text-blue-600 dark:text-blue-400 dark:border-blue-400"
                    : "border-transparent text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300 hover:border-gray-300"
                }`}>
                {locale === "zh" ? tab.zh : tab.en}
              </button>
            ))}
          </div>
        )}

        {loading && !data && (
          <div className="flex items-center justify-center h-64 text-gray-500">
            <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-600 mr-3" />{t.loading}
          </div>
        )}

        {!loading && available === false && (
          <div className="text-center py-20">
            <div className="text-5xl mb-4">📂</div>
            <h2 className="text-xl font-semibold text-gray-700 dark:text-gray-300 mb-2">{locale === "zh" ? "未配置投资组合" : "Portfolio Not Configured"}</h2>
            <p className="text-gray-500 max-w-md mx-auto">{locale === "zh" ? "设置 PORTFOLIO_DB_PATH 环境变量以启用此功能。" : "Set PORTFOLIO_DB_PATH env var to enable."}</p>
          </div>
        )}

        {error && <div className="bg-red-50 dark:bg-red-900/20 text-red-700 dark:text-red-400 rounded-xl p-4 mb-4">{error}</div>}

        {data && !hasBook && (
          <OnboardingCard locale={locale} onRefresh={silentRefresh} onOpenPanel={(tab) => { setPanelInitialTab(tab || "edit"); setPanelOpen(true); }} />
        )}

        {data && hasBook && history && (
          <>
            {data.summary.report_year == null && (
              <div role="alert" className="mb-3 rounded-lg bg-amber-50 px-4 py-3 text-sm text-amber-900">
                {locale === "zh" ? "当前连接的后端缺少新版年度数据。快照可能限于最近 365 条，请从新版启动窗口打开组合。" : "This backend lacks annual data. Snapshots may be limited to 365. Open the page from the updated launcher."}
              </div>
            )}
            {(!!data.summary.stale_price_count || !!data.summary.cached_fx?.length) && (
              <div role="alert" className="mb-3 rounded-lg bg-amber-50 px-4 py-2 text-sm text-amber-900">
                {!!data.summary.stale_price_count && (locale === "zh"
                  ? `行情缺失或过期 ${data.summary.stale_price_count} 笔，其中 ${data.summary.cost_fallback_count} 笔暂按成本。资产和风险仅供估算，暂停盘中回报。`
                  : `${data.summary.stale_price_count} missing or stale quotes, ${data.summary.cost_fallback_count} marked at cost. NAV and risk are estimates. Live returns withheld.`)}
                {!!data.summary.cached_fx?.length && (locale === "zh" ? " 使用缓存汇率 " : " Cached FX ") + data.summary.cached_fx.join(", ")}
              </div>
            )}
            {/* Setup tips banner — shown after import until dismissed */}
            <SetupTipsBanner locale={locale} data={data} onOpenPanel={(tab) => { setPanelInitialTab(tab); setPanelOpen(true); }} />
            {ibkrRecon && (
              <IbkrReconBanner
                recon={ibkrRecon}
                locale={locale}
                onApplied={(next) => {
                  setIbkrRecon(next && (next.diffs || next.unavailable) ? (next as IbkrRecon) : null);
                  silentRefresh();
                }}
              />
            )}
            <RiskAlertBanner risk={riskData} locale={locale} onGoRisk={() => setPageTab("risk")} />

            {/* ════════ OVERVIEW TAB ════════ */}
            {pageTab === "overview" && (
              <>
                {(data.summary.year_gap || !!data.summary.ytd_missing) && (
                  <div role="status" className="mb-3 rounded-lg bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
                    {data.summary.year_gap && (locale === "zh"
                      ? `${year} 年初净值待核对。请检查 ${openingDate(year)} 收盘快照，暂不展示全年回报。`
                      : `Check the ${openingDate(year)} closing NAV. YTD return is unavailable.`)}
                    {!!data.summary.ytd_missing && (locale === "zh"
                      ? ` ${data.summary.ytd_missing} 笔持仓缺少年初基准或报价，证券归因暂不汇总。`
                      : ` Missing prices or opening values for ${data.summary.ytd_missing} positions.`)}
                  </div>
                )}
                {data.summary.annual_records?.[0]?.opening_only ? (
                  <button type="button" onClick={() => setPageTab("performance")}
                    className="w-full mb-4 p-4 text-left rounded-xl border border-gray-200 dark:border-gray-800 hover:border-blue-300">
                    <span className="text-xs text-gray-500">{year} TWR · {data.summary.year_open_date}</span>
                    <span className="block text-2xl font-semibold">{data.summary.annual_records[0].twr?.toFixed(1)}%</span>
                    <span className="text-sm">{locale === "zh" ? "期初单位净值" : "Opening NAV"} {data.summary.unit_nav?.toFixed(4)}</span>
                    <span className="ml-3 text-xs text-gray-500">{locale === "zh"
                      ? "休市中，业绩按上年收盘计算。资产余额按当前汇率折算。"
                      : "Markets closed. Returns use the year-end close. Balances use current FX."}</span>
                  </button>
                ) : <HeroSummary history={history} partial={!!data.summary.year_gap} key={year + activePortfolio} year={year} pricedDate={data.summary.unit_nav_priced_on} locale={locale} onGoPerformance={() => setPageTab("performance")}
                  unitNav={data.summary.unit_nav} unitNavEst={data.summary.annual_records?.[0]?.closing_nav ?? data.summary.unit_nav_est}
                  unitNavDate={data.summary.unit_nav_date} ytdMwr={data.summary.ytd_mwr} />}
                {/* ── KPI Row 1: Asset Overview ── */}
                <div className="flex flex-wrap gap-2 mb-2">
                  <KpiCard label={locale === "zh" ? "资产总值" : "Total Assets"} value={`¥${formatNumber(data.summary.equity_cny + data.summary.cash_cny)}`}
                    sub={locale === "zh" ? "权益 + 现金" : "Equity + Cash"} />
                  <KpiCard label={locale === "zh" ? "资产净值" : "Net Assets"} value={`¥${formatNumber(data.summary.net_assets)}`}
                    sub={netAssetsSub} />
                  {data.summary.leverage_cny > 0 && (
                    <KpiCard label={locale === "zh" ? "杠杆" : "Leverage"} value={`¥${formatNumber(data.summary.leverage_cny)}`} subColor="text-red-500" />
                  )}
                  <KpiCard label={locale === "zh" ? "现金" : "Cash"} value={`¥${formatNumber(data.summary.cash_cny)}`} />
                  <KpiCard label={locale === "zh" ? "持仓数" : "Positions"} value={String(data.holdings.length)}
                    sub={`${new Set(data.holdings.map((h) => h.market)).size} ${locale === "zh" ? "个市场" : "markets"}`} />
                </div>

                {/* ── KPI Row 2: P&L Metrics ── */}
                <div className="flex flex-wrap gap-2 mb-2">
                  <KpiCard label={locale === "zh" ? "未实现盈亏" : "Unrealized P&L"} value={`¥${pnlSign(data.summary.total_pnl_cny)}`}
                    sub={pctStr(data.summary.total_pnl_pct)} subColor={pnlColor(data.summary.total_pnl_cny)} />
                  {realizedPnl != null && (
                    <KpiCard label={locale === "zh" ? "已实现盈亏" : "Realized P&L"} value={`¥${pnlSign(realizedPnl)}`}
                      sub={`${closedCount} trades`} subColor={pnlColor(realizedPnl)} />
                  )}
                  <KpiCard label={locale === "zh" ? "日盈亏" : "Daily P&L"} value={daily.pnl == null ? "—" : `¥${pnlSign(daily.pnl)}`}
                    sub={dailyStatus || pctStr((() => {
                      if (daily.pnl == null) return null;
                      const base = data.summary.net_assets - daily.pnl;
                      return base > 0 ? daily.pnl / base * 100 : null;
                    })())}
                    subColor={dailyStatus ? "text-amber-600" : pnlColor(daily.pnl)} />
                  {weeklyPnl != null && (
                    <KpiCard label={locale === "zh" ? "本周" : "This Week"}
                      value={`¥${pnlSign(weeklyPnl)}`} sub={pctStr(weeklyPct)} subColor={pnlColor(weeklyPnl)} />
                  )}
                  <KpiCard label={locale === "zh" ? `${year} 组合净盈亏` : `${year} net P&L`}
                    value={data.summary.ytd_net_pnl != null ? `¥${pnlSign(data.summary.ytd_net_pnl)}` : "—"}
                    sub={netReturnCaption(data.summary, locale === "zh")}
                    subColor={data.summary.ytd_mwr != null ? pnlColor(data.summary.ytd_mwr) : undefined} />
                </div>

                {/* ── Per-market P&L Strips ── */}
                {(() => {
                  const allMkts = sortMarkets([...new Set([...dayByMkt.map(x => x.market), ...ytdByMkt.map(x => x.market)])]);
                  const rows: { label: string; items: {market: string; pnl: number | null; pct?: number; covered?: number; total?: number}[] }[] = [
                    { label: locale === "zh" ? "当日证券" : "Daily", items: dayByMkt },
                  ];
                  if (ytdByMkt.length > 0) rows.push({ label: locale === "zh" ? "年内证券" : "YTD", items: ytdByMkt });
                  return (
                    <div className="mb-4 overflow-x-auto">
                      <table className="text-xs font-mono">
                        <tbody>
                          {rows.map((row) => {
                            const map = Object.fromEntries(row.items.map((it) => [it.market, it]));
                            return (
                              <tr key={row.label}>
                                <td className="text-gray-400 opacity-60 whitespace-nowrap w-10 text-right pr-3 py-0.5">{row.label}</td>
                                {allMkts.map((m) => {
                                  const it = map[m];
                                  const pnl = it?.pnl ?? null;
                                  const coverage = dailyCoverage(it?.covered ?? 0, it?.total ?? 0, locale === "zh");
                                  const pct = it?.pct;
                                  return (
                                    <td key={m} className={`whitespace-nowrap pr-4 py-0.5 ${pnl != null && pnl !== 0 ? pnlColor(pnl) : "text-gray-500 dark:text-gray-400"}`}>
                                      {mktLabel(m, locale)} {pnlSign(pnl)}
                                      {coverage && <span className="ml-1 text-amber-700 dark:text-amber-400">{coverage}</span>}
                                      {pct != null && <span className="opacity-70">({pnlSign(pct, 1)}%)</span>}
                                    </td>
                                  );
                                })}
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  );
                })()}

              </>
            )}

            {/* ════════ HOLDINGS TAB ════════ */}
            {pageTab === "holdings" && (
              <>
                {/* ── Asset Allocation — the natural companion of the position list ── */}
                <div className="mt-2 mb-4 p-3 rounded-lg bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
                  <div className="text-[10px] text-gray-500 uppercase tracking-wider mb-2">{locale === "zh" ? "资产配置" : "Asset Allocation"}</div>
                  <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-x-8 gap-y-4">
                    <AllocationBar title={locale === "zh" ? "按市场" : "By Market"} items={allocByMkt} />
                    <AllocationBar title={locale === "zh" ? "按币种" : "By Currency"} items={allocByCur} />
                    {allocBySector.length > 1 && <AllocationBar title={locale === "zh" ? "按行业" : "By Sector"} items={allocBySector} />}
                  </div>
                </div>
                <HoldingsTable holdings={data.holdings} locale={locale}
                  onEdit={(h) => { setPanelEditHolding(h); setPanelOpen(true); }}
                  onTrade={(h, dir) => openTrade(h, dir)} />
                <CashTable cash={data.cash} locale={locale} />
              </>
            )}

            {/* ════════ PERFORMANCE TAB ════════ */}
            {pageTab === "performance" && (
              <>
                <PerformanceSection history={history} key={`perf-${refreshKey}`} locale={locale}
                  records={data.summary.annual_records}
                  liveUnitNav={data.summary.annual_records?.[0]?.opening_only ? null : data.summary.annual_records?.[0]?.closing_nav ?? data.summary.unit_nav_est}
                  liveCapital={data.summary.capital} liveNetAssets={data.summary.stale_price_count ? null : data.summary.net_assets} />
                <ReturnAttribution data={data} holdings={data.holdings} closedTrades={allClosedTrades} dividends={dividendLedger?.by_ticker ?? {}} locale={locale} />
              </>
            )}

            {/* ════════ RISK TAB ════════ */}
            {pageTab === "risk" && (
              <>
                <RiskStressSection locale={locale} risk={riskData} />
                <SustainabilitySection history={history} key={`sust-${refreshKey}`} locale={locale} />
              </>
            )}

            {/* ════════ JOURNALS TAB ════════ */}
            {pageTab === "trades" && (
              <>
                <PnlJournal snapshots={recentCloses} key={`journal-${refreshKey}`} locale={locale} />
                <ClosedTradesSection trades={allClosedTrades} key={`trades-${refreshKey}`} locale={locale} />
                <DividendJournal ledger={dividendLedger} key={`divs-${refreshKey}`} locale={locale} />
              </>
            )}

            {pageTab === "events" && (
              <EventsSection key={`events-${refreshKey}`} locale={locale} fmpApiKey={fmpApiKey} />
            )}

          </>
        )}

        {/* ── Data Management Panel (sidebar) — always available when data loaded ── */}
        {/* ── "+ 记一笔" floating quick-action button ── */}
        {data && hasBook && (
          <div className="fixed bottom-6 right-6 z-40 flex flex-col items-end gap-2">
            {fabOpen && (
              <div className="flex flex-col gap-1.5 mb-1">
                {([
                  { label: locale === "zh" ? "买入" : "Buy", act: () => openTrade(null, "buy"), cls: "bg-red-600 hover:bg-red-700" },
                  { label: locale === "zh" ? "卖出" : "Sell", act: () => openTrade(null, "sell"), cls: "bg-green-600 hover:bg-green-700" },
                  { label: locale === "zh" ? "入金" : "Deposit", act: () => openFlow("in"), cls: "bg-blue-600 hover:bg-blue-700" },
                  { label: locale === "zh" ? "出金" : "Withdraw", act: () => openFlow("out"), cls: "bg-gray-600 hover:bg-gray-700" },
                ]).map((b) => (
                  <button key={b.label} onClick={b.act}
                    className={`px-4 py-2 rounded-full text-white text-sm font-medium shadow-lg transition-colors ${b.cls}`}>
                    {b.label}
                  </button>
                ))}
              </div>
            )}
            <button onClick={() => setFabOpen(!fabOpen)}
              className={`w-12 h-12 rounded-full text-white text-2xl leading-none shadow-lg transition-all ${fabOpen ? "bg-gray-500 rotate-45" : "bg-blue-600 hover:bg-blue-700"}`}
              title={locale === "zh" ? "记一笔" : "Quick action"}>
              +
            </button>
          </div>
        )}

        {data && <DataPanel key={activePortfolio} holdings={data.holdings} data={data} locale={locale} onRefresh={async () => { await silentRefresh(); setReconRevision(k => k + 1); }} open={panelOpen} onClose={() => { setPanelOpen(false); setPanelEditHolding(null); setPanelTradeTarget(null); setPanelTradeDir(null); setPanelFlowDir(null); }} editHolding={panelEditHolding} initialTab={panelInitialTab} tradeTarget={panelTradeTarget} tradeDir={panelTradeDir} flowDir={panelFlowDir} />}
      </main>
    </>
  );
}
