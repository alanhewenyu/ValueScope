import type { Snapshot, PortfolioSummary } from "./api";

export function bookDate(now = Date.now()) {
  // Beijing 06:00 is 22:00 UTC on the prior calendar day.
  return new Date(now + 2 * 3600000).toISOString().slice(0, 10);
}

export function openingDate(year: number) {
  const d = new Date(Date.UTC(year, 0, 0));
  while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

type Close = { date: string; close: number };
type Official = { date: string; val: number };

export function usableCloses(rows: Close[]): Close[] {
  return rows.filter(p => Number.isFinite(p.close) && p.close > 0)
    .sort((a, b) => a.date.localeCompare(b.date));
}

// Inputs are priced dates. Intraday estimates belong only on the chart.
export function benchmarkWindow(official: Official[], rows: Close[]) {
  if (official.length < 2) return null;
  const first = official[0];
  if (!Number.isFinite(first.val) || first.val <= 0) return null;
  const closes = usableCloses(rows);
  const lead = closes.filter(p => p.date <= first.date);
  if (!lead.length) return null;
  const base = lead[lead.length - 1].close;
  const levels = new Map(closes.map(p => [p.date, p.close]));
  for (let i = official.length - 1; i > 0; i--) {
    const {date, val} = official[i];
    const price = levels.get(date);
    if (date <= first.date || !price || !Number.isFinite(val) || val <= 0) continue;
    const portfolioReturn = (val / first.val - 1) * 100;
    const benchmarkReturn = (price / base - 1) * 100;
    return {date, diff: portfolioReturn - benchmarkReturn, portfolioReturn, benchmarkReturn};
  }
  return null;
}

// bookDate already rolls at 06:00 Beijing. Scheduled captures skip Sun/Mon.
export function expectedClose(bookDate: string) {
  const d = new Date(bookDate + "T00:00:00Z");
  do { d.setUTCDate(d.getUTCDate() - 1); } while ([0, 6].includes(d.getUTCDay()));
  return d.toISOString().slice(0, 10);
}

type DailyRow = { daily_base_cny?: number | null; daily_pnl_cny: number | null; market_value_cny: number };
export function dailyStats(rows: DailyRow[]) {
  let sum = 0, base = 0, covered = 0;
  for (const row of rows) {
    const delta = row.daily_pnl_cny;
    if (delta == null || !Number.isFinite(delta) || !Number.isFinite(row.market_value_cny)) continue;
    covered++;
    sum += delta;
    base += row.daily_base_cny ?? (row.market_value_cny - delta);
  }
  const total = rows.length;
  return {pnl: covered ? sum : null, covered, total,
    pct: covered && covered === total && base > 0 ? 100 * sum / base : undefined};
}

export function dailyCoverage(count: number, total: number, zh: boolean) {
  if (!total || total === count) return "";
  if (!count) return zh ? "缺少行情或成交资料" : "Missing quotes or fills";
  return (zh ? "仅计 " : "Partial ") + count + "/" + total;
}

export function dailyReturnsFor(points: Official[]) {
  const returns: number[] = [];
  for (let i = 1; i < points.length; i++) {
    const prev = points[i - 1], next = points[i];
    if (prev.val > 0 && prev.date === expectedClose(next.date)) returns.push(next.val / prev.val - 1);
  }
  return returns;
}

// Pricing-day order is supplied by the history loader. Keep the original
// inception splice and omit rows without a usable return level.
export function snapshotPoints(rows: Snapshot[]) {
  return rows.flatMap(({ date, net_assets: na, capital, unit_nav }) => {
    const val = unit_nav != null && unit_nav > 0 ? unit_nav
      : na != null && capital != null && capital > 0 ? na / capital : NaN;
    return Number.isFinite(val) && val > 0 ? [{ date, val, na }] : [];
  });
}

export function dailyMoments(points: Official[]) {
  const returns = dailyReturnsFor(points);
  const n = returns.length;
  const mean = n ? returns.reduce((s, r) => s + r, 0) / n : 0;
  const variance = n > 1 ? returns.reduce((s, r) => s + (r - mean) ** 2, 0) / (n - 1) : 0;
  return { returns, mean, variance };
}

export function weeklyResult(rows: Snapshot[], summary: PortfolioSummary | undefined, day: string) {
  const unavailable = { weeklyPnl: null, weeklyPct: null };
  if (!summary || summary.stale_price_count || summary.net_assets == null || summary.capital == null)
    return unavailable;
  // The weekend belongs to the week that just ended, even after Friday's close.
  const start = new Date(day);
  const dow = start.getUTCDay();
  start.setUTCDate(start.getUTCDate() - (dow === 0 ? 9 : dow + 2));
  const friday = start.toISOString().slice(0, 10);
  const base = rows.find(s => s.date === friday);
  if (!base || base.net_assets == null || base.capital == null) return unavailable;
  const weeklyPnl = (summary.net_assets - summary.capital) - (base.net_assets - base.capital);
  return { weeklyPnl, weeklyPct: base.net_assets ? weeklyPnl / base.net_assets * 100 : null };
}

// Both charts share a calendar axis. Missing portfolio closes must not move
// a benchmark point to the next available day.
type Dated = { date: string };
export function onOrBefore(rows: Dated[], date: string) {
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (rows[mid].date <= date) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}

export function dateAxis(rows: Dated[], left: number, width: number) {
  const dates = rows.map(row => Date.parse(row.date));
  const first = dates[0];
  const span = Math.max(1, dates[dates.length - 1] - first);
  function nearest(x: number) {
    const time = first + (x - left) / width * span;
    let lo = 0, hi = dates.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (dates[mid] < time) lo = mid + 1;
      else hi = mid;
    }
    return lo > 0 && time - dates[lo - 1] <= dates[lo] - time ? lo - 1 : lo;
  }
  return { x: (date: string) => left + (Date.parse(date) - first) / span * width, nearest };
}

export function benchmarkSeries(rows: Close[], start: string, end: string) {
  const closes = usableCloses(rows);
  const base = onOrBefore(closes, start);
  const last = onOrBefore(closes, end);
  if (base < 0 || last <= base) return [];
  return [{date: start, val: closes[base].close},
    ...closes.slice(base + 1, last + 1).map(p => ({date: p.date, val: p.close}))];
}
