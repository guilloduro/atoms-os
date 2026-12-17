// Sweep view: nested range loops over inputs, objectives to max/min, Pareto front, linked plots.
// Shares G, IN, CFG, byName, fmt, el, $ with the main script.
const SW = { ranges: {}, objectives: null, result: null, x: '', y: '', z: '', color: '' };
const cv = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const AX = { gridcolor: cv('--plot-grid'), zerolinecolor: cv('--plot-grid'), linecolor: cv('--plot-grid'), tickfont: { size: 11 } };
const BASE = { paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)', margin: { l: 70, r: 20, t: 20, b: 50 },
               font: { color: cv('--plot-text'), family: 'system-ui, -apple-system, Segoe UI, sans-serif', size: 12 } };
const PCFG = { displaylogo: false, responsive: true };
const ACCENT = cv('--accent'), DIM = cv('--plot-dim');

function setTab(tab) {
  document.body.dataset.tab = tab;
  $('#tabModel').classList.toggle('on', tab === 'model');
  $('#tabSweep').classList.toggle('on', tab === 'sweep');
  for (const [id, view] of [['tabModel', 'model'], ['tabSweep', 'sweep']]) $('#' + id).setAttribute('aria-pressed', String(tab === view));
  if (tab === 'sweep') {
    buildSweepForm();
    if (SW.result) drawSweep();
  } else if (tab === 'model' && !touched) {
    fit();
  }
}
$('#tabModel').onclick = () => setTab('model');
$('#tabSweep').onclick = () => setTab('sweep');

const inputs = () => G.nodes.filter(n => n.input);
const outputs = () => G.nodes.filter(n => !n.input);
const label = name => byName[name] ? `${name} [${byName[name].unit}]` : name;

function rangeCount(r) { const [a, b, s] = r.map(Number); return s > 0 && b >= a ? Math.floor((b - a) / s + 1e-9) + 1 : 0; }

function buildSweepForm() {
  if (!SW.objectives) SW.objectives = Object.fromEntries((G.finals || [G.final]).filter(Boolean).map(f => [f, 'min']));
  // Forget ranges and objectives for quantities the current methods do not have.
  for (const k of Object.keys(SW.ranges)) if (!byName[k] || !byName[k].input) delete SW.ranges[k];
  for (const k of Object.keys(SW.objectives)) if (!byName[k] || byName[k].input) delete SW.objectives[k];
  const box = $('#swInputs'); box.innerHTML = '';
  for (const n of inputs()) {
    const on = !!SW.ranges[n.name];
    const row = el('div', 'sw-row' + (on ? ' on' : ''));
    const cb = el('input'); cb.type = 'checkbox'; cb.checked = on;
    const head = el('label', 'sw-head'); head.append(cb, el('span', 'nm', n.name), el('span', 'u', n.unit));
    row.append(head);
    if (on) {
      const r = SW.ranges[n.name], fields = el('div', 'sw-range');
      ['from', 'to', 'step'].forEach((lab, i) => {
        const f = el('input'); f.type = 'number'; f.value = r[i]; f.step = 'any';
        f.oninput = () => { r[i] = f.value; countDesigns(); cnt.textContent = rangeCount(r) + ' values'; };
        fields.append(el('span', 'lab', lab), f);
      });
      const cnt = el('span', 'cnt', rangeCount(r) + ' values');
      row.append(fields, cnt);
    }
    cb.onchange = () => {
      if (cb.checked) {
        const v = Number(IN[n.name]) || 0, to = v ? v * 2 : 10;
        SW.ranges[n.name] = [v, to, +((to - v) / 10).toPrecision(3)];
      } else delete SW.ranges[n.name];
      buildSweepForm();
    };
    box.append(row);
  }
  const ob = $('#swObjectives'); ob.innerHTML = '';
  for (const n of outputs()) {
    const row = el('div', 'sw-obj'), s = el('select');
    for (const [v, t] of [['', '-'], ['max', 'Maximise'], ['min', 'Minimise']]) {
      const o = el('option', '', t); o.value = v; o.selected = (SW.objectives[n.name] || '') === v; s.append(o);
    }
    s.onchange = () => { if (s.value) SW.objectives[n.name] = s.value; else delete SW.objectives[n.name]; };
    row.append(el('span', 'nm', n.name), s);
    ob.append(row);
  }
  const methods = G.nodes.filter(n => n.method).map(n => `${n.name}: ${n.method.options.find(o => o[0] === n.method.active)[1]}`);
  $('#swMethods').textContent = methods.length ? 'Methods (set in Model): ' + methods.join('; ') : '';
  countDesigns();
}

