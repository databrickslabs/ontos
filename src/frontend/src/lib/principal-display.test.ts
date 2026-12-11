import { describe, it, expect } from 'vitest';

import { isEmail, mentionToken, principalInitials, principalLabel, samePrincipal } from './principal-display';

describe('principal-display', () => {
  it('builds initials from the name, else from the email local part', () => {
    expect(principalInitials({ name: 'Jane Doe' })).toBe('JD');
    expect(principalInitials({ name: 'Cher' })).toBe('C');
    expect(principalInitials({ email: 'max.mustermann@corp.com' })).toBe('MM');
    expect(principalInitials({})).toBe('?');
    // A name that is an email uses its local part, not the domain.
    expect(principalInitials({ name: 'jane.smith@company.com' })).toBe('JS');
  });

  it('labels a person by name, then email', () => {
    expect(principalLabel({ name: 'Jane', email: 'jane@corp.com' })).toBe('Jane');
    expect(principalLabel({ email: 'jane@corp.com' })).toBe('jane@corp.com');
    expect(principalLabel({ name: '  ' })).toBe('?');
  });

  it('recognises emails', () => {
    expect(isEmail('jane@corp.com')).toBe(true);
    expect(isEmail('jdoe')).toBe(false);
    expect(isEmail('data-engineers')).toBe(false);
    expect(isEmail(null)).toBe(false);
  });

  it('builds the canonical @-mention token', () => {
    expect(mentionToken(' jane@corp.com ')).toBe('@jane@corp.com');
  });

  it('matches principals case-insensitively', () => {
    expect(samePrincipal('Jane@Corp.com', 'jane@corp.com')).toBe(true);
    expect(samePrincipal('jane@corp.com', null)).toBe(false);
  });
});
