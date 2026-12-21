import type { FreshnessInfo } from "@/lib/api";

export default function ReportSource({ info, locale }: {
  info?: FreshnessInfo | null;
  locale: string;
}) {
  if (!info?.as_of || !["yahoo", "eastmoney"].includes(info.data_source)) return null;
  const zh = locale === "zh";
  const provider = info.data_source === "yahoo" ? "Yahoo Finance" : zh ? "东方财富" : "Eastmoney";
  const notes = [];
  if (info.is_stale) {
    notes.push(zh ? "更新一期财报的数据不完整，暂未采用。" : "A newer report was incomplete and was excluded.");
  } else if (info.retained) {
    notes.push(zh ? "数据源暂未返回同等或更新的财报，沿用缓存。" : "Using a cached report because the latest refresh returned older or missing data.");
  } else if (!info.compared) {
    notes.push(zh ? "本次仅有一个可用来源。" : "Only one source was available.");
  }
  if (info.annual_cashflow) {
    notes.push(zh ? "中期现金流明细不全，资本开支、折旧摊销及营运资本变动沿用最近年报的可用数据。" : "Interim cash flow details are incomplete. Capex, depreciation and amortization, and changes in working capital use available figures from the last annual report.");
  }
  if (info.missing_fixed_capex) {
    notes.push(zh ? "年报数据源未单列固定资产购建支出，资本开支可能偏低。" : "The annual feed omits a separate figure for fixed asset purchases. Capex may be understated.");
  }
  return (
    <p className="mb-3 text-xs leading-5 text-gray-500 dark:text-gray-400">
      {zh ? "财报截至" : "Period ended"} {info.as_of} · {provider}
      {notes.length > 0 && <span className="block text-amber-800 dark:text-amber-300">{notes.join(zh ? "" : " ")}</span>}
    </p>
  );
}
