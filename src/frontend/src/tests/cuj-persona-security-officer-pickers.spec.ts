import { test, expect, Page } from '@playwright/test'
import { loadDemoData } from './helpers/demo-data'

const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8000'

// ---------------------------------------------------------------------------
// The seeded Security Officer has access-policies Admin, so it authors access
// policies. The policy form scopes a policy to a project and to data domains, and
// the page reads /api/projects/summary (the project store) and /api/data-domains (the
// domain picker). The role now reads projects and data domains (Read-only), so its
// Access Policies page and the new policy form load with no 403 on either.
//
// Runs as the test personas: needs the backend's TEST_USER_TOKEN and the
// frontend's VITE_TEST_USER_TOKEN. Skips otherwise.
// ---------------------------------------------------------------------------

interface Persona { id: string; label: string; email: string }

// Reads the page makes that the Security Officer still may not do; they are not
// part of this change: the owner-team picker (GET /api/teams needs teams read) and
// the tag picker (GET /api/tags needs tags read), plus the app-wide settings and
// change-log reads.
const OTHER_403 = [/^\/api\/teams$/, /^\/api\/tags(\/.*)?$/, /^\/api\/settings$/, /^\/api\/change-log$/]
const isOther403 = (path: string) => OTHER_403.some((re) => re.test(path))
const PICKER_READS = ['/api/projects/summary', '/api/data-domains']

let persona: Persona | undefined

test.beforeAll(async ({ request }) => {
  await loadDemoData(request)
  const resp = await request.get(`${BACKEND_URL}/api/test/personas`)
  if (resp.ok()) {
    persona = ((await resp.json()).personas as Persona[]).find((p) => p.label === 'Security Officer')
  }
})

function watch(page: Page) {
  const errors: string[] = []
  const pickerCalls: string[] = []
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return
    const text = msg.text()
    // The browser logs every 4xx as a failed resource load; the response handler judges those
    if (/^Failed to load resource: the server responded with a status of 4\d\d/.test(text)) return
    const logged = text.match(/error response from (\S+) \( 403 \)/)
    if (logged && isOther403(new URL(logged[1], 'http://x').pathname)) return
    errors.push(`console: ${text}`)
  })
  page.on('response', (resp) => {
    if (!resp.url().includes('/api/')) return
    const path = new URL(resp.url()).pathname
    if (PICKER_READS.includes(path)) pickerCalls.push(`${resp.status()} ${path}`)
    if (resp.status() < 400) return
    if (resp.status() === 403 && resp.request().method() === 'GET' && isOther403(path)) return
    errors.push(`${resp.status()} ${resp.request().method()} ${resp.url()}`)
  })
  return { errors, pickerCalls }
}

test.describe('CUJ — Security Officer authors access policies', () => {
  test.afterEach(async ({ page }) => {
    await page.evaluate(() => localStorage.removeItem('ucapp.testPersonaId')).catch(() => {})
  })

  test('the new policy form loads its project and domain pickers with no failed call', async ({ page }) => {
    const { errors, pickerCalls } = watch(page)
    test.skip(!persona, 'Test personas are not enabled on this app (no TEST_USER_TOKEN / Security Officer persona)')
    await page.addInitScript((id) => localStorage.setItem('ucapp.testPersonaId', id), persona!.id)
    // Open the Access Policies page directly (not home), so every call watched is this page's
    await page.goto('/access-policies')
    const who = await page.evaluate(async () => (await fetch('/api/user/details')).json())
    test.skip(who.email !== persona!.email, 'The frontend has no test token (VITE_TEST_USER_TOKEN)')

    const perms = await page.evaluate(async () => (await fetch('/api/user/permissions')).json())
    expect(perms['access-policies']).toBe('Admin')
    expect(perms['projects']).toBe('Read-only')
    expect(perms['data-domains']).toBe('Read-only')

    await expect(page.getByRole('heading', { name: 'Access Policies' })).toBeVisible()
    await page.getByRole('button', { name: 'New Policy' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText('New Access Policy')).toBeVisible()

    // Project picker: "None" plus the projects the user is in (GET /api/user/projects)
    const mine = await page.evaluate(async () => (await fetch('/api/user/projects')).json())
    await dialog.getByRole('combobox', { name: 'Project' }).click()
    await expect(page.getByRole('option')).toHaveCount(1 + (mine.projects?.length ?? 0))
    await page.keyboard.press('Escape')

    // Domain picker: lists the domains
    await dialog.getByRole('combobox').filter({ hasText: 'Select domains' }).click()
    await expect(page.getByRole('option').first()).toBeVisible()
    await expect(page.getByText('No domains found')).toHaveCount(0)
    await page.keyboard.press('Escape')
    await page.waitForLoadState('networkidle')

    for (const path of PICKER_READS) {
      expect(pickerCalls, pickerCalls.join('\n')).toContain(`200 ${path}`)
    }
    expect(pickerCalls.filter((c) => !c.startsWith('2')), pickerCalls.join('\n')).toEqual([])
    expect(errors, errors.join('\n')).toEqual([])
  })
})
