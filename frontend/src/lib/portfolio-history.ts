import type { Snapshot } from "./api";

// Automatic snapshots are dated the Beijing morning after the pricing day.
export function snapshotCloseDate(date: string) {
  const day = new Date(date + "T12:00:00Z");
  day.setUTCDate(day.getUTCDate() - 1);
  return day.toISOString().slice(0, 10);
}

export function pricedSnapshots(rows: Snapshot[]) {
  // Keep one official observation per close. A next-morning close takes
  // precedence over an onboarding sample captured the previous afternoon.
  const byDate = new Map<string, Snapshot>();
  for (const row of [...rows].sort((a, b) => a.date.localeCompare(b.date))) {
    const date = row.priced_on ?? snapshotCloseDate(row.date);
    byDate.set(date, { ...row, date });
  }
  return [...byDate.values()];
}

type Source = Pick<typeof import("./api"),
  "getSnapshots" | "getNavHistory" | "getAllFlows" | "getFxImpact" | "getBenchmarks">;

// A failed read is retryable. Unmounting one tab must not cancel another
// tab's copy of the same request.
function share<T>(read: () => Promise<T>, ttl = Infinity) {
  let pending: Promise<T> | undefined;
  let expires = 0;
  return () => {
    if (!pending || Date.now() >= expires) {
      const next = read();
      expires = Date.now() + ttl;
      pending = next;
      next.catch(() => { if (next === pending) pending = undefined; });
    }
    return pending;
  };
}

// Instantiated for a single successful holdings response. A refresh, edit,
// new book or sign-out discards the entire instance. No module-wide data.
export function createPortfolioHistory(source: Source) {
  const recent = share(async () => {
    const rows = await source.getSnapshots(370);
    return { snapshots: pricedSnapshots(rows), capped: rows.length >= 370 };
  });
  const snapshots = share(async () => {
    const batch = await recent();
    return batch.capped ? pricedSnapshots(await source.getSnapshots(3660)) : batch.snapshots;
  });
  const nav = share(async () => [...await source.getNavHistory()].sort((a,b) => a.date.localeCompare(b.date)));
  const charts = new Map<string, () => ReturnType<Source["getBenchmarks"]>>();
  return {
    recent: async () => (await recent()).snapshots,
    full: share(async () => {
      const [rows, navHistory] = await Promise.all([snapshots(), nav()]);
      return { snapshots: rows, navHistory };
    }),
    flows: share(() => source.getAllFlows(500)),
    impact: share(() => source.getFxImpact(), 600_000),
    benchmarks(start: string, asOf: string) {
      const key = `${start}/${asOf}`;
      let load = charts.get(key);
      if (!load) {
        load = share(() => source.getBenchmarks(start, asOf), 600_000);
        charts.set(key, load);
      }
      return load();
    },
  };
}

export type PortfolioHistory = ReturnType<typeof createPortfolioHistory>;
