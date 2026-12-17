import { test, expect, Page } from '@playwright/test'
import { loadDemoData } from './helpers/demo-data'

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8000'

// ---------------------------------------------------------------------------
// Persona switch to Data Consumer in the UI: switch through the user menu's
// test-persona picker, then the consumer's reads work (data products and
// contracts list and open) and an edit is refused (no enabled create/edit controls,
// and the write itself answers 403).
//
// Needs the test personas: the backend's TEST_USER_TOKEN and the frontend's
// VITE_TEST_USER_TOKEN (the picker is disabled without it). Skips otherwise.
// ---------------------------------------------------------------------------

interface Persona { id: string; label: string; email: string; groups: string[] | null }
let consumer: Persona | undefined

test.beforeAll(async ({ request }) => {
  await loadDemoData(request)
  const resp = await request.get(`${BACKEND_URL}/api/test/personas`)
  if (resp.ok()) {
    const body = await resp.json()
    consumer = (body.personas as Persona[]).find(
      (p) => p.id === 'consumer' || p.label === 'Data Consumer',
    )
  }
})

// Reads the app makes for every user that the Data Consumer role may not do, so
// they answer 403 (and useApi logs them). Known and tolerated here, nothing else:
// - the semantic links and concepts the product / contract pages load (for the
//   entity, its schemas and properties) need 'semantic-models' read, which the
//   default Data Consumer role doesn't have;
// - GET /api/settings needs settings read;
// - the home page's recent-changes feed (GET /api/change-log) needs audit read.
const KNOWN_CONSUMER_403 = [/^\/api\/semantic-links\//, /^\/api\/semantic-models\//, /^\/api\/settings$/, /^\/api\/change-log$/]
const isKnownConsumer403 = (path: string) => KNOWN_CONSUMER_403.some((re) => re.test(path))

/** Console errors and 4xx/5xx API responses, except the known and the expected ones. */
function watchErrors(page: Page, expected: (path: string, status: number, method: string) => boolean): string[] {
  const errors: string[] = []
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return
    const text = msg.text()
    // The browser logs every 4xx as a failed resource load; the response handler
    // below judges those (with their URL), so they aren't counted twice here
    if (/^Failed to load resource: the server responded with a status of 4\d\d/.test(text)) return
    const logged = text.match(/\[useApi\] \w+ error response from (\S+) \( 403 \)/)
    if (logged && isKnownConsumer403(new URL(logged[1], 'http://x').pathname)) return
    errors.push(`console: ${text}`)
  })
  page.on('response', (resp) => {
    if (!resp.url().includes('/api/') || resp.status() < 400) return
    const path = new URL(resp.url()).pathname
    const method = resp.request().method()
    if (resp.status() === 403 && method === 'GET' && isKnownConsumer403(path)) return
    if (expected(path, resp.status(), method)) return
    errors.push(`${resp.status()} ${method} ${resp.url()}`)
  })
  return errors
}

async function switchToConsumer(page: Page, persona: Persona) {
  await page.goto('/')
  // Start as the real identity, then pick the persona in the user menu
  await page.evaluate(() => localStorage.removeItem('ucapp.testPersonaId'))
  await page.reload()
  await page.locator('header').getByRole('button').filter({ has: page.locator('span[class*="rounded-full"]') }).last().click()
  const item = page.locator(`[role="menuitemradio"][title^="${persona.email}"]`)
  await expect(item).toBeVisible()
  // The picker is disabled when the frontend has no VITE_TEST_USER_TOKEN
  test.skip(await item.isDisabled(), 'The frontend has no test token (VITE_TEST_USER_TOKEN)')
  await Promise.all([page.waitForEvent('load'), item.click()])
  // The header chip says who is acting
  await expect(page.locator(`[data-persona-id="${persona.id}"]`)).toBeVisible()
}

test.describe('CUJ — Persona switch to Data Consumer', () => {
  test.beforeEach(() => {
    test.skip(!consumer, 'Test personas are not enabled on this app (no TEST_USER_TOKEN / Data Consumer persona)')
  })

  test.afterEach(async ({ page }) => {
    // Back to the real identity for the specs that follow
    await page.evaluate(() => localStorage.removeItem('ucapp.testPersonaId')).catch(() => {})
  })

  test('reads work and an edit is refused', async ({ page }) => {
    let refusedWrites = 0
    const errors = watchErrors(page, (path, status, method) => {
      const isRefusal = status === 403 && method === 'PUT' && /^\/api\/data-products\/[^/]+$/.test(path)
      if (isRefusal) refusedWrites += 1
      return isRefusal
    })
    await switchToConsumer(page, consumer!)

    // The app now runs as the consumer: the backend sees the persona
    const who = await page.evaluate(async () => (await fetch('/api/user/details')).json())
    expect(who.email).toBe(consumer!.email)

    // Read: the Marketplace lists the published products, and one opens in details.
    // (The Data Products management list shows a consumer only what they own: none.)
    await page.goto('/marketplace')
    // (not a product another spec creates and deletes while this one runs)
    const openDetails = page.locator('[class*="cursor-pointer"]')
      .filter({ hasNotText: /^PW / }).getByTitle(/open in details/i)
    await expect(openDetails.first()).toBeVisible()
    await openDetails.first().click()
    await expect(page).toHaveURL(/\/my-products\/[^/]+$/)
    const productId = new URL(page.url()).pathname.split('/').pop()!
    const product = await page.evaluate(async (id) => {
      const r = await fetch(`/api/data-products/${id}`)
      return { status: r.status, body: await r.json() }
    }, productId)
    expect(product.status).toBe(200)
    await expect(page.getByText(product.body.name).first()).toBeVisible()
    // ... with no enabled edit controls
    await expect(page.getByRole('button', { name: /^edit$/i }).and(page.locator(':enabled'))).toHaveCount(0)
    await expect(page.getByRole('button', { name: /^delete$/i }).and(page.locator(':enabled'))).toHaveCount(0)

    // Write controls on the Data Products page aren't offered: absent or disabled
    await page.goto('/data-products')
    await expect(page.locator('table')).toBeVisible()
    await expect(page.getByRole('button', { name: /create product/i }).and(page.locator(':enabled'))).toHaveCount(0)
    await expect(page.getByRole('button', { name: /upload file/i }).and(page.locator(':enabled'))).toHaveCount(0)

    // Read: contracts list, and a contract opens
    await page.goto('/data-contracts')
    const contractRows = page.locator('table >> tbody >> tr')
    await expect(contractRows.first()).toBeVisible()
    await contractRows.first().click()
    await expect(page).toHaveURL(/\/data-contracts\/[^/]+$/)

    // An edit sent from the app (with the persona's headers) is refused
    const write = await page.evaluate(async (id) => {
      const current = await fetch(`/api/data-products/${id}`)
      const body = await current.json()
      const resp = await fetch(`/api/data-products/${id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, name: `${body.name} (consumer edit)` }),
      })
      return { read: current.status, status: resp.status }
    }, productId)
    expect(write.read).toBe(200)
    expect(write.status).toBe(403)
    expect(refusedWrites).toBe(1)

    // ... and changed nothing
    const after = await page.evaluate(async (id) => (await fetch(`/api/data-products/${id}`)).json(), productId)
    expect(after.name).not.toMatch(/\(consumer edit\)$/)

    expect(errors, errors.join('\n')).toEqual([])
  })
})
