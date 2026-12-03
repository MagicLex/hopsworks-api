// The hops-design chart rules for Chart.js (static/vendor/chart.umd.min.js, loaded before
// this file). Set once here; a chart sets its data, which mark is the focus, and at most
// one note. Title, unit, source and the numbers table are HTML around the canvas
// (references/look.md, Charts).
(() => {
  const { Chart } = window;
  // hops-design "Chart colours", light column: each at 3:1 or more on white, each pair
  // OKLab ΔE 8 or more in normal, protan and deutan vision.
  const tokens = {
    focus: "#1b7d5e",
    focusFill: "rgba(27, 125, 94, 0.12)",
    context: "#8a8a8a",
    contextFill: "rgba(138, 138, 138, 0.12)",
    series: ["#186781", "#8449bb"],
    danger: "#e7000b",
    muted: "#737373",
    grid: "#e5e5e5",
    text: "#252525",
    bg: "#ffffff",
  };
  const font = 'Inter, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
  const NARROW = 600;
  const LABEL_GAP = 18;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  Chart.defaults.font.family = font;
  Chart.defaults.font.size = 12;
  Chart.defaults.color = tokens.muted;
  Chart.defaults.borderColor = tokens.grid;
  // The chart fills its container, which sets the height (`.chart` in app.css).
  Chart.defaults.responsive = true;
  Chart.defaults.maintainAspectRatio = false;
  // Room on the right for the end labels, so they and the last tick are never clipped.
  Chart.defaults.layout.padding = { top: 16, right: 12, bottom: 0, left: 0 };
  // A short entry on the first draw; `hopsChart.draw` updates without one. Only the duration
  // is set: Chart.js reads the animation's other defaults (its `type`) from the same object.
  if (reduceMotion) Chart.defaults.animation = false;
  else Chart.defaults.animation.duration = 400;

  Chart.defaults.elements.line.borderColor = tokens.focus;
  Chart.defaults.elements.line.backgroundColor = tokens.focusFill;
  Chart.defaults.elements.line.borderWidth = 2;
  Chart.defaults.elements.line.tension = 0.25;
  Chart.defaults.elements.point.radius = 0;
  Chart.defaults.elements.point.hoverRadius = 4;
  Chart.defaults.elements.point.backgroundColor = tokens.focus;
  Chart.defaults.elements.bar.backgroundColor = tokens.focus;
  Chart.defaults.elements.bar.borderRadius = 2;
  Chart.defaults.elements.arc.borderColor = tokens.bg;
  Chart.defaults.datasets.bar.maxBarThickness = 40;

  for (const type of ["category", "linear", "logarithmic", "time", "timeseries"]) {
    const scale = Chart.defaults.scales[type];
    if (!scale) continue;
    scale.border = { display: false };
    scale.grid = { color: tokens.grid, drawTicks: false };
    scale.ticks = { ...scale.ticks, padding: 8, autoSkip: true, autoSkipPadding: 12, maxRotation: 0 };
    scale.title = { ...scale.title, color: tokens.muted, font: { size: 12 } };
  }
  // Bars start at zero; a line that should not sets `beginAtZero: false` and says so in its unit line.
  Chart.defaults.scales.linear.beginAtZero = true;
  // Light gridlines on the value axis only.
  Chart.defaults.scales.category.grid = { display: false };

  Chart.defaults.plugins.tooltip.backgroundColor = tokens.text;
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

  // Direct labels: each bar's value at its end, each line's name and last value just right of
  // its last point, 18px apart at least; a label that would collide with one already drawn is
  // dropped. The plot gives up the room on the right that the widest end label needs, so none
  // is cut at the edge. Off with `options.plugins.hopsLabels: false`.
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
        if (type === "bar" && horizontal) {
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
      const placed = [];
      const free = (x, y) => placed.every((p) => Math.abs(p.y - y) >= LABEL_GAP || Math.abs(p.x - x) >= LABEL_GAP * 3);
      chart.data.datasets.forEach((dataset, i) => {
        const meta = chart.getDatasetMeta(i);
        if (meta.hidden || !meta.data.length) return;
        if (meta.type === "bar") {
          meta.data.forEach((bar, j) => {
            const value = dataset.data[j];
            if (value == null) return;
            const text = format(chart, value);
            if (horizontal) {
              ctx.textAlign = "left";
              ctx.textBaseline = "middle";
              ctx.fillText(text, bar.x + 4, bar.y);
            } else {
              ctx.textAlign = "center";
              ctx.textBaseline = "bottom";
              ctx.fillText(text, bar.x, bar.y - 4);
            }
          });
        } else if (meta.type === "line") {
          const last = meta.data.length - 1;
          const point = meta.data[last];
          const value = dataset.data[last];
          if (value == null || !free(point.x, point.y)) return;
          const several = chart.data.datasets.length > 1;
          const text = several && dataset.label ? `${dataset.label} ${format(chart, value)}` : format(chart, value);
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(text, point.x + 6, point.y);
          placed.push({ x: point.x, y: point.y });
        }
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
      options.layout = { ...options.layout, padding: { ...Chart.defaults.layout.padding, ...options.layout?.padding, top: 36 } };
    },
    afterDatasetsDraw(chart, _args, opts) {
      if (!opts?.text || opts.index == null) return;
      const mark = chart.getDatasetMeta(opts.dataset || 0).data[opts.index];
      if (!mark) return;
      const { ctx, chartArea } = chart;
      ctx.save();
      ctx.font = `italic 12px ${font}`;
      const width = ctx.measureText(opts.text).width;
      const top = mark.y - 28 > 8;
      const y = top ? mark.y - 28 : mark.y + 28;
      let x = mark.x + 8;
      if (x + width > chartArea.right) x = Math.max(chartArea.left, mark.x - 8 - width);
      ctx.strokeStyle = tokens.muted;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(mark.x, mark.y + (top ? -4 : 4));
      ctx.lineTo(mark.x, y + (top ? 4 : -4));
      ctx.stroke();
      ctx.fillStyle = tokens.muted;
      ctx.textBaseline = "middle";
      ctx.textAlign = "left";
      ctx.fillText(opts.text, x, y);
      ctx.restore();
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

  window.hopsChart = { ...tokens, tokens, draw, table, colours };
})();
