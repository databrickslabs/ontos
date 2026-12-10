import { describe, it, expect } from 'vitest';
import { legacyLlmEndpoint } from './llm-endpoint';

describe('legacyLlmEndpoint', () => {
  it('accepts a three-part Unity Gateway model service', () => {
    expect(legacyLlmEndpoint('system.ai.claude-sonnet-4-5')).toEqual({
      legacy: false,
      suggestion: null,
    });
    expect(legacyLlmEndpoint(' main.genai.ask-ontos ')).toEqual({
      legacy: false,
      suggestion: null,
    });
  });

  it('says nothing for an empty value', () => {
    expect(legacyLlmEndpoint('  ')).toEqual({ legacy: false, suggestion: null });
  });

  it('suggests the system.ai service for a databricks-* endpoint', () => {
    expect(legacyLlmEndpoint('databricks-claude-sonnet-4-5')).toEqual({
      legacy: true,
      suggestion: 'system.ai.claude-sonnet-4-5',
    });
  });

  it('flags a custom endpoint without a suggestion', () => {
    expect(legacyLlmEndpoint('my-endpoint')).toEqual({ legacy: true, suggestion: null });
    expect(legacyLlmEndpoint('a.b')).toEqual({ legacy: true, suggestion: null });
    expect(legacyLlmEndpoint('databricks-')).toEqual({ legacy: true, suggestion: null });
  });
});
