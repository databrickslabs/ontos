import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import en from '@/i18n/locales/en/semantic-models.json';
import type { LintFinding, LintResult } from '@/types/ontology-lint';

// Real English texts, so a missing key or parameter shows up as a wrong string.
const resolve = (key: string): unknown =>
  key
    .replace(/^[a-z-]+:/, '')
    .split('.')
    .reduce<any>((node, part) => (node == null ? node : node[part]), en);

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      const text = resolve(key);
      if (typeof text !== 'string') return (opts?.defaultValue as string) ?? key;
      return text.replace(/\{\{(\w+)\}\}/g, (_m, name) => String(opts?.[name] ?? ''));
    },
    i18n: { language: 'en' },
  }),
}));

const toast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

import { OntologyLintPanel } from './ontology-lint-panel';
import { displayParams } from '@/lib/ontology-lint';

const IRI = 'urn:ontology:demo';
const NS = 'http://example.com/o#';

const finding = (over: Partial<LintFinding>): LintFinding => ({
  rule_id: 'missing_label',
  severity: 'warning',
  iri: `${NS}B`,
  name: 'B',
  message_code: 'ontology_lint.message.missing_label',
  message: 'The term has no label.',
  params: {},
  fix_code: 'ontology_lint.fix.add_label',
  state: 'open',
  ...over,
});

const result = (findings: LintFinding[], over: Partial<LintResult> = {}): LintResult => ({
  collection_iri: IRI,
  third_party: false,
  excluded: false,
  findings,
  summary: {
    open: findings.filter((f) => f.state === 'open').length,
    by_severity: {},
    by_rule: {},
    accepted: findings.filter((f) => f.state === 'accepted').length,
    dismissed: findings.filter((f) => f.state === 'dismissed').length,
  },
  ...over,
});

const FINDINGS = [
  finding({
    rule_id: 'subclass_cycle',
    severity: 'error',
    iri: `${NS}A`,
    name: 'A',
    message_code: 'ontology_lint.message.subclass_cycle',
    params: { members: [`${NS}A`, `${NS}C`] },
    fix_code: 'ontology_lint.fix.break_cycle',
  }),
  finding({}),
  finding({
    rule_id: 'property_unknown_domain',
    iri: `${NS}owns`,
    name: 'owns',
    message_code: 'ontology_lint.message.property_unknown_domain',
    params: { target: `${NS}Ghost` },
    fix_code: 'ontology_lint.fix.declare_or_fix_domain',
  }),
  finding({
    rule_id: 'missing_comment',
    severity: 'info',
    iri: `${NS}C`,
    name: 'C',
    message_code: 'ontology_lint.message.missing_comment',
    fix_code: 'ontology_lint.fix.add_comment',
  }),
];

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

let fetchMock: ReturnType<typeof vi.fn>;
const calls = () => fetchMock.mock.calls.map(([url, init]) => ({ url: String(url), init }));

