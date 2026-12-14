/**
 * A schema-driven step's list or object setting is edited as JSON: the text
 * stays as typed while it isn't valid yet, and only a value of the right kind
 * is saved (an object setting used to show and save "[object Object]").
 */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import { JsonConfigField } from './workflow-designer';

vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

describe('JsonConfigField', () => {
  it('shows an object setting as JSON, not [object Object]', () => {
    render(<JsonConfigField kind="object" value={{ Accept: 'application/json' }} onChange={() => {}} />);
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toContain('"Accept": "application/json"');
  });

  it('keeps unfinished text and saves only once it parses to the right kind', () => {
    const onChange = vi.fn();
    render(<JsonConfigField kind="object" value={{}} onChange={onChange} />);
    const box = screen.getByRole('textbox') as HTMLTextAreaElement;

    fireEvent.change(box, { target: { value: '{"a":' } });
    expect(box.value).toBe('{"a":');
    expect(box).toHaveAttribute('aria-invalid', 'true');
    expect(onChange).not.toHaveBeenCalled();

    fireEvent.change(box, { target: { value: '[1, 2]' } });
    expect(onChange).not.toHaveBeenCalled();

    fireEvent.change(box, { target: { value: '{"a": 1}' } });
    expect(onChange).toHaveBeenCalledWith({ a: 1 });
    expect(box).not.toHaveAttribute('aria-invalid');
  });

  it('saves a list only for a list setting', () => {
    const onChange = vi.fn();
    render(<JsonConfigField kind="array" value={undefined} onChange={onChange} />);
    const box = screen.getByRole('textbox') as HTMLTextAreaElement;
    expect(box.value).toBe('[]');
    fireEvent.change(box, { target: { value: '{"a": 1}' } });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.change(box, { target: { value: '["x"]' } });
    expect(onChange).toHaveBeenCalledWith(['x']);
  });
});
