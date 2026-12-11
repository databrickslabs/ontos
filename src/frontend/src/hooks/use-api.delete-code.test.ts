/**
 * A DELETE that fails with a coded error (`detail: {code, message, params}`) passes the
 * code and its params on, as the other methods do, so the caller can translate the text
 * (the business role "still in use" refusal, #1847).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useApi } from './use-api';

describe('useApi delete error code', () => {
  beforeEach(() => {
    global.fetch = vi.fn();
  });

  it('returns the code and params of a coded 409', async () => {
    (global.fetch as any).mockResolvedValueOnce({
      ok: false,
      status: 409,
      headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => ({
        detail: {
          code: 'business_role_in_use',
          message: 'Business role \'Steward\' is still used by 1 owner assignment(s).',
          params: { owner_assignments: 1, workflows: [] },
        },
      }),
    });
    const { result } = renderHook(() => useApi());

    const response = await result.current.delete('/api/business-roles/1');

    expect(response.status).toBe(409);
    expect(response.errorCode).toBe('business_role_in_use');
    expect(response.errorParams).toEqual({ owner_assignments: 1, workflows: [] });
    expect(response.error).toContain('still used by 1 owner assignment(s)');
  });

  it('leaves the code out of a plain error', async () => {
    (global.fetch as any).mockResolvedValueOnce({
      ok: false,
      status: 500,
      headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => ({ detail: 'Failed to delete business role' }),
    });
    const { result } = renderHook(() => useApi());

    const response = await result.current.delete('/api/business-roles/1');

    expect(response.error).toBe('Failed to delete business role');
    expect(response.errorCode).toBeUndefined();
  });
});
