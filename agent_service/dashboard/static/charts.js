// What the pages are built from: elements, numbers in words, and the charts
const SVG = 'http://www.w3.org/2000/svg';
export const DASH = '–';
const HEIGHT = 220;
const PLOT = { left: 56, right: 8, top: 22, bottom: 24 };
const asTable = new Set();
let tooltip = null;

function el(tag, attributes = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

export function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else if (name === 'class') node.className = value;
    else if (name === 'key') node.dataset.key = value;
    else if (name === 'value' || name === 'checked') node[name] = value;
    else node.setAttribute(name, value === true ? '' : value);
  }
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

const ICONS = {
  good: 'M3 8.5l3.5 3.5L13 4.5',
  ok: 'M3 8h10',
  bad: 'M8 3v6M8 12.5v.5',
  few: 'M5.5 6a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .8-1 1.7M8 12.5v.5',
  warning: 'M8 2l6.5 11.5h-13zM8 6.5v3M8 11.5v.2',
  critical: 'M5 1.5h6l3.5 3.5v6L11 14.5H5L1.5 11V5zM8 4.5v4M8 11v.2',
  stop: 'M4 4h8v8H4z',
  wait: 'M8 2a6 6 0 1 0 .01 0M8 5v3.5l2.5 1.5',
  refused: 'M4 4l8 8M12 4l-8 8',
  bell: 'M4 11V7a4 4 0 0 1 8 0v4l1.5 1.5h-11zM6.5 14.5h3',
  overview: 'M2 2h5v5H2zM9 2h5v5H9zM2 9h5v5H2zM9 9h5v5H9z',
  metrics: 'M2 14h12M4 11V8M8 11V3M12 11V6',
  waiting: 'M5.5 3h-2v11h9V3h-2M5.5 1.5h5v3h-5zM5.5 9.5l2 2 3-3.5',
  runs: 'M8 1.8a6.2 6.2 0 1 0 .01 0M6.5 5.3v5.4L11 8z',
  agents: 'M2.5 6h11v8h-11zM8 6V2.5M6 9.5v.8M10 9.5v.8',
  evaluations: 'M5.5 2h5M6.5 2v4.5L3 14h10L9.5 6.5V2M5 10.5h6',
  people: 'M6 2.5a2.5 2.5 0 1 0 .01 0M1.5 14c0-2.5 2-4 4.5-4s4.5 1.5 4.5 4M10.5 2.8a2.5 2.5 0 0 1 0 4.5M12 10.3c1.6.5 2.5 1.8 2.5 3.7',
  reviews: 'M8 1.5l5.5 2v4c0 3.5-2.3 5.8-5.5 7-3.2-1.2-5.5-3.5-5.5-7v-4zM5.5 8l2 2 3-3.5',
  record: 'M3 2h10v12H3zM5.5 5.5h5M5.5 8h5M5.5 10.5h3',
  node: 'M2 5h5M11 5h3M9 3a2 2 0 1 0 .01 0M2 11h1M7 11h7M5 9a2 2 0 1 0 .01 0',
};

export function icon(name) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(SVG, 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}

export const words = (name) => String(name).replace(/[_.-]+/g, ' ').replace(/^./, (first) => first.toUpperCase());
export const count = (n, one, many = `${one}s`) => `${n.toLocaleString('en')} ${n === 1 ? one : many}`;

export function pct(value) {
  if (value === null || value === undefined) return DASH;
  const p = value * 100;
  if (p > 0 && p < 1) return 'under 1\u00a0%';
  if (p < 100 && p > 99) return 'over 99\u00a0%';
  return `${Math.round(p)}\u00a0%`;
}

export function money(value) {
  if (value === null || value === undefined) return DASH;
  if (!value) return '$0';
  if (value >= 1) return `$${value.toFixed(2)}`;
  const digits = Math.min(8, Math.max(2, 1 - Math.floor(Math.log10(value))));
  return `$${value.toFixed(digits).replace(/(\.\d\d\d*?)0+$/, '$1')}`;
}

