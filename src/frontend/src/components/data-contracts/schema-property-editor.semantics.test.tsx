import { fireEvent, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { renderWithProviders } from '@/test/utils'
import SchemaPropertyEditor from './schema-property-editor'

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }))
vi.mock('@/components/business-concepts/business-concepts-display', () => ({
  default: ({ concepts, onConceptsChange }: any) => <div>
    <span data-testid="concepts">{JSON.stringify(concepts)}</span>
    <button onClick={() => onConceptsChange([])}>Clear test concepts</button>
  </div>,
}))

it('edits semantic concepts separately from documentation definitions', () => {
  const onChange = vi.fn()
  const documentation = { url: 'urn:test:documentation', type: 'documentation' }
  renderWithProviders(<SchemaPropertyEditor properties={[{
    name: 'id', logicalType: 'string', authoritativeDefinitions: [documentation,
      { url: 'urn:test:concept', type: 'http://databricks.com/ontology/uc/semanticAssignment' }],
  }]} onChange={onChange} apiVersion="v3.2.0" />)
  fireEvent.click(screen.getByText('id'))
  const semanticsTab = screen.getByRole('tab', { name: 'Semantics' })
  fireEvent.mouseDown(semanticsTab, { button: 0 })
  expect(semanticsTab).toHaveAttribute('data-state', 'active')
  expect(JSON.parse(screen.getByTestId('concepts').textContent!)).toEqual([{ iri: 'urn:test:concept' }])
  fireEvent.click(screen.getByText('Clear test concepts'))
  fireEvent.click(screen.getByRole('button', { name: /update column/i }))
  expect(onChange.mock.calls[0][0][0].authoritativeDefinitions).toEqual([documentation])
})
