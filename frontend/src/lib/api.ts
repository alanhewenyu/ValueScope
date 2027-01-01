/**
 * ValueScope API client — communicates with FastAPI backend.
 */

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "";
const TOKEN_KEY = "valuescope_token";

/** API error carrying the backend's structured error code (e.g. "fmp_key_required"). */
export class ApiError extends Error {
  code: string;
  status: number;
  constructor(message: string, code = "", status = 0) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
  }
}

function getAuthHeader(): Record<string, string> {
  if (typeof window === "undefined") return {};
  const token = localStorage.getItem(TOKEN_KEY);
  return token ? { Authorization: `Bearer ${token}` } : {};
}

// ── Client-side response cache (in-memory, 5-min TTL) ──
const _responseCache = new Map<string, { data: unknown; ts: number }>();
const _CACHE_TTL = 5 * 60 * 1000; // 5 minutes

function getCached<T>(key: string): T | undefined {
  const entry = _responseCache.get(key);
  if (!entry) return undefined;
  if (Date.now() - entry.ts > _CACHE_TTL) { _responseCache.delete(key); return undefined; }
  return entry.data as T;
}

function setCache(key: string, data: unknown) {
  // Cap at 100 entries
  if (_responseCache.size > 100) {
    const oldest = _responseCache.keys().next().value;
    if (oldest) _responseCache.delete(oldest);
  }
  _responseCache.set(key, { data, ts: Date.now() });
}

/** Seed the client response cache with server-rendered data so the
 *  initial-load fetches (profile/financials) resolve instantly. */
export function seedCache(key: string, data: unknown) {
  setCache(key, data);
}

// Per-tab binding. Capture once per request, including retries and downloads.
let bookKey: string | undefined;
function scopedPath(path: string) {
  if (!bookKey || !path.startsWith("/api/portfolio/")) return path;
  return path + (path.includes("?") ? "&" : "?") + "book=" + encodeURIComponent(bookKey);
}

async function fetchAPI<T>(path: string, options?: RequestInit & { timeoutMs?: number; retries?: number; cacheKey?: string }): Promise<T> {
  const scope = bookKey;
  path = scopedPath(path);
  // Return cached response for GET requests if available
  const cacheKey = options?.cacheKey;
  if (cacheKey) {
    const cached = getCached<T>(cacheKey);
    if (cached !== undefined) return cached;
  }
  const timeoutMs = options?.timeoutMs ?? 30000;
  const writingPortfolio = path.startsWith("/api/portfolio/") && (options?.method ?? "GET") !== "GET";
  const retries = writingPortfolio ? 0 : options?.retries ?? 1;
  const externalSignal = options?.signal;

  for (let attempt = 0; attempt <= retries; attempt++) {
    if (path.startsWith("/api/portfolio/") && scope !== bookKey) throw new DOMException("Portfolio changed", "AbortError");
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    // If caller provided a signal (e.g. from useEffect cleanup), link it
    if (externalSignal) {
      if (externalSignal.aborted) { clearTimeout(timer); throw new DOMException("Aborted", "AbortError"); }
      externalSignal.addEventListener("abort", () => controller.abort(), { once: true });
    }
    try {
      const isFormData = options?.body instanceof FormData;
      const res = await fetch(`${API_BASE}${path}`, {
        ...options,
        signal: controller.signal,
        headers: {
          // Content-Type only when there's a JSON body (FormData sets its own
          // with boundary). Setting it on GET made every request non-simple,
          // forcing a CORS preflight — a full extra round-trip per call.
          ...(options?.body && !isFormData ? { "Content-Type": "application/json" } : {}),
          ...getAuthHeader(),
          ...options?.headers,
        },
      });
      clearTimeout(timer);
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        // A FastAPI validation error may contain the entire input, including API keys.
        if (Array.isArray(err.detail)) {
          const fields = err.detail.map((item: { loc?: string[] }) => item?.loc?.[1])
            .filter((name: unknown) => typeof name === "string" && /^[a-z_0-9]+$/i.test(name));
          throw new ApiError(fields.join(", ") || "Invalid request", "validation", res.status);
        }
        // Structured errors: detail = { error_code, message }
        if (err.detail && typeof err.detail === "object") {
          throw new ApiError(
            err.detail.message || `API error: ${res.status}`,
            err.detail.error_code || "",
            res.status,
          );
        }
        throw new ApiError(err.detail || `API error: ${res.status}`, "", res.status);
      }
      const data = await res.json();
      if (path.startsWith("/api/portfolio/") && scope !== bookKey) {
        throw new DOMException("Portfolio changed", "AbortError");
      }
      if (cacheKey) setCache(cacheKey, data);
      return data;
    } catch (e) {
      clearTimeout(timer);
      // If aborted by external signal (component unmount), don't retry — just throw
      if (externalSignal?.aborted) throw e;
      if (attempt < retries && (e instanceof DOMException || (e instanceof TypeError && String(e).includes("fetch")))) {
        // Timeout or network error — retry after brief delay
        await new Promise(r => setTimeout(r, 1000));
        continue;
      }
      throw e;
    }
  }
  throw new Error("Request failed after retries");
}

// ── Types ──

export interface SearchResult {
  symbol: string;
  name: string;
  exchange: string;
}

export interface CompanyProfile {
  symbol: string;
  company_name: string;
  name_zh?: string;
  industry: string;
  sector: string;
  country: string;
  currency: string;
  price: number;
  market_cap: number;
  beta: number;
  description: string;
  exchange: string;
  image: string;
}

export interface FinancialData {
  ticker: string;
  company_name: string;
  profile: Record<string, unknown>;
  share_info: Record<string, unknown>;
  summary: {
    columns: string[];
    index: string[];
    data: number[][];
  };
  formatted_summary: {
    columns: string[];
    index: string[];
    data: string[][];
  };
  ttm_note: string;
  ttm_latest_quarter: string;
  ttm_end_date: string;
  average_tax_rate: number;
  fy_end_month: number;
  freshness?: FreshnessInfo;
}

export interface FreshnessInfo {
  as_of?: string;
  compared?: boolean;
  retained?: boolean;
  annual_cashflow?: boolean;
  missing_fixed_capex?: boolean;
  is_stale: boolean;
  expected_period?: string | null;
  data_source: string;
}

