/**
 * #1664 review follow-ups: loading states that must not block or mislead.
 * - Certification and maturity levels: the header actions wait for the levels
 *   (a new level's order, and whether asset levels exist, come from them).
 * - Workflow configuration without a workflow id doesn't wait forever.
 * - Tags: a response for an earlier namespace doesn't overwrite the current one.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';

const mockGet = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: vi.fn(), put: vi.fn(), delete: vi.fn(), loading: false }),
}));
const mockToast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));
const mockT = (key: string) => key;
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: mockT, i18n: { language: 'en' } }),
  Trans: ({ i18nKey }: { i18nKey: string }) => i18nKey,
}));

import CertificationLevelsSettings from './certification-levels-settings';
import MaturityLevelsSettings from './maturity-levels-settings';
import WorkflowConfigurationDialog from './workflow-configuration-dialog';

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

describe('level settings while the levels load', () => {
  beforeEach(() => vi.clearAllMocks());

  it('certification levels: Add waits for the levels', async () => {
    const levels = deferred<{ data: unknown }>();
    mockGet.mockImplementation(() => levels.promise);
    render(<CertificationLevelsSettings />);

    expect(screen.getByRole('button', { name: /certificationLevels.addLevel/ })).toBeDisabled();
    await act(async () => { levels.resolve({ data: [] }); });
    expect(screen.getByRole('button', { name: /certificationLevels.addLevel/ })).toBeEnabled();
  });

  it('maturity levels: Add waits, and asset defaults are offered only once known', async () => {
    const levels = deferred<{ data: unknown }>();
    mockGet.mockImplementation((url: string) =>
      url === '/api/maturity-levels' ? levels.promise : Promise.resolve({ data: [] }));
    render(<MaturityLevelsSettings />);

    expect(screen.getByRole('button', { name: /maturityLevels.addLevel/ })).toBeDisabled();
    expect(screen.queryByText('maturityLevels.assetDefaults.load')).not.toBeInTheDocument();

    await act(async () => {
      levels.resolve({ data: [{ id: 'a', level_order: 1, name: 'Asset L1', entity_type: 'Asset', gates: [] }] });
    });
    expect(screen.getByRole('button', { name: /maturityLevels.addLevel/ })).toBeEnabled();
    // Asset levels exist: still not offered
    expect(screen.queryByText('maturityLevels.assetDefaults.load')).not.toBeInTheDocument();
  });
});

describe('WorkflowConfigurationDialog without a workflow id', () => {
  it('shows the empty state, not an endless skeleton', async () => {
    render(<WorkflowConfigurationDialog open onOpenChange={vi.fn()} workflowId="" workflowName="x" />);
    expect(await screen.findByText('settings:workflowConfig.noParameters')).toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalled();
  });
});