export function duration(seconds) {
  if (seconds === null || seconds === undefined) return DASH;
  if (seconds === 0) return '0 s';
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 90) return `${Number(seconds.toFixed(seconds < 10 ? 1 : 0))} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  if (seconds < 48 * 3600) return `${Math.round(seconds / 3600)} h`;
  return `${Math.round(seconds / 86400)} days`;
}

export function amount(value, unit) {
  if (value === null || value === undefined) return 'No data';
  if (unit === 'rate') return pct(value);
  if (unit === 'usd') return money(value);
  if (unit === 'seconds') return duration(value);
  if (unit === 'ms') return duration(value / 1000);
  return value.toLocaleString('en');
}

export const badge = (tone, glyph, words) => h('span', { class: `badge ${tone}` }, icon(glyph), words);
export const card = (...children) => h('section', { class: 'card' }, ...children);
export const empty = (words) => h('p', { class: 'empty' }, words);
export const link = (href, words, props) => h('a', { href, ...props }, words);
export const button = (words, onclick, props) => h('button', { type: 'button', onclick, ...props }, words);
export function pairs(list) {
  return h('dl', { class: 'pairs' }, list.filter((one) => one && one[1] !== null && one[1] !== undefined && one[1] !== '').map(([name, value]) => h('div', {}, h('dt', {}, name), h('dd', {}, value))));
}

export function shownValue(value) {
  if (Array.isArray(value)) return value.length ? h('ul', {}, value.map((one) => h('li', {}, shownValue(one)))) : DASH;
  if (value && typeof value === 'object') return pairs(Object.entries(value).map(([name, one]) => [words(name), shownValue(one)]));
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return value === null || value === undefined || value === '' ? DASH : String(value);
}

export function table(label, columns, rows, className = 'cards') {
  return h('div', { class: 'scroll', tabindex: 0, role: 'region', 'aria-label': label },
    h('table', { class: className },
      h('thead', {}, h('tr', {}, columns.map((name) => h('th', { scope: 'col' }, name)))),
      h('tbody', {}, rows.map((row) => h('tr', {}, row.map((cell, i) => h('td', { 'data-label': columns[i], class: cell === DASH ? 'blank' : null }, h('div', {}, cell))))))));
}

export function select(label, key, options, value, onchange) {
  const node = h('select', { key, onchange }, options.map(([own, name]) => h('option', { value: own }, name)));
  node.value = value;
  return h('label', { class: 'field' }, h('span', {}, label), node);
}

export function input(label, props) {
  return h('label', { class: 'field' }, h('span', {}, label), h('input', props));
}

export function hideTooltip() {
  tooltip?.remove();
  tooltip = null;
}

function showTooltip(anchor, row, series, format) {
  hideTooltip();
  tooltip = h('div', { class: 'tooltip' });
  tooltip.setAttribute('role', 'tooltip');
  tooltip.append(h('p', { class: 'tooltip-title' }, row.full));
  for (const one of series) {
    const line = h('p', { class: 'tooltip-row' });
    line.append(h('span', { class: `key ${one.color}` }), h('strong', {}, format(row.values[one.key])), h('span', {}, one.label));
    tooltip.append(line);
  }
  for (const mark of row.marks) tooltip.append(h('p', { class: 'tooltip-mark' }, `▾ ${mark}`));
  document.body.append(tooltip);
  const box = anchor.getBoundingClientRect();
  const width = tooltip.offsetWidth;
  const right = box.right + 8 + width < window.innerWidth;
  const left = right ? box.right + 8 : Math.max(8, box.left - width - 8);
  const top = Math.max(8, Math.min(box.top, window.innerHeight - tooltip.offsetHeight - 8));
  tooltip.style.left = `${left + window.scrollX}px`;
  tooltip.style.top = `${top + window.scrollY}px`;
}

function scale(max, whole) {
  if (!max) return { top: 1, ticks: [0, 1] };
  const rough = max / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  let step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough);
  if (whole) step = Math.max(1, Math.ceil(step));
  const count = Math.ceil(max / step - 1e-9);
  return { top: count * step, ticks: Array.from({ length: count + 1 }, (_, i) => i * step) };
}

function column(x, y, width, height, rounded) {
  const r = rounded ? Math.min(4, width / 2, height) : 0;
  return `M${x} ${y + height}V${y + r}q0 ${-r} ${r} ${-r}H${x + width - r}q${r} 0 ${r} ${r}V${y + height}Z`;
}

function draw(width, { label, rows, series, format, tick, whole }) {
  const inner = width - PLOT.left - PLOT.right;
  const tall = HEIGHT - PLOT.top - PLOT.bottom;
  const slot = inner / rows.length;
  const bar = Math.max(1, Math.min(24, slot - 2));
  const total = (row) => series.reduce((sum, one) => sum + row.values[one.key], 0);
  const { top, ticks } = scale(Math.max(...rows.map(total)), whole);
  const y = (value) => PLOT.top + tall - (value / top) * tall;
  const svg = el('svg', { width, height: HEIGHT, viewBox: `0 0 ${width} ${HEIGHT}`, role: 'group', 'aria-label': `${label}. Use the arrow keys to move between days.` });
  for (const value of ticks) {
    svg.append(el('line', { class: value ? 'grid' : 'axis', x1: PLOT.left, x2: width - PLOT.right, y1: y(value), y2: y(value) }));
    const text = el('text', { class: 'tick', x: PLOT.left - 6, y: y(value) + 4, 'text-anchor': 'end' });
    text.textContent = tick(value);
    svg.append(text);
  }
  const every = Math.ceil(rows.length / Math.max(1, Math.floor(inner / 56)));
  const hits = [];
  rows.forEach((row, i) => {
    const x = PLOT.left + i * slot + (slot - bar) / 2;
    let base = 0;
    const present = series.filter((one) => row.values[one.key] > 0);
    present.forEach((one, n) => {
      const value = row.values[one.key];
      const gap = n && (value / top) * tall > 3 ? 2 : 0;
      const height = Math.max(1, (value / top) * tall - gap);
      svg.append(el('path', { class: `mark ${one.color}`, d: column(x, y(base + value), bar, height, n === present.length - 1) }));
      base += value;
    });
    if ((rows.length - 1 - i) % every === 0) {
      const text = el('text', { class: 'tick', x: x + bar / 2, y: HEIGHT - 6, 'text-anchor': i === rows.length - 1 && rows.length > 1 ? 'end' : 'middle' });
      text.textContent = row.label;
      svg.append(text);
    }
    if (row.marks.length) {
      const at = x + bar / 2;
      svg.append(el('line', { class: 'change', x1: at, x2: at, y1: 10, y2: PLOT.top + tall }), el('path', { class: 'change-head', d: `M${at - 5} 3h10l-5 8z` }));
    }
    const said = [row.full, ...series.map((one) => `${one.label}: ${format(row.values[one.key])}`), ...row.marks].join('. ');
    const hit = el('rect', { class: 'hit', x: PLOT.left + i * slot, y: 0, width: slot, height: PLOT.top + tall, tabindex: i === rows.length - 1 ? 0 : -1, role: 'img', 'aria-label': said });
    const show = () => showTooltip(hit, row, series, format);
    hit.addEventListener('pointerenter', show);
    hit.addEventListener('pointerleave', hideTooltip);
    hit.addEventListener('focus', show);
    hit.addEventListener('blur', hideTooltip);
    hit.addEventListener('keydown', (event) => {
      const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: rows.length - 1 }[event.key];
      if (event.key === 'Escape') hideTooltip();
      if (next === undefined || !hits[next]) return;
      event.preventDefault();
      hit.setAttribute('tabindex', -1);
      hits[next].setAttribute('tabindex', 0);
      hits[next].focus();
    });
    hits.push(hit);
  });
  svg.append(...hits);
  return svg;
}

function valueTable({ label, rows, series, format }) {
  const box = h('div', { class: 'scroll' });
  box.tabIndex = 0;
  box.setAttribute('role', 'region');
  box.setAttribute('aria-label', label);
  const grid = h('table', { class: 'plain' });
  const marked = rows.some((row) => row.marks.length);
  const head = h('tr');
  for (const name of ['Day', ...series.map((one) => one.label), ...(marked ? ['What changed'] : [])]) head.append(h('th', {}, name));
  grid.append(head);
  for (const row of [...rows].reverse()) {
    const line = h('tr');
    line.append(h('td', {}, row.full), ...series.map((one) => h('td', { class: 'number' }, format(row.values[one.key]))));
    if (marked) line.append(h('td', {}, row.marks.join('. ')));
    grid.append(line);
  }
  box.append(grid);
  return box;
}

export function columnChart(spec) {
  const figure = h('figure', { class: 'chart card' });
  const head = h('figcaption', { class: 'chart-head' });
  const toggle = h('button', { class: 'quiet' });
  toggle.type = 'button';
  toggle.dataset.key = `table-${spec.id}`;
  head.append(h('h2', {}, spec.label), toggle);
  figure.append(head);
  if (spec.series.length > 1 || spec.rows.some((row) => row.marks.length)) {
    const legend = h('ul', { class: 'legend' });
    for (const one of spec.series.length > 1 ? spec.series : []) {
      const item = h('li');
      item.append(h('span', { class: `swatch ${one.color}` }), h('span', {}, one.label));
      legend.append(item);
    }
    if (spec.rows.some((row) => row.marks.length)) legend.append(h('li', {}, '▾ An agent changed'));
    figure.append(legend);
  }
  const body = h('div', { class: 'chart-body' });
  figure.append(body);
  let width = 0;
  const render = () => {
    const asRows = asTable.has(spec.id);
    toggle.textContent = asRows ? 'Show as a chart' : 'Show as a table';
    if (asRows) body.replaceChildren(valueTable(spec));
    else if (width) body.replaceChildren(draw(width, spec));
  };
  toggle.addEventListener('click', () => {
    if (!asTable.delete(spec.id)) asTable.add(spec.id);
    render();
  });
  new ResizeObserver(() => {
    if (body.clientWidth && Math.abs(body.clientWidth - width) > 1) {
      width = body.clientWidth;
      render();
    }
  }).observe(body);
  render();
  return figure;
}
