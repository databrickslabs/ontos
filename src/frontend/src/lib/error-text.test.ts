import { describe, expect, it } from 'vitest';

import { detailText, errorText } from './error-text';

describe('errorText', () => {
  it('shows an Error by its message, without the "Error: " prefix', () => {
    expect(errorText(new Error('Preview failed'))).toBe('Preview failed');
    expect(errorText(new TypeError(''))).toBe('TypeError');
  });

  it('shows strings as they are and server bodies by their detail or message', () => {
    expect(errorText('Not found')).toBe('Not found');
    expect(errorText({ detail: 'Run is gone' })).toBe('Run is gone');
    expect(errorText({ detail: { code: 'run_locked', message: 'Run is locked' } })).toBe('Run is locked');
    expect(errorText({ detail: [{ loc: ['body', 'name'], msg: 'field required' }] })).toBe('body → name: field required');
    expect(errorText({ message: 'Bad request' })).toBe('Bad request');
  });

  it('shows other values as shortened JSON, never as [object Object]', () => {
    expect(errorText({ code: 409 })).toBe('{"code":409}');
    expect(errorText({ blob: 'x'.repeat(500) }).length).toBe(201);
    expect(errorText(42)).toBe('42');
    expect(errorText(null)).toBe('null');
  });
});

describe('detailText', () => {
  it('is null when there is no detail to show', () => {
    expect(detailText(undefined)).toBeNull();
    expect(detailText('')).toBeNull();
    expect(detailText([])).toBeNull();
    expect(detailText({ code: 'x' })).toBeNull();
  });
});
