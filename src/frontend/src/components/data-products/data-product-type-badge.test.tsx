import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import i18n from '@/i18n/config';
import type { DataProductType } from '@/types/data-product-type';
import { DataProductTypeBadge } from './data-product-type-badge';

const type = (key: string, overrides: Partial<DataProductType> = {}): DataProductType => ({
  id: key,
  key,
  label: key,
  sort_order: 1,
  is_active: true,
  is_default: false,
  is_imported: false,
  is_seeded: false,
  has_seeded_label: false,
  usage_count: 0,
  ...overrides,
});

const TYPES = [
  type('source-aligned', {
    label: 'Source-Aligned',
    icon: 'database',
    is_seeded: true,
    has_seeded_label: true,
  }),
  type('golden-record', { label: 'Golden Record', color: 'emerald', description: 'Mastered data' }),
];

describe('DataProductTypeBadge', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('shows the type label in its colour, with its description as the tooltip', () => {
    render(<DataProductTypeBadge typeKey="golden-record" types={TYPES} />);
    const badge = screen.getByText('Golden Record');
    expect(badge.className).toContain('bg-emerald-100');
    expect(badge).toHaveAttribute('title', 'Mastered data');
  });

  it('shows the icon a built-in type names, and falls back to slate without a colour', () => {
    const { container } = render(<DataProductTypeBadge typeKey="source-aligned" types={TYPES} />);
    expect(screen.getByText('Source-Aligned').className).toContain('bg-slate-100');
    expect(container.querySelector('svg')).not.toBeNull();
  });

  it('translates a built-in label that an admin has not changed', async () => {
    await i18n.changeLanguage('de');
    render(<DataProductTypeBadge typeKey="source-aligned" types={TYPES} />);
    expect(screen.getByText(i18n.t('data-products:dataProductType.source-aligned'))).toBeInTheDocument();
  });

  it('shows no icon for a type without a known one', () => {
    const { container } = render(<DataProductTypeBadge typeKey="golden-record" types={TYPES} />);
    expect(container.querySelector('svg')).toBeNull();
  });

  it('shows the plain key when the type is not among the loaded types', () => {
    render(<DataProductTypeBadge typeKey="legacy-type" types={[]} />);
    expect(screen.getByText('legacy-type').className).not.toContain('bg-slate-100');
  });

  it('renders nothing without a type', () => {
    const { container } = render(<DataProductTypeBadge typeKey={undefined} types={TYPES} />);
    expect(container).toBeEmptyDOMElement();
  });
});
