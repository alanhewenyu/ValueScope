"use client";

import { useState, useMemo } from "react";
import { type PortfolioData, type PortfolioHolding, type ClosedTrade } from "@/lib/api";
import { pnlColor, pnlSign, mktLabel, sortMarkets, SectionTitle } from "./PortfolioUI";

// Simple horizontal bar chart renderer
function HBar({ items }: { items: { key: string; label: string; pnl: number }[] }) {
  if (items.length === 0) return <div className="text-xs text-gray-400 py-4 text-center">No data</div>;
  const maxAbs = Math.max(...items.map((i) => Math.abs(i.pnl)), 1);
  return (
    <div className="space-y-1">
      {items.map((it) => {
        const pct = (Math.abs(it.pnl) / maxAbs) * 100;
        const isPos = it.pnl >= 0;
        return (
          <div key={it.key} className="flex items-center gap-2 text-xs font-mono">
            <span className="w-16 text-right text-gray-500 truncate text-[10px]">{it.label}</span>
            <div className="flex-1 flex items-center" style={{ direction: isPos ? "ltr" : "rtl" }}>
              <div className={`h-4 rounded-sm ${isPos ? "bg-red-400/60" : "bg-green-400/60"}`} style={{ width: `${Math.max(2, pct)}%` }} />
            </div>
            <span className={`w-20 text-right text-[10px] ${pnlColor(it.pnl)}`}>{pnlSign(it.pnl)}</span>
          </div>
        );
      })}
    </div>
  );
}

