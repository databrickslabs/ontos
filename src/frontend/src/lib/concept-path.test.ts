import { describe, it, expect } from 'vitest';
import { conceptDetailPath, conceptDisplayLabel } from './concept-path';

describe('concept-path', () => {
  it('builds the concept browser route with the IRI as one encoded segment', () => {
    expect(conceptDetailPath('urn:glossary:sales/customer-email')).toBe(
      '/concepts/browser/urn%3Aglossary%3Asales%2Fcustomer-email',
    );
    expect(conceptDetailPath('http://example.com/ont#Customer')).toBe(
      '/concepts/browser/http%3A%2F%2Fexample.com%2Font%23Customer',
    );
  });

  it('uses the stored label unless it is missing or an IRI', () => {
    expect(conceptDisplayLabel('http://x/ont#Customer', 'Customer Party')).toBe('Customer Party');
    expect(conceptDisplayLabel('http://x/ont#Customer', 'http://x/ont#Customer')).toBe('Customer');
    expect(conceptDisplayLabel('urn:glossary:g/email', 'urn:glossary:g/email')).toBe('email');
    expect(conceptDisplayLabel('urn:glossary:g/email')).toBe('email');
  });
});