export interface DCFResult {
  freshness?: FreshnessInfo | null;
  ticker: string;
  company_name: string;
  dcf_price: number;
  dcf_price_converted: number;
  market_price: number;
  currency: string;
  reported_currency: string;
  forex_rate: number | null;
  diff_pct: number;
  valuation_params: Record<string, unknown>;
  wacc: {
    value: number;
    details: Record<string, unknown>;
  };
  results: {
    operating_value: number;
    equity_value: number;
    price_per_share: number;
    enterprise_value: number;
  };
  bridge: {
    pv_cashflows: number;
    pv_terminal_value: number;
    cash: number;
    total_investments: number;
    total_debt: number;
    minority_interest: number;
    outstanding_shares: number;
  };
  sensitivity: {
    growth_margin: {
      table: number[][];
      growth_rates: number[];
      margins: number[];
    };
    wacc: {
      results: Record<string, number>;
      base: number;
    };
  };
  ttm: {
    is_ttm: boolean;
    label: string;
    quarter: string;
  };
  forecast_table: ForecastRow[] | null;
  reverse_dcf?: {
    implied_growth_rate: number | null;
    growth_converged: boolean;
    your_growth: number;
    implied_ebit_margin: number | null;
    margin_converged: boolean;
    your_margin: number;
  } | null;
  buffett?: {
    available: boolean;
    reason?: string;
    owner_earnings?: number;
    net_income?: number;
    ni_label?: string;
    avg_wc?: number;
    discount_rate?: number;
    growth_phase1?: number;
    terminal_growth?: number;
    intrinsic_per_share?: number;
    margin_of_safety_price?: number;
    reported_currency?: string;
    avg_roe?: number;
    payout?: number;
  } | null;
}

export interface BuffettResult {
  available: boolean;
  reason?: string;
  owner_earnings?: number;
  net_income?: number;
  ni_label?: string;
  avg_wc?: number;
  da?: number;
  maintenance_capex?: number;
  discount_rate?: number;
  growth_phase1?: number;
  terminal_growth?: number;
  sustainable_growth?: number;
  avg_roe?: number;
  payout?: number;
  payout_year_offset?: number;
  intrinsic_per_share?: number;
  margin_of_safety_price?: number;
  reported_currency?: string;
  pv_cash_flows?: number;
  pv_terminal?: number;
  equity_value?: number;
  // From standalone endpoint
  forex_rate?: number | null;
  stock_currency?: string;
  market_price?: number | null;
}

export interface AIAnalysisResult {
  parameters: Record<string, { value: number; reasoning: string }>;
  reasoning: string;
  engine: string;
}

export interface GapAnalysisResult {
  analysis_text: string;
  adjusted_price: number | null;
  dcf_price: number;
  market_price: number;
  gap_pct: number;
  currency: string;
  engine: string;
}

export interface ForecastRow {
  Year: number;
  "Revenue Growth Rate": number | null;
  Revenue: number | null;
  "EBIT Margin": number | null;
  EBIT: number | null;
  "Tax to EBIT": number | null;
  "EBIT(1-t)": number | null;
  Reinvestments: number | null;
  FCFF: number | null;
  WACC: number | null;
  "Discount Factor": number | null;
  "PV (FCFF)": number | null;
}

export interface HistoryMetric {
  values: Record<string, number>;
  avg: number;
  min: number;
  max: number;
  latest: number;
}

export interface DCFDefaults {
  freshness?: FreshnessInfo | null;
  suggested: {
    revenue_growth_1: number;
    revenue_growth_2: number;
    ebit_margin: number;
    convergence: number;
    revenue_invested_capital_ratio_1: number;
    revenue_invested_capital_ratio_2: number;
    revenue_invested_capital_ratio_3: number;
  };
  history: {
    revenue_growth: HistoryMetric | null;
    ebit_margin: HistoryMetric | null;
    incremental_margin: HistoryMetric | null;
    revenue_ic: HistoryMetric | null;
    tax_rate: HistoryMetric | null;
  };
  average_tax_rate: number | null;
  base_year: number;
  base_year_label: string;
  forecast_year_1: number;
  fy_end_month: number;
  ttm_label: string;
  ttm_end_date: string;
}

export interface ValuationRatios {
  ticker: string;
  company_name: string;
  sector: string;
  industry: string;
  currency: string;
  price: number;
  market_cap: number;
  trailing_pe: number | null;
  forward_pe: number | null;
  price_to_book: number | null;
  price_to_sales: number | null;
  ev_to_ebitda: number | null;
  ev_to_revenue: number | null;
  enterprise_value: number;
  trailing_eps: number | null;
  forward_eps: number | null;
  book_value: number | null;
  profit_margins: number | null;
  return_on_equity: number | null;
  dividend_yield: number | null;
}

export interface HistoricalValuations {
  ticker: string;
  years: number;
  data_source?: string;
  pe_history: { date: string; value: number }[];
  pb_history: { date: string; value: number }[];
  pe_percentile: number | null;
  pb_percentile: number | null;
  pe_stats: {
    min: number;
    max: number;
    mean: number;
    median: number;
    current: number;
  } | null;
  pb_stats: {
    min: number;
    max: number;
    mean: number;
    median: number;
    current: number;
  } | null;
}

export interface RelativeValuationData {
  current: ValuationRatios;
  historical: HistoricalValuations;
}

export interface DimensionScore {
  score: number;
  weight: number;
  label: string;
}

export interface ScoresData {
  dimensions: {
    value: DimensionScore;
    quality: DimensionScore;
    growth: DimensionScore;
    momentum: DimensionScore;
  };
  total_score: number;
  has_benchmarks?: boolean;
}

// ── Transcript Analysis Types ──

export interface TranscriptQuarterResult {
  year: number;
  quarter: number;
  date: string;
  sentiment_score: number;
  tone: "bullish" | "neutral" | "cautious" | "bearish";
  key_themes: string[];
  guidance_direction: string;
  management_confidence: number;
  summary: string;
}

