// Store-wide sales and coupon codes that the listed prices don't include: {store, pct, code?, from?, until, except?, note?, apply?}.
// apply: false = shown in the sale bar only, prices left alone (already in the listed prices, or it has a condition).
// Shared ones: sales.json at the site root (everyone sees them; no rebuild needed). Added on the page: this browser only.
export const SALES_URL = import.meta.env.VITE_SALES || "sales.json";

const DATE = /^\d{4}-\d{2}-\d{2}$/;
export const today = () => { const d = new Date(), p = n => String(n).padStart(2, "0"); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`; };
export const validSale = s => !!s && typeof s.store === "string" && s.store !== "" && Number.isFinite(s.pct) && s.pct > 0 && s.pct < 100
  && DATE.test(s.until || "") && (!s.from || DATE.test(s.from)) && (!s.except || Array.isArray(s.except));

// sales running on a day (first and last day included), biggest first
export const activeSales = (sales, on = today()) => (Array.isArray(sales) ? sales : [])
  .filter(s => validSale(s) && (!s.from || s.from <= on) && on <= s.until).sort((a, b) => b.pct - a.pct);

// codes rarely stack, so a store with several sales gets its biggest one
export function bestByStore(active) {
  const m = new Map();
  active.forEach(s => { if (s.apply !== false && !(m.get(s.store)?.pct >= s.pct)) m.set(s.store, s); });
  return m;
}
