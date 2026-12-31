/**
 * A chosen clarification option survives a rerun and the consent dialog (#2188).
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatMessage, Clarification } from '@/types/llm-search';

const consent = vi.hoisted(() => ({ given: true }));
const api = vi.hoisted(() => ({
  fetchLLMStatus: vi.fn(),
  fetchSessions: vi.fn(),
  sendMessage: vi.fn(),
  deleteSession: vi.fn(),
}));

vi.mock('./llm-search-api', () => api);
vi.mock('@/components/search/llm-search-api', () => api);
vi.mock('@/hooks/use-copilot-questions', () => ({ useCopilotQuestions: () => [] }));
vi.mock('@/components/common/llm-consent-dialog', () => ({
  hasLLMConsent: () => consent.given,
  default: ({ open, onAccept, onOpenChange }: {
    open: boolean; onAccept: () => void; onOpenChange: (open: boolean) => void;
  }) => (open ? (
    <button
      type="button"
      onClick={() => { consent.given = true; onAccept(); onOpenChange(false); }}
    >
      accept-consent
    </button>
  ) : null),
}));

import LLMSearch from './llm-search';
import CopilotPanel from '@/components/copilot/copilot-panel';
import { useCopilotStore } from '@/stores/copilot-store';

const FIN = 'urn:fin#Revenue';
const REWORDED = 'What is revenue? (Revenue, finance)';

const clarification: Clarification = {
  code: 'ambiguous_term',
  params: { term: 'revenue' },
  message: '"revenue" can mean more than one thing. Which one do you mean?',
  reply_field: 'clarification_reply',
  options: [
    { id: FIN, label: 'Revenue', context: { collection: 'finance' }, reworded_query: REWORDED },
    {
      id: 'urn:mkt#Revenue', label: 'Revenue', context: { collection: 'marketing' },
      reworded_query: 'What is revenue? (Revenue, marketing)',
    },
  ],
};

function assistant(id: string, extra: Partial<ChatMessage>): ChatMessage {
  return { id, role: 'assistant', content: 'x', timestamp: '2026-01-01T00:00:00Z', ...extra };
}

beforeEach(() => {
  consent.given = true;
  Element.prototype.scrollIntoView = vi.fn();
  api.fetchLLMStatus.mockResolvedValue({ enabled: true, endpoint: 'e', disclaimer: '' });
  api.fetchSessions.mockResolvedValue([]);
  api.sendMessage.mockReset();
  api.sendMessage
    .mockResolvedValueOnce({ session_id: 's1', message: assistant('a1', { clarification }) })
    .mockResolvedValue({ session_id: 's1', message: assistant('a2', { content: 'Income.' }) });
});

async function askAmbiguous(input: HTMLElement) {
  fireEvent.change(input, { target: { value: 'What is revenue?' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await screen.findByTestId('clarification-choices');
}

function chooseFinance() {
  fireEvent.click(screen.getByText('collection: finance', { exact: false }).closest('button')!);
}

describe('Ask Ontos page', () => {
  async function renderPage() {
    render(<LLMSearch />);
    const input = await screen.findByRole('textbox');
    await askAmbiguous(input);
  }

  it('rerunning a reworded message sends its choice again', async () => {
    await renderPage();
    chooseFinance();
    await screen.findByText('Income.');
    expect(api.sendMessage).toHaveBeenLastCalledWith(REWORDED, 's1', false, { option_id: FIN });

    const reruns = screen.getAllByTitle('Run again');
    const rerun = reruns[reruns.length - 1];
    fireEvent.click(rerun);

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(3));
    expect(api.sendMessage).toHaveBeenLastCalledWith(REWORDED, 's1', false, { option_id: FIN });
  });

  it('a choice made without consent is sent once consent is given', async () => {
    await renderPage();
    consent.given = false;
    chooseFinance();
    expect(api.sendMessage).toHaveBeenCalledTimes(1);

    fireEvent.click(await screen.findByText('accept-consent'));

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(2));
    expect(api.sendMessage).toHaveBeenLastCalledWith(REWORDED, 's1', false, { option_id: FIN });
  });
});

describe('Ask Ontos panel', () => {
  it('a choice made without consent is sent once consent is given', async () => {
    localStorage.setItem('copilot-welcome-dismissed', 'true');
    act(() => useCopilotStore.getState().actions.openPanel());
    render(<CopilotPanel />);
    await askAmbiguous(await screen.findByRole('textbox'));
    consent.given = false;
    chooseFinance();
    expect(api.sendMessage).toHaveBeenCalledTimes(1);

    fireEvent.click(await screen.findByText('accept-consent'));

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(2));
    expect(api.sendMessage).toHaveBeenLastCalledWith(
      REWORDED, 's1', undefined, { option_id: FIN },
    );
  });
});
