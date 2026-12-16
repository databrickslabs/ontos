/**
 * Editing a vector or map column keeps the stored logicalTypeOptions the form
 * doesn't show, and a vector needs its required `dimensions` (ODCS v3.2.0).
 */
import { screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderWithProviders } from '@/test/utils'
import SchemaPropertyEditor from './schema-property-editor'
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
})