export function ReturnAttribution({ holdings, closedTrades, dividends = {}, locale, data }: {
  data: PortfolioData;
  holdings: PortfolioHolding[]; closedTrades: ClosedTrade[];
  dividends?: Record<string, { net_cny: number }>; locale: string;
}) {
  const [tab, setTab] = useState<"daily" | "ytd" | "unrealised" | "realized" | "dividends" | "total">("unrealised");

  const tabDef = useMemo(() => {
    const zh = locale === "zh";
    const tabs: { key: string; label: string; pnlKey: string }[] = [];
    const hasDaily = !!data.daily_closed?.some(h => h.daily_pnl_cny != null) || holdings.some((h) => h.daily_pnl_cny != null);
    const hasYtd = !data.summary.ytd_missing && !data.summary.year_gap &&
      (holdings.some((h) => h.ytd_pnl_cny != null) || Object.keys(data.ytd_realized_by_market ?? {}).length > 0);
    if (hasDaily) tabs.push({ key: "daily", label: zh ? "当日" : "Daily P&L", pnlKey: "daily_pnl_cny" });
    if (hasYtd) tabs.push({ key: "ytd", label: zh ? "今年以来" : "YTD P&L", pnlKey: "ytd_pnl_cny" });
    tabs.push({ key: "unrealised", label: zh ? "未实现" : "Unrealised", pnlKey: "pnl_cny" });
    if (closedTrades.length > 0) tabs.push({ key: "realized", label: zh ? "已实现" : "Realized", pnlKey: "pnl_cny" });
    if (Object.keys(dividends).length > 0) tabs.push({ key: "dividends", label: zh ? "分红" : "Dividends", pnlKey: "pnl_cny" });
    tabs.push({ key: "total", label: zh ? "累计收益 Total Return" : "Total Return", pnlKey: "pnl_cny" });
    return tabs;
  }, [holdings, closedTrades, dividends, locale, data]);

  const activeTabDef = tabDef.find((t) => t.key === tab) || tabDef[0];

  // Compute by market
  const byMarket = useMemo(() => {
    const map: Record<string, number> = {};
    const mktOf = new Map(holdings.map((h) => [h.ticker, h.market]));
    const addTrades = () => {
      for (const t of closedTrades) map[t.market] = (map[t.market] || 0) + (t.realized_pnl_cny || 0);
    };
    const addDivs = () => {
      for (const [tk, d] of Object.entries(dividends)) {
        const m = mktOf.get(tk) || (locale === "zh" ? "其他" : "Other");
        map[m] = (map[m] || 0) + d.net_cny;
      }
    };
    if (tab === "realized") {
      addTrades();
    } else if (tab === "dividends") {
      addDivs();
    } else {
      for (const h of holdings) {
        const val = (h as unknown as Record<string, number | null>)[activeTabDef.pnlKey] ?? 0;
        map[h.market] = (map[h.market] || 0) + (val as number);
      }
      if (activeTabDef.key === "daily") {
        for (const h of data.daily_closed ?? []) map[h.market] = (map[h.market] ?? 0) + (h.daily_pnl_cny ?? 0);
      }
      if (activeTabDef.key === "ytd") {
        for (const [m, pnl] of Object.entries(data.ytd_realized_by_market ?? {}))
          map[m] = (map[m] ?? 0) + pnl;
      }
      if (tab === "total") { addTrades(); addDivs(); }
    }
    return sortMarkets(Object.keys(map)).map((m) => ({ market: m, pnl: map[m] }));
  }, [holdings, closedTrades, dividends, tab, activeTabDef, locale, data]);

  // Compute by stock (top contributors)
  const byStock = useMemo(() => {
    const map: Record<string, { name: string; pnl: number }> = {};
    const nameOf = new Map(holdings.map((h) => [h.ticker, h.name]));
    const addTrades = () => {
      for (const t of closedTrades) {
        const key = t.ticker || t.name;
        if (!map[key]) map[key] = { name: t.name, pnl: 0 };
        map[key].pnl += t.realized_pnl_cny || 0;
      }
    };
    const addDivs = () => {
      for (const [tk, d] of Object.entries(dividends)) {
        if (!map[tk]) map[tk] = { name: nameOf.get(tk) || tk, pnl: 0 };
        map[tk].pnl += d.net_cny;
      }
    };
    if (tab === "realized") {
      addTrades();
    } else if (tab === "dividends") {
      addDivs();
    } else {
      for (const h of holdings) {
        const val = (h as unknown as Record<string, number | null>)[activeTabDef.pnlKey] ?? 0;
        const key = h.ticker;
        if (!map[key]) map[key] = { name: h.name, pnl: 0 };
        map[key].pnl += val as number;
      }
      if (tab === "total") { addTrades(); addDivs(); }
    }
    if (activeTabDef.key === "ytd") {
      for (const [tk, pnl] of Object.entries(data.ytd_realized_by_ticker ?? {})) {
        if (!map[tk]) map[tk] = { name: nameOf.get(tk) ?? tk, pnl: 0 };
        map[tk].pnl += pnl;
      }
    }
    if (activeTabDef.key === "daily") {
      for (const h of data.daily_closed ?? []) {
        map[h.ticker] ??= { name: h.ticker, pnl: 0 };
        map[h.ticker].pnl += h.daily_pnl_cny ?? 0;
      }
    }
    const sorted = Object.entries(map).sort((a, b) => b[1].pnl - a[1].pnl);
    const top10 = sorted.filter(([, v]) => v.pnl > 0).slice(0, 10);
    const bottom5 = sorted.filter(([, v]) => v.pnl < 0).slice(-5).reverse();
    return [...top10, ...bottom5];
  }, [holdings, closedTrades, tab, activeTabDef, data, dividends]);

  const totalPnl = byMarket.reduce((s, m) => s + m.pnl, 0);

  return (
    <>
      <SectionTitle
        note={locale === "zh"
          ? `* Total Return（累计收益）= 未实现 + 已实现 + 税后分红，与持仓表「累计收益」列同一公式\n* 「已实现」「分红」标签页展示各自的单独归因；分红台账自盈透 Flex 自动积累（2026-07 起），国内摊薄账户的分红已含在摊薄成本里，不重复计\n* Contribution = 单市场/个股占该口径总额的比重`
          : `* Total Return = unrealized + realized + net dividends — same formula as the holdings table\n* Realized / Dividends tabs show standalone attribution; ledger auto-fed from IBKR Flex since 2026-07\n* Contribution = share of the selected measure`}>
        {locale === "zh" ? "收益归因" : "Return Attribution"}
      </SectionTitle>

      {/* Tab pills */}
      <div className="flex flex-wrap gap-2 mb-4">
        {tabDef.map((t) => (
          <button key={t.key} onClick={() => setTab(t.key as typeof tab)}
            className={`px-2.5 py-0.5 text-[10px] rounded-full border transition-colors ${tab === t.key ? "bg-blue-600 text-white border-blue-600" : "bg-white dark:bg-gray-900 text-gray-500 border-gray-300 dark:border-gray-700 hover:border-blue-400"}`}>
            {t.label}
          </button>
        ))}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6 mb-4">
        {/* By Market */}
        <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 p-3">
          <div className="text-[10px] text-gray-500 uppercase tracking-wider mb-2">{locale === "zh" ? `${activeTabDef.label} · 按市场` : `${activeTabDef.label} by Market`}</div>
          <HBar items={byMarket.map((m) => ({ key: m.market, label: mktLabel(m.market, locale), pnl: m.pnl }))} />
        </div>
        {/* Top Contributors */}
        <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 p-3">
          <div className="text-[10px] text-gray-500 uppercase tracking-wider mb-2">{locale === "zh" ? `${activeTabDef.label} · 个股贡献（前10 + 拖累5）` : `${activeTabDef.label} Top Contributors`}</div>
          <HBar items={byStock.map(([k, v]) => ({ key: k, label: v.name.length > 8 ? v.name.slice(0, 8) + "…" : v.name, pnl: v.pnl }))} />
        </div>
      </div>

      {/* Contribution strip */}
      <div className="text-[10px] font-mono text-gray-400 mb-2">
        Contribution: {byMarket.map((m) => {
          const contrib = totalPnl !== 0 ? (m.pnl / totalPnl * 100).toFixed(1) : "0.0";
          return `${mktLabel(m.market, locale)} ${pnlSign(m.pnl)}(${contrib}%)`;
        }).join(" · ")}
      </div>
    </>
  );
}
