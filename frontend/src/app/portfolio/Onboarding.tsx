"use client";

import Link from "next/link";
import React, { useState } from "react";
import { trackEvent } from "@/lib/gtag";
import {
  upsertPosition,
  upsertAccountSetting,
  triggerSnapshot,
  searchStocks,
  type PortfolioData,
  importCSV,
  getImportTemplateUrl,
} from "@/lib/api";

// ══════════════════════════════════════════
// Onboarding — Simplified empty state for new users (1-step)
// ══════════════════════════════════════════

/** 3-step setup wizard — the golden five minutes. Broker presets carry the
 *  cost-method / HK-Connect configuration so new users never have to learn
 *  what 摊薄成本 means; finishing triggers a day-0 snapshot so the NAV curve
 *  starts today instead of tomorrow morning. */
const BROKER_PRESETS: { name: string; cost: "diluted" | "average"; hk: boolean }[] = [
  { name: "华泰证券", cost: "diluted", hk: true },
  { name: "中信证券", cost: "diluted", hk: true },
  { name: "招商证券", cost: "diluted", hk: true },
  { name: "东方财富", cost: "diluted", hk: true },
  { name: "富途", cost: "diluted", hk: false },
  { name: "盈透 IBKR", cost: "average", hk: false },
];

function _normalizeTicker(raw: string): { ticker: string; market: string; currency: string } | null {
  const t = raw.trim().toUpperCase();
  if (!t) return null;
  if (/^\d{6}$/.test(t)) {
    const ss = ["600", "601", "603", "605", "688"].some((p) => t.startsWith(p));
    return { ticker: t + (ss ? ".SS" : ".SZ"), market: "A股", currency: "CNY" };
  }
  if (/^\d{1,5}$/.test(t)) return { ticker: t.padStart(4, "0") + ".HK", market: "港股", currency: "HKD" };
  if (t.endsWith(".HK")) return { ticker: t, market: "港股", currency: "HKD" };
  if (t.endsWith(".T")) return { ticker: t, market: "日股", currency: "JPY" };
  if (t.endsWith(".SS") || t.endsWith(".SZ")) return { ticker: t, market: "A股", currency: "CNY" };
  if (/^[A-Z.\-]{1,6}$/.test(t)) return { ticker: t, market: "美股", currency: "USD" };
  return { ticker: t, market: "美股", currency: "USD" };
}

