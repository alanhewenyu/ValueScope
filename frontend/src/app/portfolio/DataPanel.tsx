"use client";

import { useState, useEffect, useMemo } from "react";
import { bookDate } from "@/lib/portfolio-comparison";
import { formatNumber } from "@/lib/format";
import {
  upsertPosition,
  updateCash,
  deleteCash,
  updateMargin,
  getMarginBalances,
  getAccountSettings,
  upsertAccountSetting,
  deleteAccountSetting,
  bookTrade,
  getDepositHistory,
  addDepositRecord,
  deleteDepositRecord,
  getAllFlows,
  ApiError,
  type PortfolioData,
  type PortfolioHolding,
  type AccountSetting,
  type MarginBalance,
  type DepositRecord,
  mergeAccounts,
} from "@/lib/api";
import { pnlColor, pnlSign, fmtNum, mktLabel } from "./PortfolioUI";

/** Shared fields for dated cash-flow entry (deposit/withdrawal). The date is
 *  mandatory because the TWR unit engine prices flows at that day's NAV. */
function FlowFields({ zh, inputCls, flowDirection, setFlowDirection, flowCurrency, setFlowCurrency,
  flowUpdateCash, setFlowUpdateCash, depositDate, setDepositDate, depositNotes, setDepositNotes,
  amountCny, fxRate }: {
  zh: boolean; inputCls: string;
  flowDirection: "in" | "out"; setFlowDirection: (d: "in" | "out") => void;
  flowCurrency: string; setFlowCurrency: (c: string) => void;
  flowUpdateCash: boolean; setFlowUpdateCash: (b: boolean) => void;
  depositDate: string; setDepositDate: (d: string) => void;
  depositNotes: string; setDepositNotes: (n: string) => void;
  amountCny?: string; fxRate?: string;
}) {
  // Original-currency preview: what the cash balance will actually move by
  const _amt = parseFloat(amountCny || "") || 0;
  const _fx = flowCurrency === "CNY" ? 1 : parseFloat(fxRate || "") || 0;
  const _orig = _fx > 0 ? _amt / _fx : 0;
  return (
    <>
      <div className="flex rounded overflow-hidden border border-gray-300 dark:border-gray-700">
        <button type="button" onClick={() => setFlowDirection("in")}
          className={`flex-1 text-[10px] py-1 font-medium transition-colors ${flowDirection === "in" ? "bg-green-600 text-white" : "bg-white dark:bg-gray-900 text-gray-500 hover:bg-gray-100"}`}>
          {zh ? "入金" : "Deposit"}
        </button>
        <button type="button" onClick={() => setFlowDirection("out")}
          className={`flex-1 text-[10px] py-1 font-medium transition-colors ${flowDirection === "out" ? "bg-red-600 text-white" : "bg-white dark:bg-gray-900 text-gray-500 hover:bg-gray-100"}`}>
          {zh ? "出金" : "Withdraw"}
        </button>
      </div>
      <div>
        <div className="text-[10px] text-gray-400 mb-0.5">
          {zh ? "日期（必填，用于净值折算）" : "Date (required for unit NAV)"}
        </div>
        <input className={inputCls} type="date" max={bookDate()} value={depositDate} onChange={(e) => setDepositDate(e.target.value)} />
      </div>
      <div className="flex gap-2 items-center">
        <span className="text-[10px] text-gray-400 whitespace-nowrap">{zh ? "现金币种" : "Cash currency"}</span>
        <select className={inputCls} style={{ width: 90 }} value={flowCurrency} onChange={(e) => setFlowCurrency(e.target.value)}>
          {["CNY", "USD", "HKD", "JPY"].map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      </div>
      <label className="flex items-center gap-1.5 text-[10px] text-gray-500 cursor-pointer">
        <input type="checkbox" checked={flowUpdateCash} onChange={(e) => setFlowUpdateCash(e.target.checked)} />
        {zh ? "同步更新该账户现金余额（推荐）" : "Also update this account's cash balance (recommended)"}
      </label>
      {flowUpdateCash && _amt > 0 && flowCurrency !== "CNY" && _orig > 0 && (
        <div className="text-[10px] font-mono text-blue-600 dark:text-blue-400">
          {zh ? "将计入现金：" : "Cash will move by: "}
          {flowDirection === "in" ? "+" : "−"}{_orig.toLocaleString(undefined, { maximumFractionDigits: 2 })} {flowCurrency}
        </div>
      )}
      <div className="text-[10px] text-gray-400 leading-relaxed">
        {zh ? "注意：股息、利息到账不是入金——直接改现金余额即可，它们会体现为收益。" : "Note: dividends/interest are NOT deposits — just edit the cash balance; they count as returns."}
      </div>
      <div>
        <div className="text-[10px] text-gray-400 mb-0.5">{zh ? "备注（可选）" : "Notes (optional)"}</div>
        <input className={inputCls} placeholder={zh ? "例如：第二笔入金" : "e.g. 2nd deposit"} value={depositNotes} onChange={(e) => setDepositNotes(e.target.value)} />
      </div>
    </>
  );
}

// ══════════════════════════════════════════
// Sidebar — Data Management (slide-out panel)
// ══════════════════════════════════════════

export function DataPanel({ holdings, data, locale, onRefresh, open, onClose, editHolding, initialTab = "edit", tradeTarget, tradeDir, flowDir }: {
  holdings: PortfolioHolding[]; data: PortfolioData | null; locale: string;
  onRefresh: () => void; open: boolean; onClose: () => void;
  editHolding?: PortfolioHolding | null;
  initialTab?: "edit" | "close" | "cash" | "flows" | "settings";
  tradeTarget?: PortfolioHolding | null;
  tradeDir?: "buy" | "sell" | null;
  flowDir?: "in" | "out" | null;
}) {
  const [tab, setTab] = useState<"edit" | "close" | "cash" | "flows" | "settings">(initialTab);

  // Sync tab when panel opens with a specific initialTab
  useEffect(() => {
    if (open) setTab(initialTab);
  }, [open, initialTab]);
  const [msg, setMsg] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // ── Edit tab state ──
  const [posSearch, setPosSearch] = useState("");
  const [editTicker, setEditTicker] = useState("");
  const [editName, setEditName] = useState("");
  const [editMarket, setEditMarket] = useState("A股");
  const [editBroker, setEditBroker] = useState("");
  const [editOrigBroker, setEditOrigBroker] = useState("");
  const [editQty, setEditQty] = useState("");
  const [editCost, setEditCost] = useState("");
  const [editCurrency, setEditCurrency] = useState("CNY");
  const [isEditing, setIsEditing] = useState(false);

  // ── Close tab state ──
  const [closeSearch, setCloseSearch] = useState("");
  const [closeTarget, setCloseTarget] = useState<PortfolioHolding | null>(null);
  const [closeQty, setCloseQty] = useState("");
  const [closePrice, setClosePrice] = useState("");
  const [closeFee, setCloseFee] = useState("");       // diluted partial: fees fold into cost
  const [closeNewCost, setCloseNewCost] = useState(""); // diluted partial: computed, editable
  // Assisted buy (加仓): same weighted-average math for both cost methods
  const [tradeDirection, setTradeDirection] = useState<"sell" | "buy">("sell");
  const [buyQty, setBuyQty] = useState("");
  const [buyPrice, setBuyPrice] = useState("");
  const [buyFee, setBuyFee] = useState("");
  const [buyNewCost, setBuyNewCost] = useState(""); // computed, editable
  // Open a brand-new position from the Trade tab (buy semantics: cash is
  // deducted, YTD baseline starts at cost — unlike the raw Positions editor)
  const [openingNew, setOpeningNew] = useState(false);
  const [newTicker, setNewTicker] = useState("");
  const [newName, setNewName] = useState("");
  const [newMarket, setNewMarket] = useState("美股");
  const [newBroker, setNewBroker] = useState("");
  const [newCurrency, setNewCurrency] = useState("USD");

  // ── Cash & Margin tab state ──
  const [cashEdits, setCashEdits] = useState<Record<string, string>>({});
  const [marginEdits, setMarginEdits] = useState<Record<string, string>>({});
  const [marginData, setMarginData] = useState<MarginBalance[]>([]);
  const [newCashAccount, setNewCashAccount] = useState("");
  const [newCashCustomName, setNewCashCustomName] = useState("");
  const [newCashCurrency, setNewCashCurrency] = useState("CNY");

  // ── Settings tab state ──
  const [acctSettings, setAcctSettings] = useState<AccountSetting[]>([]);
  const [acctBroker, setAcctBroker] = useState("");
  const [newAcctName, setNewAcctName] = useState("");
  const [isNewAcct, setIsNewAcct] = useState(false);
  const [acctMode, setAcctMode] = useState<"cost" | "deposit">("cost");
  const [acctCostMethod, setAcctCostMethod] = useState<"diluted" | "average">("diluted");
  const [acctHkConnect, setAcctHkConnect] = useState(false);
  const [acctDeposit, setAcctDeposit] = useState("");
  const [acctFx, setAcctFx] = useState("1.0");
  const [depositDate, setDepositDate] = useState("");
  // Cash-flow entry (TWR unit engine consumes dated flows)
  const [flowDirection, setFlowDirection] = useState<"in" | "out">("in");
  const [flowCurrency, setFlowCurrency] = useState("CNY");
  const [flowUpdateCash, setFlowUpdateCash] = useState(true);
  const [depositNotes, setDepositNotes] = useState("");
  const [depositHistory, setDepositHistory] = useState<DepositRecord[]>([]);
  const [expandedBroker, setExpandedBroker] = useState<string | null>(null);
  // Flows tab
  const [flowBroker, setFlowBroker] = useState("");
  const [flowHistory, setFlowHistory] = useState<DepositRecord[]>([]);

  useEffect(() => {
    if (!open) return;
    let active = true;
    getAccountSettings().then(rows => { if (active) setAcctSettings(rows); }).catch(() => {});
    return () => { active = false; };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    let active = true;
    if (tab === "cash") {
      getMarginBalances().then(rows => { if (active) setMarginData(rows); }).catch(() => {});
    } else if (tab === "flows") {
      getAllFlows().then(rows => { if (active) setFlowHistory(rows); }).catch(() => {});
    }
    return () => { active = false; };
  }, [open, tab]);

  const inputCls = "w-full px-2 py-1.5 text-sm rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 focus:ring-1 focus:ring-blue-500 focus:outline-none";
  const zh = locale === "zh";

  // Deleting a flow no snapshot has unitized yet also reverses the linked
  // cash, so NAV/Capital/unit NAV all return to their pre-record state.
  // Once it IS unitized the API refuses (409): units were redeemed against
  // that withdrawal, and dropping the row would leave the redemption
  // unexplained — a phantom jump on the published curve. Reverse flow is
  // the fix; force is data repair.
  const removeFlow = async (id: number, after?: () => Promise<void>) => {
    const run = async (force: boolean) => {
      await deleteDepositRecord(id, force);
      if (after) await after(); else setFlowHistory(await getAllFlows());
      onRefresh();
    };
    try {
      await run(false);
    } catch (e) {
      if (e instanceof ApiError && e.code === "flow_already_unitized") {
        if (!confirm(`${e.message}\n\n${zh ? "仍要强制删除吗？" : "Force delete anyway?"}`)) return;
        try { await run(true); } catch { alert(zh ? "删除失败" : "Delete failed"); }
        return;
      }
      alert(e instanceof Error && e.message ? e.message : (zh ? "删除失败" : "Delete failed"));
    }
  };

  // ── Pre-fill from external edit request ──
  useEffect(() => {
    if (open && tradeTarget) {
      selectCloseTarget(tradeTarget);
      if (tradeDir) setTradeDirection(tradeDir);
    }
    if (open && flowDir) setFlowDirection(flowDir);
    if (editHolding && open) {
      setTab("edit");
      fillForm(editHolding);
    }
  }, [editHolding, open]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Edit handlers ──
  function fillForm(h: PortfolioHolding) {
    setEditTicker(h.ticker); setEditName(h.name); setEditMarket(h.market);
    setEditBroker(h.broker); setEditOrigBroker(h.broker); setEditQty(String(h.quantity)); setEditCost(String(h.cost_price)); setEditCurrency(h.currency);
    setIsEditing(true);
  }

  function clearForm() {
    setEditTicker(""); setEditName(""); setEditMarket("A股"); setEditBroker(""); setEditOrigBroker("");
    setEditQty(""); setEditCost(""); setEditCurrency("CNY"); setIsEditing(false);
  }

  async function handleSave() {
    if (!editTicker || !editName) return;
    if (!editBroker) { setMsg(zh ? "⚠️ 请先选择账户，如需新账户请到「设置」添加" : "⚠️ Select an account first. Add new accounts in Settings tab"); return; }
    setSaving(true); setMsg(null);
    try {
      await upsertPosition({ ticker: editTicker, name: editName, market: editMarket, broker: editBroker,
        previous_broker: isEditing ? editOrigBroker : undefined,
        quantity: parseFloat(editQty) || 0, cost_price: parseFloat(editCost) || 0, currency: editCurrency });
      setMsg("✅ Saved"); clearForm(); onRefresh();
    } catch { setMsg("❌ Error"); } finally { setSaving(false); }
  }

  const filteredPositions = useMemo(() => {
    if (!posSearch) return holdings;
    const q = posSearch.toLowerCase();
    return holdings.filter((h) => h.name.toLowerCase().includes(q) || h.ticker.toLowerCase().includes(q) || h.broker.toLowerCase().includes(q));
  }, [holdings, posSearch]);

  // ── Close handlers ──
  function selectCloseTarget(h: PortfolioHolding) {
    setCloseTarget(h);
    setCloseQty(String(h.quantity));
    setClosePrice(h.price ? String(h.price) : "");
    setCloseFee(""); setCloseNewCost("");
    setBuyQty(""); setBuyPrice(h.price ? String(h.price) : ""); setBuyFee(""); setBuyNewCost("");
  }

  const closePnl = useMemo(() => {
    if (!closeTarget) return null;
    const qty = parseFloat(closeQty) || 0;
    const sellPrice = parseFloat(closePrice) || 0;
    const costPrice = closeTarget.cost_price;
    const pnl = (sellPrice - costPrice) * qty - (parseFloat(closeFee) || 0);
    const rate = data?.fx?.[closeTarget.currency];
    if (!rate) return null;
    const pnlCny = pnl * rate;
    return { pnl, pnlCny, currency: closeTarget.currency, qty, sellPrice, costPrice };
  }, [closeTarget, closeQty, closePrice, closeFee, data]);

  // Per-broker cost convention ('diluted' default | 'average'). Used to steer
  // partial-sell / edit workflows to the right entry point per account.
  const brokerCostMethod = (broker: string): "diluted" | "average" =>
    (acctSettings.find((s) => s.broker === broker)?.cost_method as "diluted" | "average") || "diluted";

  // Diluted partial sell: assisted flow — same accounting semantics as the
  // manual Edit path (no closed_trade; realized gain absorbed into cost),
  // but the system computes the new diluted cost and books the cash.
  const dilutedPartial = !!closeTarget && closePnl != null
    && closeTarget.market !== "基金" && brokerCostMethod(closeTarget.broker) === "diluted"
    && closePnl.qty > 0 && closePnl.qty < closeTarget.quantity;

  // Broker formula: new cost = (old basis − net proceeds) / remaining qty.
  // Fee is deducted from proceeds, matching how brokers fold fees into the
  // diluted cost. Prefilled but editable — paste the broker's exact number
  // if it differs by a hair.
  useEffect(() => {
    if (!dilutedPartial || !closeTarget || !closePnl) return;
    const fee = parseFloat(closeFee) || 0;
    const remaining = closeTarget.quantity - closePnl.qty;
    if (remaining <= 0 || closePnl.sellPrice <= 0) return;
    const netProceeds = closePnl.qty * closePnl.sellPrice - fee;
    const newCost = (closeTarget.quantity * closeTarget.cost_price - netProceeds) / remaining;
    setCloseNewCost(newCost.toFixed(4));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dilutedPartial, closeQty, closePrice, closeFee, closeTarget]);

  // Buying math is identical for diluted & average cost methods:
  // new cost = (old basis + buy cost + fee) / new qty
  useEffect(() => {
    if (!closeTarget || tradeDirection !== "buy") return;
    const qty = parseFloat(buyQty) || 0;
    const price = parseFloat(buyPrice) || 0;
    const fee = parseFloat(buyFee) || 0;
    if (qty <= 0 || price <= 0) return;
    const newQty = closeTarget.quantity + qty;
    const newCost = (closeTarget.quantity * closeTarget.cost_price + qty * price + fee) / newQty;
    setBuyNewCost(newCost.toFixed(4));
  }, [tradeDirection, buyQty, buyPrice, buyFee, closeTarget]);

  async function handleBuy() {
    if (!closeTarget) return;
    const qty = parseFloat(buyQty) || 0;
    const price = parseFloat(buyPrice) || 0;
    const fee = parseFloat(buyFee) || 0;
    const newCost = parseFloat(buyNewCost);
    if (qty <= 0 || price <= 0 || !Number.isFinite(newCost)) return;
    const newQty = closeTarget.quantity + qty;
    let outlay = qty * price + fee;
    let cur = closeTarget.currency;
    // market values are Chinese labels ("港股"), not ISO-ish codes
    const isHkConnect = closeTarget.market === "港股"
      && !!acctSettings.find((s) => s.broker === closeTarget.broker)?.hk_connect;
    const rate = data?.fx?.[cur];
    if (!rate) { setMsg(zh ? "缺少汇率，无法入账" : "FX rate required"); return; }
    if (isHkConnect && cur !== "CNY") {
      outlay *= rate;
      cur = "CNY";
    }
    const msg = zh
      ? `加仓 ${closeTarget.name}\n买入: ${qty} @ ${price}${fee ? `（手续费 ${fee.toFixed(2)}）` : ""}\n新持仓: ${fmtNum(newQty, 0)} @ 新成本 ${newCost}\n将从现金扣除: ${outlay.toFixed(2)} ${cur}${isHkConnect ? "（港股通已折人民币）" : ""}\n（现金不足会记为负余额=融资）`
      : `Buy more ${closeTarget.name}\nBuy: ${qty} @ ${price}${fee ? ` (fee ${fee.toFixed(2)})` : ""}\nNew position: ${fmtNum(newQty, 0)} @ cost ${newCost}\nCash deduction: ${outlay.toFixed(2)} ${cur}${isHkConnect ? " (HK Connect → CNY)" : ""}\n(Shortfall becomes a negative balance = margin)`;
    if (!confirm(msg)) return;
    setSaving(true);
    try {
      await bookTrade({
        ticker: closeTarget.ticker, name: closeTarget.name, market: closeTarget.market,
        broker: closeTarget.broker, currency: closeTarget.currency, quantity: qty, price, fee,
        side: "buy", expected_qty: closeTarget.quantity, expected_cost: closeTarget.cost_price,
        cash_currency: cur, fx: data?.fx?.[closeTarget.currency] ?? 0, cost_price: newCost,
      });
      setCloseTarget(null); setCloseSearch("");
      setMsg(`✅ ${zh ? "已加仓" : "Bought"}`); onRefresh();
    } catch { setMsg(zh ? "交易未确认，请先刷新并核对持仓和现金，再决定是否重试。" : "Trade unconfirmed. Refresh and check positions and cash before retrying."); } finally { setSaving(false); }
  }

  const MARKET_DEFAULT_CCY: Record<string, string> = {
    "A股": "CNY", "基金": "CNY", "港股": "HKD", "B股": "HKD", "美股": "USD", "日股": "JPY",
  };

  async function handleOpenNew() {
    const qty = parseFloat(buyQty) || 0;
    const price = parseFloat(buyPrice) || 0;
    const fee = parseFloat(buyFee) || 0;
    const ticker = newTicker.trim();
    if (!ticker || !newName.trim() || !newBroker || qty <= 0 || price <= 0) return;
    const existing = holdings.find((h) => h.ticker === ticker && h.broker === newBroker);
    if (existing) {
      // already held on this account — upsert would clobber qty/cost, so
      // route the entered numbers into the add-to-position flow instead
      selectCloseTarget(existing);
      setTradeDirection("buy");
      setBuyQty(String(qty)); setBuyPrice(String(price)); if (fee) setBuyFee(String(fee));
      setOpeningNew(false);
      setMsg(zh ? "⚠️ 该账户已持有此标的，已切换为「加仓」" : "⚠️ Already held on this account — switched to Buy/Add");
      return;
    }
    const cost = (qty * price + fee) / qty;
    let outlay = qty * price + fee;
    let cur = newCurrency;
    const isHkConnect = newMarket === "港股"
      && !!acctSettings.find((s) => s.broker === newBroker)?.hk_connect;
    const rate = data?.fx?.[cur];
    if (!rate) { setMsg(zh ? "缺少汇率，无法入账" : "FX rate required"); return; }
    if (isHkConnect && cur !== "CNY") {
      outlay *= rate;
      cur = "CNY";
    }
    const confirmMsg = zh
      ? `新开仓 ${newName.trim()}（${ticker}）\n买入: ${qty} @ ${price}${fee ? `（手续费 ${fee.toFixed(2)}，摊入成本）` : ""}\n成本: ${cost.toFixed(4)} ${newCurrency}\n将从「${newBroker}」现金扣除: ${outlay.toFixed(2)} ${cur}${isHkConnect ? "（港股通已折人民币）" : ""}\n（现金不足会记为负余额=融资）`
      : `Open ${newName.trim()} (${ticker})\nBuy: ${qty} @ ${price}${fee ? ` (fee ${fee.toFixed(2)}, folds into cost)` : ""}\nCost: ${cost.toFixed(4)} ${newCurrency}\nCash deduction from "${newBroker}": ${outlay.toFixed(2)} ${cur}${isHkConnect ? " (HK Connect → CNY)" : ""}\n(Shortfall becomes a negative balance = margin)`;
    if (!confirm(confirmMsg)) return;
    setSaving(true);
    try {
      await bookTrade({
        ticker, name: newName.trim(), market: newMarket, broker: newBroker, quantity: qty,
        cost_price: cost, currency: newCurrency, side: "buy", expected_qty: 0, expected_cost: 0,
        price, fee, fx: data?.fx?.[newCurrency] ?? 0, cash_currency: cur,
      });
      setOpeningNew(false); setNewTicker(""); setNewName("");
      setBuyQty(""); setBuyPrice(""); setBuyFee("");
      setMsg(`✅ ${zh ? "已开仓" : "Opened"}`); onRefresh();
    } catch { setMsg(zh ? "交易未确认，请先刷新并核对持仓和现金，再决定是否重试。" : "Trade unconfirmed. Refresh and check positions and cash before retrying."); } finally { setSaving(false); }
  }

  /** Credit sale proceeds to signed cash (negative balances net margin
   *  automatically); 港股通 HK sales convert to CNY at the day's FX. */
  function submitSale(closeTarget: PortfolioHolding, qty: number, price: number, fee = 0, newCost?: number) {
    const amount = qty * price - fee;
    let proceeds = amount;
    let cur = closeTarget.currency;
    const isHkConnect = closeTarget.market === "港股"
      && !!acctSettings.find((s) => s.broker === closeTarget.broker)?.hk_connect;
    if (isHkConnect && cur !== "CNY") {
      const rate = data?.fx?.[cur];
      if (!rate) throw new Error("FX rate required");
      proceeds = proceeds * rate;
      cur = "CNY";
    }
    const ok = confirm(zh
      ? `是否自动将卖出所得 ${proceeds.toFixed(2)} ${cur} 计入现金？${isHkConnect ? "\n（港股通：已按汇率折算为人民币）" : ""}\n负余额（融资）会被自动冲抵。\n（取消 = 不入账，自行手动管理）`
      : `Auto-credit sale proceeds ${proceeds.toFixed(2)} ${cur} to cash?${isHkConnect ? "\n(HK Connect: converted to CNY at FX)" : ""}\nNegative balances (margin) net automatically.\n(Cancel = manage manually)`);
    return bookTrade({
      ticker: closeTarget.ticker, name: closeTarget.name, market: closeTarget.market,
      broker: closeTarget.broker, currency: closeTarget.currency, quantity: qty,
      side: "sell", price, fee, expected_qty: closeTarget.quantity, expected_cost: closeTarget.cost_price,
      cost_price: newCost ?? closeTarget.cost_price, credit_cash: ok, diluted: newCost != null,
      cash_currency: cur, fx: data?.fx?.[closeTarget.currency] ?? 0,
    });
  }

  // Warn: reducing qty via Edit on an average-cost account skips the closed_trade,
  // so realized P&L is never booked. → use the Close tab for reductions.
  const editAvgReduceWarn = (() => {
    if (!isEditing || !editBroker || brokerCostMethod(editBroker) !== "average") return false;
    const orig = holdings.find((h) => h.ticker === editTicker && h.broker === editBroker);
    const newQty = parseFloat(editQty);
    return !!orig && Number.isFinite(newQty) && newQty > 0 && newQty < orig.quantity;
  })();

  // Warn: editing qty to 0 (any account) skips the closed_trade entirely —
  // the position's realized P&L is never booked. Full close must go through
  // the Close tab.
  const editZeroWarn = (() => {
    if (!isEditing || !editBroker) return false;
    const orig = holdings.find((h) => h.ticker === editTicker && h.broker === editBroker);
    const newQty = parseFloat(editQty);
    return !!orig && orig.quantity > 0 && Number.isFinite(newQty) && newQty <= 0;
  })();

  async function handleClose() {
    if (!closeTarget || !closePnl) return;
    const qty = closePnl.qty;
    if (qty > closeTarget.quantity) return;
    const fullClose = qty === closeTarget.quantity;

    // ── Diluted partial sell: Edit-equivalent semantics, automated ──
    if (dilutedPartial) {
      const fee = parseFloat(closeFee) || 0;
      const newCost = parseFloat(closeNewCost);
      if (!Number.isFinite(newCost)) { alert(zh ? "请填写新成本" : "New cost required"); return; }
      const remaining = closeTarget.quantity - qty;
      const netProceeds = qty * closePnl.sellPrice - fee;
      const msg = zh
        ? `摊薄减仓 ${closeTarget.name}\n卖出: ${qty} @ ${closePnl.sellPrice}${fee ? `（手续费 ${fee.toFixed(2)}）` : ""}\n净回款: ${netProceeds.toFixed(2)} ${closePnl.currency}\n剩余: ${fmtNum(remaining, 0)} @ 新成本 ${newCost}\n（不记已实现盈亏——收益已摊入成本，与券商口径一致）`
        : `Diluted reduce ${closeTarget.name}\nSell: ${qty} @ ${closePnl.sellPrice}${fee ? ` (fee ${fee.toFixed(2)})` : ""}\nNet proceeds: ${netProceeds.toFixed(2)} ${closePnl.currency}\nRemaining: ${fmtNum(remaining, 0)} @ new cost ${newCost}\n(No realized P&L booked — absorbed into cost, matching the broker)`;
      if (!confirm(msg)) return;
      setSaving(true);
      try {
        await submitSale(closeTarget, qty, closePnl.sellPrice, fee, newCost);
        setCloseTarget(null); setCloseSearch(""); setCloseFee(""); setCloseNewCost("");
        setMsg(`✅ ${zh ? "已减仓" : "Reduced"}`); onRefresh();
      } catch { setMsg(zh ? "交易未确认，请先刷新并核对持仓和现金，再决定是否重试。" : "Trade unconfirmed. Refresh and check positions and cash before retrying."); } finally { setSaving(false); }
      return;
    }

    const confirmMsg = zh
      ? `${fullClose ? "清仓" : "部分卖出"} ${closeTarget.name}\n数量: ${qty}\n卖出价: ${closePnl.sellPrice}\n盈亏: ${closePnl.pnl >= 0 ? "+" : ""}${closePnl.pnl.toFixed(2)} ${closePnl.currency}\n盈亏(¥): ${closePnl.pnlCny >= 0 ? "+" : ""}${closePnl.pnlCny.toFixed(0)}`
      : `${fullClose ? "Close" : "Partial sell"} ${closeTarget.name}\nQty: ${qty}\nSell: ${closePnl.sellPrice}\nP&L: ${closePnl.pnl >= 0 ? "+" : ""}${closePnl.pnl.toFixed(2)} ${closePnl.currency}\nP&L(¥): ${closePnl.pnlCny >= 0 ? "+" : ""}${closePnl.pnlCny.toFixed(0)}`;
    if (!confirm(confirmMsg)) return;
    setSaving(true);
    try {
      await submitSale(closeTarget, qty, closePnl.sellPrice, parseFloat(closeFee) || 0);
      setCloseTarget(null); setCloseSearch("");
      setMsg(`✅ ${zh ? "已平仓" : "Closed"}`); onRefresh();
    } catch { setMsg(zh ? "交易未确认，请先刷新并核对持仓和现金，再决定是否重试。" : "Trade unconfirmed. Refresh and check positions and cash before retrying."); } finally { setSaving(false); }
  }

  const filteredClose = useMemo(() => {
    if (!closeSearch) return holdings;
    const q = closeSearch.toLowerCase();
    return holdings.filter((h) => h.name.toLowerCase().includes(q) || h.ticker.toLowerCase().includes(q));
  }, [holdings, closeSearch]);

  // ── Cash & Margin handlers ──
  async function handleCashSaveAll() {
    setSaving(true);
    try {
      for (const [key, val] of Object.entries(cashEdits)) {
        const [account, currency] = key.split("|");
        await updateCash({ account, currency, balance: parseFloat(val) || 0 });
      }
      setCashEdits({}); onRefresh(); setMsg("✅ Saved");
    } catch { setMsg("❌ Error"); } finally { setSaving(false); }
  }

  async function handleAddCashAccount() {
    const acctName = newCashAccount === "__other__" ? newCashCustomName.trim() : newCashAccount;
    if (!acctName) return;
    try {
      await updateCash({ account: acctName, currency: newCashCurrency, balance: 0 });
      setNewCashAccount(""); setNewCashCustomName(""); onRefresh();
    } catch { alert("Error"); }
  }

  async function handleMarginSaveAll() {
    setSaving(true);
    try {
      for (const [key, val] of Object.entries(marginEdits)) {
        const [category, currency] = key.split("|");
        await updateMargin({ broker: "合计", category, currency, amount: parseFloat(val) || 0 });
      }
      setMarginEdits({}); setMarginData(await getMarginBalances()); onRefresh(); setMsg("✅ Saved");
    } catch { setMsg("❌ Error"); } finally { setSaving(false); }
  }

  // ── Settings handlers ──

  /** Record a signed, dated cash flow. The date is mandatory: the TWR unit
   *  engine converts flows into units at that day's NAV. */
  async function submitFlow(broker: string): Promise<boolean> {
    const amt = parseFloat(acctDeposit) || 0;
    if (!Number.isFinite(amt) || amt <= 0) return false;
    if (!depositDate || depositDate > bookDate()) {
      alert(zh
        ? "请填写日期——净值(TWR)计算需要每笔资金流的准确日期"
        : "Date is required — TWR unit accounting needs the exact flow date");
      return false;
    }
    const fx = flowCurrency === "CNY" ? 1 : parseFloat(acctFx);
    if (!Number.isFinite(fx) || fx <= 0) {
      setMsg(zh ? "请填写实际汇率" : "Enter the actual FX rate");
      return false;
    }
    const sign = flowDirection === "in" ? 1 : -1;
    await addDepositRecord({
      broker,
      amount_cny: sign * amt,
      fx_rate: fx,
      deposit_date: depositDate,
      notes: depositNotes,
      currency: flowCurrency,
      update_cash: flowUpdateCash,
    });
    return true;
  }

  async function handleAcctSave() {
    const broker = isNewAcct ? newAcctName.trim() : acctBroker;
    if (!broker) return;
    setSaving(true);
    try {
      {
        // Direct update (overwrite totals)
        await upsertAccountSetting({ broker, capital_mode: acctMode,
          deposit_cny: parseFloat(acctDeposit) || 0, deposit_fx: parseFloat(acctFx) || 1.0,
          cost_method: acctCostMethod, hk_connect: acctHkConnect });
      }
      setAcctSettings(await getAccountSettings());
      setAcctBroker(""); setNewAcctName(""); setIsNewAcct(false);
      setAcctDeposit(""); setAcctFx("1.0"); setAcctMode("cost"); setAcctCostMethod("diluted");
      setDepositDate(""); setDepositNotes("");
      setFlowDirection("in"); setFlowCurrency("CNY"); setFlowUpdateCash(true);
      if (expandedBroker) {
        setDepositHistory(await getDepositHistory(expandedBroker));
      }
      onRefresh(); setMsg("✅ Saved");
    } catch { setMsg("❌ Error"); } finally { setSaving(false); }
  }

  const [mergeSource, setMergeSource] = useState<string | null>(null);
  const [mergeTarget, setMergeTarget] = useState("");

  async function handleAcctDelete(broker: string) {
    // Check if this account has positions — warn about data loss
    const hasPositions = holdings.some((h) => h.broker === broker);
    if (hasPositions) {
      const msg = zh
        ? `「${broker}」下有持仓记录。\n• 直接删除会丢失持仓数据\n• 建议先合并到其他账户\n\n选择「确定」打开合并，「取消」放弃`
        : `"${broker}" has positions.\n• Deleting will lose position data\n• Consider merging first\n\nOK to open merge, Cancel to abort`;
      if (confirm(msg)) {
        setMergeSource(broker);
        setMergeTarget("");
        return;
      }
      return;
    }
    if (!confirm(`${zh ? "删除" : "Delete"} ${broker}?`)) return;
    try { await deleteAccountSetting(broker); setAcctSettings(await getAccountSettings()); onRefresh(); } catch { alert("Error"); }
  }

  async function handleMerge() {
    if (!mergeSource || !mergeTarget) return;
    const msg = zh
      ? `确认将「${mergeSource}」的所有数据合并到「${mergeTarget}」？\n合并后「${mergeSource}」将被删除。`
      : `Merge all data from "${mergeSource}" into "${mergeTarget}"?\n"${mergeSource}" will be deleted after merge.`;
    if (!confirm(msg)) return;
    try {
      await mergeAccounts(mergeSource, mergeTarget);
      setMergeSource(null);
      setMergeTarget("");
      setAcctSettings(await getAccountSettings());
      onRefresh();
      setMsg(zh ? "✅ 合并成功" : "✅ Merge complete");
    } catch (e: unknown) {
      setMsg(`❌ ${e instanceof Error ? e.message : "Merge failed"}`);
    }
  }

  // ── Tab style ──
  const tabCls = (t2: string) => `flex-1 text-center py-1.5 text-xs font-medium cursor-pointer transition-colors ${tab === t2 ? "text-blue-600 border-b-2 border-blue-600" : "text-gray-400 hover:text-gray-600 border-b border-gray-200 dark:border-gray-800"}`;

  // ── Cash rows from data (sorted: 券商 → 银行 → 在途) ──
  const cashRows = useMemo(() => {
    const rows: { account: string; currency: string; balance: number }[] = data?.cash || [];
    const order: Record<string, number> = { "中信": 1, "中信B股": 2, "招商": 3, "招商永隆": 4, "富途": 5, "招商银行": 10, "汇丰银行": 11, "支付宝": 12, "在途": 20 };
    return [...rows].sort((a, b) => (order[a.account] || 50) - (order[b.account] || 50));
  }, [data]);

  // ── Broker accounts for settings dropdown (from positions + existing settings) ──
  const knownAccounts = useMemo(() => {
    const names = new Set<string>();
    holdings.forEach((h) => names.add(h.broker));
    acctSettings.forEach((s) => names.add(s.broker));
    return [...names].sort();
  }, [holdings, acctSettings]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex">
      <div className="absolute inset-0 bg-black/30" onClick={onClose} />
      <div className="relative ml-auto w-[400px] max-w-full h-full bg-white dark:bg-gray-950 shadow-xl flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between px-4 pt-4 pb-2">
          <h3 className="text-sm font-semibold uppercase tracking-wide">{zh ? "数据管理" : "Data Management"}</h3>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600 text-lg">✕</button>
        </div>

        {/* Tabs */}
        <div className="flex px-4 mb-3">
          <div className={tabCls("edit")} onClick={() => { setTab("edit"); setMsg(null); }}>{zh ? "持仓" : "Positions"}</div>
          <div className={tabCls("close")} onClick={() => { setTab("close"); setMsg(null); }}>{zh ? "交易" : "Trade"}</div>
          <div className={tabCls("cash")} onClick={() => { setTab("cash"); setMsg(null); }}>{zh ? "现金/杠杆" : "Cash/Margin"}</div>
          <div className={tabCls("flows")} onClick={() => { setTab("flows"); setMsg(null); }}>{zh ? "资金流" : "Flows"}</div>
          <div className={tabCls("settings")} onClick={() => { setTab("settings"); setMsg(null); }}>{zh ? "设置" : "Settings"}</div>
        </div>

        {/* Message bar */}
        {msg && <div className="mx-4 mb-2 text-xs text-center py-1 rounded bg-gray-50 dark:bg-gray-900">{msg}</div>}

        {/* Content */}
        <div className="flex-1 overflow-y-auto px-4 pb-4">

          {/* ═══════ EDIT TAB ═══════ */}
          {tab === "edit" && (
            <>
              {/* Search & select position */}
              <div className="mb-3">
                <input className={inputCls} placeholder={zh ? "🔍 搜索持仓 (名称/代码/账户)" : "🔍 Search (name/ticker/broker)"}
                  value={posSearch} onChange={(e) => setPosSearch(e.target.value)} />
              </div>

              {/* Position list (compact, click to edit) */}
              <div className="mb-3 max-h-[25vh] overflow-auto border border-gray-200 dark:border-gray-800 rounded">
                {filteredPositions.map((h) => (
                  <div key={`${h.ticker}-${h.broker}`}
                    onClick={() => fillForm(h)}
                    className={`flex items-center justify-between px-2 py-1.5 border-b border-gray-100 dark:border-gray-800/50 text-xs font-mono cursor-pointer hover:bg-blue-50 dark:hover:bg-blue-900/10 transition-colors ${isEditing && editTicker === h.ticker && editBroker === h.broker ? "bg-blue-50 dark:bg-blue-900/20 border-l-2 border-l-blue-500" : ""}`}>
                    <div className="truncate flex-1">
                      <span className="font-medium">{h.ticker}</span> <span className="text-gray-400">{h.name}</span>
                      <div className="text-[10px] text-gray-400">{h.broker} · {fmtNum(h.quantity, 0)} @ {fmtNum(h.cost_price)}</div>
                    </div>
                  </div>
                ))}
                {filteredPositions.length === 0 && <div className="text-center text-gray-400 text-xs py-3">{zh ? "无匹配持仓" : "No matching positions"}</div>}
              </div>

              {/* Edit form */}
              <div className="p-3 rounded-lg bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
                <div className="flex items-center justify-between mb-2">
                  <div className="text-[10px] text-gray-500 uppercase">{isEditing ? (zh ? "编辑持仓" : "Edit Position") : (zh ? "新增持仓" : "Add Position")}</div>
                  {isEditing && <button onClick={clearForm} className="text-[10px] text-blue-500 hover:text-blue-700">{zh ? "清空 / 新增" : "Clear / New"}</button>}
                </div>
                {!isEditing && (
                  <div className="mb-2 text-[10px] text-gray-400 leading-relaxed">
                    {zh
                      ? "此处新增不联动现金，适合转仓入库/初始导入/照抄券商。正常买入请走「交易」→ 新开仓（自动扣现金）。"
                      : "Adding here does NOT touch cash — meant for transfers-in, initial imports, or copying the broker. For a normal buy, use Trade → Open new position (cash auto-deducted)."}
                  </div>
                )}
                <div className="grid grid-cols-2 gap-2 mb-2">
                  <input className={inputCls} placeholder="Ticker" value={editTicker} onChange={(e) => setEditTicker(e.target.value.toUpperCase())} disabled={isEditing} />
                  <input className={inputCls} placeholder={zh ? "名称" : "Name"} value={editName} onChange={(e) => setEditName(e.target.value)} />
                  <select className={inputCls} value={editMarket} onChange={(e) => setEditMarket(e.target.value)}>
                    {["A股", "港股", "美股", "日股", "B股", "基金"].map((m) => <option key={m} value={m}>{mktLabel(m, locale)}</option>)}
                  </select>
                  <div>
                    <select className={inputCls} value={editBroker} onChange={(e) => setEditBroker(e.target.value)}>
                      <option value="">{zh ? "— 选择账户 —" : "— Select account —"}</option>
                      {acctSettings.map((s) => <option key={s.broker} value={s.broker}>{s.broker}</option>)}
                    </select>
                    {acctSettings.length === 0 && <div className="text-[9px] text-amber-500 mt-0.5">{zh ? "请先到「设置」添加账户" : "Add accounts in Settings first"}</div>}
                  </div>
                  <input className={inputCls} placeholder={zh ? "数量" : "Quantity"} inputMode="decimal" value={editQty} onChange={(e) => setEditQty(e.target.value)} />
                  <input className={inputCls} placeholder={zh ? "成本价" : "Cost price"} inputMode="decimal" value={editCost} onChange={(e) => setEditCost(e.target.value)} />
                  <select className={inputCls} value={editCurrency} onChange={(e) => setEditCurrency(e.target.value)}>
                    {["CNY", "HKD", "USD", "JPY"].map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                </div>
                {editAvgReduceWarn && (
                  <div className="p-2 rounded bg-amber-50 dark:bg-amber-900/20 border border-amber-300 dark:border-amber-800 text-[11px] text-amber-800 dark:text-amber-200 leading-relaxed">
                    {zh
                      ? `⚠️「${editBroker}」是平均口径账户。减仓请改用「部分卖出」标签页——直接在这里改小数量不会记录已实现盈亏，Capital 和 YTD 会算错。`
                      : `⚠️ "${editBroker}" uses average cost. Reduce positions via the "Close" tab — lowering the quantity here skips the realized-P&L record, corrupting Capital and YTD.`}
                  </div>
                )}
                {editZeroWarn && (
                  <div className="p-2 rounded bg-red-50 dark:bg-red-900/20 border border-red-300 dark:border-red-800 text-[11px] text-red-800 dark:text-red-200 leading-relaxed">
                    {zh
                      ? "⚠️ 数量改为 0 不会记录已实现盈亏，这部分收益会从系统中消失。清仓请到「部分卖出」标签页操作（卖出全部数量）。"
                      : "⚠️ Setting quantity to 0 books no realized P&L — those gains vanish from the system. To close out, use the \"Close\" tab (sell the full quantity)."}
                  </div>
                )}
                <button onClick={handleSave} disabled={saving} className="w-full px-3 py-1.5 text-sm rounded bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">
                  {saving ? "..." : (zh ? "保存" : "Save")}
                </button>
              </div>
            </>
          )}

          {/* ═══════ CLOSE TAB ═══════ */}
          {tab === "close" && (
            <>
              <div className="text-[10px] text-gray-400 mb-3 leading-relaxed">
                {zh ? "选择持仓进行买卖（卖出自动记盈亏、买入自动算新成本，现金联动扣减/入账），或新开仓买入当前没有的标的。" : "Pick a holding to buy/sell (P&L booked on sells, cost recomputed on buys, cash auto-adjusted), or open a brand-new position."}
              </div>

              {!closeTarget && openingNew ? (
                <div className="p-3 rounded-lg bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
                  <div className="flex items-center justify-between mb-2">
                    <div className="text-[10px] text-gray-500 uppercase">{zh ? "新开仓（买入新标的）" : "Open New Position"}</div>
                    <button onClick={() => setOpeningNew(false)} className="text-xs text-blue-500 hover:text-blue-700">{zh ? "← 返回" : "← Back"}</button>
                  </div>
                  <div className="grid grid-cols-2 gap-2 mb-2">
                    <input className={inputCls} placeholder="Ticker" value={newTicker} onChange={(e) => setNewTicker(e.target.value.toUpperCase())} />
                    <input className={inputCls} placeholder={zh ? "名称" : "Name"} value={newName} onChange={(e) => setNewName(e.target.value)} />
                    <select className={inputCls} value={newMarket}
                      onChange={(e) => { setNewMarket(e.target.value); setNewCurrency(MARKET_DEFAULT_CCY[e.target.value] || "USD"); }}>
                      {["A股", "港股", "美股", "日股", "B股", "基金"].map((m) => <option key={m} value={m}>{mktLabel(m, locale)}</option>)}
                    </select>
                    <div>
                      <select className={inputCls} value={newBroker} onChange={(e) => setNewBroker(e.target.value)}>
                        <option value="">{zh ? "— 选择账户 —" : "— Select account —"}</option>
                        {acctSettings.map((s) => <option key={s.broker} value={s.broker}>{s.broker}</option>)}
                      </select>
                      {acctSettings.length === 0 && <div className="text-[9px] text-amber-500 mt-0.5">{zh ? "请先到「设置」添加账户" : "Add accounts in Settings first"}</div>}
                    </div>
                    <input className={inputCls} placeholder={zh ? "买入数量" : "Buy qty"} inputMode="decimal" value={buyQty} onChange={(e) => setBuyQty(e.target.value)} />
                    <input className={inputCls} placeholder={zh ? "买入价格" : "Buy price"} inputMode="decimal" value={buyPrice} onChange={(e) => setBuyPrice(e.target.value)} />
                    <input className={inputCls} placeholder={zh ? "手续费（选填，摊入成本）" : "Fees (optional)"} inputMode="decimal" value={buyFee} onChange={(e) => setBuyFee(e.target.value)} />
                    <select className={inputCls} value={newCurrency} onChange={(e) => setNewCurrency(e.target.value)}>
                      {["CNY", "HKD", "USD", "JPY"].map((c) => <option key={c} value={c}>{c}</option>)}
                    </select>
                  </div>
                  {parseFloat(buyQty) > 0 && parseFloat(buyPrice) > 0 && (
                    <div className="mb-3 text-[10px] font-mono text-gray-500">
                      {zh ? "成本" : "Cost"} {(((parseFloat(buyQty) || 0) * (parseFloat(buyPrice) || 0) + (parseFloat(buyFee) || 0)) / (parseFloat(buyQty) || 1)).toFixed(4)} · {zh ? "扣现金" : "cash out"} {((parseFloat(buyQty) || 0) * (parseFloat(buyPrice) || 0) + (parseFloat(buyFee) || 0)).toFixed(2)} {newCurrency}
                    </div>
                  )}
                  <button onClick={handleOpenNew}
                    disabled={saving || !newTicker.trim() || !newName.trim() || !newBroker || !(parseFloat(buyQty) > 0) || !(parseFloat(buyPrice) > 0)}
                    className="w-full px-3 py-2 text-sm rounded bg-green-600 text-white hover:bg-green-700 disabled:opacity-50 font-medium">
                    {saving ? "..." : (zh ? "确认开仓" : "Confirm Open")}
                  </button>
                </div>
              ) : !closeTarget ? (
                <>
                  <input className={`${inputCls} mb-2`} placeholder={zh ? "🔍 搜索持仓" : "🔍 Search positions"}
                    value={closeSearch} onChange={(e) => setCloseSearch(e.target.value)} />
                  <button onClick={() => { setOpeningNew(true); setBuyQty(""); setBuyPrice(""); setBuyFee(""); setMsg(null); }}
                    className="w-full mb-2 px-2 py-1.5 text-xs rounded border border-dashed border-green-400 dark:border-green-700 text-green-700 dark:text-green-400 hover:bg-green-50 dark:hover:bg-green-900/10 transition-colors">
                    {zh ? "＋ 新开仓（买入当前没有的标的）" : "+ Open new position (buy a new ticker)"}
                  </button>
                  <div className="max-h-[50vh] overflow-auto border border-gray-200 dark:border-gray-800 rounded">
                    {filteredClose.map((h) => (
                      <div key={`${h.ticker}-${h.broker}`} onClick={() => selectCloseTarget(h)}
                        className="flex items-center justify-between px-2 py-2 border-b border-gray-100 dark:border-gray-800/50 text-xs font-mono cursor-pointer hover:bg-red-50 dark:hover:bg-red-900/10 transition-colors">
                        <div className="truncate flex-1">
                          <span className="font-medium">{h.ticker}</span> <span className="text-gray-400">{h.name}</span>
                          <div className="text-[10px] text-gray-400">{h.broker} · {fmtNum(h.quantity, 0)} @ {fmtNum(h.cost_price)} · {zh ? "现价" : "now"} {h.price ? fmtNum(h.price) : "—"}</div>
                        </div>
                        <span className={`text-[10px] font-mono ${pnlColor(h.pnl)}`}>{pnlSign(h.pnl, 0)}</span>
                      </div>
                    ))}
                  </div>
                </>
              ) : (
                <div className="p-3 rounded-lg bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
                  {/* Selected position info */}
                  <div className="flex items-center justify-between mb-3">
                    <div>
                      <div className="text-sm font-semibold">{closeTarget.ticker} <span className="text-gray-400 font-normal">{closeTarget.name}</span></div>
                      <div className="text-[10px] text-gray-400 font-mono">{closeTarget.broker} · {closeTarget.currency} · {zh ? "持仓" : "Qty"}: {fmtNum(closeTarget.quantity, 0)} @ {fmtNum(closeTarget.cost_price)}</div>
                    </div>
                    <button onClick={() => setCloseTarget(null)} className="text-xs text-blue-500 hover:text-blue-700">{zh ? "← 返回" : "← Back"}</button>
                  </div>

                  {/* Direction toggle */}
                  <div className="flex rounded overflow-hidden border border-gray-300 dark:border-gray-700 mb-3">
                    <button type="button" onClick={() => setTradeDirection("sell")}
                      className={`flex-1 text-xs py-1.5 font-medium transition-colors ${tradeDirection === "sell" ? "bg-red-600 text-white" : "bg-white dark:bg-gray-900 text-gray-500 hover:bg-gray-100"}`}>
                      {zh ? "卖出 / 减仓" : "Sell / Reduce"}
                    </button>
                    <button type="button" onClick={() => setTradeDirection("buy")}
                      className={`flex-1 text-xs py-1.5 font-medium transition-colors ${tradeDirection === "buy" ? "bg-green-600 text-white" : "bg-white dark:bg-gray-900 text-gray-500 hover:bg-gray-100"}`}>
                      {zh ? "买入 / 加仓" : "Buy / Add"}
                    </button>
                  </div>

                  {tradeDirection === "buy" ? (
                    <>
                      <div className="grid grid-cols-2 gap-2 mb-3">
                        <div>
                          <div className="text-[10px] text-gray-500 mb-1">{zh ? "买入数量" : "Buy Qty"}</div>
                          <input className={inputCls} inputMode="decimal" value={buyQty} onChange={(e) => setBuyQty(e.target.value)} />
                        </div>
                        <div>
                          <div className="text-[10px] text-gray-500 mb-1">{zh ? "买入价格" : "Buy Price"}</div>
                          <input className={inputCls} inputMode="decimal" value={buyPrice} onChange={(e) => setBuyPrice(e.target.value)} />
                        </div>
                        <div>
                          <div className="text-[10px] text-gray-500 mb-1">{zh ? "手续费（选填，摊入成本）" : "Fees (optional)"}</div>
                          <input className={inputCls} inputMode="decimal" placeholder="0" value={buyFee} onChange={(e) => setBuyFee(e.target.value)} />
                        </div>
                        <div>
                          <div className="text-[10px] text-gray-500 mb-1">{zh ? "新成本（可改为券商精确值）" : "New cost (editable)"}</div>
                          <input className={inputCls} inputMode="decimal" value={buyNewCost} onChange={(e) => setBuyNewCost(e.target.value)} />
                        </div>
                      </div>
                      {parseFloat(buyQty) > 0 && parseFloat(buyPrice) > 0 && (
                        <div className="mb-3 text-[10px] font-mono text-gray-500">
                          {zh ? "新持仓" : "New position"} {fmtNum(closeTarget.quantity + (parseFloat(buyQty) || 0), 0)} · {zh ? "扣现金" : "cash out"} {((parseFloat(buyQty) || 0) * (parseFloat(buyPrice) || 0) + (parseFloat(buyFee) || 0)).toFixed(2)} {closeTarget.currency}
                        </div>
                      )}
                      <button onClick={handleBuy} disabled={saving || !(parseFloat(buyQty) > 0) || !(parseFloat(buyPrice) > 0)}
                        className="w-full px-3 py-2 text-sm rounded bg-green-600 text-white hover:bg-green-700 disabled:opacity-50 font-medium">
                        {saving ? "..." : (zh ? "确认买入" : "Confirm Buy")}
                      </button>
                    </>
                  ) : (
                  <>
                  {/* Sell inputs */}
                  <div className="grid grid-cols-2 gap-2 mb-3">
                    <div>
                      <div className="text-[10px] text-gray-500 mb-1">{zh ? "卖出数量" : "Sell Qty"}</div>
                      <input className={inputCls} inputMode="decimal" value={closeQty} onChange={(e) => setCloseQty(e.target.value)} />
                    </div>
                    <div>
                      <div className="text-[10px] text-gray-500 mb-1">{zh ? "卖出价格" : "Sell Price"}</div>
                      <input className={inputCls} inputMode="decimal" value={closePrice} onChange={(e) => setClosePrice(e.target.value)} />
                    </div>
                  </div>

                  {!dilutedPartial && <label className="block mb-3 text-[10px] text-gray-500">
                    {zh ? "卖出手续费（选填）" : "Sale fees (optional)"}
                    <input className={inputCls} inputMode="decimal" placeholder="0"
                      value={closeFee} onChange={(e) => setCloseFee(e.target.value)} />
                  </label>}
                  {/* P&L preview */}
                  {closePnl && closePnl.qty > 0 && closePnl.sellPrice > 0 && (
                    <div className="mb-3 p-2 rounded bg-white dark:bg-gray-950 border border-gray-200 dark:border-gray-700">
                      <div className="flex justify-between text-xs mb-1">
                        <span className="text-gray-500">{zh ? "盈亏" : "P&L"} ({closePnl.currency})</span>
                        <span className={`font-mono font-semibold ${pnlColor(closePnl.pnl)}`}>{pnlSign(closePnl.pnl, 2)}</span>
                      </div>
                      <div className="flex justify-between text-xs">
                        <span className="text-gray-500">{zh ? "盈亏" : "P&L"} (¥)</span>
                        <span className={`font-mono font-semibold ${pnlColor(closePnl.pnlCny)}`}>{pnlSign(closePnl.pnlCny, 0)}</span>
                      </div>
                      {closePnl.qty < closeTarget.quantity && (
                        <div className="text-[10px] text-amber-600 mt-1">{zh ? `部分卖出 ${closePnl.qty}/${closeTarget.quantity}` : `Partial: ${closePnl.qty}/${closeTarget.quantity}`}</div>
                      )}
                    </div>
                  )}

                  {dilutedPartial && (
                    <div className="mb-3 p-2 rounded bg-blue-50 dark:bg-blue-900/20 border border-blue-200 dark:border-blue-800 space-y-2">
                      <div className="text-[11px] text-blue-800 dark:text-blue-200 leading-relaxed">
                        {zh
                          ? `「${closeTarget.broker}」是摊薄口径：本次减仓不记已实现盈亏，收益摊入剩余持仓成本（与券商一致），现金自动入账。`
                          : `"${closeTarget.broker}" uses diluted cost: no realized P&L is booked — the gain folds into the remaining cost (matching the broker) and cash is credited automatically.`}
                      </div>
                      <div className="grid grid-cols-2 gap-2">
                        <div>
                          <div className="text-[10px] text-gray-500 mb-1">{zh ? "手续费（选填，摊入成本）" : "Fees (optional, folds into cost)"}</div>
                          <input className={inputCls} inputMode="decimal" placeholder="0"
                            value={closeFee} onChange={(e) => setCloseFee(e.target.value)} />
                        </div>
                        <div>
                          <div className="text-[10px] text-gray-500 mb-1">{zh ? "新摊薄成本（可改为券商精确值）" : "New diluted cost (editable)"}</div>
                          <input className={inputCls} inputMode="decimal"
                            value={closeNewCost} onChange={(e) => setCloseNewCost(e.target.value)} />
                        </div>
                      </div>
                      {closePnl && closePnl.qty > 0 && closePnl.sellPrice > 0 && (
                        <div className="text-[10px] font-mono text-gray-500">
                          {zh ? "剩余" : "Remaining"} {fmtNum(closeTarget.quantity - closePnl.qty, 0)} · {zh ? "净回款" : "Net proceeds"} {(closePnl.qty * closePnl.sellPrice - (parseFloat(closeFee) || 0)).toFixed(2)} {closePnl.currency}
                        </div>
                      )}
                    </div>
                  )}

                  <button onClick={handleClose} disabled={saving || !closePnl || closePnl.qty <= 0 || closePnl.qty > closeTarget.quantity || closePnl.sellPrice <= 0}
                    className="w-full px-3 py-2 text-sm rounded bg-red-600 text-white hover:bg-red-700 disabled:opacity-50 font-medium">
                    {saving ? "..." : (zh
                      ? (dilutedPartial ? "摊薄减仓" : closePnl && closePnl.qty < closeTarget.quantity ? "部分卖出" : "确认平仓")
                      : (dilutedPartial ? "Diluted Reduce" : closePnl && closePnl.qty < closeTarget.quantity ? "Partial Sell" : "Close Position"))}
                  </button>
                  </>
                  )}
                </div>
              )}
            </>
          )}

          {/* ═══════ CASH & MARGIN TAB ═══════ */}
          {tab === "cash" && (
            <>
              {/* Cash balances — batch edit */}
              <div className="mb-4">
                <div className="text-[10px] text-gray-500 uppercase mb-2">{zh ? "现金余额" : "Cash Balances"}</div>
                <div className="border border-gray-200 dark:border-gray-800 rounded overflow-hidden mb-2">
                  {cashRows.map((r) => {
                    const key = `${r.account}|${r.currency}`;
                    const val = key in cashEdits ? cashEdits[key] : String(r.balance);
                    return (
                      <div key={key} className="flex items-center gap-2 px-2 py-1.5 border-b border-gray-100 dark:border-gray-800/50 last:border-b-0">
                        <span className="text-xs font-mono text-gray-600 dark:text-gray-300 w-16 truncate">{r.account}</span>
                        <span className="text-[10px] text-gray-400 w-8">{r.currency}</span>
                        <input className={`${inputCls} flex-1 text-right text-xs`} inputMode="decimal" value={val}
                          onChange={(e) => setCashEdits((prev) => ({ ...prev, [key]: e.target.value }))} />
                        <button onClick={async () => {
                          if (!confirm(zh ? `删除 ${r.account} ${r.currency}？` : `Delete ${r.account} ${r.currency}?`)) return;
                          try { await deleteCash(r.account, r.currency); onRefresh(); } catch { setMsg("❌ Error"); }
                        }} className="text-red-300 hover:text-red-500 text-xs shrink-0">✕</button>
                      </div>
                    );
                  })}
                  {cashRows.length === 0 && <div className="text-center text-gray-400 text-xs py-3">{zh ? "暂无现金账户" : "No cash accounts"}</div>}
                </div>
                {/* Add new cash row */}
                <div className="flex gap-2 mb-2">
                  <select className={`${inputCls} flex-1`} value={newCashAccount} onChange={(e) => setNewCashAccount(e.target.value)}>
                    <option value="">{zh ? "— 选择账户 —" : "— Select account —"}</option>
                    {acctSettings.map((s) => <option key={s.broker} value={s.broker}>{s.broker}</option>)}
                    <option value="__other__">{zh ? "其他（银行/在途等）" : "Other (bank, etc.)"}</option>
                  </select>
                  <select className={inputCls} style={{ width: 70 }} value={newCashCurrency} onChange={(e) => setNewCashCurrency(e.target.value)}>
                    {["CNY", "HKD", "USD", "JPY"].map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                  <button onClick={handleAddCashAccount} disabled={!newCashAccount || (newCashAccount === "__other__" && !newCashCustomName.trim())} className="px-3 py-1.5 text-sm rounded bg-gray-200 dark:bg-gray-800 hover:bg-gray-300 dark:hover:bg-gray-700 disabled:opacity-50">+</button>
                </div>
                {newCashAccount === "__other__" && (
                  <input className={`${inputCls} mb-2`} placeholder={zh ? "输入账户名称" : "Account name"} value={newCashCustomName} onChange={(e) => setNewCashCustomName(e.target.value)} />
                )}
                <div className="text-[10px] text-gray-400 leading-relaxed mb-1.5">
                  {zh
                    ? "改余额 = 修正（分红、结算、费用等，计入收益）。入金/出金请用「账户设置 → 记录资金流」，否则净值(TWR)曲线会失真。"
                    : "Edits here = corrections (dividends, settlement, fees — counted as returns). For deposits/withdrawals use Settings → Record Flow, or the TWR curve will drift."}
                </div>
                <button onClick={handleCashSaveAll} disabled={saving || Object.keys(cashEdits).length === 0} className="w-full px-3 py-1.5 text-sm rounded bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 mb-2">
                  {saving ? "..." : (zh ? "保存现金" : "Save Cash")}
                </button>
              </div>

              {/* Leverage — in-house margin is a negative cash balance now
                  (IBKR-style); only off-exchange leverage needs its own entry */}
              <div>
                <div className="text-[10px] text-gray-500 uppercase mb-2">{zh ? "杠杆" : "Leverage"}</div>
                <div className="text-[10px] text-gray-400 leading-relaxed mb-2">
                  {zh
                    ? "场内融资直接记为对应账户的负现金余额（如盈透融资 $10万 → USD 现金填 -100000），自动计入杠杆。"
                    : "In-house margin = a negative cash balance on the account (e.g. IBKR loan $100k → USD cash -100000); it counts as leverage automatically."}
                </div>

                {/* Off-exchange leverage */}
                <div className="mb-3 p-2 rounded bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800">
                  <div className="text-[10px] text-gray-400 mb-1.5">{zh ? "场外杠杆 (影响 Capital)" : "Off-exchange Leverage (affects Capital)"}</div>
                  {["CNY"].map((cur) => {
                    const key = `off_exchange|${cur}`;
                    const existing = marginData.find((m) => m.category === "off_exchange" && m.currency === cur);
                    const val = key in marginEdits ? marginEdits[key] : String(existing?.amount || 0);
                    return (
                      <div key={key} className="flex items-center gap-1">
                        <span className="text-[10px] text-gray-400 w-8">{cur}</span>
                        <input className={`${inputCls} flex-1 text-right text-xs`} inputMode="decimal" value={val}
                          onChange={(e) => setMarginEdits((prev) => ({ ...prev, [key]: e.target.value }))} />
                      </div>
                    );
                  })}
                </div>

                <button onClick={handleMarginSaveAll} disabled={saving || Object.keys(marginEdits).length === 0} className="w-full px-3 py-1.5 text-sm rounded bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">
                  {saving ? "..." : (zh ? "保存杠杆" : "Save Margin")}
                </button>
              </div>
            </>
          )}

          {/* ═══════ SETTINGS TAB ═══════ */}
          {tab === "flows" && (
            <div className="px-4 pb-4 space-y-2">
              <div className="text-[10px] text-gray-400 leading-relaxed bg-white dark:bg-gray-950 rounded px-2 py-1 border border-gray-200 dark:border-gray-800">
                {zh
                  ? "入金/出金流水：净值(TWR)按流水日期折算份额。金额填人民币真实成本（外币入金 = 购汇实际花费；出金 = 结汇实际所得）。股息、利息不记这里——直接改现金余额。"
                  : "Deposit/withdrawal ledger: TWR converts flows into units at the flow date. Enter the true CNY cost (FX deposits = actual RMB spent; withdrawals = actual RMB received). Dividends/interest don't go here — edit cash directly."}
              </div>
              <div>
                <div className="text-[10px] text-gray-400 mb-0.5">{zh ? "账户" : "Account"}</div>
                <select className={inputCls} value={flowBroker} onChange={(e) => setFlowBroker(e.target.value)}>
                  <option value="">{zh ? "选择账户…" : "Select account…"}</option>
                  {Array.from(new Set([
                    ...acctSettings.map((s) => s.broker),
                    ...(data?.cash || []).map((c) => c.account),
                  ])).map((b) => <option key={b} value={b}>{b}</option>)}
                </select>
              </div>
              <div>
                <div className="text-[10px] text-gray-400 mb-0.5">{zh ? "金额 (人民币)" : "Amount (CNY)"}</div>
                <input className={inputCls} inputMode="decimal" placeholder={zh ? "例如：50000" : "e.g. 50000"}
                  value={acctDeposit} onChange={(e) => setAcctDeposit(e.target.value)} />
              </div>
              {flowCurrency !== "CNY" && (
                <div>
                  <div className="text-[10px] text-gray-400 mb-0.5">{zh ? "汇率（购汇/结汇价）" : "FX rate"}</div>
                  <input className={inputCls} inputMode="decimal" placeholder={zh ? "例如：7.10" : "e.g. 7.10"}
                    value={acctFx} onChange={(e) => setAcctFx(e.target.value)} />
                </div>
              )}
              <FlowFields zh={zh} inputCls={inputCls}
                flowDirection={flowDirection} setFlowDirection={setFlowDirection}
                flowCurrency={flowCurrency} setFlowCurrency={c => { setFlowCurrency(c); setAcctFx(c === "CNY" ? "1" : ""); }}
                flowUpdateCash={flowUpdateCash} setFlowUpdateCash={setFlowUpdateCash}
                depositDate={depositDate} setDepositDate={setDepositDate}
                depositNotes={depositNotes} setDepositNotes={setDepositNotes}
                amountCny={acctDeposit} fxRate={acctFx} />
              <button disabled={saving || !flowBroker || !parseFloat(acctDeposit)}
                onClick={async () => {
                  setSaving(true);
                  try {
                    if (await submitFlow(flowBroker)) {
                      setAcctDeposit(""); setDepositDate(""); setDepositNotes("");
                      setFlowHistory(await getAllFlows());
                      onRefresh(); setMsg("✅ Saved");
                    }
                  } catch { setMsg("❌ Error"); } finally { setSaving(false); }
                }}
                className="w-full px-3 py-1.5 text-sm rounded bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">
                {saving ? "..." : (zh ? "记录资金流" : "Record Flow")}
              </button>

              {/* Flow history — all accounts, newest first */}
              <div className="border-t border-gray-200 dark:border-gray-800 pt-2 mt-1">
                <div className="text-[10px] font-medium text-gray-500 mb-1">{zh ? "流水历史" : "History"}</div>
                {flowHistory.length === 0 ? (
                  <div className="text-[10px] text-gray-400">{zh ? "暂无记录" : "No records yet"}</div>
                ) : (
                  <div className="space-y-1 max-h-64 overflow-y-auto">
                    {flowHistory.map((r) => (
                      <div key={r.id} className="flex items-center gap-2 text-[11px] py-1 border-b border-gray-100 dark:border-gray-900">
                        <span className="text-gray-400 font-mono shrink-0">{r.deposit_date || r.created_at.slice(0, 10)}</span>
                        <span className="text-gray-600 dark:text-gray-300 shrink-0">{r.broker}</span>
                        <span className={`font-mono font-medium flex-1 text-right ${r.amount_cny >= 0 ? "text-green-600 dark:text-green-400" : "text-red-600 dark:text-red-400"}`}>
                          {r.amount_cny >= 0 ? "+" : ""}¥{formatNumber(r.amount_cny)}
                          {r.currency && r.currency !== "CNY" && r.amount != null && (
                            <span className="text-gray-400 font-normal ml-1">({r.amount >= 0 ? "+" : ""}{r.amount.toFixed(0)} {r.currency})</span>
                          )}
                        </span>
                        {r.notes && <span className="text-gray-400 truncate max-w-[80px]" title={r.notes}>{r.notes}</span>}
                        <button className="text-gray-300 hover:text-red-500 shrink-0" title={zh ? "删除" : "Delete"}
                          onClick={async () => {
                            if (!confirm(zh ? `删除这笔流水？\n未折算份额的流水会连同已联动的现金一起撤销。` : "Delete this flow?\nIf it hasn't been unitized yet, the linked cash is reversed with it.")) return;
                            await removeFlow(r.id);
                          }}>✕</button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {tab === "settings" && (
            <>
              <div className="text-[10px] text-gray-400 mb-3 leading-relaxed space-y-1.5">
                <p>{zh
                  ? "💰 本金（Capital）= 期初冻结值 + 累计净入金流水，全组合统一自动计算，无需按账户配置。"
                  : "💰 Capital = frozen opening value + net recorded flows — unified across the portfolio, no per-account setup."}</p>
                <p>{zh
                  ? "ℹ️ 所有账户都需要在此注册。新增持仓时，账户选项来自此列表。"
                  : "ℹ️ All accounts must be registered here. The account dropdown in Positions tab is sourced from this list."}</p>
                <p>
                  <a href="/portfolio/guide" target="_blank" rel="noopener" className="text-blue-500 hover:underline">
                    {zh ? "📖 完整规则见记账指南（净值、本金、资金流、成本口径）" : "📖 Full rules in the accounting guide"}
                  </a>
                </p>
              </div>

              {/* Existing settings */}
              {acctSettings.length > 0 && (
                <div className="mb-3 border border-gray-200 dark:border-gray-800 rounded overflow-hidden">
                  {[...acctSettings].sort((a, b) => {
                    if (a.capital_mode !== b.capital_mode) return a.capital_mode === "deposit" ? -1 : 1;
                    return a.broker.localeCompare(b.broker, "zh");
                  }).map((s) => (
                    <div key={s.broker} className="border-b border-gray-100 dark:border-gray-800/50 last:border-b-0">
                      <div className="flex items-center justify-between px-2 py-1.5 text-xs font-mono">
                        <div className="flex-1">
                          <span className="font-medium">{s.broker}</span>
                          <span className={`ml-2 px-1.5 py-0.5 rounded text-[9px] font-semibold ${s.capital_mode === "deposit" ? "bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-400" : "bg-gray-100 text-gray-500 dark:bg-gray-800 dark:text-gray-400"}`}
                            title={zh ? "本金口径：入金总额 or 持仓成本" : "Capital basis: deposit total or position cost"}>
                            {s.capital_mode === "deposit" ? (zh ? "入金" : "Deposit") : (zh ? "成本" : "Cost")}
                          </span>
                          <span className={`ml-1 px-1.5 py-0.5 rounded text-[9px] font-semibold ${s.cost_method === "average" ? "bg-indigo-100 text-indigo-700 dark:bg-indigo-900/30 dark:text-indigo-400" : "bg-transparent text-gray-400 border border-gray-200 dark:border-gray-700"}`}
                            title={zh ? "个股成本口径：部分卖出后成本是否变动" : "Per-stock cost basis on partial sell"}>
                            {s.cost_method === "average" ? (zh ? "平均" : "Avg") : (zh ? "摊薄" : "Diluted")}
                          </span>
                          {s.capital_mode === "deposit" && s.deposit_cny > 0 && <span className="ml-2 text-gray-400">¥{formatNumber(s.deposit_cny, 0)}</span>}
                          {s.capital_mode === "deposit" && s.deposit_fx > 1 && <span className="ml-1 text-gray-400 text-[10px]">@{s.deposit_fx}</span>}
                        </div>
                        <div className="flex gap-1 ml-2">
                          {s.capital_mode === "deposit" && (
                            <button onClick={async () => {
                              if (expandedBroker === s.broker) { setExpandedBroker(null); return; }
                              setExpandedBroker(s.broker);
                              try { setDepositHistory(await getDepositHistory(s.broker)); } catch { setDepositHistory([]); }
                            }} className="text-gray-400 hover:text-gray-600 text-[10px]">{expandedBroker === s.broker ? "▼" : "▶"}</button>
                          )}
                          <button onClick={() => { setAcctBroker(s.broker); setAcctMode(s.capital_mode as "cost" | "deposit"); setAcctCostMethod((s.cost_method as "diluted" | "average") || "diluted"); setAcctHkConnect(!!s.hk_connect); setAcctDeposit(s.deposit_cny > 0 ? String(s.deposit_cny) : ""); setAcctFx(String(s.deposit_fx)); }} className="text-blue-500 hover:text-blue-700">✎</button>
                          <button onClick={() => handleAcctDelete(s.broker)} className="text-red-400 hover:text-red-600">✕</button>
                        </div>
                      </div>
                      {/* Expanded deposit history */}
                      {expandedBroker === s.broker && (
                        <div className="px-2 pb-2">
                          {depositHistory.length === 0 ? (
                            <div className="text-[10px] text-gray-400 py-1">{zh ? "暂无入金记录。可点击下方「追加入金」添加。" : "No deposit records. Use 'Add Deposit' below to add."}</div>
                          ) : (
                            <div className="space-y-1">
                              {depositHistory.map((d) => (
                                <div key={d.id} className="flex items-center justify-between text-[10px] font-mono bg-gray-50 dark:bg-gray-900 rounded px-2 py-1">
                                  <div className="flex-1">
                                    <span className="text-gray-600 dark:text-gray-300">¥{formatNumber(d.amount_cny, 0)}</span>
                                    {d.fx_rate > 1 && <span className="ml-1 text-gray-400">@{d.fx_rate}</span>}
                                    {d.deposit_date && <span className="ml-2 text-gray-400">{d.deposit_date}</span>}
                                    {d.notes && <span className="ml-1 text-gray-400">({d.notes})</span>}
                                  </div>
                                  <button onClick={async () => {
                                    if (!confirm(zh ? "确认删除此入金记录？\n未折算份额的流水会连同已联动的现金一起撤销。" : "Delete this deposit record?\nIf it hasn't been unitized yet, the linked cash is reversed with it.")) return;
                                    await removeFlow(d.id, async () => {
                                      setDepositHistory(await getDepositHistory(s.broker));
                                      setAcctSettings(await getAccountSettings());
                                    });
                                  }} className="text-red-400 hover:text-red-600 ml-1">✕</button>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {/* Merge panel — shown when user tries to delete an account with data */}
              {mergeSource && (
                <div className="mb-3 p-3 rounded-lg bg-orange-50 dark:bg-orange-900/20 border border-orange-200 dark:border-orange-800 space-y-2">
                  <div className="text-xs font-medium text-orange-800 dark:text-orange-200">
                    🔀 {zh ? `合并「${mergeSource}」到：` : `Merge "${mergeSource}" into:`}
                  </div>
                  <div className="flex gap-2">
                    <select className={`${inputCls} flex-1`} value={mergeTarget} onChange={(e) => setMergeTarget(e.target.value)}>
                      <option value="">{zh ? "— 选择目标账户 —" : "— Select target —"}</option>
                      {knownAccounts.filter((n) => n !== mergeSource).map((n) => (
                        <option key={n} value={n}>{n}</option>
                      ))}
                    </select>
                    <button onClick={handleMerge} disabled={!mergeTarget}
                      className="px-3 py-1 text-xs bg-orange-600 text-white rounded hover:bg-orange-700 disabled:opacity-50 disabled:cursor-not-allowed">
                      {zh ? "合并" : "Merge"}
                    </button>
                    <button onClick={() => setMergeSource(null)}
                      className="px-2 py-1 text-xs text-gray-500 hover:text-gray-700">
                      {zh ? "取消" : "Cancel"}
                    </button>
                  </div>
                  <p className="text-[10px] text-orange-600 dark:text-orange-400">
                    {zh
                      ? "合并后，所有持仓、平仓记录、入金记录和现金余额将转移到目标账户。"
                      : "All positions, closed trades, deposits and cash will be moved to the target account."}
                  </p>
                </div>
              )}

              {/* Add/Edit form */}
              <div className="p-3 rounded-lg bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-800 space-y-2">
                {!isNewAcct ? (
                  /* ── Select existing account ── */
                  <div className="flex gap-2">
                    <select className={`${inputCls} flex-1`} value={acctBroker} onChange={(e) => {
                      const name = e.target.value;
                      setAcctBroker(name);
                      const existing = acctSettings.find((s) => s.broker === name);
                      if (existing) {
                        setAcctMode(existing.capital_mode as "cost" | "deposit");
                        setAcctCostMethod((existing.cost_method as "diluted" | "average") || "diluted");
                        setAcctHkConnect(!!existing.hk_connect);
                        setAcctDeposit(existing.deposit_cny > 0 ? String(existing.deposit_cny) : "");
                        setAcctFx(String(existing.deposit_fx));
                      } else {
                        setAcctMode("cost"); setAcctCostMethod("diluted"); setAcctHkConnect(false); setAcctDeposit(""); setAcctFx("1.0");
                      }
                    }}>
                      <option value="">{zh ? "— 选择账户 —" : "— Select account —"}</option>
                      {knownAccounts.map((n) => {
                        const s = acctSettings.find((st) => st.broker === n);
                        const capTag = s ? (s.capital_mode === "deposit" ? (zh ? "入金" : "Deposit") : (zh ? "成本" : "Cost")) : "";
                        const cmTag = s?.cost_method === "average" ? (zh ? "·平均" : "·Avg") : "";
                        const tag = s ? ` [${capTag}${cmTag}]` : "";
                        return <option key={n} value={n}>{n}{tag}</option>;
                      })}
                    </select>
                    <button onClick={() => { setIsNewAcct(true); setAcctBroker(""); setAcctMode("cost"); setAcctCostMethod("diluted"); setAcctHkConnect(false); setAcctDeposit(""); setAcctFx("1.0"); }}
                      className="px-2 py-1.5 text-sm rounded border border-gray-300 dark:border-gray-700 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800 whitespace-nowrap">
                      {zh ? "➕ 新增" : "➕ New"}
                    </button>
                  </div>
                ) : (
                  /* ── New account name input ── */
                  <div className="flex gap-2">
                    <input className={`${inputCls} flex-1`} placeholder={zh ? "输入账户名称" : "Enter account name"} autoFocus
                      value={newAcctName} onChange={(e) => setNewAcctName(e.target.value)} />
                    <button onClick={() => { setIsNewAcct(false); setNewAcctName(""); }}
                      className="px-2 py-1.5 text-xs text-gray-400 hover:text-gray-600">✕</button>
                  </div>
                )}

                {(!isNewAcct ? !!acctBroker : !!newAcctName.trim()) && (
                  <div className="space-y-1.5">
                    <div className="flex gap-2 items-center">
                      <span className="text-[10px] text-gray-400 whitespace-nowrap">{zh ? "成本口径" : "Cost basis"}</span>
                      <select className={inputCls} style={{ width: 130 }} value={acctCostMethod}
                        onChange={(e) => setAcctCostMethod(e.target.value as "diluted" | "average")}>
                        <option value="diluted">{zh ? "摊薄成本" : "Diluted"}</option>
                        <option value="average">{zh ? "平均成本 (盈透)" : "Average (IBKR)"}</option>
                      </select>
                    </div>
                    <div className="text-[10px] text-gray-400 leading-relaxed bg-white dark:bg-gray-950 rounded px-2 py-1 border border-gray-200 dark:border-gray-800">
                      {acctCostMethod === "average"
                        ? (zh
                          ? "平均成本：部分卖出后持仓成本不变（盈透口径）。请用「部分卖出」标签页减仓——它会记录已实现盈亏、成本保持不变。不要用「编辑」手动改成本。"
                          : "Average: cost stays unchanged on partial sell (IBKR). Reduce positions via the \"Close\" tab — it books realized P&L and keeps cost intact. Don't hand-edit the cost.")
                        : (zh
                          ? "摊薄成本：券商在部分卖出后自动下调持仓成本（国内券商、富途）。减仓推荐走「平仓」页——自动计算新摊薄成本并入账现金；也可用「编辑」照抄券商数字。"
                          : "Diluted: broker lowers the cost on partial sell (Chinese brokers, Futu). Reduce via the Close tab — it computes the new diluted cost and books the cash; or hand-copy the broker's numbers via Edit.")}
                    </div>
                    <label className="flex items-center gap-1.5 text-[10px] text-gray-500 cursor-pointer">
                      <input type="checkbox" checked={acctHkConnect} onChange={(e) => setAcctHkConnect(e.target.checked)} />
                      {zh ? "港股通账户（港股卖出回款按汇率折人民币）" : "HK Connect account (HK sale proceeds settle in CNY)"}
                    </label>
                  </div>
                )}
                {acctMode === "deposit" && (
                  <div className="text-[10px] text-gray-400 leading-relaxed bg-white dark:bg-gray-950 rounded px-2 py-1 border border-gray-200 dark:border-gray-800">
                    {zh
                      ? "本金已统一为「期初冻结值 + 资金流水」自动计算，入金总额字段仅作历史记录，不再影响本金。日常入金/出金请到「资金流」标签页记录。"
                      : "Capital is now frozen opening value + recorded flows. The deposit-total field is historical metadata only. Use the Flows tab for day-to-day flows."}
                  </div>
                )}
                <button onClick={handleAcctSave} disabled={saving || (isNewAcct ? !newAcctName.trim() : !acctBroker)}
                  className="w-full px-3 py-1.5 text-sm rounded bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">
                  {saving ? "..." : (zh ? "保存" : "Save")}
                </button>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
