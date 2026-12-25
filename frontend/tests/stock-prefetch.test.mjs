import assert from "node:assert/strict";
import test from "node:test";
import { prefetchStockData } from "../src/app/stock/[ticker]/prefetch.ts";

test("no keyless financial statement requests for US or Japan", async t => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async url => {
    calls.push(new URL(url).pathname);
    return Response.json({ symbol: "example" });
  });
  for (const ticker of ["AAPL", "7203.T", "BRK-B"]) {
    const result = await prefetchStockData(ticker);
    assert.equal(result.financials, null);
    assert.equal(result.profile.symbol, "example");
    assert.deepEqual(calls.splice(0), [`/api/stock/profile/${ticker}`]);
  }
});

test("public statements and profile failures remain independent", async t => {
  t.mock.method(globalThis, "fetch", async url =>
    url.includes("/profile/") ? new Response(null, { status: 404 }) : Response.json({ ok: true }));
  for (const ticker of ["0700.HK", "600519.ss", "000001.SZ", "600519.SH", "600519", "0700"]) {
    assert.deepEqual(await prefetchStockData(ticker), { profile: null, financials: { ok: true } });
  }
});

test("interactive timeout leaves the shared profile available for SEO", { timeout: 5000 }, async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let release, signal;
  t.mock.method(globalThis, "fetch", async (url, init) => {
    if (url.includes("/financials/")) throw new Error("offline");
    signal = init.signal;
    return new Promise(resolve => { release = resolve; });
  });
  const page = prefetchStockData("0700.HK");
  t.mock.timers.tick(2500);
  assert.deepEqual(await page, { profile: null, financials: null });
  assert.equal(signal.aborted, false);
  release(Response.json({ symbol: "0700.HK" }));
});
