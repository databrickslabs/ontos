import type { TFunction } from 'i18next';
import type { ApiResponse } from '@/hooks/use-api';
import { serverErrorText } from './server-error-text';
import { lifecycleErrorText } from '@/lib/lifecycle-stages';

/** A workflow's reason, as `failed_execution_reasons` sends it. */
interface BlockedReason {
  workflow?: string | null;
  text: string;
  code?: string;
  params?: Record<string, unknown>;
}

const REASON_KEYS: Record<string, string> = {
  waiting_for_approval: 'workflow-gates:reasons.waitingForApproval',
  rule_entity_load_failed: 'workflow-gates:reasons.entityLoadFailed',
  rule_entity_not_found: 'workflow-gates:reasons.entityNotFound',
  rule_where_evaluation_failed: 'workflow-gates:reasons.whereEvaluationFailed',
};

/**
 * Codes of a contract update refused by its before_update gates
 * (`workflow-gates:updateGate.<key>`): a `fail_closed` gate that couldn't be
 * evaluated (`params.workflows`), a gate's tag change or the update's own
 * tags, which the gates checked, that couldn't be written.
 */
const UPDATE_GATE_ERROR_KEYS: Record<string, string> = {
  update_gate_error: 'error',
  update_gate_tag_write_failed: 'tagWriteFailed',
  update_gate_tag_list_write_failed: 'tagListWriteFailed',
};

/**
 * Codes of a creation or an update refused by a blocking gate (`create_blocked`,
 * `update_blocked`), with the gate's reasons in `params.reasons`.
 */
const GATE_BLOCKED_KEYS: Record<string, string> = {
  create_blocked: 'workflow-gates:createBlocked',
  update_blocked: 'workflow-gates:updateBlocked',
  publish_blocked: 'workflow-gates:publishBlocked',
};

/** Codes of the deprecation checks (`common:deprecation.errors.<code>`). */
const DEPRECATION_ERROR_CODES = new Set([
  'deprecation_reason_required',
  'sunset_date_in_past',
  'replacement_is_self',
  'replacement_not_found',
  'replacement_retired',
  'replacement_not_active',
  'replacement_deprecated',
  'replacement_deprecated_replaced',
  'replacement_leads_back',
]);

function reasonText(reason: BlockedReason, t: TFunction): string {
  let text = reason.text;
  if (reason.code === 'execution_status') {
    const status = String(reason.params?.status ?? '');
    text = t(`workflow-gates:reasons.status.${status}`, { defaultValue: reason.text });
  } else if (reason.code && REASON_KEYS[reason.code]) {
    text = t(REASON_KEYS[reason.code], { ...reason.params, defaultValue: reason.text });
  }
  return reason.workflow ? `${reason.workflow}: ${text}` : text;
}

/**
 * The error of a failed status change, in the user's language.
 *
 * When a before_status_change workflow blocks the change, the backend answers
 * `detail = {code: 'status_change_blocked', message, params}`: `params` has
 * the statuses and one reason per workflow, `{workflow, text}`, plus a `code`
 * and `params` for the reasons the app writes. Those are translated; a reason
 * an admin wrote (a Fail step's message) is shown as written. An update that
 * tries to change the status (`status_change_requires_transition`) and a status
 * that isn't a lifecycle one (`certified_is_not_a_status`, `invalid_status`)
 * are translated too, and so is a `fail_closed` gate that couldn't be evaluated
 * (`status_change_gate_error`), and so are the refusals of a contract update by
 * its before_update gates (`UPDATE_GATE_ERROR_KEYS`) and of a publication by its
 * before_publish gates (`publish_blocked`, `publish_gate_error`). Any other error is the
 * English `error` the API sent.
 *
 * A deprecation the details don't allow (no reason, a past sunset date, an
 * unusable replacement) is answered with one of `DEPRECATION_ERROR_CODES`
 * and translated from `common:deprecation.errors`.
 *
 * `statusNamespace` is the namespace whose `status.<status>` keys label the
 * entity's statuses (`data-products`, `data-contracts`).
 */
