"use client";

import { useState, useEffect, useMemo } from "react";
import { bookDate } from "@/lib/portfolio-comparison";
import {
  getPortfolioNews,
  getPortfolioEarnings,
  getPortfolioRatings,
  type PortfolioNewsItem,
  type PortfolioEarningsEvent,
  type PortfolioRatingChange,
} from "@/lib/api";

// ══════════════════════════════════════════
// Earnings Calendar (month grid)
// ══════════════════════════════════════════

/** Extract short display name: "Xiaomi Corporation" → "Xiaomi", "安踏体育用品有限公司" → "安踏体育" */
function shortName(name: string, ticker: string): string {
  if (!name || name === ticker) return ticker;
  // Chinese names: keep first 2-4 chars (before 集团/公司/有限/控股/股份 etc.)
  const zhCut = name.match(/^([\u4e00-\u9fff]{2,4})/);
  if (zhCut) return zhCut[1];
  // English: take first word (skip generic prefixes), limit length
  const word = name.replace(/^(The|the)\s+/, "").split(/[\s,.(]+/)[0];
  return word.length > 10 ? word.slice(0, 9) : word;
}

function EarningsCalendar({ earnings, zh }: { earnings: PortfolioEarningsEvent[]; zh: boolean }) {
  const eventsByDate = useMemo(() => {
    const map: Record<string, PortfolioEarningsEvent[]> = {};
    for (const e of earnings) {
      const d = e.date?.slice(0, 10);
      if (!d) continue;
      if (!map[d]) map[d] = [];
      map[d].push(e);
    }
    return map;
  }, [earnings]);

  const months = useMemo(() => {
    const dates = earnings.map((e) => e.date?.slice(0, 7)).filter(Boolean);
    const unique = [...new Set(dates)].sort();
    if (unique.length === 0) {
      return [bookDate().slice(0, 7)];
    }
    return unique;
  }, [earnings]);

  const [activeMonth, setActiveMonth] = useState(() => {
    const upcomingMonth = earnings.find((e) => e.status === "upcoming")?.date?.slice(0, 7);
    return upcomingMonth && months.includes(upcomingMonth) ? upcomingMonth : months[0];
  });

  const monthIdx = months.indexOf(activeMonth);
  const canPrev = monthIdx > 0;
  const canNext = monthIdx < months.length - 1;

  const calendarDays = useMemo(() => {
    const [y, m] = activeMonth.split("-").map(Number);
    const firstDay = new Date(y, m - 1, 1);
    const startDow = (firstDay.getDay() + 6) % 7; // Monday=0
    const daysInMonth = new Date(y, m, 0).getDate();
    const cells: { day: number; dateStr: string; events: PortfolioEarningsEvent[] }[] = [];
    for (let i = 0; i < startDow; i++) cells.push({ day: 0, dateStr: "", events: [] });
    for (let d = 1; d <= daysInMonth; d++) {
      const dateStr = `${activeMonth}-${String(d).padStart(2, "0")}`;
      cells.push({ day: d, dateStr, events: eventsByDate[dateStr] || [] });
    }
    // Pad to fill last row
    while (cells.length % 7 !== 0) cells.push({ day: 0, dateStr: "", events: [] });
    return cells;
  }, [activeMonth, eventsByDate]);

  const today = new Date().toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).slice(0, 10);
  const dayHeaders = zh
    ? ["一", "二", "三", "四", "五", "六", "日"]
    : ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

  const formatMonth = (ym: string) => {
    const [y, m] = ym.split("-").map(Number);
    if (zh) return `${y}年${m}月`;
    const names = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
    return `${names[m - 1]} ${y}`;
  };

  // Color palette for earnings tags — cycle through
  const tagColors = [
    "bg-blue-100 dark:bg-blue-900/40 text-blue-700 dark:text-blue-300",
    "bg-emerald-100 dark:bg-emerald-900/40 text-emerald-700 dark:text-emerald-300",
    "bg-violet-100 dark:bg-violet-900/40 text-violet-700 dark:text-violet-300",
    "bg-rose-100 dark:bg-rose-900/40 text-rose-700 dark:text-rose-300",
    "bg-amber-100 dark:bg-amber-900/40 text-amber-700 dark:text-amber-300",
    "bg-cyan-100 dark:bg-cyan-900/40 text-cyan-700 dark:text-cyan-300",
  ];
  // Assign stable colors by ticker
  const tickerColorMap = useMemo(() => {
    const map: Record<string, string> = {};
    const tickers = [...new Set(earnings.map((e) => e.ticker))];
    tickers.forEach((t, i) => { map[t] = tagColors[i % tagColors.length]; });
    return map;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [earnings]);

  const daysUntil = (dateStr: string) => {
    const diff = new Date(dateStr).getTime() - Date.now();
    const days = Math.ceil(diff / 86400000);
    if (days < 0) return "";
    if (days === 0) return zh ? "今天" : "Today";
    return zh ? `${days}天后` : `in ${days}d`;
  };

  return (
    <div>
      {/* Month navigation */}
      <div className="flex items-center justify-center gap-6 mb-4">
        <button onClick={() => canPrev && setActiveMonth(months[monthIdx - 1])}
          disabled={!canPrev}
          className="w-7 h-7 rounded-full flex items-center justify-center text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 hover:text-gray-600 dark:hover:text-gray-300 disabled:opacity-20 disabled:hover:bg-transparent transition-colors">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><polyline points="15 18 9 12 15 6"/></svg>
        </button>
        <span className="text-[15px] font-semibold text-gray-800 dark:text-gray-200 min-w-[150px] text-center">
          {formatMonth(activeMonth)}
        </span>
        <button onClick={() => canNext && setActiveMonth(months[monthIdx + 1])}
          disabled={!canNext}
          className="w-7 h-7 rounded-full flex items-center justify-center text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 hover:text-gray-600 dark:hover:text-gray-300 disabled:opacity-20 disabled:hover:bg-transparent transition-colors">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><polyline points="9 6 15 12 9 18"/></svg>
        </button>
      </div>

      {/* Day headers */}
      <div className="grid grid-cols-7 bg-gray-100 dark:bg-gray-800 rounded-t-lg">
        {dayHeaders.map((d, i) => (
          <div key={d} className={`text-center text-xs font-semibold py-2 ${
            i >= 5 ? "text-gray-400 dark:text-gray-500" : "text-gray-600 dark:text-gray-300"
          }`}>{d}</div>
        ))}
      </div>

      {/* Calendar grid */}
      <div className="grid grid-cols-7 rounded-b-lg border border-gray-100 dark:border-gray-800 border-t-0 divide-x divide-gray-100 dark:divide-gray-800">
        {calendarDays.map((cell, i) => {
          const isToday = cell.dateStr === today;
          const isWeekend = i % 7 >= 5;
          const isFirstRow = i < 7;
          return (
            <div key={i} className={`min-h-[72px] p-1.5 ${
              !isFirstRow ? "border-t border-gray-100 dark:border-gray-800" : ""
            } ${
              cell.day === 0
                ? ""
                : isToday
                  ? "bg-blue-50/60 dark:bg-blue-950/20"
                  : ""
            }`}>
              {cell.day > 0 && (
                <>
                  {isToday ? (
                    <span className="inline-flex w-5.5 h-5.5 rounded-full bg-blue-600 text-white text-[11px] font-bold items-center justify-center mb-1">
                      {cell.day}
                    </span>
                  ) : (
                    <span className={`block text-xs mb-1 ${isWeekend ? "text-gray-300 dark:text-gray-600" : "text-gray-400 dark:text-gray-500"}`}>
                      {cell.day}
                    </span>
                  )}
                  <div className="space-y-0.5">
                    {cell.events.map((ev, j) => (
                      <div key={j}
                        className={`text-[11px] leading-snug px-1.5 py-[3px] rounded-md truncate font-medium cursor-default ${
                          ev.status === "upcoming"
                            ? tickerColorMap[ev.ticker]
                            : "bg-gray-100 dark:bg-gray-800 text-gray-400 dark:text-gray-500 line-through"
                        }`}
                        title={`${ev.ticker} — ${ev.name}${ev.eps_actual != null ? ` | EPS: ${ev.eps_actual}` : ev.eps_estimated != null ? ` | Est: ${ev.eps_estimated}` : ""}`}>
                        {shortName(ev.name, ev.ticker)}
                      </div>
                    ))}
                  </div>
                </>
              )}
            </div>
          );
        })}
      </div>

      {/* Upcoming detail list */}
      {earnings.some((e) => e.status === "upcoming") && (
        <div className="mt-4 pt-3 border-t border-gray-100 dark:border-gray-800">
          <p className="text-[11px] font-semibold text-gray-400 uppercase tracking-wider mb-2">{zh ? "即将发布" : "Upcoming Earnings"}</p>
          <div className="space-y-1.5">
            {earnings.filter((e) => e.status === "upcoming").map((e, i) => (
              <div key={i} className="flex items-center gap-3 text-[13px]">
                <span className="text-gray-400 w-14 shrink-0">{e.date?.slice(5, 10)}</span>
                <span className={`px-1.5 py-0.5 rounded text-[11px] font-medium shrink-0 ${tickerColorMap[e.ticker]}`}>
                  {e.ticker}
                </span>
                <span className="font-medium text-gray-700 dark:text-gray-300 truncate flex-1">{e.name}</span>
                {e.eps_estimated != null && (
                  <span className="text-[11px] text-gray-400 shrink-0">Est EPS: {e.eps_estimated}</span>
                )}
                <span className="text-[11px] text-amber-500 shrink-0">{daysUntil(e.date)}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}


// ══════════════════════════════════════════
// Events Tab
// ══════════════════════════════════════════

export function EventsSection({ locale, fmpApiKey }: { locale: string; fmpApiKey: string }) {
  const zh = locale === "zh";
  const [news, setNews] = useState<PortfolioNewsItem[]>([]);
  const [earnings, setEarnings] = useState<PortfolioEarningsEvent[]>([]);
  const [ratings, setRatings] = useState<PortfolioRatingChange[]>([]);
  const [readyFor, setReadyFor] = useState<string | null>(null);
  const loading = readyFor !== fmpApiKey;
  const [tickerFilter, setTickerFilter] = useState("");
  const [subTab, setSubTab] = useState<"news" | "earnings" | "ratings">("news");

  useEffect(() => {
    let active = true;
    Promise.all([getPortfolioNews(fmpApiKey), getPortfolioEarnings(fmpApiKey), getPortfolioRatings(fmpApiKey)])
      .then(([n, e, r]) => { if (active) { setNews(n); setEarnings(e); setRatings(r); } })
      .catch(() => { if (active) { setNews([]); setEarnings([]); setRatings([]); } })
      .finally(() => { if (active) setReadyFor(fmpApiKey); });
    return () => { active = false; };
  }, [fmpApiKey]);

  const filterMatch = (ticker: string) =>
    !tickerFilter || ticker.toLowerCase().includes(tickerFilter.toLowerCase());

  const filteredNews = news.filter((n) => filterMatch(n.ticker));
  const filteredEarnings = earnings.filter((e) => filterMatch(e.ticker));
  const filteredRatings = ratings.filter((r) => filterMatch(r.ticker));

  const dirColor = (d: string) =>
    d === "upgrade" ? "text-green-600 dark:text-green-400"
    : d === "downgrade" ? "text-red-600 dark:text-red-400"
    : "text-gray-400";
  const dirIcon = (d: string) => d === "upgrade" ? "↑" : d === "downgrade" ? "↓" : "→";

  const [viewTime] = useState(() => Date.now());
  const timeAgo = (dateStr: string) => {
    const diff = viewTime - new Date(dateStr).getTime();
    const hours = Math.floor(diff / 3600000);
    if (hours < 1) return zh ? "刚刚" : "just now";
    if (hours < 24) return `${hours}h`;
    const days = Math.floor(hours / 24);
    return `${days}d`;
  };

  const subTabs = [
    { key: "news" as const, label: zh ? "新闻" : "News", count: filteredNews.length },
    { key: "earnings" as const, label: zh ? "财报日历" : "Earnings", count: filteredEarnings.length },
    { key: "ratings" as const, label: zh ? "评级变动" : "Ratings", count: filteredRatings.length },
  ];

  return (
    <div className="bg-white dark:bg-gray-900 rounded-xl border border-gray-200 dark:border-gray-800">
      {/* Header: sub-tabs + filter */}
      <div className="flex items-center justify-between px-4 pt-3 pb-0">
        <div className="flex gap-0">
          {subTabs.map((tab) => (
            <button key={tab.key}
              onClick={() => setSubTab(tab.key)}
              className={`px-3 py-2 text-sm font-medium border-b-2 transition-colors ${
                subTab === tab.key
                  ? "border-blue-600 text-blue-600 dark:text-blue-400 dark:border-blue-400"
                  : "border-transparent text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300"
              }`}>
              {tab.label}
              {!loading && <span className="ml-1 text-[10px] opacity-60">({tab.count})</span>}
            </button>
          ))}
        </div>
        <input
          type="text"
          placeholder={zh ? "按代码过滤..." : "Filter ticker..."}
          className="text-xs px-2 py-1 rounded border border-gray-200 dark:border-gray-700 bg-transparent text-gray-600 dark:text-gray-400 w-28"
          value={tickerFilter}
          onChange={(e) => setTickerFilter(e.target.value)}
        />
      </div>

      <div className="border-t border-gray-100 dark:border-gray-800" />

      {/* Content */}
      <div className="p-4">
        {loading ? (
          <div className="space-y-3 animate-pulse">
            {[1, 2, 3, 4, 5].map((i) => (
              <div key={i} className="h-4 bg-gray-200 dark:bg-gray-700 rounded" style={{ width: `${85 - i * 8}%` }} />
            ))}
          </div>
        ) : !fmpApiKey && news.length === 0 && earnings.length === 0 && ratings.length === 0 ? (
          <div className="text-center py-10">
            <div className="text-3xl mb-3 opacity-60">🔑</div>
            <p className="text-sm font-medium text-gray-700 dark:text-gray-300 mb-1">
              {zh ? "需要 FMP API Key" : "FMP API Key Required"}
            </p>
            <p className="text-xs text-gray-400 max-w-sm mx-auto">
              {zh
                ? "新闻、财报日历和评级变动数据来自 Financial Modeling Prep (FMP)。请点击右上角 ⚙️ 设置图标配置 API Key。"
                : "News, earnings calendar, and rating changes are powered by Financial Modeling Prep (FMP). Click the ⚙️ icon in the top-right corner to configure your API key."}
            </p>
          </div>
        ) : (
          <>
            {/* News */}
            {subTab === "news" && (
              filteredNews.length === 0 ? (
                <p className="text-sm text-gray-400 py-4">{zh ? "暂无新闻" : "No news available"}</p>
              ) : (
                <div className="space-y-1 max-h-[480px] overflow-y-auto">
                  {filteredNews.map((item, i) => (
                    <a key={i} href={item.url} target="_blank" rel="noopener noreferrer"
                      className="block p-2.5 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors">
                      <div className="flex items-start gap-2">
                        <span className="inline-block px-1.5 py-0.5 text-[10px] font-medium rounded bg-blue-50 dark:bg-blue-900/20 text-blue-700 dark:text-blue-400 shrink-0 mt-0.5">
                          {item.ticker}
                        </span>
                        <div className="flex-1 min-w-0">
                          <p className="text-sm text-gray-800 dark:text-gray-200 line-clamp-2 leading-snug">{item.title}</p>
                          <p className="text-[10px] text-gray-400 mt-1">{item.source} · {timeAgo(item.date)}</p>
                        </div>
                      </div>
                    </a>
                  ))}
                </div>
              )
            )}

            {/* Earnings Calendar */}
            {subTab === "earnings" && (
              filteredEarnings.length === 0 ? (
                <p className="text-sm text-gray-400 py-4">{zh ? "暂无财报日程" : "No earnings data"}</p>
              ) : (
                <EarningsCalendar earnings={filteredEarnings} zh={zh} />
              )
            )}

            {/* Rating Changes */}
            {subTab === "ratings" && (
              filteredRatings.length === 0 ? (
                <p className="text-sm text-gray-400 py-4">{zh ? "暂无评级变动" : "No rating changes"}</p>
              ) : (
                <div className="space-y-1">
                  {filteredRatings.map((r, i) => (
                    <div key={i} className="flex items-center gap-3 text-sm py-1.5 border-b border-gray-50 dark:border-gray-800 last:border-0">
                      <span className="text-xs text-gray-400 w-20 shrink-0">{r.date.slice(0, 10)}</span>
                      <span className="font-medium text-gray-700 dark:text-gray-300 w-16 shrink-0">{r.ticker}</span>
                      <span className="text-gray-500 dark:text-gray-400 w-24 shrink-0 truncate">{r.company}</span>
                      <span className={`font-medium ${dirColor(r.direction)}`}>
                        {r.previous} {dirIcon(r.direction)} {r.new}
                      </span>
                    </div>
                  ))}
                </div>
              )
            )}
          </>
        )}
      </div>

      <div className="px-4 pb-2">
        <p className="text-[10px] text-gray-400 text-right">
          {zh ? "数据来源: FMP (美股/港股) · 东方财富 (A股)" : "Data: FMP (US/HK) · Eastmoney (A-shares)"}
        </p>
      </div>
    </div>
  );
}
