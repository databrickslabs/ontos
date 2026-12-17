import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import type { ContextConstraintState, ContextVerifiedStatementState } from './contract-context'

type Update<T> = (update: (previous: T) => T) => void

type ContractContextEditorProps = {
  instructions: string
  onInstructionsChange: (instructions: string) => void
  verifiedStatements: ContextVerifiedStatementState[]
  onVerifiedStatementsChange: Update<ContextVerifiedStatementState[]>
  constraints: ContextConstraintState[]
  onConstraintsChange: Update<ContextConstraintState[]>
}

/**
 * The ODCS v3.2.0 context of a contract (RFC-0038): instructions, verified
 * questions and answers, and constraints for LLMs and BI tools.
 */
export default function ContractContextEditor({
  instructions, onInstructionsChange,
  verifiedStatements, onVerifiedStatementsChange,
  constraints, onConstraintsChange,
}: ContractContextEditorProps) {
  const { t } = useTranslation(['data-contracts'])

  return (
    <div className="border-t pt-6 space-y-3">
      <div>
        <Label className="text-sm font-medium">{t('data-contracts:context.title')}</Label>
        <p className="text-xs text-muted-foreground mt-0.5">{t('data-contracts:context.hint')}</p>
      </div>
      <div>
        <Label htmlFor="contract-context-instructions" className="text-xs">
          {t('data-contracts:context.instructions')}
        </Label>
        <Textarea
          id="contract-context-instructions"
          value={instructions}
          onChange={(e) => onInstructionsChange(e.target.value)}
          placeholder={t('data-contracts:context.instructionsPlaceholder')}
          className="mt-1 min-h-[70px]"
        />
      </div>

      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <Label className="text-xs">{t('data-contracts:context.verifiedStatements')}</Label>
          <Button type="button" variant="outline" size="sm" className="h-7"
            aria-label={t('data-contracts:context.addVerifiedStatement')}
            onClick={() => onVerifiedStatementsChange((p) => [...p, { question: '', answer: '' }])}>
            {t('data-contracts:context.add')}
          </Button>
        </div>
        {verifiedStatements.map((s, i) => (
          <div key={i} className="grid grid-cols-[1fr_1fr_auto] gap-2 items-start">
            <Input value={s.question} placeholder={t('data-contracts:context.question')}
              aria-label={t('data-contracts:context.question')}
              onChange={(e) => onVerifiedStatementsChange((p) => p.map(
                (x, j) => j === i ? { ...x, question: e.target.value } : x))} />
            <Input value={s.answer} placeholder={t('data-contracts:context.answer')}
              aria-label={t('data-contracts:context.answer')}
              onChange={(e) => onVerifiedStatementsChange((p) => p.map(
                (x, j) => j === i ? { ...x, answer: e.target.value } : x))} />
            <Button type="button" variant="ghost" size="sm" className="h-9"
              onClick={() => onVerifiedStatementsChange((p) => p.filter((_, j) => j !== i))}>
              {t('data-contracts:context.remove')}
            </Button>
          </div>
        ))}
      </div>

      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <Label className="text-xs">{t('data-contracts:context.constraints')}</Label>
          <Button type="button" variant="outline" size="sm" className="h-7"
            aria-label={t('data-contracts:context.addConstraint')}
            onClick={() => onConstraintsChange((p) => [...p, { constraint: '' }])}>
            {t('data-contracts:context.add')}
          </Button>
        </div>
        {constraints.map((c, i) => (
          <div key={i} className="grid grid-cols-[1fr_auto] gap-2 items-start">
            <Input value={c.constraint}
              placeholder={t('data-contracts:context.constraintPlaceholder')}
              aria-label={t('data-contracts:context.constraint')}
              onChange={(e) => onConstraintsChange((p) => p.map(
                (x, j) => j === i ? { ...x, constraint: e.target.value } : x))} />
            <Button type="button" variant="ghost" size="sm" className="h-9"
              onClick={() => onConstraintsChange((p) => p.filter((_, j) => j !== i))}>
              {t('data-contracts:context.remove')}
            </Button>
          </div>
        ))}
      </div>
    </div>
  )
}
