# Slide markup for the ontology deck. Each viz slide: eyebrow, h2 claim, lead, controls, stage, caption band.
LAUNCH_SVG = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M7 1h4v4M11 1 7 5M5 11H1V7M1 11l4-4"/></svg>'

VIZ = [
  # (num, section, family, why, id, sample, aria, eyebrow, h2, lead, buttons, tag, extra)
  ('01', 'Basics', 'stepped-morph', 'the same six terms grow from tags into a knowledge system, one layer of formality per step',
   'what-is', 'illustrative', 'From a list of tags to a knowledge system', 'What an ontology is',
   'An ontology formally specifies a shared conceptualisation, far beyond a list of tags',
   'Formal: machines can reason over it. Explicit: nothing is left implied. Shared: a community agrees on it (Gruber 1993; Studer et al. 1998). Step from tags to a knowledge system using the same six terms.',
   ['Tags', 'Glossary', 'Taxonomy', 'Ontology', 'Knowledge system'], 'Illustrative retail terms', None),
  ('02', 'Basics', 'anatomy', 'one triple, then the Turtle that writes an ontology, then the W3C stack around it',
   'rdf', 'illustrative', 'RDF triples and the W3C semantic stack', 'Open standards',
   'RDF writes every fact as a triple, so any tool can read the same meaning',
   'RDF is the W3C standard for knowledge graphs. Ontos keeps ontologies and semantic links as RDF, and imports and exports them as Turtle, RDF/XML or JSON-LD.',
   ['One triple', 'An ontology in Turtle', 'The W3C stack'], 'Illustrative ontology', None),
  ('03', 'In Ontos', 'cascade', 'a concept linked once flows down a product tree to contracts, assets and columns, then back to the source',
   'semantic-links', 'illustrative', 'Semantic links inherited from product to physical objects', 'Semantic links',
   'Link a concept once, and it flows down to every contract, asset and column',
   'Semantic links attach ontology terms to Ontos entities. A concept on a data product is inherited by its contracts, their assets and the physical objects beneath, and jobs write it back to the source where the platform allows.',
   ['Assign', 'Inherit', 'Refine', 'Write back'], 'Illustrative product tree', None),
  ('04', 'In Ontos', 'pipeline', 'schemas flow through the builder into a drafted ontology, then the mapper proposes links a steward accepts',
   'builder-mapper', 'illustrative', 'The ontology builder and the ontology mapper', 'Builder and mapper',
   'Ontos drafts the ontology from your schemas, then suggests where each term applies',
   'The ontology builder reads Unity Catalog schemas and drafts concepts and properties. The ontology mapper suggests links from those terms to products, contracts and assets. A steward accepts or rejects every suggestion.',
   ['Read schemas', 'Draft terms', 'Review', 'Map', 'Accept'], 'Illustrative schemas and scores', None),
  ('05', 'Method', 'matrix', 'questions by terms, with the source behind each term, until coverage and gaps are visible',
   'domain-slice', 'illustrative', 'A domain slice: questions mapped to terms and sources', 'Domain slice',
   'Start with one domain slice: the questions people ask, mapped to terms and sources',
   'A domain slice takes the questions one group of users asks of a few sources, and builds just enough ontology to translate their language into those assets. Then the next slice reuses what exists.',
   ['Questions', 'Terms', 'Sources', 'Coverage'], 'Illustrative marketing slice', None),
  ('06', 'Method', 'layered-network', 'a domain ontology is overlaid on an industry ontology and an upper ontology, band by band',
   'overlay', 'illustrative', 'A domain ontology aligned to industry and upper ontologies', 'Overlay',
   'Overlay your domain ontology on industry and upper ontologies instead of starting over',
   'Load an existing ontology as-is from a Turtle or RDF/XML file, an industry standard or one a business team already built, then relate your domain terms to it.',
   ['Your slice', 'Load an industry ontology', 'Align', 'Upper ontology'], 'Illustrative alignment', None),
  ('07', 'Discovery', 'ranked-morph', 'eight products re-rank under keyword, fuzzy, concept and vector matching for one question',
   'discovery', 'illustrative', 'Keyword, fuzzy, concept and vector matching compared', 'Semantic discovery',
   'Semantic discovery finds products by what they mean, not by matching words',
   'One question, eight products, four ways to match. Keyword search needs the same words, fuzzy search forgives spelling, and semantic discovery matches concepts and, next, embeddings.',
   ['Keyword', 'Fuzzy', 'Concepts', 'Vectors'], 'Illustrative scores', 'ask'),
  ('08', 'Beyond', 'iceberg', 'discovery above the waterline, the governance uses of the same ontology revealed layer by layer beneath',
   'iceberg', 'real', 'What an ontology drives beyond discovery', 'Beyond discovery',
   'Discovery is only the tip: below it, the ontology drives quality, access and agents',
   'Search is the quickest win, so most teams start there. Once terms are linked, the same ontology can carry rules, actions, policies, authority and validations. Each layer shows its status in Ontos.',
   ['The tip', 'Quality', 'Control', 'Ecosystem'], None, None),
  ('09', 'Beyond', 'code-to-effect', 'a SHACL shape on one property becomes data quality rules on every column that property lands on',
   'rules', 'illustrative', 'A SHACL shape turned into data quality rules', 'Business rules',
   'Define a rule on a property once, and every column it lands on gets checked',
   'SHACL, the W3C shape language, states what valid data looks like. Attach a shape to the property customer id, and assigning that property to a column can create the matching data quality rule.',
   ['Shape', 'Assign', 'Generate rules', 'Run'], 'Illustrative columns and counts', None),
  ('10', 'Beyond', 'state-flow', 'a metric crosses a threshold and triggers an action; an agent request is resolved against an authority relation',
   'actions-authority', 'illustrative', 'Ontology-driven actions and authority for agents', 'Actions and authority',
   'Conditions in the ontology can trigger actions and bound what agents may decide',
   'Actions keep the why in the graph: a condition over linked data and an effect to run. Authority relations make decision rights explicit, so an agent asks before it acts.',
   ['Condition', 'Trigger', 'Authority', 'Decide'], 'Illustrative thresholds', None),
  ('11', 'Beyond', 'hub-spoke', 'one policy in the middle resolves assets by meaning on the left and compiles to platforms on the right',
   'policies', 'illustrative', 'One access policy compiled for many platforms', 'Access policies',
   'Write an access policy once against meaning, and compile it for every platform',
   'Policies in W3C ODRL can target ontology terms, such as everything linked to Personal data. Ontos compiles them per platform and delivers them as scripts, pull requests or webhooks. The same meaning describes offerings in open marketplaces.',
   ['Write once', 'Resolve by meaning', 'Compile', 'Deliver and audit', 'Exchange'], 'Illustrative policy', None),
  ('12', 'Beyond', 'pairwise', 'three candidate joins judged first by column names, then by their ontology properties',
   'pipelines', 'illustrative', 'Semantic validation of joins in data pipelines', 'Pipeline validation',
   'Semantic validation tells engineers whether a join is meaningful before it ships',
   'Column names mislead: cid and cust_id look different, store_key and store_id look alike. Comparing the ontology properties behind the columns shows which joins are meaningful.',
   ['By name', 'By meaning', 'Verdict', 'In the pipeline'], 'Illustrative columns', None),
  ('13', 'Beyond', 'sequence', 'one agent task walks six stages, each answered by Ontos through an MCP call',
   'agents', 'illustrative', 'An agent calling Ontos through MCP at each stage', 'Agents',
   'Through MCP, any agent can ask Ontos for meaning, rights and rules at each step',
   'Ontos exposes its knowledge graph and governance through an MCP server, so agents, including Genie One, use the same source of truth as people do.',
   ['Understand and find', 'Get and decide', 'Check and deliver'], 'Illustrative agent task', None),
]


