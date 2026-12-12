import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import i18n from '@/i18n/config';
import AssetImportExportDialog, { ImportRowWarnings, importRowMessage } from './asset-import-export-dialog';

describe('ImportRowWarnings', () => {
  it('shows a saved row whose description was not written to Unity Catalog', () => {
    render(
      <ImportRowWarnings
        warnings={[{
          code: 'uc_description_permission_denied',
          message: 'english fallback',
          params: { object: 'main.sales.orders' },
        }]}
      />
    );
    expect(
      screen.getByText(/Unity Catalog refused to change the description of main.sales.orders/)
    ).toBeInTheDocument();
  });

  it('shows a row over the import write limit with the limit', () => {
    render(
      <ImportRowWarnings
        warnings={[{
          code: 'uc_description_import_write_limit',
          message: 'english fallback',
          params: { object: 'main.s.b', limit: 100 },
        }]}
      />
    );
    expect(screen.getByText(/limit of 100 rows tried/)).toHaveTextContent('main.s.b');
  });

  it('renders nothing without warnings', () => {
    const { container } = render(<ImportRowWarnings warnings={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('AssetImportExportDialog import help', () => {
  it('says an empty properties cell keeps the stored ones and {} clears them', async () => {
    render(<AssetImportExportDialog isOpen onOpenChange={() => {}} canImport />);
    await userEvent.click(screen.getByRole('tab', { name: /import/i }));
    expect(
      screen.getByText(/empty cell keeps the asset's stored properties; use \{\} to clear them/)
    ).toBeInTheDocument();
  });
});

describe('importRowMessage', () => {
  it('translates a row refused because its asset type is retired (#970)', async () => {
    await i18n.changeLanguage('de');
    try {
      const text = importRowMessage({
        message: "Asset type 'Legacy Business Term' is retired and cannot be used for new assets.",
        code: 'asset_type_retired',
        params: { name: 'Legacy Business Term' },
      }, i18n.t);
      expect(text).toBe(i18n.t('assets:errors.assetTypeRetired', { name: 'Legacy Business Term' }));
      expect(text).toContain('Legacy Business Term');
      expect(text).not.toContain('cannot be used for');
    } finally {
      await i18n.changeLanguage('en');
    }
  });

  it('shows any other message as sent, and the id of a saved row without one', () => {
    expect(importRowMessage({ message: "Unknown asset type: 'Foo'" }, i18n.t)).toBe("Unknown asset type: 'Foo'");
    expect(importRowMessage({ asset_id: 'a-1' }, i18n.t)).toBe('ID: a-1');
    expect(importRowMessage({}, i18n.t)).toBe('');
  });
});
