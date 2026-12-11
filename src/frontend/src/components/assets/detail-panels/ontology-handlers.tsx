import { useTranslation } from 'react-i18next';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Label } from '@/components/ui/label';
import type { AssetRead } from '@/types/asset';
import type { AssetDetailHandler } from './registry';

// Panels of asset types whose properties come from the ontology form (asset-form-dialog)

function BusinessTermPanel({ asset }: { asset: AssetRead }) {
  const { t } = useTranslation('assets');
  const p = asset.properties ?? {};
  if (!p.definition && !p.synonyms && !p.examples) return null;
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-base">{t('detail.businessDefinition')}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {p.definition && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('detail.definition')}</Label>
            <p className="text-sm mt-1">{p.definition}</p>
          </div>
        )}
        {p.synonyms && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('detail.synonyms')}</Label>
            <div className="flex flex-wrap gap-1 mt-1">
              {String(p.synonyms).split(',').map((s) => (
                <Badge key={s.trim()} variant="secondary" className="text-xs">{s.trim()}</Badge>
              ))}
            </div>
          </div>
        )}
        {p.examples && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('detail.examples')}</Label>
            <p className="text-sm mt-1 text-muted-foreground">{p.examples}</p>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function LogicalEntityPanel({ asset }: { asset: AssetRead }) {
  const { t } = useTranslation(['assets', 'common']);
  const p = asset.properties ?? {};
  if (!p.entityDomain && !p.entitySupertype) return null;
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-base">{t('assets:detail.logicalModel')}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {p.entityDomain && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('common:labels.domain')}</Label>
            <p className="text-sm mt-1">{p.entityDomain}</p>
          </div>
        )}
        {p.entitySupertype && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('assets:detail.supertype')}</Label>
            <p className="text-sm mt-1">{p.entitySupertype}</p>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function PolicyPanel({ asset }: { asset: AssetRead }) {
  const { t } = useTranslation('assets');
  const p = asset.properties ?? {};
  if (!p.policyType && !p.enforcementLevel && !p.policyContent) return null;
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-base">{t('detail.policyDetails')}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {p.policyType && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('detail.policyType')}</Label>
            <Badge variant="outline" className="ml-2">{p.policyType}</Badge>
          </div>
        )}
        {p.enforcementLevel && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('detail.enforcement')}</Label>
            <Badge variant="outline" className="ml-2">{p.enforcementLevel}</Badge>
          </div>
        )}
        {p.policyContent && (
          <div>
            <Label className="text-xs text-muted-foreground">{t('detail.content')}</Label>
            <p className="text-sm mt-1 whitespace-pre-wrap">{p.policyContent}</p>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

export const businessTermHandler: AssetDetailHandler = {
  claims: ['definition', 'synonyms', 'examples'],
  panels: ({ asset }) => [{ id: 'business-definition', node: <BusinessTermPanel asset={asset} /> }],
};

export const logicalEntityHandler: AssetDetailHandler = {
  claims: ['entityDomain', 'entitySupertype'],
  panels: ({ asset }) => [{ id: 'logical-model', node: <LogicalEntityPanel asset={asset} /> }],
};

export const policyHandler: AssetDetailHandler = {
  claims: ['policyType', 'enforcementLevel', 'policyContent'],
  panels: ({ asset }) => [{ id: 'policy-details', node: <PolicyPanel asset={asset} /> }],
};