def viz_section(num, section, family, why, sid, sample, aria, eyebrow, h2, lead, buttons, tag, extra):
    btns = '\n'.join(
        f'            <button type="button" class="state-btn{" active" if i == 0 else ""}" data-state="{i}" aria-pressed="{"true" if i == 0 else "false"}"><i>{i + 1}</i>{b.replace("&", "&amp;")}</button>'
        for i, b in enumerate(buttons))
    tag_html = f'\n            <span class="illus-tag">{tag}</span>' if tag else ''
    launch = ''
    if extra:
        launch = f'\n            <button type="button" class="bo-launch" data-bo-launch="{extra}" aria-haspopup="dialog" hidden>How a question becomes products{LAUNCH_SVG}</button>'
    return f'''    <!-- {num} · {section} · layout: {family} — {why} -->
    <section class="slide viz" data-slide-id="{sid}" data-sample="{sample}" aria-label="{aria}">
      <div class="eyebrow"><span class="num"></span> {eyebrow}</div>
      <div class="content fill">
        <h2>{h2}</h2>
        <p class="lead">{lead}</p>
        <div class="fig sf">
          <div class="controls" role="group" aria-label="Step">
{btns}{launch}{tag_html}
          </div>
          <div class="stage" id="stage-{sid}"></div>
          <div class="caption-band" aria-live="polite"><div class="cb-what" id="{sid}-what"></div><div class="cb-num" id="{sid}-num"></div></div>
        </div>
      </div>
      <div class="footer"><span class="brand">Ontos</span><span class="counter"></span></div>
    </section>
'''


