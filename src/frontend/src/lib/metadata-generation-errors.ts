import type { TFunction } from 'i18next';

import type { ApiResponse } from '@/hooks/use-api';
import type { GenerationRunSummary } from '@/types/metadata-generation';

/**
 * A refused Metadata Generation request in the user's language
 * (``metadata-generation:errors.<code>``); the backend's English message is the
 * fallback for a code without a translation, and the text for an error without one.
 */
export function metagenApiErrorText(
  t: TFunction,
  res: Pick<ApiResponse<unknown>, 'error' | 'errorCode' | 'errorParams'>,
  fallback: string,
): string {
  const message = res.error || fallback;
  if (!res.errorCode) return message;
  return t(`metadata-generation:errors.${res.errorCode}`, {
    ...(res.errorParams ?? {}),
    defaultValue: message,
  }) as string;
}

/** Why a run failed (``metadata-generation:runErrors.<error_code>``), else its stored English text. */
export function metagenRunErrorText(
  t: TFunction,
  run: Pick<GenerationRunSummary, 'error' | 'error_code' | 'error_params'>,
): string | null {
  if (!run.error_code) return run.error ?? null;
  return t(`metadata-generation:runErrors.${run.error_code}`, {
    ...(run.error_params ?? {}),
    defaultValue: run.error ?? '',
  }) as string;
}

/** What an active run is doing (``metadata-generation:progress.<progress_code>``). */
export function metagenProgressText(
  t: TFunction,
  run: Pick<GenerationRunSummary, 'progress_message' | 'progress_code'>,
): string | null {
  if (!run.progress_code) return run.progress_message ?? null;
  return t(`metadata-generation:progress.${run.progress_code}`, {
    defaultValue: run.progress_message ?? '',
  }) as string;
}
