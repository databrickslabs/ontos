/**
 * Editing a vector or map column keeps the stored logicalTypeOptions the form
 * doesn't show, and a vector needs its required `dimensions` (ODCS v3.2.0).
 */
import { createRef } from 'react'
import { screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderWithProviders } from '@/test/utils'
import SchemaPropertyEditor, { type SchemaPropertyEditorHandle } from './schema-property-editor'
import type { ColumnProperty } from '@/types/data-contract'

const toast = vi.fn()
vi.mock('@/hooks/use-toast', () => ({
  default: () => ({ toast }),
  useToast: () => ({ toast }),
}))

vi.mock('@/components/business-concepts/business-concepts-display', () => ({
  default: () => <div />,
}))

function open(prop: ColumnProperty) {
  const onChange = vi.fn()
  renderWithProviders(
    <SchemaPropertyEditor properties={[prop]} onChange={onChange} apiVersion="v3.2.0" />,
  )
  fireEvent.click(screen.getByText(prop.name))
  return onChange
}

const update = () => fireEvent.click(screen.getByRole('button', { name: /update column/i }))

describe('SchemaPropertyEditor vector and map options', () => {
  beforeEach(() => toast.mockClear())

  it('keeps a vector option the form does not show', () => {
    const onChange = open({
      name: 'embedding', logicalType: 'vector',
      logicalTypeOptions: {
        dimensions: 768, elementType: 'float32', embeddingModel: 'm', embeddingModelVersion: '2',
      },
    } as ColumnProperty)

    update()

    expect(onChange.mock.calls[0][0][0].logicalTypeOptions).toEqual({
      dimensions: 768, elementType: 'float32', embeddingModel: 'm', embeddingModelVersion: '2',
    })
  })

  it('keeps the nested definitions of an unchanged map key and value', () => {
    const map = {
      key: { logicalType: 'string', description: 'country code' },
      value: { logicalType: 'object', properties: [{ name: 'total', logicalType: 'number' }] },
    }
    const onChange = open(
      { name: 'totals', logicalType: 'map', logicalTypeOptions: { map } } as ColumnProperty)

    update()

    expect(onChange.mock.calls[0][0][0].logicalTypeOptions).toEqual({ map })
  })

  it('refuses a vector without a positive whole number of dimensions', () => {
    const onChange = open({
      name: 'embedding', logicalType: 'vector', logicalTypeOptions: { elementType: 'float32' },
    } as ColumnProperty)

    update()

    expect(onChange).not.toHaveBeenCalled()
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ variant: 'destructive' }))
  })

  // wagnercsantos's review of #850: the schema dialog's save takes the open
  // column through getPropertiesForSubmit, which must check it the same way
  describe('getPropertiesForSubmit', () => {
    function openWithRef(prop: ColumnProperty) {
      const ref = createRef<SchemaPropertyEditorHandle>()
      renderWithProviders(
        <SchemaPropertyEditor ref={ref} properties={[prop]} onChange={vi.fn()} apiVersion="v3.2.0" />,
      )
      fireEvent.click(screen.getByText(prop.name))
      return ref
    }

    it('refuses an open vector column without dimensions', () => {
      const ref = openWithRef({
        name: 'embedding', logicalType: 'vector', logicalTypeOptions: { elementType: 'float32' },
      } as ColumnProperty)

      expect(ref.current!.getPropertiesForSubmit()).toBeNull()
      expect(toast).toHaveBeenCalledWith(expect.objectContaining({
        variant: 'destructive',
        description: expect.stringMatching(/dimensions/),
      }))
    })

    it('refuses dimensions that are not a positive whole number', () => {
      const ref = openWithRef({
        name: 'embedding', logicalType: 'vector', logicalTypeOptions: { dimensions: 1.5 },
      } as ColumnProperty)

      expect(ref.current!.getPropertiesForSubmit()).toBeNull()
    })

    it('merges an open vector column with dimensions', () => {
      const ref = openWithRef({
        name: 'embedding', logicalType: 'vector', logicalTypeOptions: { dimensions: 768 },
      } as ColumnProperty)

      const merged = ref.current!.getPropertiesForSubmit()

      expect(merged?.[0].logicalTypeOptions).toMatchObject({ dimensions: 768 })
      expect(toast).not.toHaveBeenCalled()
    })

    it('returns the columns as they are when none is open', () => {
      const ref = createRef<SchemaPropertyEditorHandle>()
      const props = [{ name: 'embedding', logicalType: 'vector' } as ColumnProperty]
      renderWithProviders(
        <SchemaPropertyEditor ref={ref} properties={props} onChange={vi.fn()} apiVersion="v3.2.0" />,
      )

      expect(ref.current!.getPropertiesForSubmit()).toBe(props)
    })
  })
})
