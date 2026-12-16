/**
 * A data contract's ODCS v3.2.0 contract-level context (RFC-0038):
 * read from the contract's `context` (string shorthand or object) into form
 * state, and back into the payload. Each verified statement and constraint
 * keeps the fields the form doesn't edit (id, tags, authoritativeDefinitions,
 * customProperties), since a save replaces the stored context as a whole.
 */

export type ContextVerifiedStatementState =
  { question: string; answer: string } & Record<string, unknown>
export type ContextConstraintState = { constraint: string } & Record<string, unknown>

export interface ContractContextState {
  instructions: string
  verifiedStatements: ContextVerifiedStatementState[]
  constraints: ContextConstraintState[]
}

export const EMPTY_CONTRACT_CONTEXT: ContractContextState = {
  instructions: '',
  verifiedStatements: [],
  constraints: [],
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

/** Form state for a contract's `context` as the API returns it. */
export function contextStateFrom(context: unknown): ContractContextState {
  if (!context) return EMPTY_CONTRACT_CONTEXT
  if (typeof context === 'string') return { ...EMPTY_CONTRACT_CONTEXT, instructions: context }
  if (!isObject(context)) return EMPTY_CONTRACT_CONTEXT
  const statements = Array.isArray(context.verifiedStatements) ? context.verifiedStatements : []
  const constraints = Array.isArray(context.constraints) ? context.constraints : []
  return {
    instructions: typeof context.instructions === 'string' ? context.instructions : '',
    verifiedStatements: statements.filter(isObject).map((s) => ({
      ...s,
      question: typeof s.question === 'string' ? s.question : '',
      answer: typeof s.answer === 'string' ? s.answer : '',
    })),
    constraints: constraints
      .map((c) => (typeof c === 'string' ? { constraint: c } : isObject(c)
        ? { ...c, constraint: typeof c.constraint === 'string' ? c.constraint : '' } : null))
      .filter((c): c is ContextConstraintState => !!c && !!c.constraint),
  }
}

/** The `context` to send, or undefined when nothing is filled in. */
export function contextPayloadFrom(
  state: ContractContextState): Record<string, unknown> | undefined {
  const instructions = state.instructions.trim()
  const verifiedStatements = state.verifiedStatements
    .filter((s) => s.question.trim())
    .map((s) => ({ ...s, question: s.question.trim(), answer: s.answer.trim() || undefined }))
  const constraints = state.constraints
    .filter((c) => c.constraint.trim())
    .map((c) => ({ ...c, constraint: c.constraint.trim() }))
  if (!instructions && !verifiedStatements.length && !constraints.length) return undefined
  return { instructions: instructions || undefined, verifiedStatements, constraints }
}

/**
 * The `context` of a save: {@link contextPayloadFrom}, or `{}` when the user
 * cleared every field of the context `stored` on the contract. The backend keeps
 * the stored context when an update has no `context`, and stores none for `{}`.
 */
export function contextPayloadForSave(
  state: ContractContextState, stored: unknown): Record<string, unknown> | undefined {
  const payload = contextPayloadFrom(state)
  if (payload !== undefined) return payload
  return contextPayloadFrom(contextStateFrom(stored)) !== undefined ? {} : undefined
}

/** Whether a contract's stored `context` has anything in it. */
export function hasContractContext(context: unknown): boolean {
  return contextPayloadFrom(contextStateFrom(context)) !== undefined
}
