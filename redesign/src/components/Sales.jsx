import { useState } from "react";
import Icon from "./Icon";
import { day } from "../lib/data";
import { today, validSale } from "../lib/sales";

const Field = ({ label, hint, children }) => (
  <label className="grid content-start gap-1.5">
    <span className="text-sm font-semibold">{label}{hint && <span className="font-normal text-muted"> {hint}</span>}</span>
    {children}
  </label>
);

export function SaleForm({ id, stores, onAdd, onClose }) {
  const [v, setV] = useState({ store: "", pct: "", code: "", until: "" });
  const [err, setErr] = useState("");
  const on = k => e => setV(s => ({ ...s, [k]: e.target.value }));
  const submit = e => {
    e.preventDefault();
    const s = { store: v.store, pct: Number(v.pct), code: v.code.trim(), until: v.until };
    if (!validSale(s) || s.until < today()) { setErr("Pick a store, a discount from 1 to 99% and a last day that hasn't passed."); return; }
    onAdd(s); onClose();
  };
  return (
    <form id={id} onSubmit={submit} className="card mb-4 p-4" aria-labelledby={id + "-h"}>
      <h2 id={id + "-h"} className="font-semibold">Add a store-wide sale</h2>
      <p className="mb-3 text-sm text-muted">Takes the discount off every price at that store until the last day. Saved in this browser only.</p>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Field label="Store">
          <select autoFocus required className="input" value={v.store} onChange={on("store")}>
            <option value="" disabled>Choose a store</option>
            {stores.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
        </Field>
        <Field label="Percent off"><input required type="number" inputMode="decimal" min="1" max="99" step="any" className="input num" value={v.pct} onChange={on("pct")} placeholder="15" /></Field>
        <Field label="Coupon code" hint="(optional)"><input type="text" maxLength={40} autoComplete="off" autoCapitalize="characters" spellCheck={false} className="input" value={v.code} onChange={on("code")} /></Field>
        <Field label="Last day"><input required type="date" min={today()} className="input" value={v.until} onChange={on("until")} /></Field>
      </div>
      {err && <p role="alert" className="mt-3 text-sm font-medium text-bad">{err}</p>}
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="submit" className="btn-primary">Apply sale</button>
        <button type="button" className="btn-ghost" onClick={onClose}>Cancel</button>
      </div>
    </form>
  );
}

// the sales in effect, and how many listings became the cheapest because of them
export function SaleBar({ sales, applied, wins, winsOn, onWins, onRemove, one }) {
  return (
    <section aria-label="Sales applied" className="card mb-4 flex flex-wrap items-center gap-x-6 gap-y-2 px-4 py-2">
      <ul className="flex min-w-0 flex-1 basis-72 flex-wrap gap-x-6">
        {sales.map((s, i) => (
          <li key={i} className="flex min-h-[44px] items-center gap-x-2">
            <Icon name="tag" className="text-good" />
            <span><strong className="num font-semibold">{s.pct}% off at {s.store}</strong>
              {s.code && <> with code <strong translate="no" className="select-all break-all font-semibold">{s.code}</strong></>}
              <span className="num text-muted">, to {day(s.until)}</span>
              {s.note && <span className="text-muted">. {s.note}</span>}</span>
            {s.mine && <button type="button" className="link min-h-[44px] px-1 text-sm" onClick={() => onRemove(s)}>Remove<span className="sr-only"> {s.pct}% off at {s.store}</span></button>}
          </li>
        ))}
      </ul>
      {wins > 0 || winsOn
        ? <button type="button" aria-pressed={winsOn} onClick={onWins} className={"chip " + (winsOn ? "border-accent bg-accent text-on-accent" : "border-line-strong bg-card hover:border-accent")}>
            <span className="num">{wins.toLocaleString()}</span> now cheapest with the sale</button>
        : applied && <span className="text-sm text-muted">No {one} listing here becomes the cheapest with the sale.</span>}
    </section>
  );
}
