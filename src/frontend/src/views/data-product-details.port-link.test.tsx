/**
 * The Link Asset picker on an output port offers what the backend reports.
 *
 * The asset types and the predicate come from
 * GET /api/ontology/entity-types/relationships; the view keeps no list. When
 * that call fails the picker stays unavailable and no local list takes over.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const mocks = vi.hoisted(() => ({ selectorProps: null as any }));

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock('@/components/common/asset-selector', () => ({
  AssetSelector: (props: any) => {
    mocks.selectorProps = props;
    return props.isOpen ? (
      <button
        onClick={() => props.onConfirm([
          { id: 'mv-1', name: 'revenue', asset_type_name: 'Metric View' },
        ])}
      >
        confirm-selection
      </button>
    ) : null;
  },
}));

import { PortLinkedAssets } from './data-product-details';

const PORT_RELATIONSHIPS = {
  type_iri: 'http://ontos.app/ontology#OutputPort',
  outgoing: [
    { property_name: 'portHasTable', target_asset_types: ['Table'] },
    { property_name: 'portHasView', target_asset_types: ['View', 'Metric View'] },
  ],
  incoming: [],
};

function mockFetch(relationshipsResponse: () => Response) {
  const calls: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    if (url.startsWith('/api/ontology/entity-types/relationships')) return relationshipsResponse();
    if (url === '/api/entity-relationships') return new Response('{}', { status: 201 });
    return new Response('[]', { status: 200 });
  }));
  return calls;
}

const renderPort = () => render(
  <MemoryRouter><PortLinkedAssets portId="port-1" portName="Daily" canEdit /></MemoryRouter>,
);

describe('PortLinkedAssets link flow', () => {
  beforeEach(() => { mocks.selectorProps = null; });
  afterEach(() => vi.unstubAllGlobals());

  it('lists the backend types in the picker and posts the predicate the backend gave', async () => {
    const body = JSON.stringify(PORT_RELATIONSHIPS);
    const calls = mockFetch(() => new Response(body, { status: 200 }));
    renderPort();

    const button = await screen.findByRole('button', { name: /link asset/i });
    await waitFor(() => expect(button).toBeEnabled());
    expect(mocks.selectorProps.targetAssetTypes).toEqual(['Table', 'View', 'Metric View']);

    fireEvent.click(button);
    fireEvent.click(await screen.findByText('confirm-selection'));

    const posted = () => calls.some((c) => c.url === '/api/entity-relationships');
    await waitFor(() => expect(posted()).toBe(true));
    const post = calls.find((c) => c.url === '/api/entity-relationships')!;
    expect(JSON.parse(post.init!.body as string)).toEqual({
      source_type: 'OutputPort',
      source_id: 'port-1',
      target_type: 'Metric View',
      target_id: 'mv-1',
      relationship_type: 'portHasView',
    });
  });

  it('shows an error and offers no picker when the endpoint fails', async () => {
    const calls = mockFetch(() => new Response('{}', { status: 500 }));
    renderPort();

    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /link asset/i })).toBeDisabled();
    expect(mocks.selectorProps).toBeNull();
    expect(calls.filter((c) => c.url === '/api/entity-relationships')).toHaveLength(0);
  });
});
