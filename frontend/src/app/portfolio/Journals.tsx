"use client";

import { useState, useMemo } from "react";
import { bookDate, expectedClose } from "@/lib/portfolio-comparison";
import { type DividendLedger, type ClosedTrade, type Snapshot } from "@/lib/api";
import { pnlColor, pnlSign, pctStr, fmtNum, mktLabel, SectionTitle } from "./PortfolioUI";

// ══════════════════════════════════════════
// Net P&L Journal (Daily Snapshots)
// ══════════════════════════════════════════

export function PnlJournal({ locale, snapshots }: { locale: string; snapshots: Snapshot[] }) {
  if (!snapshots.length) return null;

  // Compute ΔNet P&L from snapshots
  type JournalRow = {
    date: string;
    net_assets: number | null;
    capital: number | null;
    net_pnl: number | null;
    delta_pnl: number | null;
    delta_pnl_pct: number | null;
  };

  const rows: JournalRow[] = [];
  // Only show entries from the last 30 calendar days
  const cutoffDate = new Date(Date.parse(bookDate()) - 30 * 86400000).toISOString().slice(0, 10);
  for (let i = 0; i < snapshots.length; i++) {
    const s = snapshots[i];
    const na = s.net_assets;
    const cap = s.capital;
    const netPnl = (na != null && cap != null) ? na - cap : s.total_pnl_cny;
    let deltaPnl: number | null = null;
    let deltaPnlPct: number | null = null;
    if (i > 0) {
      const prev = snapshots[i - 1];
      const prevNa = prev.net_assets;
      const prevCap = prev.capital;
      const prevNetPnl = (prevNa != null && prevCap != null) ? prevNa - prevCap : prev.total_pnl_cny;
      if (prev.date === expectedClose(s.date, prev.date) && netPnl != null && prevNetPnl != null) {
        deltaPnl = netPnl - prevNetPnl;
        const denom = cap ?? prevNa ?? 0;
        deltaPnlPct = denom > 0 ? (deltaPnl / denom) * 100 : null;
      }
    }
    if (s.date >= cutoffDate) {
      rows.push({ date: s.date, net_assets: na, capital: cap, net_pnl: netPnl, delta_pnl: deltaPnl, delta_pnl_pct: deltaPnlPct });
    }
  }
  const display = rows.reverse();

  const journalNote = locale === "zh"
    ? `* Net P&L = Net Assets − Capital。ΔNet P&L = 当日净收益变动\n* Capital = 实收资本 = 期初冻结值 + 累计净入金流水`
    : `* Net P&L = Net Assets − Capital. ΔNet P&L = daily change\n* Capital = paid-in capital: frozen opening value + net recorded flows`;

  return (
    <>
      <SectionTitle note={journalNote}>
        {locale === "zh" ? "Net P&L 日志" : "Net P&L Journal"}
        <span className="text-[11px] font-normal normal-case tracking-normal text-gray-400 ml-3">
          last 30 days · {display.length} entries
        </span>
      </SectionTitle>

      <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 overflow-hidden mb-2">
        <div className="overflow-auto max-h-[35vh]">
          <table className="w-full text-xs font-mono">
            <thead className="sticky top-0 bg-white dark:bg-gray-900 text-[10px] text-gray-500 uppercase border-b border-gray-200 dark:border-gray-800">
              <tr>
                <th className="text-left px-2 py-1.5">Date</th>
                <th className="text-right px-2 py-1.5">Net Assets</th>
                <th className="text-right px-2 py-1.5">Capital</th>
                <th className="text-right px-2 py-1.5">Net P&L</th>
                <th className="text-right px-2 py-1.5">ΔNet P&L</th>
                <th className="text-right px-2 py-1.5">ΔNet P&L%</th>
              </tr>
            </thead>
            <tbody>
              {display.map((r) => (
                <tr key={r.date} className="border-b border-gray-100 dark:border-gray-800/50">
                  <td className="px-2 py-1">{r.date}</td>
                  <td className="text-right px-2 py-1">{r.net_assets != null ? `¥${fmtNum(r.net_assets, 0)}` : "—"}</td>
                  <td className="text-right px-2 py-1">{r.capital != null ? `¥${fmtNum(r.capital, 0)}` : "—"}</td>
                  <td className={`text-right px-2 py-1 ${pnlColor(r.net_pnl)}`}>{r.net_pnl != null ? `¥${pnlSign(r.net_pnl)}` : "—"}</td>
                  <td className={`text-right px-2 py-1 ${pnlColor(r.delta_pnl)}`}>{r.delta_pnl != null ? pnlSign(r.delta_pnl) : "—"}</td>
                  <td className={`text-right px-2 py-1 ${pnlColor(r.delta_pnl_pct)}`}>{r.delta_pnl_pct != null ? pctStr(r.delta_pnl_pct) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

// ══════════════════════════════════════════
// Closed Trades Section
// ══════════════════════════════════════════

/** Dividend ledger journal — the fact record survives position closes, so
 *  this is where a closed position's lifetime dividends remain visible. */
export function DividendJournal({ locale, ledger }: { locale: string; ledger: Partial<DividendLedger> | null }) {
  const zh = locale === "zh";
  const [expanded, setExpanded] = useState(false);
  const rows = useMemo(() => ledger?.rows ?? [], [ledger]);
  const typeLabel: Record<string, string> = zh
    ? { "Dividends": "分红", "Payment In Lieu Of Dividends": "代付分红", "Withholding Tax": "预扣税",
        "Broker Interest Paid": "利息支出", "Broker Interest Received": "利息收入" }
    : { "Dividends": "Div", "Payment In Lieu Of Dividends": "PIL", "Withholding Tax": "WHT",
        "Broker Interest Paid": "Int paid", "Broker Interest Received": "Int recv" };

  // Per-ticker cumulative (incl. tickers no longer held); interest → "(现金)"
  const byTicker = useMemo(() => {
    const m: Record<string, { native: number; ccy: string; cny: number; n: number; last: string }> = {};
    for (const r of rows) {
      const tk = r.ticker || (zh ? "（现金利息）" : "(cash interest)");
      const g = m[tk] || { native: 0, ccy: r.currency, cny: 0, n: 0, last: "" };
      g.native += r.amount;
      g.n += 1;
      if (r.date > g.last) g.last = r.date;
      m[tk] = g;
    }
    // net CNY from the server-side aggregation where available
    for (const [tk, v] of Object.entries(ledger?.by_ticker || {})) {
      if (m[tk]) m[tk].cny = v.net_cny;
    }
    return Object.entries(m).sort((a, b) => Math.abs(b[1].cny || b[1].native) - Math.abs(a[1].cny || a[1].native));
  }, [rows, ledger, zh]);

  const totalCny = Object.values(ledger?.by_ticker || {}).reduce((s, v) => s + v.net_cny, 0);

  return (
    <>
      <div className="flex items-center justify-between mt-8 mb-2">
        <button onClick={() => setExpanded(!expanded)} className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-gray-900 dark:text-white">
          <span className="text-xs">{expanded ? "▼" : "▶"}</span>
          <span>{zh ? "分红台账" : "Dividend Ledger"}</span>
          <span className={`text-xs font-mono font-normal normal-case ${pnlColor(totalCny)}`}>
            ({rows.length} {zh ? "笔" : "entries"} · ¥{pnlSign(totalCny)})
          </span>
        </button>
      </div>

      {expanded && (rows.length === 0 ? (
        <div className="text-xs text-gray-400 mb-4 leading-relaxed">
          {zh
            ? "台账为空。开启盈透 Flex 查询的 Cash Transactions 区段后，每日对账会自动积累分红/预扣税/利息流水（含此后清仓的持仓，记录永久保留）。"
            : "Empty. Enable the Cash Transactions section on the IBKR Flex query and daily recon will accumulate dividends/tax/interest here (records survive position closes)."}
        </div>
      ) : (
        <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 overflow-hidden mb-4">
          {/* Per-ticker cumulative — includes closed positions */}
          <table className="w-full text-xs font-mono">
            <thead>
              <tr className="border-b-2 border-gray-200 dark:border-gray-700 text-[10px] text-gray-500 uppercase">
                <th className="text-left px-3 py-1.5">{zh ? "标的（含已清仓）" : "Ticker (incl. closed)"}</th>
                <th className="text-right px-3 py-1.5">{zh ? "累计净额" : "Net"}</th>
                <th className="text-right px-3 py-1.5">¥</th>
                <th className="text-right px-3 py-1.5">{zh ? "笔数" : "#"}</th>
                <th className="text-right px-3 py-1.5">{zh ? "最近" : "Last"}</th>
              </tr>
            </thead>
            <tbody>
              {byTicker.map(([tk, g]) => (
                <tr key={tk} className="border-b border-gray-100 dark:border-gray-800/50">
                  <td className="px-3 py-1.5 font-medium">{tk}</td>
                  <td className={`text-right px-3 py-1.5 ${pnlColor(g.native)}`}>{pnlSign(g.native)} {g.ccy}</td>
                  <td className={`text-right px-3 py-1.5 ${pnlColor(g.cny)}`}>{g.cny ? pnlSign(g.cny) : "—"}</td>
                  <td className="text-right px-3 py-1.5 text-gray-500">{g.n}</td>
                  <td className="text-right px-3 py-1.5 text-gray-400">{g.last}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {/* Recent entries */}
          <div className="border-t border-gray-200 dark:border-gray-800 px-3 py-1.5 text-[10px] text-gray-400 uppercase">{zh ? "最近流水" : "Recent entries"}</div>
          <table className="w-full text-xs font-mono">
            <tbody>
              {rows.slice(0, 30).map((r, i) => (
                <tr key={i} className="border-b border-gray-100 dark:border-gray-800/50">
                  <td className="px-3 py-1 text-gray-400 whitespace-nowrap">{r.date}</td>
                  <td className="px-3 py-1">{r.ticker || "—"}</td>
                  <td className="px-3 py-1 text-gray-500">{typeLabel[r.type] || r.type}</td>
                  <td className={`text-right px-3 py-1 ${pnlColor(r.amount)}`}>{pnlSign(r.amount)} {r.currency}</td>
                  <td className="px-3 py-1 text-gray-400 truncate max-w-[220px]" title={r.description}>{r.description}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </>
  );
}

export function ClosedTradesSection({ locale, trades }: { locale: string; trades: ClosedTrade[] }) {
  const [expanded, setExpanded] = useState(false);
  if (!trades.length) return null;

  // Summary by (market, broker)
  const summary: Record<string, { count: number; pnl: number }> = {};
  for (const t of trades) {
    const key = `${t.market}|${t.broker}`;
    if (!summary[key]) summary[key] = { count: 0, pnl: 0 };
    summary[key].count += 1;
    summary[key].pnl += t.realized_pnl_cny || 0;
  }
  const totalPnl = trades.reduce((s, t) => s + (t.realized_pnl_cny || 0), 0);
  const hasQty = trades.some((t) => t.quantity != null && t.quantity > 0);

  return (
    <>
      <div className="mt-8 mb-2">
        <button onClick={() => setExpanded(!expanded)}
          className="flex items-center gap-2 text-sm font-semibold text-gray-900 dark:text-white uppercase tracking-wide pb-2 border-b-2 border-gray-200 dark:border-gray-700 w-full text-left">
          <span className={`transition-transform ${expanded ? "rotate-90" : ""}`}>▶</span>
          {locale === "zh" ? "已平仓交易" : "Closed Trades"}
          <span className="text-[11px] font-normal normal-case tracking-normal text-gray-400 ml-1">
            (historical P&L)
          </span>
          <span className={`text-xs font-mono font-normal normal-case ${pnlColor(totalPnl)}`}>
            ({trades.length} trades · ¥{pnlSign(totalPnl)})
          </span>
        </button>
      </div>

      {expanded && (
        <div className="bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-800 overflow-hidden mb-2">
          {/* Summary table */}
          <table className="w-full text-xs font-mono">
            <thead>
              <tr className="border-b-2 border-gray-200 dark:border-gray-700 text-[10px] text-gray-500 uppercase">
                <th className="text-left px-3 py-1.5">{locale === "zh" ? "市场" : "Market"}</th>
                <th className="text-left px-3 py-1.5">{locale === "zh" ? "账户" : "Broker"}</th>
                <th className="text-right px-3 py-1.5">{locale === "zh" ? "交易数" : "Trades"}</th>
                <th className="text-right px-3 py-1.5">P&L (¥)</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(summary).sort().map(([key, s]) => {
                const [mkt, broker] = key.split("|");
                return (
                  <tr key={key} className="border-b border-gray-100 dark:border-gray-800/50">
                    <td className="px-3 py-1">{mktLabel(mkt, locale)}</td>
                    <td className="px-3 py-1">{broker}</td>
                    <td className="text-right px-3 py-1">{s.count}</td>
                    <td className={`text-right px-3 py-1 font-semibold ${pnlColor(s.pnl)}`}>{pnlSign(s.pnl)}</td>
                  </tr>
                );
              })}
              <tr className="border-t-2 border-gray-300 dark:border-gray-700 font-semibold">
                <td className="px-3 py-1.5">{locale === "zh" ? "合计" : "Total"}</td>
                <td /><td className="text-right px-3 py-1.5">{trades.length}</td>
                <td className={`text-right px-3 py-1.5 ${pnlColor(totalPnl)}`}>¥{pnlSign(totalPnl)}</td>
              </tr>
            </tbody>
          </table>

          {/* Detail table */}
          <div className="border-t border-gray-200 dark:border-gray-800 overflow-auto max-h-[40vh]">
            <table className="w-full text-xs font-mono">
              <thead className="sticky top-0 bg-white dark:bg-gray-900 text-[10px] text-gray-500 uppercase border-b border-gray-200 dark:border-gray-800">
                <tr>
                  <th className="text-left px-2 py-1">{locale === "zh" ? "名称" : "Name"}</th>
                  <th className="text-left px-2 py-1">{locale === "zh" ? "市场" : "Mkt"}</th>
                  <th className="text-left px-2 py-1">{locale === "zh" ? "账户" : "Broker"}</th>
                  {hasQty && <>
                    <th className="text-right px-2 py-1">Qty</th>
                    <th className="text-right px-2 py-1">{locale === "zh" ? "买入" : "Cost"}</th>
                    <th className="text-right px-2 py-1">{locale === "zh" ? "卖出" : "Close"}</th>
                  </>}
                  <th className="text-left px-2 py-1">{locale === "zh" ? "原币" : "Original Ccy"}</th>
                  <th className="text-right px-2 py-1">{locale === "zh" ? "P&L(原币)" : "P&L(orig)"}</th>
                  <th className="text-right px-2 py-1">P&L in CNY</th>
                  <th className="text-left px-2 py-1">{locale === "zh" ? "日期" : "Date"}</th>
                </tr>
              </thead>
              <tbody>
                {trades.map((t) => (
                  <tr key={t.id} className="border-b border-gray-100 dark:border-gray-800/50">
                    <td className="px-2 py-0.5 truncate max-w-[100px]">{t.name}</td>
                    <td className="px-2 py-0.5 text-gray-500">{mktLabel(t.market, locale)}</td>
                    <td className="px-2 py-0.5 text-gray-500">{t.broker}</td>
                    {hasQty && <>
                      <td className="text-right px-2 py-0.5">{t.quantity != null ? fmtNum(t.quantity, 0) : "—"}</td>
                      <td className="text-right px-2 py-0.5">{t.cost_price != null ? fmtNum(t.cost_price) : "—"}</td>
                      <td className="text-right px-2 py-0.5">{t.close_price != null ? fmtNum(t.close_price) : "—"}</td>
                    </>}
                    <td className="px-2 py-0.5 text-gray-400">{t.currency !== "CNY" ? t.currency : "—"}</td>
                    <td className={`text-right px-2 py-0.5 ${pnlColor(t.realized_pnl)}`}>
                      {t.currency !== "CNY" ? pnlSign(t.realized_pnl, 0) : "—"}
                    </td>
                    <td className={`text-right px-2 py-0.5 ${pnlColor(t.realized_pnl_cny)}`}>
                      {t.realized_pnl_cny != null ? `¥${pnlSign(t.realized_pnl_cny)}` : "—"}
                    </td>
                    <td className="px-2 py-0.5 text-gray-500">{t.close_date || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  );
}
