"use client";

import Link from "next/link";
import { useState, useMemo } from "react";
import { dailyStats, dailyCoverage } from "@/lib/portfolio-comparison";
import { formatNumber } from "@/lib/format";
import { type PortfolioData, type PortfolioHolding } from "@/lib/api";
import { pnlColor, pnlSign, pctStr, fmtNum, mktLabel, mktColor, SectionTitle } from "./PortfolioUI";

// ══════════════════════════════════════════
// Holdings Table
// ══════════════════════════════════════════

export function HoldingsTable({ holdings, locale, onEdit, onTrade, compact, onShowAll }: {
  holdings: PortfolioHolding[]; locale: string;
  onEdit?: (h: PortfolioHolding) => void;
  onTrade?: (h: PortfolioHolding, dir: "buy" | "sell") => void;
  compact?: boolean;
  onShowAll?: () => void;
}) {
  const [sortKey, setSortKey] = useState<string>("market_value_cny");
  const [sortAsc, setSortAsc] = useState(false);
  const [search, setSearch] = useState("");
  const [filterMkt, setFilterMkt] = useState("All");
  const [filterBroker, setFilterBroker] = useState("All");
  const [filterSector, setFilterSector] = useState("All");
  const [filterIndustry, setFilterIndustry] = useState("All");
  // Column group toggles
  const [showDaily, setShowDaily] = useState(true);
  const [showYtd, setShowYtd] = useState(true);
  const [showTotal, setShowTotal] = useState(true);
  const [showDcf, setShowDcf] = useState(false);

  const markets = useMemo(() => ["All", ...Array.from(new Set(holdings.map((h) => h.market)))], [holdings]);
  const brokers = useMemo(() => ["All", ...Array.from(new Set(holdings.map((h) => h.broker)))], [holdings]);
  const sectors = useMemo(() => {
    const s = Array.from(new Set(holdings.map((h) => h.sector).filter(Boolean)));
    return s.length > 0 ? ["All", ...s.sort()] : [];
  }, [holdings]);
  // Industry is a filter dimension (Risk-Navigator style), not a column
  const industries = useMemo(() => {
    const s = Array.from(new Set(holdings.map((h) => h.industry).filter(Boolean)));
    return s.length > 0 ? ["All", ...s.sort()] : [];
  }, [holdings]);
  const hasDcf = holdings.some((h) => h.dcf_price != null);

  const filtered = useMemo(() => {
    let list = holdings;
    if (search) {
      const q = search.toLowerCase();
      list = list.filter((h) => h.name.toLowerCase().includes(q) || h.ticker.toLowerCase().includes(q));
    }
    if (filterMkt !== "All") list = list.filter((h) => h.market === filterMkt);
    if (filterBroker !== "All") list = list.filter((h) => h.broker === filterBroker);
    if (filterSector !== "All") list = list.filter((h) => h.sector === filterSector);
    if (filterIndustry !== "All") list = list.filter((h) => h.industry === filterIndustry);
    return [...list].sort((a, b) => {
      const av = (a as unknown as Record<string, unknown>)[sortKey];
      const bv = (b as unknown as Record<string, unknown>)[sortKey];
      const na = typeof av === "number" ? av : 0;
      const nb = typeof bv === "number" ? bv : 0;
      return sortAsc ? na - nb : nb - na;
    });
  }, [holdings, search, filterMkt, filterBroker, filterSector, filterIndustry, sortKey, sortAsc]);

  function toggleSort(key: string) {
    if (sortKey === key) setSortAsc(!sortAsc);
    else { setSortKey(key); setSortAsc(false); }
  }
  const sortIcon = (col: string) => sortKey !== col ? null : <span className="ml-0.5 text-[10px]">{sortAsc ? "▲" : "▼"}</span>;
  const inputCls = "px-2 py-1 text-xs rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 focus:ring-1 focus:ring-blue-500 focus:outline-none";
  const pillCls = (active: boolean) => `px-2 py-0.5 text-[10px] rounded-full border cursor-pointer select-none transition-colors ${active ? "bg-blue-600 text-white border-blue-600" : "bg-white dark:bg-gray-900 text-gray-500 border-gray-300 dark:border-gray-700 hover:border-blue-400"}`;

  return (
    <>
      <SectionTitle>
        Holdings
        <span className="text-[11px] font-normal normal-case tracking-normal text-gray-400 ml-3">
          {filtered.length} {locale === "zh" ? "只" : "positions"}
        </span>
      </SectionTitle>

      {/* Filters + Column Toggles */}
      {!compact && <div className="flex flex-wrap items-center gap-2 mb-3">
        <input className={`${inputCls} flex-1 min-w-[150px]`} placeholder={locale === "zh" ? "🔍 名称/代码" : "🔍 Name/Ticker"}
          value={search} onChange={(e) => setSearch(e.target.value)} />
        <select className={inputCls} value={filterMkt} onChange={(e) => setFilterMkt(e.target.value)}>
          {markets.map((m) => <option key={m} value={m}>{m === "All" ? (locale === "zh" ? "全部市场" : "All Markets") : mktLabel(m, locale)}</option>)}
        </select>
        <select className={inputCls} value={filterBroker} onChange={(e) => setFilterBroker(e.target.value)}>
          {brokers.map((b) => <option key={b} value={b}>{b === "All" ? (locale === "zh" ? "全部账户" : "All Brokers") : b}</option>)}
        </select>
        {sectors.length > 0 && (
          <select className={inputCls} value={filterSector} onChange={(e) => setFilterSector(e.target.value)}>
            {sectors.map((s) => <option key={s} value={s}>{s === "All" ? (locale === "zh" ? "全部板块" : "All Sectors") : s}</option>)}
          </select>
        )}
        {industries.length > 0 && (
          <select className={inputCls} value={filterIndustry} onChange={(e) => setFilterIndustry(e.target.value)}>
            {industries.map((s) => <option key={s} value={s}>{s === "All" ? (locale === "zh" ? "全部行业" : "All Industries") : s}</option>)}
          </select>
        )}
        <span className="text-gray-300 dark:text-gray-700">|</span>
        <span className={pillCls(showDaily)} onClick={() => setShowDaily(!showDaily)}>Daily</span>
        <span className={pillCls(showYtd)} onClick={() => setShowYtd(!showYtd)}>YTD</span>
        <span className={pillCls(showTotal)} onClick={() => setShowTotal(!showTotal)}>Total</span>
        {hasDcf && <span className={pillCls(showDcf)} onClick={() => setShowDcf(!showDcf)}>DCF</span>}
      </div>}

      <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 overflow-hidden mb-2">
        <div className="overflow-auto max-h-[70vh]">
          <table className="w-full text-xs font-mono border-collapse">
            <thead className="sticky top-0 z-10">
              <tr className="border-b-2 border-gray-300 dark:border-gray-600 text-[11px] font-semibold text-gray-700 dark:text-gray-300 bg-gray-100 dark:bg-gray-800 whitespace-nowrap">
                <th className="text-left px-2 py-2.5 sticky left-0 bg-gray-100 dark:bg-gray-800 z-20 min-w-[110px]">
                  {locale === "zh" ? "名称" : "Name"}
                </th>
                <th className="text-left px-2 py-2.5">{locale === "zh" ? "代码" : "Ticker"}</th>
                <th className="text-left px-2 py-2.5">{locale === "zh" ? "市场" : "Market"}</th>
                <th className="text-left px-2 py-2.5">{locale === "zh" ? "账户" : "Broker"}</th>
                <th className="text-left px-2 py-2.5">{locale === "zh" ? "币种" : "Currency"}</th>
                <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("quantity")}>
                  {locale === "zh" ? "持仓量" : "Qty"}{sortIcon("quantity")}
                </th>
                <th className="text-right px-2 py-2.5">{locale === "zh" ? "成本价" : "Cost"}</th>
                <th className="text-right px-2 py-2.5">{locale === "zh" ? "现价" : "Price"}</th>
                <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("market_value")}>
                  {locale === "zh" ? "市值" : "Market Value"}{sortIcon("market_value")}
                </th>
                <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("market_value_cny")}>
                  {locale === "zh" ? "市值(CNY)" : "MV(CNY)"}{sortIcon("market_value_cny")}
                </th>
                <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("weight")}>
                  {locale === "zh" ? "占比" : "Weight"}{sortIcon("weight")}
                </th>
                {showDaily && <>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("daily_pnl_cny")}>
                    {locale === "zh" ? "日盈亏" : "Daily P&L"}{sortIcon("daily_pnl_cny")}
                  </th>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("daily_pnl_pct")}>
                    {locale === "zh" ? "日涨幅" : "Daily%"}{sortIcon("daily_pnl_pct")}
                  </th>
                </>}
                {showYtd && <>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("ytd_pnl_cny")}>
                    {locale === "zh" ? "年初至今" : "YTD P&L"}{sortIcon("ytd_pnl_cny")}
                  </th>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("ytd_pnl_pct")}>
                    {locale === "zh" ? "YTD%" : "YTD%"}{sortIcon("ytd_pnl_pct")}
                  </th>
                </>}
                {showTotal && <>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("pnl_cny")}>
                    {locale === "zh" ? "未实现" : "Unrealised"}{sortIcon("pnl_cny")}
                  </th>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none" onClick={() => toggleSort("pnl_pct")}>
                    {locale === "zh" ? "未实现%" : "Unrl.%"}{sortIcon("pnl_pct")}
                  </th>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none"
                    title={locale === "zh" ? "该票在该账户的历史已实现盈亏（closed_trades）" : "Lifetime realized P&L for this ticker+broker"}
                    onClick={() => toggleSort("realized_cny")}>
                    {locale === "zh" ? "已实现" : "Realized"}{sortIcon("realized_cny")}
                  </th>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none"
                    title={locale === "zh" ? "税后分红净额（分红台账，盈透 Flex 自动积累）" : "Net dividends (Flex-fed ledger)"}
                    onClick={() => toggleSort("dividends_cny")}>
                    {locale === "zh" ? "分红" : "Dividends"}{sortIcon("dividends_cny")}
                  </th>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none"
                    title={locale === "zh" ? "累计收益 = 未实现 + 已实现 + 分红" : "Total return = unrealized + realized + dividends"}
                    onClick={() => toggleSort("total_return_cny")}>
                    {locale === "zh" ? "累计收益" : "Total Return"}{sortIcon("total_return_cny")}
                  </th>
                  <th className="text-right px-2 py-2.5 cursor-pointer select-none"
                    title={locale === "zh" ? "累计收益 ÷ 当前持仓成本" : "Total return ÷ current cost basis"}
                    onClick={() => toggleSort("total_return_pct")}>
                    {locale === "zh" ? "累计%" : "TR%"}{sortIcon("total_return_pct")}
                  </th>
                </>}
                {showDcf && <>
                  <th className="text-right px-2 py-2.5" title="DCF intrinsic value (ValuScope)">DCF</th>
                  <th className="text-right px-2 py-2.5" title="Margin of Safety = (DCF - Price) / DCF">{locale === "zh" ? "安全边际" : "MoS%"}</th>
                </>}
                {onEdit && <th className="px-2 py-2.5" />}
              </tr>
            </thead>
            <tbody>
              {(compact ? filtered.slice(0, 10) : filtered).map((h) => (
                <tr key={`${h.ticker}-${h.broker}`} className="border-b border-gray-100 dark:border-gray-800/50 hover:bg-blue-50/30 dark:hover:bg-blue-900/10 transition-colors">
                  <td className="px-2 py-1.5 sticky left-0 bg-white dark:bg-gray-900 z-10 truncate max-w-[110px]" title={h.name}>
                    {h.name}
                    {(() => { const ua = (h as unknown as Record<string, string>).updated_at; return ua && ua.slice(0, 10) === new Date().toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).slice(0, 10) ? <span className="inline-block w-1.5 h-1.5 bg-red-500 rounded-full ml-1 align-middle" title={`Updated ${ua}`} /> : null; })()}
                  </td>
                  <td className="px-2 py-1.5"><Link href={`/stock/${h.ticker}`} className="text-blue-600 dark:text-blue-400 hover:underline">{h.ticker}</Link></td>
                  <td className="px-2 py-1.5 text-gray-500 whitespace-nowrap">
                    <span className="inline-block w-1.5 h-1.5 rounded-full mr-1" style={{ backgroundColor: mktColor(h.market) }} />
                    {mktLabel(h.market, locale)}
                  </td>
                  <td className="px-2 py-1.5 text-gray-500 truncate max-w-[70px]">{h.broker}</td>
                  <td className="px-2 py-1.5 text-gray-400">{h.currency}</td>
                  <td className="text-right px-2 py-1.5">{fmtNum(h.quantity, h.quantity % 1 === 0 ? 0 : 2)}</td>
                  <td className="text-right px-2 py-1.5 text-gray-500">{fmtNum(h.cost_price)}</td>
                  <td className={`text-right px-2 py-1.5 whitespace-nowrap ${h.price_stale ? "text-gray-400 italic" : ""}`}>
                    {h.price == null ? (locale === "zh" ? "缺价·按成本" : "At cost") : fmtNum(h.price)}
                    {h.price_date && (
                      <span className="ml-1 text-[10px] text-gray-400" title={h.price_source === "year_open"
                        ? (locale === "zh" ? `年初基准，以 ${h.price_date} 组合快照定价` : `Opening mark from the ${h.price_date} portfolio close`)
                        : (locale === "zh" ? `行情日期 ${h.price_date}` : `Quote date ${h.price_date}`)}>
                        {h.price_date.slice(5)}
                      </span>
                    )}
                    {h.price_stale && h.price != null && (
                      <span className="ml-0.5 text-[10px] text-amber-600 dark:text-amber-500" title={locale === "zh" ? "报价已过期，仅供估算，暂停计算盘中回报" : "Stale quote used for estimates only. Live returns withheld."}>⚠</span>
                    )}
                    {h.price != null && h.price_session === "close" && (
                      <span className="ml-1 text-[10px] text-amber-600 dark:text-amber-500"
                        title={locale === "zh" ? "夜盘行情暂不可用，显示最近一次美股常规收盘价，日盈亏暂缺" : "Overnight quote unavailable. Last regular close shown. Daily P&L unavailable."}>
                        {locale === "zh" ? "收盘" : "Close"}
                      </span>
                    )}
                    {h.price != null && (h.price_session === "night" || h.price_session === "extended") && (
                      <span
                        className="ml-1 text-[10px] leading-none px-1 rounded bg-slate-200 text-slate-600 dark:bg-slate-700 dark:text-slate-300 cursor-help inline-block align-middle"
                        title={locale === "zh"
                          ? (h.price_session === "night"
                            ? "夜盘价（纽约 20:00–04:00 隔夜交易时段）"
                            : "盘前/盘后价（纽约 04:00–09:30、16:00–20:00）")
                          : (h.price_session === "night"
                            ? "Overnight session price (20:00–04:00 NY)"
                            : "Pre/after-hours price (04:00–09:30, 16:00–20:00 NY)")}
                      >{h.price_session === "night"
                        ? (locale === "zh" ? "夜" : "ON")
                        : (locale === "zh" ? "盘外" : "EXT")}</span>
                    )}
                    {!h.price_stale && (h.price_delay_min ?? 0) > 0 && (
                      <span
                        className="ml-0.5 text-[10px] leading-none text-amber-600 dark:text-amber-500 cursor-help inline-block align-middle"
                        title={locale === "zh"
                          ? `延迟约 ${h.price_delay_min} 分钟——${mktLabel(h.market, locale)}无免费实时行情源，盘中价格并非最新`
                          : `Delayed ~${h.price_delay_min} min — no free real-time feed for ${mktLabel(h.market, "en")}; intraday price is not current`}
                      >⏱</span>
                    )}
                  </td>
                  <td className="text-right px-2 py-1.5">{fmtNum(h.market_value)}</td>
                  <td className="text-right px-2 py-1.5">{formatNumber(h.market_value_cny)}</td>
                  <td className="text-right px-2 py-1.5">{h.weight.toFixed(1)}%</td>
                  {showDaily && <>
                    <td className={`text-right px-2 py-1.5 ${pnlColor(h.daily_pnl_cny)}`}>{pnlSign(h.daily_pnl_cny)}</td>
                    <td className={`text-right px-2 py-1.5 ${pnlColor(h.daily_pnl_pct)}`}>{pctStr(h.daily_pnl_pct)}</td>
                  </>}
                  {showYtd && <>
                    <td className={`text-right px-2 py-1.5 ${pnlColor(h.ytd_pnl_cny)}`}>{h.ytd_pnl_cny != null ? pnlSign(h.ytd_pnl_cny) : "—"}</td>
                    <td className={`text-right px-2 py-1.5 ${pnlColor(h.ytd_pnl_pct)}`}>{pctStr(h.ytd_pnl_pct)}</td>
                  </>}
                  {showTotal && <>
                    <td className={`text-right px-2 py-1.5 ${pnlColor(h.pnl_cny)}`}>{pnlSign(h.pnl_cny)}</td>
                    <td className={`text-right px-2 py-1.5 ${pnlColor(h.pnl_pct)}`}>{pctStr(h.pnl_pct)}</td>
                    <td className={`text-right px-2 py-1.5 ${h.realized_cny ? pnlColor(h.realized_cny) : "text-gray-300 dark:text-gray-700"}`}>
                      {h.realized_cny ? pnlSign(h.realized_cny) : "—"}
                    </td>
                    <td className={`text-right px-2 py-1.5 ${h.dividends_cny ? pnlColor(h.dividends_cny) : "text-gray-300 dark:text-gray-700"}`}>
                      {h.dividends_cny ? pnlSign(h.dividends_cny) : "—"}
                    </td>
                    <td className={`text-right px-2 py-1.5 font-semibold ${pnlColor(h.total_return_cny ?? h.pnl_cny)}`}>
                      {pnlSign(h.total_return_cny ?? h.pnl_cny)}
                    </td>
                    <td className={`text-right px-2 py-1.5 ${pnlColor(h.total_return_pct ?? h.pnl_pct)}`}>
                      {pctStr(h.total_return_pct ?? h.pnl_pct)}
                    </td>
                  </>}
                  {showDcf && <>
                    <td className="text-right px-2 py-1.5">
                      {h.dcf_price != null ? (
                        <Link href={`/stock/${h.ticker}`} className="text-blue-600 dark:text-blue-400 hover:underline border-b border-dotted border-blue-400">{fmtNum(h.dcf_price)}</Link>
                      ) : "—"}
                    </td>
                    <td className={`text-right px-2 py-1.5 ${h.mos_pct != null ? (h.mos_pct >= 0 ? "text-red-600 dark:text-red-400" : "text-green-600 dark:text-green-400") : ""}`}>
                      {h.mos_pct != null ? `${h.mos_pct > 0 ? "+" : ""}${h.mos_pct.toFixed(1)}%` : "—"}
                    </td>
                  </>}
                  {onEdit && <td className="px-1 py-1.5 text-center whitespace-nowrap">
                    {onTrade && <button onClick={() => onTrade(h, "buy")} title={locale === "zh" ? "买入/加仓" : "Buy"} className="text-gray-400 hover:text-red-500 text-[10px] mr-1.5">买</button>}
                    {onTrade && <button onClick={() => onTrade(h, "sell")} title={locale === "zh" ? "卖出/减仓" : "Sell"} className="text-gray-400 hover:text-green-600 text-[10px] mr-1.5">卖</button>}
                    <button onClick={() => onEdit(h)} className="text-gray-400 hover:text-blue-500 text-[10px]">✎</button>
                  </td>}
                </tr>
              ))}
            </tbody>
            {filtered.length > 0 && !compact && (() => {
              const fMvCny = filtered.reduce((s, h) => s + h.market_value_cny, 0);
              const fCostCny = filtered.reduce((s, h) => s + (h.market_value_cny - (h.pnl_cny ?? 0)), 0);
              const {pnl: fDailyPnl, covered, total} = dailyStats(filtered);
              const coverage = dailyCoverage(covered, total, locale === "zh");
              const fYtdPnl = filtered.reduce((s, h) => s + (h.ytd_pnl_cny ?? 0), 0);
              const fTotalPnl = filtered.reduce((s, h) => s + (h.pnl_cny ?? 0), 0);
              const fRealized = filtered.reduce((s, h) => s + (h.realized_cny ?? 0), 0);
              const fDividends = filtered.reduce((s, h) => s + (h.dividends_cny ?? 0), 0);
              const fTotalReturn = filtered.reduce((s, h) => s + (h.total_return_cny ?? h.pnl_cny ?? 0), 0);
              const fTotalPct = fCostCny !== 0 ? (fTotalPnl / fCostCny) * 100 : 0;
              const fWt = filtered.reduce((s, h) => s + h.weight, 0);
              return (
                <tfoot className="sticky bottom-0 bg-white dark:bg-gray-900 z-10">
                  <tr className="border-t-2 border-gray-300 dark:border-gray-700 font-semibold text-xs">
                    <td className="px-2 py-2 sticky left-0 bg-white dark:bg-gray-900 z-20">{locale === "zh" ? "合计" : "Total"} ({filtered.length})</td>
                    <td /><td /><td /><td />
                    <td /><td /><td /><td />
                    <td className="text-right px-2 py-2">{formatNumber(fMvCny)}</td>
                    <td className="text-right px-2 py-2">{fWt.toFixed(1)}%</td>
                    {showDaily && <>
                      <td className={`text-right px-2 py-2 ${pnlColor(fDailyPnl)}`}>{pnlSign(fDailyPnl)}{coverage && <div className="text-xs text-amber-600">{coverage}</div>}</td>
                      <td />
                    </>}
                    {showYtd && <>
                      <td className={`text-right px-2 py-2 ${pnlColor(fYtdPnl)}`}>{pnlSign(fYtdPnl)}</td>
                      <td />
                    </>}
                    {showTotal && <>
                      <td className={`text-right px-2 py-2 ${pnlColor(fTotalPnl)}`}>{pnlSign(fTotalPnl)}</td>
                      <td className={`text-right px-2 py-2 ${pnlColor(fTotalPct)}`}>{pctStr(fTotalPct)}</td>
                      <td className={`text-right px-2 py-2 ${pnlColor(fRealized)}`}>{fRealized ? pnlSign(fRealized) : "—"}</td>
                      <td className={`text-right px-2 py-2 ${pnlColor(fDividends)}`}>{fDividends ? pnlSign(fDividends) : "—"}</td>
                      <td className={`text-right px-2 py-2 font-semibold ${pnlColor(fTotalReturn)}`}>{pnlSign(fTotalReturn)}</td>
                      <td className={`text-right px-2 py-2 ${pnlColor(fCostCny !== 0 ? (fTotalReturn / fCostCny) * 100 : 0)}`}>
                        {pctStr(fCostCny !== 0 ? (fTotalReturn / fCostCny) * 100 : null)}
                      </td>
                    </>}
                    {showDcf && <><td /><td /></>}
                    {onEdit && <td />}
                  </tr>
                </tfoot>
              );
            })()}
          </table>
        </div>
        {compact && filtered.length > 10 && onShowAll && (
          <div className="text-center mt-2 mb-4">
            <button onClick={onShowAll} className="text-xs text-blue-600 dark:text-blue-400 hover:underline">
              {locale === "zh" ? `查看全部 ${filtered.length} 只持仓 →` : `View all ${filtered.length} positions →`}
            </button>
          </div>
        )}
      </div>
    </>
  );
}

