import {
  CandlestickSeries, HistogramSeries, LineSeries, LineStyle, PriceScaleMode, createChart,
} from "./vendor/lightweight-charts.mjs";

const byId = (id) => document.getElementById(id);
const input = byId("symbol");
const suggestions = byId("suggestions");
const chartElement = byId("chart");
const theme = getComputedStyle(document.documentElement);
const colorToken = (name) => theme.getPropertyValue(name).trim();
const gridColor = colorToken("--line");
const priceAccent = colorToken("--accent");
const up = "#00a66b";
const down = "#ee3559";
const movingAverageColors = { 10: "#dedfe1", 20: "#efa6c3", 50: "#f5db94", 150: "#d0a024", 200: "#2d79ed" };
const extraColors = ["#7bc8d9", "#9cb78a", "#b5a0e7"];
const bollingerColors = {
  upper: "rgba(155, 128, 58, .52)",
  middle: "rgba(239, 166, 195, .57)",
  lower: "rgba(71, 137, 158, .56)",
};
const studyColor = movingAverageColors[50];
const crosshair = { color: "#72757a", labelBackgroundColor: "#2b2d30" };
const chart = createChart(chartElement, {
  autoSize: true,
  layout: {
    background: { color: colorToken("--panel") },
    textColor: colorToken("--muted"),
    fontFamily: theme.fontFamily,
    fontSize: 13,
    attributionLogo: true,
    panes: { separatorColor: gridColor, separatorHoverColor: "#53565a", enableResize: true },
  },
  grid: { vertLines: { color: gridColor }, horzLines: { color: gridColor } },
  crosshair: { vertLine: crosshair, horzLine: crosshair },
  leftPriceScale: { visible: true, borderColor: gridColor, minimumWidth: 64 },
  rightPriceScale: { visible: false },
  timeScale: { borderColor: gridColor, rightOffset: 4, minBarSpacing: 0.06 },
});
const candles = chart.addSeries(CandlestickSeries, {
  upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false,
  priceLineColor: priceAccent, priceLineStyle: LineStyle.Dashed,
});
chart.panes()[0].setStretchFactor(1);
const displayPrice = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 3 });
const displayVolume = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 2 });
const format = (value, formatter = displayPrice) => value == null ? "—" : formatter.format(value);
const selected = new Map();
const overlays = new Map();
const panes = new Map();
const indicatorValues = new Map();
const paneReadouts = { volume: byId("volume-readout"), rsi: byId("rsi-readout") };
const paneObserver = new ResizeObserver(positionPaneReadouts);
paneObserver.observe(chartElement);
let barsByDate = new Map();
let displayedBar;
let data;
let timeframe = "daily";
let months = 6;
let activeRequest;
let searchTimer;
let searchId = 0;

async function getJson(path, params, signal) {
  const query = new URLSearchParams(params);
  const response = await fetch(`${path}?${query}`, { signal });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error);
  return payload;
}

function makeButton(label, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", action);
  return button;
}

function hideSearch() {
  searchId++;
  clearTimeout(searchTimer);
  suggestions.hidden = true;
}

input.addEventListener("input", () => {
  hideSearch();
  const query = input.value.trim();
  const id = searchId;
  if (!query) return;
  searchTimer = setTimeout(async () => {
    try {
      const { symbols } = await getJson("/api/symbols", { q: query });
      if (searchId !== id) return;
      const options = symbols.map((symbol) => makeButton(symbol, () => loadChart(symbol)));
      if (!options.length) {
        const note = document.createElement("span");
        note.textContent = "No cached matches";
        options.push(note);
      }
      suggestions.replaceChildren(...options);
      suggestions.hidden = false;
    } catch {
      hideSearch();
    }
  }, 130);
});
byId("symbol-form").addEventListener("focusout", (event) => {
  if (!event.currentTarget.contains(event.relatedTarget)) hideSearch();
});
byId("symbol-form").addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    event.preventDefault();
    hideSearch();
    input.focus();
  }
  if (event.key === "ArrowDown" && event.target === input && !suggestions.hidden) {
    event.preventDefault();
    suggestions.querySelector("button")?.focus();
  }
});
byId("symbol-form").addEventListener("submit", (event) => {
  event.preventDefault();
  loadChart(input.value);
});

function markPressed(container, active) {
  for (const button of byId(container).querySelectorAll("button")) {
    button.setAttribute("aria-pressed", button === active);
  }
}

byId("timeframe").addEventListener("click", (event) => {
  const next = event.target.dataset.timeframe;
  if (!next || next === timeframe) return;
  timeframe = next;
  markPressed("timeframe", event.target);
  loadChart(data?.symbol || input.value);
});

byId("range").addEventListener("click", (event) => {
  if (event.target.dataset.months == null) return;
  months = Number(event.target.dataset.months);
  markPressed("range", event.target);
  setRange();
});

