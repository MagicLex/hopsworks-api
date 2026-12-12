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
  // A mitred join turns two close points far apart in value into a needle past both.
  Chart.defaults.elements.line.borderJoinStyle = "round";
  Chart.defaults.elements.line.borderCapStyle = "round";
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
  // A point of a line over time is `{ x, y }`: its value is `y`.
  const valueOf = (v) => (v != null && typeof v === "object" ? v.y : v);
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
          const value = valueOf(dataset.data[dataset.data.length - 1]);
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
        const value = valueOf(dataset.data[last]);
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
  // `options.plugins.hopsNote: { index, text, dataset = 0 }`; on a line over time `{ x, text }`,
  // the note sitting on the point nearest that time.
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
      if (!opts?.text) return;
      let index = opts.index;
      if (index == null && opts.x != null) {
        let best = Infinity;
        (chart.data.datasets[opts.dataset || 0]?.data ?? []).forEach((p, i) => {
          if (p?.y == null || Math.abs(p.x - opts.x) >= best) return;
          best = Math.abs(p.x - opts.x);
          index = i;
        });
      }
      if (index == null) return;
      const mark = chart.getDatasetMeta(opts.dataset || 0).data[index];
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

  // A line over time. The vendored Chart.js has no date adapter, so its `time` scale cannot run:
  // the x axis is linear over epoch milliseconds, with its ticks set here on the calendar.
  const DAY = 24 * 60 * 60 * 1000;
  // The steps a tick can take, finest first: [unit, count]. Counts divide their unit's parent, and
  // days restart each month, so a tick sits on a round time and on the first of a month.
  const STEPS = [
    ...[1, 2, 5, 10, 15, 30].map((n) => ["second", n]), ...[1, 2, 5, 10, 15, 30].map((n) => ["minute", n]),
    ...[1, 2, 3, 6, 12].map((n) => ["hour", n]), ...[1, 2, 4, 7, 14].map((n) => ["day", n]),
    ...[1, 2, 3, 6].map((n) => ["month", n]), ...[1, 2, 5, 10, 20, 50, 100].map((n) => ["year", n]),
  ];
  // A time's calendar fields in the viewer's zone or in UTC, and the time of given fields: a field
  // past its range carries over, and a local hour follows the zone's clock changes.
  const fields = (ms, utc) => {
    const d = new Date(ms);
    return utc
      ? [d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), d.getUTCHours(), d.getUTCMinutes(), d.getUTCSeconds()]
      : [d.getFullYear(), d.getMonth(), d.getDate(), d.getHours(), d.getMinutes(), d.getSeconds()];
  };
  const moment = (utc, y, mo = 0, d = 1, h = 0, mi = 0, sec = 0) =>
    utc ? Date.UTC(y, mo, d, h, mi, sec) : new Date(y, mo, d, h, mi, sec).getTime();
  // The ticks of one step inside a span, or null past `most` of them.
  function stepTicks([unit, n], from, to, most, utc) {
    const [y, mo, d, h, mi] = fields(from, utc);
    const at = {
      second: (k) => moment(utc, y, mo, d, h, mi, k * n),
      minute: (k) => moment(utc, y, mo, d, h, k * n),
      hour: (k) => moment(utc, y, mo, d, k * n),
      // Day steps restart on the first of each month; a tick less than a step before it is left out.
      day: (k) => {
        const per = Math.ceil(31 / n), month = Math.floor(k / per), day = 1 + (k % per) * n;
        const t = moment(utc, y, mo + month, day);
        return fields(t, utc)[2] === day && (n === 1 || moment(utc, y, mo + month + 1) - t >= (n - 0.5) * DAY) ? t : null;
      },
      month: (k) => moment(utc, y, k * n),
      year: (k) => moment(utc, Math.floor(y / n) * n + k * n),
    }[unit];
    const ticks = [];
    for (let k = 0; ; k++) {
      const t = at(k);
      if (t == null || t < from) continue;
      if (t > to) return ticks;
      // The hour a clock change skips gives the time of the hour after it: one tick, not two.
      if (t === ticks[ticks.length - 1]) continue;
      if (ticks.push(t) > most) return null;
    }
  }
  const sameDay = (a, b, utc) => fields(a, utc).slice(0, 3).join() === fields(b, utc).slice(0, 3).join();
  // Up to six ticks, about one per 70px and three at least where a step gives them: the finest
  // step that fits. Times of day over more than one day carry their date, so they get 110px.
  function clockTicks(from, to, width, utc) {
    for (const room of [70, 110]) {
      const most = Math.max(3, Math.min(6, Math.floor(width / room)));
      for (const step of STEPS) {
        const ticks = stepTicks(step, from, to, most, utc);
        if (!ticks) continue;
        const dated = !sameDay(from, to, utc) && ["second", "minute", "hour"].includes(step[0]);
        if (dated && room === 70) break;
        return { unit: step[0], ticks, dated };
      }
    }
    return { unit: "year", ticks: [], dated: false };
  }
  const clocks = new Map();
  function clock(ms, options, utc) {
    const key = JSON.stringify([options, utc]);
    if (!clocks.has(key)) clocks.set(key, new Intl.DateTimeFormat(undefined, { ...options, hourCycle: "h23", timeZone: utc ? "UTC" : undefined }));
    return clocks.get(key).format(ms);
  }
  // A tick names the part that changes from one tick to the next: the time of day under a day's
  // step, with the date alone at midnight and beside the time when the span holds several days;
  // the day, the month or the year above it, with the year whenever the span crosses one.
  function tickLabel(ms, unit, dated, years, utc) {
    const year = years ? { year: "numeric" } : {};
    if (unit === "year") return clock(ms, { year: "numeric" }, utc);
    if (unit === "month") return clock(ms, { month: "short", ...year }, utc);
    const date = { day: "numeric", month: "short", ...year };
    const [, , , h, mi, sec] = fields(ms, utc);
    if (unit === "day" || (h === 0 && mi === 0 && sec === 0)) return clock(ms, date, utc);
    return clock(ms, { ...(dated ? date : {}), hour: "2-digit", minute: "2-digit", ...(unit === "second" ? { second: "2-digit" } : {}) }, utc);
  }
  // A point's time in the tooltip and the numbers table, to the precision the points have: the
  // date when the span crosses a day, the year when it crosses one, no time when every point is
  // at midnight, no seconds when every point is on a whole minute.
  function stampOptions(points, utc) {
    if (!points.length) return {};
    const first = fields(points[0], utc), last = fields(points[points.length - 1], utc);
    const days = !sameDay(points[0], points[points.length - 1], utc);
    const whole = (count) => points.every((x) => x % 1000 === 0 && fields(x, utc).slice(-count).every((v) => v === 0));
    return {
      ...(first[0] !== last[0] ? { year: "numeric" } : {}),
      ...(days ? { day: "numeric", month: "short" } : {}),
      ...(days && whole(3) ? {} : { hour: "2-digit", minute: "2-digit", ...(whole(1) ? {} : { second: "2-digit" }) }),
    };
  }
  // Prepares a config with `time: { window, gap, utc }` (or `time: true`), whose datasets hold
  // `{ x: <epoch ms>, y }` points in any order: the points older than `window` ms before the newest
  // are dropped, and a `y: null` point goes between two points further apart than `gap` ms, which
  // breaks the line there (default: ten times the median step). Returns what is drawn: `from` and
  // `to` (ms), and the first dataset's `first` and `last` point.
  function timed(config) {
    const { window: span, gap, utc = false } = config.time === true ? {} : config.time;
    const series = config.data.datasets.map((d) =>
      (d.data ?? []).filter((p) => p && Number.isFinite(p.x) && p.y != null).sort((a, b) => a.x - b.x));
    const to = Math.max(...series.map((points) => (points.length ? points[points.length - 1].x : -Infinity)));
    const kept = series.map((points) => (span ? points.filter((p) => p.x >= to - span) : points));
    const from = Math.min(...kept.map((points) => (points.length ? points[0].x : Infinity)));
    config.data.datasets.forEach((dataset, i) => {
      const points = kept[i];
      const steps = points.slice(1).map((p, j) => p.x - points[j].x).sort((a, b) => a - b);
      const limit = gap ?? 10 * (steps[Math.floor(steps.length / 2)] ?? 0);
      const data = [];
      points.forEach((p, j) => {
        if (j && limit > 0 && p.x - points[j - 1].x > limit) data.push({ x: (p.x + points[j - 1].x) / 2, y: null });
        data.push(p);
      });
      dataset.data = data;
      dataset.spanGaps = false;
      // A dot at the first or last time sits on the plot's edge: it is drawn whole.
      dataset.clip ??= 4;
      // A point with a break on both sides has no line through it: it is drawn as a dot.
      dataset.pointRadius ??= (ctx) => {
        const all = ctx.dataset.data, j = ctx.dataIndex;
        return all[j]?.y != null && all[j - 1]?.y == null && all[j + 1]?.y == null ? 2 : 0;
      };
    });
    // With no point yet the axis is still the time axis, so the first point lands on it.
    const some = Number.isFinite(to);
    const times = [...new Set(kept.flat().map((p) => p.x))].sort((a, b) => a - b);
    const stamp = stampOptions(times, utc);
    const years = some && fields(from, utc)[0] !== fields(to, utc)[0];
    const drawn = { from: some ? from : null, to: some ? to : null, first: kept[0]?.[0] ?? null, last: kept[0]?.[kept[0].length - 1] ?? null, utc, stamp, years };
    const options = (config.options ??= {});
    const x = options.scales?.x ?? {};
    options.scales = {
      ...options.scales,
      x: {
        grid: { display: false },
        ...x,
        type: "linear",
        // One point has no span: a second around it gives the axis a width.
        min: !some ? undefined : from === to ? from - 1000 : from,
        max: some ? to : undefined,
        afterBuildTicks(scale) {
          const { unit, ticks, dated } = clockTicks(scale.min, scale.max, scale.width, utc);
          scale.$hopsUnit = unit;
          scale.$hopsDated = dated;
          scale.ticks = ticks.map((value) => ({ value }));
        },
        ticks: {
          ...x.ticks,
          // The chart keeps these options across redraws: the labels follow what it drew last
          // (`hopsTime`, set after the first layout, which reads this call's own values).
          callback(value) {
            return tickLabel(value, this.$hopsUnit, this.$hopsDated, (this.chart?.hopsTime ?? drawn).years, utc);
          },
        },
      },
    };
    const tooltip = options.plugins?.tooltip ?? {};
    options.plugins = {
      ...options.plugins,
      tooltip: {
        ...tooltip,
        callbacks: { title: (items) => clock(items[0].parsed.x, (items[0].chart?.hopsTime ?? drawn).stamp, utc), ...tooltip.callbacks },
      },
    };
    return drawn;
  }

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
    if (chart.hopsTime) {
      // A line over time has no labels: one row per time any series holds, newest last.
      const rows = new Map();
      chart.data.datasets.forEach((d, i) => {
        for (const p of d.data) {
          if (p.y == null) continue;
          if (!rows.has(p.x)) rows.set(p.x, []);
          rows.get(p.x)[i] = p.y;
        }
      });
      for (const x of [...rows.keys()].sort((a, b) => a - b)) {
        const row = body.insertRow();
        row.insertCell().textContent = clock(x, chart.hopsTime.stamp, chart.hopsTime.utc);
        chart.data.datasets.forEach((_d, i) => {
          const cell = row.insertCell();
          cell.className = "num";
          cell.textContent = rows.get(x)[i] == null ? "" : format(chart, rows.get(x)[i]);
        });
      }
      return t;
    }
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
  // and its numbers table refreshed when the figure has a `.numbers` disclosure. A config with
  // `time` is a line over time (`timed` above): the chart then holds what it drew as `hopsTime`.
  const charts = new Map();
  function draw(canvas, config) {
    const drawn = config.time ? timed(config) : null;
    let chart = charts.get(canvas);
    // A canvas redrawn on the other kind of x axis (labels, then time, or back) starts over.
    if (chart && Boolean(chart.hopsTime) !== Boolean(drawn)) {
      chart.destroy();
      chart = null;
    }
    if (chart) {
      chart.data = config.data;
      if (drawn) {
        chart.options.scales.x.min = config.options.scales.x.min;
        chart.options.scales.x.max = config.options.scales.x.max;
      }
      chart.hopsTime = drawn;
      chart.update("none");
    } else {
      chart = new Chart(canvas, config);
      chart.hopsTime = drawn;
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

  window.hopsChart = { ...tokens, tokens, draw, timed, table, colours, theme };
  colourDefaults();
})();
