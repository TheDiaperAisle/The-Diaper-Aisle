import { useEffect, useState } from "react";
import Icon from "./Icon";
import { day } from "../lib/data";
import { today, validSale, pctLabel, packWord } from "../lib/sales";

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

export const MAX_PACKS = 50;
// how many of the same bag or case the shopper buys. Shown only while a sale depends on it (countedPacks).
export function PackCount({ n, kinds, onChange }) {
  const [text, setText] = useState(String(n));
  useEffect(() => setText(String(n)), [n]);
  const type = e => { setText(e.target.value); const v = Number(e.target.value); if (Number.isInteger(v) && v >= 1 && v <= MAX_PACKS) onChange(v); };
  const one = packWord(kinds, 1), many = packWord(kinds, 2);
  const step = "grid h-11 w-11 place-items-center text-lg font-semibold hover:bg-sunken disabled:cursor-not-allowed disabled:text-muted disabled:opacity-50";
  return (
    <div className="card mb-4 flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5">
      <label htmlFor="packs" className="font-semibold">How many {many} are you buying?</label>
      <div className="flex overflow-hidden rounded-lg border border-line-strong bg-card focus-within:border-accent">
        <button type="button" className={step} disabled={n <= 1} onClick={() => onChange(n - 1)} aria-label={`One ${one} fewer`}>−</button>
        <input id="packs" type="number" inputMode="numeric" min="1" max={MAX_PACKS} step="1" value={text} onChange={type} onBlur={() => setText(String(n))} aria-describedby="packs-h"
          className="num w-14 border-x border-line-strong bg-card text-center text-base font-semibold [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none" />
        <button type="button" className={step} disabled={n >= MAX_PACKS} onClick={() => onChange(n + 1)} aria-label={`One ${one} more`}>+</button>
      </div>
      <p id="packs-h" className="min-w-0 flex-1 basis-72 text-sm text-muted">{n > 1
        ? `Every store's ${one} prices are for ${n} of the same ${one} in one order, with the sale's quantity discount and shipping shared between them. ${kinds.length === 1 ? "Anything else is" : "Samples are"} priced as one pack.`
        : `A sale takes more off when you buy more ${many}. Raise this to compare stores at that quantity.`}</p>
    </div>
  );
}

const SaleChip = ({ on, onClick, n, children }) => (
  <button type="button" aria-pressed={on} onClick={onClick} className={"chip " + (on ? "border-accent bg-accent text-on-accent" : "border-line-strong bg-card hover:border-accent")}>
    <span className="num">{n.toLocaleString()}</span> {children}</button>
);

// the sales in effect, how many listings they discount, and how many became the cheapest because of them
export function SaleBar({ sales, applied, discounted, saleOn, onSale, wins, winsOn, onWins, onRemove, one }) {
  return (
    <section aria-label="Sales applied" className="card mb-4 flex flex-wrap items-center gap-x-6 gap-y-2 px-4 py-2">
      <ul className="flex min-w-0 flex-1 basis-72 flex-wrap gap-x-6">
        {sales.map((s, i) => (
          <li key={i} className="flex min-h-[44px] items-center gap-x-2">
            <Icon name="tag" className="text-good" />
            <span><strong className="num font-semibold">{pctLabel(s)} off at {s.store}</strong>
              {s.code && <> with code <strong translate="no" className="select-all break-all font-semibold">{s.code}</strong></>}
              <span className="num text-muted">, to {day(s.until)}</span>
              {s.note && <span className="text-muted">. {s.note}</span>}</span>
            {s.mine && <button type="button" className="link min-h-[44px] px-1 text-sm" onClick={() => onRemove(s)}>Remove<span className="sr-only"> {s.pct}% off at {s.store}</span></button>}
          </li>
        ))}
      </ul>
      {applied && <div role="group" aria-label="Show only" className="flex flex-wrap items-center gap-2">
        {discounted > 0 || saleOn
          ? <SaleChip on={saleOn} onClick={onSale} n={discounted}>on sale</SaleChip>
          : <span className="text-sm text-muted">No {one} listing here is on sale.</span>}
        {(wins > 0 || winsOn) && <SaleChip on={winsOn} onClick={onWins} n={wins}>now cheapest with the sale</SaleChip>}
      </div>}
    </section>
  );
}
