import test from "node:test";
import assert from "node:assert/strict";
import { benchmarkWindow, dailyStats, bookDate, openingDate, pricedSnapshots, expectedClose }
  from "../src/lib/portfolio-comparison.ts";

test("Beijing 06:00 rolls the year independently of browser time zone", () => {
  assert.equal(bookDate(Date.parse("2026-12-31T21:59:59Z")), "2026-12-31");
  assert.equal(bookDate(Date.parse("2026-12-31T22:00:00Z")), "2027-01-01");
  assert.equal(openingDate(2027), "2026-12-31");
  assert.equal(openingDate(2029), "2028-12-29");
  assert.equal(expectedClose("2027-01-01"), "2026-12-31");
  assert.equal(expectedClose("2026-12-22"), "2026-12-21");
});

test("December close overrides same-day onboarding, preserving the capture key", () => {
  const input = [{date:"2027-01-01", unit_nav:2}, {date:"2026-12-31", priced_on:"2026-12-31", unit_nav:1}];
  assert.deepEqual(pricedSnapshots(input), [{date:"2026-12-31", unit_nav:2}]);
  assert.equal(input[0].date, "2027-01-01");
});

test("NDX uses CNY levels on a common official interval even with a gap", () => {
  const portfolio = [{date:"2026-12-31", val:1}, {date:"2027-01-04", val:1.1}, {date:"2027-01-06",val:1.3}];
  const ndx = [{date:"2026-12-30",close:100},{date:"2027-01-04",close:104},
    {date:"2027-01-05",close:111},{date:"2027-01-06",close:NaN}];
  const result = benchmarkWindow(portfolio, ndx);
  assert.equal(result.date, "2027-01-04");
  assert.ok(Math.abs(result.diff-6) < 1e-9);
  assert.equal(benchmarkWindow(portfolio, ndx.slice(1)), null);
  assert.equal(benchmarkWindow(portfolio, ndx.slice(0,1)), null);
});

test("Daily includes flat positions and withholds partial percentages", () => {
  const rows = [{market_value_cny:200, daily_base_cny:190, daily_pnl_cny:10},
    {market_value_cny:0, daily_base_cny:110, daily_pnl_cny:20}];
  assert.deepEqual(dailyStats(rows), {pnl:30, pct:10, covered:2, total:2});
  assert.equal(dailyStats([...rows, {market_value_cny:10,daily_pnl_cny:null}]).pct, undefined);
});

test("A missed Monday is reported and the jump is not a one-day return", async () => {
  const { missingCloses, dailyReturnsFor } = await import("../src/lib/portfolio-comparison.ts");
  const points = [{date:"2026-12-18",val:1}, {date:"2026-12-22",val:1.3}, {date:"2026-12-23",val:1.4}];
  assert.deepEqual(missingCloses(points), ["2026-12-21"]);
  assert.deepEqual(dailyReturnsFor(points), [1.4/1.3-1]);
  assert.deepEqual(missingCloses([{date:"2026-12-18"},{date:"2026-12-21"}]), []);
});