function setRange() {
  if (!data?.bars.length) return;
  const bars = data.bars;
  if (months === 0) {
    chart.timeScale().fitContent();
    return;
  }
  const latest = new Date(bars.at(-1).time);
  const firstOfMonth = new Date(Date.UTC(latest.getUTCFullYear(), latest.getUTCMonth() - months, 1));
  const endOfMonth = new Date(Date.UTC(firstOfMonth.getUTCFullYear(), firstOfMonth.getUTCMonth() + 1, 0));
  firstOfMonth.setUTCDate(Math.min(latest.getUTCDate(), endOfMonth.getUTCDate()));
  const cutoff = firstOfMonth.toISOString().slice(0, 10);
  const start = bars.findIndex((bar) => bar.time >= cutoff);
  chart.timeScale().setVisibleLogicalRange({ from: start - 0.5, to: bars.length + 3 });
}

function showMessage(text) {
  const message = byId("message");
  message.textContent = text;
  message.hidden = !text;
  byId("chart").setAttribute("aria-busy", Boolean(text && activeRequest));
}

function indicatorLine(pane, column, color, options = {}) {
  const series = pane.addSeries(LineSeries, {
    color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false,
    crosshairMarkerVisible: false, ...options,
  });
  series.setData(data.bars.map(({ time, [column]: value }) => value == null ? { time } : { time, value }));
  return series;
}

function positionPaneReadouts() {
  const chartTop = chartElement.getBoundingClientRect().top;
  const scaleWidth = chart.priceScale("left").width();
  for (const [key, readout] of Object.entries(paneReadouts)) {
    const paneElement = panes.get(key)?.getHTMLElement();
    if (paneElement) {
      paneObserver.observe(paneElement);
      readout.style.left = `${scaleWidth + 6}px`;
      readout.style.top = `${paneElement.getBoundingClientRect().top - chartTop + 4}px`;
    }
    readout.hidden = !paneElement;
  }
}

function togglePane(key, visible) {
  if (!visible) {
    const pane = panes.get(key);
    if (pane) {
      const paneElement = pane.getHTMLElement();
      if (paneElement) paneObserver.unobserve(paneElement);
      // Removing the series also clears their timestamps from the chart's shared time scale.
      for (const series of pane.getSeries()) chart.removeSeries(series);
    }
    panes.delete(key);
    paneReadouts[key].hidden = true;
    requestAnimationFrame(positionPaneReadouts);
    return;
  }
  if (panes.has(key)) return;

  const pane = chart.addPane();
  panes.set(key, pane);
  if (key === "volume") {
    const volume = pane.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false,
    });
    volume.setData(data.bars.map(({ time, Volume, Open, Close }) => Volume == null
      ? { time }
      : { time, value: Volume, color: Close >= Open ? up : down }));
    indicatorLine(pane, `Volume_SMA_${data.volume_ma_window}`, studyColor, { priceFormat: { type: "volume" } });
    volume.priceScale().applyOptions({ scaleMargins: { top: 0.27, bottom: 0.02 } });
    if (panes.has("rsi")) pane.moveTo(1);
  } else {
    const rsi = indicatorLine(pane, `RSI_${data.rsi_period}`, studyColor, {
      lineWidth: 2, autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
    });
    rsi.priceScale().applyOptions({ scaleMargins: { top: 0.18, bottom: 0.04 } });
    for (const price of [30, 50, 70]) {
      rsi.createPriceLine({ price, color: "#838589", lineStyle: LineStyle.Dashed, axisLabelVisible: false });
    }
  }
  pane.setStretchFactor(key === "rsi" ? 0.24 : 0.21);
  requestAnimationFrame(positionPaneReadouts);
}

function indicatorControl(key, label, color, defaultOn, onToggle) {
  if (!selected.has(key)) selected.set(key, defaultOn);
  const button = makeButton(label, () => {
    const visible = !selected.get(key);
    selected.set(key, visible);
    button.setAttribute("aria-pressed", visible);
    onToggle(visible);
  });
  button.style.setProperty("--series-color", color);
  const visible = selected.get(key);
  button.setAttribute("aria-pressed", visible);
  onToggle(visible);
  return button;
}

function renderIndicators() {
  for (const key of panes.keys()) togglePane(key, false);
  for (const series of overlays.values()) chart.removeSeries(series);
  overlays.clear();
  indicatorValues.clear();
  const controls = [];
  const pricePane = chart.panes()[0];
  if (data.bollinger) {
    for (const [side, color] of Object.entries(bollingerColors)) {
      const column = `BB_${side}`;
      const lineStyle = side === "middle" ? LineStyle.Dashed : LineStyle.Solid;
      overlays.set(column, indicatorLine(pricePane, column, color, { lineStyle }));
    }
    controls.push(indicatorControl("bollinger", `BOLL ${data.bollinger.join(" · ")}`, priceAccent, true, (visible) => {
      for (const side of Object.keys(bollingerColors)) overlays.get(`BB_${side}`).applyOptions({ visible });
    }));
  }
  [...data.ma_windows].sort((a, b) => a - b).forEach((period, index) => {
    const column = `SMA_${period}`;
    const color = movingAverageColors[period] ?? extraColors[index % extraColors.length];
    const series = indicatorLine(pricePane, column, color);
    overlays.set(column, series);
    const button = indicatorControl(column, `MA${period}`, color, true, (visible) => {
      series.applyOptions({ visible });
    });
    const value = document.createElement("span");
    value.className = "indicator-value";
    value.setAttribute("aria-hidden", "true");
    button.append(value);
    indicatorValues.set(column, value);
    controls.push(button);
  });
  controls.push(indicatorControl("volume", "Volume", priceAccent, data.show_volume, (visible) => togglePane("volume", visible)));
  controls.push(indicatorControl("rsi", `RSI ${data.rsi_period}`, priceAccent, true, (visible) => togglePane("rsi", visible)));
  byId("indicators").replaceChildren(...controls);
}

