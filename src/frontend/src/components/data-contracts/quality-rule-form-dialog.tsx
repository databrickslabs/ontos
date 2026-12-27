import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { Badge } from '@/components/ui/badge'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { useToast } from '@/hooks/use-toast'
import { ODCS_QUALITY_METRICS, type QualityRule } from '@/types/data-contract'
import { legacyRuleHint, parseRuleArguments } from '@/lib/quality-rule-model'

type QualityRuleFormProps = {
  isOpen: boolean
  onOpenChange: (open: boolean) => void
  onSubmit: (rule: QualityRule) => Promise<void>
  initial?: QualityRule
}

const QUALITY_DIMENSIONS = ['accuracy', 'completeness', 'conformity', 'consistency', 'coverage', 'timeliness', 'uniqueness']
const QUALITY_TYPES = ['text', 'library', 'sql', 'custom']
const QUALITY_SEVERITIES = ['info', 'warning', 'error']
const BUSINESS_IMPACTS = ['operational', 'regulatory']
const QUALITY_LEVELS = ['contract', 'object', 'property']
const NO_METRIC = '__none__'

export default function QualityRuleFormDialog({ isOpen, onOpenChange, onSubmit, initial }: QualityRuleFormProps) {
  const { t } = useTranslation(['data-contracts', 'common'])
  const { toast } = useToast()
  const [isSubmitting, setIsSubmitting] = useState(false)

  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [level, setLevel] = useState('object')
  const [dimension, setDimension] = useState('completeness')
  const [businessImpact, setBusinessImpact] = useState('operational')
  const [severity, setSeverity] = useState('warning')
  const [type, setType] = useState('library')
  const [query, setQuery] = useState('')
  const [rule, setRule] = useState('')
  const [metric, setMetric] = useState<string>(NO_METRIC)
  const [argumentsText, setArgumentsText] = useState('')

  useEffect(() => {
    if (isOpen && initial) {
      setName(initial.name || '')
      setDescription(initial.description || '')
      setLevel(initial.level || 'object')
      setDimension(initial.dimension || 'completeness')
      setBusinessImpact(initial.businessImpact || initial.business_impact || 'operational')
      setSeverity(initial.severity || 'warning')
      setType(initial.type || 'library')
      setQuery(initial.query || '')
      setRule(initial.rule || '')
      setMetric(initial.metric || NO_METRIC)
      setArgumentsText(initial.arguments ? JSON.stringify(initial.arguments, null, 2) : '')
    } else if (isOpen && !initial) {
      setName('')
      setDescription('')
      setLevel('object')
      setDimension('completeness')
      setBusinessImpact('operational')
      setSeverity('warning')
      setType('library')
      setQuery('')
      setRule('')
      setMetric(NO_METRIC)
      setArgumentsText('')
    }
  }, [isOpen, initial])

  const isLibrary = type === 'library'
  const hint = isLibrary ? legacyRuleHint(initial, rule, metric === NO_METRIC ? null : metric) : null

  const handleSubmit = async () => {
    if (!name.trim()) {
      toast({ title: t('data-contracts:quality.validationError', 'Validation Error'), description: t('data-contracts:quality.nameRequired', 'Rule name is required'), variant: 'destructive' })
      return
    }

    const parsedArguments = isLibrary ? parseRuleArguments(argumentsText) : { value: null }
    if ('error' in parsedArguments) {
      toast({ title: t('data-contracts:quality.validationError', 'Validation Error'), description: t('data-contracts:quality.argumentsInvalid', 'Arguments must be a JSON object, e.g. {"validValues": ["a", "b"]}'), variant: 'destructive' })
      return
    }

    setIsSubmitting(true)
    try {
      // Fields the form doesn't edit (operators, tags, origin ...) are kept as read
      const qualityRule: QualityRule = {
        ...(initial ?? {}),
        name: name.trim(),
        description: description.trim() || undefined,
        level,
        dimension,
        businessImpact,
        business_impact: businessImpact,
        severity,
        type,
        query: query.trim() || undefined,
        rule: rule.trim() || undefined,
        metric: isLibrary && metric !== NO_METRIC ? metric : null,
        // ODCS has arguments on library rules only
        arguments: isLibrary ? parsedArguments.value : null,
      }

      await onSubmit(qualityRule)
      onOpenChange(false)
    } catch (error: any) {
      toast({
        title: t('common:toast.error'),
        description: error?.message || t('data-contracts:quality.saveError', 'Failed to save quality rule'),
        variant: 'destructive',
      })
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{initial ? t('data-contracts:quality.editTitle', 'Edit Quality Rule') : t('data-contracts:quality.addTitle', 'Add Quality Rule')}</DialogTitle>
          <DialogDescription>
            {t('data-contracts:quality.description', 'Define a data quality check for this contract.')}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-4">
          <div className="space-y-2">
            <Label htmlFor="name">
              {t('data-contracts:quality.nameLabel', 'Rule Name')} <span className="text-destructive">*</span>
            </Label>
            <Input
              id="name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t('data-contracts:quality.namePlaceholder', 'e.g., Check for null values')}
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="description">{t('common:labels.description')}</Label>
            <Textarea
              id="description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={t('data-contracts:quality.descriptionPlaceholder', 'Describe what this rule checks')}
              rows={2}
            />
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label htmlFor="level">{t('data-contracts:quality.levelLabel', 'Level')}</Label>
              <Select value={level} onValueChange={setLevel}>
                <SelectTrigger id="level">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {QUALITY_LEVELS.map((lvl) => (
                    <SelectItem key={lvl} value={lvl}>
                      {lvl}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-2">
              <Label htmlFor="dimension">{t('data-contracts:quality.dimensionLabel', 'Dimension')}</Label>
              <Select value={dimension} onValueChange={setDimension}>
                <SelectTrigger id="dimension">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {QUALITY_DIMENSIONS.map((dim) => (
                    <SelectItem key={dim} value={dim}>
                      {dim}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label htmlFor="severity">{t('data-contracts:quality.severityLabel', 'Severity')}</Label>
              <Select value={severity} onValueChange={setSeverity}>
                <SelectTrigger id="severity">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {QUALITY_SEVERITIES.map((sev) => (
                    <SelectItem key={sev} value={sev}>
                      {sev}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-2">
              <Label htmlFor="businessImpact">{t('data-contracts:quality.businessImpactLabel', 'Business Impact')}</Label>
              <Select value={businessImpact} onValueChange={setBusinessImpact}>
                <SelectTrigger id="businessImpact">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {BUSINESS_IMPACTS.map((impact) => (
                    <SelectItem key={impact} value={impact}>
                      {impact}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="type">{t('data-contracts:quality.typeLabel', 'Type')}</Label>
            <Select value={type} onValueChange={setType}>
              <SelectTrigger id="type">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {QUALITY_TYPES.map((t) => (
                  <SelectItem key={t} value={t}>
                    {t}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {type === 'sql' && (
            <div className="space-y-2">
              <Label htmlFor="query">{t('data-contracts:quality.sqlQueryLabel', 'SQL Query')}</Label>
              <Textarea
                id="query"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t('data-contracts:quality.sqlQueryPlaceholder', 'SELECT COUNT(*) FROM table WHERE...')}
                rows={4}
                className="font-mono text-sm"
              />
            </div>
          )}

          {isLibrary && (
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label htmlFor="metric">{t('data-contracts:quality.metricLabel', 'Metric (ODCS)')}</Label>
                <Select value={metric} onValueChange={setMetric}>
                  <SelectTrigger id="metric">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={NO_METRIC}>{t('data-contracts:quality.noMetric', 'None (legacy rule name)')}</SelectItem>
                    {ODCS_QUALITY_METRICS.map((m) => (
                      <SelectItem key={m} value={m}>
                        {m}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2">
                <Label>{t('data-contracts:quality.originLabel', 'Origin')}</Label>
                <div>
                  <Badge variant="outline" data-testid="quality-rule-origin">
                    {t(`data-contracts:quality.origins.${initial?.origin || 'contract'}`, initial?.origin || 'contract')}
                  </Badge>
                </div>
              </div>
            </div>
          )}

          {isLibrary && (
            <div className="space-y-2">
              <Label htmlFor="arguments">{t('data-contracts:quality.argumentsLabel', 'Arguments (JSON object)')}</Label>
              <Textarea
                id="arguments"
                value={argumentsText}
                onChange={(e) => setArgumentsText(e.target.value)}
                placeholder={t('data-contracts:quality.argumentsPlaceholder', '{"validValues": ["kg", "lb"]}')}
                rows={3}
                className="font-mono text-sm"
              />
            </div>
          )}

          {hint && (
            <Alert data-testid="quality-rule-legacy-hint">
              <AlertDescription>
                {hint.kind === 'alias'
                  ? t('data-contracts:quality.legacyAliasHint', 'Legacy name "{{name}}": it means the ODCS metric {{metric}}, which the export writes.', { name: hint.name, metric: hint.metric })
                  : hint.kind === 'legacy'
                    ? t('data-contracts:quality.legacyNameHint', 'Legacy name "{{name}}": it has no single ODCS metric. Choose a metric and arguments to make the rule machine-readable.', { name: hint.name })
                    : t('data-contracts:quality.unknownNameHint', 'Unknown rule name "{{name}}": it is neither an ODCS metric nor a known legacy name. Choose a metric.', { name: hint.name })}
              </AlertDescription>
            </Alert>
          )}

          <div className="space-y-2">
            <Label htmlFor="rule">{isLibrary ? t('data-contracts:quality.legacyRuleLabel', 'Legacy rule name') : t('data-contracts:quality.ruleExpressionLabel', 'Rule Expression')}</Label>
            <Textarea
              id="rule"
              value={rule}
              onChange={(e) => setRule(e.target.value)}
              placeholder={t('data-contracts:quality.ruleExpressionPlaceholder', 'e.g., col_name is not null')}
              rows={2}
            />
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={isSubmitting}>
            {t('common:actions.cancel')}
          </Button>
          <Button onClick={handleSubmit} disabled={isSubmitting}>
            {isSubmitting ? t('common:actions.saving') : initial ? t('common:actions.saveChanges') : t('data-contracts:quality.addButton', 'Add Rule')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
