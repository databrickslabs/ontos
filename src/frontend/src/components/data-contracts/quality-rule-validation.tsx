import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { AlertTriangle, CheckCircle2, Info } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { ContentSkeleton } from '@/components/common/content-skeleton'
import { useApi } from '@/hooks/use-api'
import type { QualityRuleConflict, QualityRuleNotExecutable, QualityRuleValidation } from '@/types/data-contract'

const SAMPLE: QualityRuleValidation = {
  unknown_rules: [
    { check_id: 's1', name: 'sample rule', rule: 'sample', status: 'unknown', schema_object: 'table', property: 'column' },
  ],
  conflicts: [],
  not_executable: [],
}

/** `{schema_object}.{property}` or the object alone. */
function targetText(schemaObject: string | null, property: string | null): string {
  return [schemaObject, property].filter(Boolean).join('.')
}

function thresholdText(operators: Record<string, unknown>, unit: string): string {
  const parts = Object.entries(operators).map(([op, value]) => `${op} ${JSON.stringify(value)}`)
  return parts.length ? `${parts.join(', ')} (${unit})` : unit
}

type Props = {
  contractId: string
  /** Changes when the rules are saved, to load the validation again */
  reloadKey?: unknown
}

/**
 * Unknown rule names and conflicts between sources on a contract's quality
 * rules (`GET /api/data-contracts/{id}/quality-rules/validation`). For gating,
 * the contract's rule (or the column's required flag) wins. Rules DQX can't
 * run are listed with the reason (#2235).
 */
export default function QualityRuleValidationPanel({ contractId, reloadKey }: Props) {
  const { t } = useTranslation(['data-contracts'])
  const { get } = useApi()
  const [validation, setValidation] = useState<QualityRuleValidation | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    const response = await get<QualityRuleValidation>(`/api/data-contracts/${contractId}/quality-rules/validation`)
    if (response.error || !response.data) {
      setError(response.error || t('data-contracts:quality.validation.loadFailed', 'Could not check the quality rules.'))
      return
    }
    setError(null)
    setValidation(response.data)
  }, [contractId, get, t])

  useEffect(() => {
    void load()
  }, [load, reloadKey])

  const conflictText = (conflict: QualityRuleConflict): string => {
    const target = targetText(conflict.schema_object, conflict.property)
    if (conflict.kind === 'required_nullable') {
      const origin = conflict.checks[0]?.origin ?? ''
      return conflict.contract_required
        ? t('data-contracts:quality.validation.requiredButNullable', '{{target}} is required in the contract, but a rule from {{origin}} allows nulls. The contract wins.', { target, origin: t(`data-contracts:quality.origins.${origin}`, origin) })
        : t('data-contracts:quality.validation.nullableButRequired', '{{target}} is nullable in the contract, but a rule from {{origin}} requires a value. The contract wins.', { target, origin: t(`data-contracts:quality.origins.${origin}`, origin) })
    }
    return t('data-contracts:quality.validation.thresholds', '{{target}}: different thresholds for {{metric}} from different sources.', { target, metric: conflict.metric ?? '' })
  }

  /** Why DQX can't run a rule (#2235): one text per `dqx_*` code, with its parameters */
  const notExecutableText = (rule: QualityRuleNotExecutable): string => {
    const reason = t(`data-contracts:quality.validation.notExecutable.${rule.code}`, {
      defaultValue: t('data-contracts:quality.validation.notExecutable.fallback', 'DQX can\'t run it ({{code}}).', { code: rule.code }),
      ...Object.fromEntries(Object.entries(rule.params ?? {}).map(([key, value]) => [key, String(value ?? '')])),
    })
    return t('data-contracts:quality.validation.notExecutableRule', '"{{name}}" ({{target}}) is not run: {{reason}}', {
      name: rule.name ?? '',
      target: targetText(rule.schema_object, rule.property),
      reason,
    })
  }

  return (
    <div className="mt-4 space-y-2" data-testid="quality-rule-validation">
      <div className="text-sm font-medium">{t('data-contracts:quality.validation.title', 'Rule validation')}</div>
      <ContentSkeleton data={validation} sample={SAMPLE} error={error ? <p className="text-sm text-destructive">{error}</p> : undefined}>
        {(data) => (
          data.unknown_rules.length === 0 && data.conflicts.length === 0 && (data.not_executable ?? []).length === 0 ? (
            <div className="text-sm text-muted-foreground flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 text-green-600" />
              {t('data-contracts:quality.validation.ok', 'All rule names are known and no sources conflict.')}
            </div>
          ) : (
            <ul className="space-y-2">
              {data.unknown_rules.map((unknown) => (
                <li key={`u-${unknown.check_id}`} className="text-sm flex items-start gap-2" data-testid="quality-rule-unknown">
                  <AlertTriangle className="h-4 w-4 text-amber-600 mt-0.5 shrink-0" />
                  <span>
                    {t('data-contracts:quality.validation.unknownRule', 'Unknown rule name "{{rule}}" in "{{name}}" ({{target}}).', {
                      rule: unknown.rule ?? '',
                      name: unknown.name ?? '',
                      target: targetText(unknown.schema_object, unknown.property),
                    })}
                  </span>
                </li>
              ))}
              {(data.not_executable ?? []).map((rule, index) => (
                <li key={`x-${rule.check_id ?? index}-${index}`} className="text-sm text-muted-foreground flex items-start gap-2" data-testid="quality-rule-not-executable" data-code={rule.code}>
                  <Info className="h-4 w-4 mt-0.5 shrink-0" />
                  <span>{notExecutableText(rule)}</span>
                </li>
              ))}
              {data.conflicts.map((conflict, index) => (
                <li key={`c-${index}`} className="text-sm space-y-1" data-testid="quality-rule-conflict">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="h-4 w-4 text-destructive mt-0.5 shrink-0" />
                    <span>{conflictText(conflict)}</span>
                  </div>
                  <ul className="ml-6 space-y-1">
                    {conflict.checks.map((check) => (
                      <li key={check.check_id ?? check.name ?? ''} className="text-xs text-muted-foreground flex items-center gap-2">
                        <Badge variant="outline" className="text-xs">{t(`data-contracts:quality.origins.${check.origin}`, check.origin)}</Badge>
                        <span>{check.name}</span>
                        <span className="font-mono">{thresholdText(check.thresholds.operators, check.thresholds.unit)}</span>
                        {check.check_id && conflict.winner_check_ids.includes(check.check_id) && (
                          <Badge variant="secondary" className="text-xs">{t('data-contracts:quality.validation.wins', 'used for gating')}</Badge>
                        )}
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </ul>
          )
        )}
      </ContentSkeleton>
    </div>
  )
}
