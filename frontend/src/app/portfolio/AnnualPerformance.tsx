"use client";

import type { AnnualRecord } from "@/lib/api";
import { fmtNum, pctStr, pnlColor, pnlSign } from "./PortfolioUI";

export function AnnualPerformance({ records, locale, selected, onSelect }: {
  records: AnnualRecord[]; locale: string; selected?: number; onSelect: (year: number) => void;
}) {
  if (!records.length) return null;
  const zh = locale === "zh";
  const labels = zh
    ? ["年度", "期初单位净值", "期末单位净值", "净资产 ¥", "TWR", "净盈亏 ¥", "Modified Dietz"]
    : ["Year", "Opening NAV", "Closing NAV", "Net assets ¥", "TWR", "Net P&L ¥", "Modified Dietz"];
  const status = {
    closed: zh ? "已结算" : "Closed", live: zh ? "实时估算" : "Live est.",
    missing_open: zh ? "缺期初净值" : "Missing opening NAV",
    missing_close: zh ? "缺期末净值" : "Missing closing NAV",
    unavailable: zh ? "估值暂停" : "Estimate unavailable",
  };
  return (
    <section className="my-5" aria-label={zh ? "年度业绩" : "Annual Performance"}>
      <div className="flex flex-wrap items-baseline justify-between gap-2 mb-2">
        <h2 className="text-sm font-semibold text-gray-900 dark:text-white">{zh ? "年度业绩" : "Annual Performance"}</h2>
        <span className="text-xs text-gray-500">{zh ? "选择年份查看走势及同期基准" : "Select a year to view its chart and benchmarks"}</span>
      </div>
      <div className="overflow-x-auto rounded-xl border border-gray-200 dark:border-gray-800">
        <table className="w-full text-right text-xs whitespace-nowrap tabular-nums">
          <thead className="bg-gray-50 text-gray-500 dark:bg-gray-900"><tr>
            {labels.map(label => <th key={label} scope="col" className="px-3 py-2 font-medium first:text-left">{label}</th>)}
          </tr></thead>
          <tbody className="divide-y divide-gray-100 dark:divide-gray-800">
            {records.map((r, index) => {
              const active = selected === r.year;
              const year = index === 0 ? r.year + (zh ? " 年至今" : " YTD") : String(r.year);
              const canSelect = !!r.start && r.twr != null && r.start < r.end;
              return (
                <tr key={r.year} className={active ? "bg-blue-50/70 dark:bg-blue-950/30" : ""}>
                  <th scope="row" className="px-3 py-3 text-left">
                    <button type="button" aria-pressed={active} disabled={!canSelect}
                      onClick={() => onSelect(r.year)}
                      className="text-blue-600 dark:text-blue-400 font-semibold hover:underline disabled:text-gray-500">
                      {year}{canSelect ? " ↘" : ""}
                    </button>
                    <div className="mt-1 font-normal text-[11px] text-gray-500">{r.opening_only ? (zh ? "年初基准" : "Opening close") : status[r.status]}</div>
                  </th>
                  <td className="px-3">{fmtNum(r.opening_nav, 4)}<div className="text-[11px] text-gray-500">{r.start}</div></td>
                  <td className="px-3">{fmtNum(r.closing_nav, 4)}<div className="text-[11px] text-gray-500">{r.end}</div></td>
                  <td className="px-3 font-medium">{fmtNum(r.net_assets, 2)}</td>
                  <td className={"px-3 font-semibold " + pnlColor(r.twr)}>{pctStr(r.twr)}</td>
                  <td className={"px-3 font-medium " + pnlColor(r.net_pnl)}>{pnlSign(r.net_pnl, 2)}</td>
                  <td className={"px-3 font-medium " + pnlColor(r.dietz)}>{pctStr(r.dietz)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {records.filter(r => r.dietz_start && r.start && r.start !== r.dietz_start).map(r =>
        <p key={r.year} className="mt-2 text-[11px] text-gray-500">{zh
          ? `${r.year} 年 TWR 自 ${r.start} 起，份额制启用前按净资产与本金的比值衔接。净盈亏与 Dietz 自 ${r.dietz_start} 起。`
          : `${r.year} TWR starts on ${r.start}, using NAV / capital before unitization. Net P&L and Dietz start on ${r.dietz_start}.`}</p>)}
    </section>
  );
}
