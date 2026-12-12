import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

import ConceptLink from './concept-link';

describe('ConceptLink', () => {
  it('links to the concept page for the IRI', () => {
    render(<MemoryRouter><ConceptLink iri="urn:glossary:g/email" label="Email" /></MemoryRouter>);
    expect(screen.getByRole('link', { name: 'Email' })).toHaveAttribute(
      'href',
      '/concepts/browser/urn%3Aglossary%3Ag%2Femail',
    );
  });

  it('shows plain text when there is no IRI', () => {
    render(<MemoryRouter><ConceptLink iri="" label="Orphan" /></MemoryRouter>);
    expect(screen.getByText('Orphan')).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });
});
