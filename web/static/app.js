"use strict"

const SIGNALS = [["macro", "Macro"], ["etf", "US spot ETF flows"], ["stablecoins", "Stablecoin dry powder"],
                 ["leverage", "Spot vs leverage"], ["price", "Price structure"]]
const TITLES = Object.fromEntries(SIGNALS)
const LEVELS = ["red", "yellow", "green"]
const REGIME_LEVEL = { SUPPORTIVE: "green", BUILDING: "yellow", HEADWIND: "red" }
const DAY = 86400000

const $ = id => document.getElementById(id)
const level = value => LEVELS.includes(value) ? value : "unknown"
const usd = value => "$" + Math.round(value).toLocaleString("en-US")
const time = date => Date.parse(date + "T00:00:00Z")
const dayName = (t, options) => new Date(t).toLocaleDateString("en-GB", { timeZone: "UTC", ...options })

let current = null, past = null, range = 365, view = null, cursor = null
let fetching = false, lastUpdate = 0, clockSkew = 0, message = ""

function el(tag, className, text) {
  const node = document.createElement(tag)
  if (className) node.className = className
  if (text !== undefined) node.textContent = text
  return node
}

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag)
  for (const key in attributes) node.setAttribute(key, attributes[key])
  if (text !== undefined) node.textContent = text
  return node
}

// ------------------------------------------------------------ current reading

function trendText(state) {
  const parts = [], before = state.score_week_ago
  if (typeof before === "number")
    parts.push(state.score === before ? "Same score as last week" : (state.score > before ? "Up" : "Down") + " from " + before + " last week")
  if (state.pending) parts.push(state.pending + " if it holds")
  return parts.join(" · ")
}

