import { useTranslation } from 'react-i18next';
import type { Capabilities } from './types';

export function TemplateSelector({
  value,
  templates,
  onChange,
}: {
  value?: string | null;
  templates: Capabilities['templates'];
  onChange: (id: string | undefined) => void;
}) {
  const { t } = useTranslation('publisher');
  const unavailable = !!value && !templates?.some((template) => template.id === value);
  return (
    <div className="space-y-2">
      <label className="block">
        {t('template')}{' '}
        <select
          className="border rounded p-2 bg-background"
          value={value || ''}
          disabled={!templates}
          onChange={(event) => onChange(event.target.value || undefined)}
        >
          <option value="">{t('noTemplate')}</option>
          {unavailable && (
            <option value={value!} disabled>
              {value}
            </option>
          )}
          {templates?.map((template) => (
            <option key={template.id} value={template.id}>
              {template.label || template.id}
            </option>
          ))}
        </select>
      </label>
      <p className="text-sm text-muted-foreground">{t('templateHelp')}</p>
      {!templates && <p role="status">{t('templatesUnavailable')}</p>}
      {unavailable && <p role="alert">{t('templateUnavailable', { id: value })}</p>}
    </div>
  );
}