function countDesigns() {
  const total = Object.values(SW.ranges).reduce((p, r) => p * rangeCount(r), 1);
  $('#swCount').textContent = Object.keys(SW.ranges).length ? total.toLocaleString('en-US') + ' designs' : 'Tick at least one input to sweep';
  $('#swRun').disabled = !Object.keys(SW.ranges).length || total > 100000;
}

$('#swRun').onclick = async () => {
  $('#swStatus').textContent = 'Running';
  const body = { config: CFG, inputs: IN, ranges: SW.ranges, objectives: SW.objectives };
  const r = await (await fetch('/api/sweep', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
  if (r.error) { $('#swStatus').textContent = r.error; return; }
  SW.result = r;
  const objs = Object.keys(r.objectives);
  SW.x = objs[0] || r.swept[0]; SW.y = objs[1] || (objs[0] && r.swept[0] !== SW.x ? r.swept[0] : r.columns[0]);
  if (objs.length === 1) { SW.x = r.swept[0]; SW.y = objs[0]; }
  SW.z = ''; SW.color = r.swept.find(s => s !== SW.x && s !== SW.y) || '';
  drawSweep();
};

function axisPicker(id, value, allowNone) {
  const s = $(id); s.innerHTML = '';
  const cols = SW.result.columns.filter(c => c in byName);
  if (allowNone) { const o = el('option', '', 'none'); o.value = ''; s.append(o); }
  for (const c of cols) { const o = el('option', '', c); o.value = c; o.selected = c === value; s.append(o); }
}

function drawSweep() {
  const r = SW.result, rows = r.rows, front = new Set(r.pareto), objs = Object.keys(r.objectives);
  $('#swStatus').textContent = `${rows.length.toLocaleString('en-US')} designs in ${r.seconds} s` +
    (r.failed.length ? `, ${r.failed.length} failed (${r.failed[0].error})` : '') +
    (objs.length ? `, ${front.size} on the Pareto front` : '');
  $('#swEmpty').style.display = 'none';
  axisPicker('#swX', SW.x); axisPicker('#swY', SW.y); axisPicker('#swZ', SW.z, true); axisPicker('#swC', SW.color, true);

  // Parallel coordinates: swept inputs then objectives. Pareto designs drawn last, in the accent colour.
  const order = rows.map((_, i) => i).sort((a, b) => front.has(a) - front.has(b));
  const dims = [...r.swept, ...objs.filter(o => !r.swept.includes(o))].map(c => ({
    label: c, values: order.map(i => rows[i][c]),
  }));
  Plotly.react('swPar', [{
    type: 'parcoords', dimensions: dims,
    line: { color: order.map(i => front.has(i) ? 1 : 0), colorscale: [[0, DIM], [1, ACCENT]], cmin: 0, cmax: 1 },
    labelangle: -18, labelside: 'top', labelfont: { size: 11.5, color: cv('--plot-text') }, tickfont: { size: 10, color: cv('--plot-text') }, rangefont: { size: 10, color: cv('--plot-dim') },
  }], { ...BASE, margin: { l: 60, r: 90, t: 70, b: 20 } }, PCFG);

  // Scatter (2D, or 3D when a Z axis is chosen). Grey = all designs, accent = Pareto front.
  const rest = rows.map((_, i) => i).filter(i => !front.has(i));
  const fr = [...front].sort((a, b) => rows[a][SW.x] - rows[b][SW.x]);
  const hover = i => r.swept.map(s => `${s} = ${fmt(rows[i][s])}`).concat(objs.map(o => `${o} = ${fmt(rows[i][o])}`)).join('<br>');
  const restMarker = SW.color
    ? { size: 5, color: rest.map(i => rows[i][SW.color]), colorscale: [[0, '#2c3a55'], [1, '#9fb7d9']], showscale: true,
        colorbar: { title: { text: SW.color, side: 'right' }, thickness: 10, outlinewidth: 0, tickfont: { size: 10 } } }
    : { size: 5, color: DIM };
  const three = !!SW.z;
  const t = (idx, extra) => ({
    x: idx.map(i => rows[i][SW.x]), y: idx.map(i => rows[i][SW.y]), ...(three ? { z: idx.map(i => rows[i][SW.z]) } : {}),
    text: idx.map(hover), hoverinfo: 'text', customdata: idx, type: three ? 'scatter3d' : 'scattergl', ...extra,
  });
  const traces = [
    t(rest, { mode: 'markers', name: 'All designs', marker: three ? { ...restMarker, size: 3 } : restMarker }),
    t(fr, { mode: objs.length >= 2 && !three ? 'lines+markers' : 'markers', name: 'Pareto front',
            marker: { size: three ? 4 : 8, color: ACCENT, line: { color: '#0e1014', width: 1 } }, line: { color: ACCENT, width: 2 } }),
  ];
  const layout = three
    ? { ...BASE, margin: { l: 0, r: 0, t: 10, b: 0 }, showlegend: true, legend: { x: 0, y: 1 },
        scene: { xaxis: { ...AX, title: label(SW.x) }, yaxis: { ...AX, title: label(SW.y) }, zaxis: { ...AX, title: label(SW.z) }, bgcolor: 'rgba(0,0,0,0)' } }
    : { ...BASE, showlegend: true, legend: { x: 0, y: 1.08, orientation: 'h' },
        xaxis: { ...AX, title: { text: label(SW.x) } }, yaxis: { ...AX, title: { text: label(SW.y) } } };
  Plotly.react('swScatter', traces, layout, PCFG).then(gd => {
    gd.removeAllListeners && gd.removeAllListeners('plotly_click');
    gd.on('plotly_click', e => { const i = e.points[0].customdata; if (i !== undefined) openDesign(rows[i]); });
  });

  // Pareto table, best first on the first objective.
  const tb = $('#swTable'); tb.innerHTML = '';
  const cols = [...r.swept, ...objs.filter(o => !r.swept.includes(o))];
  const head = el('tr'); cols.forEach(c => head.append(el('th', '', c))); tb.append(head);
  const first = objs[0], sense = r.objectives[first];
  const list = (objs.length ? [...front] : rows.map((_, i) => i).slice(0, 200))
    .sort((a, b) => first ? (sense === 'max' ? rows[b][first] - rows[a][first] : rows[a][first] - rows[b][first]) : 0);
  for (const i of list) {
    const tr = el('tr'); cols.forEach(c => tr.append(el('td', '', fmt(rows[i][c]))));
    tr.onclick = () => openDesign(rows[i]); tb.append(tr);
  }
  $('#swTableTitle').textContent = objs.length ? `Pareto front (${front.size} designs). Click one to open it in the model.` : 'Designs';
}

['#swX', '#swY', '#swZ', '#swC'].forEach((id, k) => $(id).onchange = () => {
  SW[['x', 'y', 'z', 'color'][k]] = $(id).value; drawSweep();
});

function openDesign(row) {
  for (const n of inputs()) if (row[n.name] !== undefined) IN[n.name] = row[n.name];
  sig = ''; setTab('model'); runModel();
}
