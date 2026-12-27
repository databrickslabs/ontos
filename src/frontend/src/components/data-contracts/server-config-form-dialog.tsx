import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { useToast } from '@/hooks/use-toast'
import type { ServerConfig } from '@/types/data-contract'

type ServerConfigFormProps = {
  isOpen: boolean
  onOpenChange: (open: boolean) => void
  onSubmit: (server: ServerConfig) => Promise<void>
  initial?: ServerConfig
}

const SERVER_TYPES = [
  'api', 'athena', 'azure', 'bigquery', 'clickhouse', 'databricks', 'denodo', 'dremio',
  'duckdb', 'glue', 'cloudsql', 'db2', 'informix', 'kafka', 'kinesis', 'local',
  'mysql', 'oracle', 'postgresql', 'postgres', 'presto', 'pubsub',
  'redshift', 's3', 'sftp', 'snowflake', 'sqlserver', 'synapse', 'trino', 'vertica', 'custom'
]

const ENVIRONMENTS = ['production', 'staging', 'development', 'test']

// Fields of one server type that the form neither shows nor clears; switching the
// type drops them, so the server doesn't keep values of its previous type.
const TYPE_SPECIFIC_HIDDEN = ['catalog', 'project', 'account', 'region'] as const

// The "Database/Catalog" field edits the stored server's `catalog` when that is what
// it has (e.g. an imported Databricks server), its `database` otherwise.
const catalogField = (server?: ServerConfig) => !!server?.catalog && !server?.database

// ODCS v3.1.0 server types with a `catalog` and no `database`: after a type switch the
// Database/Catalog field goes to the new type's field
const CATALOG_TYPES = ['athena', 'databricks', 'presto', 'trino']

// The null rule for servers on a contract update: a key left out keeps the stored
// value, a key sent as null clears it (JSON drops an `undefined` key). So a field
// the form clears, and a hidden field of the previous type, is sent as null.
const orNull = (value: string) => value.trim() || null

