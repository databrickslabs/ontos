import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { useToast } from '@/hooks/use-toast'
import ContractContextEditor from './contract-context-editor'
import { contextPayloadForSave, contextStateFrom, type ContractContextState } from './contract-context'

type ContractContextFormDialogProps = {
  isOpen: boolean
  onOpenChange: (open: boolean) => void
  /** The contract's stored `context`, as the API returns it. */
  initial?: unknown
  /** Saves the contract's `context`: `{}` removes the stored one. */
  onSubmit: (context: Record<string, unknown>) => Promise<void>
}

/**
 * Edits a contract's ODCS v3.2.0 context (RFC-0038). A save replaces the
 * stored context as a whole; clearing every field sends `{}`, which removes it.
 */
export default function ContractContextFormDialog({
  isOpen, onOpenChange, initial, onSubmit,
}: ContractContextFormDialogProps) {
  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
        {/* Mounted on every open, so the form reads the stored context afresh */}
        <ContractContextForm initial={initial} onOpenChange={onOpenChange} onSubmit={onSubmit} />
      </DialogContent>
    </Dialog>
  )
}

function ContractContextForm({
  initial, onOpenChange, onSubmit,
}: Omit<ContractContextFormDialogProps, 'isOpen'>) {
  const { t } = useTranslation(['data-contracts', 'common'])
  const { toast } = useToast()
  const [state, setState] = useState<ContractContextState>(() => contextStateFrom(initial))
  const [isSubmitting, setIsSubmitting] = useState(false)

  const handleSubmit = async () => {
    const context = contextPayloadForSave(state, initial)
    if (context === undefined) {
      // Nothing stored and nothing entered: nothing to save
      onOpenChange(false)
      return
    }
    setIsSubmitting(true)
    try {
      await onSubmit(context)
      onOpenChange(false)
    } catch (error) {
      toast({
        title: t('common:toast.error'),
        description: error instanceof Error && error.message
          ? error.message
          : t('data-contracts:contextDialog.saveError'),
        variant: 'destructive',
      })
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{t('data-contracts:contextDialog.title')}</DialogTitle>
        <DialogDescription>{t('data-contracts:context.hint')}</DialogDescription>
      </DialogHeader>
      <ContractContextEditor
        instructions={state.instructions}
        onInstructionsChange={(instructions) => setState((s) => ({ ...s, instructions }))}
        verifiedStatements={state.verifiedStatements}
        onVerifiedStatementsChange={(update) => setState((s) => ({
          ...s, verifiedStatements: update(s.verifiedStatements) }))}
        constraints={state.constraints}
        onConstraintsChange={(update) => setState((s) => ({
          ...s, constraints: update(s.constraints) }))}
      />
      <DialogFooter>
        <Button variant="outline" onClick={() => onOpenChange(false)} disabled={isSubmitting}>
          {t('data-contracts:contextDialog.cancel')}
        </Button>
        <Button onClick={handleSubmit} disabled={isSubmitting}>
          {isSubmitting
            ? t('data-contracts:contextDialog.saving')
            : t('data-contracts:contextDialog.save')}
        </Button>
      </DialogFooter>
    </>
  )
}
