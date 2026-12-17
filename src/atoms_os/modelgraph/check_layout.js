// Layout acceptance check: runs ELK with the same options as index.html on a graph
// from server.describe() and fails if two cards overlap or a line crosses a card.
// Usage: node check_layout.js <graph.json> [elk.bundled.js]   (prints "OK ..." or "FAIL ...")
// The graph JSON is the "graph" field of POST /api/run, or atoms_os.modelgraph.describe(). ELK comes from the
// second argument, else $ELKJS_PATH, else the npm package (npm install elkjs@0.12.0).
const ELK = require(process.argv[3] || process.env.ELKJS_PATH || 'elkjs/lib/elk.bundled.js');
const g = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));
const root = { id: 'root', layoutOptions: {
    'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.hierarchyHandling': 'INCLUDE_CHILDREN',
    'elk.edgeRouting': 'ORTHOGONAL', 'elk.json.shapeCoords': 'ROOT', 'elk.json.edgeCoords': 'ROOT',
    'elk.layered.spacing.nodeNodeBetweenLayers': '56', 'elk.spacing.nodeNode': '22',
    'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX', 'elk.padding': '[top=24,left=24,bottom=24,right=24]' },
  children: [], edges: [] };
const C = { '': root };
for (const b of g.blocks) C[b.id] = { id: 'frame:' + b.id, layoutOptions: { 'elk.padding': '[top=44,left=16,bottom=16,right=16]' }, children: [] };
for (const b of g.blocks) C[b.parent].children.push(C[b.id]);
// As the viewer: a block's inputs share one card ('inputs:<block>', 22 px per row).
const card = n => n.input ? 'inputs:' + n.block : n.name, rows = {};
for (const n of g.nodes) if (n.input) rows[card(n)] = (rows[card(n)] || 0) + 1;
for (const [id, k] of Object.entries(rows)) C[id.slice(7)].children.push({ id, width: 320, height: 46 + 22 * k });
for (const n of g.nodes) if (!n.input) C[n.block].children.push({ id: n.name, width: 200, height: n.method ? 110 : 72 });
const by = Object.fromEntries(g.nodes.map(n => [n.name, n])), seen = new Set();
for (const n of g.nodes) for (const p of n.deps) {
  const id = card(by[p]) + '>' + n.name;
  if (!seen.has(id)) { seen.add(id); root.edges.push({ id, sources: [card(by[p])], targets: [n.name] }); }
}
new ELK().layout(root).then(out => {
  const cards = [];
  const walk = x => (x.children || []).forEach(c => c.id.startsWith('frame:') ? walk(c) : cards.push(c));
  walk(out);
  const fails = [];
  for (let i = 0; i < cards.length; i++) for (let j = i + 1; j < cards.length; j++) {
    const a = cards[i], b = cards[j];
    if (a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height) fails.push(`overlap ${a.id} ${b.id}`);
  }
  for (const e of out.edges) {
    const s = e.sections[0], pts = [s.startPoint, ...(s.bendPoints || []), s.endPoint];
    for (const c of cards) {
      if (c.id === e.sources[0] || c.id === e.targets[0]) continue;
      for (let k = 0; k < pts.length - 1; k++) {  // orthogonal segment vs card interior (1 px margin)
        const p = pts[k], q = pts[k + 1];
        const x0 = Math.min(p.x, q.x), x1 = Math.max(p.x, q.x), y0 = Math.min(p.y, q.y), y1 = Math.max(p.y, q.y);
        if (x0 < c.x + c.width - 1 && x1 > c.x + 1 && y0 < c.y + c.height - 1 && y1 > c.y + 1) { fails.push(`line ${e.id} crosses ${c.id}`); break; }
      }
    }
  }
  console.log(fails.length ? 'FAIL ' + fails.join('; ') : `OK ${cards.length} cards, ${out.edges.length} lines, no overlaps, no line through a card`);
}).catch(e => console.log('FAIL ' + e));
