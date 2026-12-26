/**
 * The agent contract dialog: it loads the AR's contract on open, shows the prompt
 * fragment and the example call, copies the fragment, and says when loading fails.
 */
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { renderWithProviders } from '@/test/utils';
import AgentContractDialog from './agent-contract-dialog';

const mockGet = vi.fn();
const mockToast = vi.fn();

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: vi.fn(), put: vi.fn(), delete: vi.fn() }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));

const PROMPT = '## Authority check: Discount approval (discount-approval, version 1.0.0)\n\nBefore you approve a deal, call `resolve_authority`.\n';
// The six codes the backend can send (authority_agent_contract._warnings).
const WARNING_CODES = [
  'ar_not_active', 'rule_malformed', 'no_enabled_checks', 'no_concept_linked', 'no_action', 'ctx_param_missing',
];
const LOCALES = import.meta.glob('../../i18n/locales/*/authority-resolution.json', { eager: true, import: 'default' }) as Record<
  string,
  { agentContract: { warningCodes: Record<string, string> } }
>;
const RELOADED_PROMPT = '## Authority check: Discount approval (discount-approval, version 1.0.1)\n\nAfter the reload.\n';
const contract = {
  ar_id: 'discount-approval',
  relation: { id: 'ar-1', slug: 'discount-approval', name: 'Discount approval', version: '1.0.0', status: 'active', ready: true },
  tools: [{
    name: 'resolve_authority', scope: 'authority:read', required: ['ar_id'], arguments: {},
    example: { ar_id: 'discount-approval', action: 'approve', context: { market: 'DE' } },
  }],
  warnings: ['No business concept is linked to this AR: find_authority_for_concept cannot find it.'],
  warning_details: [{
    code: 'no_concept_linked',
    message: 'No business concept is linked to this AR: find_authority_for_concept cannot find it.',
    params: {},
  }],
  prompt: PROMPT,
};

describe('AgentContractDialog', () => {
  let writeText: ReturnType<typeof vi.fn>;

  beforeEach(async () => {
    await i18n.changeLanguage('en');
    mockGet.mockReset();
    mockToast.mockReset();
    writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('loads the contract for the AR when opened and shows the prompt and the example call', async () => {
    mockGet.mockResolvedValue({ data: contract });
    renderWithProviders(<AgentContractDialog relationId="ar-1" />);

    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));

    expect(await screen.findByText(/Before you approve a deal/)).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith('/api/authority/relations/ar-1/agent-contract');
    expect(screen.getByText(/"market": "DE"/)).toBeInTheDocument();
    expect(screen.getByText(/No business concept is linked/)).toBeInTheDocument();
  });

  it('does not show the previous contract while a reopened dialog reloads it', async () => {
    mockGet.mockResolvedValueOnce({ data: contract });
    renderWithProviders(<AgentContractDialog relationId="ar-1" />);
    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));
    await screen.findByText(/Before you approve a deal/);
    fireEvent.click(screen.getByTestId('dialog-close'));

    let finishReload: (value: unknown) => void = () => {};
    mockGet.mockReturnValueOnce(new Promise((resolve) => { finishReload = resolve; }));
    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));

    expect(await screen.findByText('Loading the agent contract...')).toBeInTheDocument();
    expect(screen.queryByText(/Before you approve a deal/)).not.toBeInTheDocument();

    finishReload({ data: { ...contract, prompt: RELOADED_PROMPT } });
    expect(await screen.findByText(/After the reload/)).toBeInTheDocument();
    expect(screen.queryByText(/Before you approve a deal/)).not.toBeInTheDocument();
  });

  it('keeps the latest load when an earlier load answers after the dialog was reopened', async () => {
    let finishFirst: (value: unknown) => void = () => {};
    mockGet.mockReturnValueOnce(new Promise((resolve) => { finishFirst = resolve; }));
    renderWithProviders(<AgentContractDialog relationId="ar-1" />);
    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));
    fireEvent.click(screen.getByTestId('dialog-close'));

    mockGet.mockResolvedValueOnce({ data: { ...contract, prompt: RELOADED_PROMPT } });
    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));
    expect(await screen.findByText(/After the reload/)).toBeInTheDocument();

    finishFirst({ data: contract });
    await waitFor(() => expect(screen.queryByText(/Before you approve a deal/)).not.toBeInTheDocument());
    expect(screen.getByText(/After the reload/)).toBeInTheDocument();
  });

  it('copies the prompt fragment to the clipboard', async () => {
    mockGet.mockResolvedValue({ data: contract });
    renderWithProviders(<AgentContractDialog relationId="ar-1" />);
    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));
    await screen.findByText(/Before you approve a deal/);

    fireEvent.click(screen.getAllByRole('button', { name: /copy/i })[0]);

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(PROMPT));
    await waitFor(() => expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Copied to the clipboard.' })));
  });

  it('shows each warning in the UI language, from its code and params', async () => {
    await i18n.changeLanguage('de');
    mockGet.mockResolvedValue({
      data: {
        ...contract,
        warnings: ["The AR is 'draft', not active: resolve_authority answers no_authority until it is active."],
        warning_details: [{
          code: 'ar_not_active',
          message: "The AR is 'draft', not active: resolve_authority answers no_authority until it is active.",
          params: { status: 'draft' },
        }],
      },
    });
    renderWithProviders(<AgentContractDialog relationId="ar-1" />);

    fireEvent.click(screen.getByRole('button', { name: /agent-vertrag/i }));

    expect(await screen.findByText(
      "Die AR ist 'draft', nicht aktiv: resolve_authority antwortet mit no_authority, bis sie aktiv ist.",
    )).toBeInTheDocument();
    expect(screen.queryByText(/The AR is 'draft'/)).not.toBeInTheDocument();
  });

  it('falls back to the English message for a warning code this UI does not know', async () => {
    mockGet.mockResolvedValue({
      data: {
        ...contract,
        warnings: ['Something new.'],
        warning_details: [{ code: 'future_code', message: 'Something new.', params: {} }],
      },
    });
    renderWithProviders(<AgentContractDialog relationId="ar-1" />);

    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));

    expect(await screen.findByText('Something new.')).toBeInTheDocument();
  });

  it('has a translation for every warning code in all eight locales', () => {
    expect(Object.keys(LOCALES)).toHaveLength(8);
    for (const [path, file] of Object.entries(LOCALES)) {
      for (const code of WARNING_CODES) {
        const text = file.agentContract.warningCodes[code] ?? '';
        expect(text, `${path} ${code}`).not.toBe('');
        expect(text.startsWith('__TODO__'), `${path} ${code}`).toBe(false);
      }
    }
  });

  it('says so when the contract cannot be loaded', async () => {
    mockGet.mockResolvedValue({ data: {}, error: 'boom' });
    renderWithProviders(<AgentContractDialog relationId="ar-1" />);

    fireEvent.click(screen.getByRole('button', { name: /agent contract/i }));

    expect(await screen.findByText('The agent contract could not be loaded.')).toBeInTheDocument();
    expect(screen.queryByText(/Before you approve a deal/)).not.toBeInTheDocument();
  });
});
