import test from "node:test";
import assert from "node:assert/strict";
import { needsQuoteRecovery, scheduleQuoteRecovery } from "../src/lib/portfolio-recovery.ts";

test("retry broad outages, including the small book, without polling healthy data", () => {
  assert.equal(needsQuoteRecovery({stale_price_count:35}, 41), true);
  assert.equal(needsQuoteRecovery({stale_price_count:2}, 2), true);
  assert.equal(needsQuoteRecovery({cached_fx:["USD","JPY","HKD"]}, 41), true);
  assert.equal(needsQuoteRecovery({stale_price_count:1, cached_fx:["USD"]}, 41), false);
  assert.equal(needsQuoteRecovery({}, 0), false);
});

test("retry only while visible, handle failure, stop on success or cancellation", async t => {
  t.mock.timers.enable({apis:["setTimeout"]});
  const page = new EventTarget();
  page.hidden = true;
  const network = new EventTarget();
  let calls = 0;
  const stop = scheduleQuoteRecovery(async () => {
    if (++calls === 1) throw Error("offline");
    return true;
  }, page, network);
  const tick = async () => { t.mock.timers.tick(120000); await Promise.resolve(); };
  await tick();
  assert.equal(calls, 0);
  page.hidden = false;
  page.dispatchEvent(new Event("visibilitychange"));
  network.dispatchEvent(new Event("online"));
  await tick();
  await tick();
  await tick();
  assert.equal(calls, 2);
  stop();
  const cancel = scheduleQuoteRecovery(async () => { calls++; return false; }, page, network);
  cancel();
  network.dispatchEvent(new Event("online"));
  await tick();
  assert.equal(calls, 2);
});

test("continuous outage has a hard limit", async t => {
  t.mock.timers.enable({apis:["setTimeout"]});
  let calls = 0;
  const page = Object.assign(new EventTarget(), {hidden:false});
  const net = new EventTarget();
  const stop = scheduleQuoteRecovery(async () => { calls++; return false; }, page, net);
  for (let i=0; i<8; i++) {
    t.mock.timers.tick(120000);
    await Promise.resolve();
  }
  assert.equal(calls, 3);
  stop();
});

test("being offline does not spend the budget before the network comes back", async t => {
  t.mock.timers.enable({apis:["setTimeout"]});
  const net = Object.assign(new EventTarget(), {navigator: {onLine:false}});
  const page = Object.assign(new EventTarget(), {hidden:false});
  let calls = 0;
  const stop = scheduleQuoteRecovery(async () => { calls++; return true; }, page, net);
  t.mock.timers.tick(600000);
  assert.equal(calls, 0);
  net.navigator.onLine = true;
  net.dispatchEvent(new Event("online"));
  await Promise.resolve();
  assert.equal(calls, 1);
  stop();
});