export interface TranscriptAnalysisResult {
  ticker: string;
  quarters_analyzed: number;
  results: TranscriptQuarterResult[];
  trend: {
    sentiment_direction: string;
    recurring_themes: string[];
    avg_confidence: number;
  };
  engine: string;
}

export interface EstimateQuarter {
  date: string;
  period: string;
  estimated_eps: number;
  actual_eps: number | null;
  eps_surprise_pct: number | null;
  estimated_revenue: number;
  number_of_analysts: number;
}

export interface EstimatesData {
  available: boolean;
  reason?: string;
  ticker?: string;
  estimates?: EstimateQuarter[];
  forward_estimates?: EstimateQuarter[];
  beat_count?: number;
  total_count?: number;
}

// ── API functions ──

export async function searchStocks(
  query: string,
  apikey = ""
): Promise<SearchResult[]> {
  const params = new URLSearchParams({ q: query });
  if (apikey) params.set("apikey", apikey);
  return fetchAPI<SearchResult[]>(`/api/stock/search?${params}`);
}

export async function getProfile(
  ticker: string,
  apikey = ""
): Promise<CompanyProfile> {
  const params = apikey ? `?apikey=${apikey}` : "";
  return fetchAPI<CompanyProfile>(`/api/stock/profile/${ticker}${params}`, { cacheKey: `profile:${ticker}` });
}

export async function getFinancials(
  ticker: string,
  apikey = ""
): Promise<FinancialData> {
  const params = apikey ? `?apikey=${apikey}` : "";
  return fetchAPI<FinancialData>(`/api/stock/financials/${ticker}${params}`, { cacheKey: `financials:${ticker}` });
}

// An intentional hover or search and the destination share public GETs.
// A private request never joins the public cache or another credential's work.
const pendingValuation = new Map<string, Promise<unknown>>();
function valuationInput<T>(path: string, apikey: string): Promise<T> {
  const options = { timeoutMs: 90000, retries: 0 };
  if (apikey) return fetchAPI<T>(path + "?apikey=" + encodeURIComponent(apikey), options);
  const pending = pendingValuation.get(path);
  if (pending) return pending as Promise<T>;
  const request = fetchAPI<T>(path, { ...options, cacheKey: path })
    .finally(() => pendingValuation.delete(path));
  pendingValuation.set(path, request);
  return request;
}

export function preloadValuation(symbol: string) {
  const code = symbol.toUpperCase();
  if (!/^(?:[0-9]{4,5}[.]HK|[0-9]{6}[.](SS|SZ))$/.test(code)) return;
  void Promise.allSettled([getDCFDefaults(code), getWACC(code)]);
}

export async function getWACC(
  ticker: string,
  apikey = ""
): Promise<{ wacc: number; risk_free_rate: number; details: Record<string, unknown> }> {
  return valuationInput(`/api/valuation/wacc/${encodeURIComponent(ticker)}`, apikey);
}

export async function runDCF(params: {
  ticker: string;
  apikey?: string;
  revenue_growth_1: number;
  revenue_growth_2: number;
  ebit_margin: number;
  convergence: number;
  revenue_invested_capital_ratio_1: number;
  revenue_invested_capital_ratio_2: number;
  revenue_invested_capital_ratio_3: number;
  tax_rate?: number;
  wacc?: number;
  ronic_match_wacc?: boolean;
}): Promise<DCFResult> {
  return fetchAPI<DCFResult>("/api/valuation/dcf", {
    method: "POST",
    timeoutMs: 90000, retries: 0,
    body: JSON.stringify(params),
  });
}

export async function getDCFDefaults(
  ticker: string,
  apikey = ""
): Promise<DCFDefaults> {
  return valuationInput<DCFDefaults>(`/api/valuation/dcf-defaults/${encodeURIComponent(ticker)}`, apikey);
}

export async function getBuffettValuation(
  ticker: string,
  apikey = ""
): Promise<BuffettResult> {
  const params = apikey ? `?apikey=${apikey}` : "";
  return fetchAPI<BuffettResult>(`/api/valuation/buffett/${ticker}${params}`);
}

export async function getRelativeValuation(
  ticker: string,
  apikey = "",
  years = 5
): Promise<RelativeValuationData> {
  const params = new URLSearchParams();
  if (apikey) params.set("apikey", apikey);
  params.set("years", String(years));
  return fetchAPI<RelativeValuationData>(
    `/api/analysis/valuation/${ticker}?${params}`,
    { cacheKey: `relval:${ticker}:${years}` },
  );
}

export async function getScores(
  ticker: string,
  apikey = ""
): Promise<ScoresData> {
  const params = apikey ? `?apikey=${apikey}` : "";
  return fetchAPI<ScoresData>(`/api/analysis/scores/${ticker}${params}`, { cacheKey: `scores:${ticker}` });
}

export async function getEstimates(
  ticker: string,
  apikey = ""
): Promise<EstimatesData> {
  const params = apikey ? `?apikey=${apikey}` : "";
  return fetchAPI<EstimatesData>(`/api/stock/estimates/${ticker}${params}`, { cacheKey: `estimates:${ticker}` });
}

export async function runTranscriptAnalysis(
  ticker: string,
  apikey: string,
  deepseekKey: string,
  quarters: number = 4,
  onProgress?: (msg: string) => void,
): Promise<TranscriptAnalysisResult> {
  const res = await fetch(`${API_BASE}/api/stock/transcript-analysis`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ticker, apikey, quarters, deepseek_key: deepseekKey }),
  });

  if (!res.ok) {
    const text = await res.text();
    let detail = text;
    try { detail = JSON.parse(text).detail || text; } catch { /* ignore */ }
    throw new Error(detail);
  }

  // Check if response is JSON (cached result) or SSE stream
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return res.json();
  }

  // SSE streaming
  const reader = res.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  let buffer = "";
  let result: TranscriptAnalysisResult | null = null;
  let errorMsg = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    let eventType = "";
    for (const line of lines) {
      if (line.startsWith("event: ")) {
        eventType = line.slice(7).trim();
      } else if (line.startsWith("data: ")) {
        try {
          const data = JSON.parse(line.slice(6));
          if (eventType === "progress" && onProgress) onProgress(data.message || "");
          else if (eventType === "result") result = data as TranscriptAnalysisResult;
          else if (eventType === "error") errorMsg = data.message || "Transcript analysis failed";
        } catch { /* ignore */ }
        eventType = "";
      }
    }
  }

  if (errorMsg) throw new Error(errorMsg);
  if (!result) throw new Error("Transcript analysis returned no result");
  return result;
}