beforeEach(() => {
  toast.mockReset();
  fetchMock = vi.fn(async () => json(result(FINDINGS)));
  vi.stubGlobal('fetch', fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

const runChecks = async () => {
  await userEvent.click(screen.getByRole('button', { name: 'Run checks' }));
  await screen.findByTestId('lint-summary');
};

describe('OntologyLintPanel', () => {
  it('waits for the user to run the checks', () => {
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    expect(screen.getByText(en.lint.notRun)).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('runs the checks and shows the findings translated with their params', async () => {
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();

    expect(calls()[0].url).toBe(
      `/api/knowledge/collections/${encodeURIComponent(IRI)}/lint` +
        '?include_dismissed=false&include_third_party=false',
    );
    expect(screen.getByTestId('lint-summary').textContent).toBe('4 open, 0 accepted, 0 dismissed');
    expect(screen.getByText('The domain Ghost is not a declared class.')).toBeTruthy();
    expect(
      screen.getByText('This class is its own ancestor through subclass links: A, C.'),
    ).toBeTruthy();
    expect(screen.getAllByText(/Suggested fix/).length).toBe(4);
  });

  it('falls back to the English message when a code has no text', async () => {
    fetchMock.mockResolvedValue(
      json(
        result([
          finding({ message_code: 'ontology_lint.message.new_rule', message: 'English only.' }),
        ]),
      ),
    );
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();
    expect(screen.getByText('English only.')).toBeTruthy();
  });

  it('filters by severity and shows the counts', async () => {
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();

    expect(screen.getByRole('button', { name: 'All (4)' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Errors (1)' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Warnings (2)' })).toBeTruthy();

    await userEvent.click(screen.getByRole('button', { name: 'Errors (1)' }));
    expect(screen.getAllByTestId(/^lint-finding-/).length).toBe(1);
    expect(screen.getByTestId('lint-finding-subclass_cycle')).toBeTruthy();

    await userEvent.click(screen.getByRole('button', { name: 'Info (1)' }));
    expect(screen.getByTestId('lint-finding-missing_comment')).toBeTruthy();
    expect(screen.queryByTestId('lint-finding-subclass_cycle')).toBeNull();
  });

  it('says so when a filter matches nothing, and when there are no findings', async () => {
    fetchMock.mockResolvedValue(json(result([finding({})])));
    const { unmount } = render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();
    await userEvent.click(screen.getByRole('button', { name: 'Errors (0)' }));
    expect(screen.getByText(en.lint.noMatch)).toBeTruthy();
    unmount();

    fetchMock.mockResolvedValue(json(result([])));
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();
    expect(screen.getByText(en.lint.noFindings)).toBeTruthy();
  });

  it('dismisses a finding, then runs again', async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) =>
      init?.method === 'POST' ? json({ state: 'dismissed' }) : json(result(FINDINGS)),
    );
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();

    const row = screen.getByTestId('lint-finding-missing_label');
    await userEvent.click(within(row).getByRole('button', { name: 'Dismiss' }));

    await waitFor(() => expect(calls().filter((c) => c.init?.method === 'POST').length).toBe(1));
    const post = calls().find((c) => c.init?.method === 'POST')!;
    expect(post.url).toBe('/api/knowledge/lint/decisions');
    expect(JSON.parse(String(post.init!.body))).toEqual({
      collection_iri: IRI,
      rule_id: 'missing_label',
      iri: `${NS}B`,
      action: 'dismiss',
    });
    await waitFor(() => expect(calls().filter((c) => !c.init?.method).length).toBe(2));
    expect(toast).toHaveBeenCalledWith({ title: en.lint.toast.dismissed });
  });

  it('accepts an open finding and offers reopen on an accepted one', async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) =>
      init?.method === 'POST'
        ? json({ state: 'x' })
        : json(
            result([
              finding({ state: 'accepted' }),
              finding({ rule_id: 'missing_comment', iri: `${NS}C` }),
            ]),
          ),
    );
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();

    const accepted = screen.getByTestId('lint-finding-missing_label');
    expect(within(accepted).getByText('Accepted')).toBeTruthy();
    expect(within(accepted).queryByRole('button', { name: 'Accept' })).toBeNull();
    await userEvent.click(within(accepted).getByRole('button', { name: 'Reopen' }));
    await waitFor(() =>
      expect(
        JSON.parse(String(calls().find((c) => c.init?.method === 'POST')!.init!.body)).action,
      ).toBe('reopen'),
    );

    const open = screen.getByTestId('lint-finding-missing_comment');
    await userEvent.click(within(open).getByRole('button', { name: 'Accept' }));
    await waitFor(() => expect(calls().filter((c) => c.init?.method === 'POST').length).toBe(2));
    const posts = calls().filter((c) => c.init?.method === 'POST');
    expect(JSON.parse(String(posts[1].init!.body)).action).toBe('accept');
  });

  it('asks for dismissed findings when "Show dismissed" is ticked', async () => {
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();
    await userEvent.click(screen.getByLabelText('Show dismissed'));
    await waitFor(() => expect(calls().length).toBe(2));
    expect(calls()[1].url).toContain('include_dismissed=true');
  });

  it('keeps the newest answer when an older run finishes last', async () => {
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await runChecks();
    expect(screen.getAllByTestId(/^lint-finding-/).length).toBe(4);

    // Two quick toggles start two runs; the first one answers after the second.
    let releaseFirst!: (res: Response) => void;
    fetchMock.mockImplementationOnce(
      () => new Promise<Response>((resolve) => { releaseFirst = resolve; }),
    );
    fetchMock.mockImplementationOnce(async () => json(result([finding({})])));
    await userEvent.click(screen.getByLabelText('Show dismissed'));
    await userEvent.click(screen.getByLabelText(en.lint.includeThirdParty));
    await waitFor(() => expect(screen.getAllByTestId(/^lint-finding-/).length).toBe(1));

    releaseFirst(json(result(FINDINGS)));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.getAllByTestId(/^lint-finding-/).length).toBe(1);
  });

  it('shows no decision buttons without write access', async () => {
    render(<OntologyLintPanel collectionIri={IRI} canDecide={false} />);
    await runChecks();
    expect(screen.queryByRole('button', { name: 'Dismiss' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Accept' })).toBeNull();
    expect(screen.getAllByTestId(/^lint-finding-/).length).toBe(4);
  });

  it('explains an excluded third-party vocabulary and runs it on request', async () => {
    fetchMock.mockImplementation(async (url: string) =>
      String(url).includes('include_third_party=true')
        ? json(result(FINDINGS, { third_party: true }))
        : json(result([], { third_party: true, excluded: true })),
    );
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await userEvent.click(screen.getByRole('button', { name: 'Run checks' }));
    await screen.findByText(en.lint.thirdPartyExcluded);

    await userEvent.click(screen.getByRole('button', { name: 'Check it anyway' }));
    await screen.findByTestId('lint-summary');
    expect(calls()[1].url).toContain('include_third_party=true');
    expect(screen.getAllByTestId(/^lint-finding-/).length).toBe(4);
  });

  it('says a too-large third-party vocabulary is not checked and cannot be forced', async () => {
    fetchMock.mockResolvedValue(
      json(result([], {
        third_party: true, excluded: true, too_large: true, triples: 250000, max_triples: 100000,
      })),
    );
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await userEvent.click(screen.getByRole('button', { name: 'Run checks' }));
    const alert = await screen.findByTestId('lint-too-large');
    expect(alert.textContent).toBe(
      en.lint.tooLarge.replace('{{triples}}', '250000').replace('{{max}}', '100000'),
    );
    expect(screen.queryByText(en.lint.thirdPartyExcluded)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Check it anyway' })).toBeNull();
  });

  it('translates a coded error from the server', async () => {
    fetchMock.mockResolvedValue(
      json({ detail: { code: 'collection_not_found', message: 'Collection not found' } }, 404),
    );
    render(<OntologyLintPanel collectionIri={IRI} canDecide />);
    await userEvent.click(screen.getByRole('button', { name: 'Run checks' }));
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(toast.mock.calls[0][0]).toMatchObject({
      description: en.lint.errors.collection_not_found,
      variant: 'destructive',
    });
  });

  it('starts from scratch when it is mounted for another collection', async () => {
    const { rerender } = render(<OntologyLintPanel key={IRI} collectionIri={IRI} canDecide />);
    await runChecks();
    const other = 'urn:ontology:other';
    rerender(<OntologyLintPanel key={other} collectionIri={other} canDecide />);
    expect(screen.queryByTestId('lint-summary')).toBeNull();
    expect(screen.getByText(en.lint.notRun)).toBeTruthy();
  });
});

describe('displayParams', () => {
  it('shortens IRIs, joins lists and shows a cycle as a set', () => {
    expect(
      displayParams({
        target: `${NS}Ghost`,
        datatype: 'http://www.w3.org/2001/XMLSchema#strng',
        value: null,
        characteristics: ['functional', 'transitive'],
        members: [`${NS}A`, `${NS}B`],
        total: 3,
      }),
    ).toEqual({
      target: 'Ghost',
      datatype: 'strng',
      value: '',
      characteristics: 'functional, transitive',
      members: 'A, B',
      cycle: 'A, B, … (+1)',
      total: '3',
    });
  });

  it('shortens both classes of a class below two disjoint classes', () => {
    const params = displayParams({ via: `${NS}Person`, other: `${NS}Organisation` });
    expect(params).toEqual({ via: 'Person', other: 'Organisation' });
    expect(
      en.lint.messages.disjoint_parents.replace(/\{\{(\w+)\}\}/g, (_m, k) => params[k]),
    ).toBe(
      'This class is a subclass of both Person and Organisation, which are declared disjoint.',
    );
  });
});
