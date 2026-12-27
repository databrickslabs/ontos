  <script>
  /* ───────── Data: every illustrative example lives here; captions read their numbers from these arrays ───────── */
  const cap = s => (s ? s[0].toUpperCase() + s.slice(1) : s);
  const STATUS = { today: 'Today', progress: 'In progress', exploring: 'Exploring', next: 'Next' };

  // 01 · six terms and how much structure each step adds. Positions per state: tags, glossary, taxonomy, ontology, knowledge system.
  const WI = (() => {
    const row = i => [110 + i * 196, 215], gl = i => [150, 60 + i * 62];
    const C = [
      ['party', 'Party', 'Any person or organisation we deal with', [250, 90], [180, 60]],
      ['customer', 'Customer', 'A party that buys from us', [250, 215], [180, 165]],
      ['member', 'Loyalty member', 'A customer enrolled in the loyalty programme', [250, 340], [180, 270]],
      ['order', 'Order', 'A request by a customer to buy products', [620, 90], [560, 165]],
      ['product', 'Product', 'Something we sell', [820, 90], [900, 75]],
      ['store', 'Store', 'A place where we sell', [1020, 90], [900, 255]],
    ];
    const nodes = C.map(([id, label, def, tax, onto], i) => ({ id, label, def, kind: 'class', pos: [row(i), gl(i), tax, onto, onto] }));
    const fixed = (p, from) => [p, p, p, from === 3 ? p : p, p];
    nodes.push({ id: 'cid', label: 'customer id', sub: 'string · exactly 1', kind: 'prop', from: 3, pos: fixed([430, 270], 3) });
    [['ana', 'Ana Silva', [180, 380]], ['o8812', 'Order 8812', [560, 380]], ['lis', 'Store Lisbon-04', [900, 380]]]
      .forEach(([id, label, p]) => nodes.push({ id, label, kind: 'inst', from: 4, pos: fixed(p, 4) }));
    const edges = [
      ['member', 'customer', 'sub', 2], ['customer', 'party', 'sub', 2],
      ['customer', 'order', 'places', 3], ['order', 'product', 'contains', 3], ['order', 'store', 'sold at', 3], ['customer', 'cid', 'has property', 3],
      ['ana', 'o8812', 'places', 4], ['o8812', 'lis', 'sold at', 4], ['ana', 'member', 'a', 4], ['o8812', 'order', 'a', 4], ['lis', 'store', 'a', 4],
    ].map(([a, b, label, from]) => ({ id: `${a}>${b}`, a, b, label, from }));
    const at = s => edges.filter(e => e.from <= s);
    return { nodes, edges, at, classes: nodes.filter(n => n.kind === 'class').length, insts: nodes.filter(n => n.kind === 'inst').length };
  })();

  // 02 · the triple, the Turtle that writes it, and the W3C stack.
  const RD = {
    nodes: [['lm', 'ex:LoyaltyMember', [130, 70], 0], ['cu', 'ex:Customer', [420, 70], 0], ['lab', '"Customer"@en', [420, 165], 1],
      ['cid', 'ex:customerId', [140, 185], 1], ['xsd', 'xsd:string', [140, 262], 1]],
    edges: [['lm', 'cu', 'rdfs:subClassOf', 0], ['cu', 'lab', 'rdfs:label', 1], ['cid', 'cu', 'rdfs:domain', 1], ['cid', 'xsd', 'rdfs:range', 1]],
    code: ['@prefix ex:   <https://example.com/retail/> .', '@prefix skos: <http://www.w3.org/2004/02/skos/core#> .', '',
      'ex:LoyaltyMember rdfs:subClassOf ex:Customer .', 'ex:Customer a owl:Class ;', '    rdfs:label "Customer"@en ;',
      '    skos:definition "A party that buys from us"@en .', 'ex:customerId a owl:DatatypeProperty ;', '    rdfs:domain ex:Customer ;', '    rdfs:range xsd:string .'],
    tripleLine: 3,
    stack: [['RDF', 'Facts as subject, predicate, object', 'Stores every ontology and link'], ['RDFS', 'Classes, properties, hierarchies', 'Concept and property trees'],
      ['OWL', 'Richer rules for classes and properties', 'Imported ontologies, as-is'], ['SKOS', 'Concept schemes, labels, matches', 'Glossaries and alignments'],
      ['SHACL', 'Shapes that valid data must fit', 'Exported shapes; rules next'], ['SPARQL', 'The query language for graphs', 'Queries over the graph, also via MCP']],
    formats: ['Turtle', 'RDF/XML', 'JSON-LD'],
  };

  // 03 · one product tree. uc: the object lives in Unity Catalog, so the meaning can be written back.
  const SL = (() => {
    const N = [
      ['p', 0, 'Customer 360', null, 236, true], ['c1', 1, 'Customer profile v2.1', 'p', 131, true], ['c2', 1, 'Loyalty v1.0', 'p', 341, true],
      ['a1', 2, 'crm.customers', 'c1', 87, true], ['a2', 2, 'crm.customer_addresses', 'c1', 175, true], ['a3', 2, 'loyalty.members', 'c2', 297, true],
      ['a4', 2, 'Salesforce · Account', 'c2', 385, false],
      ['k1', 3, 'cust_id', 'a1', 60, true], ['k2', 3, 'email', 'a1', 114, true], ['k3', 3, 'member_cust', 'a3', 270, true], ['k4', 3, 'tier', 'a3', 324, true],
    ].map(([id, level, label, parent, y, uc]) => ({ id, level, label, parent, y, uc }));
    const prop = ['k1', 'k3'];
    return { N, prop, concept: 'Customer', property: 'customer id', LEVELS: ['Data product', 'Contracts', 'Assets', 'Columns'],
      inherited: N.filter(n => n.level > 0).length, back: N.filter(n => n.level === 2 && n.uc).length, kept: N.filter(n => n.level === 2 && !n.uc).length };
  })();

  // 04 · three schemas, the drafted terms, and the mapper's suggestions (scores illustrative).
  const BM = {
    tables: [['crm.customers', ['cust_id', 'email', 'loyalty_tier']], ['sales.orders', ['order_id', 'cid', 'order_total']], ['ops.stores', ['store_no', 'city']]],
    terms: [['Customer', 'c', 'crm.customers'], ['Order', 'c', 'sales.orders'], ['Store', 'c', 'ops.stores'], ['Loyalty tier', 'c', 'loyalty_tier', 'changed to a property'],
      ['customer id', 'p', 'cust_id, cid'], ['email', 'p', 'email'], ['order total', 'p', 'order_total'], ['store number', 'p', 'store_no']],
    maps: [['Customer 360', 'data product', 'c', 'Customer', 0.92], ['Sales performance', 'data product', 'c', 'Order', 0.88],
      ['Orders v1.3', 'contract', 'c', 'Order', 0.95], ['sales.orders.cid', 'column', 'p', 'customer id', 0.81]],
  };

  // 05 · one marketing slice: five questions, eight terms, the source behind each term (none for Consent yet).
  const DS = (() => {
    const T = [['Customer', 'crm', 'customers'], ['Loyalty member', 'loyalty', 'members'], ['Order', 'sales', 'orders'], ['Product', 'sales', 'products'],
      ['Store', 'ops', 'stores'], ['Churn', 'ml', 'churn'], ['Revenue', 'finance', 'revenue'], ['Consent', null, null]];
    const Q = [['Which loyalty members churned last quarter?', ['Loyalty member', 'Churn']], ['What is revenue per store this month?', ['Revenue', 'Store']],
      ['Which customers ordered in two or more stores?', ['Customer', 'Order', 'Store']], ['Which products are most often returned?', ['Product', 'Order']],
      ['Which customers opted out of email?', ['Customer', 'Consent']]];
    const sourced = new Set(T.filter(t => t[1]).map(t => t[0]));
    const ok = Q.map(q => q[1].every(t => sourced.has(t)));
    return { T, Q, ok, covered: ok.filter(Boolean).length, gaps: T.filter(t => !t[1]).map(t => t[0]), uses: d3.sum(Q, q => q[1].length) };
  })();

  // 06 · the shipped industry ontology library (counted from the registry) and one illustrative alignment.
  const LIB = { verticals: 10, ontologies: 39, examples: ['FIBO', 'GS1', 'schema.org', 'SNOMED CT', 'BFO'] };
  const OV = (() => {
    const N = [
      ['member', 'Loyalty member', 2, 150], ['customer', 'Customer', 2, 370], ['order', 'Order', 2, 590], ['product', 'Product', 2, 810], ['store', 'Store', 2, 1030],
      ['person', 'schema:Person', 1, 370], ['sorder', 'schema:Order', 1, 590], ['sproduct', 'schema:Product', 1, 810], ['sstore', 'schema:Store', 1, 1030],
      ['role', 'bfo:role', 0, 150], ['material', 'bfo:material entity', 0, 590],
    ].map(([id, label, band, x]) => ({ id, label, band, x, y: [75, 215, 365][band] }));
    const E = [['member', 'customer', 'subClassOf', 0], ['customer', 'person', 'role of', 2], ['order', 'sorder', 'exactMatch', 2], ['product', 'sproduct', 'exactMatch', 2],
      ['store', 'sstore', 'exactMatch', 2], ['person', 'material', 'subClassOf', 3], ['sproduct', 'material', 'subClassOf', 3], ['customer', 'role', 'subClassOf', 3]]
      .map(([a, b, label, from]) => ({ id: `${a}>${b}`, a, b, label, from }));
    return { N, E, BANDS: [['Upper ontology', 'BFO'], ['Industry ontology', 'schema.org'], ['Your domain slice', 'retail marketing']], inherited: ['name', 'email', 'address'] };
  })();

  // 07 · one question, eight products, four matchers. Scores are illustrative; 0 means no match.
  const DI = (() => {
    const P = [
      ['churn', 'Customer churn risk scores', 'Marketing', [0, 0.45, 0.95, 0.91]], ['loyalty', 'Loyalty programme activity', 'Marketing', [0, 0, 0.7, 0.74]],
      ['c360', 'Customer 360', 'Customer', [0, 0.4, 0.6, 0.68]], ['clv', 'Customer lifetime value', 'Finance', [0, 0.4, 0.5, 0.62]],
      ['tickets', 'Support tickets by customer', 'Service', [0, 0.35, 0.3, 0.55]], ['region', 'Customers by region', 'Sales', [0.5, 0.5, 0.4, 0.35]],
      ['leave', 'Employee leave management', 'HR', [0.5, 0.5, 0, 0.18]], ['footfall', 'Store footfall', 'Operations', [0, 0, 0, 0.12]],
    ].map(([id, name, domain, s]) => ({ id, name, domain, s }));
    const rank = k => [...P].sort((a, b) => b.s[k] - a.s[k] || a.name.localeCompare(b.name));
    return { P, rank, question: 'Which customers are likely to leave us?',
      how: ['exact words: customers, leave', 'similar spellings: customer ≈ customers', 'concepts via the ontology: Churn, Customer', 'embedding similarity · in progress'] };
  })();

  // 08 · what the same ontology can drive, and where each use stands in Ontos.
  const IB = {
    tip: ['Semantic discovery', 'Concept search today; vector similarity in progress', 'today'],
    layers: [['Business rules and data quality', 'SHACL shapes on properties', 'exploring'], ['Pipeline validation', 'Semantic checks on joins and lineage', 'exploring'],
      ['Actions', 'Conditions that trigger automations', 'exploring'], ['Access policies', 'ODRL, compiled per platform', 'progress'],
      ['Authority', 'Who or what may decide, for agents', 'progress'], ['Open marketplaces', 'Offerings described by meaning', 'exploring'],
      ['Agents via MCP', 'One source of truth for every agent', 'today']],
    groups: [[], [0, 1], [2, 3, 4], [5, 6]],
  };

  // 09 · one SHACL shape, four columns; three carry the property. Counts are illustrative.
  const RU = {
    shape: ['ex:CustomerIdShape a sh:PropertyShape ;', '    sh:path ex:customerId ;', '    sh:minCount 1 ;', '    sh:datatype xsd:string ;',
      '    sh:pattern "^[0-9]{8,}$" ;', '    sh:message "Customer id: required, 8+ digits" .'],
    rules: ['required', '8+ digits'],
    cols: [['crm.customers.cust_id', true, 0, 1204880], ['sales.orders.cid', true, 312, 84113], ['loyalty.members.member_cust', true, 41, 260455],
      ['support.tickets.customer_ref', false, null, null]],
  };

  // 10 · a threshold that triggers an action, and an agent request resolved against an authority relation.
  const AA = { metric: 'Churn risk · Gold segment', before: 0.42, after: 0.78, threshold: 0.7,
    effects: ['Notify the product owner', 'Call the CRM retention API'],
    ask: 15, limit: 10, dna: 0.12, dnaMax: 0.2, affirmed: [3, 3], owner: 'Marketing', customers: 120 };

  // 11 · one policy, resolved by meaning, compiled per platform.
  const PO = {
    assets: [['crm.customers', 'UC'], ['loyalty.members', 'UC'], ['support.tickets', 'UC'], ['sf.contacts', 'Snowflake'], ['sf.leads', 'Snowflake']],
    rule: [['permission', 'read'], ['assignee', 'Analysts'], ['target', 'linked to ◆ Personal data'], ['duty', 'mask ● email, ● phone']],
    targets: [['Unity Catalog', 'grants + column masks', 'Direct'], ['Snowflake', 'role + masking policy', 'Direct'], ['Git', 'YAML in a pull request', 'Indirect'], ['Webhook', 'script or ticket', 'Manual']],
  };

  // 12 · three candidate joins. Name similarity is computed below; properties come from semantic links.
  const PL = {
    joins: [['sales.orders.cid', 'crm.customers.cust_id', 'customer id', 'customer id', 'ok', 'Meaningful join'],
      ['dw.fact_sales.store_key', 'ops.stores.store_id', 'store surrogate key', 'store id', 'bad', 'Same concept, different identifiers'],
      ['crm.customers.email', 'marketing.leads.contact', 'email', 'email', 'warn', 'Meaningful, but personal data: needs an agreement']],
  };
  function levSim(a, b) {
    const m = a.length, n = b.length, d = d3.range(n + 1);
    for (let i = 1; i <= m; i++) {
      let prev = d[0]; d[0] = i;
      for (let j = 1; j <= n; j++) { const t = d[j]; d[j] = Math.min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1)); prev = t; }
    }
    return 1 - d[n] / Math.max(m, n);
  }
  PL.joins.forEach(j => { j.sim = levSim(j[0].split('.').at(-1), j[1].split('.').at(-1)); });

  // 13 · one agent task, six stages, each answered through MCP. Tool names are the shipped ones where they exist.
  const AG = {
    task: 'Agent task: prepare a retention campaign for Gold customers',
    stages: [['Understand', 'search_glossary_terms', '"churn"', 'Churn: a customer who stops buying for 90 days', 'today'],
      ['Find', 'find_entities_by_concept', 'Churn', 'Customer churn risk scores, owned by Marketing', 'today'],
      ['Access', 'access check', 'churn risk scores', 'Allowed until 3 Feb, under an agreement', 'progress'],
      ['Decide', 'authority resolution', 'a 15% offer', 'Up to 10%; escalate the rest', 'progress'],
      ['Validate', 'join validation', 'cid ⋈ cust_id', 'Same property: customer id', 'exploring'],
      ['Deliver', 'create_draft_data_product', 'retention list', 'Draft created, review requested', 'today']],
    groups: [[0, 1], [2, 3], [4, 5]],
  };

  // Facts and title claims.
  (() => {
    fact('wi.classes', WI.classes);
    fact('lib.verticals', LIB.verticals);
    fact('lib.ontologies', LIB.ontologies);
    fact('sl.inherited', SL.inherited);
    fact('ds.covered', DS.covered);
    fact('ds.questions', DS.Q.length);
    fact('ds.gap', DS.gaps.join(', '));
    fact('di.question', DI.question);
    fact('ru.cols', RU.cols.filter(c => c[1]).length);
    fact('ag.stages', AG.stages.length);
    claim(WI.nodes.filter(n => n.kind === 'class').every(n => String(n.pos[3]) === String(n.pos[4])), 'what-is: adding instances leaves the ontology where it was');
    claim(SL.N.filter(n => n.level > 0).every(n => SL.N.some(p => p.id === n.parent)), 'semantic-links: every inherited node hangs off the product tree');
    claim(DS.Q.every(q => q[1].every(t => DS.T.some(x => x[0] === t))), 'domain-slice: every question uses terms of the slice');
    claim(DI.rank(2)[0].id === 'churn' && DI.rank(3)[0].id === 'churn' && DI.rank(0).slice(0, 2).some(p => p.id === 'leave'),
      'discovery: meaning puts churn first, while keywords surface HR leave');
    claim(PL.joins[1].sim > PL.joins[0].sim, 'pipelines: the misleading pair looks more alike by name than the meaningful one');
    claim(AA.after > AA.threshold && AA.before < AA.threshold && AA.dna <= AA.dnaMax, 'actions-authority: the metric crosses its threshold and the relation is within its limit');
  })();
  </script>

  <script>
  /* ───────── Shared drawing: pills, clipped edges, status chips ───────── */
  const STAT_COL = () => ({ today: COL.ok, progress: COL.accent, exploring: COL.muted, next: COL.muted });
  // A rounded label box centred on (x, y); returns its half-sizes so edges can stop at its border.
  function pill(g, x, y, text, { color = COL.cat[3], size = 13, mono = false, weight = 600, h = 32, op = 0.18, dash = null } = {}) {
    const w = textW(text, size, { weight, mono }) + 28;
    const s = g.append('g').attr('transform', `translate(${x},${y})`);
    s.append('rect').attr('x', -w / 2).attr('y', -h / 2).attr('width', w).attr('height', h).attr('rx', h / 2)
      .attr('fill', d3.color(color).copy({ opacity: op })).attr('stroke', color).attr('stroke-width', 1.5).attr('stroke-dasharray', dash);
    const t = s.append('text').attr('text-anchor', 'middle').attr('y', size * 0.36).attr('font-size', size).attr('font-weight', weight).attr('fill', COL.ink).text(text);
    if (mono) t.attr('class', 'mono');
    return { g: s, hw: w / 2, hh: h / 2, w };
  }
  function clipTo(c, hw, hh, t) {
    const dx = t[0] - c[0], dy = t[1] - c[1];
    if (!dx && !dy) return c;
    const k = Math.min(dx ? hw / Math.abs(dx) : Infinity, dy ? hh / Math.abs(dy) : Infinity, 1);
    return [c[0] + dx * k, c[1] + dy * k];
  }
  const seg = (A, a, B, b, pad = 4) => [clipTo(A, a.hw + pad, a.hh + pad, B), clipTo(B, b.hw + pad + 3, b.hh + pad + 3, A)];
  function statusChip(g, x, y, key, { anchor = 'start', size = 10.5 } = {}) {
    const text = STATUS[key], col = STAT_COL()[key], w = textW(text, size, { weight: 700 }) + 16;
    const x0 = anchor === 'end' ? x - w : anchor === 'middle' ? x - w / 2 : x;
    const s = g.append('g').attr('transform', `translate(${x0},${y - 10})`);
    s.append('rect').attr('width', w).attr('height', 20).attr('rx', 10).attr('fill', key === 'exploring' || key === 'next' ? 'none' : d3.color(col).copy({ opacity: 0.2 }))
      .attr('stroke', col).attr('stroke-dasharray', key === 'exploring' || key === 'next' ? '3 3' : null);
    s.append('text').attr('x', w / 2).attr('y', 14).attr('text-anchor', 'middle').attr('font-size', size).attr('font-weight', 700).attr('fill', COL.ink).text(text);
    return { g: s, w };
  }
  const hexPath = r => d3.range(6).map(k => { const a = Math.PI / 6 + k * Math.PI / 3; return `${k ? 'L' : 'M'}${(r * Math.cos(a)).toFixed(2)},${(r * Math.sin(a)).toFixed(2)}`; }).join('') + 'Z';
  const header = (svg, x, y, text, anchor = 'start') => svg.append('text').attr('x', x).attr('y', y).attr('text-anchor', anchor).attr('font-size', 11.5)
    .attr('font-weight', 700).attr('letter-spacing', '.12em').attr('fill', COL.muted).text(text.toUpperCase());
  const elbow = (x1, y1, x2, y2, mx = (x1 + x2) / 2) => (y1 === y2 ? `M${x1},${y1}H${x2}` : `M${x1},${y1}H${mx}V${y2}H${x2}`);
  const setCap = (slide, id, [what, num]) => { slide.querySelector(`#${id}-what`).textContent = what; slide.querySelector(`#${id}-num`).innerHTML = num; };

  /* ───────── 00 · cover: three bands of an aligned ontology, drawn small ───────── */
  registerViz('cover', slide => {
    const svg = svgIn(slide.querySelector('#cover-art'), 1000, 625), g = svg.append('g').attr('transform', 'translate(-20,95) scale(0.92)');
    const Y = [75, 215, 365], by = Object.fromEntries(OV.N.map(n => [n.id, n]));
    OV.E.forEach(e => { const a = by[e.a], b = by[e.b]; g.append('line').attr('x1', a.x).attr('y1', a.y).attr('x2', b.x).attr('y2', b.y).attr('stroke', COL.faint).attr('stroke-width', 2); });
    OV.N.forEach(n => g.append('path').attr('transform', `translate(${n.x},${n.y})`).attr('d', hexPath(n.band === 2 ? 20 : 16))
      .attr('fill', [COL.cat[4], COL.cat[0], COL.cat[3]][n.band]).attr('stroke', COL.stage).attr('stroke-width', 3));
    Y.forEach((y, i) => g.append('text').attr('x', 40).attr('y', y - 34).attr('font-size', 15).attr('font-weight', 700).attr('letter-spacing', '.12em')
      .attr('fill', COL.muted).text(OV.BANDS[i][0].toUpperCase()));
    return {};
  });

  /* ───────── 01 · what-is: six persistent terms morph from tags to a knowledge system ───────── */
  registerViz('what-is', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-what-is'), W, H);
    arrowMarker(svg, 'wi-a', COL.muted);
    const band = svg.append('g');
    band.append('line').attr('x1', 20).attr('x2', W - 20).attr('y1', 322).attr('y2', 322).attr('stroke', COL.faint).attr('stroke-dasharray', '4 6');
    header(band, W - 24, 32, 'Ontology · classes and rules', 'end');
    header(band, W - 24, 345, 'Instance data', 'end');
    const COLS = { class: COL.cat[3], prop: COL.cat[2], inst: COL.cat[1] };
    const byId = Object.fromEntries(WI.nodes.map(n => [n.id, n]));
    const eg = svg.append('g'), ng = svg.append('g');
    const edges = eg.selectAll('g').data(WI.edges, e => e.id).join('g');
    const lines = edges.append('line').attr('stroke', COL.muted).attr('stroke-width', 1.6).attr('marker-end', 'url(#wi-a)')
      .attr('stroke-dasharray', e => (e.label === 'a' ? '4 4' : null));
    const elabs = edges.append('text').attr('class', 'mono').attr('text-anchor', 'middle').attr('font-size', 11).attr('fill', COL.muted).call(halo);
    const defs = ng.append('g').selectAll('text').data(WI.nodes.filter(n => n.def)).join('text').attr('x', 250).attr('y', (n, i) => 60 + i * 62 + 4)
      .attr('font-size', 13).attr('fill', COL.muted).text(n => n.def);
    const nodes = ng.selectAll('g.n').data(WI.nodes, n => n.id).join('g').attr('class', 'n');
    nodes.each(function (n) {
      const p = pill(d3.select(this), 0, 0, n.label, { color: COLS[n.kind], mono: n.kind === 'prop', size: n.kind === 'prop' ? 12.5 : 13 });
      Object.assign(n, { hw: p.hw, hh: p.hh });
      if (n.sub) d3.select(this).append('text').attr('class', 'mono').attr('text-anchor', 'middle').attr('y', 32).attr('font-size', 11).attr('fill', COL.muted).text(n.sub);
    });
    const P = s => Object.fromEntries(WI.nodes.map(n => [n.id, n.pos[s]]));
    const ends = (e, s) => { const p = P(s), A = byId[e.a], B = byId[e.b]; return seg(p[e.a], A, p[e.b], B); };
    const elabel = (e, s) => (e.label === 'sub' ? (s === 2 ? 'broader' : 'subClassOf') : e.label);
    const rel = WI.edges.filter(e => e.from === 3 && e.label !== 'has property').length, sub = WI.edges.filter(e => e.label === 'sub').length;
    const instEdges = WI.edges.filter(e => e.from === 4).length;
    const CAP = [
      ['A list of tags names things, but says nothing about what they are or how they relate.', `<b>${WI.classes}</b> terms · 0 definitions · 0 relations`],
      ['A glossary adds a definition to each term. People can read it; a machine cannot reason over it.', `${WI.classes} terms · <b>${WI.classes}</b> definitions`],
      ['A taxonomy orders terms by broader and narrower: a loyalty member is a kind of customer, a kind of party.', `<b>${sub}</b> broader links · ${WI.classes - sub - 1} terms still stand alone`],
      ['An ontology adds typed relations and properties with rules: a customer places orders and has exactly one customer id.', `${WI.classes} classes · <b>${rel}</b> relations · ${sub} subclass links · 1 property`],
      ['Add instance data and it becomes a knowledge system: the same rules now describe Ana, her order and her store.', `+ <b>${WI.insts}</b> instances · ${instEdges} statements about them`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state, p = P(s), on = n => (n.from == null || n.from <= s);
      setButtons(s);
      T(nodes, animate).attr('transform', n => `translate(${p[n.id]})`).attr('opacity', n => (on(n) ? 1 : 0));
      T(defs, animate, DUR.fade).attr('opacity', s === 1 ? 1 : 0);
      T(band, animate, DUR.fade).attr('opacity', s === 4 ? 1 : 0);
      T(lines, animate).attr('x1', e => ends(e, s)[0][0]).attr('y1', e => ends(e, s)[0][1]).attr('x2', e => ends(e, s)[1][0]).attr('y2', e => ends(e, s)[1][1])
        .attr('opacity', e => (e.from <= s ? 1 : 0));
      const mid = (e, k) => { const [a, b] = ends(e, s); return (a[k] + b[k]) / 2; };
      T(elabs, animate).attr('x', e => mid(e, 0) + (e.label === 'a' || e.label === 'sub' ? 34 : 0)).attr('y', e => mid(e, 1) + 4).attr('opacity', e => (e.from <= s ? 1 : 0));
      elabs.text(e => elabel(e, s));
      setCap(slide, 'what-is', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 02 · rdf: a triple diagram, the Turtle that writes it, and the W3C stack ───────── */
  registerViz('rdf', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-rdf'), W, H);
    arrowMarker(svg, 'rd-a', COL.muted);
    const by = {}, gN = svg.append('g'), gE = svg.append('g');
    const nodes = RD.nodes.map(([id, label, [x, y], from]) => {
      const lit = label.startsWith('"'), p = pill(gN, x, y, label, { mono: true, size: 12.5, color: lit ? COL.cat[1] : id === 'xsd' ? COL.cat[2] : COL.cat[3], h: 30 });
      return (by[id] = { id, x, y, from, ...p });
    });
    gE.lower();
    const edges = RD.edges.map(([a, b, label, from]) => {
      const A = by[a], B = by[b], [p1, p2] = seg([A.x, A.y], A, [B.x, B.y], B);
      const g = gE.append('g');
      g.append('line').attr('x1', p1[0]).attr('y1', p1[1]).attr('x2', p2[0]).attr('y2', p2[1]).attr('stroke', COL.muted).attr('stroke-width', 1.6).attr('marker-end', 'url(#rd-a)');
      const vert = Math.abs(p1[0] - p2[0]) < 4;
      g.append('text').attr('class', 'mono').attr('x', (p1[0] + p2[0]) / 2 + (vert ? 10 : 0)).attr('y', (p1[1] + p2[1]) / 2 + (vert ? 4 : -8)).attr('text-anchor', vert ? 'start' : 'middle')
        .attr('font-size', 11.5).attr('fill', COL.hot).text(label).call(halo);
      return { g, from };
    });
    const roles = svg.append('g');
    [['subject', by.lm.x], ['predicate', (by.lm.x + by.cu.x) / 2], ['object', by.cu.x]].forEach(([t, x]) =>
      roles.append('text').attr('x', x).attr('y', 116).attr('text-anchor', 'middle').attr('font-size', 11).attr('font-weight', 700).attr('letter-spacing', '.12em').attr('fill', COL.muted).text(t.toUpperCase()));
    // Code panel with format tabs.
    const code = svg.append('g').attr('transform', 'translate(580,20)');
    code.append('rect').attr('width', 600).attr('height', 262).attr('rx', 12).attr('fill', COL.grid).attr('stroke', COL.faint);
    let tx = 600 - 14;
    [...RD.formats].reverse().forEach((f, i) => {
      const w = textW(f, 11, { mono: true }) + 18; tx -= w;
      code.append('rect').attr('x', tx).attr('y', 12).attr('width', w).attr('height', 22).attr('rx', 6).attr('fill', i === RD.formats.length - 1 ? COL.accent : 'none').attr('stroke', COL.faint);
      code.append('text').attr('class', 'mono').attr('x', tx + w / 2).attr('y', 27).attr('text-anchor', 'middle').attr('font-size', 11).attr('fill', COL.ink).text(f);
      tx -= 6;
    });
    code.append('text').attr('class', 'mono').attr('x', 16).attr('y', 27).attr('font-size', 11).attr('fill', COL.muted).text('retail.ttl · import and export');
    const lines = code.selectAll('text.ln').data(RD.code).join('text').attr('class', 'mono ln').attr('x', 16).attr('xml:space', 'preserve').style('white-space', 'pre').text(String)
      .attr('y', (_, i) => 60 + i * 20.5).attr('font-size', 12).attr('fill', COL.ink);
    // The W3C stack.
    const bw = (W - 40 - 5 * 12) / 6;
    const stack = svg.append('g').selectAll('g').data(RD.stack).join('g').attr('transform', (_, i) => `translate(${20 + i * (bw + 12)},300)`);
    stack.append('rect').attr('width', bw).attr('height', 118).attr('rx', 10).attr('fill', d3.color(COL.cat[0]).copy({ opacity: 0.12 })).attr('stroke', COL.cat[0]);
    stack.append('text').attr('x', 14).attr('y', 26).attr('font-size', 16).attr('font-weight', 700).attr('fill', COL.ink).text(d => d[0]);
    stack.each(function (d) {
      const g = d3.select(this);
      fillText(g.append('text').attr('x', 14).attr('y', 48).attr('fill', COL.ink), d[1], { size: 12, minSize: 10.5, maxW: bw - 26, maxLines: 2 });
      fillText(g.append('text').attr('x', 14).attr('y', 90).attr('fill', COL.muted), `Ontos: ${d[2]}`, { size: 11, minSize: 9.5, maxW: bw - 26, maxLines: 2 });
    });
    const CAP = [
      ['A triple is one fact: a subject, a predicate and an object. Here, a loyalty member is a kind of customer.', `<b>1</b> triple · subject → predicate → object`],
      ['Turtle writes an ontology as plain text: classes, labels, definitions and properties, each line a set of triples.', `<b>${RD.edges.length}</b> triples drawn · ${RD.code.filter(l => l && !l.startsWith('@')).length} lines of Turtle`],
      [`RDF sits in a W3C stack: RDFS and OWL for rules, SKOS for vocabularies, SHACL for shapes, SPARQL for queries.`, `<b>${RD.stack.length}</b> W3C standards · in and out as ${list(RD.formats)}`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state;
      setButtons(s);
      nodes.forEach(n => T(n.g, animate, DUR.fade).attr('opacity', n.from <= s ? 1 : 0));
      edges.forEach(e => T(e.g, animate, DUR.fade).attr('opacity', e.from <= s ? 1 : 0));
      T(roles, animate, DUR.fade).attr('opacity', s === 0 ? 1 : 0);
      T(lines, animate, DUR.fade).attr('opacity', (_, i) => (s === 0 ? (i === RD.tripleLine ? 1 : 0.18) : s === 1 ? 1 : 0.45))
        .attr('fill', (_, i) => (s === 0 && i === RD.tripleLine ? COL.hot : COL.ink));
      T(stack, animate, DUR.fade, 0).attr('opacity', s === 2 ? 1 : 0.14);
      setCap(slide, 'rdf', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 03 · semantic-links: one concept assigned to a product, inherited down the tree, written back ───────── */
  registerViz('semantic-links', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-semantic-links'), W, H);
    const X = [330, 560, 800, 1052], BW = [170, 180, 200, 150], BH = 44, by = Object.fromEntries(SL.N.map(n => [n.id, n]));
    SL.LEVELS.forEach((l, i) => header(svg, X[i], 22, l, 'middle'));
    // Tree connectors: parent right edge → child left edge, elbow in the gap.
    const tree = svg.append('g').selectAll('path').data(SL.N.filter(n => n.parent)).join('path').attr('fill', 'none').attr('stroke-width', 1.6)
      .attr('d', n => { const p = by[n.parent]; return elbow(X[p.level] + BW[p.level] / 2, p.y, X[n.level] - BW[n.level] / 2, n.y); });
    const concept = svg.append('g').attr('transform', 'translate(110,236)');
    concept.append('path').attr('d', hexPath(22)).attr('fill', COL.cat[3]).attr('stroke', COL.stage).attr('stroke-width', 2);
    concept.append('text').attr('y', 44).attr('text-anchor', 'middle').attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.ink).text(SL.concept);
    concept.append('text').attr('y', -32).attr('text-anchor', 'middle').attr('font-size', 11).attr('font-weight', 700).attr('letter-spacing', '.12em').attr('fill', COL.muted).text('CONCEPT');
    const link = svg.append('line').attr('x1', 136).attr('y1', 236).attr('x2', X[0] - BW[0] / 2 - 4).attr('y2', 236).attr('stroke', COL.hot).attr('stroke-width', 2.4);
    const prop = pill(svg, 110, 352, SL.property, { color: COL.cat[2], mono: true, size: 12 });
    svg.append('text').attr('x', 110).attr('y', 324).attr('text-anchor', 'middle').attr('font-size', 11).attr('font-weight', 700).attr('letter-spacing', '.12em').attr('fill', COL.muted).text('PROPERTY');
    const legend = svg.append('text').attr('x', 20).attr('y', 418).attr('font-size', 11.5).attr('fill', COL.muted).text('◆ concept   ● property   ↑ UC written back as a tag');
    const boxes = svg.append('g').selectAll('g').data(SL.N, n => n.id).join('g').attr('transform', n => `translate(${X[n.level] - BW[n.level] / 2},${n.y - BH / 2})`);
    const frame = boxes.append('rect').attr('width', n => BW[n.level]).attr('height', BH).attr('rx', 9).attr('fill', COL.grid).attr('stroke-width', 1.5);
    boxes.append('text').attr('class', n => (n.level >= 2 ? 'mono' : null)).attr('x', 10).attr('y', 18).attr('font-size', n => (n.level >= 2 ? 11.5 : 12.5))
      .attr('font-weight', n => (n.level < 2 ? 600 : 400)).attr('fill', COL.ink).text(n => n.label);
    const status = boxes.append('text').attr('x', 10).attr('y', 35).attr('font-size', 10.5);
    const back = boxes.filter(n => n.level === 2).append('text').attr('x', n => BW[n.level] - 10).attr('y', 35).attr('text-anchor', 'end').attr('font-size', 10.5).attr('font-weight', 700);
    claim(SL.N.every(n => textW(n.label, n.level >= 2 ? 11.5 : 12.5, { mono: n.level >= 2, weight: n.level < 2 ? 600 : 400 }) <= BW[n.level] - 20), 'semantic-links: every name fits its box');
    const CAP = [
      [`A steward links the concept ${SL.concept} to the data product ${SL.N[0].label}. That is the only assignment made.`, `<b>1</b> semantic link · on the product`],
      [`The link is inherited down the tree: both contracts, their assets and their columns now carry ${SL.concept} too.`, `<b>${SL.inherited}</b> objects inherit it · 0 extra assignments`],
      [`Properties land on columns: ${list(SL.prop.map(id => by[id].label))} both mean ${SL.property}, though their names differ.`, `<b>${SL.prop.length}</b> columns · one property`],
      [`Jobs write the meaning back as Unity Catalog tags where the platform allows; the Salesforce object keeps it in Ontos.`, `<b>${SL.back}</b> assets written back · ${SL.kept} kept in Ontos`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state;
      setButtons(s);
      T(link, animate, DUR.fade).attr('opacity', 1);
      T(tree, animate, DUR.fade, 0).attr('stroke', s === 1 ? COL.hot : COL.faint).attr('opacity', 1);
      T(frame, animate, DUR.fade).attr('stroke', n => (n.level === 0 || s >= 1 ? COL.cat[3] : COL.faint))
        .attr('fill', n => (n.level === 0 || s >= 1 ? d3.color(COL.cat[3]).copy({ opacity: 0.1 }) : COL.grid));
      T(prop.g, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : 0.25);
      status.text(n => (n.level === 0 ? `◆ ${SL.concept} · linked` : s < 1 ? '' : s === 3 && n.level === 2 ? '◆ inherited' : s >= 2 && SL.prop.includes(n.id) ? `◆ ● ${SL.property}` : `◆ ${SL.concept} · inherited`))
        .attr('fill', n => (s >= 2 && SL.prop.includes(n.id) ? COL.cat[2] : COL.cat[3]));
      back.text(n => (n.uc ? '↑ UC tag' : 'Ontos only')).attr('fill', n => (n.uc ? COL.ok : COL.muted));
      T(back, animate, DUR.fade).attr('opacity', s === 3 ? 1 : 0);
      T(legend, animate, DUR.fade).attr('opacity', 1);
      setCap(slide, 'semantic-links', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });
  </script>
