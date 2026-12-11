// The hops-design chart rules for Chart.js (static/vendor/chart.umd.min.js, loaded before
// this file). Set once here; a chart sets its data, which mark is the focus, and at most
// one note. Title, unit, source and the numbers table are HTML around the canvas
// (references/look.md, Charts).
(() => {
  const { Chart } = window;
  // The chart colours are the page's tokens (app.css and the theme in static/themes/: hops-design
  // "Chart colours"), read from CSS, so a chart follows the theme and the mode. `tokens` holds the
  // current values; `theme()` reads them again and recolours the charts already drawn.
  function hexFill(colour) {
    const m = /^#([0-9a-f]{6})$/i.exec(colour);
    if (!m) return colour;
    const n = parseInt(m[1], 16);
    return `rgba(${n >> 16}, ${(n >> 8) & 255}, ${n & 255}, 0.12)`;
  }
  function read() {
    const style = getComputedStyle(document.documentElement);
    const v = (name) => style.getPropertyValue(name).trim();
    return {
      focus: v("--chart-focus"),
      focusFill: hexFill(v("--chart-focus")),
      context: v("--chart-context"),
      contextFill: hexFill(v("--chart-context")),
      series: [v("--chart-series-1"), v("--chart-series-2")],
      danger: v("--danger"),
      muted: v("--muted"),
      grid: v("--line"),
      text: v("--text"),
      bg: v("--bg"),
    };
  }
  const tokens = read();
  const font = getComputedStyle(document.documentElement).getPropertyValue("--font").trim() || "system-ui, sans-serif";
  const NARROW = 600;
  const LABEL_GAP = 18;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  Chart.defaults.font.family = font;
  Chart.defaults.font.size = 12;
  // The chart fills its container, which sets the height (`.chart` in app.css).
  Chart.defaults.responsive = true;
  Chart.defaults.maintainAspectRatio = false;
  // Room on the right for the end labels, so they and the last tick are never clipped.
  Chart.defaults.layout.padding = { top: 16, right: 12, bottom: 0, left: 0 };
  // A short entry on the first draw; `hopsChart.draw` updates without one. Only the duration
  // is set: Chart.js reads the animation's other defaults (its `type`) from the same object.
  if (reduceMotion) Chart.defaults.animation = false;
  else Chart.defaults.animation.duration = 400;

  Chart.defaults.elements.line.borderWidth = 2;
  // A line is straight between its points. A tension curve overshoots and draws values the data
  // does not hold; a monotone one, with the points hidden, still reads as a peak between them.
  Chart.defaults.elements.line.tension = 0;
  Chart.defaults.elements.line.cubicInterpolationMode = "default";
  Chart.defaults.elements.point.radius = 0;
  Chart.defaults.elements.point.hoverRadius = 4;
  Chart.defaults.elements.bar.borderRadius = 2;
  Chart.defaults.datasets.bar.maxBarThickness = 40;

  for (const type of ["category", "linear", "logarithmic", "time", "timeseries"]) {
    const scale = Chart.defaults.scales[type];
    if (!scale) continue;
    scale.border = { display: false };
    scale.grid = { drawTicks: false };
    scale.ticks = { ...scale.ticks, padding: 8, autoSkip: true, autoSkipPadding: 12, maxRotation: 0 };
    scale.title = { ...scale.title, font: { size: 12 } };
  }
  // Bars start at zero; a line that should not sets `beginAtZero: false` and says so in its unit line.
  Chart.defaults.scales.linear.beginAtZero = true;
  // Light gridlines on the value axis only.
  Chart.defaults.scales.category.grid = { display: false };

  // The defaults that carry a colour, set from the current mode's tokens.
  function colourDefaults() {
    Chart.defaults.color = tokens.muted;
    Chart.defaults.borderColor = tokens.grid;
    Chart.defaults.elements.line.borderColor = tokens.focus;
    Chart.defaults.elements.line.backgroundColor = tokens.focusFill;
    Chart.defaults.elements.point.backgroundColor = tokens.focus;
    Chart.defaults.elements.bar.backgroundColor = tokens.focus;
    Chart.defaults.elements.arc.borderColor = tokens.bg;
    for (const type of ["category", "linear", "logarithmic", "time", "timeseries"]) {
      const scale = Chart.defaults.scales[type];
      if (!scale) continue;
      scale.grid.color = tokens.grid;
      scale.title.color = tokens.muted;
    }
    Chart.defaults.plugins.tooltip.backgroundColor = tokens.text;
    Chart.defaults.plugins.tooltip.titleColor = tokens.bg;
    Chart.defaults.plugins.tooltip.bodyColor = tokens.bg;
  }
  Chart.defaults.plugins.tooltip.padding = 8;
  Chart.defaults.plugins.tooltip.cornerRadius = 8;
  Chart.defaults.plugins.tooltip.displayColors = false;
  // The title and unit are HTML above the canvas, never drawn in it.
  Chart.defaults.plugins.title.display = false;
  Chart.defaults.plugins.subtitle.display = false;
  // A legend only with two colour classes or more: such a chart sets
  // `options.plugins.legend.display: true`, in addition to its direct labels.
  Chart.defaults.plugins.legend.display = false;
  Chart.defaults.plugins.legend.align = "start";
  Chart.defaults.plugins.legend.labels.boxWidth = 10;
  Chart.defaults.plugins.legend.labels.boxHeight = 10;

  const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
  const format = (chart, value) => (chart.options.plugins.hopsLabels?.format || number.format)(value);
  // A segment of a stacked bar: its end is not its value, so it carries no value label.
  const stacked = (meta) => Boolean(meta.vScale?.options.stacked);

  // Direct labels: each bar's value at its end, each line's name and last value just right of
  // its last point, 18px apart at least; a label that would collide with one already drawn is
  // dropped, and stacked segments carry none. The plot gives up the room on the right that the
  // widest end label needs, so none is cut at the edge. Off with `options.plugins.hopsLabels: false`.
  Chart.register({
    id: "hopsLabels",
    // `format` is a function to call per value, not a scriptable option for Chart.js to resolve.
    descriptors: { _scriptable: false, _indexable: false },
    beforeLayout(chart, _args, opts) {
      if (opts === false || opts?.display === false) return;
      const horizontal = chart.options.indexAxis === "y";
      const ctx = chart.ctx;
      ctx.save();
      ctx.font = `12px ${font}`;
      let room = 0;
      chart.data.datasets.forEach((dataset, i) => {
        const type = dataset.type || chart.config.type;
        if (type === "bar" && horizontal && !stacked(chart.getDatasetMeta(i))) {
          for (const value of dataset.data) if (value != null) room = Math.max(room, ctx.measureText(format(chart, value)).width + 8);
        } else if (type === "line") {
          const value = dataset.data[dataset.data.length - 1];
          if (value == null) return;
          const several = chart.data.datasets.length > 1;
          const text = several && dataset.label ? `${dataset.label} ${format(chart, value)}` : format(chart, value);
          room = Math.max(room, ctx.measureText(text).width + 10);
        }
      });
      ctx.restore();
      // From the chart's own padding (a number or an object), kept from the first layout, so the room
      // follows the labels when new data makes them shorter.
      chart.$hopsPadding ??= Chart.helpers.toPadding(chart.options.layout.padding);
      const { top, left, bottom, right } = chart.$hopsPadding;
      chart.options.layout.padding = { top, left, bottom, right: Math.max(right, room) };
    },
    afterDatasetsDraw(chart, _args, opts) {
      if (opts === false || opts?.display === false) return;
      const { ctx } = chart;
      const horizontal = chart.options.indexAxis === "y";
      ctx.save();
      ctx.font = `12px ${font}`;
      ctx.fillStyle = tokens.text;
      // Each label is a box: its left and right edges and the y of its middle line. A label is
      // drawn only when it is LABEL_GAP from every box already drawn, or clear of it sideways.
      const placed = [];
      const free = (box) =>
        placed.every((p) => Math.abs(p.y - box.y) >= LABEL_GAP || box.left >= p.right + 4 || box.right <= p.left - 4);
      const bars = [];
      chart.data.datasets.forEach((dataset, i) => {
        const meta = chart.getDatasetMeta(i);
        if (meta.hidden || !meta.data.length || meta.type !== "bar" || stacked(meta)) return;
        meta.data.forEach((bar, j) => {
          const value = dataset.data[j];
          if (value == null) return;
          const text = format(chart, value);
          const width = ctx.measureText(text).width;
          const box = horizontal
            ? { left: bar.x + 4, right: bar.x + 4 + width, y: bar.y }
            : { left: bar.x - width / 2, right: bar.x + width / 2, y: bar.y - 10 };
          bars.push({ value, text, bar, box });
        });
      });
      // The larger value is the more important label: it is placed first, and a smaller one that
      // would collide with it drops.
      bars.sort((a, b) => Math.abs(b.value) - Math.abs(a.value));
      for (const { text, bar, box } of bars) {
        if (!free(box)) continue;
        if (horizontal) {
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(text, bar.x + 4, bar.y);
        } else {
          ctx.textAlign = "center";
          ctx.textBaseline = "bottom";
          ctx.fillText(text, bar.x, bar.y - 4);
        }
        placed.push(box);
      }
      chart.data.datasets.forEach((dataset, i) => {
        const meta = chart.getDatasetMeta(i);
        if (meta.hidden || !meta.data.length || meta.type !== "line") return;
        const last = meta.data.length - 1;
        const point = meta.data[last];
        const value = dataset.data[last];
        if (value == null) return;
        const several = chart.data.datasets.length > 1;
        const text = several && dataset.label ? `${dataset.label} ${format(chart, value)}` : format(chart, value);
        const box = { left: point.x + 6, right: point.x + 6 + ctx.measureText(text).width, y: point.y };
        if (!free(box)) return;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(text, point.x + 6, point.y);
        placed.push(box);
      });
      ctx.restore();
    },
  });

  // One note on the chart next to the mark it is about, with a 1px leader:
  // `options.plugins.hopsNote: { index, text, dataset = 0 }`.
  Chart.register({
    id: "hopsNote",
    descriptors: { _scriptable: false, _indexable: false },
    // Room above the plot, so a note on the highest mark sits above it, clear of the line.
    beforeInit(chart, _args, opts) {
      if (!opts?.text) return;
      const options = chart.config.options;
      options.layout = { ...options.layout, padding: { ...Chart.defaults.layout.padding, ...options.layout?.padding, top: 52 } };
    },
    afterDatasetsDraw(chart, _args, opts) {
      if (!opts?.text || opts.index == null) return;
      const mark = chart.getDatasetMeta(opts.dataset || 0).data[opts.index];
      if (!mark) return;
      const { ctx, chartArea } = chart;
      ctx.save();
      ctx.font = `italic 12px ${font}`;
      const width = ctx.measureText(opts.text).width;
      // A vertical bar carries its value label above its end (hopsLabels): the leader starts
      // above that label, so the two never cross.
      const meta = chart.getDatasetMeta(opts.dataset || 0);
      const labelled =
        meta.type === "bar" && !stacked(meta) && chart.options.indexAxis !== "y" && chart.options.plugins.hopsLabels !== false;
      const clear = labelled ? 20 : 4;
      const top = mark.y - clear - 24 > 8;
      const y = top ? mark.y - clear - 24 : mark.y + 28;
      let x = mark.x + 8;
      if (x + width > chartArea.right) x = Math.max(chartArea.left, mark.x - 8 - width);
      ctx.strokeStyle = tokens.muted;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(mark.x, mark.y + (top ? -clear : 4));
      ctx.lineTo(mark.x, y + (top ? 4 : -4));
      ctx.stroke();
      ctx.fillStyle = tokens.muted;
      ctx.textBaseline = "middle";
      ctx.textAlign = "left";
      ctx.fillText(opts.text, x, y);
      ctx.restore();
    },
  });

  // A dataset's own tension or monotone setting is dropped too, in a line chart or a mixed one.
  Chart.register({
    id: "hopsStraight",
    beforeUpdate(chart) {
      for (const d of chart.config.data?.datasets ?? []) {
        if ((d.type ?? chart.config.type) !== "line") continue;
        d.tension = 0;
        d.cubicInterpolationMode = "default";
      }
    },
  });

  // Narrow widths: below 600px bars turn horizontal, so long labels sit above their bar's
  // line instead of being cut, and a pie or doughnut is drawn as sorted bars.
  // Off with `options.plugins.hopsNarrow: false`.
  Chart.register({
    id: "hopsNarrow",
    beforeInit(chart) {
      chart.$hops = { type: chart.config.type, indexAxis: chart.config.options.indexAxis };
    },
    resize(chart, { size }, opts) {
      if (opts === false) return;
      const narrow = size.width < NARROW;
      // The raw config, not the resolved options: Chart.js rebuilds the scales from it on update.
      const config = chart.config;
      const radial = ["pie", "doughnut", "polarArea"].includes(chart.$hops.type);
      const type = radial && narrow ? "bar" : chart.$hops.type;
      if (type !== "bar") {
        if (config.type !== type) {
          config.type = type;
          config.options.indexAxis = chart.$hops.indexAxis;
          chart.update("none");
        }
        return;
      }
      const axis = narrow || radial ? "y" : chart.$hops.indexAxis || "x";
      if (config.type === type && (config.options.indexAxis || "x") === axis) return;
      // Chart.js keeps the merged scales in the config: the category and value scales trade places.
      const scales = config.options.scales || {};
      if (config.type === type && scales.x && scales.y) {
        config.options.scales = {
          ...scales,
          x: { ...scales.y, axis: "x", position: "bottom" },
          y: { ...scales.x, axis: "y", position: "left" },
        };
      }
      config.type = type;
      config.options.indexAxis = axis;
      chart.update("none");
    },
  });

  // The chart's numbers as a table, for the `Numbers` disclosure under the chart.
  function table(chart, labelHeader = "") {
    const t = document.createElement("table");
    const head = t.createTHead().insertRow();
    const th = (text, num) => {
      const cell = document.createElement("th");
      cell.textContent = text;
      if (num) cell.className = "num";
      head.append(cell);
    };
    th(labelHeader);
    chart.data.datasets.forEach((d) => th(d.label || "Value", true));
    const body = t.createTBody();
    chart.data.labels.forEach((label, j) => {
      const row = body.insertRow();
      row.insertCell().textContent = label;
      chart.data.datasets.forEach((d) => {
        const cell = row.insertCell();
        cell.className = "num";
        cell.textContent = d.data[j] == null ? "" : format(chart, d.data[j]);
      });
    });
    return t;
  }

  // Draw or redraw one chart: created on the first call, updated in place without motion after,
  // and its numbers table refreshed when the figure has a `.numbers` disclosure.
  const charts = new Map();
  function draw(canvas, config) {
    let chart = charts.get(canvas);
    if (chart) {
      chart.data = config.data;
      chart.update("none");
    } else {
      chart = new Chart(canvas, config);
      charts.set(canvas, chart);
    }
    const numbers = canvas.closest("figure")?.querySelector(".numbers .table-wrap");
    if (numbers) numbers.replaceChildren(table(chart, config.labelHeader));
    return chart;
  }

  // Colours for a chart's own data: `focus` for the mark the title names, `context` for the rest,
  // `series` for two equal series, `danger` for a breach. `colours(labels, focusLabel)` colours bars.
  const colours = (labels, focusLabel) => labels.map((l) => (l === focusLabel ? tokens.focus : tokens.context));

  // Switch every chart to the page's current mode: the tokens, the defaults, and each drawn
  // chart's own colours (a dataset colour that was a token becomes that token's new value).
  function theme() {
    const from = { ...tokens, series: [...tokens.series] }, to = read();
    const pairs = new Map();
    for (const key of ["focus", "focusFill", "context", "contextFill", "danger", "muted", "grid", "text", "bg"]) pairs.set(from[key], to[key]);
    from.series.forEach((c, i) => pairs.set(c, to.series[i]));
    const swap = (c) => (Array.isArray(c) ? c.map(swap) : pairs.get(c) ?? c);
    Object.assign(tokens, to, { series: [...to.series] });
    Object.assign(window.hopsChart, tokens);
    colourDefaults();
    for (const chart of charts.values()) {
      for (const dataset of chart.data.datasets) {
        for (const key of ["backgroundColor", "borderColor", "pointBackgroundColor"]) {
          if (dataset[key] !== undefined) dataset[key] = swap(dataset[key]);
        }
      }
      // A drawn chart holds its own resolved scale colours.
      for (const scale of Object.values(chart.options.scales ?? {})) {
        if (scale.grid) scale.grid.color = tokens.grid;
        if (scale.ticks) scale.ticks.color = tokens.muted;
      }
      chart.update("none");
    }
  }

  window.hopsChart = { ...tokens, tokens, draw, table, colours, theme };
  colourDefaults();
})();
