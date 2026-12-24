.pragma library

var IDS = ["macro", "etf", "stablecoins", "leverage", "price"]
var LEVELS = ["red", "yellow", "green"]

function text(value, limit) {
  return typeof value === "string" ? value.slice(0, limit) : ""
}

function level(value) {
  return LEVELS.indexOf(value) !== -1 ? value : "unknown"
}

function count(value, high) {
  return typeof value === "number" && isFinite(value) ? Math.max(0, Math.min(high, Math.round(value))) : 0
}

// The snapshot fetch.py wrote, bounded and typed; null when there is none.
function parse(raw) {
  var state
  try { state = JSON.parse(raw || "") } catch (e) { return null }
  if (!state || typeof state !== "object" || state.schema !== 1 || !Array.isArray(state.signals)) return null
  var signals = []
  for (var i = 0; i < state.signals.length && signals.length < IDS.length; i++) {
    var row = state.signals[i]
    if (!row || IDS.indexOf(row.id) === -1) continue
    signals.push({ id: row.id, status: level(row.status), value: text(row.value, 40), delta: text(row.delta, 160),
                   reason: text(row.reason, 160), stale: row.stale === true })
  }
  return {
    checkedAt: count(state.checked_at, 1e11),
    updatedAt: count(state.updated_at, 1e11),
    refreshMinutes: count(state.refresh_minutes, 100000),
    price: typeof state.price === "number" && isFinite(state.price) ? state.price : null,
    change: typeof state.price_change_pct === "number" && isFinite(state.price_change_pct) ? state.price_change_pct : null,
    priceStale: state.price_stale === true,
    score: count(state.score, IDS.length),
    total: IDS.length,
    weekAgo: typeof state.score_week_ago === "number" ? count(state.score_week_ago, IDS.length) : null,
    regime: text(state.regime, 24),
    pending: text(state.pending, 24),
    level: level(state.level),
    signals: signals,
    notes: (Array.isArray(state.notes) ? state.notes : []).slice(0, 10).map(function(n) { return text(n, 200) })
  }
}

// Whether the fetcher should run. It decides per feed what to actually fetch.
function due(state, nowSeconds) {
  if (!state) return true
  if (state.checkedAt > nowSeconds + 60) return true  // the clock went back
  return state.refreshMinutes > 0 && nowSeconds - state.checkedAt >= state.refreshMinutes * 60
}

// Whether the whole snapshot is past trusting: three missed refreshes, or six
// hours when it only refreshes by hand.
function old(state, nowSeconds) {
  if (!state) return false
  var limit = state.refreshMinutes > 0 ? state.refreshMinutes * 3 * 60 : 6 * 3600
  return nowSeconds - state.updatedAt > limit
}

// The theme's green. qs.Commons exposes its red and yellow, but no green.
function themeGreen(raw, fallback) {
  var found = ({})
  var lines = String(raw || "").split("\n")
  for (var i = 0; i < lines.length; i++) {
    var match = lines[i].match(/^\s*(green|color2)\s*=\s*["']?(#[0-9A-Fa-f]{6})["']?\s*(?:#.*)?$/)
    if (match) found[match[1]] = match[2]
  }
  return found.green || found.color2 || fallback
}
