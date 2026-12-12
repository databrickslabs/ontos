import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import EntityInfoDialog from '@/components/metadata/entity-info-dialog';
import { Badge } from '@/components/ui/badge';
import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';
import type { DataDomain } from '@/types/data-domain';
import type { EntitySemanticLink } from '@/types/semantic-link';
import {
  buildDomainHeaderModel,
  canOpenDomainDetails,
  countActiveContractsInDomain,
  countProductsInDomain,
  type DomainHeaderModel,
} from '@/lib/domain-info';

interface DomainInfoDialogProps {
  domainId: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Filters the Marketplace to this domain's products (the products count) */
  onShowProducts?: (domainId: string) => void;
}

interface TeamLite { id: string; name: string }

// A list endpoint answers with an array or an envelope; a failed read counts as empty.
async function readList<T>(url: string, keys: string[] = []): Promise<T[]> {
  try {
    const resp = await fetch(url);
    if (!resp.ok) return [];
    const data = await resp.json();
    if (Array.isArray(data)) return data as T[];
    for (const key of keys) {
      if (Array.isArray(data?.[key])) return data[key] as T[];
    }
    return [];
  } catch {
    return [];
  }
}

async function readOne<T>(url: string): Promise<T | null> {
  try {
    const resp = await fetch(url);
    return resp.ok ? ((await resp.json()) as T) : null;
  } catch {
    return null;
  }
}

/**
 * The domain info dialog for consumers: the domain header (description, hierarchy,
 * teams, tags, linked concepts and entity counts) above the rendered domain metadata.
 * Everything it reads is readable by the Data Consumer role; concepts need semantic
 * models read and counts only include products the Marketplace shows.
 */
export default function DomainInfoDialog({ domainId, open, onOpenChange, onShowProducts }: DomainInfoDialogProps) {
  const { t } = useTranslation(['home', 'common']);
  const navigate = useNavigate();
  const { hasPermission } = usePermissions();
  const [domain, setDomain] = useState<DataDomain | null>(null);
  const [model, setModel] = useState<DomainHeaderModel | null>(null);
  const [concepts, setConcepts] = useState<EntitySemanticLink[]>([]);
  // The domain whose data has arrived: until it matches the open domain, the header shows a loading line
  const [loadedFor, setLoadedFor] = useState<string | null>(null);
  const loading = open && !!domainId && loadedFor !== domainId;

  const canReadConcepts = hasPermission('semantic-models', FeatureAccessLevel.READ_ONLY);
  const canGoToDetails = canOpenDomainDetails(hasPermission);

  useEffect(() => {
    if (!open || !domainId) return;
    let cancelled = false;
    (async () => {
      const [detail, teams, published, contracts, assetPage, links] = await Promise.all([
        readOne<DataDomain>(`/api/data-domains/${domainId}`),
        readList<TeamLite>(`/api/teams?domain_id=${domainId}`),
        readList<Record<string, unknown>>('/api/data-products/published', ['products', 'items']),
        readList<Record<string, unknown>>(`/api/data-contracts?domain_id=${domainId}`, ['contracts', 'items']),
        // One row is enough: the page envelope carries the total, so no cap at the page size
        readOne<{ total?: number }>(`/api/assets?domain_id=${domainId}&limit=1`),
        canReadConcepts
          ? readList<EntitySemanticLink>(`/api/semantic-links/entity/data_domain/${domainId}`)
          : Promise.resolve([] as EntitySemanticLink[]),
      ]);
      if (cancelled) return;
      let ownerTeamName: string | null = null;
      if (detail?.owner_team_id) {
        ownerTeamName = teams.find((tm) => tm.id === detail.owner_team_id)?.name
          ?? (await readOne<TeamLite>(`/api/teams/${detail.owner_team_id}`))?.name
          ?? null;
      }
      if (cancelled) return;
      setDomain(detail);
      setConcepts(links);
      setModel(detail ? buildDomainHeaderModel(detail, {
        teamNames: teams.map((tm) => tm.name),
        ownerTeamName,
        counts: {
          products: countProductsInDomain(domainId, published as never[]),
          contracts: countActiveContractsInDomain(domainId, contracts as never[]),
          assets: assetPage?.total ?? 0,
        },
      }) : null);
      setLoadedFor(domainId);
    })();
    return () => { cancelled = true; };
  }, [open, domainId, canReadConcepts]);

  const header = (
    <div className="w-full space-y-3 text-sm" data-testid="domain-info-header">
      {loading ? (
        <div className="text-muted-foreground">{t('marketplace.domainInfo.loading')}</div>
      ) : !model ? (
        <div className="text-muted-foreground">{t('marketplace.domainInfo.unavailable')}</div>
      ) : (
        <>
          {model.description && <p className="text-muted-foreground">{model.description}</p>}
          <dl className="grid grid-cols-[auto,1fr] gap-x-4 gap-y-1">
            {model.parent && (
              <>
                <dt className="text-muted-foreground">{t('marketplace.domainInfo.parentDomain')}</dt>
                <dd>{model.parent.name}</dd>
              </>
            )}
            {model.children.length > 0 && (
              <>
                <dt className="text-muted-foreground">{t('marketplace.domainInfo.subDomains')}</dt>
                <dd>{model.children.map((c) => c.name).join(', ')}</dd>
              </>
            )}
            {model.ownerTeamName && (
              <>
                <dt className="text-muted-foreground">{t('marketplace.domainInfo.ownerTeam')}</dt>
                <dd>{model.ownerTeamName}</dd>
              </>
            )}
            {model.teamNames.length > 0 && (
              <>
                <dt className="text-muted-foreground">{t('marketplace.domainInfo.teams')}</dt>
                <dd>{model.teamNames.join(', ')}</dd>
              </>
            )}
          </dl>
          {model.tags.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {model.tags.map((tag) => <Badge key={tag} variant="outline">{tag}</Badge>)}
            </div>
          )}
          {canReadConcepts && concepts.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {concepts.map((c) => <Badge key={c.id} variant="secondary">{c.label || c.iri}</Badge>)}
            </div>
          )}
          <div className="grid grid-cols-3 gap-2">
            <button
              type="button"
              disabled={!onShowProducts}
              onClick={() => domainId && onShowProducts?.(domainId)}
              className="rounded-md border p-2 text-left hover:bg-muted/50 disabled:hover:bg-transparent"
            >
              <div className="text-lg font-semibold">{model.counts.products}</div>
              <div className="text-xs text-muted-foreground">{t('marketplace.domainInfo.publishedProducts')}</div>
            </button>
            <div className="rounded-md border p-2">
              <div className="text-lg font-semibold">{model.counts.contracts}</div>
              <div className="text-xs text-muted-foreground">{t('marketplace.domainInfo.activeContracts')}</div>
            </div>
            <div className="rounded-md border p-2">
              <div className="text-lg font-semibold">{model.counts.assets}</div>
              <div className="text-xs text-muted-foreground">{t('marketplace.domainInfo.assets')}</div>
            </div>
          </div>
        </>
      )}
    </div>
  );

  return (
    <EntityInfoDialog
      entityType="data_domain"
      entityId={domainId}
      open={open}
      onOpenChange={onOpenChange}
      title={domain?.name ?? t('marketplace.domainInfo.title')}
      headerExtra={header}
      onGoToDetails={canGoToDetails && domainId
        ? () => navigate(`/settings/data-domains/${domainId}`)
        : undefined}
    />
  );
}