export default function ServerConfigFormDialog({ isOpen, onOpenChange, onSubmit, initial }: ServerConfigFormProps) {
  const { t } = useTranslation(['data-contracts', 'common'])
  const { toast } = useToast()
  const [isSubmitting, setIsSubmitting] = useState(false)

  const [server, setServer] = useState('')
  const [type, setType] = useState('databricks')
  const [description, setDescription] = useState('')
  const [environment, setEnvironment] = useState('production')
  const [host, setHost] = useState('')
  const [port, setPort] = useState('')
  const [database, setDatabase] = useState('')
  const [schema, setSchema] = useState('')
  const [location, setLocation] = useState('')
  const [properties, setProperties] = useState<Record<string, string>>({})

  useEffect(() => {
    if (isOpen && initial) {
      setServer(initial.server || '')
      setType(initial.type || 'databricks')
      setDescription(initial.description || '')
      setEnvironment(initial.environment || 'production')
      setHost(initial.host || '')
      setPort(initial.port?.toString() || '')
      setDatabase(catalogField(initial) ? initial.catalog || '' : initial.database || '')
      setSchema(initial.schema || '')
      setLocation(initial.location || '')
      setProperties(initial.properties || {})
    } else if (isOpen && !initial) {
      setServer('')
      setType('databricks')
      setDescription('')
      setEnvironment('production')
      setHost('')
      setPort('')
      setDatabase('')
      setSchema('')
      setLocation('')
      setProperties({})
    }
  }, [isOpen, initial])

  const handleSubmit = async () => {
    if (!server.trim()) {
      toast({ title: t('data-contracts:serverConfig.validationError', 'Validation Error'), description: t('data-contracts:serverConfig.nameRequired', 'Server name is required'), variant: 'destructive' })
      return
    }

    setIsSubmitting(true)
    try {
      const kept: ServerConfig = { ...initial }
      if (initial && type !== initial.type) {
        TYPE_SPECIFIC_HIDDEN.forEach((key) => { kept[key] = null })
      }
      const editsCatalog = !initial ? false
        : type === initial.type ? catalogField(initial) : CATALOG_TYPES.includes(type)
      const serverConfig: ServerConfig = {
        // An edited server keeps what the form doesn't show (catalog, project, account,
        // region, roles, customProperties ...), so the export still carries it (#1267)
        ...kept,
        // Keep the ODCS id of an edited server, so the export still carries it
        id: initial?.id || undefined,
        server: server.trim(),
        type: type || undefined,
        description: orNull(description),
        environment: environment || undefined,
        host: orNull(host),
        port: port ? parseInt(port, 10) : null,
        database: editsCatalog ? null : orNull(database),
        ...(editsCatalog ? { catalog: orNull(database) } : {}),
        schema: orNull(schema),
        location: orNull(location),
        properties: Object.keys(properties).length > 0 ? properties : undefined,
      }

      await onSubmit(serverConfig)
      onOpenChange(false)
    } catch (error: any) {
      toast({
        title: t('common:toast.error'),
        description: error?.message || t('data-contracts:serverConfig.saveError', 'Failed to save server configuration'),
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
          <DialogTitle>{initial ? t('data-contracts:serverConfig.editTitle', 'Edit Server Configuration') : t('data-contracts:serverConfig.addTitle', 'Add Server Configuration')}</DialogTitle>
          <DialogDescription>
            {t('data-contracts:serverConfig.description', 'Define server/connection details for this data contract.')}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-4">
          <div className="space-y-2">
            <Label htmlFor="server">
              {t('data-contracts:serverConfig.nameLabel', 'Server Name')} <span className="text-destructive">*</span>
            </Label>
            <Input
              id="server"
              value={server}
              onChange={(e) => setServer(e.target.value)}
              placeholder={t('data-contracts:serverConfig.namePlaceholder', 'e.g., prod-databricks')}
            />
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label htmlFor="type">{t('common:labels.type')}</Label>
              <Select value={type} onValueChange={setType}>
                <SelectTrigger id="type">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {SERVER_TYPES.map((t) => (
                    <SelectItem key={t} value={t}>
                      {t}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-2">
              <Label htmlFor="environment">{t('data-contracts:serverConfig.environmentLabel', 'Environment')}</Label>
              <Select value={environment} onValueChange={setEnvironment}>
                <SelectTrigger id="environment">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {ENVIRONMENTS.map((env) => (
                    <SelectItem key={env} value={env}>
                      {env}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="description">{t('common:labels.description')}</Label>
            <Textarea
              id="description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={t('data-contracts:serverConfig.descriptionPlaceholder', 'Describe this server configuration')}
              rows={2}
            />
          </div>

          <div className="grid grid-cols-3 gap-4">
            <div className="space-y-2 col-span-2">
              <Label htmlFor="host">{t('data-contracts:serverConfig.hostLabel', 'Host')}</Label>
              <Input
                id="host"
                value={host}
                onChange={(e) => setHost(e.target.value)}
                placeholder={t('data-contracts:serverConfig.hostPlaceholder', 'e.g., hostname.cloud.databricks.com')}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="port">{t('data-contracts:serverConfig.portLabel', 'Port')}</Label>
              <Input
                id="port"
                type="number"
                value={port}
                onChange={(e) => setPort(e.target.value)}
                placeholder={t('data-contracts:serverConfig.portPlaceholder', 'e.g., 443')}
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label htmlFor="database">{t('data-contracts:serverConfig.databaseLabel', 'Database/Catalog')}</Label>
              <Input
                id="database"
                value={database}
                onChange={(e) => setDatabase(e.target.value)}
                placeholder={t('data-contracts:serverConfig.databasePlaceholder', 'e.g., main')}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="schema">{t('common:labels.schema')}</Label>
              <Input
                id="schema"
                value={schema}
                onChange={(e) => setSchema(e.target.value)}
                placeholder={t('data-contracts:serverConfig.schemaPlaceholder', 'e.g., default')}
              />
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="location">{t('data-contracts:serverConfig.locationLabel', 'Location / URI')}</Label>
            <Input
              id="location"
              value={location}
              onChange={(e) => setLocation(e.target.value)}
              placeholder={t('data-contracts:serverConfig.locationPlaceholder', 'e.g., s3://bucket/path, abfss://container@storage/path')}
            />
          </div>

          <div className="space-y-2">
            <Label>{t('data-contracts:serverConfig.customProperties', 'Custom Properties')}</Label>
            <div className="space-y-2">
              {Object.entries(properties).map(([key, value]) => (
                <div key={key} className="flex gap-2">
                  <Input
                    value={key}
                    disabled
                    className="flex-1"
                    placeholder={t('data-contracts:serverConfig.keyPlaceholder', 'Key')}
                  />
                  <Input
                    value={value}
                    onChange={(e) => {
                      const newProps = { ...properties }
                      newProps[key] = e.target.value
                      setProperties(newProps)
                    }}
                    className="flex-1"
                    placeholder={t('data-contracts:serverConfig.valuePlaceholder', 'Value')}
                  />
                  <Button
                    variant="outline"
                    size="icon"
                    onClick={() => {
                      const newProps = { ...properties }
                      delete newProps[key]
                      setProperties(newProps)
                    }}
                  >
                    ×
                  </Button>
                </div>
              ))}
              <div className="flex gap-2">
                <Input
                  id="new-prop-key"
                  placeholder={t('data-contracts:serverConfig.newPropertyPlaceholder', 'New property key')}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      const input = e.currentTarget
                      const key = input.value.trim()
                      if (key && !properties[key]) {
                        setProperties({ ...properties, [key]: '' })
                        input.value = ''
                      }
                    }
                  }}
                />
                <Button
                  variant="outline"
                  onClick={() => {
                    const input = document.getElementById('new-prop-key') as HTMLInputElement
                    const key = input?.value.trim()
                    if (key && !properties[key]) {
                      setProperties({ ...properties, [key]: '' })
                      input.value = ''
                    }
                  }}
                >
                  {t('data-contracts:serverConfig.addProperty', 'Add Property')}
                </Button>
              </div>
            </div>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={isSubmitting}>
            {t('common:actions.cancel')}
          </Button>
          <Button onClick={handleSubmit} disabled={isSubmitting}>
            {isSubmitting ? t('common:actions.saving') : initial ? t('common:actions.saveChanges') : t('data-contracts:serverConfig.addButton', 'Add Server')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
