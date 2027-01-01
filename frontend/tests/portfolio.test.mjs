import test from "node:test";
import { createPortfolioHistory, pricedSnapshots } from "../src/lib/portfolio-history.ts";
import assert from "node:assert/strict";
import { heroWindow, benchmarkWindow, dailyStats, bookDate, openingDate, expectedClose, snapshotPoints, dailyMoments }
  from "../src/lib/portfolio-comparison.ts";

test("Beijing 06:00 rolls the year independently of browser time zone", () => {
  assert.equal(bookDate(Date.parse("2026-12-31T21:59:59Z")), "2026-12-31");
  assert.equal(bookDate(Date.parse("2026-12-31T22:00:00Z")), "2027-01-01");
  assert.equal(openingDate(2027), "2026-12-31");
  assert.equal(openingDate(2029), "2028-12-29");
  assert.equal(expectedClose("2027-01-01"), "2026-12-31");
  assert.equal(expectedClose("2027-01-04"), "2026-12-31");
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

test("Historical gaps are excluded from daily returns", async () => {
  const { dailyReturnsFor } = await import("../src/lib/portfolio-comparison.ts");
  // Keep real Jan 1 entries (for example a unitized deposit) if present.
  const holiday = [{date:"2026-12-31",val:1},{date:"2027-01-01",val:1},{date:"2027-01-04",val:1.2}];
  assert.deepEqual(dailyReturnsFor(holiday),[0,1.2-1]);
  assert.deepEqual(dailyReturnsFor([holiday[0],holiday[2]]),[1.2-1]);
  const points = [{date:"2026-12-18",val:1}, {date:"2026-12-22",val:1.3}, {date:"2026-12-23",val:1.4}];
  assert.deepEqual(dailyReturnsFor(points), [1.4/1.3-1]);
  assert.deepEqual(dailyReturnsFor([{date:"2026-12-18",val:1},{date:"2026-12-21",val:1.1}]), [1.1-1]);
});

test("History requests share work per refresh, including tab changes and retries", async () => {
  const requests = [];
  const snapshots = [{date:"2027-01-01", unit_nav:1.2}];
  let fail = true;
  const source = {
    getSnapshots: async limit => { requests.push(limit); return snapshots; },
    getNavHistory: async () => { requests.push("nav"); return []; },
    getAllFlows: async () => { if (fail) throw Error("offline"); return []; },
  };
  const a = createPortfolioHistory(source);
  const [recent, full] = await Promise.all([a.recent(), a.full(), a.full()]);
  assert.deepEqual(requests, [370, "nav"]);
  assert.equal(recent[0].date, "2026-12-31");
  assert.deepEqual(recent, full.snapshots);
  await assert.rejects(a.flows(), /offline/);
  fail = false;
  assert.deepEqual(await a.flows(), []);
  const b = createPortfolioHistory(source);
  await b.recent();
  assert.deepEqual(requests, [370, "nav", 370]);
});

test("Full history expands a capped batch before deduplicating pricing dates", async () => {
  const limits = [];
  const history = createPortfolioHistory({
    getSnapshots: async limit => {
      limits.push(limit);
      return Array.from({length: Math.min(371,limit)}, (_, i) => ({
        date: new Date(Date.UTC(2026,0,1+i)).toISOString().slice(0,10), unit_nav:1,
      }));
    },
    getNavHistory: async () => [],
  });
  await history.recent();
  assert.equal((await history.full()).snapshots.length, 371);
  assert.deepEqual(limits, [370,3660]);
});

test("Risk and performance use the same returns and skip non-consecutive days", async () => {
  const points = snapshotPoints([
    {date:"2026-12-17", net_assets:200, capital:100},
    {date:"2026-12-18", net_assets:240, unit_nav:2.2, capital:110},
    {date:"2026-12-22", net_assets:150, unit_nav:1.1, capital:120},
    {date:"2026-12-23", net_assets:130, unit_nav:0.99, capital:120},
  ]);
  const stats = dailyMoments(points);
  assert.equal(stats.returns.length, 2);
  assert.ok(Math.abs(stats.variance - 0.02) < 1e-10);
  assert.equal(points[1].val, 2.2);
});

test("Weekly result keeps Friday's trading week and removes new capital", async () => {
  const { weeklyResult } = await import("../src/lib/portfolio-comparison.ts");
  const rows = [{date:"2026-12-18", net_assets:100, capital:90},
    {date:"2026-12-25", net_assets:140, capital:125}];
  const summary = {net_assets:140, capital:125};
  for (const day of ["2026-12-25","2026-12-26","2026-12-27"])
    assert.deepEqual(weeklyResult(rows, summary, day), {weeklyPnl:5, weeklyPct:5});
  assert.equal(weeklyResult(rows, summary, "2026-12-28").weeklyPnl, 0);
  assert.equal(weeklyResult([], summary, "2026-12-28").weeklyPnl, null);
  assert.equal(weeklyResult(rows, {...summary, stale_price_count:1}, "2026-12-28").weeklyPnl, null);
});

test("Chart positions and hover dates stay aligned over gaps and holidays", async () => {
  const { dateAxis, onOrBefore, benchmarkSeries } = await import("../src/lib/portfolio-comparison.ts");
  const points = [{date:"2026-12-18"}, {date:"2026-12-22"}, {date:"2026-12-23"}];
  const axis = dateAxis(points, 10, 100);
  assert.equal(axis.x("2026-12-21"), 70);
  assert.equal(axis.nearest(69), 1);
  assert.equal(axis.nearest(-10), 0);
  assert.equal(axis.nearest(120), 2);
  assert.equal(onOrBefore(points, "2026-12-21"), 0);
  assert.equal(onOrBefore(points, "2026-12-17"), -1);
  const rows = [{date:"2026-12-24",close:160},{date:"2026-12-17",close:100},{date:"2026-12-22",close:110}];
  assert.deepEqual(benchmarkSeries(rows, "2026-12-18", "2026-12-23"),
    [{date:"2026-12-18",val:100},{date:"2026-12-22",val:110}]);
  assert.deepEqual(benchmarkSeries(rows.slice(2), "2026-12-18", "2026-12-23"), []);
  assert.deepEqual(benchmarkSeries(rows, "2026-12-18", "2026-12-21"), []);
});

test("NDX close after a missing Monday advances the comparison to Tuesday", () => {
  const official = [{date:"2026-03-06",val:1}, {date:"2026-12-18",val:1.05}, {date:"2026-12-22",val:1.08}];
  const index = [{date:"2026-03-06",close:100}, {date:"2026-12-18",close:108}, {date:"2026-12-21",close:112}];
  assert.equal(benchmarkWindow(official, index).date, "2026-12-18");
  const result = benchmarkWindow(official, [...index, {date:"2026-12-22",close:110}]);
  assert.equal(result.date, "2026-12-22");
  assert.ok(Math.abs(result.diff + 2) < 1e-9);
});

test("Benchmark freshness is scoped to the settled close, sharing only identical dates", async () => {
  const requests = [];
  const history = createPortfolioHistory({
    getBenchmarks: async (start, asOf) => { requests.push([start, asOf]); return {series:{}, delays:{}}; },
  });
  const start = "2026-03-06";
  await Promise.all([history.benchmarks(start, "2026-12-25"), history.benchmarks(start, "2026-12-25")]);
  await history.benchmarks(start, "2026-12-28");
  assert.deepEqual(requests, [[start,"2026-12-25"], [start,"2026-12-28"]]);
});

test("Christmas never forward-fills the NAV or the index to create a shared close", () => {
  const official = [{date:"2026-03-06",val:1}, {date:"2026-12-24",val:1.05}, {date:"2026-12-25",val:1.17}];
  const ndx = [{date:"2026-03-06",close:100}, {date:"2026-12-24",close:110}];
  const result = benchmarkWindow(official, ndx);
  assert.equal(result.date, "2026-12-24");
  assert.ok(Math.abs(result.diff + 5) < 1e-9);
});

test("new year never pulls old chart points into the annual window", () => {
  const history = [{date:"2026-12-29",val:1},{date:"2026-12-30",val:1.1}];
  const opening = {date:"2026-12-31",val:1.2};
  const first = {date:"2027-01-04",val:1.3};
  const day = "2027-01-01";
  const gap = heroWindow(history, 2027, day, 1.3, true);
  assert.deepEqual(gap.official,[]);
  assert.equal(gap.livePoint,null);
  assert.equal(gap.estimate,1.3);
  const closed = heroWindow([...history,opening],2027,day,null,false);
  assert.deepEqual(closed.official,[opening]);
  assert.equal(closed.estimate,null);
  const live = heroWindow([...history,opening],2027,day,1.3,false);
  assert.deepEqual(live.official,[opening]);
  assert.equal(live.livePoint,1.3);
  const regular = heroWindow([...history,opening,first],2027,"2027-01-05",null,false);
  assert.deepEqual(regular.official,[opening,first]);
  assert.equal(heroWindow([],2027,day,null,true).official.length,0);
});

test("annual chart bounds both series and keeps live estimates out of a closed year", async () => {
  const { annualChartWindow } = await import("../src/lib/portfolio-comparison.ts");
  const points = ["2026-03-05","2026-03-06","2026-12-31","2027-01-01"].map(date => ({date}));
  const annual = {year:2026,start:"2026-03-06",end:"2026-12-31",status:"closed"};
  const prior = annualChartWindow(annual, points, points, true);
  assert.deepEqual(prior.snapshots,points.slice(1,3));
  assert.deepEqual(prior.navHistory,prior.snapshots);
  assert.equal(prior.liveLast,false);
  const current = annualChartWindow({start:annual.end,end:"2027-01-01",status:"live"}, points,points,true);
  assert.deepEqual(current.snapshots, points.slice(2));
  assert.equal(current.liveLast,true);
  assert.deepEqual(annualChartWindow({...annual,start:null},points,points,true).snapshots, []);
  assert.deepEqual(annualChartWindow(annual,points.slice(2),points,true).snapshots, []);
});

test("flat opening day starts at zero without falling back to last year's TWR", () => {
  const points = [{date:"2026-12-30",val:1},{date:"2026-12-31",val:2}];
  const current = heroWindow(points,2027,"2027-01-01",2,false);
  assert.equal(current.livePoint,2);
  assert.equal(current.official.length,1);
});

test("amount view excludes pre-year gains and net deposits without rewriting capital", async () => {
  const { annualAmounts } = await import("../src/lib/portfolio-comparison.ts");
  const nav = [{date:"2026-12-30",net_asset_value:140,capital_invested:100},
    {date:"2026-12-31",net_asset_value:150,capital_invested:100},
    {date:"2027-01-04",net_asset_value:170,capital_invested:120},
    {date:"2027-01-05",net_asset_value:165,capital_invested:110}];
  const rows = annualAmounts(nav, "2026-12-31");
  assert.deepEqual(rows.map(r => r.pnl), [0,0,5]);
  assert.deepEqual(rows.map(r => r.capital_invested), [150,170,160]);
  assert.equal(nav[1].capital_invested,100);
  assert.deepEqual(annualAmounts(nav,"2026-12-29"),[]);
});

test("hero includes only the opening close and current year for both series", async () => {
  const { heroPlot } = await import("../src/lib/portfolio-comparison.ts");
  const dates = Array.from({length:70},(_,i) => new Date(Date.UTC(2026,11,31-i)).toISOString().slice(0,10)).reverse();
  const rows = dates.map((date,i) => ({date, val: i===69?2:1}));
  rows.push({date:"2027-01-04",val:2.1});
  const view = heroWindow(rows,2027,"2027-01-05",2.2);
  assert.equal(view.official.length,2);
  assert.equal(view.official[0].date, "2026-12-31");
  const closes = [{date:dates[0],close:80},{date:dates[50],close:90},
    {date:"2026-12-30",close:100},{date:"2027-01-04",close:108}];
  const plot = heroPlot(view, "2027-01-05", closes);
  assert.equal(plot.series.length,3);
  assert.equal(plot.series[0].date,"2026-12-31");
  assert.equal(plot.bench[0].date,"2026-12-31");
  assert.equal(plot.pv.at(-3),100);
  assert.ok(Math.abs(plot.pv.at(-1)-110)<1e-8);
  assert.equal(plot.bv.at(-1),108);
  assert.ok(Math.abs(benchmarkWindow(view.official,closes).diff+3)<1e-8);
  assert.equal(plot.bv[0],100);
});

test("hero never invents missing history or extends a mature YTD chart", () => {
  const start = {date:"2026-12-31",val:2};
  const first = heroWindow([start],2027,"2027-01-01",2);
  assert.deepEqual(first.official,[start]);
  const days = Array.from({length:65},(_,i)=>({date:new Date(Date.UTC(2027,0,i+1)).toISOString().slice(0,10),val:2}));
  const mature = heroWindow([{date:"2026-12-29",val:1},start,...days],2027,"2027-04-12",2.1);
  assert.equal(mature.official.length,66);
});
