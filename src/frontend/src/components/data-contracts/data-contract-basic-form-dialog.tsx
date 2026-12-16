import { useEffect, useState, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import DomainMultiSelector, { resolveEffectivePrimary } from '@/components/ui/domain-multi-selector'
import { useToast } from '@/hooks/use-toast'
import type { DataContractCreate } from '@/types/data-contract'
import type { TeamSummary } from '@/types/team'
import TagSelector, { TagSelection, toTagSelections } from '@/components/ui/tag-selector'
import { tagsForCreate, tagsForUpdate } from '@/lib/tag-payload'
import type { AssignedTag } from '@/components/ui/tag-chip'
import { useProjectContext } from '@/stores/project-store'
import { useLifecycleStageGroups } from '@/hooks/use-lifecycle-stage-groups'
import LifecycleGroupPicker, {
  initialStage,
  selectedGroup,
} from '@/components/lifecycle/lifecycle-group-picker'
import { orderedStages, stageLabel } from '@/lib/lifecycle-stages'

type BasicFormProps = {
  isOpen: boolean
  onOpenChange: (open: boolean) => void
  onSubmit: (payload: DataContractCreate) => Promise<void>
  initial?: {
    name?: string
    version?: string
    status?: string
    lifecycle_stage_group_id?: string | null
    owner_team_id?: string
    project_id?: string
    domain?: string
    domainIds?: string[]
    primaryDomainId?: string | null
    tenant?: string
    descriptionUsage?: string
    descriptionPurpose?: string
    descriptionLimitations?: string
    tags?: (string | AssignedTag)[]
  }
}

// A new contract starts in a stage of its lifecycle stage group (the API's
// stages); an existing contract's status changes only through Change Status.
// Certification is a separate field.

export default function DataContractBasicFormDialog({ isOpen, onOpenChange, onSubmit, initial }: BasicFormProps) {
  const { t } = useTranslation(['data-contracts', 'common'])
  const { toast } = useToast()
  const { currentProject, availableProjects, fetchUserProjects, isLoading: projectsLoading } = useProjectContext()
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [showDiscardConfirm, setShowDiscardConfirm] = useState(false)
  const isEdit = Boolean(initial)

  // Form state
  const [name, setName] = useState('')
  const [version, setVersion] = useState('0.0.1')
  const [status, setStatus] = useState('draft')
  const [ownerTeamId, setOwnerTeamId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [domainIds, setDomainIds] = useState<string[]>([])
  const [primaryDomainId, setPrimaryDomainId] = useState<string | null>(null)
  const [tenant, setTenant] = useState('')
  const [descriptionUsage, setDescriptionUsage] = useState('')
  const [descriptionPurpose, setDescriptionPurpose] = useState('')
  const [descriptionLimitations, setDescriptionLimitations] = useState('')
  const [tags, setTags] = useState<TagSelection[]>([])

  // Teams state
  const [teams, setTeams] = useState<TeamSummary[]>([])
  const [teamsLoading, setTeamsLoading] = useState(false)

  // Track initial form values to detect changes
  const [initialFormValues, setInitialFormValues] = useState<any>(null)

  // The lifecycle stage group of a new contract (the edited contract's own)
  const { groups } = useLifecycleStageGroups('data_contract')
  const [groupId, setGroupId] = useState<string | null>(null)
  const group = selectedGroup(groups, isEdit ? initial?.lifecycle_stage_group_id : groupId)
  const initialKey = initialStage(group)?.key
  // Create: the group's stages; edit: the contract's status as it is
  const groupStages = group ? orderedStages(group) : []
  const statusStages = isEdit || !groupStages.length
    ? [groupStages.find((st) => st.key === status)
      ?? { key: status, label: t(`data-contracts:status.${status}`, status) }]
    : groupStages
  useEffect(() => {
    if (isOpen && !isEdit && initialKey) setStatus(initialKey)
  }, [isOpen, isEdit, initialKey, groupId])

  // Fetch teams and projects when dialog opens
  useEffect(() => {
    if (isOpen) {
      setTeamsLoading(true)
      fetch('/api/teams/summary')
        .then(res => res.json())
        .then(data => setTeams(Array.isArray(data) ? data : []))
        .catch(err => {
          console.error('Failed to fetch teams:', err)
          setTeams([])
        })
        .finally(() => setTeamsLoading(false))
      
      // Fetch user projects
      fetchUserProjects()
    }
  }, [isOpen, fetchUserProjects])

  // Initialize form state when dialog opens or initial data changes
  // Only reset state when dialog opens, not when currentProject changes mid-edit
  useEffect(() => {
    if (!isOpen) return; // Don't reset if dialog is closed
    
    const initValues = initial ? {
      name: initial.name || '',
      version: initial.version || '0.0.1',
      status: initial.status || 'draft',
      ownerTeamId: initial.owner_team_id || '',
      projectId: initial.project_id || '',
      domainIds: initial.domainIds || (initial.domain ? [initial.domain] : []),
      primaryDomainId: initial.primaryDomainId ?? initial.domain ?? null,
      tenant: initial.tenant || '',
      descriptionUsage: initial.descriptionUsage || '',
      descriptionPurpose: initial.descriptionPurpose || '',
      descriptionLimitations: initial.descriptionLimitations || '',
      tags: toTagSelections(initial.tags || []),
    } : {
      name: '',
      version: '0.0.1',
      status: 'draft',
      ownerTeamId: '',
      projectId: currentProject?.id || '',
      domainIds: [],
      primaryDomainId: null,
      tenant: '',
      descriptionUsage: '',
      descriptionPurpose: '',
      descriptionLimitations: '',
      tags: [],
    }
    
    setName(initValues.name)
    setVersion(initValues.version)
    setStatus(initValues.status)
    if (!initial) setGroupId(null)
    setOwnerTeamId(initValues.ownerTeamId)
    setProjectId(initValues.projectId)
    setDomainIds(initValues.domainIds)
    setPrimaryDomainId(initValues.primaryDomainId)
    setTenant(initValues.tenant)
    setDescriptionUsage(initValues.descriptionUsage)
    setDescriptionPurpose(initValues.descriptionPurpose)
    setDescriptionLimitations(initValues.descriptionLimitations)
    setTags(initValues.tags)
    setInitialFormValues(initValues)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen])

  // Check if form has been modified
  const isFormDirty = useMemo(() => {
    if (!initialFormValues) return false
    
    return (
      name !== initialFormValues.name ||
      version !== initialFormValues.version ||
      status !== initialFormValues.status ||
      ownerTeamId !== initialFormValues.ownerTeamId ||
      projectId !== initialFormValues.projectId ||
      domainIds.join(',') !== (initialFormValues.domainIds || []).join(',') ||
      (primaryDomainId || '') !== (initialFormValues.primaryDomainId || '') ||
      tenant !== initialFormValues.tenant ||
      descriptionUsage !== initialFormValues.descriptionUsage ||
      descriptionPurpose !== initialFormValues.descriptionPurpose ||
      descriptionLimitations !== initialFormValues.descriptionLimitations ||
      // The same comparison decides whether Save sends the tags
      tagsForUpdate(tags, initialFormValues.tags) !== undefined
    )
  }, [initialFormValues, name, version, status, ownerTeamId, projectId, domainIds, primaryDomainId, tenant, descriptionUsage, descriptionPurpose, descriptionLimitations, tags])

  const handleCloseAttempt = () => {
    if (isFormDirty && !isSubmitting) {
      setShowDiscardConfirm(true)
    } else {
      onOpenChange(false)
    }
  }

  const handleConfirmDiscard = () => {
    setShowDiscardConfirm(false)
    onOpenChange(false)
  }

  const handleSubmit = async () => {
    // Validate required fields
    if (!name || !name.trim()) {
      toast({ title: t('data-contracts:form.validationErrorTitle', 'Validation Error'), description: t('data-contracts:form.nameRequired', 'Contract name is required'), variant: 'destructive' })
      return
    }

    console.log('[DEBUG FORM] State values before submit:')
    console.log('  - projectId:', projectId)
    console.log('  - domainIds:', domainIds)
    console.log('  - ownerTeamId:', ownerTeamId)
    
    const domainsChanged = !initialFormValues
      || [...domainIds].sort().join(',') !== [...(initialFormValues.domainIds || [])].sort().join(',')
      || (primaryDomainId || '') !== (initialFormValues.primaryDomainId || '')
    setIsSubmitting(true)
    try {
      const payload: DataContractCreate = {
        name: name.trim(),
        version: version.trim() || '0.0.1',
        status: status || 'draft',
        ...(!isEdit && groupId ? { lifecycle_stage_group_id: groupId } : {}),
        owner_team_id: ownerTeamId && ownerTeamId !== '__none__' ? ownerTeamId : undefined,
        project_id: projectId && projectId !== '__none__' ? projectId : undefined,
        kind: 'DataContract',
        // A new contract only: editing keeps the stored ODCS version (v3.0.x stays v3.0.x)
        ...(isEdit ? {} : { apiVersion: 'v3.1.0' }),
        // On edit, the domain assignment is sent only when it was changed, so a
        // dialog opened with a partial assignment can't overwrite the stored one.
        ...(!isEdit || domainsChanged
          ? { domainIds, primaryDomainId: resolveEffectivePrimary(domainIds, primaryDomainId) }
          : {}),
        tenant: tenant.trim() || undefined,
        // On edit, only a changed selection is sent ([] removes every tag, #1435).
        tags: isEdit ? tagsForUpdate(tags, initialFormValues?.tags) : tagsForCreate(tags),
        description: {
          usage: descriptionUsage.trim() || undefined,
          purpose: descriptionPurpose.trim() || undefined,
          limitations: descriptionLimitations.trim() || undefined,
        },
      }

      console.log('[DEBUG FORM] Final payload:', JSON.stringify(payload, null, 2))
      
      await onSubmit(payload)
      onOpenChange(false)
    } catch (error: any) {
      toast({
        title: t('data-contracts:messages.error', 'Error'),
        description: error?.message || t('data-contracts:form.saveError', 'Failed to save contract'),
        variant: 'destructive',
      })
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <>
      <Dialog open={isOpen} onOpenChange={handleCloseAttempt}>
        <DialogContent 
          className="max-w-2xl max-h-[90vh] overflow-y-auto"
          onEscapeKeyDown={(e) => {
            // Prevent closing on Escape key
            e.preventDefault()
            handleCloseAttempt()
          }}
        >
        <DialogHeader>
          <DialogTitle>{initial ? t('data-contracts:basicForm.editTitle', 'Edit Contract Metadata') : t('data-contracts:basicForm.createTitle', 'Create New Data Contract')}</DialogTitle>
          <DialogDescription>
            {initial
              ? t('data-contracts:basicForm.editDescription', 'Update the core metadata for this data contract.')
              : t('data-contracts:basicForm.createDescription', 'Enter basic information to create a new data contract. You can add schemas, quality rules, and other details after creation.')}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-4">
          {/* Name */}
          <div className="space-y-2">
            <Label htmlFor="name">
              {t('data-contracts:form.name', 'Name')} <span className="text-destructive">*</span>
            </Label>
            <Input
              id="name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t('data-contracts:basicForm.namePlaceholder', 'e.g., Customer Data Contract')}
            />
          </div>

          {!isEdit && (
            <LifecycleGroupPicker
              groups={groups}
              value={groupId}
              onChange={setGroupId}
              id="contract-lifecycle-group"
            />
          )}

          {/* Version & Status */}
          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label htmlFor="version">{t('data-contracts:form.version', 'Version')}</Label>
              <Input
                id="version"
                value={version}
                onChange={(e) => setVersion(e.target.value)}
                placeholder="0.0.1"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="status">{t('data-contracts:form.status', 'Status')}</Label>
              <Select value={status} onValueChange={setStatus} disabled={isEdit}>
                <SelectTrigger id="status">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {statusStages.map((stage) => (
                    <SelectItem key={stage.key} value={stage.key}>
                      {stageLabel(stage, t)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {isEdit && (
                <p className="text-xs text-muted-foreground">
                  {t('data-contracts:form.statusChangeHint')}
                </p>
              )}
            </div>
          </div>

      {/* Owner Team */}
      <div className="space-y-2">
        <Label htmlFor="ownerTeamId">{t('data-contracts:form.ownerTeam', 'Owner Team')}</Label>
        <Select 
          value={ownerTeamId || '__none__'} 
          onValueChange={(value) => {
            console.log('[DEBUG] Owner Team onValueChange fired:', value);
            setOwnerTeamId(value === '__none__' ? '' : value);
          }} 
          disabled={teamsLoading}
        >
          <SelectTrigger id="ownerTeamId">
            <SelectValue placeholder={t('data-contracts:basicForm.selectOwnerTeamOptional', 'Select an owner team (optional)')} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="__none__">{t('common:states.none', 'None')}</SelectItem>
            {teams.map((team) => (
              <SelectItem key={team.id} value={team.id}>
                {team.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {/* Project */}
      <div className="space-y-2">
        <Label htmlFor="projectId">{t('data-contracts:form.project', 'Project')}</Label>
        <Select 
          value={projectId || '__none__'} 
          onValueChange={(value) => {
            console.log('[DEBUG] Project onValueChange fired:', value);
            setProjectId(value === '__none__' ? '' : value);
          }} 
          disabled={projectsLoading}
        >
          <SelectTrigger id="projectId">
            <SelectValue placeholder={t('data-contracts:basicForm.selectProjectOptional', 'Select a project (optional)')} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="__none__">{t('common:states.none', 'None')}</SelectItem>
            {availableProjects.map((project) => (
              <SelectItem key={project.id} value={project.id}>
                {t('data-contracts:basicForm.projectOption', '{{name}} ({{count}} teams)', { name: project.name, count: project.team_count })}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p className="text-xs text-muted-foreground">
          {t('data-contracts:basicForm.projectHint', 'You can only select projects you are a member of')}
        </p>
      </div>

      {/* Domains */}
      <div className="space-y-2">
        <Label htmlFor="domain">{t('data-contracts:form.domains', 'Domains')}</Label>
        <DomainMultiSelector
          value={domainIds}
          primaryDomainId={primaryDomainId}
          onChange={(nextIds, nextPrimary) => {
            setDomainIds(nextIds)
            setPrimaryDomainId(nextPrimary)
          }}
          placeholder={t('data-contracts:form.selectDomainsOptional', 'Select domains (optional)')}
        />
      </div>

          {/* Tenant */}
          <div className="space-y-2">
            <Label htmlFor="tenant">{t('data-contracts:form.tenant', 'Tenant')}</Label>
            <Input
              id="tenant"
              value={tenant}
              onChange={(e) => setTenant(e.target.value)}
              placeholder={t('data-contracts:basicForm.tenantPlaceholder', 'e.g., retail-demo')}
            />
          </div>

          {/* Description sections */}
          <div className="space-y-4 pt-2">
            <Label className="text-base font-semibold">{t('data-contracts:form.description', 'Description')}</Label>

            <div className="space-y-2">
              <Label htmlFor="descriptionPurpose">{t('data-contracts:basicForm.purpose', 'Purpose')}</Label>
              <Textarea
                id="descriptionPurpose"
                value={descriptionPurpose}
                onChange={(e) => setDescriptionPurpose(e.target.value)}
                placeholder={t('data-contracts:basicForm.purposePlaceholder', 'What is the purpose of this data contract?')}
                rows={2}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="descriptionUsage">{t('data-contracts:basicForm.usage', 'Usage')}</Label>
              <Textarea
                id="descriptionUsage"
                value={descriptionUsage}
                onChange={(e) => setDescriptionUsage(e.target.value)}
                placeholder={t('data-contracts:basicForm.usagePlaceholder', 'How should this data be used?')}
                rows={2}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="descriptionLimitations">{t('data-contracts:basicForm.limitations', 'Limitations')}</Label>
              <Textarea
                id="descriptionLimitations"
                value={descriptionLimitations}
                onChange={(e) => setDescriptionLimitations(e.target.value)}
                placeholder={t('data-contracts:basicForm.limitationsPlaceholder', 'What are the limitations or restrictions?')}
                rows={2}
              />
            </div>
          </div>

          {/* Tags Section */}
          <div className="space-y-2 border-t pt-4">
            <Label>{t('data-contracts:form.tags', 'Tags')}</Label>
            <TagSelector
              value={tags}
              onChange={setTags}
              placeholder={t('data-contracts:basicForm.tagsPlaceholder', 'Search and select tags for this data contract...')}
              allowCreate={true}
            />
            <p className="text-xs text-muted-foreground">
              {t('data-contracts:basicForm.tagsHint', 'Add tags to categorize and organize this data contract')}
            </p>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={handleCloseAttempt} disabled={isSubmitting}>
            {t('common:actions.cancel', 'Cancel')}
          </Button>
          <Button onClick={handleSubmit} disabled={isSubmitting}>
            {isSubmitting ? t('data-contracts:form.saving', 'Saving...') : initial ? t('common:actions.saveChanges', 'Save Changes') : t('data-contracts:form.createContract', 'Create Contract')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <AlertDialog open={showDiscardConfirm} onOpenChange={setShowDiscardConfirm}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('common:confirmations.discardChanges', 'Discard unsaved changes?')}</AlertDialogTitle>
          <AlertDialogDescription>
            {t('data-contracts:basicForm.discardDescription', 'You have unsaved changes that will be lost if you close this dialog. Are you sure you want to discard them?')}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t('data-contracts:basicForm.continueEditing', 'Continue Editing')}</AlertDialogCancel>
          <AlertDialogAction onClick={handleConfirmDiscard}>{t('data-contracts:basicForm.discardChanges', 'Discard Changes')}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    </>
  )
}
