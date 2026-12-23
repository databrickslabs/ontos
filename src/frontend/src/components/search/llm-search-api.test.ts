import { afterEach, describe, expect, it, vi } from 'vitest';
import { sendMessage } from './llm-search-api';

function mockChat() {
  const reply = { session_id: 's1', message: { id: 'm1', role: 'assistant', content: 'ok' } };
  const fetchMock = vi.fn(
    async () => ({ ok: true, json: async () => reply }) as unknown as Response,
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function lastBody(fetchMock: ReturnType<typeof mockChat>) {
  const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
  return JSON.parse(calls[calls.length - 1][1].body as string);
}

describe('sendMessage clarification flag (#2188)', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('always asks to clarify; the admin setting is enforced by the backend', async () => {
    const fetchMock = mockChat();
    await sendMessage('What is revenue?');
    expect(lastBody(fetchMock).allow_clarification).toBe(true);
    expect(lastBody(fetchMock).clarification_reply).toBeUndefined();
  });

  it('sends the chosen option with the reworded question', async () => {
    const fetchMock = mockChat();
    await sendMessage('What is revenue? (Revenue, finance)', 's1', false, {
      option_id: 'urn:fin#Revenue',
    });
    const body = lastBody(fetchMock);
    expect(body.allow_clarification).toBe(true);
    expect(body.clarification_reply).toEqual({ option_id: 'urn:fin#Revenue' });
    expect(body.session_id).toBe('s1');
  });
});