function renderState() {
  const state = current
  $("refresh").disabled = fetching
  $("refresh").textContent = fetching ? "Refreshing…" : "Refresh"
  if (!state) return
  $("price").textContent = typeof state.price === "number" ? usd(state.price) : "—"
  document.querySelector(".price").classList.toggle("stale", !!state.price_stale)
  const change = state.price_change_pct
  $("change").textContent = typeof change === "number"
    ? (change > 0 ? "+" : change < 0 ? "−" : "") + Math.abs(change).toFixed(1) + "% today (UTC)" : ""
  $("regime").textContent = state.regime
  $("regime").dataset.level = level(state.level)
  $("score").textContent = state.score + "/" + SIGNALS.length + " signals green"
  $("trend").textContent = trendText(state)
  document.title = "₿ " + state.score + "/" + SIGNALS.length + " · " + state.regime
  $("updated").textContent = state.updated_at
    ? "Updated " + new Date(state.updated_at * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
    : "Not updated yet"

  $("signals").replaceChildren(...state.signals.map(row => {
    const item = el("li", row.stale ? "stale" : ""), dot = el("span", "dot")
    dot.dataset.level = level(row.status)
    dot.setAttribute("role", "img")
    dot.setAttribute("aria-label", row.status === "unknown" ? "no data" : row.status)
    item.append(dot, el("span", "name", TITLES[row.id] + (row.stale ? " · stale" : "")), el("span", "value", row.value),
                el("span", "text", row.reason))
    if (row.delta) item.append(el("span", "delta", row.delta))
    return item
  }))
  $("notes").replaceChildren(...state.notes.map(note => el("li", "", note)))
  $("notes").hidden = !state.notes.length
}

function renderMessage(failed) {
  let text = message
  if (!text && current) {
    const limit = current.refresh_minutes > 0 ? current.refresh_minutes * 180 : 21600
    if (Date.now() / 1000 + clockSkew - current.updated_at > limit) text = "These readings are old. The sources may be unreachable from the server."
  } else if (!text) text = failed ? "The first fetch did not finish. Check the container's log." : "Fetching the first readings…"
  $("message").textContent = text
  $("message").hidden = !text
}

async function getJSON(path) {
  const response = await fetch(path, { signal: AbortSignal.timeout(20000) })
  if (!response.ok) throw new Error("HTTP " + response.status)
  return response.json()
}

async function loadState() {
  try {
    const body = await getJSON("api/state")
    if (message === OFFLINE) message = ""
    fetching = body.fetching
    clockSkew = body.now - Date.now() / 1000
    if (body.state && Array.isArray(body.state.signals)) current = body.state
    renderState()
    renderMessage(body.fetch_failed)
    const updated = current ? current.updated_at : 0
    if (updated !== lastUpdate) { lastUpdate = updated; loadHistory() }
  } catch (error) {
    message = OFFLINE
    renderMessage()
  }
}
const OFFLINE = "Cannot reach the server. Showing the last readings loaded."

async function refresh() {
  message = ""
  $("refresh").disabled = true
  try {
    const response = await fetch("api/refresh", { method: "POST" })
    if (response.status === 429) {
      const wait = (await response.json()).retry_after
      message = "Refreshed recently. You can refresh again in " + (wait > 90 ? Math.ceil(wait / 60) + " minutes." : wait + " seconds.")
      setTimeout(() => { message = ""; renderMessage() }, 8000)
    } else if (!response.ok) message = "The refresh did not start. Try again in a minute."
  } catch (error) { message = OFFLINE }
  await poll()
}

// -------------------------------------------------------------------- history

async function loadHistory() {
  try { past = await getJSON("api/history") } catch (error) { return }
  renderHistory()
}

function selected() {
  const days = past ? past.days.filter(d => typeof d.price === "number") : []
  if (!range || !days.length) return days
  const first = time(days[days.length - 1].date) - (range - 1) * DAY
  return days.filter(d => time(d.date) >= first)
}

function renderHistory() {
  const days = selected(), rebuilt = days.filter(d => d.rebuilt).length, notes = []
  if (past.backfilling) notes.push("Rebuilding past days. This takes a few minutes.")
  if (!days.length && !past.backfilling) notes.push("No history yet. The first day appears after the first reading.")
  if (rebuilt) notes.push((rebuilt === days.length ? "All" : rebuilt + " of " + days.length)
    + " days shown were rebuilt from the sources' archives, not read live.")
  if (past.backfill_errors.length) notes.push("Some archives failed (" + past.backfill_errors.join("; ") + ").")
  $("history-note").textContent = notes.join(" ")
  for (const button of $("ranges").children) button.setAttribute("aria-pressed", String(Number(button.dataset.days) === range))
  $("legend").hidden = $("table-box").hidden = !days.length
  hideTip()
  drawChart(days)
  if ($("table-box").open) renderTable()
}

function niceTicks(low, high, count) {
  const raw = (high - low) / count || 1, power = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map(m => m * power).find(s => s >= raw)
  const ticks = []
  for (let v = Math.floor(low / step) * step; v < high + step; v += step) ticks.push(v)
  return ticks
}

const compact = v => v >= 1000 ? "$" + +(v / 1000).toFixed(1) + "K" : "$" + v

function dateTicks(first, last, width) {
  const span = (last - first) / DAY + 1, most = Math.max(2, Math.floor(width / 80)), out = []
  if (span <= 95) {
    const step = Math.max(1, Math.ceil(span / most))
    for (let t = last; t >= first; t -= step * DAY) out.push([t, dayName(t, { day: "numeric", month: "short" })])
    return out
  }
  const every = [1, 2, 3, 6, 12].find(m => span / 30.4 / m <= most) || 12, from = new Date(first)
  for (let m = 0; ; m++) {
    const date = new Date(Date.UTC(from.getUTCFullYear(), m, 1)), t = +date
    if (t > last) return out
    if (t >= first && date.getUTCMonth() % every === 0) out.push([t, dayName(t, { month: "short", year: "2-digit" })])
  }
}

// Price, score, regime and the five signals on one time axis.
function drawChart(days) {
  view = null
  const box = $("chart")
  if (!days.length) return box.replaceChildren()
  const width = Math.max(300, box.clientWidth), narrow = width < 600
  const left = narrow ? 54 : 164, right = 14, plot = width - left - right
  const first = time(days[0].date), last = time(days[days.length - 1].date), slots = (last - first) / DAY + 1
  const slot = plot / slots, edge = t => left + (t - first) / DAY * slot, x = t => edge(t) + slot / 2
  const priceTop = 40, priceHeight = narrow ? 170 : 210, scoreTop = priceTop + priceHeight + 48, scoreHeight = 90
  const laneTop = scoreTop + scoreHeight + 34, laneHeight = narrow ? 38 : 26, bar = 14
  const height = laneTop + laneHeight * 6 + 30, bottom = height - 28
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, height, "aria-hidden": "true" })
  const line = (x1, y1, x2, y2, cls) => root.append(svg("line", { x1, y1, x2, y2, class: cls }))
  const label = (x, y, text, anchor, cls) => root.append(svg("text", { x, y, "text-anchor": anchor || "start", class: cls || "" }, text))

  const ticks = niceTicks(Math.min(...days.map(d => d.price)), Math.max(...days.map(d => d.price)), 4)
  const low = ticks[0], high = ticks[ticks.length - 1]
  const priceY = v => priceTop + (high - v) / (high - low) * priceHeight
  const scoreY = v => scoreTop + (5 - v) / 5 * scoreHeight
  label(14, 22, "BTC price at the end of each UTC day", "start", "title")
  for (const v of ticks) { line(left, priceY(v), width - right, priceY(v), "grid"); label(left - 8, priceY(v) + 4, compact(v), "end") }
  label(14, scoreTop - 16, "Score: green signals out of 5", "start", "title")
  for (const v of [0, 5]) { line(left, scoreY(v), width - right, scoreY(v), v ? "grid" : "axis"); label(left - 8, scoreY(v) + 4, v, "end") }
  for (const [v, name] of [[past.green_min, "Supportive"], [past.yellow_min, "Building"]]) {
    line(left, scoreY(v), width - right, scoreY(v), "ref")
    label(left - 8, scoreY(v) + 4, narrow ? "≥ " + v : name + " from " + v, "end")
  }

  // A gap in the days, or a day without a full score, breaks the line.
  const runs = (list, value) => {
    const out = []
    let previous = null
    for (const d of list) {
      const v = value(d)
      if (v === null || v === undefined) { previous = null; continue }
      const t = time(d.date)
      if (previous === null || t - previous > DAY) out.push([])
      out[out.length - 1].push([t, v])
      previous = t
    }
    return out
  }
  for (const run of runs(days, d => d.price)) {
    if (run.length === 1) root.append(svg("circle", { cx: x(run[0][0]), cy: priceY(run[0][1]), r: 4, class: "solo" }))
    else root.append(svg("polyline", { points: run.map(([t, v]) => x(t) + "," + priceY(v)).join(" "), class: "series" }))
  }
  for (const run of runs(days, d => d.score))
    root.append(svg("path", { class: "series", d: run.map(([t, v], i) => `${i ? "L" : "M"}${edge(t)} ${scoreY(v)}H${edge(t) + slot}`).join("") }))
  const end = days[days.length - 1]
  root.append(svg("circle", { cx: x(last), cy: priceY(end.price), r: 4, class: "end" }))

  const lanes = [["regime", "Regime", d => d.score === null ? "unknown" : level(REGIME_LEVEL[d.regime])],
                 ...SIGNALS.map(([id, title]) => [id, title, d => level(d.signals[id])])]
  lanes.forEach(([, title, value], i) => {
    const base = laneTop + laneHeight * i + laneHeight - 6
    if (narrow) label(14, base - bar - 5, title)
    else label(left - 8, base - 2, title, "end")
    line(left, base + .5, width - right, base + .5, "grid")
    // Merge equal neighbours, so a year is a few dozen bars, not hundreds.
    let open = null
    const flush = () => {
      if (!open) return
      const h = { green: bar, yellow: 9, red: 4 }[open.level], w = (open.to - open.from) / DAY * slot + slot
      root.append(svg("rect", { x: edge(open.from), y: base - h, width: Math.max(1, w - (w > 6 ? 1 : 0)), height: h, class: open.level }))
      open = null
    }
    for (const d of days) {
      const t = time(d.date), v = value(d)
      if (open && (open.level !== v || t - open.to > DAY)) flush()
      if (v === "unknown") continue
      if (open) open.to = t
      else open = { from: t, to: t, level: v }
    }
    flush()
  })
  for (const [t, text] of dateTicks(first, last, plot)) {
    const at = x(t)
    line(at, bottom, at, bottom + 5, "axis")
    label(Math.min(at, width - right - 18), height - 9, text, "middle")
  }
  const cross = svg("line", { y1: priceTop, y2: bottom, class: "cross", visibility: "hidden" })
  root.append(cross)
  box.replaceChildren(root)
  view = { days, x, edge, slot, width, cross, times: days.map(d => time(d.date)) }
}