COVER = '''    <!-- 00 · Opening · layout: cover — the promise, beside a quiet motif of a domain ontology aligned to the layers above it -->
    <section class="slide title-slide active" data-slide-id="cover" aria-label="Title">
      <div></div>
      <div class="content">
        <div class="cover-grid">
          <div>
            <div class="overline">Ontos · ontologies for data governance</div>
            <h1>Meaning your data governance <span class="accent">can run on</span></h1>
            <div class="accent-bar" aria-hidden="true"></div>
            <p class="subtitle">An ontology is more than tags or better search. In Ontos it is the formal layer that connects business language to data products, contracts and assets, and drives quality, access and agents.</p>
            <div class="meta"><span>Open standards · RDF · OWL · SKOS · SHACL</span><span>Runs as a Databricks App</span></div>
          </div>
          <div class="cover-art" id="cover-art" aria-hidden="true"></div>
        </div>
      </div>
      <div class="footer"><span class="brand">Ontos</span><span class="counter"></span></div>
    </section>
'''

CLOSE = '''    <!-- 14 · Close · layout: discussion — the path from discovery to automation beside a first domain slice -->
    <section class="slide" data-slide-id="start" aria-label="Where to start">
      <div class="eyebrow"><span class="num"></span> Get started</div>
      <div class="content fill">
        <h2>Start with discovery in one domain slice, then reuse the same terms everywhere</h2>
        <p class="lead">Every use on the path reuses the terms and links the first slice created, so each step costs less than the one before.</p>
        <div class="discuss">
          <div class="col">
            <div class="kicker">The path</div>
            <ol>
              <li><span><b>Discover:</b> semantic links and concept search find products by meaning.</span></li>
              <li><span><b>Validate:</b> rules on properties check every column and every join.</span></li>
              <li><span><b>Control:</b> access policies and authority relations reuse the same terms.</span></li>
              <li><span><b>Automate:</b> actions and agents act on meaning, through MCP.</span></li>
            </ol>
          </div>
          <div class="col q">
            <div class="kicker">A first domain slice</div>
            <ol>
              <li>Pick one domain, its steward, and the questions its users ask most.</li>
              <li>Load a matching industry ontology from the library, as-is.</li>
              <li>Let the builder draft terms from the domain's schemas; review them.</li>
              <li>Accept the mapper's links on products, contracts and columns.</li>
              <li>Measure how many of the questions now find their data by meaning.</li>
            </ol>
          </div>
        </div>
        <p class="close-line">Not tagging, not just search: <span class="accent">the meaning layer governance runs on.</span> In your workspace, on open standards.</p>
      </div>
      <div class="footer"><span class="brand">Ontos</span><span class="counter"></span></div>
    </section>
'''


def main_html():
    return COVER + '\n' + '\n'.join(viz_section(*v) for v in VIZ) + '\n' + CLOSE