export function statusChangeErrorText(
  response: Pick<ApiResponse<unknown>, 'error' | 'errorCode' | 'errorParams'>,
  t: TFunction,
  statusNamespace: string,
): string {
  const error = response.error || '';
  const params = response.errorParams;
  // The lifecycle service's refusals (a group or stage the entity can't use,
  // an ambiguous named action)
  if (response.errorCode?.startsWith('lifecycle_')) return lifecycleErrorText(response, t);
  if (response.errorCode && DEPRECATION_ERROR_CODES.has(response.errorCode)) {
    return t(`common:deprecation.errors.${response.errorCode}`, {
      ...(params ?? {}),
      defaultValue: error,
    });
  }
  // Mandatory compliance fields missing: a publish, or re-activating a product or contract that is
  // still published (#731, #2157)
  if (response.errorCode === 'compliance_incomplete') {
    const key = params?.action === 'reactivate' ? 'complianceIncompleteReactivate' : 'complianceIncomplete';
    const scope = statusNamespace === 'data-contracts'
      ? 'data-contracts:detailsView'
      : 'data-products:details';
    return t(`${scope}.errors.${key}`, {
      missing: String(params?.missing ?? ''),
      defaultValue: error,
    });
  }
  const statusLabel = (status: unknown) =>
    t(`${statusNamespace}:status.${String(status ?? '')}`, { defaultValue: String(status ?? '') });
  // The lifecycle status checks of src.common.lifecycle_status
  if (response.errorCode === 'status_change_requires_transition' && params) {
    return t('workflow-gates:requiresTransition', {
      fromStatus: statusLabel(params.fromStatus),
      toStatus: statusLabel(params.toStatus),
      defaultValue: error,
    });
  }
  if (response.errorCode === 'certified_is_not_a_status') {
    return t('workflow-gates:certifiedIsNotAStatus', { defaultValue: error });
  }
  if (response.errorCode === 'invalid_status' && params) {
    const allowed = Array.isArray(params.allowed) ? params.allowed : [];
    return t('workflow-gates:invalidStatus', {
      status: String(params.status ?? ''),
      allowed: allowed.map(statusLabel).join(', '),
      defaultValue: error,
    });
  }
  // A certified product or contract is deprecated through a status change request
  if (response.errorCode === CERTIFIED_DEPRECATION_CODE) {
    return t('workflow-gates:certifiedDeprecationRequiresApproval', {
      name: String(params?.entityName ?? ''),
      defaultValue: error,
    });
  }
  // A decision on a certified deprecation that doesn't count as its approval
  if (response.errorCode === CERTIFIED_APPROVAL_REFUSED_CODE) {
    return t(`workflow-gates:certifiedApprovalRefused.${String(params?.reason ?? '')}`, {
      name: String(params?.entityName ?? ''),
      defaultValue: error,
    });
  }
  // A fail_closed gate that couldn't be evaluated (#1103)
  if (response.errorCode === 'status_change_gate_error' && params) {
    const workflows = Array.isArray(params.workflows) ? params.workflows.map(String) : [];
    return t(workflows.length ? 'workflow-gates:gateError' : 'workflow-gates:gateErrorUnnamed', {
      fromStatus: statusLabel(params.fromStatus),
      toStatus: statusLabel(params.toStatus),
      workflows: workflows.join(', '),
      defaultValue: error,
    });
  }
  // An update its before_update gates refused although they passed or ran
  const updateGateKey = UPDATE_GATE_ERROR_KEYS[response.errorCode ?? ''];
  if (updateGateKey) {
    const workflows = Array.isArray(params?.workflows) ? params.workflows.map(String) : [];
    const key = updateGateKey === 'error' && !workflows.length ? 'errorUnnamed' : updateGateKey;
    return t(`workflow-gates:updateGate.${key}`, {
      workflows: workflows.join(', '),
      defaultValue: error,
    });
  }
  // A creation or an update refused by its before_create / before_update gates (#1158), or a
  // publication its before_publish gates blocked (#996)
  const gateBlockedKey = GATE_BLOCKED_KEYS[response.errorCode ?? ''];
  if (gateBlockedKey && params) {
    const reasons = Array.isArray(params.reasons) ? (params.reasons as BlockedReason[]) : [];
    return t(gateBlockedKey, {
      reasons: reasons.length
        ? reasons.map(reason => reasonText(reason, t)).join('; ')
        : t('workflow-gates:reasons.validationFailed'),
      defaultValue: error,
    });
  }
  if (response.errorCode === 'publish_gate_error') {
    const workflows = Array.isArray(params?.workflows) ? params.workflows.map(String) : [];
    return t(workflows.length ? 'workflow-gates:publishGateError' : 'workflow-gates:publishGateErrorUnnamed', {
      workflows: workflows.join(', '),
      defaultValue: error,
    });
  }
  if (response.errorCode !== 'status_change_blocked' || !params) return error;
  const reasons = Array.isArray(params.reasons) ? (params.reasons as BlockedReason[]) : [];
  return t('workflow-gates:blocked', {
    fromStatus: statusLabel(params.fromStatus),
    toStatus: statusLabel(params.toStatus),
    reasons: reasons.length
      ? reasons.map(reason => reasonText(reason, t)).join('; ')
      : t('workflow-gates:reasons.validationFailed'),
    defaultValue: error,
  });
}

/**
 * The code of a direct deprecation refused because the entity is certified:
 * it needs an approved status change request (the certified guard).
 */
export const CERTIFIED_DEPRECATION_CODE = 'certified_deprecation_requires_approval';

/**
 * The code of a decision on a certified deprecation that doesn't count as its
 * approval; `params.reason` says why (no pending request, the requester's own...).
 */
export const CERTIFIED_APPROVAL_REFUSED_CODE = 'certified_deprecation_approval_refused';

/** Whether a failed status change can go through as a status change request instead. Pure. */
export function needsStatusChangeRequest(
  response: Pick<ApiResponse<unknown>, 'errorCode'>,
): boolean {
  return response.errorCode === CERTIFIED_DEPRECATION_CODE;
}

/** The `error` / `errorCode` / `errorParams` of a failed response's JSON body, as useApi gives them. */
export function apiErrorOf(
  body: unknown,
  fallback: string,
): Pick<ApiResponse<unknown>, 'error' | 'errorCode' | 'errorParams'> {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string') return { error: detail, errorCode: null, errorParams: null };
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const coded = detail as { code?: string; message?: string; params?: Record<string, unknown> };
    return {
      // The same app-wide translations useApi applies (serverErrorText), before the English message
      error: serverErrorText(body) ?? (coded.message || fallback),
      errorCode: coded.code ?? null,
      errorParams: coded.params && typeof coded.params === 'object' ? coded.params : null,
    };
  }
  return { error: fallback, errorCode: null, errorParams: null };
}
