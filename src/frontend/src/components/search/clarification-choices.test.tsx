import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n/config';
import type { Clarification } from '@/types/llm-search';
import { ClarificationChoices } from './clarification-choices';

const clarification: Clarification = {
  code: 'ambiguous_term',
  params: { term: 'revenue' },
  message: '"revenue" can mean more than one thing. Which one do you mean?',
  reply_field: 'clarification_reply',
  options: [
    {
      id: 'urn:fin#Revenue',
      label: 'Revenue',
      context: { collection: 'finance' },
      definition: 'Income from sales, net of returns',
      source: 'finance',
      reworded_query: 'What is revenue? (Revenue, finance)',
    },
    {
      id: 'urn:mkt#Revenue',
      label: 'Revenue',
      context: { collection: 'marketing' },
      definition: 'Booked value of signed deals',
      source: 'marketing',
      reworded_query: 'What is revenue? (Revenue, marketing)',
    },
  ],
};

describe('ClarificationChoices', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('shows each option with its context and definition as a choice', () => {
    render(<ClarificationChoices clarification={clarification} onChoose={() => {}} />);

    expect(screen.getByText('What do you mean by "revenue"?')).toBeInTheDocument();
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(2);
    expect(buttons[0]).toHaveTextContent('Collection: finance');
    expect(buttons[0]).toHaveTextContent('Income from sales, net of returns');
    expect(buttons[1]).toHaveTextContent('Collection: marketing');
  });

  it('sends the chosen option back', () => {
    const onChoose = vi.fn();
    render(<ClarificationChoices clarification={clarification} onChoose={onChoose} />);

    fireEvent.click(screen.getAllByRole('button')[1]);

    expect(onChoose).toHaveBeenCalledTimes(1);
    expect(onChoose).toHaveBeenCalledWith(clarification.options[1]);
  });

  it('cannot be answered twice', () => {
    const onChoose = vi.fn();
    render(<ClarificationChoices clarification={clarification} onChoose={onChoose} disabled />);

    screen.getAllByRole('button').forEach((b) => expect(b).toBeDisabled());
    fireEvent.click(screen.getAllByRole('button')[0]);
    expect(onChoose).not.toHaveBeenCalled();
  });

  it('is translated from the code in the user language', async () => {
    await i18n.changeLanguage('pt');
    render(<ClarificationChoices clarification={clarification} onChoose={() => {}} />);

    const heading = i18n.t('search:clarification.ambiguous_term', { term: 'revenue' });
    expect(screen.getByText(heading)).toBeInTheDocument();
    expect(screen.queryByText('What do you mean by "revenue"?')).not.toBeInTheDocument();
    expect(screen.getAllByRole('button')[0]).toHaveTextContent(
      `${i18n.t('search:clarification.context.collection')}: finance`,
    );
  });

  it('falls back to the English message for an unknown code', () => {
    render(
      <ClarificationChoices
        clarification={{ ...clarification, code: 'something_new' }}
        onChoose={() => {}}
      />,
    );
    expect(screen.getByText(clarification.message)).toBeInTheDocument();
  });
});
