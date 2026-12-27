import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '@/i18n/config';
import QualityRuleValidationPanel from './quality-rule-validation';

function mockApi(body: Record<string, unknown>) {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true, status: 200, headers: new Headers({ 'content-type': 'application/json' }), json: async () => body,
  })));
}

const rule = (over: Record<string, unknown>) => ({
  check_id: String(Math.random()), name: 'r', schema_object: 'orders', property: null, params: {}, ...over,
});

describe('QualityRuleValidationPanel rules DQX cannot run (#2235)', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('lists each rule with the reason of its code and its parameters', async () => {
    mockApi({
      unknown_rules: [], conflicts: [],
      not_executable: [
        rule({ name: 'sides', property: 'side', code: 'dqx_metric_legacy', params: { rule: 'enumValues' } }),
        rule({ name: 'notes', code: 'dqx_rule_text' }),
      ],
    });
    render(<QualityRuleValidationPanel contractId="k1" />);
    const items = await screen.findAllByTestId('quality-rule-not-executable');
    expect(items.map((item) => item.getAttribute('data-code'))).toEqual(['dqx_metric_legacy', 'dqx_rule_text']);
    expect(items[0].textContent).toBe(
      '"sides" (orders.side) does not run in DQX: the legacy name "enumValues" has no single metric; rewrite the rule with a metric and arguments.',
    );
    expect(items[1].textContent).toBe('"notes" (orders) does not run in DQX: a text rule describes a rule and has nothing to run.');
    expect(screen.queryByText('All rule names are known and no sources conflict.')).toBeNull();
  });

  it('names the code of a reason it has no text for', async () => {
    mockApi({ unknown_rules: [], conflicts: [], not_executable: [rule({ code: 'dqx_new_reason' })] });
    render(<QualityRuleValidationPanel contractId="k1" />);
    expect((await screen.findByTestId('quality-rule-not-executable')).textContent).toBe(
      '"r" (orders) does not run in DQX: reason dqx_new_reason.',
    );
  });

  it('is fine with a server that sends no list', async () => {
    mockApi({ unknown_rules: [], conflicts: [] });
    render(<QualityRuleValidationPanel contractId="k1" />);
    expect(await screen.findByText('All rule names are known and no sources conflict.')).toBeTruthy();
  });

  it('has a text for every code in all locales', () => {
    const codes = [
      'dqx_rule_text', 'dqx_rule_type_unsupported', 'dqx_level_contract', 'dqx_metric_missing',
      'dqx_metric_unknown', 'dqx_metric_legacy', 'dqx_metric_level', 'dqx_threshold_missing',
      'dqx_threshold_invalid', 'dqx_unit_unsupported', 'dqx_arguments_invalid', 'dqx_pattern_invalid',
      'dqx_sql_query_missing', 'dqx_sql_query_invalid', 'dqx_sql_query_unsafe',
      'dqx_custom_engine_unsupported', 'dqx_custom_implementation_invalid', 'dqx_rule_invalid', 'fallback',
    ];
    for (const lng of ['en', 'de', 'es', 'fr', 'it', 'ja', 'nl', 'pt']) {
      for (const code of codes) {
        expect(i18n.exists(`data-contracts:quality.validation.notExecutable.${code}`, { lng }), `${lng} ${code}`).toBe(true);
      }
      expect(i18n.exists('data-contracts:quality.validation.notExecutableRule', { lng }), lng).toBe(true);
    }
  });
});
