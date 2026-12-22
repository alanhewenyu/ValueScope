import type { Snapshot } from "./api";

export function bookDate(now = Date.now()) {
  // Beijing 06:00 is 22:00 UTC on the prior calendar day.
  return new Date(now + 2 * 3600000).toISOString().slice(0, 10);
}

export function openingDate(year: number) {
  const d = new Date(Date.UTC(year, 0, 0));
  while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

export function pricedSnapshots(rows: Snapshot[]) {
  // Keep one official observation per close. A next-morning close takes
  // precedence over an onboarding sample captured the previous afternoon.
  const byDate = new Map<string, Snapshot>();
  for (const row of [...rows].sort((a, b) => a.date.localeCompare(b.date))) {
    const date = row.priced_on ?? new Date(Date.parse(row.date) - 86400000).toISOString().slice(0, 10);
    byDate.set(date, { ...row, date });
  }
  return [...byDate.values()];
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

// The job is scheduled for every weekday close, including holiday carry-forwards.
// Only report holes between observations, never before the book's inception.
export function missingCloses(points: { date: string }[]) {
  if (points.length < 2) return [];
  const seen = new Set(points.map(p => p.date));
  const gaps: string[] = [];
  let end = points[points.length - 1].date;
  for (let i = 0; i < 21 && end > points[0].date; i++) {
    end = expectedClose(end);
    if (end > points[0].date && !seen.has(end)) gaps.push(end);
  }
  return gaps.reverse();
}

export function dailyReturnsFor(points: Official[]) {
  const returns: number[] = [];
  for (let i = 1; i < points.length; i++) {
    const prev = points[i - 1], next = points[i];
    if (prev.val > 0 && prev.date === expectedClose(next.date)) returns.push(next.val / prev.val - 1);
  }
  return returns;
}
