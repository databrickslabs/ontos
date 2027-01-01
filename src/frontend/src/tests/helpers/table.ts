import { expect, type Locator, type Page } from '@playwright/test'

/**
 * The list table's row for ``name``, found through the table's name filter.
 *
 * List tables sort by name and show 10 rows per page, so with demo data (or any
 * app with more than a page of items) a newly created item can sit on a later
 * page. Filtering by its name puts the row on the first page whatever the data.
 */
export async function filteredRow(page: Page, name: string): Promise<Locator> {
  const filter = page.getByPlaceholder(/^filter /i)
  await expect(filter).toBeVisible()
  await filter.fill(name)
  return page.locator('table >> tbody >> tr', { hasText: name })
}
