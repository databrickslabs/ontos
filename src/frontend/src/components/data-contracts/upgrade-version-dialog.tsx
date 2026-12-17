import { useState, useEffect } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { ArrowUpCircle, AlertCircle, AlertTriangle } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/hooks/use-toast'
import {
  SUPPORTED_ODCS_VERSIONS,
  LATEST_ODCS_VERSION,
  odcsUpgradeTargets,
} from '@/lib/odcs-versions'
import { odcsUpgradeErrorText, odcsUpgradeWarningTexts } from '@/lib/odcs-upgrade-error'

type UpgradeVersionDialogProps = {
  isOpen: boolean
  onOpenChange: (open: boolean) => void
  contractId: string
  contractName: string
  currentApiVersion: string
  /** Called with the new draft contract's id after a successful upgrade. */
  onSuccess: (newContractId: string) => void
}

type VersionBump = 'major' | 'minor' | 'patch'

export default function UpgradeVersionDialog({
  isOpen,
  onOpenChange,
  contractId,
  contractName,
  currentApiVersion,
  onSuccess,
}: UpgradeVersionDialogProps) {
  const { t } = useTranslation(['data-contracts'])
  const { toast } = useToast()
  const [supported, setSupported] = useState<string[]>([...SUPPORTED_ODCS_VERSIONS])
  const [targetVersion, setTargetVersion] = useState('')
  const [versionBump, setVersionBump] = useState<VersionBump>('minor')
  const [changeSummary, setChangeSummary] = useState('')
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [error, setError] = useState('')
  // An upgrade that succeeded with warnings: the new draft's id and the warnings,
  // shown before the dialog moves on to the draft
  const [created, setCreated] = useState<{ id: string; warnings: string[] } | null>(null)

  // On open, load the authoritative supported-versions list (falling back to the
  // constant) and initialize the form. All state updates happen inside the async
  // callback so they are not applied synchronously within the effect.
  useEffect(() => {
    if (!isOpen) return
    let cancelled = false
    const init = async () => {
      let list: string[] = [...SUPPORTED_ODCS_VERSIONS]
      try {
        const res = await fetch('/api/data-contracts/meta/odcs-versions')
        if (res.ok) {
          const data = await res.json()
          if (Array.isArray(data?.supported)) list = data.supported
        }
      } catch {
        // keep fallback
      }
      if (cancelled) return
      const nextTargets = odcsUpgradeTargets(currentApiVersion, list)
      const preferred = nextTargets.includes(LATEST_ODCS_VERSION)
        ? LATEST_ODCS_VERSION
        : nextTargets[0]
      setSupported(list)
      setTargetVersion(preferred || '')
      setChangeSummary('')
      setVersionBump('minor')
      setError('')
      setCreated(null)
    }
    void init()
    return () => {
      cancelled = true
    }
  }, [isOpen, currentApiVersion])

  const targets = odcsUpgradeTargets(currentApiVersion, supported)

  const handleSubmit = async () => {
    if (!targetVersion) {
      setError(t('data-contracts:upgradeDialog.errors.odcs_upgrade_target_required'))
      return
    }
    setError('')
    setIsSubmitting(true)
    try {
      const res = await fetch(`/api/data-contracts/${contractId}/upgrade`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          targetApiVersion: targetVersion,
          versionBump,
          changeSummary: changeSummary.trim() || undefined,
        }),
      })
      if (res.ok) {
        const data = await res.json()
        toast({
          title: t('data-contracts:upgradeDialog.successTitle'),
          description: t('data-contracts:upgradeDialog.successDescription', {
            version: data.version, apiVersion: targetVersion,
          }),
        })
        const warnings = odcsUpgradeWarningTexts(data, t)
        if (warnings.length > 0) {
          setCreated({ id: data.id, warnings })
          return
        }
        onOpenChange(false)
        onSuccess(data.id)
      } else {
        const errorData = await res.json().catch(() => null)
        setError(odcsUpgradeErrorText(errorData, t))
      }
    } catch (err) {
      console.error('Error upgrading contract:', err)
      setError(t('data-contracts:upgradeDialog.errors.failed'))
    } finally {
      setIsSubmitting(false)
    }
  }

  const noTargets = targets.length === 0

  // Leaving the dialog after an upgrade with warnings opens the new draft
  const openCreated = () => {
    if (!created) return
    const { id } = created
    setCreated(null)
    onOpenChange(false)
    onSuccess(id)
  }
  const handleOpenChange = (open: boolean) => {
    if (!open && created) openCreated()
    else onOpenChange(open)
  }

  return (
    <Dialog open={isOpen} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <ArrowUpCircle className="h-5 w-5" />
            {t('data-contracts:upgradeDialog.title')}
          </DialogTitle>
          <DialogDescription>
            <Trans
              i18nKey="data-contracts:upgradeDialog.description"
              values={{ name: contractName }}
              components={{ name: <span className="font-medium" /> }}
            />
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-5 py-2">
          <div className="flex items-center justify-between rounded-lg bg-muted p-4">
            <div className="text-center">
              <p className="text-xs text-muted-foreground">
                {t('data-contracts:upgradeDialog.current')}
              </p>
              <p className="text-lg font-semibold">
                {currentApiVersion || t('data-contracts:upgradeDialog.unknown')}
              </p>
            </div>
            <div className="text-2xl text-muted-foreground">→</div>
            <div className="text-center">
              <p className="text-xs text-muted-foreground">
                {t('data-contracts:upgradeDialog.target')}
              </p>
              <p className="text-lg font-semibold text-primary">{targetVersion || '—'}</p>
            </div>
          </div>

          {created ? (
            <Alert className="border-amber-500/50 text-amber-900 dark:text-amber-200 [&>svg]:text-amber-600">
              <AlertTriangle className="h-4 w-4" />
              <AlertTitle>{t('data-contracts:upgradeDialog.warningTitle')}</AlertTitle>
              <AlertDescription>
                {created.warnings.map((w, i) => <p key={i}>{w}</p>)}
              </AlertDescription>
            </Alert>
          ) : noTargets ? (
            <Alert>
              <AlertCircle className="h-4 w-4" />
              <AlertTitle>{t('data-contracts:upgradeDialog.upToDateTitle')}</AlertTitle>
              <AlertDescription>{t('data-contracts:upgradeDialog.upToDate')}</AlertDescription>
            </Alert>
          ) : (
            <>
              <div className="space-y-2">
                <Label htmlFor="targetVersion">
                  {t('data-contracts:upgradeDialog.targetLabel')}
                </Label>
                <Select value={targetVersion} onValueChange={setTargetVersion}>
                  <SelectTrigger id="targetVersion">
                    <SelectValue placeholder={t('data-contracts:upgradeDialog.selectVersion')} />
                  </SelectTrigger>
                  <SelectContent>
                    {targets.map((v) => (
                      <SelectItem key={v} value={v}>
                        {v === LATEST_ODCS_VERSION
                          ? t('data-contracts:upgradeDialog.latest', { version: v })
                          : v}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label>{t('data-contracts:upgradeDialog.bumpLabel')}</Label>
                <RadioGroup
                  value={versionBump}
                  onValueChange={(value) => setVersionBump(value as VersionBump)}
                  className="flex gap-4"
                >
                  {(['major', 'minor', 'patch'] as VersionBump[]).map((b) => (
                    <div key={b} className="flex items-center space-x-2">
                      <RadioGroupItem value={b} id={`bump-${b}`} />
                      <Label htmlFor={`bump-${b}`} className="cursor-pointer">
                        {t(`data-contracts:upgradeDialog.bump.${b}`)}
                      </Label>
                    </div>
                  ))}
                </RadioGroup>
              </div>

              <div className="space-y-2">
                <Label htmlFor="upgradeChangeSummary">
                  {t('data-contracts:upgradeDialog.summaryLabel')}
                </Label>
                <Textarea
                  id="upgradeChangeSummary"
                  placeholder={t('data-contracts:upgradeDialog.summaryPlaceholder', {
                    version: targetVersion || '',
                  })}
                  value={changeSummary}
                  onChange={(e) => setChangeSummary(e.target.value)}
                  rows={3}
                  className="resize-none"
                />
              </div>
            </>
          )}

          {error && (
            <Alert variant="destructive">
              <AlertCircle className="h-4 w-4" />
              <AlertTitle>{t('data-contracts:upgradeDialog.errorTitle')}</AlertTitle>
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          )}
        </div>

        <DialogFooter>
          {created ? (
            <Button onClick={openCreated}>{t('data-contracts:upgradeDialog.openDraft')}</Button>
          ) : (<>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={isSubmitting}>
            {t('data-contracts:upgradeDialog.cancel')}
          </Button>
          <Button onClick={handleSubmit} disabled={isSubmitting || noTargets || !targetVersion}>
            {isSubmitting
              ? t('data-contracts:upgradeDialog.submitting')
              : t('data-contracts:upgradeDialog.submit')}
          </Button>
          </>)}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