function SetupWizard({ locale, onRefresh }: { locale: string; onRefresh: () => void }) {
  const zh = locale === "zh";
  const [step, setStep] = useState(1);
  const [broker, setBroker] = useState<string>("");
  const [customBroker, setCustomBroker] = useState("");
  const [rows, setRows] = useState<{ code: string; qty: string; cost: string }[]>(
    [{ code: "", qty: "", cost: "" }, { code: "", qty: "", cost: "" }, { code: "", qty: "", cost: "" }]);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState("");

  const preset = BROKER_PRESETS.find((b) => b.name === broker);
  const brokerName = broker === "__custom__" ? customBroker.trim() : broker;
  const inputCls = "w-full px-2 py-1.5 text-sm rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 focus:ring-1 focus:ring-blue-500 focus:outline-none";

  async function finish() {
    const valid = rows
      .map((r) => ({ norm: _normalizeTicker(r.code), qty: parseFloat(r.qty), cost: parseFloat(r.cost) }))
      .filter((r) => r.norm && r.qty > 0 && r.cost > 0) as { norm: NonNullable<ReturnType<typeof _normalizeTicker>>; qty: number; cost: number }[];
    if (valid.length === 0) { alert(zh ? "请至少填写一行有效持仓（代码/数量/成本）" : "Enter at least one valid row"); return; }
    setBusy(true);
    try {
      setProgress(zh ? "创建账户…" : "Creating account…");
      await upsertAccountSetting({
        broker: brokerName, capital_mode: "cost",
        cost_method: preset?.cost ?? "diluted", hk_connect: preset?.hk ?? false,
      });
      for (let i = 0; i < valid.length; i++) {
        const v = valid[i];
        setProgress(zh ? `添加持仓 ${i + 1}/${valid.length}…` : `Adding position ${i + 1}/${valid.length}…`);
        let name = v.norm.ticker;
        try {
          const hits = await searchStocks(v.norm.ticker.replace(/\.(SS|SZ|HK|T)$/, ""), "");
          const hit = hits.find((h) => h.symbol === v.norm.ticker) || hits[0];
          if (hit?.name) name = hit.name;
        } catch { /* name = ticker */ }
        await upsertPosition({
          ticker: v.norm.ticker, name, market: v.norm.market, broker: brokerName,
          quantity: v.qty, cost_price: v.cost, currency: v.norm.currency,
        });
      }
      setProgress(zh ? "生成你的第一张资产快照（约半分钟）…" : "Taking your first snapshot (~30s)…");
      try { await triggerSnapshot(); } catch { /* daily scheduler will cover it */ }
      trackEvent("onboarding_complete", { positions: valid.length });
      setStep(3);
      onRefresh();
    } catch {
      alert(zh ? "保存失败，请重试" : "Save failed, please retry");
    } finally { setBusy(false); setProgress(""); }
  }

  return (
    <div className="rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 p-5">
      {/* Step indicator */}
      <div className="flex items-center justify-center gap-2 mb-4">
        {[1, 2, 3].map((n) => (
          <React.Fragment key={n}>
            <span className={`w-6 h-6 rounded-full text-xs flex items-center justify-center font-medium ${step >= n ? "bg-blue-600 text-white" : "bg-gray-200 dark:bg-gray-700 text-gray-500"}`}>{n}</span>
            {n < 3 && <span className={`w-8 h-0.5 ${step > n ? "bg-blue-600" : "bg-gray-200 dark:bg-gray-700"}`} />}
          </React.Fragment>
        ))}
      </div>

      {step === 1 && (
        <>
          <div className="text-sm font-medium text-gray-800 dark:text-gray-200 mb-1 text-center">{zh ? "选择你的券商" : "Pick your broker"}</div>
          <div className="text-[11px] text-gray-400 mb-3 text-center">{zh ? "成本口径、港股通结算会自动配置好，以后可在设置中修改或添加更多账户" : "Cost method & HK-Connect are configured automatically; add more accounts later in Settings"}</div>
          <div className="grid grid-cols-3 gap-2 mb-2">
            {BROKER_PRESETS.map((b) => (
              <button key={b.name} onClick={() => setBroker(b.name)}
                className={`px-2 py-2 text-xs rounded-lg border transition-colors ${broker === b.name ? "bg-blue-600 text-white border-blue-600" : "bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-300 border-gray-300 dark:border-gray-700 hover:border-blue-400"}`}>
                {b.name}
              </button>
            ))}
          </div>
          <button onClick={() => setBroker("__custom__")}
            className={`w-full px-2 py-1.5 text-xs rounded-lg border mb-2 ${broker === "__custom__" ? "border-blue-500 text-blue-600" : "border-dashed border-gray-300 dark:border-gray-700 text-gray-400 hover:border-blue-400"}`}>
            {zh ? "其他券商…" : "Other broker…"}
          </button>
          {broker === "__custom__" && (
            <input className={`${inputCls} mb-2`} placeholder={zh ? "券商名称" : "Broker name"} value={customBroker} onChange={(e) => setCustomBroker(e.target.value)} />
          )}
          <button disabled={!brokerName} onClick={() => setStep(2)}
            className="w-full px-4 py-2.5 text-sm rounded-lg bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-40 font-medium">
            {zh ? "下一步" : "Next"}
          </button>
        </>
      )}

      {step === 2 && (
        <>
          <div className="text-sm font-medium text-gray-800 dark:text-gray-200 mb-1 text-center">{zh ? `录入「${brokerName}」的持仓` : `Positions at ${brokerName}`}</div>
          <div className="text-[11px] text-gray-400 mb-3 text-center">{zh ? "代码直接抄券商 App：600519 / 0700 / AAPL 都行，名称自动识别" : "Codes as in your broker app: 600519 / 0700 / AAPL — names auto-resolve"}</div>
          <div className="space-y-1.5 mb-2">
            <div className="grid grid-cols-[1fr_90px_90px_24px] gap-1.5 text-[10px] text-gray-400 px-1">
              <span>{zh ? "代码" : "Code"}</span><span>{zh ? "数量" : "Qty"}</span><span>{zh ? "成本价" : "Cost"}</span><span />
            </div>
            {rows.map((r, i) => (
              <div key={i} className="grid grid-cols-[1fr_90px_90px_24px] gap-1.5">
                <input className={inputCls} placeholder="600519 / 0700 / AAPL" value={r.code}
                  onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, code: e.target.value } : x))} />
                <input className={inputCls} inputMode="decimal" placeholder="100" value={r.qty}
                  onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, qty: e.target.value } : x))} />
                <input className={inputCls} inputMode="decimal" placeholder="10.5" value={r.cost}
                  onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, cost: e.target.value } : x))} />
                <button className="text-gray-300 hover:text-red-400" onClick={() => setRows(rows.filter((_, j) => j !== i))}>✕</button>
              </div>
            ))}
          </div>
          <button onClick={() => setRows([...rows, { code: "", qty: "", cost: "" }])}
            className="text-xs text-blue-500 hover:text-blue-700 mb-3">+ {zh ? "加一行" : "Add row"}</button>
          <div className="flex gap-2">
            <button onClick={() => setStep(1)} className="px-4 py-2.5 text-sm rounded-lg border border-gray-300 dark:border-gray-700 text-gray-500">{zh ? "上一步" : "Back"}</button>
            <button disabled={busy} onClick={finish}
              className="flex-1 px-4 py-2.5 text-sm rounded-lg bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 font-medium">
              {busy ? (progress || "...") : (zh ? "完成设置" : "Finish")}
            </button>
          </div>
        </>
      )}

      {step === 3 && (
        <div className="text-center py-4">
          <div className="text-4xl mb-3">🎉</div>
          <div className="text-base font-semibold text-gray-900 dark:text-white mb-2">{zh ? "完成！你的第一张资产快照已生成" : "Done! Your first snapshot is in"}</div>
          <div className="text-xs text-gray-500 leading-relaxed max-w-xs mx-auto">
            {zh ? "从明天起每日自动更新净值曲线。入金出金请用「资金流」记录，日常盈亏无需任何操作。" : "The NAV curve updates daily from tomorrow. Record deposits/withdrawals in Flows; daily P&L needs nothing from you."}
          </div>
          <Link href="/portfolio/guide" className="inline-block mt-3 text-xs text-blue-500 hover:underline">
            {zh ? "📖 阅读记账指南（净值、本金、资金流的完整说明）" : "📖 Read the accounting guide"}
          </Link>
        </div>
      )}
    </div>
  );
}

