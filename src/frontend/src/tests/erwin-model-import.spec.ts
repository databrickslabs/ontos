import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { test, expect } from '@playwright/test'

// erwin model import (PRD #1718): upload an XML export, review, import, then
// follow the result to a contract (erwin badge, foreign keys, concept links)
// and to a concept (erwin badge). Re-runs re-import the same model, which
// updates in place, so the assertions hold on a fresh or a used database.
const here = path.dirname(fileURLToPath(import.meta.url))
const FIXTURE = path.resolve(here, '../../../backend/src/tests/data/erwin/sales_dw_standard.xml')

test.describe('erwin model import', () => {
  test('upload, review and import an erwin XML model', async ({ page, request }) => {
    await page.goto('/model-imports')
    await page.getByRole('button', { name: 'Import erwin model' }).click()
    await page.getByRole('dialog').locator('input[type="file"]').setInputFiles(FIXTURE)

    await page.waitForURL(/\/model-imports\/[^/]+$/)
    const runId = page.url().split('/').pop()!
    await expect(page.getByRole('heading', { name: 'Sales DW' })).toBeVisible()
    await expect(page.getByText('Update preview')).toBeVisible()
    await expect(page.getByRole('tab', { name: /Unity Catalog/ })).toBeVisible()

    await page.getByRole('button', { name: 'Import', exact: true }).click()
    await expect(page.getByText('Completed').first()).toBeVisible({ timeout: 60_000 })

    const run = await (await request.get(`/api/model-import/runs/${runId}`)).json()
    expect(run.status).toBe('completed')
    const contract = run.result.physical.contracts.find(
      (c: { name: string }) => c.name === 'Sales DW – Sales',
    )
    expect(contract?.contract_id).toBeTruthy()

    // Contract: provenance badge, tables, foreign keys and concept links
    await page.goto(`/data-contracts/${contract.contract_id}`)
    await expect(page.getByText('erwin · Sales DW').first()).toBeVisible()
    await expect(page.getByRole('button', { name: /^ORDER_LINE/ })).toBeVisible()
    await page.getByRole('button', { name: /^ORDER_LINE/ }).click()
    await expect(page.getByText(/\d+ FKs?/).first()).toBeVisible()

    // Concept: provenance badge in the Details panel
    const customer = `${run.result.logical.collection_iri}/customer`
    await page.goto(`/concepts/browser/${encodeURIComponent(customer)}`)
    await expect(page.getByText('A party that has placed at least one order.')).toBeVisible()
    await expect(page.getByText('erwin · Sales DW')).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText(/Data Contract Schema/).first()).toBeVisible()
  })
})
