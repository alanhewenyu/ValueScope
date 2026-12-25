import { cache } from "react";
import type { CompanyProfile, FinancialData } from "@/lib/api";

const BACKEND_URL =
  process.env.BACKEND_URL || "https://valuescope-production.up.railway.app";
const PAGE_BUDGET_MS = 2500;

async function prefetch<T>(path: string, revalidate: number, timeout: number): Promise<T | null> {
  try {
    const res = await fetch(`${BACKEND_URL}${path}`, {
      next: { revalidate },
      signal: AbortSignal.timeout(timeout),
    });
    if (!res.ok) return null;
    return (await res.json()) as T;
  } catch {
    return null;
  }
}

// One public request per server render for metadata, SEO and the page.
// Keep the page's 5-minute freshness and the streamed SEO's 8-second budget.
export const fetchPublicProfile = cache((ticker: string) =>
  prefetch<CompanyProfile>(`/api/stock/profile/${encodeURIComponent(ticker)}`, 300, 8000)
);

async function pageProfile(ticker: string) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      fetchPublicProfile(ticker),
      new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), PAGE_BUDGET_MS); }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

export async function prefetchStockData(ticker: string): Promise<{
  profile: CompanyProfile | null;
  financials: FinancialData | null;
}> {
  // US/JP statements require the user's key in the browser. Match backend
  // normalization for bare mainland/HK codes and the Shanghai alias.
  const publicReports = /(?:\.(?:SS|SH|SZ|HK)$|^\d{6}$|^0\d{3,4}$)/i.test(ticker.trim());
  const [profile, financials] = await Promise.all([
    pageProfile(ticker),
    publicReports
      ? prefetch<FinancialData>(`/api/stock/financials/${encodeURIComponent(ticker)}`, 600, PAGE_BUDGET_MS)
      : null,
  ]);
  return { profile, financials };
}
