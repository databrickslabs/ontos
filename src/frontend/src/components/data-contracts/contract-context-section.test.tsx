/**
 * The Context section of a contract's details page: the read-only view, and
 * its edit dialog, which saves the whole context with the update API (`{}`
 * removes it). Takes over the context tests of the deleted contract wizard.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { renderWithProviders } from '@/test/utils'
import ContractContextSection from './contract-context-section'
import { hasContractContext } from './contract-context'

const toast = vi.fn()
vi.mock('@/hooks/use-toast', () => ({
  default: () => ({ toast }),
  useToast: () => ({ toast }),
}))

const stored = {
  instructions: 'Use for churn only.',
  verifiedStatements: [{
    id: 'vs-1', question: 'Is it deduplicated?', answer: 'Yes', tags: ['dq'],
  }],
  constraints: [{ id: 'c-1', constraint: 'Do not join to marketing_events.' }],
}

const openDialog = () => fireEvent.click(screen.getByRole('button', { name: 'Edit Context' }))
const save = () => fireEvent.click(screen.getByRole('button', { name: 'Save' }))

describe('ContractContextSection', () => {
  beforeEach(() => toast.mockClear())

  it('shows the context read-only, without Edit to those who may not edit', () => {
    renderWithProviders(
      <ContractContextSection context={stored} apiVersion="v3.2.0" canEdit={false} onSave={vi.fn()} />,
    )

    expect(screen.getByText('Use for churn only.')).toBeInTheDocument()
    expect(screen.getByText('Is it deduplicated?')).toBeInTheDocument()
    expect(screen.getByText('Yes')).toBeInTheDocument()
    expect(screen.getByText('Do not join to marketing_events.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit Context' })).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByText(/export leaves it out/)).not.toBeInTheDocument()
  })

  it('says when there is no context, and reads the string shorthand', () => {
    const { unmount } = renderWithProviders(
      <ContractContextSection context={undefined} apiVersion="v3.2.0" canEdit onSave={vi.fn()} />,
    )
    expect(screen.getByText('No context defined.')).toBeInTheDocument()
    unmount()

    renderWithProviders(
      <ContractContextSection context="Churn only." apiVersion="v3.2.0" canEdit={false} onSave={vi.fn()} />,
    )
    expect(screen.getByText('Churn only.')).toBeInTheDocument()
  })

  it('notes that an older version keeps the context but does not export it', () => {
    renderWithProviders(
      <ContractContextSection context={stored} apiVersion="v3.1.0" canEdit={false} onSave={vi.fn()} />,
    )

    expect(screen.getByText(/ODCS v3\.1\.0 export leaves it out.*to v3\.2\.0/)).toBeInTheDocument()
  })

  it('saves an edit with the fields of each item it does not edit', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    renderWithProviders(
      <ContractContextSection context={stored} apiVersion="v3.2.0" canEdit onSave={onSave} />,
    )
    openDialog()

    fireEvent.change(screen.getByDisplayValue('Yes'), { target: { value: ' Yes, by order id ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add a constraint' }))
    fireEvent.change(screen.getAllByRole('textbox', { name: 'Constraint' })[1],
      { target: { value: 'No PII export.' } })
    save()

    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(onSave.mock.calls[0][0]).toEqual({
      instructions: 'Use for churn only.',
      verifiedStatements: [{ ...stored.verifiedStatements[0], answer: 'Yes, by order id' }],
      constraints: [stored.constraints[0], { constraint: 'No PII export.' }],
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('saves {} when every field of a stored context is cleared, so the save removes it',
    async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    renderWithProviders(
      <ContractContextSection context={stored} apiVersion="v3.2.0" canEdit onSave={onSave} />,
    )
    openDialog()

    fireEvent.change(screen.getByDisplayValue('Use for churn only.'), { target: { value: '' } })
    fireEvent.change(screen.getByDisplayValue('Is it deduplicated?'), { target: { value: ' ' } })
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[1])
    save()

    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(onSave.mock.calls[0][0]).toEqual({})
  })

  it('saves nothing for an empty form when the contract had no context', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    renderWithProviders(
      <ContractContextSection context={undefined} apiVersion="v3.2.0" canEdit onSave={onSave} />,
    )
    openDialog()
    save()

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(onSave).not.toHaveBeenCalled()
  })

  it('reads the context afresh on every open', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    const { rerender } = renderWithProviders(
      <ContractContextSection context={stored} apiVersion="v3.2.0" canEdit onSave={onSave} />,
    )
    openDialog()
    fireEvent.change(screen.getByDisplayValue('Use for churn only.'), { target: { value: 'Unsaved' } })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    rerender(
      <ContractContextSection
        context={{ instructions: 'Use for LTV.' }} apiVersion="v3.2.0" canEdit onSave={onSave} />,
    )
    openDialog()

    expect(screen.getByDisplayValue('Use for LTV.')).toBeInTheDocument()
    expect(screen.queryByDisplayValue('Unsaved')).not.toBeInTheDocument()
    expect(screen.queryByDisplayValue('Do not join to marketing_events.')).not.toBeInTheDocument()
  })

  it('keeps the dialog open with the edit when the save fails', async () => {
    // The page's update reports the failure (one toast), the dialog adds none
    const onSave = vi.fn().mockRejectedValue(new Error('Contract is read-only'))
    renderWithProviders(
      <ContractContextSection context={stored} apiVersion="v3.2.0" canEdit onSave={onSave} />,
    )
    openDialog()
    fireEvent.change(screen.getByDisplayValue('Use for churn only.'), { target: { value: 'Edited' } })
    save()

    await waitFor(() => expect(onSave).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled())
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Edited')).toBeInTheDocument()
    expect(toast).not.toHaveBeenCalled()
  })
})

describe('hasContractContext', () => {
  it('is true only for a context with something in it', () => {
    expect(hasContractContext(stored)).toBe(true)
    expect(hasContractContext('Churn only.')).toBe(true)
    expect(hasContractContext(undefined)).toBe(false)
    expect(hasContractContext({})).toBe(false)
    expect(hasContractContext({ instructions: ' ', constraints: [] })).toBe(false)
  })
})