export function OnboardingCard({ locale, onRefresh, onOpenPanel }: { locale: string; onRefresh: () => void; onOpenPanel: (tab?: "edit" | "close" | "cash" | "flows" | "settings") => void }) {
  const zh = locale === "zh";
  const [importing, setImporting] = useState(false);
  const fileRef = React.useRef<HTMLInputElement>(null);

  async function handleImport(file: File) {
    setImporting(true);
    try {
      const result = await importCSV(file);
      // Store flags in sessionStorage so SetupTipsBanner can display tips
      sessionStorage.setItem("vs_just_imported", "1");
      if (result.warnings && result.warnings.length > 0) {
        sessionStorage.setItem("vs_import_warnings", JSON.stringify(result.warnings));
      }
      try { await triggerSnapshot(); } catch { /* daily scheduler covers it */ }
      onRefresh();
    } catch {
      alert(zh ? "导入失败，请检查文件格式" : "Import failed. Check file format.");
    } finally {
      setImporting(false);
    }
  }

  // Mini demo data for preview
  const demoKpis = zh
    ? [{ l: "资产总值", v: "¥2,582,918" }, { l: "未实现盈亏", v: "+¥656,476", c: "text-red-500" }, { l: "日盈亏", v: "+¥8,759", c: "text-red-500" }, { l: "持仓数", v: "45" }]
    : [{ l: "Total Assets", v: "¥2,582,918" }, { l: "Unrealized P&L", v: "+¥656,476", c: "text-red-500" }, { l: "Daily P&L", v: "+¥8,759", c: "text-red-500" }, { l: "Positions", v: "45" }];
  const demoAlloc = [
    { label: zh ? "A股" : "A-Share", pct: 42, color: "bg-blue-500" },
    { label: zh ? "港股" : "HK", pct: 28, color: "bg-emerald-500" },
    { label: zh ? "美股" : "US", pct: 22, color: "bg-amber-500" },
    { label: zh ? "日股" : "JP", pct: 8, color: "bg-purple-500" },
  ];

  return (
    <div className="max-w-2xl mx-auto mt-4 mb-8">
      {/* Hero */}
      <div className="text-center mb-6">
        <h2 className="text-2xl font-bold text-gray-900 dark:text-white mb-2">
          Portfolio Tracker
        </h2>
        <p className="text-sm text-gray-500 whitespace-nowrap">
          {zh
            ? "跨市场投资组合追踪工具 — 一站式管理你在 A股、港股、美股、日股的所有持仓"
            : "Cross-market portfolio tracker — manage A-shares, HK, US & JP stocks in one place"}
        </p>
      </div>

      {/* Mini dashboard preview */}
      <div className="rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 shadow-sm overflow-hidden mb-6">
        <div className="px-4 py-2 border-b border-gray-100 dark:border-gray-800 flex items-center gap-2">
          <div className="flex gap-1">
            <span className="w-2.5 h-2.5 rounded-full bg-red-400" />
            <span className="w-2.5 h-2.5 rounded-full bg-yellow-400" />
            <span className="w-2.5 h-2.5 rounded-full bg-green-400" />
          </div>
          <span className="text-[10px] text-gray-400 ml-1">Portfolio Tracker</span>
        </div>
        <div className="p-4 space-y-3">
          {/* KPI row */}
          <div className="grid grid-cols-4 gap-2">
            {demoKpis.map((k) => (
              <div key={k.l} className="text-center">
                <div className="text-[10px] text-gray-400 truncate">{k.l}</div>
                <div className={`text-sm font-semibold font-mono ${k.c || "text-gray-800 dark:text-gray-200"}`}>{k.v}</div>
              </div>
            ))}
          </div>
          {/* Allocation bar */}
          <div>
            <div className="text-[10px] text-gray-400 mb-1">{zh ? "资产配置" : "Asset Allocation"}</div>
            <div className="flex h-3 rounded-full overflow-hidden">
              {demoAlloc.map((a) => (
                <div key={a.label} className={`${a.color} transition-all`} style={{ width: `${a.pct}%` }} />
              ))}
            </div>
            <div className="flex justify-between mt-1">
              {demoAlloc.map((a) => (
                <span key={a.label} className="text-[9px] text-gray-400">{a.label} {a.pct}%</span>
              ))}
            </div>
          </div>
          {/* Mini NAV chart with benchmark line */}
          {(() => {
            const nav = [50,48,52,55,53,58,56,60,57,62,64,61,66,68,65,70,72,69,74,76,73,78,80,77,82,85,83,88];
            const bench = [50,49,51,53,52,54,53,55,54,56,57,56,58,59,58,60,61,60,62,63,62,64,65,64,66,67,66,68];
            const h = 64, w = 400, pad = 2;
            const toPath = (pts: number[]) => {
              const min = Math.min(...nav, ...bench), max = Math.max(...nav, ...bench);
              return pts.map((v, i) => {
                const x = pad + (i / (pts.length - 1)) * (w - pad * 2);
                const y = h - pad - ((v - min) / (max - min)) * (h - pad * 2);
                return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
              }).join(" ");
            };
            return (
              <div>
                <svg viewBox={`0 0 ${w} ${h}`} className="w-full" style={{ height: 64 }}>
                  <path d={toPath(bench)} fill="none" stroke="#9ca3af" strokeWidth="1.2" strokeDasharray="3,2" opacity="0.6" />
                  <path d={toPath(nav)} fill="none" stroke="#3b82f6" strokeWidth="1.5" />
                </svg>
                <div className="flex items-center justify-center gap-3 mt-1">
                  <span className="flex items-center gap-1 text-[9px] text-gray-400">
                    <span className="inline-block w-3 h-[2px] bg-blue-500 rounded" /> {zh ? "组合净值" : "Portfolio NAV"}
                  </span>
                  <span className="flex items-center gap-1 text-[9px] text-gray-400">
                    <span className="inline-block w-3 h-[2px] bg-gray-400 rounded" style={{ borderTop: "1px dashed" }} /> {zh ? "基准指数" : "Benchmark"}
                  </span>
                </div>
              </div>
            );
          })()}
        </div>
      </div>

      {/* Feature highlights */}
      <div className="grid grid-cols-2 gap-x-6 gap-y-3 mb-8 px-4">
        {(zh ? [
          { icon: "🌏", text: "跨市场、跨账户，统一追踪所有持仓与实时行情" },
          { icon: "📈", text: "未实现 & 已实现盈亏、日 / 周 / YTD 收益追踪" },
          { icon: "🎯", text: "资产配置分析（按市场 / 币种 / 行业）" },
          { icon: "📊", text: "净值曲线 + 沪深300 / 恒指 / 标普 基准对比" },
          { icon: "⚡", text: "风险分析 & 收益归因，量化投资表现" },
          { icon: "📰", text: "持仓相关新闻、财报日历、评级变动推送" },
        ] : [
          { icon: "🌏", text: "Cross-market, cross-account — track all positions with live quotes" },
          { icon: "📈", text: "Unrealized & realized P&L, daily / weekly / YTD" },
          { icon: "🎯", text: "Allocation analysis by market / currency / sector" },
          { icon: "📊", text: "NAV chart + CSI300 / HSI / S&P500 benchmarks" },
          { icon: "⚡", text: "Risk analysis & return attribution, quantify performance" },
          { icon: "📰", text: "News, earnings calendar & rating changes feed" },
        ]).map((f, i) => (
          <div key={i} className="flex items-start gap-2">
            <span className="text-base shrink-0 mt-0.5">{f.icon}</span>
            <span className="text-xs text-gray-600 dark:text-gray-400 leading-relaxed">{f.text}</span>
          </div>
        ))}
      </div>

      {/* CTA: 3-step wizard is the primary path */}
      <div className="max-w-md mx-auto space-y-3">
        <SetupWizard locale={locale} onRefresh={onRefresh} />
        <input ref={fileRef} type="file" accept=".csv" className="hidden"
          onChange={(e) => { const f = e.target.files?.[0]; if (f) handleImport(f); }} />
        <div className="flex items-center justify-center gap-4">
          <button onClick={() => fileRef.current?.click()} disabled={importing}
            className="text-xs text-gray-400 hover:text-blue-500 underline underline-offset-2">
            {importing ? (zh ? "导入中..." : "Importing...") : (zh ? "或上传 CSV 批量导入" : "or bulk-import CSV")}
          </button>
          <a href={getImportTemplateUrl("portfolio")} download
            className="text-xs text-gray-400 hover:text-blue-500 underline underline-offset-2">
            {zh ? "下载模板" : "Template"}
          </a>
          <button onClick={() => onOpenPanel("edit")}
            className="text-xs text-gray-400 hover:text-blue-500 underline underline-offset-2">
            {zh ? "手动添加" : "Add manually"}
          </button>
        </div>
      </div>
    </div>
  );
}


