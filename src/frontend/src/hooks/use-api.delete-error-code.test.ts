/**
 * A refused DELETE carries the coded error's code and params, as the other
 * methods do, so the caller can show it translated (#1538: deleting a
 * notification recipient that policies name answers a coded 409).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useApi } from './use-api';

const policies = [{ id: 'p1', name: 'Stewardship' }];

describe('useApi DELETE error code', () => {
  beforeEach(() => {
    global.fetch = vi.fn().mockResolvedValueOnce({
      ok: false,
      status: 409,
      headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => ({
        detail: {
          code: 'notification_recipient_in_use',
          message: "'Priv' is named by 1 compliance policy; change those first",
          params: { recipient: 'Priv', policies },
        },
      }),
    });
  });

  it('returns the code and params of a coded error', async () => {
    const { result } = renderHook(() => useApi());

    const response = await result.current.delete('/api/settings/notification-recipients/1');

    expect(response.status).toBe(409);
    expect(response.errorCode).toBe('notification_recipient_in_use');
    expect(response.errorParams).toEqual({ recipient: 'Priv', policies });
    expect(response.error).toBe("'Priv' is named by 1 compliance policy; change those first");
  });
});