function showTip(index) {
  if (!view) return
  cursor = index = Math.max(0, Math.min(view.days.length - 1, index))
  const d = view.days[index], at = view.x(view.times[index]), tip = $("tip")
  view.cross.setAttribute("x1", at)
  view.cross.setAttribute("x2", at)
  view.cross.setAttribute("visibility", "visible")
  const head = el("div", "head")
  head.append(el("span", "", dayName(view.times[index], { weekday: "short", day: "numeric", month: "short", year: "numeric" })),
              el("span", "", d.rebuilt ? "rebuilt" : "live"))
  const rows = SIGNALS.map(([id, title]) => {
    const row = el("div", "row"), dot = el("span", "dot"), status = level(d.signals[id])
    dot.dataset.level = status
    const text = el("span", "", title + ": " + (status === "unknown" ? "no data" : status + ", "))
    if (status !== "unknown") text.append(el("span", "whole", d.values[id] || ""))
    row.append(dot, text)
    return row
  })
  tip.replaceChildren(head, el("div", "main", usd(d.price) + " · " + (d.score === null ? "incomplete" : d.score + "/5 · " + d.regime)), ...rows)
  tip.hidden = false
  const box = $("chart"), room = view.width - tip.offsetWidth, side = at + 14 <= room ? at + 14 : at - 14 - tip.offsetWidth
  tip.style.left = box.offsetLeft + Math.max(0, Math.min(room, side)) + "px"
  tip.style.top = box.offsetTop + 44 + "px"
}

