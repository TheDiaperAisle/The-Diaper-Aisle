// Store-wide sales and coupon codes that the listed prices don't include: {store, pct, code?, from?, until, except?, note?, apply?, tiers?, brands?, pkg?}.
// tiers = [[cases bought, percent off], ...] for "buy more, save more" sales (pct = the smallest one); brands and pkg limit a sale to
// those brands or that package ("Case").
// apply: false = shown in the sale bar only, prices left alone (already in the listed prices, or it has a condition).
// Shared ones: sales.json at the site root (everyone sees them; no rebuild needed). Added on the page: this browser only.
export const SALES_URL = import.meta.env.VITE_SALES || "sales.json";

const DATE = /^\d{4}-\d{2}-\d{2}$/;
export const today = () => { const d = new Date(), p = n => String(n).padStart(2, "0"); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`; };
export const validSale = s => !!s && typeof s.store === "string" && s.store !== "" && Number.isFinite(s.pct) && s.pct > 0 && s.pct < 100
  && (!s.tiers || (Array.isArray(s.tiers) && s.tiers.length > 0 && s.tiers.every(t => Array.isArray(t) && t[0] >= 1 && t[1] > 0 && t[1] < 100)))
  && (!s.brands || Array.isArray(s.brands)) && DATE.test(s.until || "") && (!s.from || DATE.test(s.from)) && (!s.except || Array.isArray(s.except));

// sales running on a day (first and last day included), biggest first
export const activeSales = (sales, on = today()) => (Array.isArray(sales) ? sales : [])
  .filter(s => validSale(s) && (!s.from || s.from <= on) && on <= s.until).sort((a, b) => b.pct - a.pct);

// the sales that change prices, per store
export function salesByStore(active) {
  const m = new Map();
  active.forEach(s => { if (s.apply !== false) m.set(s.store, [...(m.get(s.store) || []), s]); });
  return m;
}
// percent off when buying n: the best tier reached, 0 below the first one
const pctFor = (s, n) => s.tiers ? Math.max(0, ...s.tiers.filter(t => n >= t[0]).map(t => t[1])) : s.pct;
// codes rarely stack, so a listing gets the biggest sale that covers it; pct in the result is the percent for n
export function saleFor(sales, r, n) {
  let best = null;
  (sales || []).forEach(s => {
    if ((s.except || []).includes(r.id.split("|")[1]) || (s.brands && !s.brands.includes(r.brand)) || (s.pkg && s.pkg !== r.pkg)) return;   // except = product handles
    const pct = pctFor(s, n);
    if (pct > (best?.pct || 0)) best = { ...s, pct };
  });
  return best;
}
// "buy more" sales that cover something in these rows decide whether the page asks how many you're buying, and of what:
// null (nothing to ask) or the package types counted, e.g. ["Case"]. A sale with no pkg counts bags and cases.
export function countedPacks(active, rows) {
  const kinds = new Set();
  active.forEach(s => {
    if (s.apply === false || !s.tiers) return;
    const top = Math.max(...s.tiers.map(t => t[0]));
    (s.pkg ? [s.pkg] : ["Bag", "Case"]).forEach(k => { if (rows.some(r => r.store === s.store && r.pkg === k && saleFor([s], r, top))) kinds.add(k); });
  });
  return kinds.size ? [...kinds].sort() : null;
}
export const packWord = (kinds, n) => (kinds.length === 1 ? kinds[0].toLowerCase() : "pack") + (n === 1 ? "" : "s");
export const pctLabel = s => {
  const p = s.tiers ? s.tiers.map(t => t[1]) : [s.pct], lo = Math.min(...p), hi = Math.max(...p);
  return lo === hi ? `${lo}%` : `${lo}% to ${hi}%`;
};
