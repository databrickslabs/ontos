import { test, expect, Page } from '@playwright/test'
import { loadDemoData } from './helpers/demo-data'

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8000'

// ---------------------------------------------------------------------------
// #1957: the default roles read semantic models, mirroring business-glossary:
// Data Governance Officer Admin, Data Steward Read/Write, Data Producer and Data
// Consumer Read-only; term-mapping DGO Admin, Steward Read/Write, none for the
// others. So each of these personas sees the business concepts linked to a product
// and a contract, and the product page, the contract page and home make no semantic
// call that fails. The Steward also works on the term-mapping page.
//
// Runs as the test personas: needs the backend's TEST_USER_TOKEN and the
// frontend's VITE_TEST_USER_TOKEN. Skips otherwise.
// ---------------------------------------------------------------------------

interface Persona { id: string; label: string; email: string; groups: string[] | null }
interface Link { iri: string; label?: string | null }

// Demo data (POST /api/settings/demo-data/load): a product and a contract with concept links
const PRODUCT_ID = '00700001-0000-4000-8000-000000000001'
const CONTRACT_ID = '00400001-0000-4000-8000-000000000001'

// The seeded levels each persona's role has (#1957)
const ROLES: { label: string; semanticModels: string; termMapping: string }[] = [
  { label: 'Data Governance Officer', semanticModels: 'Admin', termMapping: 'Admin' },
  { label: 'Data Steward', semanticModels: 'Read/Write', termMapping: 'Read/Write' },
  { label: 'Data Producer', semanticModels: 'Read-only', termMapping: 'None' },
  { label: 'Data Consumer', semanticModels: 'Read-only', termMapping: 'None' },
]

// Reads the app makes for every user that some of these roles still may not do (not
// part of #1957): GET /api/settings needs settings read; home's recent-changes feed
// (GET /api/change-log) needs audit read.
const OTHER_403 = [/^\/api\/settings$/, /^\/api\/change-log$/]
const isOther403 = (path: string) => OTHER_403.some((re) => re.test(path))
const isSemantic = (path: string) => /^\/api\/semantic-(links|models)\//.test(path) || path === '/api/semantic-models'

let personas: Persona[] = []
let productLinks: Link[] = []
let contractLinks: Link[] = []

test.beforeAll(async ({ request }) => {
  await loadDemoData(request)
  const resp = await request.get(`${BACKEND_URL}/api/test/personas`)
  if (resp.ok()) personas = (await resp.json()).personas as Persona[]
  const links = async (url: string): Promise<Link[]> => {
    const r = await request.get(url)
    return r.ok() ? ((await r.json()) as Link[]) : []
  }
  productLinks = await links(`${BACKEND_URL}/api/semantic-links/entity/data_product/${PRODUCT_ID}`)
  contractLinks = await links(`${BACKEND_URL}/api/semantic-links/entity/data_contract/${CONTRACT_ID}`)
})

/** Console errors and 4xx/5xx API responses, except the known non-semantic 403s. */
function watch(page: Page) {
  const errors: string[] = []
  const semanticCalls: string[] = []
  const termMappingCalls: string[] = []
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return
    const text = msg.text()
    // The browser logs every 4xx as a failed resource load; the response handler judges those
    if (/^Failed to load resource: the server responded with a status of 4\d\d/.test(text)) return
    const logged = text.match(/\[useApi\] \w+ error response from (\S+) \( 403 \)/)
    if (logged && isOther403(new URL(logged[1], 'http://x').pathname)) return
    errors.push(`console: ${text}`)
  })
  page.on('response', (resp) => {
    if (!resp.url().includes('/api/')) return
    const path = new URL(resp.url()).pathname
    if (isSemantic(path)) semanticCalls.push(`${resp.status()} ${path}`)
    if (path.startsWith('/api/term-mappings')) termMappingCalls.push(`${resp.status()} ${path}`)
    if (resp.status() < 400) return
    if (resp.status() === 403 && resp.request().method() === 'GET' && isOther403(path)) return
    errors.push(`${resp.status()} ${resp.request().method()} ${resp.url()}`)
  })
  return { errors, semanticCalls, termMappingCalls }
}

const chipLabel = (l: Link) => l.label || l.iri.split(/[/#]/).pop()!
const personaFor = (label: string) => personas.find((p) => p.label === label)

/** Open the app as the persona of ``label``; skip when personas or the frontend token are missing. */
async function signInAs(page: Page, label: string) {
  const persona = personaFor(label)
  test.skip(!persona, `Test personas are not enabled on this app (no TEST_USER_TOKEN / ${label} persona)`)
  await page.addInitScript((id) => localStorage.setItem('ucapp.testPersonaId', id), persona!.id)
  await page.goto('/')
  const who = await page.evaluate(async () => (await fetch('/api/user/details')).json())
  test.skip(who.email !== persona!.email, 'The frontend has no test token (VITE_TEST_USER_TOKEN)')
  return persona!
}

test.describe('CUJ — default roles see linked concepts (#1957)', () => {
  test.afterEach(async ({ page }) => {
    await page.evaluate(() => localStorage.removeItem('ucapp.testPersonaId')).catch(() => {})
  })

  for (const role of ROLES) {
    test(`${role.label}: product, contract and home show linked concepts with no failed call`, async ({ page }) => {
      const { errors, semanticCalls } = watch(page)

      // Sign in first, so a setup without test personas skips rather than fails
      await signInAs(page, role.label)
      expect(productLinks.length).toBeGreaterThan(0)
      expect(contractLinks.length).toBeGreaterThan(0)
      const perms = await page.evaluate(async () => (await fetch('/api/user/permissions')).json())
      expect(perms['semantic-models']).toBe(role.semanticModels)
      expect(perms['term-mapping']).toBe(role.termMapping)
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
  }

  test('Data Steward: the term-mapping page lists runs and offers a new run', async ({ page }) => {
    const { errors, termMappingCalls } = watch(page)

    await signInAs(page, 'Data Steward')
    await page.waitForLoadState('networkidle')
    await page.goto('/concepts/mapping')
    await expect(page.getByRole('heading', { name: 'Term Mapping' })).toBeVisible()
    // Read/Write on term-mapping: the steward may start a run
    await expect(page.getByRole('button', { name: 'New run' })).toBeVisible()
    await expect.poll(() => termMappingCalls.some((c) => c.startsWith('200 /api/term-mappings/runs'))).toBe(true)
    await page.waitForLoadState('networkidle')

    expect(termMappingCalls.filter((c) => !c.startsWith('2')), termMappingCalls.join('\n')).toEqual([])
    expect(errors, errors.join('\n')).toEqual([])
  })
})
