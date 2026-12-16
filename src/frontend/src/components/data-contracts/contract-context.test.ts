/**
 * The wizard's contract context: read into form state and back, keeping the
 * fields of each item the form doesn't edit, since a save replaces the stored
 * context as a whole.
 */
import { describe, expect, it } from 'vitest'
import {
  contextPayloadForSave, contextPayloadFrom, contextStateFrom, EMPTY_CONTRACT_CONTEXT,
} from './contract-context'

const stored = {
  instructions: 'Use for churn only.',
  verifiedStatements: [{
    id: 'vs-1', question: 'Is it deduplicated?', answer: 'Yes', tags: ['dq'],
    authoritativeDefinitions: [{ url: 'https://x/def', type: 'businessDefinition' }],
    customProperties: [{ property: 'owner', value: 'dq-team' }],
  }],
  constraints: [{ id: 'c-1', constraint: 'Do not join to marketing_events.', tags: ['privacy'] }],
}

describe('contract context', () => {
  it('round-trips an unedited context with every item field', () => {
    expect(contextPayloadFrom(contextStateFrom(stored))).toEqual(stored)
  })

  it('keeps an item\'s metadata when its text is edited', () => {
    const state = contextStateFrom(stored)
    state.verifiedStatements[0] = { ...state.verifiedStatements[0], answer: ' Yes, by order id ' }
    state.constraints[0] = {
      ...state.constraints[0], constraint: 'Never join to marketing_events.' }

    const payload = contextPayloadFrom(state) as typeof stored

    expect(payload.verifiedStatements[0]).toEqual({
      ...stored.verifiedStatements[0], answer: 'Yes, by order id' })
    expect(payload.constraints[0]).toEqual({
      ...stored.constraints[0], constraint: 'Never join to marketing_events.' })
  })

  it('reads the string shorthand and string constraints', () => {
    expect(contextStateFrom('Use for churn only.')).toEqual({
      ...EMPTY_CONTRACT_CONTEXT, instructions: 'Use for churn only.' })
    expect(contextStateFrom({ constraints: ['No PII export.'] }).constraints)
      .toEqual([{ constraint: 'No PII export.' }])
  })

  it('sends nothing for an empty form, and leaves out blank items', () => {
    expect(contextPayloadFrom(EMPTY_CONTRACT_CONTEXT)).toBeUndefined()
    expect(contextPayloadFrom({
      instructions: ' ',
      verifiedStatements: [{ question: ' ', answer: 'x' }],
      constraints: [{ constraint: '' }],
    })).toBeUndefined()
    expect(contextPayloadFrom({
      ...EMPTY_CONTRACT_CONTEXT, constraints: [{ constraint: ' a ' }, { constraint: '' }] }))
      .toEqual({
        instructions: undefined, verifiedStatements: [], constraints: [{ constraint: 'a' }] })
  })

  it('sends {} when the user cleared a stored context, so the save removes it', () => {
    // The backend keeps the stored context when the update has no `context`
    expect(contextPayloadForSave(EMPTY_CONTRACT_CONTEXT, stored)).toEqual({})
    expect(contextPayloadForSave(
      { instructions: ' ', verifiedStatements: [], constraints: [] }, 'Use for churn only.'))
      .toEqual({})
  })

  it('sends nothing for an empty form when nothing was stored', () => {
    expect(contextPayloadForSave(EMPTY_CONTRACT_CONTEXT, undefined)).toBeUndefined()
    expect(contextPayloadForSave(EMPTY_CONTRACT_CONTEXT, {})).toBeUndefined()
    expect(contextPayloadForSave(
      EMPTY_CONTRACT_CONTEXT, { instructions: ' ', constraints: [] })).toBeUndefined()
  })

  it('sends the edited context as before', () => {
    expect(contextPayloadForSave(contextStateFrom(stored), stored)).toEqual(stored)
  })
})
