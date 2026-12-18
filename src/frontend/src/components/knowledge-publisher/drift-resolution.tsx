import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { sourceKey, type SourceRef } from './types';

export interface ResolutionRequest {
  field: string;
  action: 'keep_external' | 'restore' | 'adopt';
  target_source?: SourceRef;
  target_field?: string;
}
const targetFields: Record<SourceRef['entity_type'], string[]> = {
  asset: ['description'],
  ontology_concept: ['definition'],
  data_product: ['description.purpose', 'description.usage', 'description.limitations'],
  data_contract: ['description_purpose', 'description_usage', 'description_limitations'],
  data_domain: [],
};

/** Named inbound entity updates are separate from publication-only overrides. */
export function DriftResolution({
  field,
  sources,
  canWrite,
  canAdopt,
  onResolve,
}: {
  field: string;
  sources: SourceRef[];
  canWrite: boolean;
  canAdopt: boolean;
  onResolve: (payload: ResolutionRequest) => void;
}) {
  const { t } = useTranslation('publisher');
  const [targetKey, setTargetKey] = useState('');
  const [targetField, setTargetField] = useState('');
  const target = sources.find((source) => sourceKey(source) === targetKey);
  const choices = target ? targetFields[target.entity_type] || [] : [];
  const validTarget = !!target && choices.includes(targetField);
  return (
    <fieldset className="space-y-3 border rounded p-3" disabled={!canWrite}>
      <legend>{t('resolveField', { field })}</legend>
      <p>{t('adoptionHelp')}</p>
      <Button variant="outline" onClick={() => onResolve({ field, action: 'keep_external' })}>
        {t('resolutions.keep_external')}
      </Button>
      <Button variant="outline" onClick={() => onResolve({ field, action: 'restore' })}>
        {t('resolutions.restore')}
      </Button>
      <label className="block">
        {t('adoptionSource')}{' '}
        <select
          value={targetKey}
          onChange={(event) => {
            setTargetKey(event.target.value);
            setTargetField('');
          }}
        >
          <option value="">{t('chooseAdoptionSource')}</option>
          {sources.map((source) => (
            <option
              key={sourceKey(source)}
              value={sourceKey(source)}
              disabled={!targetFields[source.entity_type]?.length}
            >
              {t(`entities.${source.entity_type}`)} — {source.entity_id}
            </option>
          ))}
        </select>
      </label>
      <label className="block">
        {t('adoptionField')}{' '}
        <select
          value={targetField}
          disabled={!target}
          onChange={(event) => setTargetField(event.target.value)}
        >
          <option value="">{t('chooseAdoptionField')}</option>
          {choices.map((choice) => (
            <option key={choice} value={choice}>
              {choice}
            </option>
          ))}
        </select>
      </label>
      {!canAdopt && <p role="status">{t('adoptionUnavailable')}</p>}
      <Button
        variant="outline"
        disabled={!canAdopt || !validTarget}
        onClick={() => {
          if (target && validTarget)
            onResolve({ field, action: 'adopt', target_source: target, target_field: targetField });
        }}
      >
        {t('resolutions.adopt')}
      </Button>
    </fieldset>
  );
}