// ══════════════════════════════════════════
// Cash Table (pivot by account × currency)
// ══════════════════════════════════════════

export function CashTable({ cash, locale }: { cash: PortfolioData["cash"]; locale: string; }) {
  if (!cash || cash.length === 0) return null;
  const currencies = ["CNY", "USD", "HKD", "JPY"].filter((c) => cash.some((r) => r.currency === c));
  const cashOrder: Record<string, number> = { "中信": 1, "中信B股": 2, "招商": 3, "招商永隆": 4, "富途": 5, "招商银行": 10, "汇丰银行": 11, "支付宝": 12, "在途": 20 };
  const accounts = Array.from(new Set(cash.map((c) => c.account))).sort((a, b) => (cashOrder[a] || 50) - (cashOrder[b] || 50));
  const lookup: Record<string, Record<string, number>> = {};
  for (const c of cash) {
    if (!lookup[c.account]) lookup[c.account] = {};
    lookup[c.account][c.currency] = c.balance;
  }
  return (
    <>
      <SectionTitle>{locale === "zh" ? "现金余额" : "Cash Balances"}</SectionTitle>
      <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 overflow-hidden mb-2">
        <table className="w-full text-xs font-mono">
          <thead>
            <tr className="border-b-2 border-gray-200 dark:border-gray-700 text-[10px] text-gray-500 uppercase">
              <th className="text-left px-3 py-1.5">{locale === "zh" ? "账户" : "Account"}</th>
              {currencies.map((c) => <th key={c} className="text-right px-3 py-1.5">{c}</th>)}
            </tr>
          </thead>
          <tbody>
            {accounts.map((acct) => (
              <tr key={acct} className="border-b border-gray-100 dark:border-gray-800/50">
                <td className="px-3 py-1.5">{acct}</td>
                {currencies.map((c) => {
                  const v = lookup[acct]?.[c] || 0;
                  return <td key={c} className={`text-right px-3 py-1.5 ${v === 0 ? "text-gray-300 dark:text-gray-600" : ""}`}>{v !== 0 ? fmtNum(v, 0) : "—"}</td>;
                })}
              </tr>
            ))}
            <tr className="border-t-2 border-gray-200 dark:border-gray-700 font-semibold">
              <td className="px-3 py-1.5">{locale === "zh" ? "合计" : "Total"}</td>
              {currencies.map((c) => {
                const total = accounts.reduce((s, acct) => s + (lookup[acct]?.[c] || 0), 0);
                return <td key={c} className="text-right px-3 py-1.5">{total !== 0 ? fmtNum(total, 0) : "—"}</td>;
              })}
            </tr>
          </tbody>
        </table>
      </div>
    </>
  );
}