export async function getIndexMembership(
  ticker: string,
  apikey = ""
): Promise<{ ticker: string; indexes: string[] }> {
  const params = apikey ? `?apikey=${apikey}` : "";
  return fetchAPI(`/api/stock/indexes/${ticker}${params}`);
}

/**
 * Run AI analysis with SSE streaming for progress updates.
 */

export interface AIQuota {
  limit: number;
  used: number;
  remaining: number;
}

export async function getAIQuota(): Promise<AIQuota> {
  return fetchAPI<AIQuota>("/api/valuation/ai-quota");
}

/**
 * @param onProgress - called with progress message string
 * @returns final AI analysis result
 */
export async function runAIAnalysis(
  ticker: string,
  apikey = "",
  serperKey = "",
  deepseekKey = "",
  onProgress?: (message: string) => void
): Promise<AIAnalysisResult> {
  const res = await fetch(`${API_BASE}/api/valuation/ai-analyze-stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ticker, apikey, serper_key: serperKey, deepseek_key: deepseekKey }),
  });

  if (!res.ok) {
    const text = await res.text();
    let detail = text;
    try { detail = JSON.parse(text).detail || text; } catch { /* ignore */ }
    throw new Error(detail);
  }

  const reader = res.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  let buffer = "";
  let result: AIAnalysisResult | null = null;
  let errorMsg = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    // Parse SSE events from buffer
    const lines = buffer.split("\n");
    buffer = lines.pop() || ""; // keep incomplete line

    let eventType = "";
    for (const line of lines) {
      if (line.startsWith("event: ")) {
        eventType = line.slice(7).trim();
      } else if (line.startsWith("data: ")) {
        const dataStr = line.slice(6);
        try {
          const data = JSON.parse(dataStr);
          if (eventType === "progress" && onProgress) {
            onProgress(data.message || "");
          } else if (eventType === "result") {
            result = data as AIAnalysisResult;
          } else if (eventType === "error") {
            errorMsg = data.message || "AI analysis failed";
          }
        } catch { /* ignore parse errors */ }
        eventType = "";
      }
    }
  }

  if (errorMsg) throw new Error(errorMsg);
  if (!result) throw new Error("AI analysis returned no result");
  return result;
}

export async function runGapAnalysis(
  params: {
    ticker: string;
    apikey?: string;
    serper_key?: string;
    deepseek_key?: string;
    dcf_price: number;
    market_price: number;
    valuation_params: Record<string, unknown>;
    bridge: Record<string, number>;
    forex_rate?: number | null;
    reported_currency?: string;
  },
  onProgress?: (message: string) => void
): Promise<GapAnalysisResult> {
  const res = await fetch(`${API_BASE}/api/valuation/gap-analyze`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });

  if (!res.ok) {
    const text = await res.text();
    let detail = text;
    try { detail = JSON.parse(text).detail || text; } catch { /* ignore */ }
    throw new Error(detail);
  }

  const reader = res.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  let buffer = "";
  let result: GapAnalysisResult | null = null;
  let errorMsg = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    let eventType = "";
    for (const line of lines) {
      if (line.startsWith("event: ")) {
        eventType = line.slice(7).trim();
      } else if (line.startsWith("data: ")) {
        try {
          const data = JSON.parse(line.slice(6));
          if (eventType === "progress" && onProgress) onProgress(data.message || "");
          else if (eventType === "result") result = data as GapAnalysisResult;
          else if (eventType === "error") errorMsg = data.message || "Gap analysis failed";
        } catch { /* ignore */ }
        eventType = "";
      }
    }
  }

  if (errorMsg) throw new Error(errorMsg);
  if (!result) throw new Error("Gap analysis returned no result");
  return result;
}

export async function saveValuationToServer(params: {
  ticker: string;
  company_name: string;
  mode: string;
  ai_engine?: string;
  valuation_params: Record<string, unknown>;
  dcf_results: Record<string, unknown>;
  company_profile: Record<string, unknown>;
  gap_analysis?: Record<string, unknown> | null;
  ai_result?: Record<string, unknown> | null;
  sensitivity?: Record<string, unknown> | null;
  financial_summary?: Record<string, unknown> | null;
  forex_rate?: number | null;
}): Promise<{ saved: boolean; id?: number; reason?: string }> {
  return fetchAPI("/api/valuation/save", {
    method: "POST",
    body: JSON.stringify(params),
  });
}

// ── Portfolio API ──

export interface PortfolioStatus {
  available: boolean;
  db_path: string | null;
}

export interface PortfolioHolding {
  ticker: string;
  name: string;
  market: string;
  broker: string;
  quantity: number;
  cost_price: number;
  currency: string;
  status: string;
  price: number | null;
  price_stale: boolean;
  price_date?: string | null;  // provider valuation date (fund NAV date)
  price_source?: string | null;
  price_session?: string | null;  // US quote's session: regular/extended/night
  price_delay_min?: number;   // quote lag in minutes; 0/absent = real time
  market_value: number;
  market_value_cny: number;
  cost_total: number;
  pnl: number;
  pnl_pct: number;
  pnl_cny: number;
  realized_cny?: number;      // lifetime realized P&L for this ticker+broker
  dividends_cny?: number;     // net dividends from the ledger (Flex-fed)
  total_return_cny?: number;  // pnl_cny + realized + dividends
  total_return_pct?: number | null; // total_return_cny / current cost basis
  daily_base_cny?: number | null;
  daily_pnl: number | null;
  daily_pnl_pct: number | null;
  daily_pnl_cny: number | null;
  ytd_pnl: number | null;
  ytd_pnl_pct: number | null;
  ytd_pnl_cny: number | null;
  sector: string;
  industry: string;
  dcf_price: number | null;
  mos_pct: number | null;
  weight: number;
}

export interface ValuationStatus {
  valued_at?: string;
  price_dates?: string[];
  undated_price_count?: number;
  cached_fx?: string[];
  cost_fallback_count?: number;
  stale_price_count?: number;
}

export interface AnnualRecord {
  opening_only?: boolean;
  year: number;
  status: "closed" | "live" | "missing_open" | "missing_close" | "unavailable";
  start: string | null;
  end: string;
  dietz_start: string | null;
  opening_nav: number | null;
  closing_nav: number | null;
  net_assets: number | null;
  twr: number | null;
  net_pnl: number | null;
  dietz: number | null;
}

export interface PortfolioSummary extends ValuationStatus {
  annual_records?: AnnualRecord[];
  report_year?: number;
  year_open_date?: string | null;
  unit_nav_priced_on?: string | null;
  year_gap?: boolean;
  has_records?: boolean;
  ytd_missing?: number;
  ytd_net_pnl?: number | null;
  unit_nav?: number | null;      // TWR unit NAV (fund-style), null before T0
  unit_nav_date?: string | null;
  unit_nav_est?: number | null;  // live intraday estimate (display only)
  ytd_mwr?: number | null;       // money-weighted return % (Modified Dietz) since ytd_mwr_start
  ytd_mwr_start?: string | null;
  ytd_mwr_capture?: string | null;
  equity_cny: number;
  cash_cny: number;
  leverage_cny: number;
  total_assets: number;
  net_assets: number;
  capital: number;
  total_pnl_cny: number;
  total_pnl_capital: number;
  total_cost_cny: number;
  total_pnl_pct: number;
  daily_pnl_cny: number | null;
  daily_covered?: number;
  daily_missing?: number;
  ytd_pnl_cny: number | null;
}

export interface CashBalance {
  account: string;
  currency: string;
  balance: number;
}

export interface PortfolioData {
  holdings: PortfolioHolding[];
  risk?: RiskData;
  daily_closed?: Pick<PortfolioHolding, "ticker" | "broker" | "market" | "market_value_cny" | "daily_pnl_cny" | "daily_base_cny">[];
  fx: Record<string, number>;
  cash: CashBalance[];
  summary: PortfolioSummary;
  ytd_realized_by_ticker?: Record<string, number>;
  ytd_realized_by_market?: Record<string, number>;
}

export interface NavHistoryPoint {
  date: string;
  net_asset_value: number;
  capital_invested: number;
  pnl: number;
  equity_nav: number;
  benchmark_value: number | null;
}

export interface ClosedTrade {
  id: number;
  ticker: string | null;
  name: string;
  market: string;
  broker: string;
  currency: string;
  quantity: number | null;
  cost_price: number | null;
  close_price: number | null;
  realized_pnl: number;
  realized_pnl_cny: number | null;
  close_date: string | null;
  notes: string | null;
  cost_total: number | null;
}

export interface Snapshot {
  priced_on?: string;
  date: string;
  total_assets: number | null;
  net_assets: number | null;
  equity_mv_cny: number | null;
  cash_cny: number | null;
  leverage_cny: number | null;
  total_pnl_cny: number | null;
  market_data: string | null;
  capital: number | null;
  market_pnl: string | null;
  realized_pnl_cny: number | null;
  units?: number | null;
  unit_nav?: number | null; // TWR unit NAV (1.0 at inception), null before T0
}

export interface MarginBalance {
  id: number;
  broker: string;
  category: string;
  currency: string;
  amount: number;
}

export interface PositionInput {
  previous_broker?: string;
  ticker: string;
  name: string;
  market: string;
  broker: string;
  quantity: number;
  cost_price: number;
  currency: string;
}

export interface CashInput {
  account: string;
  currency: string;
  balance: number;
}

export interface ClosedTradeInput {
  ticker: string;
  name: string;
  market: string;
  broker: string;
  quantity: number;
  buy_price: number;
  sell_price: number;
  realized_pnl: number;
  realized_pnl_cny: number;
  currency: string;
}

export async function getPortfolioStatus(signal?: AbortSignal): Promise<PortfolioStatus> {
  return fetchAPI<PortfolioStatus>("/api/portfolio/status", { signal });
}

export interface PortfolioInfo { name: string; active: boolean; key?: string; }
export async function listPortfolios(signal?: AbortSignal): Promise<PortfolioInfo[]> {
  const books = await fetchAPI<PortfolioInfo[]>("/api/portfolio/portfolios", { signal });
  // A stale response must never retarget subsequent writes to a different book.
  const active = books.find(b => b.active);
  if (bookKey && active?.key !== bookKey) throw new Error("账本与请求不一致，请重新打开组合页");
  if (books.length > 1 && !active?.key) throw new Error("账本未绑定，请核对本机后端版本和账本配置");
  if (!signal?.aborted) bookKey = active?.key;
  return books;
}
export async function switchPortfolio(name: string, expectedKey: string): Promise<void> {
  const next = await fetchAPI<{key: string}>(`/api/portfolio/portfolios/switch?name=${encodeURIComponent(name)}`, { method: "POST" });
  if (!next.key || next.key !== expectedKey) throw new Error("账本未绑定，请刷新");
  bookKey = next.key;
}

export async function getPortfolioHoldings(signal?: AbortSignal): Promise<PortfolioData> {
  return fetchAPI<PortfolioData>("/api/portfolio/holdings", { timeoutMs: 90000, retries: 1, signal });
}

export async function getPortfolioFxRates(): Promise<Record<string, number>> {
  return fetchAPI<Record<string, number>>("/api/portfolio/fx-rates");
}

export async function getNavHistory(): Promise<NavHistoryPoint[]> {
  return fetchAPI<NavHistoryPoint[]>("/api/portfolio/nav-history");
}

export async function getClosedTrades(signal?: AbortSignal): Promise<ClosedTrade[]> {
  return fetchAPI<ClosedTrade[]>("/api/portfolio/closed-trades", { signal });
}

export async function getSnapshots(limit = 90, signal?: AbortSignal): Promise<Snapshot[]> {
  const read = (n: number) => fetchAPI<Snapshot[]>("/api/portfolio/snapshots?limit=" + n, {signal});
  try {
    return await read(limit);
  } catch (err) {
    // Older local backends accept at most 365 snapshots. Never retry unrelated 422s.
    if (limit > 365 && !signal?.aborted && err instanceof ApiError && err.status === 422 &&
        err.code === "validation" && err.message === "limit") return read(365);
    throw err;
  }
}

export async function getMarginBalances(): Promise<MarginBalance[]> {
  return fetchAPI<MarginBalance[]>("/api/portfolio/margin");
}

export interface MarginInput {
  broker: string;
  category: string;
  currency: string;
  amount: number;
}

export async function updateMargin(data: MarginInput): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/margin", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export interface BenchmarkPoint { date: string; close: number; }

export interface BenchmarkResponse {
  series: Record<string, BenchmarkPoint[]>;
  delays: Record<string, { sessions: number; last: string; expected: string }>;
}

export async function getBenchmarks(start: string, asOf: string, signal?: AbortSignal): Promise<BenchmarkResponse> {
  const query = new URLSearchParams({ start, as_of: asOf });
  const data = await fetchAPI<BenchmarkResponse | BenchmarkResponse["series"]>(
    `/api/portfolio/benchmarks?${query}`, { signal });
  // Older workers return only price series until the backend restarts.
  return "series" in data ? data as BenchmarkResponse : { series: data, delays: {} };
}

export interface FxImpact {
  total_pct: number;   // YTD TWR in CNY
  fx_pp: number;       // FX contribution, percentage points
  local_pct: number;   // currency-hedged residual return
  start: string;
  end: string;
}

export async function getFxImpact(): Promise<Partial<FxImpact>> {
  return fetchAPI<Partial<FxImpact>>("/api/portfolio/fx-impact");
}

export interface RiskBroker {
  broker: string;
  mv: number;        // positions market value, CNY
  pos_cash: number;  // positive cash, CNY
  financing: number; // in-broker margin loans (abs), CNY
  coverage: number | null;      // (mv+pos_cash)/financing, 维持担保比例
  drop_to_150: number | null;   // equity move to hit 150% coverage (≤0)
  drop_to_130: number | null;
}

export interface RiskGridCell {
  equity_shock: number;
  fx_shock: number;
  nav: number;
  nav_pct: number | null;      // vs base NAV
  debt_to_nav: number | null;
  worst_coverage: number | null;
  coverages?: Record<string, number>; // per financing account
}

export interface RiskData extends ValuationStatus {
  nav: number;
  total_assets: number;
  debt: number;
  off_exchange: number;
  debt_to_nav: number | null;
  gross_to_nav: number | null;
  worst_coverage: number | null;
  brokers: RiskBroker[];
  currency_exposure: { ccy: string; net_cny: number; pct_nav: number | null }[];
  grid: RiskGridCell[];
}

export async function getRisk(): Promise<Partial<RiskData>> {
  return fetchAPI<Partial<RiskData>>("/api/portfolio/risk");
}

export type ReconItem = {
  kind: string; ticker: string;
  confirmed_cost?: number;
  confirmed_add?: { before: number; after: number; average: number; cost: number;
    broker: string; currency: string; account: string; report_date: string };
};

export interface IbkrReconDiff {
  buy_check?: {gap: number; covered: number; count: number; broker: string; currency: string; cost: number; new_cost?: number; block?: string};
  currency?: string;
  can_confirm_cost?: boolean;
  kind: "qty" | "cost" | "missing_tracker" | "missing_ibkr" | "cash";
  ticker: string;
  tracker: number | null;
  ibkr: number | null;
  note: string;
}

export interface IbkrRecon {
  revision: string;
  report_date: string;
  account: string;
  checked_positions: number;
  trade_count: number;
  diffs: IbkrReconDiff[];
  // Separate from trade/cash actions. Never include in bulk Apply.
  cost_notes?: IbkrReconDiff[];
  ignored?: number; // whitelisted known diffs currently hidden
  statement_status?: "current" | "earlier" | "fallback" | "invalid_date" | "prior_year";
  stale?: boolean;
  fetched_at?: string | null;
  unavailable?: boolean;
  reason?: string;
  previous_reason?: string;
  retry_at?: number; // Unix seconds, from the original failure
}

export async function getIbkrRecon(): Promise<Partial<IbkrRecon>> {
  return fetchAPI<Partial<IbkrRecon>>("/api/portfolio/ibkr-recon", { timeoutMs: 90000, retries: 0 });
}

export interface IbkrReconApplyResult {
  applied: { kind: string; ticker: string; value: number }[];
  skipped: { kind: string; ticker: string; reason: string }[];
  report_date?: string;
}

// Quantities come from the statement. An unmatched add requires a confirmed average.
export async function applyIbkrRecon(
  items: ReconItem[], revision: string,
): Promise<IbkrReconApplyResult> {
  return fetchAPI<IbkrReconApplyResult>("/api/portfolio/ibkr-recon/apply", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items, revision }),
  });
}

// Whitelist a known intentional diff (e.g. transfer-in cost conventions);
// pinned to both sides' values — reappears if either side moves.
export async function ignoreIbkrRecon(
  items: { kind: string; ticker: string }[], revision: string,
): Promise<{ ignored: { kind: string; ticker: string }[]; skipped: IbkrReconApplyResult["skipped"] }> {
  return fetchAPI("/api/portfolio/ibkr-recon/ignore", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items, revision }),
  });
}

export async function clearIbkrReconIgnores(): Promise<{ cleared: number }> {
  return fetchAPI("/api/portfolio/ibkr-recon/ignore", { method: "DELETE" });
}

export interface DividendLedger {
  rows: { ticker: string | null; type: string; currency: string; amount: number; date: string; description: string; account: string }[];
  // net = dividends + payments-in-lieu − withholding tax
  by_ticker: Record<string, { net_native: number; currency: string; net_cny: number }>;
}

export async function getDividends(): Promise<Partial<DividendLedger>> {
  return fetchAPI<Partial<DividendLedger>>("/api/portfolio/dividends");
}

export async function upsertPosition(data: PositionInput): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/positions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export async function deletePosition(ticker: string, broker: string): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>(`/api/portfolio/positions/${encodeURIComponent(ticker)}/${encodeURIComponent(broker)}`, {
    method: "DELETE",
  });
}

export async function updateCash(data: CashInput): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/cash", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export async function deleteCash(account: string, currency: string): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>(`/api/portfolio/cash/${encodeURIComponent(account)}/${encodeURIComponent(currency)}`, {
    method: "DELETE",
  });
}

export async function bookTrade(data: PositionInput & {
  side: "buy" | "sell"; price: number; fee: number; expected_qty: number;
  expected_cost: number; fx: number; credit_cash?: boolean; diluted?: boolean;
  cash_currency: string;
}) {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/trade", {
    method: "POST", body: JSON.stringify(data), retries: 0,
  });
}

export async function addClosedTrade(data: ClosedTradeInput): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/closed-trades", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

// ── Account Settings (Capital Mode) ──

export interface AccountSetting {
  broker: string;
  capital_mode: string;  // 'cost' | 'deposit'
  deposit_cny: number;
  deposit_fx: number;
  notes: string | null;
  cost_method?: string;  // 'diluted' | 'average'
  hk_connect?: number;   // 1 = 港股通 (HK sale proceeds settle in CNY)
  updated_at: string;
}

export interface AccountSettingInput {
  broker: string;
  capital_mode: string;
  deposit_cny?: number;
  deposit_fx?: number;
  notes?: string;
  cost_method?: string;  // 'diluted' (re-avg on sell) | 'average' (IBKR)
  hk_connect?: boolean;  // 港股通 account
}

export async function getAccountSettings(): Promise<AccountSetting[]> {
  return fetchAPI<AccountSetting[]>("/api/portfolio/account-settings");
}

export async function upsertAccountSetting(data: AccountSettingInput): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/account-settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export async function deleteAccountSetting(broker: string): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>(`/api/portfolio/account-settings/${encodeURIComponent(broker)}`, {
    method: "DELETE",
  });
}

// ── Deposit History API ──

export interface DepositRecord {
  id: number;
  broker: string;
  amount_cny: number; // signed: deposit > 0, withdrawal < 0
  fx_rate: number;
  deposit_date: string | null;
  notes: string | null;
  created_at: string;
  currency?: string;
  amount?: number | null; // original-currency amount (signed)
}

/** All cash-flow records across brokers, newest first (Flows tab). */
/** Day-0 snapshot: run immediately after onboarding so the NAV curve starts today. */
export async function triggerSnapshot(): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/snapshot", { method: "POST", timeoutMs: 120000 });
}

export async function getAllFlows(limit = 200): Promise<DepositRecord[]> {
  return fetchAPI<DepositRecord[]>(`/api/portfolio/flows?limit=${limit}`);
}

export interface DepositRecordInput {
  broker: string;
  amount_cny: number; // signed: deposit > 0, withdrawal < 0
  fx_rate?: number;
  deposit_date?: string;
  notes?: string;
  currency?: string;
  amount?: number; // original-currency amount (signed)
  update_cash?: boolean; // also move the matching cash balance
}

export async function getDepositHistory(broker: string): Promise<DepositRecord[]> {
  return fetchAPI<DepositRecord[]>(`/api/portfolio/deposit-history/${encodeURIComponent(broker)}`);
}

export async function addDepositRecord(data: DepositRecordInput): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>("/api/portfolio/deposit-history", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

// Throws ApiError("flow_already_unitized") when a snapshot has already
// folded the flow into units — retry with force only after telling the user
// the published unit NAV will jump.
export async function deleteDepositRecord(id: number, force = false): Promise<{ ok: boolean; cash_reverted?: boolean }> {
  return fetchAPI<{ ok: boolean; cash_reverted?: boolean }>(
    `/api/portfolio/deposit-history/${id}${force ? "?force=true" : ""}`, { method: "DELETE" });
}

// ── Valuation History API ──

export interface HistoryStatus {
  available: boolean;
  count: number;
}

export interface HistoryFilters {
  modes: string[];
  engines: string[];
}

export interface ValuationRecord {
  id: number;
  ticker: string;
  company_name: string;
  valuation_date: string;
  mode: string;
  ai_engine: string | null;
  source: string | null;
  currency: string;
  reported_currency: string | null;
  price_per_share: number | null;
  gap_dcf_price: number | null;
  market_price: number | null;
  gap_market_price: number | null;
  gap_pct: number | null;
  gap_adjusted_price: number | null;
  gap_adjusted_price_reporting: number | null;
  forex_rate: number | null;
  revenue_growth_1: number | null;
  revenue_growth_2: number | null;
  ebit_margin: number | null;
  wacc: number | null;
  base_year: number | null;
  ttm_label: string | null;
}

export interface ValuationDetail extends ValuationRecord {
  beta: number | null;
  market_cap: number | null;
  outstanding_shares: number | null;
  pv_cf_10yr: number | null;
  pv_terminal: number | null;
  enterprise_value: number | null;
  equity_value: number | null;
  cash: number | null;
  total_debt: number | null;
  minority_interest: number | null;
  total_investments: number | null;
  convergence: number | null;
  rev_ic_ratio_1: number | null;
  rev_ic_ratio_2: number | null;
  rev_ic_ratio_3: number | null;
  tax_rate: number | null;
  terminal_wacc: number | null;
  ronic: number | null;
  risk_free_rate: number | null;
  gap_analysis_text: string | null;
  summary_json: Record<string, unknown> | null;
  dcf_table_json: Record<string, unknown> | null;
  sensitivity_json: Record<string, unknown> | null;
  wacc_sensitivity_json: Record<string, unknown> | null;
  ai_parameters_json: Record<string, unknown> | null;
  ai_raw_text: string | null;
}

export interface CompareResult {
  ticker: string;
  price_per_share: number | null;
  gap_dcf_price: number | null;
  market_price: number | null;
  gap_market_price: number | null;
  gap_pct: number | null;
  currency: string;
  valuation_date: string;
  current_price: number | null;
  current_currency: string | null;
  current_gap_pct: number | null;
}

export async function getHistoryStatus(): Promise<HistoryStatus> {
  return fetchAPI<HistoryStatus>("/api/history/status");
}

export async function getHistoryFilters(): Promise<HistoryFilters> {
  return fetchAPI<HistoryFilters>("/api/history/filters");
}

export async function searchValuations(params: {
  q?: string;
  modes?: string;
  engines?: string;
  date_start?: string;
  date_end?: string;
  limit?: number;
  offset?: number;
}): Promise<{ results: ValuationRecord[]; count: number }> {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.modes) qs.set("modes", params.modes);
  if (params.engines) qs.set("engines", params.engines);
  if (params.date_start) qs.set("date_start", params.date_start);
  if (params.date_end) qs.set("date_end", params.date_end);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  return fetchAPI(`/api/history/search?${qs}`);
}

export async function getValuationDetail(id: number): Promise<ValuationDetail> {
  return fetchAPI<ValuationDetail>(`/api/history/${id}`);
}

export async function deleteValuation(id: number): Promise<{ ok: boolean }> {
  return fetchAPI(`/api/history/${id}`, { method: "DELETE" });
}

export async function compareValuation(id: number): Promise<CompareResult> {
  return fetchAPI<CompareResult>(`/api/history/${id}/compare`);
}

// ── Portfolio Import / Export ──

export interface ImportResult {
  ok: boolean;
  type: string;
  imported: number;
  imported_positions?: number;
  imported_cash?: number;
  accounts_created: string[];
  errors: string[];
  warnings?: string[];
}

export function getImportTemplateUrl(type: "positions" | "cash" | "portfolio"): string {
  return `${API_BASE}/api/portfolio/import-template/${type}`;
}

export async function importCSV(file: File): Promise<ImportResult> {
  const formData = new FormData();
  formData.append("file", file);
  return fetchAPI<ImportResult>("/api/portfolio/import", {
    method: "POST",
    body: formData,
  });
}

export async function exportPortfolio(): Promise<Record<string, unknown[]>> {
  return fetchAPI<Record<string, unknown[]>>("/api/portfolio/export");
}

export function getPortfolioExcelUrl(): string {
  return API_BASE + scopedPath("/api/portfolio/export-excel");
}

/** Download portfolio as Excel file (handles auth headers). */
export async function downloadPortfolioExcel(): Promise<void> {
  const res = await fetch(getPortfolioExcelUrl(), {
    headers: { ...getAuthHeader() },
  });
  if (!res.ok) throw new Error(`Export failed: ${res.status}`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.headers.get("Content-Disposition")?.match(/filename="(.+)"/)?.[1] || "Portfolio.xlsx";
  a.click();
  URL.revokeObjectURL(url);
}

/** Download DCF valuation as Excel file. */
export async function downloadDCFExcel(params: {
  ticker: string;
  apikey?: string;
  revenue_growth_1: number;
  revenue_growth_2: number;
  ebit_margin: number;
  convergence: number;
  revenue_invested_capital_ratio_1: number;
  revenue_invested_capital_ratio_2: number;
  revenue_invested_capital_ratio_3: number;
  tax_rate?: number | null;
  wacc?: number | null;
  ronic_match_wacc?: boolean;
}): Promise<void> {
  const res = await fetch(`${API_BASE}/api/valuation/export-excel`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...getAuthHeader() },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error(`Export failed: ${res.status}`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.headers.get("Content-Disposition")?.match(/filename="(.+)"/)?.[1] || "DCF.xlsx";
  a.click();
  URL.revokeObjectURL(url);
}

export async function mergeAccounts(source: string, target: string): Promise<{ ok: boolean; merged: Record<string, number>; message: string }> {
  return fetchAPI("/api/portfolio/merge-accounts", {
    method: "POST",
    body: JSON.stringify({ source, target }),
  });
}

// ── Portfolio Event Feeds ──

export interface PortfolioNewsItem {
  title: string;
  url: string;
  source: string;
  date: string;
  ticker: string;
  image: string;
}

export interface PortfolioEarningsEvent {
  ticker: string;
  name: string;
  date: string;
  eps_estimated: number | null;
  eps_actual: number | null;
  revenue_estimated: number | null;
  revenue_actual: number | null;
  status: "upcoming" | "reported";
}

export interface PortfolioRatingChange {
  ticker: string;
  name: string;
  date: string;
  company: string;
  previous: string;
  new: string;
  direction: "upgrade" | "downgrade" | "maintain";
}

export async function getPortfolioNews(apikey = ""): Promise<PortfolioNewsItem[]> {
  return fetchAPI<PortfolioNewsItem[]>("/api/portfolio/news", {
    headers: apikey ? { "X-FMP-Key": apikey } : {},
  });
}

export async function getPortfolioEarnings(apikey = ""): Promise<PortfolioEarningsEvent[]> {
  return fetchAPI<PortfolioEarningsEvent[]>("/api/portfolio/earnings-calendar", {
    headers: apikey ? { "X-FMP-Key": apikey } : {},
  });
}

export async function getPortfolioRatings(apikey = ""): Promise<PortfolioRatingChange[]> {
  return fetchAPI<PortfolioRatingChange[]>("/api/portfolio/rating-changes", {
    headers: apikey ? { "X-FMP-Key": apikey } : {},
  });
}

// ── Admin API ──

export interface AdminStats {
  total_users: number;
  total_valuations: number;
  today_signups: number;
  db_size_mb: { valuations: number; portfolio: number };
  disk: { total_gb: number | null; free_gb: number | null; used_pct: number | null };
}

export interface AdminUser {
  id: string;
  email: string;
  created_at: string;
  valuation_count: number;
  portfolio_count: number;
}

export interface AdminSystem {
  python_version: string;
  api_keys: Record<string, boolean>;
  data_dir: string;
  disk: { total_gb: number | null; free_gb: number | null };
}

export async function getAdminStats(): Promise<AdminStats> {
  return fetchAPI<AdminStats>("/api/admin/stats");
}

export async function getAdminUsers(): Promise<{ users: AdminUser[] }> {
  return fetchAPI<{ users: AdminUser[] }>("/api/admin/users");
}

export async function deleteAdminUser(userId: string): Promise<{ ok: boolean }> {
  return fetchAPI<{ ok: boolean }>(`/api/admin/users/${encodeURIComponent(userId)}`, { method: "DELETE" });
}

export async function getAdminSystem(): Promise<AdminSystem> {
  return fetchAPI<AdminSystem>("/api/admin/system");
}
