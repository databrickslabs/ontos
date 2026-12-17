import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import type { TagSyncConfig } from '@/types/workflow-configurations';
import TagSyncConfigsField from './tag-sync-configs-field';
import { defaultUcDomainEntry, supportsUcDomainMapping } from './tag-sync-configs';

const domain: TagSyncConfig = {
  entity_type: 'data_domain', enabled: true,
  tag_key_format: 'ontos_data_domain_name', tag_value_format: '{DOMAIN.NAME}',
};

function renderField(value: TagSyncConfig[]) {
  const onChange = vi.fn();
  render(<TagSyncConfigsField value={value} onChange={onChange} entityTypes={['data_domain']} />);
  return onChange;
}

describe('TagSyncConfigsField Unity Catalog domain tags', () => {
  it('defaults the entry like the job YAML: a disabled data domain mapping', () => {
    expect(defaultUcDomainEntry()).toEqual({
      entity_type: 'data_domain', mapping: 'uc_domain_presence', enabled: false,
      tag_key_format: '', tag_value_format: '',
    });
    expect(supportsUcDomainMapping('data_domain')).toBe(true);
    expect(supportsUcDomainMapping('asset')).toBe(false);
  });

  it('shows the card off, with no key or value input, when the list has no entry', () => {
    const onChange = renderField([domain]);
    const card = screen.getByTestId('data-domain-uc-domain-card');

    expect(within(card).getByText('Unity Catalog domain tags')).toBeInTheDocument();
    expect(within(card).queryByRole('textbox')).not.toBeInTheDocument();
    expect(within(card).getByRole('switch')).not.toBeChecked();
    fireEvent.click(within(card).getByRole('switch'));

    expect(onChange).toHaveBeenCalledWith([domain, { ...defaultUcDomainEntry(), enabled: true }]);
  });

  it('keeps the main domain entry as the one the main card edits', () => {
    renderField([{ ...defaultUcDomainEntry(), enabled: true }, domain]);

    expect(screen.getByLabelText(/Tag Key Format/, { selector: '#data_domain-key-format' }))
      .toHaveValue('ontos_data_domain_name');
    expect(within(screen.getByTestId('data-domain-uc-domain-card')).getByRole('switch'))
      .toBeChecked();
  });
});
