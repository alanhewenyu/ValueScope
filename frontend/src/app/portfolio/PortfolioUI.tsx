"use client";

import React from "react";
import { formatNumber } from "@/lib/format";

export function pnlColor(val: number | null | undefined): string {
  if (val == null || isNaN(val)) return "text-gray-400";
  return val >= 0 ? "text-red-600 dark:text-red-400" : "text-green-600 dark:text-green-400";
}

export function pnlSign(val: number | null | undefined, decimals = 0): string {
  if (val == null || isNaN(val)) return "—";
  const prefix = val > 0 ? "+" : "";
  return `${prefix}${formatNumber(val, decimals)}`;
}

export function pctStr(val: number | null | undefined): string {
  if (val == null || isNaN(val)) return "—";
  const prefix = val > 0 ? "+" : "";
  return `${prefix}${val.toFixed(2)}%`;
}

export function fmtNum(val: number | null | undefined, dec = 2): string {
  if (val == null || isNaN(val)) return "—";
  return val.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec });
}

const MARKET_ORDER = ["美股", "港股", "A股", "B股", "日股", "基金"];
const MARKET_COLORS: Record<string, string> = {
  A: "#3b82f6", HK: "#f59e0b", US: "#10b981", JP: "#ef4444", B: "#6366f1", "基金": "#8b5cf6",
  "A股": "#3b82f6", "港股": "#f59e0b", "美股": "#10b981", "日股": "#ef4444", "B股": "#6366f1",
};
const MARKET_LABELS: Record<string, Record<string, string>> = {
  A: { zh: "A股", en: "A-Share" }, HK: { zh: "港股", en: "HK" }, US: { zh: "美股", en: "US" },
  JP: { zh: "日股", en: "JP" }, B: { zh: "B股", en: "B-Share" },
  "A股": { zh: "A股", en: "A" }, "港股": { zh: "港股", en: "HK" }, "美股": { zh: "美股", en: "US" },
  "日股": { zh: "日股", en: "JP" }, "B股": { zh: "B股", en: "B" }, "基金": { zh: "基金", en: "Fund" },
};
export function mktLabel(m: string, locale: string) { return MARKET_LABELS[m]?.[locale] || m; }
export function mktColor(m: string) { return MARKET_COLORS[m] || "#6b7280"; }
export function sortMarkets(keys: string[]) {
  return [...keys].sort((a, b) => {
    const ai = MARKET_ORDER.indexOf(a); const bi = MARKET_ORDER.indexOf(b);
    return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
  });
}

// ══════════════════════════════════════════
// Section Header
// ══════════════════════════════════════════

export function SectionTitle({ children, note }: { children: React.ReactNode; note?: string }) {
  return (
    <div className="mt-8 mb-4">
      <div className="text-sm font-semibold text-gray-900 dark:text-white uppercase tracking-wide pb-2 border-b-2 border-gray-200 dark:border-gray-700">
        {children}
      </div>
      {note && <div className="text-[10px] text-gray-400 font-mono mt-1 leading-relaxed whitespace-pre-line">{note}</div>}
    </div>
  );
}
