import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n/config';
import { TemplateSelector } from './template-selector';

describe('administrator template selection', () => {
  it('offers only server IDs, uses optional labels, and removes a selection', () => {
    const onChange = vi.fn();
    render(
      <TemplateSelector
        value="inventory"
        templates={[{ id: 'inventory', label: 'Inventory overview' }, { id: 'operations' }]}
        onChange={onChange}
      />
    );
    const select = screen.getByLabelText('Publication template');
    expect(screen.getByRole('option', { name: 'Inventory overview' })).toHaveValue('inventory');
    expect(screen.getByRole('option', { name: 'operations' })).toHaveValue('operations');
    fireEvent.change(select, { target: { value: '' } });
    expect(onChange).toHaveBeenCalledWith(undefined);
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });
  it('keeps a removed template visible for explicit correction instead of silently changing it', () => {
    render(<TemplateSelector value="removed" templates={[]} onChange={vi.fn()} />);
    expect(screen.getByLabelText('Publication template')).toHaveValue('removed');
    expect(screen.getByRole('option', { name: 'removed' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('Template removed is unavailable');
    expect(screen.getByLabelText('Publication template')).toBeEnabled();
  });
  it('disables selection when the capability response has not supplied templates', () => {
    render(<TemplateSelector templates={undefined} onChange={vi.fn()} />);
    expect(screen.getByLabelText('Publication template')).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent(
      'The server has not supplied available templates'
    );
  });
  it.each(['en', 'de', 'es', 'fr', 'it', 'nl', 'pt', 'ja'])(
    'renders translated labels and interpolation in %s',
    async (lng) => {
      await i18n.changeLanguage(lng);
      render(<TemplateSelector value="missing" templates={[]} onChange={vi.fn()} />);
      expect(screen.getByLabelText(i18n.t('publisher:template'))).toHaveValue('missing');
      expect(screen.getByRole('alert')).toHaveTextContent(
        i18n.t('publisher:templateUnavailable', { id: 'missing' })
      );
      expect(screen.getByRole('alert').textContent).not.toMatch(/\{\{|templateUnavailable/);
      await i18n.changeLanguage('en');
    }
  );
});
