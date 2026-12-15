/**
 * The wizard reads the contract context afresh on every open: reopened for
 * another contract, or for a new one, it doesn't show (and save) the context
 * of the contract it was open for before.
 */
import { screen } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { renderWithProviders } from '@/test/utils'
import DataContractWizardDialog from './data-contract-wizard-dialog'

vi.mock('@/hooks/use-domains', () => ({
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}))
vi.mock('@/hooks/use-toast', () => ({
  default: () => ({ toast: vi.fn() }),
  useToast: () => ({ toast: vi.fn() }),
}))
vi.mock('@/components/business-concepts/business-concepts-display', () => ({
  default: () => <div data-testid="business-concepts-display" />,
}))

const contract = (name: string, instructions: string, constraint: string) => ({
  name,
  version: '1.0.0',
  context: { instructions, constraints: [{ id: `${name}-c`, constraint }] },
})

describe('DataContractWizardDialog context', () => {
  it('shows the context of the contract it is opened for', () => {
    const props = { onOpenChange: vi.fn(), onSubmit: vi.fn() }
    const { rerender } = renderWithProviders(
      <DataContractWizardDialog isOpen={true} initial={contract('a', 'Use for churn only.', 'No join A.')} {...props} />,
    )
    expect(screen.getByDisplayValue('Use for churn only.')).toBeInTheDocument()
    expect(screen.getByDisplayValue('No join A.')).toBeInTheDocument()

    rerender(<DataContractWizardDialog isOpen={false} initial={contract('a', 'Use for churn only.', 'No join A.')} {...props} />)
    rerender(<DataContractWizardDialog isOpen={true} initial={contract('b', 'Use for LTV.', 'No join B.')} {...props} />)
    expect(screen.getByDisplayValue('Use for LTV.')).toBeInTheDocument()
    expect(screen.getByDisplayValue('No join B.')).toBeInTheDocument()
    expect(screen.queryByDisplayValue('Use for churn only.')).not.toBeInTheDocument()

    rerender(<DataContractWizardDialog isOpen={false} initial={contract('b', 'Use for LTV.', 'No join B.')} {...props} />)
    rerender(<DataContractWizardDialog isOpen={true} {...props} />)
    expect(screen.queryByDisplayValue('Use for LTV.')).not.toBeInTheDocument()
    expect(screen.queryByDisplayValue('No join B.')).not.toBeInTheDocument()
  })
})
