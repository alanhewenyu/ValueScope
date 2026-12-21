"use client";

import { useState, useEffect, useRef } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight, History, PieChart, Plug } from "lucide-react";
import SearchBar from "@/components/SearchBar";
import LanguageToggle from "@/components/LanguageToggle";
import { useI18n } from "@/lib/i18n";
import { useAuth } from "@/lib/auth-context";
import { preloadValuation } from "@/lib/api";
import { useSettings } from "@/lib/settings";
import { trackEvent } from "@/lib/gtag";

export default function Home() {
  const { t, locale } = useI18n();
  const { user, loading: authLoading, logout } = useAuth();
  const router = useRouter();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  const { ready, fmpApiKey } = useSettings();
  const preloadTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const cancelPreload = () => clearTimeout(preloadTimer.current);
  useEffect(() => () => clearTimeout(preloadTimer.current), []);
  function prepareExample(symbol: string, delay = 180) {
    cancelPreload();
    if (!ready || fmpApiKey) return;
    if (!delay) preloadValuation(symbol);
    else preloadTimer.current = setTimeout(() => preloadValuation(symbol), delay);
  }

  // Close menu on outside click
  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    }
    if (menuOpen) document.addEventListener("mousedown", handleClick);
    return () => document.removeEventListener("mousedown", handleClick);
  }, [menuOpen]);

  const zh = locale === "zh";
  const examples = [
    ["600519.SS", zh ? "贵州茅台" : "Moutai"],
    ["0700.HK", zh ? "腾讯控股" : "Tencent"],
    ["300750.SZ", zh ? "宁德时代" : "CATL"],
  ];

  return (
    <div className="vs-home flex flex-1 flex-col">
      <header className="flex w-full items-center justify-between px-[var(--home-gutter)] py-[clamp(1rem,3dvh,1.75rem)]">
        <span className="inline-flex items-center gap-1.5 text-base min-[370px]:gap-2 min-[370px]:text-xl font-bold tracking-tight text-slate-900 dark:text-white">
          <svg className="size-6 min-[370px]:size-8" width="32" height="32" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="9" fill="#2259df" />
            <path d="M7 10l8 13L25 7" fill="none" stroke="white" strokeWidth="3.4" strokeLinecap="round" strokeLinejoin="round" />
            <circle cx="24" cy="22" r="2.5" fill="#9ddfff" />
          </svg>
          ValueScope
        </span>
        <nav className="flex items-center gap-2 min-[370px]:gap-3 whitespace-nowrap text-sm text-slate-600 sm:gap-6 dark:text-slate-300">
          <Link href="/history" aria-label={zh ? "估值记录" : "History"} className="hover:text-blue-600">
            <History className="size-5 sm:hidden" /><span className="hidden sm:inline">{zh ? "估值记录" : "History"}</span>
          </Link>
          <Link href="/portfolio" aria-label={zh ? "投资组合" : "Portfolio"} className="hover:text-blue-600">
            <PieChart className="size-5 sm:hidden" /><span className="hidden sm:inline">{zh ? "投资组合" : "Portfolio"}</span>
          </Link>
          <LanguageToggle />
          {!authLoading && !user && (
            <Link
              href="/auth"
              className="px-2 min-[370px]:px-3 py-1.5 bg-slate-900 hover:bg-blue-700 dark:bg-slate-700 text-white text-xs font-medium rounded-lg transition-colors"
            >
              {t.authLogin}
            </Link>
          )}
          {!authLoading && user && (
            <div className="relative" ref={menuRef}>
              <button
                aria-label={user.email} aria-expanded={menuOpen}
                onClick={() => setMenuOpen(!menuOpen)}
                className="w-7 h-7 rounded-full bg-blue-600 text-white text-xs flex items-center justify-center font-medium hover:bg-blue-700 transition-colors"
              >
                {user.email[0].toUpperCase()}
              </button>
              {menuOpen && (
                <div className="absolute right-0 top-full mt-2 w-48 bg-white dark:bg-gray-900 rounded-xl border border-gray-200 dark:border-gray-800 shadow-lg py-2 z-50">
                  <div className="px-4 py-2 text-xs text-gray-500 dark:text-gray-400 truncate border-b border-gray-100 dark:border-gray-800">
                    {user.email}
                  </div>
                  <button
                    onClick={() => { logout(); setMenuOpen(false); router.push("/"); }}
                    className="w-full text-left px-4 py-2 text-sm text-red-600 dark:text-red-400 hover:bg-gray-100 dark:hover:bg-gray-800"
                  >
                    {t.authLogout}
                  </button>
                </div>
              )}
            </div>
          )}
        </nav>
      </header>

      <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col items-center justify-center px-4 py-5 text-center sm:px-8">
        <h1 className="text-[clamp(1.5rem,7.5vw,3.5rem)] font-bold leading-tight tracking-tight text-slate-950 dark:text-white">
          {zh ? <>这只股票<span className="text-blue-600 dark:text-blue-400">值多少钱</span>？</> :
            <>What’s this stock <span className="text-blue-600 dark:text-blue-400">worth?</span></>}
        </h1>
        <p className="mt-[clamp(0.5rem,1.8dvh,1rem)] max-w-xl text-balance text-sm leading-6 text-slate-600 sm:text-lg dark:text-slate-300">
          {zh ? <>根据历史财报调整增长率和利润率，<br className="sm:hidden" />用 DCF 估算每股价值。</> :
            "Start with company financials. Adjust growth and margins to estimate fair value per share with a DCF model."}
        </p>
        <SearchBar size="lg" className="mt-[clamp(1.25rem,4dvh,2.5rem)] w-full max-w-2xl" />
        <div className="mt-[clamp(0.375rem,1.5dvh,1rem)] flex flex-wrap items-center justify-center gap-x-2 gap-y-2 text-xs sm:gap-x-4 sm:text-sm">
          <span className="text-slate-500 dark:text-slate-400">{zh ? "试算" : "Try"}</span>
          {examples.map(([symbol, name]) => (
            <Link key={symbol} prefetch={false} href={`/stock/${symbol}/dcf`}
              onMouseEnter={() => prepareExample(symbol)} onMouseLeave={cancelPreload}
              onFocus={() => prepareExample(symbol)} onBlur={cancelPreload}
              onClick={() => {
                prepareExample(symbol, 0);
                trackEvent("home_example_click", { ticker: symbol });
              }}
              className="rounded-md px-1.5 py-2 font-medium text-slate-700 hover:bg-blue-50 hover:text-blue-700 dark:text-slate-200 dark:hover:bg-slate-800">
              {name}<span className="ml-1.5 hidden font-mono text-xs text-slate-500 sm:inline dark:text-slate-400">{symbol}</span>
            </Link>
          ))}
        </div>
        <p className="mt-1.5 text-xs leading-5 text-slate-500 dark:text-slate-400">
          {zh ? "A 股、港股可直接使用 · 美股、日股需 FMP API Key" :
            "China A-shares and Hong Kong are free. US and Japan require an FMP API key."}
        </p>
        <Link href="/mcp" onClick={() => trackEvent("mcp_docs_click", { link_location: "home_guide" })}
          className="group mt-[clamp(1rem,5dvh,3.5rem)] inline-flex items-center gap-2 border-t border-slate-200 px-2 pt-[clamp(0.75rem,2dvh,1.5rem)] text-xs text-slate-600 hover:text-blue-600 sm:text-sm dark:border-slate-800 dark:text-slate-300">
          <Plug className="size-4" />
          {zh ? "在 Claude 或 ChatGPT 中使用" : "Use in Claude or ChatGPT"}
          <span className="font-medium text-blue-600 dark:text-blue-400">{zh ? "MCP 指南" : "MCP guide"}</span>
          <ArrowRight className="size-4 transition-transform group-hover:translate-x-1" />
        </Link>
      </main>
    </div>
  );
}
