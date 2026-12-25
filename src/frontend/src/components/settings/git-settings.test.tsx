/**
 * Git settings with a volume that isn't mounted (#75): the working copy is
 * shown, and coded errors are shown in the user's language.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

const toast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));
vi.mock('@/stores/permissions-store', () => ({
  usePermissions: () => ({ hasPermission: () => true }),
}));

import i18n from '@/i18n/config';
import GitSettings from './git-settings';

function respond(routes: Record<string, { ok?: boolean; body: unknown }>) {
  globalThis.fetch = vi.fn(async (url: RequestInfo | URL) => {
    const route = routes[String(url)];
    if (!route) throw new Error(`unexpected fetch ${String(url)}`);
    return {
      ok: route.ok ?? true,
      json: async () => route.body,
    } as Response;
  }) as unknown as typeof fetch;
}

const settings = { body: { git_repo_url: 'https://example.com/gov.git', git_branch: 'main' } };

describe('GitSettings', () => {
  beforeEach(async () => {
    toast.mockReset();
    await i18n.changeLanguage('pt');
  });

  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('shows an invalid volume setting in the user\'s language', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: {
          clone_status: 'error',
          pending_changes_count: 0,
          changed_files: [],
          error_message: "The volume setting must be ...; got 'main.gov'",
          error_code: 'git_volume_invalid',
          error_params: { value: 'main.gov' },
        },
      },
    });

    render(<GitSettings />);

    expect(await screen.findByText(/A configuração de volume "main.gov" não indica um volume/))
      .toBeInTheDocument();
  });

  it('translates a clone refused while a leftover-rebase change is kept', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'not_cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/clone': {
        ok: false,
        body: {
          detail: {
            code: 'git_clone_leftover_rebase_kept',
            message: 'A change of an interrupted rebase is kept ...',
            params: { ref: 'stash@{0}' },
          },
        },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Clonar|Clone/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive',
      description: expect.stringContaining(
        'Uma alteração de um rebase interrompido está guardada na cópia de trabalho do Git em stash@{0}',
      ),
    })));
  });

  it('translates a coded clone error in the toast', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'not_cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/clone': {
        ok: false,
        body: {
          detail: {
            code: 'git_volume_invalid',
            message: "The volume setting must be ...; got 'x y'",
            params: { value: 'x y' },
          },
        },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Clonar|Clone/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive',
      description: expect.stringContaining('A configuração de volume "x y"'),
    })));
  });

  it('syncs all records and shows the counts', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/sync': {
        body: { written: 5, unchanged: 2, deleted: 1, errors: 0 },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Sincronizar tudo/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Sincronização concluída',
      description: '5 gravados, 2 inalterados, 1 órfãos excluídos, 0 com falha',
    })));
    expect(globalThis.fetch).toHaveBeenCalledWith('/api/settings/git/sync', { method: 'POST' });
  });

  it('says a sync with failed records finished with errors', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/sync': { body: { written: 1, unchanged: 0, deleted: 0, errors: 2 } },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Sincronizar tudo/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Sincronização concluída com erros', variant: 'destructive',
    })));
  });

  it('lists the failed records and the files left alone, translated', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/sync': {
        body: {
          written: 3, unchanged: 0, deleted: 0, errors: 3, unknown: 1,
          error_details: [
            { code: 'git_sync_read_failed', entity_type: 'DataDomain', file: 'config', entity_id: null },
            { code: 'git_sync_serialize_failed', entity_type: 'DataContract', file: 'contracts', entity_id: 'c2' },
            { code: 'delivery_git_filename_taken', entity_type: 'DataContract',
              file: 'contracts/orders-v1-0-0.yaml', entity_id: 'c1' },
          ],
          notices: [
            { code: 'git_sync_unknown_files_left',
              params: { count: 1, files: 'contracts/human-authored.yaml' } },
          ],
        },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Sincronizar tudo/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Sincronização concluída com erros', variant: 'destructive',
    })));
    const { description } = toast.mock.calls[0][0];
    render(<>{description}</>);
    const items = screen.getAllByRole('listitem').map((li) => li.textContent);
    expect(items).toEqual([
      'Não foi possível ler os registros de DataDomain; os arquivos em config/ ficam como estão.',
      'Não foi possível converter DataContract c2 em YAML; o arquivo em contracts/ fica como está.',
      'contracts/orders-v1-0-0.yaml já é usado por outro registro ou por um arquivo que o aplicativo não gravou; DataContract c1 não foi gravado.',
      '1 arquivo(s) sem registro não foram gravados pelo aplicativo e ficam como estão: contracts/human-authored.yaml',
    ]);
  });

  it('counts the items past the first five', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/sync': {
        body: {
          written: 0, unchanged: 0, deleted: 0, errors: 7,
          error_details: Array.from({ length: 7 }, (_, i) => ({
            code: 'delivery_git_write_failed', entity_type: 'DataDomain',
            file: `config/d${i}-domain.yaml`, entity_id: `d${i}`,
          })),
        },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Sincronizar tudo/ }));

    await waitFor(() => expect(toast).toHaveBeenCalled());
    render(<>{toast.mock.calls[0][0].description}</>);
    const items = screen.getAllByRole('listitem').map((li) => li.textContent);
    expect(items).toHaveLength(6);
    expect(items[5]).toBe('…e mais 2');
  });

  it('translates an unexpected Sync All failure', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/sync': {
        ok: false,
        body: { detail: { code: 'git_sync_failed', message: 'Sync All failed', params: {} } },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Sincronizar tudo/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive',
      description: expect.stringContaining('Sincronizar tudo falhou'),
    })));
  });

  it('disables Sync All until the repository is cloned', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'not_cloned', pending_changes_count: 0, changed_files: [] },
      },
    });

    render(<GitSettings />);

    expect(await screen.findByRole('button', { name: /Sincronizar tudo/ })).toBeDisabled();
  });

  it('translates a sync refused while another runs', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 0, changed_files: [] },
      },
      '/api/settings/git/sync': {
        ok: false,
        body: { detail: { code: 'git_sync_in_progress', message: 'A Sync All is already running', params: {} } },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /Sincronizar tudo/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive',
      description: expect.stringContaining('Já há uma sincronização em andamento'),
    })));
  });

  it('translates a push stopped on a conflict with the remote branch', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 1, changed_files: [] },
      },
      '/api/settings/git/push': {
        ok: false,
        body: {
          detail: {
            code: 'git_push_conflict',
            message: "The remote branch 'main' has changes that conflict ...",
            params: { branch: 'main', files: 'contracts/orders-v1-0-0.yaml', count: 1 },
          },
        },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /^(Enviar|Push)$/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive',
      description: expect.stringContaining(
        'O branch remoto main tem alterações que entram em conflito com as alterações locais em contracts/orders-v1-0-0.yaml',
      ),
    })));
  });

  it('translates a push refused because kept changes of a leftover rebase conflict', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: { clone_status: 'cloned', pending_changes_count: 1, changed_files: [] },
      },
      '/api/settings/git/push': {
        ok: false,
        body: {
          detail: {
            code: 'git_leftover_rebase_conflict',
            message: 'Changes written to the working copy during an interrupted rebase conflict ...',
            params: { branch: 'main', files: 'contracts/orders.yaml', count: 1, snapshot: 'abc123' },
          },
        },
      },
    });

    render(<GitSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /^(Enviar|Push)$/ }));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive',
      description: expect.stringContaining(
        'entram em conflito com main em contracts/orders.yaml. Nada foi enviado; as alterações ficam guardadas na cópia de trabalho e no commit de stash abc123',
      ),
    })));
  });

  it('shows the local working copy and a failed volume write', async () => {
    respond({
      '/api/settings': settings,
      '/api/settings/git/status': {
        body: {
          clone_status: 'cloned',
          pending_changes_count: 1,
          changed_files: [],
          volume_path: '/Volumes/main/gov/exports/git-export',
          working_copy_path: '/tmp/ontos/git-export/main.gov.exports',
          volume_sync_error_code: 'git_volume_sync_failed',
          volume_sync_error_params: { path: '/Volumes/main/gov/exports/git-export/orders.yaml' },
        },
      },
    });

    render(<GitSettings />);

    expect(await screen.findByText('/tmp/ontos/git-export/main.gov.exports')).toBeInTheDocument();
    expect(screen.getByText(/Cópia de trabalho/)).toBeInTheDocument();
    expect(screen.getByText('Exportação não gravada no volume')).toBeInTheDocument();
    expect(screen.getByText(
      /Não foi possível gravar \/Volumes\/main\/gov\/exports\/git-export\/orders.yaml no volume/,
    )).toBeInTheDocument();
  });
});
