import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import type { Clarification, ClarificationOption } from '@/types/llm-search';

interface ClarificationChoicesProps {
  clarification: Clarification;
  onChoose: (option: ClarificationOption) => void;
  /** True once the question was answered (or while a request is running). */
  disabled?: boolean;
  compact?: boolean;
}

/**
 * The options of a clarification as clickable choices (#2188): Ask Ontos found
 * more than one reading of a term and asks which one is meant. The heading is
 * translated from the backend's `code` and `params`; the option texts are data.
 */
export function ClarificationChoices({
  clarification,
  onChoose,
  disabled = false,
  compact = false,
}: ClarificationChoicesProps) {
  const { t } = useTranslation(['search']);
  const heading = t(`search:clarification.${clarification.code}`, {
    ...clarification.params,
    defaultValue: clarification.message,
  });

  return (
    <div className="space-y-2" data-testid="clarification-choices">
      <p className={compact ? 'text-sm font-medium' : 'font-medium'}>{heading}</p>
      <ul className="space-y-2" aria-label={heading}>
        {clarification.options.map((option) => (
          <li key={option.id}>
            <Button
              type="button"
              variant="outline"
              disabled={disabled}
              onClick={() => onChoose(option)}
              className="h-auto w-full justify-start whitespace-normal px-3 py-2 text-left"
            >
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className="font-medium break-words">{option.label}</span>
                {Object.entries(option.context).length > 0 && (
                  <span className="text-xs text-muted-foreground break-words">
                    {Object.entries(option.context)
                      .map(([key, value]) => {
                        const name = t(`search:clarification.context.${key}`, {
                          defaultValue: key,
                        });
                        return `${name}: ${value}`;
                      })
                      .join(' · ')}
                  </span>
                )}
                {option.definition && (
                  <span className="text-xs font-normal break-words">{option.definition}</span>
                )}
              </span>
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}
