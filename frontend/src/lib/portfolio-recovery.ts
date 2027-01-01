type QuoteHealth = { stale_price_count?: number; cached_fx?: string[] };

export function needsQuoteRecovery(summary: QuoteHealth, positions: number) {
  return (positions > 0 && (summary.stale_price_count ?? 0) * 2 >= positions)
    || (summary.cached_fx?.length ?? 0) >= 2;
}

// A degraded holdings response is still HTTP 200. Retry a few times after
// wake-up, pausing on hidden tabs and never overlapping requests.
export function scheduleQuoteRecovery(
  refresh: (signal: AbortSignal) => Promise<boolean>,
  page: EventTarget & { hidden: boolean } = document,
  network: EventTarget & { navigator?: Pick<Navigator, "onLine"> } = window,
) {
  const delays = [10000, 30000, 90000];
  const controller = new AbortController();
  let attempt = 0;
  let busy = false;
  let timer: ReturnType<typeof setTimeout>;

  function stop() {
    controller.abort();
    clearTimeout(timer);
    page.removeEventListener("visibilitychange", retry);
    network.removeEventListener("online", retry);
  }
  async function retry() {
    if (controller.signal.aborted || busy || page.hidden || network.navigator?.onLine === false) return;
    clearTimeout(timer);
    busy = true;
    attempt++;
    let done = false;
    try {
      done = await refresh(controller.signal);
    } catch {
      // A transport failure must not blank the last displayed holdings.
    } finally {
      busy = false;
    }
    if (controller.signal.aborted || done || attempt >= delays.length) stop();
    else timer = setTimeout(retry, delays[attempt]);
  }

  timer = setTimeout(retry, delays[0]);
  page.addEventListener("visibilitychange", retry);
  network.addEventListener("online", retry);
  return stop;
}
