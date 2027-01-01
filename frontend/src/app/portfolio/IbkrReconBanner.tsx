"use client";

import { useState } from "react";
import { applyIbkrRecon, clearIbkrReconIgnores, getIbkrRecon, ignoreIbkrRecon,
  type IbkrRecon, type IbkrReconDiff, type ReconItem } from "@/lib/api";

const RECON_AUTO_KINDS = ["cash", "missing_tracker", "qty", "missing_ibkr"];

const reconBtnLabel = (kind: string, zh: boolean) =>
  kind === "missing_tracker" ? (zh ? "建仓入账" : "Add position")
    : kind === "missing_ibkr" ? (zh ? "清仓入账" : "Book close")
    : kind === "qty" ? (zh ? "同步买卖" : "Sync trade")
    : zh ? "对齐" : "Apply";

function reconReason(code: string, zh: boolean) {
  const messages: Record<string, [string,string]> = {
    batch_rollback: ["同批其他项目未通过核对，整批未写入。", "Another item failed. No changes were saved."],
    invalid_fills: ["请核对成交日、买卖方向和手续费币种。", "Check fill dates, direction and fee currency."],
    newer_activity: ["账本已有报表日之后的变动，请等待新报表。", "Newer activity exists. Wait for a new report."],
    missing_fx: ["汇率不可用，未入账。", "Missing FX. No sale posted."],
    no_trade_details: ["有效成交股数与持仓差额不符，请核对成交日期和报表范围。", "Fill quantities do not match the change. Check trade dates and the statement period."],
    stale_diff: ["差异已变化，请刷新核对。", "The difference changed. Refresh and review."],
    confirm_cost: ["请单独核对这笔持仓成本。", "Review this position's cost separately."],
    no_statement: ["未取得对应报表，请刷新后核对账户。", "Statement unavailable. Refresh and check the account."],
    multiple_trade_years: ["成交跨年，请按年度分开核对。", "Review fills by year."],
    not_found: ["未找到对应记录。", "Matching record not found."],
    already_exists: ["持仓已存在，请刷新。", "Position already exists. Refresh."],
    ambiguous_accounts: ["存在多条同代码持仓或多个账户，请先核对归属。", "Multiple matching rows or accounts. Check the broker."],
    cached_statement: ["当前使用备用报表，请等待新报表。", "Wait for a fresh statement."],
    currency_mismatch: ["币种不一致，请核对持仓和成交币种。", "Position and execution currencies differ."],
  };
  return messages[code]?.[zh ? 0 : 1] ?? (zh ? "请核对报表和持仓。" : "Review the statement and position.");
}

