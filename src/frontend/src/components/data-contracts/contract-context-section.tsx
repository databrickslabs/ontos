import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Pencil } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { isNewerOdcsVersion, UNVERSIONED_ODCS_VERSION } from '@/lib/odcs-versions'
import ContractContextFormDialog from './contract-context-form-dialog'
import { contextStateFrom } from './contract-context'

/** The first ODCS version whose documents carry a contract's context. */
const CONTEXT_ODCS_VERSION = 'v3.2.0'

type ContractContextSectionProps = {
  /** The contract's `context`, as the API returns it. */
  context?: unknown
  apiVersion?: string
  /** Whether the caller may edit the contract here (shows Edit Context). */
  canEdit: boolean
  /**
   * Saves the contract's `context` with the update API: `{}` removes it. It
   * reports a failure itself and rejects, which keeps the dialog open.
   */
  onSave: (context: Record<string, unknown>) => Promise<void>
}

/**
 * The Context section of a contract's details page: its ODCS v3.2.0 context
 * (RFC-0038), read-only, and an edit dialog for those who may edit it.
 */
export default function ContractContextSection({
  context, apiVersion, canEdit, onSave,
}: ContractContextSectionProps) {
  const { t } = useTranslation(['data-contracts'])
  const [isOpen, setIsOpen] = useState(false)
  const state = contextStateFrom(context)
  const verifiedStatements = state.verifiedStatements.filter((s) => s.question.trim())
  const constraints = state.constraints.filter((c) => c.constraint.trim())
  const instructions = state.instructions.trim()
  const isEmpty = !instructions && !verifiedStatements.length && !constraints.length
  // Older versions keep the context, but their export leaves it out
  // (no apiVersion is read as v3.1.0, as everywhere in the UI)
  const notExported = isNewerOdcsVersion(CONTEXT_ODCS_VERSION, apiVersion || '')

  return (
    <Card>
      <CardHeader>
        <div className="flex items-start justify-between gap-4">
          <div>
            <CardTitle className="text-xl">{t('data-contracts:context.title')}</CardTitle>
            <CardDescription>{t('data-contracts:context.hint')}</CardDescription>
          </div>
          {canEdit && (
            <Button size="sm" variant="outline" onClick={() => setIsOpen(true)}>
              <Pencil className="h-4 w-4 mr-1.5" />
              {t('data-contracts:detailsView.context.edit')}
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {notExported && !isEmpty && (
          <p className="text-xs text-muted-foreground">
            {t('data-contracts:detailsView.context.notExported', {
              apiVersion: apiVersion || UNVERSIONED_ODCS_VERSION, version: CONTEXT_ODCS_VERSION })}
          </p>
        )}
        {isEmpty ? (
          <p className="text-sm text-muted-foreground">
            {t('data-contracts:detailsView.context.none')}
          </p>
        ) : (
          <>
            {instructions && (
              <div>
                <Label className="text-base font-semibold">{t('data-contracts:context.instructions')}</Label>
                <p className="text-sm text-muted-foreground whitespace-pre-wrap mt-1">{instructions}</p>
              </div>
            )}
            {verifiedStatements.length > 0 && (
              <div>
                <Label className="text-base font-semibold">{t('data-contracts:context.verifiedStatements')}</Label>
                <dl className="mt-1 space-y-2">
                  {verifiedStatements.map((s, i) => (
                    <div key={i} className="text-sm">
                      <dt className="font-medium">{s.question}</dt>
                      <dd className="text-muted-foreground">
                        {s.answer.trim() || t('data-contracts:detailsView.context.noAnswer')}
                      </dd>
                    </div>
                  ))}
                </dl>
              </div>
            )}
            {constraints.length > 0 && (
              <div>
                <Label className="text-base font-semibold">{t('data-contracts:context.constraints')}</Label>
                <ul className="mt-1 list-disc pl-5 text-sm text-muted-foreground space-y-1">
                  {constraints.map((c, i) => <li key={i}>{c.constraint}</li>)}
                </ul>
              </div>
            )}
          </>
        )}
      </CardContent>
      <ContractContextFormDialog
        isOpen={isOpen}
        onOpenChange={setIsOpen}
        initial={context}
        onSubmit={onSave}
      />
    </Card>
  )
}