function hideTip() {
  $("tip").hidden = true
  cursor = null
  if (view) view.cross.setAttribute("visibility", "hidden")
}

function point(event) {
  if (!view) return
  const at = event.clientX - $("chart").getBoundingClientRect().left
  let best = 0
  view.times.forEach((t, i) => { if (Math.abs(view.x(t) - at) < Math.abs(view.x(view.times[best]) - at)) best = i })
  showTip(best)
}

function renderTable() {
  const head = el("tr")
  for (const title of ["Day (UTC)", "Price", "Score", "Regime", ...SIGNALS.map(s => s[1]), "Source"]) head.append(el("th", "", title))
  document.querySelector("thead").replaceChildren(head)
  document.querySelector("tbody").replaceChildren(...selected().reverse().map(d => {
    const row = el("tr")
    const cells = [d.date, usd(d.price), d.score === null ? "—" : d.score + "/5", d.score === null ? "—" : d.regime,
                   ...SIGNALS.map(([id]) => level(d.signals[id]) === "unknown" ? "no data" : d.signals[id] + ", " + (d.values[id] || "")),
                   d.rebuilt ? "rebuilt" : "live"]
    for (const text of cells) row.append(el("td", "", text))
    return row
  }))
}

$("refresh").addEventListener("click", refresh)
$("ranges").addEventListener("click", event => {
  if (!event.target.dataset.days) return
  range = Number(event.target.dataset.days)
  if (past) renderHistory()
})
// The tip lets pointers through to the chart, so a tap on it is found by position.
// The rest of that touch is ignored, or a slight slide would reopen the tip.
let closedBy = null
$("chart").addEventListener("pointermove", event => { if (event.pointerId !== closedBy) point(event) })
$("chart").addEventListener("pointerdown", event => {
  const tip = $("tip").getBoundingClientRect(), { clientX: x, clientY: y } = event
  const onTip = !$("tip").hidden && x >= tip.left && x <= tip.right && y >= tip.top && y <= tip.bottom
  closedBy = onTip && event.pointerType !== "mouse" ? event.pointerId : null
  if (closedBy === null) point(event)
  else hideTip()
})
$("chart").addEventListener("pointerleave", event => { if (event.pointerType === "mouse") hideTip() })
$("chart").addEventListener("blur", hideTip)
// A tap outside does not reliably blur the chart on a phone, so close the tip here.
document.addEventListener("pointerdown", event => { if (!$("chart").contains(event.target)) hideTip() })
$("chart").addEventListener("keydown", event => {
  if (event.key === "Escape") return hideTip()
  if (!view || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return
  event.preventDefault()
  showTip(cursor === null ? view.days.length - 1 : cursor + (event.key === "ArrowRight" ? 1 : -1))
})
$("table-box").addEventListener("toggle", () => { if ($("table-box").open) renderTable() })
let drawn = 0
new ResizeObserver(() => {
  const width = $("chart").clientWidth
  if (past && width !== drawn) { drawn = width; hideTip(); drawChart(selected()) }
}).observe($("chart"))

// Poll quickly only while something is running on the server.
let timer = 0
async function poll() {
  clearTimeout(timer)
  if (!document.hidden) {
    await loadState()
    if (past && past.backfilling) await loadHistory()
  }
  clearTimeout(timer)
  timer = setTimeout(poll, fetching || !current ? 3000 : past && past.backfilling ? 10000 : 60000)
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll() })
poll()
