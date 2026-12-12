import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { BrowserRouter, useSearchParams } from 'react-router-dom';

/**
 * #1745 review: the `?persona=` parameter must be gone before the router
 * mounts. Stripped later (with replaceState behind the router's back), the
 * router kept it in its location and the next `setSearchParams` (Explore's view
 * toggle, the Asset Explorer type filter, `?edit=`) wrote it back, so a reload
 * applied the link persona again over the user's own pick.
 */

const HEADERS = {
  token: 'X-Test-Token',
  email: 'X-Test-User-Email',
  groups: 'X-Test-User-Groups',
  username: 'X-Test-User-Username',
  name: 'X-Test-User-Name',
  ip: 'X-Test-User-Ip',
};

const PERSONAS = {
  personas: [
    { id: 'consumer', label: 'Data Consumer', email: 'consumer@test.local', groups: ['consumers'] },
    { id: 'steward', label: 'Data Steward', email: 'steward@test.local', groups: ['stewards'] },
  ],
  headers: HEADERS,
};

/** A view that updates its own query parameter, the way Explore's view toggle does. */
function ViewToggle() {
  const [params, setParams] = useSearchParams();
  return (
    <button
      type="button"
      onClick={() =>
        setParams((prev) => {
          prev.set('view', 'list');
          return prev;
        })
      }
    >
      view={params.get('view')} persona={String(params.get('persona'))}
    </button>
  );
}

describe('?persona= link with the router mounted', () => {
  const realFetch = window.fetch;

  beforeEach(() => {
    vi.resetModules();
    localStorage.setItem('ucapp.testToken', 'secret');
    localStorage.setItem('ucapp.testPersonaId', 'consumer');
    sessionStorage.clear();
  });

  afterEach(() => {
    window.fetch = realFetch;
    localStorage.clear();
    sessionStorage.clear();
    window.history.replaceState(null, '', '/');
  });

  it('does not come back when a view sets its own search params', async () => {
    window.fetch = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify(PERSONAS), { status: 200 })),
    ) as unknown as typeof window.fetch;
    window.history.replaceState(null, '', '/explore?view=grid&persona=steward');
    // As in the app: the store module loads (app.tsx imports it) before the router renders
    const mod = await import('./test-persona-store');
    render(
      <BrowserRouter>
        <ViewToggle />
      </BrowserRouter>,
    );
    await act(() => mod.default.getState().initialize());
    expect(mod.default.getState().selectedPersonaId).toBe('steward');
    expect(screen.getByRole('button').textContent).toBe('view=grid persona=null');

    act(() => screen.getByRole('button').click());

    expect(window.location.pathname + window.location.search).toBe('/explore?view=list');
    // A later pick (menu or Alt+]) isn't overridden by the link
    act(() => mod.default.getState().setPersona('consumer'));
    expect(localStorage.getItem('ucapp.testPersonaId')).toBe('consumer');
  });

  it('removes the parameter where test personas are disabled', async () => {
    window.fetch = vi.fn(() =>
      Promise.resolve(new Response('', { status: 404 })),
    ) as unknown as typeof window.fetch;
    window.history.replaceState(null, '', '/data-products?tab=all&persona=steward');
    const mod = await import('./test-persona-store');
    await mod.default.getState().initialize();
    expect(mod.default.getState().enabled).toBe(false);
    expect(window.location.pathname + window.location.search).toBe('/data-products?tab=all');
  });

  it('removes the parameter when the probe fails', async () => {
    window.fetch = vi.fn(() =>
      Promise.resolve(new Response('', { status: 500 })),
    ) as unknown as typeof window.fetch;
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    window.history.replaceState(null, '', '/?persona=steward');
    const mod = await import('./test-persona-store');
    await mod.default.getState().initialize();
    expect(window.location.search).toBe('');
    warn.mockRestore();
  });
});
