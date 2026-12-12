import { test, expect } from '@playwright/test'
import { loadDemoData } from './helpers/demo-data'

// Retail demo product "POS Transaction Stream v1": owner Carol Wu (Data Owner),
// team data-engineering, one imported ODPS team member.
const PRODUCT = '/data-products/00700001-0000-4000-8000-000000000001'

test.beforeAll(async ({ request }) => {
  await loadDemoData(request)
})

test.describe('Teams & Owners (#1829)', () => {
  test.beforeEach(async ({ page }) => {
    // Large view, so every Teams & Owners sub-section renders.
    await page.addInitScript(() => localStorage.setItem('data-product-view-mode', 'large'))
    await page.goto(PRODUCT)
  })

  test('shows the owners column in the info card and the panel after Description', async ({ page }) => {
    const column = page.getByTestId('entity-owners-column')
    // First page of the run: allow for a cold dev-server compile.
    await expect(column.getByRole('button', { name: /show details for carol wu/i })).toBeVisible({ timeout: 20_000 })

    const panel = page.getByTestId('teams-owners-panel')
    await expect(panel).toBeVisible()
    await expect(panel.getByRole('link', { name: 'data-engineering' })).toBeVisible()

    // Description comes right before Teams & Owners.
    const order = await page.locator('[data-section]').evaluateAll((els) => els.map((e) => e.getAttribute('data-section')))
    expect(order.indexOf('teams-owners')).toBe(order.indexOf('description') + 1)
  })

  test('peeks on hover and opens the card on click', async ({ page }) => {
    const trigger = page.getByTestId('entity-owners-column').getByRole('button', { name: /show details for carol wu/i })
    await trigger.hover()
    await expect(page.getByText('carol.wu@example.com').first()).toBeVisible()

    await trigger.click()
    const card = page.getByRole('dialog')
    await expect(card.getByRole('link', { name: /email/i })).toHaveAttribute('href', 'mailto:carol.wu@example.com')
    // The owners column offers contact and details only, no owner management.
    await expect(card.getByRole('button', { name: /remove owner/i })).toHaveCount(0)
  })

  test('opens the card with the keyboard', async ({ page }) => {
    const trigger = page.getByTestId('entity-owners-column').getByRole('button', { name: /show details for carol wu/i })
    await trigger.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('dialog').getByRole('button', { name: /copy email/i })).toBeVisible()
  })

  test('Send message opens Comments with the @-mention', async ({ page }) => {
    await page.getByTestId('entity-owners-column').getByRole('button', { name: /show details for carol wu/i }).click()
    await page.getByRole('dialog').getByRole('button', { name: /send message/i }).click()
    await expect(page.locator('textarea#comment')).toHaveValue(/@carol\.wu@example\.com/)
  })
})

// Domain "Finance" (owner Bob Martinez), asset customers_master (Alice Chen, Frank Lee) and an
// ODCS concept without owners. None of them has an owner team.
test.describe('Teams & Owners on Domain, Asset and Concept (#1830)', () => {
  const cases = [
    { name: 'domain', url: '/settings/data-domains/00000002-0000-4000-8000-000000000002', owner: /bob martinez/i },
    { name: 'asset', url: '/assets/02500001-0000-4000-8000-000000000001', owner: /alice chen/i },
    { name: 'concept', url: `/concepts/browser/${encodeURIComponent('http://odcs.bitol.io/ontology#ClassificationLevel')}`, owner: null },
  ];

  for (const c of cases) {
    test(`${c.name} shows the panel with owners only`, async ({ page }) => {
      await page.goto(c.url);
      const panel = page.getByTestId('teams-owners-panel');
      await expect(panel).toBeVisible({ timeout: 20_000 });
      await expect(panel.getByRole('heading', { name: 'Owners' })).toBeVisible();
      // No owner team on these entities, so no Team sub-section.
      await expect(panel.getByRole('heading', { name: 'Team' })).toHaveCount(0);
      // The admin persona can manage owners here.
      await expect(panel.getByRole('button', { name: /assign owner/i })).toBeVisible();
      if (c.owner) {
        await expect(panel.getByRole('button', { name: new RegExp(`show details for ${c.owner.source}`, 'i') })).toBeVisible();
      } else {
        await expect(panel.getByText('No owners assigned')).toBeVisible();
      }
    });
  }

  test('the owners column stacks under the fields when the card is narrow', async ({ page }) => {
    // The domain page renders inside Settings, so its info card is narrow even on a wide window.
    await page.setViewportSize({ width: 1100, height: 900 });
    await page.goto(cases[0].url);
    await expect(page.locator('[data-layout]').first()).toHaveAttribute('data-layout', 'stacked', { timeout: 20_000 });
  });
});
