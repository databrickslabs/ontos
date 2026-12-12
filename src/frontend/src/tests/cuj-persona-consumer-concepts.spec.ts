import { test, expect, Page } from '@playwright/test'
import { loadDemoData } from './helpers/demo-data'

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8000'

// ---------------------------------------------------------------------------
// #1957: the default Data Consumer role reads semantic models (Read-only), so a
// consumer sees the business concepts linked to a product and a contract, and the
// product page, the contract page and home make no semantic call that answers 403.
//
// Runs as the Data Consumer test persona: needs the backend's TEST_USER_TOKEN and
// the frontend's VITE_TEST_USER_TOKEN. Skips otherwise.
// ---------------------------------------------------------------------------

interface Persona { id: string; label: string; email: string; groups: string[] | null }
interface Link { iri: string; label?: string | null }

// Demo data (POST /api/settings/demo-data/load): a product and a contract with concept links
const PRODUCT_ID = '00700001-0000-4000-8000-000000000001'
const CONTRACT_ID = '00400001-0000-4000-8000-000000000001'

// Reads the app makes for every user that the Data Consumer role still may not do
// (not part of #1957): GET /api/settings needs settings read; home's recent-changes
// feed (GET /api/change-log) needs audit read.
const OTHER_CONSUMER_403 = [/^\/api\/settings$/, /^\/api\/change-log$/]
const isOtherConsumer403 = (path: string) => OTHER_CONSUMER_403.some((re) => re.test(path))
const isSemantic = (path: string) => /^\/api\/semantic-(links|models)\//.test(path) || path === '/api/semantic-models'

let consumer: Persona | undefined
let productLinks: Link[] = []
let contractLinks: Link[] = []

test.beforeAll(async ({ request }) => {
  await loadDemoData(request)
  const resp = await request.get(`${BACKEND_URL}/api/test/personas`)
  if (resp.ok()) {
    const body = await resp.json()
    consumer = (body.personas as Persona[]).find((p) => p.id === 'consumer' || p.label === 'Data Consumer')
  }
  productLinks = await (await request.get(`${BACKEND_URL}/api/semantic-links/entity/data_product/${PRODUCT_ID}`)).json()
  contractLinks = await (await request.get(`${BACKEND_URL}/api/semantic-links/entity/data_contract/${CONTRACT_ID}`)).json()
})

/** Console errors and 4xx/5xx API responses, except the known non-semantic consumer 403s. */
function watch(page: Page) {
  const errors: string[] = []
  const semanticCalls: string[] = []
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return
    const text = msg.text()
    // The browser logs every 4xx as a failed resource load; the response handler judges those
    if (/^Failed to load resource: the server responded with a status of 4\d\d/.test(text)) return
    const logged = text.match(/\[useApi\] \w+ error response from (\S+) \( 403 \)/)
    if (logged && isOtherConsumer403(new URL(logged[1], 'http://x').pathname)) return
    errors.push(`console: ${text}`)
  })
  page.on('response', (resp) => {
    if (!resp.url().includes('/api/')) return
    const path = new URL(resp.url()).pathname
    if (isSemantic(path)) semanticCalls.push(`${resp.status()} ${path}`)
    if (resp.status() < 400) return
    if (resp.status() === 403 && resp.request().method() === 'GET' && isOtherConsumer403(path)) return
    errors.push(`${resp.status()} ${resp.request().method()} ${resp.url()}`)
  })
  return { errors, semanticCalls }
}

const chipLabel = (l: Link) => l.label || l.iri.split(/[/#]/).pop()!

test.describe('CUJ — Data Consumer sees linked concepts (#1957)', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(!consumer, 'Test personas are not enabled on this app (no TEST_USER_TOKEN / Data Consumer persona)')
    await page.addInitScript((id) => localStorage.setItem('ucapp.testPersonaId', id), consumer!.id)
  })

  test.afterEach(async ({ page }) => {
    await page.evaluate(() => localStorage.removeItem('ucapp.testPersonaId')).catch(() => {})
  })

  test('product, contract and home show linked concepts with no 403', async ({ page }) => {
    expect(productLinks.length).toBeGreaterThan(0)
    expect(contractLinks.length).toBeGreaterThan(0)
    const { errors, semanticCalls } = watch(page)

    await page.goto('/')
    const who = await page.evaluate(async () => (await fetch('/api/user/details')).json())
    test.skip(who.email !== consumer!.email, 'The frontend has no test token (VITE_TEST_USER_TOKEN)')
    const perms = await page.evaluate(async () => (await fetch('/api/user/permissions')).json())
    expect(perms['semantic-models']).toBe('Read-only')
    // Home: the concepts overview reads the concept stats (the tile needs semantic-models read)
    await expect.poll(() => semanticCalls.includes('200 /api/semantic-models/stats')).toBe(true)
    await page.waitForLoadState('networkidle')

    // Product: the linked concepts show
    await page.goto(`/my-products/${PRODUCT_ID}`)
    for (const link of productLinks) {
      await expect(page.getByText(chipLabel(link), { exact: true }).first()).toBeVisible()
    }
    await page.waitForLoadState('networkidle')

    // Contract: the linked concepts show
    await page.goto(`/data-contracts/${CONTRACT_ID}`)
    for (const link of contractLinks) {
      await expect(page.getByText(chipLabel(link), { exact: true }).first()).toBeVisible()
    }
    await page.waitForLoadState('networkidle')

    // The pages read the links (and they answered)
    expect(semanticCalls.some((c) => c.startsWith('200 /api/semantic-links/entity/data_product/'))).toBe(true)
    expect(semanticCalls.some((c) => c.startsWith('200 /api/semantic-links/entity/data_contract/'))).toBe(true)
    expect(semanticCalls.filter((c) => !c.startsWith('2')), semanticCalls.join('\n')).toEqual([])
    expect(errors, errors.join('\n')).toEqual([])
  })
})
