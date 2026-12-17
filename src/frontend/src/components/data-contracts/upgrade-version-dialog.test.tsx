/**
 * Tests for UpgradeVersionDialog (ODCS v3.2.0 upgrade flow).
 */
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderWithProviders } from '@/test/utils'
import UpgradeVersionDialog from './upgrade-version-dialog'
import i18n from '@/i18n/config'

const mockToast = vi.fn()
vi.mock('@/hooks/use-toast', () => ({
  default: () => ({ toast: mockToast }),
  useToast: () => ({ toast: mockToast }),
}))

describe('UpgradeVersionDialog', () => {
  beforeEach(() => {
    mockToast.mockReset()
    // Default: versions endpoint returns the supported list.
    global.fetch = vi.fn(async (url: any) => {
      if (String(url).includes('/meta/odcs-versions')) {
        return {
          ok: true,
          json: async () => ({
            supported: ['v3.2.0', 'v3.1.0', 'v3.0.2', 'v3.0.1'],
            latest: 'v3.2.0', default: 'v3.2.0',
          }),
        } as any
      }
      return { ok: true, json: async () => ({ id: 'new-id', version: '1.1.0' }) } as any
    }) as any
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('offers only newer versions as upgrade targets and posts the upgrade', async () => {
    const onSuccess = vi.fn()
    renderWithProviders(
      <UpgradeVersionDialog
        isOpen
        onOpenChange={() => {}}
        contractId="c1"
        contractName="cust"
        currentApiVersion="v3.1.0"
        onSuccess={onSuccess}
      />,
    )

    // Default target should be the latest available upgrade.
    await waitFor(() => expect(screen.getByText('v3.2.0')).toBeInTheDocument())

    const submit = screen.getByRole('button', { name: /Create Upgraded Draft/i })
    fireEvent.click(submit)

    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith('new-id'))

    const upgradeCall = (global.fetch as any).mock.calls.find((c: any[]) =>
      String(c[0]).endsWith('/data-contracts/c1/upgrade'),
    )
    expect(upgradeCall).toBeTruthy()
    const body = JSON.parse(upgradeCall[1].body)
    expect(body.targetApiVersion).toBe('v3.2.0')
    expect(body.versionBump).toBe('minor')
  })

  it('shows "already up to date" when on the latest version', async () => {
    renderWithProviders(
      <UpgradeVersionDialog
        isOpen
        onOpenChange={() => {}}
        contractId="c1"
        contractName="cust"
        currentApiVersion="v3.2.0"
        onSuccess={vi.fn()}
      />,
    )
    await waitFor(() => expect(screen.getByText(/Already up to date/i)).toBeInTheDocument())
    expect(screen.getByRole('button', { name: /Create Upgraded Draft/i })).toBeDisabled()
  })

  it('shows a coded refusal in the UI language', async () => {
    await i18n.changeLanguage('de')
    global.fetch = vi.fn(async (url: any) => {
      if (String(url).includes('/meta/odcs-versions')) {
        return { ok: true, json: async () => ({ supported: ['v3.2.0', 'v3.0.2'] }) } as any
      }
      return {
        ok: false, status: 400,
        json: async () => ({ detail: {
          code: 'odcs_upgrade_invalid', message: 'English text',
          params: { targetVersion: 'v3.2.0', count: 1, firstError: 'metric' },
        } }),
      } as any
    }) as any
    try {
      renderWithProviders(
        <UpgradeVersionDialog isOpen onOpenChange={() => {}} contractId="c1" contractName="cust"
          currentApiVersion="v3.0.2" onSuccess={vi.fn()} />,
      )
      expect(await screen.findByText('ODCS-Version aktualisieren')).toBeInTheDocument()
      const submit = await screen.findByRole('button', { name: 'Aktualisierten Entwurf erstellen' })
      await waitFor(() => expect(submit).toBeEnabled())
      fireEvent.click(submit)

      expect(await screen.findByText('Es wurde nichts erstellt: Die Aktualisierung auf ODCS v3.2.0 '
        + 'würde 1 Schemafehler hinzufügen, den das aktuelle Dokument des Vertrags nicht hat. '
        + 'Der Fehler: metric'))
        .toBeInTheDocument()
      expect(screen.queryByText('English text')).not.toBeInTheDocument()
    } finally {
      await i18n.changeLanguage('en')
    }
  })

  // An upgrade of a contract whose document already had schema errors succeeds
  // with a warning: the dialog says so before it opens the new draft
  describe('with a warning', () => {
    const warned = (url: any) => {
      if (String(url).includes('/meta/odcs-versions')) {
        return { ok: true, json: async () => ({ supported: ['v3.2.0', 'v3.1.0'] }) } as any
      }
      return { ok: true, json: async () => ({
        id: 'new-id', version: '1.1.0', upgradeWarnings: [{
          code: 'odcs_upgrade_preexisting_errors', message: 'English text',
          params: { targetVersion: 'v3.2.0', currentVersion: 'v3.1.0', count: 21,
            firstError: "At 'servers → 0': 'catalog' is a required property" },
        }, { code: 'some_future_warning', params: {} }] }) } as any
    }

    async function upgrade(onSuccess: () => void, onOpenChange: (open: boolean) => void) {
      global.fetch = vi.fn(async (url: any) => warned(url)) as any
      renderWithProviders(
        <UpgradeVersionDialog isOpen onOpenChange={onOpenChange} contractId="c1" contractName="cust"
          currentApiVersion="v3.1.0" onSuccess={onSuccess} />,
      )
      const submit = await screen.findByRole('button', { name: /Create Upgraded Draft/i })
      await waitFor(() => expect(submit).toBeEnabled())
      fireEvent.click(submit)
    }

    it('shows the warning in the UI language, then opens the draft', async () => {
      await i18n.changeLanguage('fr')
      try {
        const onSuccess = vi.fn()
        const onOpenChange = vi.fn()
        global.fetch = vi.fn(async (url: any) => warned(url)) as any
        renderWithProviders(
          <UpgradeVersionDialog isOpen onOpenChange={onOpenChange} contractId="c1"
            contractName="cust" currentApiVersion="v3.1.0" onSuccess={onSuccess} />,
        )
        const submit = await screen.findByRole('button', { name: 'Créer le brouillon mis à niveau' })
        await waitFor(() => expect(submit).toBeEnabled())
        fireEvent.click(submit)

        expect(await screen.findByText('Brouillon créé avec un avertissement')).toBeInTheDocument()
        expect(screen.getByText("Le contrat avait déjà 21 erreurs de schéma dans son document "
          + 'ODCS v3.1.0 ; le nouveau brouillon ODCS v3.2.0 les conserve. Corrigez-les dans le '
          + "brouillon. Première : At 'servers → 0': 'catalog' is a required property"))
          .toBeInTheDocument()
        expect(screen.queryByText('English text')).not.toBeInTheDocument()
        expect(onSuccess).not.toHaveBeenCalled()

        fireEvent.click(screen.getByRole('button', { name: 'Ouvrir le nouveau brouillon' }))
        expect(onSuccess).toHaveBeenCalledWith('new-id')
        expect(onOpenChange).toHaveBeenCalledWith(false)
      } finally {
        await i18n.changeLanguage('en')
      }
    })

    it('opens the draft when the dialog is closed on the warning', async () => {
      const onSuccess = vi.fn()
      await upgrade(onSuccess, vi.fn())
      expect(await screen.findByText('Draft created with a warning')).toBeInTheDocument()

      fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })

      await waitFor(() => expect(onSuccess).toHaveBeenCalledWith('new-id'))
    })
  })
})
