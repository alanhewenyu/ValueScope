"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Loader2 } from "lucide-react";
import { useI18n } from "@/lib/i18n";

type Props = {
  ticker: string;
  reportsReady?: boolean;
  rateReady?: boolean;
  calculating?: boolean;
};

export default function DCFProgress({ ticker, reportsReady, rateReady, calculating }: Props) {
  const zh = useI18n().locale === "zh";
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const start = performance.now();
    const timer = setInterval(() => setSeconds(Math.floor((performance.now() - start) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);

  if (calculating && seconds < 1) return null;
  const title = calculating
    ? (zh ? "正在计算估值和敏感性分析" : "Calculating fair value and sensitivity")
    : (zh ? "正在准备估值参数" : "Preparing valuation inputs");
  return (
    <div className={calculating ? "mt-4 text-sm" : "mx-auto my-8 max-w-md rounded-2xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-gray-900"}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status" className="text-sm font-medium text-slate-800 dark:text-slate-100">
          {ticker} · {title}
        </p>
        <span role="timer" className="text-xs tabular-nums text-slate-500 dark:text-slate-400">{seconds} {zh ? "秒" : "s"}</span>
      </div>
      {!calculating && (
        <ul className="mt-4 space-y-2.5 border-t border-slate-100 pt-4 dark:border-slate-800">
          {[
            { label: zh ? "财报与历史参数" : "Financials and assumptions", done: reportsReady },
            { label: zh ? "折现率（WACC）" : "Discount rate (WACC)", done: rateReady },
          ].map(({ label, done }) => (
            <li key={label} className="flex items-center gap-2 text-sm text-slate-600 dark:text-slate-300">
              {done ? <CheckCircle2 className="size-4 text-emerald-600" /> : <Loader2 className="size-4 motion-safe:animate-spin text-blue-600" />}
              {label}
              <span className="ml-auto text-xs">{done ? (zh ? "已就绪" : "Ready") : (zh ? "加载中" : "Loading")}</span>
            </li>
          ))}
        </ul>
      )}
      {seconds >= 5 && (
        <p className="mt-3 text-xs leading-5 text-slate-500 dark:text-slate-400">
          {calculating
            ? (zh ? "参数已保留，暂时无需重复提交。" : "Your inputs are retained. No need to resubmit.")
            : (zh ? "首次加载可能需要几十秒。数据就绪后会自动显示表单。" : "A first visit can take a little longer. The form will appear automatically.")}
        </p>
      )}
    </div>
  );
}