function showBar(bar) {
  if (bar === displayedBar) return;
  displayedBar = bar;
  for (const [column, value] of indicatorValues) value.textContent = format(bar[column]);
  const volume = byId("volume-value");
  volume.textContent = format(bar.Volume, displayVolume);
  volume.classList.toggle("down", bar.Close < bar.Open);
  const window = data.volume_ma_window;
  byId("volume-average").textContent = `MAVOL${window} ${format(bar[`Volume_SMA_${window}`], displayVolume)}`;
  byId("rsi-label").textContent = `RSI ${data.rsi_period}`;
  byId("rsi-value").textContent = format(bar[`RSI_${data.rsi_period}`]);
  const values = [
    [bar.time, ""], ["O", format(bar.Open)], ["H", format(bar.High)], ["L", format(bar.Low)],
    ["C", format(bar.Close)],
  ];
  byId("bar-details").replaceChildren(...values.map(([label, value]) => {
    const item = document.createElement("span");
    item.textContent = label;
    if (value) {
      const number = document.createElement("strong");
      number.textContent = value;
      item.append(number);
    }
    return item;
  }));
}

chart.subscribeCrosshairMove(({ time }) => {
  if (data) showBar(barsByDate.get(time) || data.bars.at(-1));
});

function renderChart(payload) {
  const { bars, symbol, name, market, currency, through } = payload;
  data = payload;
  barsByDate = new Map(bars.map((bar) => [bar.time, bar]));
  candles.setData(bars.map(({ time, Open, High, Low, Close }) => ({
    time, open: Open, high: High, low: Low, close: Close,
  })));
  candles.priceScale().applyOptions({
    mode: data.scale === "log" ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
    autoScale: true,
    scaleMargins: { top: 0.03, bottom: 0.1 },
  });
  renderIndicators();
  displayedBar = undefined;
  setRange();

  byId("ticker").textContent = symbol;
  const instrument = byId("instrument");
  instrument.textContent = name;
  instrument.title = name;
  showBar(bars.at(-1));
  for (const button of byId("favorites").children) {
    button.setAttribute("aria-current", button.textContent === symbol);
  }
  const basis = data.basis === "adjusted" ? "Adjusted prices" : "Yahoo Close basis";
  byId("coverage").textContent =
    `Through ${through} · ${bars.length.toLocaleString()} ${data.timeframe} bars · ${market} · ${currency} · ${basis}`;
  const note = byId("cache-note");
  note.classList.toggle("warning", data.status === "stale");
  note.textContent = data.status === "stale"
    ? `Daily cache ends ${data.cached_session}. Latest completed session: ${data.expected_session}.`
    : "Drag to pan · Scroll to zoom";
  note.title = data.notes;
}

async function loadChart(symbol) {
  hideSearch();
  symbol = symbol.trim().toUpperCase();
  if (!symbol) return;
  input.value = symbol;
  activeRequest?.abort();
  const request = new AbortController();
  activeRequest = request;
  showMessage(`Loading ${symbol}…`);
  try {
    const payload = await getJson("/api/chart", { symbol, timeframe }, request.signal);
    if (activeRequest !== request) return;
    if (input.value === symbol) input.value = payload.symbol;
    renderChart(payload);
    activeRequest = undefined;
    showMessage("");
  } catch (error) {
    if (activeRequest !== request) return;
    activeRequest = undefined;
    if (data) {
      timeframe = data.timeframe;
      markPressed("timeframe", byId("timeframe").querySelector(`[data-timeframe="${timeframe}"]`));
    }
    showMessage(error.message || "Could not load chart.");
  }
}

getJson("/api/symbols", {})
  .then(({ symbols }) => {
    byId("favorites").replaceChildren(...symbols.map((symbol) => makeButton(symbol, () => loadChart(symbol))));
    if (activeRequest || data) return;
    const requested = new URLSearchParams(location.search).get("symbol");
    const start = requested || symbols[0];
    if (start) loadChart(start);
    else showMessage("No cached prices found.");
  })
  .catch((error) => showMessage(error.message || "Could not read the price cache."));
