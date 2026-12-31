import { useState, forwardRef, useImperativeHandle } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Checkbox } from '@/components/ui/checkbox'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import { Plus, Trash2, Edit, Info } from 'lucide-react'
import { useToast } from '@/hooks/use-toast'
import { useTranslation } from 'react-i18next'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import type { ColumnProperty, QualityRule, SchemaRelationship } from '@/types/data-contract'
import BusinessConceptsDisplay from '@/components/business-concepts/business-concepts-display'
import QualityRuleFormDialog from './quality-rule-form-dialog'
import {
  hasDateConstraints, logicalTypesForVersion, takesTimezoneFlag, takesTimezoneName,
  timezoneForType,
} from './odcs-logical-types'
import { normalizePropertyForCompare } from './property-compare'

const SEMANTIC_TYPES = ['column', 'measure', 'dimension']
const VECTOR_ELEMENT_TYPES = [
  'float32', 'float64', 'float16', 'bfloat16', 'int8', 'uint8', 'binary']
const VECTOR_DISTANCE_METRICS = ['cosine', 'dotProduct', 'euclidean', 'hamming', 'manhattan']
const MAP_ITEM_TYPES = ['string', 'number', 'integer', 'boolean', 'date', 'object']
const CLASSIFICATION_LEVELS = ['public', 'internal', 'confidential', 'restricted', 'pii', '1', '2', '3', '4', '5']

// Helper function to detect which tabs have values for a column property
const getTabsWithValues = (prop: ColumnProperty) => ({
  constraints: !!(prop.required || prop.unique || prop.primaryKey || prop.partitioned ||
                  prop.minLength || prop.maxLength || prop.pattern ||
                  prop.minimum || prop.maximum || prop.multipleOf || prop.precision ||
                  prop.format || prop.timezone || prop.customFormat ||
                  prop.itemType || prop.minItems || prop.maxItems),
  quality: !!((prop as any).quality?.length),
  governance: !!(prop.classification || prop.examples || (prop as any).tags?.length),
  business: !!(prop.businessName || prop.encryptedName || prop.criticalDataElement),
  transform: !!(prop.transformLogic || prop.transformSourceObjects || prop.transformDescription),
  semantics: !!(prop.authoritativeDefinitions?.length || (prop as any).semanticConcepts?.length),
  relationships: !!(prop.relationships?.length)
})

// Compact 6-square indicator showing which tabs have values configured
const TabIndicator = ({ prop }: { prop: ColumnProperty }) => {
  const { t } = useTranslation(['data-contracts', 'common'])
  const tabs = getTabsWithValues(prop)
  const indicators = [
    { key: 'constraints', label: t('data-contracts:property.tabs.constraints', 'Constraints'), active: tabs.constraints },
    { key: 'quality', label: t('data-contracts:property.tabs.quality', 'Quality'), active: tabs.quality },
    { key: 'governance', label: t('data-contracts:property.tabs.governance', 'Governance'), active: tabs.governance },
    { key: 'business', label: t('data-contracts:property.tabs.business', 'Business'), active: tabs.business },
    { key: 'transform', label: t('data-contracts:property.tabs.transform', 'Transform'), active: tabs.transform },
    { key: 'semantics', label: t('data-contracts:property.tabs.semantics', 'Semantics'), active: tabs.semantics },
    { key: 'relationships', label: t('data-contracts:property.tabs.relationships', 'Relationships'), active: tabs.relationships },
  ]
  
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="inline-flex gap-[2px] mr-1.5">
            {indicators.map(i => (
              <span
                key={i.key}
                className={`w-[4px] h-[4px] ${
                  i.active ? 'bg-primary' : 'bg-muted-foreground/25'
                }`}
              />
            ))}
          </span>
        </TooltipTrigger>
        <TooltipContent>
          <div className="text-xs">
            {indicators.map(i => (
              <div key={i.key} className="flex items-center gap-1.5">
                <span className={`w-[4px] h-2 ${i.active ? 'bg-primary' : 'bg-muted'}`} />
                <span className={i.active ? '' : 'text-muted-foreground'}>{i.label}</span>
              </div>
            ))}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )
}


interface SchemaPropertyEditorProps {
  properties: ColumnProperty[]
  onChange: (properties: ColumnProperty[]) => void
  readOnly?: boolean
  /** The contract's ODCS apiVersion: below v3.1.0, no timestamp / time logical type */
  apiVersion?: string
}

export interface SchemaPropertyEditorHandle {
  /**
   * The columns to save, with the column being edited merged in; null (after a
   * validation toast) when that column can't be saved as it is.
   */
  getPropertiesForSubmit: () => ColumnProperty[] | null
  isColumnEditDirty: () => boolean
}

// The vector options the form edits; a save keeps any other stored option
const VECTOR_FORM_OPTIONS = [
  'dimensions', 'elementType', 'distanceMetric', 'embeddingModel', 'normalized']

/** A vector's dimensions from the form: a whole number above 0, else undefined (never NaN). */
function vectorDimensionsValue(raw: string): number | undefined {
  const text = raw.trim()
  if (!/^\d+$/.test(text)) return undefined
  const value = Number(text)
  return value > 0 ? value : undefined
}