function BuyReview({ d, recon, zh, busy, apply }: {
  d: IbkrReconDiff; recon: IbkrRecon; zh: boolean; busy: boolean;
  apply: (items: ReconItem[], key: string) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [input, setInput] = useState("");
  const b = d.buy_check;
  if (!b || d.tracker == null || d.ibkr == null) return null;
  const before = d.tracker, after = d.ibkr;
  const average = Number(input.trim());
  const valid = /^\d+(?:\.\d+)?$/.test(input.trim()) && average > 0 && Number.isFinite(average);
  const allow = b.block === "no_trade_details" && !recon.stale && recon.revision && recon.account && recon.account !== "?" && recon.report_date;
  const submit = async () => {
    if (!valid || !allow || busy) return;
    const details = d.ticker + " · " + b.broker + " · " + recon.report_date + "\n" +
      before + " → " + after + " · " + b.currency + " " + b.cost + " → " + average;
    if (!confirm(details + "\n" + (zh ? "确认差额全部来自加仓，所填是加仓后整笔持仓的每股均价？只改持仓，现金不变。" :
      "Confirm this is a buy and the price is the new average for the entire position. Cash stays unchanged."))) return;
    await apply([{kind: "qty", ticker: d.ticker, confirmed_add: {
      before, after, average, cost: b.cost, broker: b.broker, currency: b.currency,
      account: recon.account, report_date: recon.report_date
    }}], "review:" + d.ticker);
    setEditing(false); setInput("");
  };
  return <div className="basis-full my-1 text-xs leading-5">
    <span className="font-mono">{zh ? "新增股数 " : "Increase "}{b.gap} · {zh ? "报表有效买入 " : "Buy fills "}{b.covered}</span>
    {b.new_cost != null && <span className="ml-2 font-mono">
      {zh ? "含手续费均价" : "Avg incl. fees"} {b.currency} {b.cost} → {Number(b.new_cost.toFixed(6))}
    </span>}
    {b.block && <span className="ml-2">{reconReason(b.block, zh)}</span>}
    {allow && !editing && <button type="button" className="ml-2 underline" disabled={busy} onClick={() => setEditing(true)}>
      {zh ? "核对加仓后均价" : "Review average"}</button>}
    {allow && editing && <div className="mt-2 p-3 rounded-lg border border-amber-300 space-y-2">
      <div>{zh ? "仅用于确认的加仓。按报表日填写该账户全部持股的买入后平均成本。现金单独核对。" :
        "For confirmed buys only. Use the whole position’s average cost as of the statement date. Reconcile cash separately."}</div>
      <label className="flex gap-2 flex-wrap items-center">{zh ? "新平均成本" : "New average cost"} ({b.currency})
        <input inputMode="decimal" autoComplete="off" value={input} disabled={busy} onChange={e => setInput(e.target.value)}
          className="border rounded bg-white dark:bg-gray-900 px-2 py-1 w-32 font-mono" />
      </label>
      <div className="flex gap-3">
        <button type="button" disabled={busy || !valid} onClick={submit} className="px-2 py-1 rounded bg-blue-600 text-white disabled:opacity-50">
          {zh ? "只更新持仓" : "Update position only"}</button>
        <button type="button" disabled={busy} onClick={() => { setInput(""); setEditing(false); }}>{zh ? "取消" : "Cancel"}</button>
      </div>
    </div>}
  </div>;
}

export function IbkrReconBanner({ recon, locale, onApplied }: {
  recon: IbkrRecon; locale: string;
  onApplied: (next: Partial<IbkrRecon> | null) => void;
}) {
  const zh = locale === "zh";
  const [open, setOpen] = useState(() => !!recon.diffs?.length);
  const [busy, setBusy] = useState<string | null>(null); // "kind:ticker" or "all"
  const [applyError, setApplyError] = useState<string | null>(null);
  const ignoredCount = recon.ignored || 0;
  const costNotes = recon.cost_notes || [];
  const clearAndRefresh = async () => {
    try {
      await clearIbkrReconIgnores();
      const next = await getIbkrRecon().catch(() => null);
      onApplied(next || {unavailable: true, reason: "api_error"});
    } catch { /* ignore */ }
  };
  if (recon.unavailable) {
    const messages: Record<string, [string, string]> = {
      account_map: ["报表账户与当前组合不匹配，请核对 IBKR_FLEX_MAP。", "Check IBKR_FLEX_MAP for this portfolio."],
      cooldown: ["上次取报失败，正在等待 15 分钟冷却期结束。稍后刷新。", "A previous request failed. Refresh after the 15-minute cooldown."],
      fetch_error: ["读取报表失败。", "Statement retrieval failed."],
      network: ["连接异常，原因待核实。", "Connection failed."],
      dns: ["域名解析失败。", "DNS lookup failed."],
      timeout: ["网络请求超时。", "Request timed out."],
      certificate: ["无法验证服务器证书。", "Certificate verification failed."],
      tls: ["TLS 连接失败。", "TLS connection failed."],
      refused: ["连接被拒绝。", "Connection refused."],
      reset: ["连接被重置。", "Connection reset."],
      send_failed: ["报表请求未获受理。", "Flex did not accept the request."],
      not_ready: ["报表尚未生成。", "The statement was not ready."],
      empty_report: ["报表不含可用账户。", "No usable accounts in the statement."],
      invalid_report: ["报表格式异常。", "Could not parse the statement."],
      local_error: ["本地账本比对失败，请检查后端。", "Local reconciliation failed. Check the backend."],
      switched: ["组合已切换，请刷新后重试。", "Portfolio changed. Refresh to retry."],
      api_error: ["对账接口未正常响应。", "The reconciliation API did not respond successfully."],
    };
    const cooling = recon.reason === "cooldown";
    const tag = (cooling ? recon.previous_reason : recon.reason) || recon.reason || "";
    const retryAt = recon.retry_at ? new Date(recon.retry_at * 1000) : null;
    const clock = retryAt && Number.isFinite(retryAt.getTime())
      ? new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Shanghai", hourCycle: "h23", hour: "2-digit", minute: "2-digit", second: "2-digit"}).format(retryAt)
      : null;
    const retry = clock
      ? (zh ? "北京时间 " + clock + " 后可刷新重试。" : "Refresh after " + clock + " Beijing time.")
      : (cooling && recon.previous_reason ? (zh ? "请在上次失败 15 分钟后刷新。" : "Refresh 15 minutes after the last failure.") : "");
    const match = tag === "send_failed" ? null : /^(send|report)_(.+)$/.exec(tag);
    const phase = !match ? "" : match[1] === "send" ? (zh ? "申请报表 · " : "SendRequest · ") : (zh ? "下载报表 · " : "GetStatement · ");
    const issue = match?.[2] || tag;
    const code = /^flex_([0-9]{3,5})$/.exec(issue)?.[1];
    const http = /^http_([0-9]{3})$/.exec(issue)?.[1];
    const reason = phase + (code ? "IBKR Flex " + code : http ? "HTTP " + http :
      messages[issue]?.[zh ? 0 : 1] ?? (zh ? "未取得可用报表，原因待核实。" : "No usable statement. Cause unknown."));
    return <div role="status" className="mb-3 px-4 py-1.5 text-xs text-amber-700 dark:text-amber-400">
      {zh ? "盈透对账暂不可用 · " : "IBKR reconciliation unavailable · "}
      {cooling && recon.previous_reason && (zh ? "上次失败 · " : "Last failure · ")}
      {!(tag === "cooldown" && clock) && reason}
      {retry && <span className="ml-1">{retry}</span>}
    </div>;
  }
  const readOnly = recon.stale || !recon.revision;
  const reason = recon.statement_status === "fallback" ? (zh ? "备用报表" : "backup statement")
    : recon.statement_status === "prior_year" ? (zh ? "往年报表" : "prior year")
    : recon.statement_status === "invalid_date" ? (zh ? "报表日期异常" : "invalid statement date")
    : (zh ? "报表未验证" : "unverified statement");
  const staleNote = readOnly ? (zh ? `，${reason}，仅供核对` : `, ${reason}, review only`)
    : recon.statement_status === "earlier"
      ? (zh ? "，较早报表，请核对后应用" : ", earlier statement, review before applying") : "";
  if (!recon.diffs) return null;
  const autoDiffs = readOnly ? [] : recon.diffs.filter((d) => !d.buy_check?.block && RECON_AUTO_KINDS.includes(d.kind));

  const refresh = async () => {
    const next = await getIbkrRecon().catch(() => null);
    onApplied(next || {unavailable: true, reason: "api_error"});
  };

  const apply = async (items: ReconItem[], busyKey: string) => {
    setBusy(busyKey); setApplyError(null);
    try {
      const res = await applyIbkrRecon(items, recon.revision);
      if (res.skipped?.length) {
        setApplyError(res.skipped.map(s => s.ticker + " · " + reconReason(s.reason, zh) + " (" + s.reason + ")").join(" / "));
      }
      await refresh();
    } catch (e: unknown) {
      setApplyError(e instanceof Error ? e.message : zh ? "应用失败" : "Apply failed");
    } finally { setBusy(null); }
  };

  const ignore = async (items: { kind: string; ticker: string }[], busyKey: string) => {
    setBusy(busyKey); setApplyError(null);
    try {
      const res = await ignoreIbkrRecon(items, recon.revision);
      if (res.skipped?.length) {
        setApplyError(res.skipped.map(s => s.ticker + " · " + reconReason(s.reason, zh)).join(" / "));
      }
      await refresh();
    } catch (e: unknown) {
      setApplyError(e instanceof Error ? e.message : zh ? "忽略失败" : "Ignore failed");
    } finally { setBusy(null); }
  };

  const notes = costNotes.length > 0 && (
    <div className="py-1 space-y-1 text-gray-600 dark:text-gray-300">
      <div className="text-xs">
        {zh ? "Flex 报表成本可能与 TWS 均价不同。成本差异不参与一键应用。" :
          "Flex cost may differ from TWS average price. Apply all excludes cost-basis notes."}
      </div>
      {costNotes.map(d => (
        <div key={d.ticker} className="flex flex-wrap items-center gap-x-2">
          <span className="font-mono">{d.ticker} · {d.currency} · Tracker {d.tracker} · Flex {d.ibkr}</span>
          {!readOnly && d.can_confirm_cost && (
            <button type="button" disabled={busy !== null} className="underline disabled:opacity-50"
              onClick={() => {
                if (d.ibkr == null || busy !== null) return;
                const title = `${d.ticker} · ${recon.report_date} · ${d.currency} ${d.tracker} → ${d.ibkr}`;
                const question = zh
                  ? "确认用 Flex 每股成本替换该持仓均价？这会影响浮盈和未来卖出盈亏。股数和现金不变。"
                  : "Replace this position’s average cost with the Flex price? This affects unrealized and future realized P&L. Shares and cash stay unchanged.";
                if (confirm(title + "\n" + question)) {
                  void apply([{kind: "cost", ticker: d.ticker, confirmed_cost: d.ibkr}], "cost:" + d.ticker);
                }
              }}>
              {zh ? "核对成本" : "Review cost"}
            </button>
          )}
        </div>
      ))}
    </div>
  );

  if (recon.diffs.length === 0) {
    // reconciled — quiet line; cost-basis convention gaps expandable
    return (
      <div className="mb-3 px-4 py-1.5 text-xs text-gray-400">
        <div className="flex items-center gap-2">
          <span>✓</span>
          <span>
            {zh
              ? `${readOnly ? "盈透只读核对" : "盈透对账一致"}（报表日 ${recon.report_date}${staleNote}${ignoredCount ? `，${ignoredCount} 项已忽略` : ""}${costNotes.length ? `，${costNotes.length} 项成本口径差异` : ""}）`
              : `${readOnly ? "IBKR review" : "IBKR reconciled"} (${recon.report_date}${staleNote}${ignoredCount ? `, ${ignoredCount} ignored` : ""}${costNotes.length ? `, ${costNotes.length} cost-basis notes` : ""})`}
          </span>
          {costNotes.length > 0 && (
            <button onClick={() => setOpen(!open)} className="underline hover:text-gray-600">{open ? (zh ? "收起" : "hide") : (zh ? "查看" : "view")}</button>
          )}
          {ignoredCount > 0 && (
            <button disabled={readOnly} onClick={clearAndRefresh} className="underline hover:text-gray-600">{zh ? "恢复已忽略项" : "unhide ignored"}</button>
          )}
        </div>
        {open && <div className="mt-1 pl-6">{notes}</div>}
        {applyError && <div role="status" className="pt-1 text-red-600">{applyError}</div>}
      </div>
    );
  }
  return (
    <div className="mb-3 rounded-lg border border-amber-300 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20 px-4 py-2 text-sm">
      <button onClick={() => setOpen(!open)} className="w-full text-left flex items-center gap-2">
        <span>🔄</span>
        <span className="text-amber-800 dark:text-amber-300 font-medium">
          {zh
            ? `盈透对账 · ${recon.diffs.length} 项差异待确认（报表日 ${recon.report_date}${staleNote}）`
            : `IBKR recon · ${recon.diffs.length} difference(s), statement ${recon.report_date}${staleNote}`}
        </span>
        <span className="ml-auto text-amber-600 dark:text-amber-400 text-xs">{open ? (zh ? "收起 ▲" : "Hide ▲") : (zh ? "查看 ▼" : "View ▼")}</span>
      </button>
      {open && (
        <div className="mt-2 space-y-1 text-xs text-amber-900 dark:text-amber-200">
          {recon.diffs.map((d, i) => (
            <div key={i} className="flex flex-wrap items-center gap-x-2">
              <span className="font-mono font-medium">{d.ticker}</span>
              <span>{d.note}</span>
              {(d.kind === "qty" || d.kind === "cost" || d.kind === "cash") && (
                <span className="font-mono">tracker {d.tracker} → IBKR {d.ibkr}</span>
              )}
              {!readOnly && !d.buy_check?.block && RECON_AUTO_KINDS.includes(d.kind) && (
                <button
                  onClick={() => apply([{ kind: d.kind, ticker: d.ticker }], `${d.kind}:${d.ticker}`)}
                  disabled={readOnly || busy !== null}
                  className="px-1.5 py-0.5 rounded border border-amber-400 dark:border-amber-600 text-amber-700 dark:text-amber-300 hover:bg-amber-100 dark:hover:bg-amber-800/40 disabled:opacity-50"
                >
                  {busy === `${d.kind}:${d.ticker}` ? "…" : reconBtnLabel(d.kind, zh)}
                </button>
              )}
              <button
                onClick={() => ignore([{ kind: d.kind, ticker: d.ticker }], `ig:${d.kind}:${d.ticker}`)}
                disabled={readOnly || busy !== null}
                title={zh ? "已知的口径差异（如转仓保留原始成本），钉在当前双方数值上——任一侧变动会重新出现" : "Known intentional diff — pinned to both sides' values; reappears if either moves"}
                className="px-1.5 py-0.5 rounded border border-gray-300 dark:border-gray-600 text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800/40 disabled:opacity-50"
              >
                {busy === `ig:${d.kind}:${d.ticker}` ? "…" : zh ? "忽略" : "Ignore"}
              </button>
              {d.buy_check && <BuyReview key={[d.ticker, d.tracker, d.ibkr, d.buy_check.cost, recon.report_date, recon.account].join("|")}
                d={d} recon={recon} zh={zh} busy={busy !== null} apply={apply} />}
            </div>
          ))}
          {notes}
          {applyError && (
            <div className="pt-1 text-red-600 dark:text-red-400">{applyError}</div>
          )}
          <div className="pt-1 flex flex-wrap items-center gap-2 text-amber-600 dark:text-amber-400">
            {autoDiffs.length > 1 && (
              <button
                onClick={() => apply(autoDiffs.map((d) => ({ kind: d.kind, ticker: d.ticker })), "all")}
                disabled={readOnly || busy !== null}
                className="px-2 py-0.5 rounded border border-amber-400 dark:border-amber-600 font-medium text-amber-700 dark:text-amber-300 hover:bg-amber-100 dark:hover:bg-amber-800/40 disabled:opacity-50"
              >
                {busy === "all"
                  ? (zh ? "应用中…" : "Applying…")
                  : zh ? `一键应用全部可自动项（${autoDiffs.length} 项）` : `Apply all auto-appliable diffs (${autoDiffs.length})`}
              </button>
            )}
            <span>
              {zh
                ? "加仓按成交明细计算新均价。同步持仓不改现金，请单独核对现金。只有确认差异应当保留时才忽略。"
                : "Buys use actual fills to update average cost. Position sync leaves cash unchanged. Check cash separately. Ignore only intentional differences."}
            </span>
            {ignoredCount > 0 && (
              <button disabled={readOnly} onClick={clearAndRefresh} className="underline">
                {zh ? `另有 ${ignoredCount} 项已忽略 · 恢复显示` : `${ignoredCount} ignored · show`}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
