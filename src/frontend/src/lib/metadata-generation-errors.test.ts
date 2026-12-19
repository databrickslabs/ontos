/**
 * Metadata Generation errors in the user's language: refusals by code, a run's
 * stored error and progress codes, and the English text where there's no code.
 */
import { afterEach, describe, expect, it } from 'vitest';
import i18n from '@/i18n/config';
import { metagenApiErrorText, metagenProgressText, metagenRunErrorText } from './metadata-generation-errors';

const t = i18n.t.bind(i18n);
const LOCALES = ['en', 'de', 'es', 'fr', 'it', 'ja', 'nl', 'pt'];

// Every code the backend sends (metadata_generation_manager.py)
const API_CODES = [
  'metadata_generation_active_run_limit',
  'metadata_generation_invalid_selection',
  'metadata_generation_llm_disabled',
  'metadata_generation_jobs_unavailable',
  'metadata_generation_job_not_enabled',
  'metadata_generation_overlapping_run',
  'metadata_generation_overlapping_own_run',
  'metadata_generation_object_not_accessible',
  'metadata_generation_no_readable_tables',
  'metadata_generation_too_many_tables',
  'metadata_generation_selection_too_large',
  'metadata_generation_run_finished',
  'metadata_generation_run_ingesting',
  'metadata_generation_run_active',
  'metadata_generation_run_in_review',
];
const RUN_ERROR_CODES = ['job_launch_failed', 'job_never_started', 'job_status_unavailable', 'job_ended', 'results_unreadable'];
const PROGRESS_CODES = ['generating', 'loading', 'retrying_load'];

describe('metadata generation errors', () => {
  afterEach(() => {
    void i18n.changeLanguage('en');
  });

  it('has every code in every locale', () => {
    const keys = [
      ...API_CODES.map((c) => `errors.${c}`),
      ...RUN_ERROR_CODES.map((c) => `runErrors.${c}`),
      ...PROGRESS_CODES.map((c) => `progress.${c}`),
      'list.jobNotInstalled',
    ];
    for (const lng of LOCALES) {
      for (const key of keys) {
        expect(i18n.exists(`metadata-generation:${key}`, { lng }), `${lng} ${key}`).toBe(true);
      }
    }
  });

  it('translates a refusal with its parameters', async () => {
    await i18n.changeLanguage('de');
    const text = metagenApiErrorText(t, {
      error: "You can't read secret.hr.salaries in Unity Catalog, or it doesn't exist.",
      errorCode: 'metadata_generation_object_not_accessible',
      errorParams: { fqn: 'secret.hr.salaries', type: 'table' },
    }, 'fallback');
    expect(text).toBe('Sie können secret.hr.salaries in Unity Catalog nicht lesen, oder es existiert nicht.');
  });

  it('shows the English text for an unknown code, and the fallback without any text', () => {
    expect(metagenApiErrorText(t, { error: 'Something new', errorCode: 'metadata_generation_new' }, 'x')).toBe('Something new');
    expect(metagenApiErrorText(t, { error: null }, 'Failed to start')).toBe('Failed to start');
  });

  it("translates a run's error and progress, else keeps the stored text", async () => {
    await i18n.changeLanguage('fr');
    expect(metagenRunErrorText(t, { error: 'Background job ended with TIMEDOUT', error_code: 'job_ended', error_params: { state: 'TIMEDOUT' } }))
      .toBe("La tâche d'arrière-plan s'est terminée avec TIMEDOUT.");
    expect(metagenProgressText(t, { progress_message: 'Generating descriptions', progress_code: 'generating' }))
      .toBe('Génération des descriptions');
    expect(metagenRunErrorText(t, { error: 'Legacy text', error_code: null })).toBe('Legacy text');
    expect(metagenProgressText(t, { progress_message: null, progress_code: null })).toBeNull();
  });
});
