/**
 * A publication refused by its before_publish gates (#996) is shown in the
 * user's language from the code the API sends: the gates' reasons (an
 * approval still open), and a fail_closed gate that couldn't be evaluated.
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { apiErrorOf, statusChangeErrorText } from './status-change-error';
import { ALL_TRIGGER_TYPES, SUPPORTED_TRIGGER_ENTITY_MAP } from './workflow-labels';

const refused = (code: string, params: Record<string, unknown>, message = 'Publishing blocked') =>
  apiErrorOf({ detail: { code, message, params } }, 'Publish failed');

describe('statusChangeErrorText for publish gates', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('lists the gates still waiting for approval', () => {
    expect(statusChangeErrorText(refused('publish_blocked', {
      reasons: [{ workflow: 'BCBS 239', text: 'waiting for approval (CRO)', code: 'waiting_for_approval', params: { step: 'CRO' } }],
    }), i18n.t, 'data-products')).toBe(
      'The publication was blocked by a workflow: BCBS 239: waiting for approval (CRO)',
    );
  });

  it('shows an admin-written reason as written, in the user language around it', async () => {
    await i18n.changeLanguage('de');
    expect(statusChangeErrorText(refused('publish_blocked', {
      reasons: [{ workflow: 'PHI check', text: 'PHI is not de-identified' }],
    }), i18n.t, 'data-products')).toBe(
      'Die Veröffentlichung wurde durch einen Workflow blockiert: PHI check: PHI is not de-identified',
    );
  });

  it('names the fail_closed gates that could not be evaluated', async () => {
    await i18n.changeLanguage('pt');
    expect(statusChangeErrorText(
      refused('publish_gate_error', { workflows: ['IRB gate'] }), i18n.t, 'data-contracts',
    )).toBe(
      'A publicação foi recusada: não foi possível avaliar o gate de workflow IRB gate. '
      + 'Peça a um administrador que verifique o workflow.',
    );
    expect(statusChangeErrorText(
      refused('publish_gate_error', { workflows: [] }), i18n.t, 'data-contracts',
    )).toContain('não foi possível avaliar um gate de workflow');
  });

  it('keeps any other error as sent', () => {
    expect(statusChangeErrorText(
      { error: 'Product must be active to publish', errorCode: null, errorParams: null },
      i18n.t, 'data-products',
    )).toBe('Product must be active to publish');
  });
});

describe('before_publish trigger', () => {
  it('is offered for products and contracts', () => {
    expect(ALL_TRIGGER_TYPES).toContain('before_publish');
    expect(SUPPORTED_TRIGGER_ENTITY_MAP.before_publish).toEqual(['data_contract', 'data_product']);
  });

  it('has a name in every language', async () => {
    for (const lang of ['en', 'de', 'es', 'fr', 'it', 'ja', 'nl', 'pt']) {
      await i18n.changeLanguage(lang);
      const name = i18n.t('common:workflows.triggerTypes.before_publish');
      expect(name, lang).not.toBe('workflows.triggerTypes.before_publish');
      expect(i18n.t('workflows:designer.triggerConfig.publishGate.failClosed'), lang)
        .not.toContain('triggerConfig');
    }
    await i18n.changeLanguage('en');
  });
});

describe('a before_publish gate that would publish', () => {
  it('is explained when saving the gate', async () => {
    const { workflowValidationIssueText } = await import('@/components/workflows/step-config-checks');
    const issue = {
      code: 'publish_gate_step_not_allowed',
      message: "Step 'pub': a before_publish gate can't publish",
      params: { step: 'pub', action: 'publish' },
    };
    expect(workflowValidationIssueText(issue, i18n.t)).toBe(
      'Step "pub": a before publish gate can\'t publish or unpublish, since the publication '
      + "would wait for the gate's own run. Remove the step, or move it to an on publish workflow.",
    );
  });
});
