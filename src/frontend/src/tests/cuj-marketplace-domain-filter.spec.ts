import { test, expect, APIRequestContext, Page } from '@playwright/test'

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8000'

// ---------------------------------------------------------------------------
// Marketplace search with domain filters: set, change and clear a domain
// filter while searching; the results and the navigation to a product follow it.
// The spec creates its own domains (Retail with a child Stores, and Finance)
// and one published product in each.
// ---------------------------------------------------------------------------

const token = `zq${Date.now().toString(36)}`
const name = (label: string) => `PW ${label} ${token}`

interface Created { id: string; name: string }
const domains: Record<'retail' | 'stores' | 'finance', Created> = {} as never
const products: Record<'retail' | 'stores' | 'finance', Created> = {} as never

async function createDomain(request: APIRequestContext, label: string, parentId?: string): Promise<Created> {
  const resp = await request.post(`${BACKEND_URL}/api/data-domains`, {
    data: { name: name(label), description: 'Playwright marketplace domain filter', ...(parentId ? { parent_id: parentId } : {}) },
  })
  expect(resp.ok(), `create domain ${label}: ${resp.status()} ${await resp.text()}`).toBeTruthy()
  const body = await resp.json()
  return { id: body.id, name: body.name }
}

async function createPublishedProduct(request: APIRequestContext, label: string, domain: Created): Promise<Created> {
  const productName = name(label)
  const doc = JSON.stringify({
    apiVersion: 'v1.0.0', kind: 'DataProduct', id: productName.replace(/\s+/g, '-'), name: productName,
    version: '1.0.0', status: 'active', domain: domain.name,
    description: { purpose: `Playwright marketplace domain filter ${token}` },
  })
  const resp = await request.post(`${BACKEND_URL}/api/data-products/upload`, {
    multipart: { files: { name: `${label}.json`, mimeType: 'application/json', buffer: Buffer.from(doc) } },
  })
  expect(resp.ok(), `create product ${label}: ${resp.status()} ${await resp.text()}`).toBeTruthy()
  const result = await resp.json()
  expect(result.created, JSON.stringify(result)).toBe(1)
  const id = result.created_ids[0]
  const pub = await request.post(`${BACKEND_URL}/api/data-products/${id}/set-publication-scope`, {
    data: { scope: 'organization' },
  })
  expect(pub.ok(), `publish ${label}: ${pub.status()} ${await pub.text()}`).toBeTruthy()
  return { id, name: productName }
}

test.beforeAll(async ({ request }) => {
  domains.retail = await createDomain(request, 'Retail')
  domains.stores = await createDomain(request, 'Stores', domains.retail.id)
  domains.finance = await createDomain(request, 'Finance')
  products.retail = await createPublishedProduct(request, 'retail-orders', domains.retail)
  products.stores = await createPublishedProduct(request, 'store-sales', domains.stores)
  products.finance = await createPublishedProduct(request, 'ledger', domains.finance)
})

test.afterAll(async ({ request }) => {
  for (const p of Object.values(products)) await request.delete(`${BACKEND_URL}/api/data-products/${p.id}`)
  for (const d of [domains.stores, domains.retail, domains.finance]) {
    if (d) await request.delete(`${BACKEND_URL}/api/data-domains/${d.id}`)
  }
})

/** Fail the test on console errors and on 4xx/5xx API responses. */
function watchErrors(page: Page): string[] {
  const errors: string[] = []
  // Without TEST_USER_TOKEN the app's test-persona probe answers 404: that's how
  // the app learns the feature is off, not an error
  const isPersonaProbe = (url: string, status: number) =>
    status === 404 && new URL(url).pathname === '/api/test/personas'
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return
    const where = msg.location()?.url
    if (where && isPersonaProbe(where, 404) && /status of 404/.test(msg.text())) return
    errors.push(`console: ${msg.text()}`)
  })
  page.on('response', (resp) => {
    if (!resp.url().includes('/api/') || resp.status() < 400) return
    if (isPersonaProbe(resp.url(), resp.status())) return
    errors.push(`${resp.status()} ${resp.url()}`)
  })
  return errors
}

const card = (page: Page, p: Created) =>
  page.locator('[class*="cursor-pointer"]').filter({ has: page.getByText(p.name, { exact: true }) })

async function expectShown(page: Page, shown: Created[], hidden: Created[]) {
  for (const p of shown) await expect(card(page, p), `${p.name} shown`).toHaveCount(1)
  for (const p of hidden) await expect(card(page, p), `${p.name} hidden`).toHaveCount(0)
}

const pill = (page: Page, d: Created) => page.getByRole('button', { name: d.name, exact: true })

test.describe('CUJ — Marketplace search with domain filters', () => {
  test('set, change and clear a domain filter; results and navigation follow it', async ({ page }) => {
    const errors = watchErrors(page)
    await page.goto('/marketplace')

    // List (pills) view: the graph view is single-select
    await page.getByRole('button', { name: /^list$/i }).click()

    await page.getByPlaceholder(/what can we help you find/i).fill(token)
    await expectShown(page, [products.retail, products.stores, products.finance], [])

    // Set: Retail includes its child domain Stores
    await pill(page, domains.retail).click()
    await expect(page.getByTestId('marketplace-active-domains')).toContainText(domains.retail.name)
    await expectShown(page, [products.retail, products.stores], [products.finance])

    // Change: Finance instead of Retail
    await page.getByRole('button', { name: `Remove ${domains.retail.name} from the filter` }).click()
    await pill(page, domains.finance).click()
    await expect(page.getByTestId('marketplace-active-domains')).toContainText(domains.finance.name)
    await expect(page.getByTestId('marketplace-active-domains')).not.toContainText(domains.retail.name)
    await expectShown(page, [products.finance], [products.retail, products.stores])

    // ... and add Stores (any-of)
    await pill(page, domains.stores).click()
    await expectShown(page, [products.finance, products.stores], [products.retail])

    // Navigation follows the filtered result: open the Stores product
    await card(page, products.stores).getByTitle(/open in details/i).click()
    await expect(page).toHaveURL(new RegExp(`/my-products/${products.stores.id}$`))
    await expect(page.getByText(products.stores.name).first()).toBeVisible()
    // Back in the Marketplace (whether the query and filter survive the round trip
    // isn't specified, so apply them again: the search, Finance and Stores)
    await page.goBack()
    await expect(page).toHaveURL(/\/marketplace/)
    await page.getByRole('button', { name: /^list$/i }).click()
    await page.getByPlaceholder(/what can we help you find/i).fill(token)
    const active = page.getByTestId('marketplace-active-domains')
    for (const d of [domains.finance, domains.stores]) {
      if (!(await active.count()) || !(await active.innerText()).includes(d.name)) await pill(page, d).click()
    }
    await expect(active).toContainText(domains.finance.name)
    await expect(active).toContainText(domains.stores.name)
    await expect(active).not.toContainText(domains.retail.name)
    await expectShown(page, [products.finance, products.stores], [products.retail])

    // Clear: all three again
    await page.getByRole('button', { name: /^all domains$/i }).first().click()
    await expect(active).toHaveCount(0)
    await expectShown(page, [products.retail, products.stores, products.finance], [])

    // ... and set Retail once more (with Stores, its child)
    await pill(page, domains.retail).click()
    await expectShown(page, [products.retail, products.stores], [products.finance])

    expect(errors, errors.join('\n')).toEqual([])
  })
})