function SchemaPropertyEditorInner(
  { properties, onChange, readOnly = false, apiVersion }: SchemaPropertyEditorProps,
  ref: React.Ref<SchemaPropertyEditorHandle>
) {
  const { toast } = useToast()
  const { t } = useTranslation(['data-contracts', 'common'])
  const [editingIndex, setEditingIndex] = useState<number | null>(null)

  // Core fields
  const [name, setName] = useState('')
  const [logicalType, setLogicalType] = useState('string')
  const [description, setDescription] = useState('')

  // Physical fields
  const [physicalType, setPhysicalType] = useState('')
  const [physicalName, setPhysicalName] = useState('')

  // Constraints
  const [required, setRequired] = useState(false)
  const [unique, setUnique] = useState(false)
  const [primaryKey, setPrimaryKey] = useState(false)
  const [primaryKeyPosition, setPrimaryKeyPosition] = useState('')

  // Partitioning
  const [partitioned, setPartitioned] = useState(false)
  const [partitionKeyPosition, setPartitionKeyPosition] = useState('')

  // Type-specific constraints
  const [minLength, setMinLength] = useState('')
  const [maxLength, setMaxLength] = useState('')
  const [pattern, setPattern] = useState('')
  const [minimum, setMinimum] = useState('')
  const [maximum, setMaximum] = useState('')
  const [multipleOf, setMultipleOf] = useState('')
  const [precision, setPrecision] = useState('')
  const [dateFormat, setDateFormat] = useState('')
  // a zone name on a date, a boolean on timestamp and time (ODCS v3.1)
  const [timezone, setTimezone] = useState<string | boolean | undefined>(undefined)
  const [customFormat, setCustomFormat] = useState('')
  const [itemType, setItemType] = useState('')
  const [minItems, setMinItems] = useState('')
  const [maxItems, setMaxItems] = useState('')

  // Governance
  const [classification, setClassification] = useState('')
  const [examples, setExamples] = useState('')

  // Business
  const [businessName, setBusinessName] = useState('')
  const [encryptedName, setEncryptedName] = useState('')
  const [criticalDataElement, setCriticalDataElement] = useState(false)

  // Transformation
  const [transformLogic, setTransformLogic] = useState('')
  const [transformSourceObjects, setTransformSourceObjects] = useState('')
  const [transformDescription, setTransformDescription] = useState('')

  // ODCS v3.2.0 semanticType + vector/map logicalTypeOptions
  const [semanticType, setSemanticType] = useState('column')
  const [vectorDimensions, setVectorDimensions] = useState('')
  const [vectorElementType, setVectorElementType] = useState('float32')
  const [vectorDistanceMetric, setVectorDistanceMetric] = useState('')
  const [vectorEmbeddingModel, setVectorEmbeddingModel] = useState('')
  const [vectorNormalized, setVectorNormalized] = useState(false)
  const [mapKeyType, setMapKeyType] = useState('string')
  const [mapValueType, setMapValueType] = useState('string')
  // The loaded column's logicalTypeOptions: a save keeps the options the form
  // doesn't show (a vector's embeddingModelVersion, a map's nested definitions)
  const [storedTypeOptions, setStoredTypeOptions] = useState<
    { logicalType: string; options: Record<string, any> } | null>(null)

  // Semantics (business properties)
  const SEMANTIC_ASSIGNMENT_TYPE = 'http://databricks.com/ontology/uc/semanticAssignment'
  const [authoritativeDefinitions, setAuthoritativeDefinitions] = useState<{ url: string; type: string }[]>([])
  const [semanticConcepts, setSemanticConcepts] = useState<{ iri: string; label?: string }[]>([])
  
  // Quality checks, tags, and custom properties
  const [qualityChecks, setQualityChecks] = useState<any[]>([])
  const [tags, setTags] = useState('')
  const [customProps, setCustomProps] = useState<Record<string, any>>({})

  // Property-level relationships (ODCS v3.1.0)
  const [propRelationships, setPropRelationships] = useState<SchemaRelationship[]>([])
  const [newRelTo, setNewRelTo] = useState('')
  const [newRelType, setNewRelType] = useState('foreignKey')

  // Quality rule dialog state
  const [isQualityRuleDialogOpen, setIsQualityRuleDialogOpen] = useState(false)
  const [editingQualityCheckIndex, setEditingQualityCheckIndex] = useState<number | null>(null)

  const resetForm = () => {
    setName('')
    setLogicalType('string')
    setDescription('')
    setPhysicalType('')
    setPhysicalName('')
    setRequired(false)
    setUnique(false)
    setPrimaryKey(false)
    setPrimaryKeyPosition('')
    setPartitioned(false)
    setPartitionKeyPosition('')
    setMinLength('')
    setMaxLength('')
    setPattern('')
    setMinimum('')
    setMaximum('')
    setMultipleOf('')
    setPrecision('')
    setDateFormat('')
    setTimezone(undefined)
    setCustomFormat('')
    setItemType('')
    setMinItems('')
    setMaxItems('')
    setClassification('')
    setExamples('')
    setBusinessName('')
    setEncryptedName('')
    setCriticalDataElement(false)
    setTransformLogic('')
    setTransformSourceObjects('')
    setTransformDescription('')
    setSemanticType('column')
    setVectorDimensions('')
    setVectorElementType('float32')
    setVectorDistanceMetric('')
    setVectorEmbeddingModel('')
    setVectorNormalized(false)
    setMapKeyType('string')
    setMapValueType('string')
    setStoredTypeOptions(null)
    setAuthoritativeDefinitions([])
    setSemanticConcepts([])
    setQualityChecks([])
    setTags('')
    setCustomProps({})
    setPropRelationships([])
    setNewRelTo('')
    setNewRelType('foreignKey')
    setEditingIndex(null)
  }

  const loadProperty = (prop: ColumnProperty) => {
    setName(prop.name)
    setLogicalType(prop.logicalType)
    setDescription(prop.description || '')
    setPhysicalType(prop.physicalType || '')
    setPhysicalName(prop.physicalName || '')
    setRequired(prop.required || false)
    setUnique(prop.unique || false)
    setPrimaryKey(prop.primaryKey || false)
    setPrimaryKeyPosition(prop.primaryKeyPosition !== undefined && prop.primaryKeyPosition !== -1 ? String(prop.primaryKeyPosition) : '')
    setPartitioned(prop.partitioned || false)
    setPartitionKeyPosition(prop.partitionKeyPosition !== undefined && prop.partitionKeyPosition !== -1 ? String(prop.partitionKeyPosition) : '')
    setMinLength(prop.minLength !== undefined ? String(prop.minLength) : '')
    setMaxLength(prop.maxLength !== undefined ? String(prop.maxLength) : '')
    setPattern(prop.pattern || '')
    setMinimum(prop.minimum !== undefined ? String(prop.minimum) : '')
    setMaximum(prop.maximum !== undefined ? String(prop.maximum) : '')
    setMultipleOf(prop.multipleOf !== undefined ? String(prop.multipleOf) : '')
    setPrecision(prop.precision !== undefined ? String(prop.precision) : '')
    setDateFormat(prop.format || '')
    setTimezone(prop.timezone)
    setCustomFormat(prop.customFormat || '')
    setItemType(prop.itemType || '')
    setMinItems(prop.minItems !== undefined ? String(prop.minItems) : '')
    setMaxItems(prop.maxItems !== undefined ? String(prop.maxItems) : '')
    setClassification(prop.classification || '')
    setExamples(prop.examples || '')
    setBusinessName(prop.businessName || '')
    setEncryptedName(prop.encryptedName || '')
    setCriticalDataElement(prop.criticalDataElement || false)
    setTransformLogic(prop.transformLogic || '')
    setTransformSourceObjects(prop.transformSourceObjects || '')
    setTransformDescription(prop.transformDescription || '')
    // ODCS v3.2.0 semanticType + vector/map options
    setSemanticType((prop as any).semanticType || 'column')
    const lto = (prop.logicalTypeOptions || {}) as Record<string, any>
    setVectorDimensions(lto.dimensions != null ? String(lto.dimensions) : '')
    setVectorElementType(lto.elementType || 'float32')
    setVectorDistanceMetric(lto.distanceMetric || '')
    setVectorEmbeddingModel(lto.embeddingModel || '')
    setVectorNormalized(!!lto.normalized)
    setMapKeyType(lto.map?.key?.logicalType || 'string')
    setMapValueType(lto.map?.value?.logicalType || 'string')
    setStoredTypeOptions({ logicalType: prop.logicalType, options: lto })
    setAuthoritativeDefinitions(prop.authoritativeDefinitions || [])
    // When loading, derive semanticConcepts from authoritativeDefinitions for display if needed
    const concepts = (prop as any).semanticConcepts as { iri: string; label?: string }[] | undefined
    if (concepts && Array.isArray(concepts) && concepts.length > 0) {
      // Use explicitly set semanticConcepts if available
      setSemanticConcepts(concepts)
    } else if (prop.authoritativeDefinitions && prop.authoritativeDefinitions.length > 0) {
      // Derive from authoritativeDefinitions
      setSemanticConcepts(prop.authoritativeDefinitions.filter(def => def.type === SEMANTIC_ASSIGNMENT_TYPE).map(def => ({ iri: def.url })))
    } else {
      setSemanticConcepts([])
    }
    // Load quality checks, tags, custom properties, and relationships
    setQualityChecks((prop as any).quality || [])
    setTags((prop as any).tags ? (prop as any).tags.join(', ') : '')
    setCustomProps((prop as any).customProperties || {})
    setPropRelationships(prop.relationships || [])
  }

  // Assemble ODCS v3.2.0 logicalTypeOptions for vector/map types.
  const buildLogicalTypeOptions = (): Record<string, any> | undefined => {
    // The stored options of the same type, so the ones the form doesn't show are kept
    const stored = storedTypeOptions?.logicalType === logicalType ? storedTypeOptions.options : {}
    if (logicalType === 'vector') {
      // The form's fields replace their stored values (a cleared one is removed)
      const kept: Record<string, any> = { ...stored }
      for (const key of VECTOR_FORM_OPTIONS) delete kept[key]
      const opts: Record<string, any> = kept
      const dimensions = vectorDimensionsValue(vectorDimensions)
      if (dimensions !== undefined) opts.dimensions = dimensions
      if (vectorElementType) opts.elementType = vectorElementType
      if (vectorDistanceMetric) opts.distanceMetric = vectorDistanceMetric
      if (vectorEmbeddingModel.trim()) opts.embeddingModel = vectorEmbeddingModel.trim()
      if (vectorNormalized) opts.normalized = true
      return Object.keys(opts).length > 0 ? opts : undefined
    }
    if (logicalType === 'map') {
      // A key or value keeps its nested definition while its type is unchanged
      const side = (storedSide: any, type: string) =>
        storedSide && typeof storedSide === 'object' && storedSide.logicalType === type
          ? { ...storedSide }
          : { logicalType: type }
      const storedMap = (stored.map && typeof stored.map === 'object') ? stored.map : {}
      return {
        ...stored,
        map: {
          ...storedMap,
          key: side(storedMap.key, mapKeyType),
          value: side(storedMap.value, mapValueType),
        },
      }
    }
    return undefined
  }

  // Build a ColumnProperty from current form state (shared by handleAddOrUpdate and getPropertiesForSubmit)
  const buildPropertyFromFormState = (): ColumnProperty => ({
    name: name.trim(),
    logicalType,
    semanticType: semanticType && semanticType !== 'column' ? (semanticType as any) : undefined,
    logicalTypeOptions: buildLogicalTypeOptions(),
    description: description.trim() || undefined,
    physicalType: physicalType.trim() || undefined,
    physicalName: physicalName.trim() || undefined,
    required: required || undefined,
    unique: unique || undefined,
    primaryKey: primaryKey || undefined,
    primaryKeyPosition: primaryKey && primaryKeyPosition ? parseInt(primaryKeyPosition) : undefined,
    partitioned: partitioned || undefined,
    partitionKeyPosition: partitioned && partitionKeyPosition ? parseInt(partitionKeyPosition) : undefined,
    minLength: minLength ? parseInt(minLength) : undefined,
    maxLength: maxLength ? parseInt(maxLength) : undefined,
    pattern: pattern.trim() || undefined,
    minimum: minimum ? Number(minimum) : undefined,
    maximum: maximum ? Number(maximum) : undefined,
    multipleOf: multipleOf ? Number(multipleOf) : undefined,
    precision: precision ? parseInt(precision) : undefined,
    format: dateFormat.trim() || undefined,
    timezone: timezoneForType(logicalType, timezone),
    customFormat: customFormat.trim() || undefined,
    itemType: itemType.trim() || undefined,
    minItems: minItems ? parseInt(minItems) : undefined,
    maxItems: maxItems ? parseInt(maxItems) : undefined,
    classification: classification || undefined,
    examples: examples.trim() || undefined,
    businessName: businessName.trim() || undefined,
    encryptedName: encryptedName.trim() || undefined,
    criticalDataElement: criticalDataElement || undefined,
    transformLogic: transformLogic.trim() || undefined,
    transformSourceObjects: transformSourceObjects.trim() || undefined,
    transformDescription: transformDescription.trim() || undefined,
    authoritativeDefinitions: authoritativeDefinitions.length > 0 ? authoritativeDefinitions : undefined,
    // @ts-ignore
    semanticConcepts: semanticConcepts && semanticConcepts.length > 0 ? semanticConcepts : undefined,
    // @ts-ignore
    quality: qualityChecks.length > 0 ? qualityChecks : undefined,
    // @ts-ignore
    // [] (not undefined) when empty, so a save clears the stored tags
    tags: tags ? tags.split(',').map(t => t.trim()).filter(Boolean) : [],
    // @ts-ignore
    customProperties: Object.keys(customProps).length > 0 ? customProps : undefined,
    relationships: propRelationships.length > 0 ? propRelationships : undefined,
  })

  // The checks of a column before it's saved; false after a validation toast
  const validateColumnForm = (): boolean => {
    if (!name.trim()) {
      toast({ title: t('data-contracts:property.toast.validationError', 'Validation Error'), description: t('data-contracts:property.toast.columnNameRequired', 'Column name is required'), variant: 'destructive' })
      return false
    }

    if (logicalType === 'vector' && vectorDimensionsValue(vectorDimensions) === undefined) {
      // ODCS v3.2.0 requires a vector's dimensions
      toast({
        title: t('data-contracts:property.toast.validationError', 'Validation Error'),
        description: t('data-contracts:property.toast.vectorDimensionsRequired',
          'A vector column needs its dimensions: ' + 'a whole number above 0'),
        variant: 'destructive',
      })
      return false
    }
    return true
  }

  useImperativeHandle(ref, () => ({
    getPropertiesForSubmit(): ColumnProperty[] | null {
      if (editingIndex === null) return properties
      if (!validateColumnForm()) return null
      const merged = buildPropertyFromFormState()
      const updated = [...properties]
      updated[editingIndex] = merged
      return updated
    },
    isColumnEditDirty(): boolean {
      if (editingIndex === null) return false
      const current = buildPropertyFromFormState()
      const existing = properties[editingIndex]
      return normalizePropertyForCompare(current) !== normalizePropertyForCompare(existing)
    },
  }), [
    editingIndex, properties, name, logicalType, description, physicalType, physicalName, required,
    unique, primaryKey, primaryKeyPosition, partitioned, partitionKeyPosition, minLength, maxLength,
    pattern, minimum, maximum, multipleOf, precision, dateFormat, timezone, customFormat, itemType,
    minItems, maxItems, classification, examples, businessName, encryptedName, criticalDataElement,
    transformLogic, transformSourceObjects, transformDescription, semanticType, vectorDimensions,
    vectorElementType, vectorDistanceMetric, vectorEmbeddingModel, vectorNormalized, mapKeyType,
    mapValueType, storedTypeOptions, authoritativeDefinitions, semanticConcepts, qualityChecks,
    tags, customProps, propRelationships])

  const isDirty = editingIndex !== null && (() => {
    const current = buildPropertyFromFormState()
    const existing = properties[editingIndex]
    return normalizePropertyForCompare(current) !== normalizePropertyForCompare(existing)
  })()

  const handleAddOrUpdate = () => {
    if (!validateColumnForm()) return

    const newProperty = buildPropertyFromFormState()

    if (editingIndex !== null) {
      const updated = [...properties]
      updated[editingIndex] = newProperty
      onChange(updated)
    } else {
      onChange([...properties, newProperty])
    }

    resetForm()
  }

  const handleEdit = (index: number) => {
    loadProperty(properties[index])
    setEditingIndex(index)
  }

  const handleDelete = (index: number) => {
    onChange(properties.filter((_, i) => i !== index))
    if (editingIndex === index) {
      resetForm()
    }
  }

  const handleAddQualityCheck = async (rule: QualityRule) => {
    setQualityChecks([...qualityChecks, rule])
    setIsQualityRuleDialogOpen(false)
  }

  const handleUpdateQualityCheck = async (rule: QualityRule) => {
    if (editingQualityCheckIndex === null) return
    const updated = [...qualityChecks]
    updated[editingQualityCheckIndex] = rule
    setQualityChecks(updated)
    setEditingQualityCheckIndex(null)
    setIsQualityRuleDialogOpen(false)
  }

  const FieldTooltip = ({ content }: { content: string }) => (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <Info className="h-3 w-3 text-muted-foreground cursor-help inline-block ml-1" />
        </TooltipTrigger>
        <TooltipContent>
          <p className="text-xs max-w-xs">{content}</p>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  )

  return (
    <div className="space-y-4">
      {/* Property Form */}
      {!readOnly && (
        <div className="border rounded-lg p-4 space-y-4 bg-muted/30">
          {/* Title showing which column is being edited */}
          {editingIndex !== null ? (
            <div className="space-y-1">
              <div className="flex items-center gap-2 pb-2 border-b mb-2">
                <Edit className="h-5 w-5 text-primary" />
                <h3 className="text-lg font-semibold">{t('data-contracts:schemaEditor.editingColumn', 'Editing Column')}: <span className="font-mono text-primary">{name || properties[editingIndex]?.name}</span></h3>
                {isDirty && (
                  <Badge variant="secondary" className="text-xs font-normal">{t('data-contracts:schemaEditor.unsavedChanges', 'Unsaved changes')}</Badge>
                )}
              </div>
              {isDirty && (
                <p className="text-xs text-muted-foreground">{t('data-contracts:schemaEditor.applyWithUpdateOrSave', 'Apply with Update Column, or Save Changes to include them in the schema.')}</p>
              )}
            </div>
          ) : (
            <div className="flex items-center gap-2 pb-2 border-b mb-2">
              <Plus className="h-5 w-5 text-primary" />
              <h3 className="text-lg font-semibold">{t('data-contracts:schemaEditor.addingNewColumn', 'Adding New Column')}</h3>
            </div>
          )}
          
          <Tabs defaultValue="core" className="w-full">
            <TabsList className="grid w-full grid-cols-8">
              <TabsTrigger value="core">{t('data-contracts:property.tabs.core', 'Core')}</TabsTrigger>
              <TabsTrigger value="constraints">{t('data-contracts:property.tabs.constraints', 'Constraints')}</TabsTrigger>
              <TabsTrigger value="quality">{t('data-contracts:property.tabs.quality', 'Quality')}</TabsTrigger>
              <TabsTrigger value="governance">{t('data-contracts:property.tabs.governance', 'Governance')}</TabsTrigger>
              <TabsTrigger value="business">{t('data-contracts:property.tabs.business', 'Business')}</TabsTrigger>
              <TabsTrigger value="transform">{t('data-contracts:property.tabs.transform', 'Transform')}</TabsTrigger>
              <TabsTrigger value="semantics">{t('data-contracts:property.tabs.semantics', 'Semantics')}</TabsTrigger>
              <TabsTrigger value="relationships">
                {t('data-contracts:property.tabs.relationships', 'Relationships')}
                {propRelationships.length > 0 && (
                  <Badge variant="secondary" className="ml-1 text-[10px] h-4 px-1">{propRelationships.length}</Badge>
                )}
              </TabsTrigger>
            </TabsList>

            {/* Core Tab */}
            <TabsContent value="core" className="space-y-3 mt-4">
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label htmlFor="prop-name" className="text-xs">
                    {t('data-contracts:property.fields.columnName', 'Column Name')} <span className="text-destructive">*</span>
                  </Label>
                  <Input
                    id="prop-name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder={t('data-contracts:property.fields.columnNamePlaceholder', 'e.g., customer_id')}
                    className="h-9"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="prop-logical-type" className="text-xs">
                    {t('data-contracts:property.fields.logicalType', 'Logical Type')} <span className="text-destructive">*</span>
                  </Label>
                  <Select value={logicalType} onValueChange={setLogicalType}>
                    <SelectTrigger id="prop-logical-type" className="h-9">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {logicalTypesForVersion(apiVersion, logicalType).map((type) => (
                        <SelectItem key={type} value={type}>
                          {type}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="prop-semantic-type" className="text-xs">
                    Semantic Type
                  </Label>
                  <Select value={semanticType} onValueChange={setSemanticType}>
                    <SelectTrigger id="prop-semantic-type" className="h-9">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {SEMANTIC_TYPES.map((t) => (
                        <SelectItem key={t} value={t}>
                          {t}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label htmlFor="prop-physical-type" className="text-xs flex items-center">
                    {t('data-contracts:property.fields.physicalType', 'Physical Type')}
                    <FieldTooltip content={t('data-contracts:property.tooltips.physicalType', 'Physical data type like VARCHAR(50), INT, DECIMAL(10,2)')} />
                  </Label>
                  <Input
                    id="prop-physical-type"
                    value={physicalType}
                    onChange={(e) => setPhysicalType(e.target.value)}
                    placeholder={t('data-contracts:property.fields.physicalTypePlaceholder', 'e.g., VARCHAR(50)')}
                    className="h-9"
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="prop-physical-name" className="text-xs flex items-center">
                    {t('data-contracts:property.fields.physicalName', 'Physical Name')}
                    <FieldTooltip content={t('data-contracts:property.tooltips.physicalName', 'Physical column name in the database')} />
                  </Label>
                  <Input
                    id="prop-physical-name"
                    value={physicalName}
                    onChange={(e) => setPhysicalName(e.target.value)}
                    placeholder={t('data-contracts:property.fields.physicalNamePlaceholder', 'e.g., cust_id')}
                    className="h-9"
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="prop-description" className="text-xs">
                  {t('common:labels.description', 'Description')}
                </Label>
                <Input
                  id="prop-description"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder={t('data-contracts:property.fields.descriptionPlaceholder', 'Describe this column')}
                  className="h-9"
                />
              </div>
            </TabsContent>

            {/* Constraints Tab */}
            <TabsContent value="constraints" className="space-y-3 mt-4">
              <div className="space-y-3">
                <div className="flex items-center gap-6">
                  <div className="flex items-center gap-2">
                    <Checkbox
                      id="prop-required"
                      checked={required}
                      onCheckedChange={(checked) => setRequired(checked as boolean)}
                    />
                    <Label htmlFor="prop-required" className="text-sm font-normal cursor-pointer">
                      {t('data-contracts:property.fields.required', 'Required (NOT NULL)')}
                    </Label>
                  </div>
                  <div className="flex items-center gap-2">
                    <Checkbox
                      id="prop-unique"
                      checked={unique}
                      onCheckedChange={(checked) => setUnique(checked as boolean)}
                    />
                    <Label htmlFor="prop-unique" className="text-sm font-normal cursor-pointer">
                      {t('data-contracts:property.fields.unique', 'Unique')}
                    </Label>
                  </div>
                </div>

                <div className="border-t pt-3">
                  <div className="flex items-center gap-2 mb-2">
                    <Checkbox
                      id="prop-primary-key"
                      checked={primaryKey}
                      onCheckedChange={(checked) => setPrimaryKey(checked as boolean)}
                    />
                    <Label htmlFor="prop-primary-key" className="text-sm font-normal cursor-pointer flex items-center">
                      {t('data-contracts:property.fields.primaryKey', 'Primary Key')}
                      <FieldTooltip content={t('data-contracts:property.tooltips.primaryKey', 'Mark this column as part of the primary key')} />
                    </Label>
                  </div>
                  {primaryKey && (
                    <div className="ml-6 space-y-1.5">
                      <Label htmlFor="prop-pk-position" className="text-xs flex items-center">
                        {t('data-contracts:property.fields.primaryKeyPosition', 'Primary Key Position')}
                        <FieldTooltip content={t('data-contracts:property.tooltips.primaryKeyPosition', 'Position in composite primary key (starting from 1)')} />
                      </Label>
                      <Input
                        id="prop-pk-position"
                        type="number"
                        min="1"
                        value={primaryKeyPosition}
                        onChange={(e) => setPrimaryKeyPosition(e.target.value)}
                        placeholder={t('data-contracts:property.fields.positionPlaceholder', 'e.g., 1')}
                        className="h-9 w-32"
                      />
                    </div>
                  )}
                </div>

                <div className="border-t pt-3">
                  <div className="flex items-center gap-2 mb-2">
                    <Checkbox
                      id="prop-partitioned"
                      checked={partitioned}
                      onCheckedChange={(checked) => setPartitioned(checked as boolean)}
                    />
                    <Label htmlFor="prop-partitioned" className="text-sm font-normal cursor-pointer flex items-center">
                      {t('data-contracts:property.fields.partitionColumn', 'Partition Column')}
                      <FieldTooltip content={t('data-contracts:property.tooltips.partitionColumn', 'This column is used for table partitioning')} />
                    </Label>
                  </div>
                  {partitioned && (
                    <div className="ml-6 space-y-1.5">
                      <Label htmlFor="prop-partition-position" className="text-xs flex items-center">
                        {t('data-contracts:property.fields.partitionPosition', 'Partition Position')}
                        <FieldTooltip content={t('data-contracts:property.tooltips.partitionPosition', 'Position in partition key (starting from 1)')} />
                      </Label>
                      <Input
                        id="prop-partition-position"
                        type="number"
                        min="1"
                        value={partitionKeyPosition}
                        onChange={(e) => setPartitionKeyPosition(e.target.value)}
                        placeholder={t('data-contracts:property.fields.positionPlaceholder', 'e.g., 1')}
                        className="h-9 w-32"
                      />
                    </div>
                  )}
                </div>

                <div className="border-t pt-3 space-y-3">
                  {logicalType === 'string' && (
                    <div className="grid grid-cols-3 gap-3">
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-min-length" className="text-xs">{t('data-contracts:property.fields.minLength', 'Min Length')}</Label>
                        <Input id="prop-min-length" type="number" min="0" value={minLength} onChange={(e) => setMinLength(e.target.value)} className="h-9" />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-max-length" className="text-xs">{t('data-contracts:property.fields.maxLength', 'Max Length')}</Label>
                        <Input id="prop-max-length" type="number" min="0" value={maxLength} onChange={(e) => setMaxLength(e.target.value)} className="h-9" />
                      </div>
                      <div className="space-y-1.5 col-span-3">
                        <Label htmlFor="prop-pattern" className="text-xs">{t('data-contracts:property.fields.pattern', 'Pattern (ECMA-262 regex)')}</Label>
                        <Input id="prop-pattern" value={pattern} onChange={(e) => setPattern(e.target.value)} className="h-9" />
                      </div>
                    </div>
                  )}

                  {(logicalType === 'number' || logicalType === 'integer') && (
                    <div className="grid grid-cols-4 gap-3">
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-minimum" className="text-xs">{t('data-contracts:property.fields.minimum', 'Minimum')}</Label>
                        <Input id="prop-minimum" type="number" value={minimum} onChange={(e) => setMinimum(e.target.value)} className="h-9" />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-maximum" className="text-xs">{t('data-contracts:property.fields.maximum', 'Maximum')}</Label>
                        <Input id="prop-maximum" type="number" value={maximum} onChange={(e) => setMaximum(e.target.value)} className="h-9" />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-multiple-of" className="text-xs">{t('data-contracts:property.fields.multipleOf', 'Multiple Of')}</Label>
                        <Input id="prop-multiple-of" type="number" value={multipleOf} onChange={(e) => setMultipleOf(e.target.value)} className="h-9" />
                      </div>
                      {logicalType === 'number' && (
                        <div className="space-y-1.5">
                          <Label htmlFor="prop-precision" className="text-xs">{t('data-contracts:property.fields.precision', 'Precision')}</Label>
                          <Input id="prop-precision" type="number" min="0" value={precision} onChange={(e) => setPrecision(e.target.value)} className="h-9" />
                        </div>
                      )}
                    </div>
                  )}

                  {hasDateConstraints(logicalType) && (
                    <div className="grid grid-cols-3 gap-3">
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-date-format" className="text-xs">{t('data-contracts:property.fields.format', 'Format')}</Label>
                        <Input id="prop-date-format" value={dateFormat} onChange={(e) => setDateFormat(e.target.value)} placeholder={t('data-contracts:property.fields.formatPlaceholder', 'e.g., yyyy-MM-dd')} className="h-9" />
                      </div>
                      {takesTimezoneName(logicalType) && (
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-timezone" className="text-xs">
                          {t('data-contracts:property.fields.timezone', 'Timezone')}
                        </Label>
                        <Input
                          id="prop-timezone"
                          value={typeof timezone === 'string' ? timezone : ''}
                          onChange={(e) => setTimezone(e.target.value)}
                          placeholder={t(
                            'data-contracts:property.fields.timezonePlaceholder', 'e.g., UTC',
                          )}
                          className="h-9"
                        />
                      </div>
                      )}
                      {takesTimezoneFlag(logicalType) && (
                      <div className="flex items-end space-x-2 pb-2">
                        <Checkbox
                          id="prop-timezone-flag"
                          checked={timezone === true}
                          onCheckedChange={(checked) => (
                          setTimezone(checked === true ? true : undefined)
                        )}
                        />
                        <Label htmlFor="prop-timezone-flag" className="text-xs">
                          {t('data-contracts:property.fields.timezone', 'Timezone')}
                        </Label>
                      </div>
                      )}
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-custom-format" className="text-xs">{t('data-contracts:property.fields.customFormat', 'Custom Format')}</Label>
                        <Input id="prop-custom-format" value={customFormat} onChange={(e) => setCustomFormat(e.target.value)} className="h-9" />
                      </div>
                    </div>
                  )}

                  {logicalType === 'array' && (
                    <div className="grid grid-cols-4 gap-3">
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-item-type" className="text-xs">{t('data-contracts:property.fields.itemType', 'Item Type')}</Label>
                        <Input id="prop-item-type" value={itemType} onChange={(e) => setItemType(e.target.value)} placeholder={t('data-contracts:property.fields.itemTypePlaceholder', 'string | number | object...')} className="h-9" />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-min-items" className="text-xs">{t('data-contracts:property.fields.minItems', 'Min Items')}</Label>
                        <Input id="prop-min-items" type="number" min="0" value={minItems} onChange={(e) => setMinItems(e.target.value)} className="h-9" />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-max-items" className="text-xs">{t('data-contracts:property.fields.maxItems', 'Max Items')}</Label>
                        <Input id="prop-max-items" type="number" min="0" value={maxItems} onChange={(e) => setMaxItems(e.target.value)} className="h-9" />
                      </div>
                    </div>
                  )}

                  {/* ODCS v3.2.0 vector options (RFC-0042) */}
                  {logicalType === 'vector' && (
                    <div className="grid grid-cols-2 gap-3">
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-vec-dims" className="text-xs">
                          Dimensions <span className="text-destructive">*</span>
                        </Label>
                        <Input
                          id="prop-vec-dims" type="number" min="1" value={vectorDimensions}
                          onChange={(e) => setVectorDimensions(e.target.value)}
                          placeholder="e.g. 768" className="h-9"
                        />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-vec-elem" className="text-xs">Element Type</Label>
                        <Select value={vectorElementType} onValueChange={setVectorElementType}>
                          <SelectTrigger id="prop-vec-elem" className="h-9">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {VECTOR_ELEMENT_TYPES.map((t) => (
                              <SelectItem key={t} value={t}>{t}</SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-vec-dist" className="text-xs">Distance Metric</Label>
                        <Select
                          value={vectorDistanceMetric || 'none'}
                          onValueChange={(v) => setVectorDistanceMetric(v === 'none' ? '' : v)}
                        >
                          <SelectTrigger id="prop-vec-dist" className="h-9">
                            <SelectValue placeholder="—" />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="none">—</SelectItem>
                            {VECTOR_DISTANCE_METRICS.map((t) => (
                              <SelectItem key={t} value={t}>{t}</SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-vec-model" className="text-xs">Embedding Model</Label>
                        <Input
                          id="prop-vec-model" value={vectorEmbeddingModel}
                          onChange={(e) => setVectorEmbeddingModel(e.target.value)}
                          placeholder="e.g. openai/text-embedding-3-small" className="h-9"
                        />
                      </div>
                      <div className="flex items-center gap-2 pt-5">
                        <input
                          id="prop-vec-norm" type="checkbox" checked={vectorNormalized}
                          onChange={(e) => setVectorNormalized(e.target.checked)}
                          className="h-4 w-4"
                        />
                        <Label htmlFor="prop-vec-norm" className="text-xs cursor-pointer">
                          Normalized
                        </Label>
                      </div>
                    </div>
                  )}

                  {/* ODCS v3.2.0 map options (RFC-0030) */}
                  {logicalType === 'map' && (
                    <div className="grid grid-cols-2 gap-3">
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-map-key" className="text-xs">Key Type</Label>
                        <Select value={mapKeyType} onValueChange={setMapKeyType}>
                          <SelectTrigger id="prop-map-key" className="h-9">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {MAP_ITEM_TYPES.map((t) => (
                              <SelectItem key={t} value={t}>{t}</SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="prop-map-val" className="text-xs">Value Type</Label>
                        <Select value={mapValueType} onValueChange={setMapValueType}>
                          <SelectTrigger id="prop-map-val" className="h-9">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {MAP_ITEM_TYPES.map((t) => (
                              <SelectItem key={t} value={t}>{t}</SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                    </div>
                  )}
                </div>
              </div>
            </TabsContent>

            {/* Quality Tab */}
            <TabsContent value="quality" className="space-y-3 mt-4">
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <Label className="text-sm font-semibold flex items-center">
                    {t('data-contracts:property.quality.title', 'Property-Level Quality Checks')}
                    <FieldTooltip content={t('data-contracts:property.tooltips.qualityChecks', 'ODCS quality checks that apply specifically to this column')} />
                  </Label>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setEditingQualityCheckIndex(null)
                      setIsQualityRuleDialogOpen(true)
                    }}
                    className="h-7"
                  >
                    <Plus className="h-3 w-3 mr-1" />
                    {t('data-contracts:property.quality.addCheck', 'Add Check')}
                  </Button>
                </div>
                
                {qualityChecks.length > 0 ? (
                  <div className="space-y-2">
                    {qualityChecks.map((check, idx) => (
                      <div key={idx} className="flex items-start justify-between p-3 border rounded-lg bg-background">
                        <div className="flex-1 space-y-1">
                          <div className="flex items-center gap-2">
                            <span className="font-mono text-sm font-medium">{check.name || check.rule}</span>
                            {check.dimension && (
                              <Badge variant="outline" className="text-xs">{check.dimension}</Badge>
                            )}
                            {check.severity && (
                              <Badge variant={check.severity === 'error' ? 'destructive' : 'default'} className="text-xs">
                                {check.severity}
                              </Badge>
                            )}
                          </div>
                          {check.description && (
                            <p className="text-xs text-muted-foreground">{check.description}</p>
                          )}
                          {check.rule && (
                            <p className="text-xs font-mono text-muted-foreground">{check.rule}</p>
                          )}
                        </div>
                        <div className="flex gap-1">
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setEditingQualityCheckIndex(idx)
                              setIsQualityRuleDialogOpen(true)
                            }}
                            className="h-7 w-7 p-0"
                          >
                            <Edit className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              const updated = qualityChecks.filter((_, i) => i !== idx)
                              setQualityChecks(updated)
                            }}
                            className="h-7 w-7 p-0 text-destructive hover:text-destructive"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="text-center py-6 border-2 border-dashed rounded-lg">
                    <p className="text-sm text-muted-foreground">{t('data-contracts:property.quality.empty', 'No quality checks defined for this column')}</p>
                    <p className="text-xs text-muted-foreground mt-1">{t('data-contracts:property.quality.emptyHint', 'Click "Add Check" to define quality rules')}</p>
                  </div>
                )}
              </div>
            </TabsContent>

            {/* Governance Tab */}
            <TabsContent value="governance" className="space-y-3 mt-4">
              <div className="space-y-1.5">
                <Label htmlFor="prop-classification" className="text-xs flex items-center">
                  {t('data-contracts:property.fields.classification', 'Classification')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.classification', 'Data sensitivity: public, internal, confidential, restricted, pii, or 1-5')} />
                </Label>
                <Select value={classification || undefined} onValueChange={setClassification}>
                  <SelectTrigger id="prop-classification" className="h-9">
                    <SelectValue placeholder={t('data-contracts:property.fields.classificationPlaceholder', 'Select classification')} />
                  </SelectTrigger>
                  <SelectContent>
                    {CLASSIFICATION_LEVELS.map((level) => (
                      <SelectItem key={level} value={level}>
                        {level}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="prop-examples" className="text-xs flex items-center">
                  {t('data-contracts:property.fields.examples', 'Examples')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.examples', 'Sample values, comma-separated or as JSON array')} />
                </Label>
                <Input
                  id="prop-examples"
                  value={examples}
                  onChange={(e) => setExamples(e.target.value)}
                  placeholder={t('data-contracts:property.fields.examplesPlaceholder', 'e.g., "John", "Jane" or ["value1", "value2"]')}
                  className="h-9"
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="prop-tags" className="text-xs flex items-center">
                  {t('common:labels.tags', 'Tags')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.tags', 'ODCS tags for categorization (comma-separated)')} />
                </Label>
                <Input
                  id="prop-tags"
                  value={tags}
                  onChange={(e) => setTags(e.target.value)}
                  placeholder={t('data-contracts:property.fields.tagsPlaceholder', 'e.g., "finance", "sensitive", "employee_record"')}
                  className="h-9"
                />
              </div>
            </TabsContent>

            {/* Business Tab */}
            <TabsContent value="business" className="space-y-3 mt-4">
              <div className="space-y-1.5">
                <Label htmlFor="prop-business-name" className="text-xs flex items-center">
                  {t('data-contracts:property.fields.businessName', 'Business Name')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.businessName', 'Human-readable business name for this column')} />
                </Label>
                <Input
                  id="prop-business-name"
                  value={businessName}
                  onChange={(e) => setBusinessName(e.target.value)}
                  placeholder={t('data-contracts:property.fields.businessNamePlaceholder', 'e.g., Customer Identifier')}
                  className="h-9"
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="prop-encrypted-name" className="text-xs flex items-center">
                  {t('data-contracts:property.fields.encryptedName', 'Encrypted Name')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.encryptedName', 'Column name containing encrypted version of this data')} />
                </Label>
                <Input
                  id="prop-encrypted-name"
                  value={encryptedName}
                  onChange={(e) => setEncryptedName(e.target.value)}
                  placeholder={t('data-contracts:property.fields.encryptedNamePlaceholder', 'e.g., customer_id_encrypted')}
                  className="h-9"
                />
              </div>

              <div className="flex items-center gap-2">
                <Checkbox
                  id="prop-cde"
                  checked={criticalDataElement}
                  onCheckedChange={(checked) => setCriticalDataElement(checked as boolean)}
                />
                <Label htmlFor="prop-cde" className="text-sm font-normal cursor-pointer flex items-center">
                  {t('data-contracts:property.fields.criticalDataElement', 'Critical Data Element (CDE)')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.criticalDataElement', 'Mark as critical data element requiring special governance')} />
                </Label>
              </div>
            </TabsContent>

            {/* Transform Tab */}
            <TabsContent value="transform" className="space-y-3 mt-4">
              <div className="space-y-1.5">
                <Label htmlFor="prop-transform-logic" className="text-xs flex items-center">
                  {t('data-contracts:property.fields.transformLogic', 'Transform Logic')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.transformLogic', 'The transformation logic/formula applied to generate this column')} />
                </Label>
                <Input
                  id="prop-transform-logic"
                  value={transformLogic}
                  onChange={(e) => setTransformLogic(e.target.value)}
                  placeholder={t('data-contracts:property.fields.transformLogicPlaceholder', 'e.g., UPPER(source_column)')}
                  className="h-9"
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="prop-transform-sources" className="text-xs flex items-center">
                  {t('data-contracts:property.fields.transformSourceObjects', 'Transform Source Objects')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.transformSourceObjects', 'Source tables/columns used in transformation (comma-separated)')} />
                </Label>
                <Input
                  id="prop-transform-sources"
                  value={transformSourceObjects}
                  onChange={(e) => setTransformSourceObjects(e.target.value)}
                  placeholder={t('data-contracts:property.fields.transformSourceObjectsPlaceholder', 'e.g., source_table.column1, other_table.column2')}
                  className="h-9"
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="prop-transform-desc" className="text-xs flex items-center">
                  {t('data-contracts:property.fields.transformDescription', 'Transform Description')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.transformDescription', 'Simple description of what the transformation does')} />
                </Label>
                <Input
                  id="prop-transform-desc"
                  value={transformDescription}
                  onChange={(e) => setTransformDescription(e.target.value)}
                  placeholder={t('data-contracts:property.fields.transformDescriptionPlaceholder', 'e.g., Converts name to uppercase')}
                  className="h-9"
                />
              </div>
            </TabsContent>

            {/* Semantics Tab */}
            <TabsContent value="semantics" className="space-y-3 mt-4">
              <div className="space-y-2">
                <Label className="text-sm font-semibold flex items-center">
                  {t('data-contracts:property.semantics.title', 'Linked Business Concepts')}
                  <FieldTooltip content={t('data-contracts:property.tooltips.semantics', 'Link this property to business concepts from your semantic model (ontology)')} />
                </Label>
                <BusinessConceptsDisplay
                  concepts={semanticConcepts}
                  onConceptsChange={(concepts) => {
                    setSemanticConcepts(concepts)
                    // Keep authoritativeDefinitions in sync
                    setAuthoritativeDefinitions(previous => [
                      ...previous.filter(def => def.type !== SEMANTIC_ASSIGNMENT_TYPE),
                      ...concepts.map(c => ({ url: c.iri, type: SEMANTIC_ASSIGNMENT_TYPE })),
                    ])
                  }}
                  entityType="data_contract_property"
                  entityId={name || 'property'}
                  conceptType="property"
                  // The property may not be persisted yet (the editor lives
                  // inside the schema form). Forward the in-progress name +
                  // type so the inline term-mapping suggester can propose
                  // matches before save.
                  entityName={name || undefined}
                  entityTypeLabel={logicalType || undefined}
                />
              </div>
            </TabsContent>

            {/* Relationships Tab (ODCS v3.1.0) */}
            <TabsContent value="relationships" className="space-y-3 mt-4">
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <Label className="text-sm font-semibold flex items-center">
                    {t('data-contracts:property.relationships.title', 'Foreign Key Relationships')}
                    <FieldTooltip content={t('data-contracts:property.tooltips.relationships', 'ODCS v3.1.0 property-level relationships (e.g., foreign keys to other schema/table columns)')} />
                  </Label>
                </div>

                {propRelationships.length > 0 && (
                  <div className="space-y-2">
                    {propRelationships.map((rel, idx) => (
                      <div key={idx} className="flex items-center justify-between p-3 border rounded-lg bg-background">
                        <div className="flex items-center gap-2 flex-1">
                          <Badge variant="outline" className="text-xs">{rel.type}</Badge>
                          <span className="text-sm font-mono">→ {typeof rel.to === 'string' ? rel.to : JSON.stringify(rel.to)}</span>
                        </div>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          onClick={() => setPropRelationships(propRelationships.filter((_, i) => i !== idx))}
                          className="h-7 w-7 p-0 text-destructive hover:text-destructive"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    ))}
                  </div>
                )}

                <div className="border rounded-lg p-3 bg-background space-y-2">
                  <div className="grid grid-cols-3 gap-2">
                    <div className="col-span-2 space-y-1">
                      <Label className="text-xs">{t('data-contracts:property.relationships.targetReference', 'Target Reference (to)')}</Label>
                      <Input
                        value={newRelTo}
                        onChange={(e) => setNewRelTo(e.target.value)}
                        placeholder={t('data-contracts:property.relationships.targetReferencePlaceholder', 'e.g., schema.table.column')}
                        className="h-9 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-xs">{t('common:labels.type', 'Type')}</Label>
                      <Select value={newRelType} onValueChange={setNewRelType}>
                        <SelectTrigger className="h-9">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="foreignKey">foreignKey</SelectItem>
                          <SelectItem value="reference">reference</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={!newRelTo.trim()}
                    onClick={() => {
                      setPropRelationships([...propRelationships, { type: newRelType, to: newRelTo.trim() }])
                      setNewRelTo('')
                      setNewRelType('foreignKey')
                    }}
                    className="h-7"
                  >
                    <Plus className="h-3 w-3 mr-1" />
                    {t('data-contracts:property.relationships.add', 'Add Relationship')}
                  </Button>
                </div>

                {propRelationships.length === 0 && (
                  <div className="text-center py-4 border-2 border-dashed rounded-lg">
                    <p className="text-sm text-muted-foreground">{t('data-contracts:property.relationships.empty', 'No relationships defined')}</p>
                    <p className="text-xs text-muted-foreground mt-1">{t('data-contracts:property.relationships.emptyHint', 'Add a foreign key reference to link this property to another entity')}</p>
                  </div>
                )}
              </div>
            </TabsContent>
          </Tabs>

          <div className="flex gap-2 pt-2">
            <Button
              type="button"
              size="sm"
              variant={editingIndex !== null && isDirty ? 'default' : 'outline'}
              onClick={handleAddOrUpdate}
              className="h-8"
            >
              {editingIndex !== null ? (
                <>
                  <Edit className="h-3.5 w-3.5 mr-1.5" />
                  {t('data-contracts:schemaEditor.updateColumn', 'Update Column')}
                </>
              ) : (
                <>
                  <Plus className="h-3.5 w-3.5 mr-1.5" />
                  {t('data-contracts:schemaEditor.addColumn', 'Add Column')}
                </>
              )}
            </Button>
            {editingIndex !== null && (
              <Button type="button" size="sm" variant="outline" onClick={resetForm} className="h-8">
                {t('data-contracts:schemaEditor.cancel', 'Cancel')}
              </Button>
            )}
          </div>
        </div>
      )}

      {/* Properties List */}
      {properties.length > 0 ? (
        <div className="border rounded-lg overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-muted">
              <tr>
                <th className="text-left p-2 font-medium">{t('common:labels.name', 'Name')}</th>
                <th className="text-left p-2 font-medium">{t('common:labels.type', 'Type')}</th>
                <th className="text-left p-2 font-medium">{t('data-contracts:property.tabs.constraints', 'Constraints')}</th>
                <th className="text-left p-2 font-medium">{t('data-contracts:property.tabs.governance', 'Governance')}</th>
                <th className="text-left p-2 font-medium">{t('common:labels.description', 'Description')}</th>
                {!readOnly && <th className="text-right p-2 font-medium">{t('common:labels.actions', 'Actions')}</th>}
              </tr>
            </thead>
            <tbody>
              {properties.map((prop, idx) => {
                const constraints: string[] = []
                if (prop.required) constraints.push(t('data-contracts:property.constraintChips.required', 'Required'))
                if (prop.unique) constraints.push(t('data-contracts:property.constraintChips.unique', 'Unique'))
                if (prop.primaryKey) constraints.push(`${t('data-contracts:property.constraintChips.primaryKey', 'PK')}${prop.primaryKeyPosition ? `(${prop.primaryKeyPosition})` : ''}`)
                if (prop.partitioned) constraints.push(`${t('data-contracts:property.constraintChips.partition', 'Part')}${prop.partitionKeyPosition ? `(${prop.partitionKeyPosition})` : ''}`)

                const governance: string[] = []
                if (prop.classification) governance.push(prop.classification)
                if (prop.criticalDataElement) governance.push(t('data-contracts:property.constraintChips.cde', 'CDE'))

                return (
                  <tr
                    key={idx}
                    className={`border-t hover:bg-muted/50 cursor-pointer ${
                      editingIndex === idx 
                        ? 'bg-primary/10 border-l-4 border-l-primary' 
                        : ''
                    }`}
                    onClick={() => handleEdit(idx)}
                  >
                    <td className="p-2">
                      <div className="flex items-center">
                        <TabIndicator prop={prop} />
                        <span className="font-mono text-xs font-medium">{prop.name}</span>
                      </div>
                      {prop.physicalName && (
                        <div className="text-xs text-muted-foreground mt-0.5 ml-[21px]">→ {prop.physicalName}</div>
                      )}
                    </td>
                    <td className="p-2">
                      <div className="text-xs bg-secondary px-2 py-0.5 rounded inline-block">
                        {prop.logicalType || (prop as any).logical_type || '-'}
                      </div>
                      {prop.physicalType && (
                        <div className="text-xs text-muted-foreground mt-0.5">{prop.physicalType}</div>
                      )}
                    </td>
                    <td className="p-2">
                      {constraints.length > 0 ? (
                        <div className="flex flex-wrap gap-1">
                          {constraints.map((c, i) => (
                            <span key={i} className="text-xs bg-blue-100 dark:bg-blue-900 text-blue-700 dark:text-blue-300 px-1.5 py-0.5 rounded">
                              {c}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <span className="text-xs text-muted-foreground">-</span>
                      )}
                    </td>
                    <td className="p-2">
                      {governance.length > 0 ? (
                        <div className="flex flex-wrap gap-1">
                          {governance.map((g, i) => (
                            <span key={i} className="text-xs bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300 px-1.5 py-0.5 rounded">
                              {g}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <span className="text-xs text-muted-foreground">-</span>
                      )}
                    </td>
                    <td className="p-2 text-xs text-muted-foreground max-w-xs">
                      <div className="truncate">{prop.description || '-'}</div>
                      {prop.businessName && (
                        <div className="text-xs text-muted-foreground italic mt-0.5">
                          {prop.businessName}
                        </div>
                      )}
                    </td>
                    {!readOnly && (
                      <td className="p-2">
                        <div className="flex justify-end gap-1">
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            onClick={(e) => { e.stopPropagation(); handleEdit(idx) }}
                            className="h-7 w-7 p-0"
                          >
                            <Edit className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            onClick={(e) => { e.stopPropagation(); handleDelete(idx) }}
                            className="h-7 w-7 p-0 text-destructive hover:text-destructive"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </td>
                    )}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground text-center py-8 border rounded-lg bg-muted/30">
          {readOnly ? t('data-contracts:property.emptyReadOnly', 'No columns defined.') : t('data-contracts:property.empty', 'No columns added yet. Add at least one column above.')}
        </p>
      )}

      {/* Quality Rule Dialog */}
      <QualityRuleFormDialog
        isOpen={isQualityRuleDialogOpen}
        onOpenChange={(open) => {
          setIsQualityRuleDialogOpen(open)
          if (!open) {
            setEditingQualityCheckIndex(null)
          }
        }}
        initial={editingQualityCheckIndex !== null ? qualityChecks[editingQualityCheckIndex] : undefined}
        onSubmit={editingQualityCheckIndex !== null ? handleUpdateQualityCheck : handleAddQualityCheck}
      />
    </div>
  )
}

export default forwardRef(SchemaPropertyEditorInner)
