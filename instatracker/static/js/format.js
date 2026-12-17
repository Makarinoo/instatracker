// French formatting helpers: numbers, plurals, dates, relative times, durations.
const LOCALE = 'fr-FR';

const nf = new Intl.NumberFormat(LOCALE);
const nf1 = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 1 });
const pf = new Intl.NumberFormat(LOCALE, { style: 'percent', maximumFractionDigits: 0 });
const plurals = new Intl.PluralRules(LOCALE);
const rtfShort = new Intl.RelativeTimeFormat('fr', { numeric: 'auto', style: 'short' });
const rtfLong = new Intl.RelativeTimeFormat('fr', { numeric: 'auto', style: 'long' });

const df = (opts) => new Intl.DateTimeFormat(LOCALE, opts);
const DF = {
  long: df({ day: 'numeric', month: 'long', year: 'numeric' }),
  dayMonth: df({ day: 'numeric', month: 'long' }),
  short: df({ day: 'numeric', month: 'short' }),
  shortYear: df({ day: 'numeric', month: 'short', year: 'numeric' }),
  time: df({ hour: '2-digit', minute: '2-digit' }),
  weekday: df({ weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }),
  weekdayNoYear: df({ weekday: 'long', day: 'numeric', month: 'long' }),
  numeric: df({ day: '2-digit', month: '2-digit', year: 'numeric' }),
};

// ---------------------------------------------------------------- numbers --
export function num(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
  return nf.format(n);
}

export function decimal(n) {
  return nf1.format(n);
}

/** French plural rules: 0 and 1 are singular ("0 abonné", "1 abonné", "2 abonnés"). */
export function plural(n, one, many) {
  return plurals.select(Number(n) || 0) === 'one' ? one : many;
}

/** "1 abonné" / "1 234 abonnés" */
export function count(n, one, many) {
  return `${num(n)} ${plural(n, one, many)}`;
}

/** "+3", "−2" (true minus sign), "±0" */
export function signed(n) {
  const v = Number(n) || 0;
  if (v === 0) return '±0';
  return `${v > 0 ? '+' : '−'}${nf.format(Math.abs(v))}`;
}

export function percent(ratio) {
  if (ratio === null || ratio === undefined || Number.isNaN(Number(ratio))) return '—';
  return pf.format(ratio);
}

// ------------------------------------------------------------------ dates --
export function toDate(value) {
  if (!value) return null;
  const d = value instanceof Date ? value : new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

function sameYear(d, now = new Date()) {
  return d.getFullYear() === now.getFullYear();
}

/** "12 mars 2024" */
export function dateLong(value) {
  const d = toDate(value);
  return d ? DF.long.format(d) : '';
}

/** "12 mars" this year, "12 mars 2024" otherwise */
export function dateSmart(value) {
  const d = toDate(value);
  if (!d) return '';
  return sameYear(d) ? DF.dayMonth.format(d) : DF.long.format(d);
}

/** "12 mars" / "12 mars 2024" with abbreviated month ("3 nov.") */
export function dateShort(value) {
  const d = toDate(value);
  if (!d) return '';
  return sameYear(d) ? DF.short.format(d) : DF.shortYear.format(d);
}

/** "14:03" */
export function time(value) {
  const d = toDate(value);
  return d ? DF.time.format(d) : '';
}

/** "12 mars 2024 à 14:03" */
export function dateTime(value) {
  const d = toDate(value);
  return d ? `${dateSmart(d)} à ${DF.time.format(d)}` : '';
}

/** "Lundi 9 novembre 2026" (year omitted for the current year) */
export function weekdayDate(value, { capital = true } = {}) {
  const d = toDate(value);
  if (!d) return '';
  const s = (sameYear(d) ? DF.weekdayNoYear : DF.weekday).format(d);
  return capital ? capitalize(s) : s;
}

/** "12/03/2024" */
export function dateNumeric(value) {
  const d = toDate(value);
  return d ? DF.numeric.format(d) : '';
}

function startOfDay(d) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** Calendar days between two dates in local time (negative = past). */
export function calendarDays(value, now = new Date()) {
  const d = toDate(value);
  if (!d) return 0;
  return Math.round((startOfDay(d) - startOfDay(now)) / 86400000);
}

/** "à l'instant", "il y a 5 min", "il y a 3 h", "hier", "il y a 3 jours", "le 12 mars" */
export function relative(value, now = new Date()) {
  const d = toDate(value);
  if (!d) return '';
  const diff = (d.getTime() - now.getTime()) / 1000;
  const abs = Math.abs(diff);
  if (abs < 45) return "à l'instant";
  if (abs < 3600) return rtfShort.format(Math.round(diff / 60) || (diff < 0 ? -1 : 1), 'minute');
  const days = calendarDays(d, now);
  if (days === 0 || abs < 6 * 3600) return rtfShort.format(Math.round(diff / 3600), 'hour');
  if (Math.abs(days) < 7) return rtfLong.format(days, 'day');
  if (Math.abs(days) < 30) return rtfLong.format(Math.round(days / 7), 'week');
  return `le ${dateShort(d)}`;
}

/** "aujourd'hui vers 19:23", "demain vers 19:23", "le 12 mars vers 19:23" */
export function nextRun(value, now = new Date()) {
  const d = toDate(value);
  if (!d) return '';
  const days = calendarDays(d, now);
  const t = DF.time.format(d);
  if (days === 0) return `aujourd'hui vers ${t}`;
  if (days === 1) return `demain vers ${t}`;
  return `le ${dateShort(d)} vers ${t}`;
}

/** "45 s", "2 min", "1 min 30 s", "1 h 05" (same wording as retry.format_duration) */
export function duration(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s} s`;
  if (s < 3600) {
    const m = Math.floor(s / 60);
    const rest = s % 60;
    return rest === 0 ? `${m} min` : `${m} min ${String(rest).padStart(2, '0')} s`;
  }
  const hours = Math.floor(s / 3600);
  return `${hours} h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}`;
}

/** Rough human duration for estimates: "≈ 45 s", "≈ 3 min", "≈ 1 h 10". */
export function approxDuration(seconds) {
  const s = Math.max(0, Number(seconds) || 0);
  if (s < 60) return `≈ ${Math.max(5, Math.round(s / 5) * 5)} s`;
  if (s < 3600) return `≈ ${Math.round(s / 60)} min`;
  return `≈ ${duration(Math.round(s / 300) * 300)}`;
}

/** "3 jours", "moins d'un jour", "1,5 jour" */
export function daysLabel(days) {
  const v = Number(days) || 0;
  if (v < 1) return v <= 0.05 ? "moins d'une heure" : "moins d'un jour";
  return `${decimal(v)} ${plural(v, 'jour', 'jours')}`;
}

/** Seconds between two ISO strings (null if unknown). */
export function secondsBetween(a, b) {
  const da = toDate(a);
  const db = toDate(b);
  if (!da || !db) return null;
  return Math.max(0, (db.getTime() - da.getTime()) / 1000);
}

// ------------------------------------------------------------------- text --
export function capitalize(s) {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : '';
}

export function handle(username) {
  return username ? `@${username}` : '';
}

/** Accent / case-insensitive form, same idea as util.fold on the server. */
export function fold(text) {
  return (text || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase();
}