// ══════════════════════════════════════════
// Setup Tips Banner — shown after import, dismissible
// ══════════════════════════════════════════

export function SetupTipsBanner({ locale, data, onOpenPanel }: {
  locale: string; data: PortfolioData;
  onOpenPanel: (tab: "cash" | "settings") => void;
}) {
  const zh = locale === "zh";
  const [dismissedCash, setDismissedCash] = useState(() => localStorage.getItem("vs_tip_cash") === "1");
  const [importWarnings] = useState<string[]>(() => {
    try { return JSON.parse(sessionStorage.getItem("vs_import_warnings") || "[]") ?? []; }
    catch { return []; }
  });
  const [dismissedWarnings, setDismissedWarnings] = useState(false);

  function dismissCash() { setDismissedCash(true); localStorage.setItem("vs_tip_cash", "1"); }
  function dismissMode() { localStorage.setItem("vs_tip_mode", "1"); }
  function dismissWarning() { setDismissedWarnings(true); sessionStorage.removeItem("vs_import_warnings"); }

  // Show cash tip if total cash is 0
  const showCash = !dismissedCash && data.summary.cash_cny === 0;
  // Show mode tip only right after an import (sessionStorage flag), not for returning users

  const showMode = false; // capital_mode retired — unified capital needs no mode choice
  // Show import warnings (similar account names)
  const showWarnings = !dismissedWarnings && importWarnings.length > 0;

  if (!showCash && !showMode && !showWarnings) return null;

  return (
    <div className="space-y-2 mb-4">
      {showCash && (
        <div className="flex items-start gap-3 p-3 rounded-lg bg-amber-50 dark:bg-amber-900/20 border border-amber-200 dark:border-amber-800">
          <span className="text-lg shrink-0">💰</span>
          <div className="flex-1 min-w-0">
            <p className="text-sm text-amber-800 dark:text-amber-200">
              {zh
                ? "还没有设置现金余额。添加各账户的现金，让资产总值和收益率计算更准确。"
                : "Cash balances not set. Add cash for each account for accurate total assets and returns."}
            </p>
            <button onClick={() => onOpenPanel("cash")}
              className="text-xs text-amber-700 dark:text-amber-300 hover:underline font-medium mt-1">
              {zh ? "去设置 →" : "Set up →"}
            </button>
          </div>
          <button onClick={dismissCash} className="text-amber-400 hover:text-amber-600 text-lg leading-none shrink-0" title="Dismiss">×</button>
        </div>
      )}

      {showWarnings && (
        <div className="flex items-start gap-3 p-3 rounded-lg bg-orange-50 dark:bg-orange-900/20 border border-orange-200 dark:border-orange-800">
          <span className="text-lg shrink-0">⚠️</span>
          <div className="flex-1 min-w-0">
            {importWarnings.map((w, i) => (
              <p key={i} className="text-sm text-orange-800 dark:text-orange-200">{w}</p>
            ))}
            <button onClick={() => onOpenPanel("settings")}
              className="text-xs text-orange-700 dark:text-orange-300 hover:underline font-medium mt-1">
              {zh ? "去「设置」检查 →" : "Check in Settings →"}
            </button>
          </div>
          <button onClick={dismissWarning} className="text-orange-400 hover:text-orange-600 text-lg leading-none shrink-0" title="Dismiss">×</button>
        </div>
      )}

      {showMode && (
        <div className="flex items-start gap-3 p-3 rounded-lg bg-blue-50 dark:bg-blue-900/20 border border-blue-200 dark:border-blue-800">
          <span className="text-lg shrink-0">📋</span>
          <div className="flex-1 min-w-0">
            <p className="text-sm text-blue-800 dark:text-blue-200 mb-1">
              {zh
                ? "所有账户默认使用「成本模式」。如有外币或封闭账户，建议切换为「入金模式」。"
                : "All accounts default to Cost mode. Switch to Deposit mode for foreign-currency or closed accounts."}
            </p>
            <div className="text-xs text-blue-700/80 dark:text-blue-300/80 space-y-1 mb-2">
              <p>{zh
                ? "📊 成本模式：Capital = 持仓成本 + 现金 − 已实现盈亏。适合大部分账户，Capital 始终等于原始投入。"
                : "📊 Cost mode: Capital = cost + cash − realized P&L. Suits most accounts — Capital always equals original investment."}</p>
              <p>{zh
                ? "💰 入金模式：用固定入金金额作为 Capital，忽略汇率波动。例如：汇入 100 万人民币到港股账户，无论汇率变化 Capital 始终 100 万。"
                : "💰 Deposit mode: Use fixed deposit amount as Capital, ignoring FX changes. E.g., ¥1M remitted to HK account stays ¥1M Capital regardless of exchange rate."}</p>
            </div>
            <button onClick={() => onOpenPanel("settings")}
              className="text-xs text-blue-700 dark:text-blue-300 hover:underline font-medium">
              {zh ? "去设置 →" : "Set up →"}
            </button>
          </div>
          <button onClick={dismissMode} className="text-blue-400 hover:text-blue-600 text-lg leading-none shrink-0" title="Dismiss">×</button>
        </div>
      )}
    </div>
  );
}
