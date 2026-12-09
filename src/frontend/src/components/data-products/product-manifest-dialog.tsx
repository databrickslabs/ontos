/**
 * The manifest (bill of materials) of a data product version: its contracts,
 * the tables implementing them, owners, tags and terms, each section with a
 * digest and the whole with a content hash (GET /api/data-products/{id}/manifest).
 */
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Download, Fingerprint, Loader2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { useApi } from '@/hooks/use-api';

interface ManifestAsset {
  port: string;
  asset_identifier: string;
  asset_type?: string;
  contract_id?: string;
}

export interface ProductManifest {
  algorithm: string;
  content_hash: string;
  digests: {
    definition: string;
    odps: string;
    odcs: Record<string, string>;
    semantic_links: string;
    owners: string;
    tags: string;
    assets: string;
  };
  content: {
    definition: {
      name: string;
      version: string;
      odcs: Record<string, { name?: string; version?: string; status?: string }>;
      owners?: { members?: { username: string; role: string }[] };
      tags?: string[];
      semantic_links?: { iri: string; label?: string | null }[];
    };
    evidence: { assets: ManifestAsset[] };
  };
}

interface Props {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  productId: string;
}

/** A digest shortened for display; the full value is in the tooltip and the download. */
function shortDigest(digest?: string): string {
  return digest && digest.length > 20 ? `${digest.slice(0, 12)}…${digest.slice(-6)}` : digest || '';
}

export default function ProductManifestDialog({ isOpen, onOpenChange, productId }: Props) {
  const { t } = useTranslation(['data-products', 'common']);
  const { get } = useApi();
  const [manifest, setManifest] = useState<ProductManifest | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError(null);
      const res = await get<ProductManifest>(`/api/data-products/${productId}/manifest`);
      if (cancelled) return;
      setLoading(false);
      if (!res || res.error || !res.data?.content_hash) {
        setManifest(null);
        setError(t('data-products:manifest.loadFailed'));
      } else {
        setManifest(res.data);
      }
    })();
    return () => { cancelled = true; };
  }, [isOpen, productId, get, t]);

  const download = () => {
    if (!manifest) return;
    const blob = new Blob([JSON.stringify(manifest, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${manifest.content.definition.name || 'product'}-${manifest.content.definition.version}-manifest.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const definition = manifest?.content.definition;
  const contracts = Object.entries(definition?.odcs || {});
  const assets = manifest?.content.evidence.assets || [];

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Fingerprint className="h-5 w-5" />
            {t('data-products:manifest.title')}
          </DialogTitle>
          <DialogDescription>{t('data-products:manifest.description')}</DialogDescription>
        </DialogHeader>

        {loading && <Loader2 className="h-6 w-6 animate-spin mx-auto my-8" />}
        {error && <p className="text-sm text-destructive">{error}</p>}

        {manifest && definition && (
          <div className="space-y-5 text-sm">
            <div className="rounded-md border p-3 bg-muted/40">
              <div className="font-medium">{definition.name} {definition.version}</div>
              <div className="text-xs text-muted-foreground mt-1">
                {t('data-products:manifest.contentHash')} ({manifest.algorithm}):{' '}
                <code className="break-all" data-testid="manifest-content-hash">{manifest.content_hash}</code>
              </div>
            </div>

            <section>
              <h3 className="font-medium mb-2">{t('data-products:manifest.contracts')}</h3>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t('data-products:manifest.columns.contract')}</TableHead>
                    <TableHead>{t('data-products:manifest.columns.version')}</TableHead>
                    <TableHead>{t('data-products:manifest.columns.digest')}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {contracts.length === 0 && (
                    <TableRow><TableCell colSpan={3} className="text-muted-foreground">{t('data-products:manifest.none')}</TableCell></TableRow>
                  )}
                  {contracts.map(([id, odcs]) => (
                    <TableRow key={id}>
                      <TableCell>{odcs.name || id}</TableCell>
                      <TableCell>{odcs.version}</TableCell>
                      <TableCell><code title={manifest.digests.odcs[id]}>{shortDigest(manifest.digests.odcs[id])}</code></TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </section>

            <section>
              <h3 className="font-medium mb-2">{t('data-products:manifest.assets')}</h3>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t('data-products:manifest.columns.port')}</TableHead>
                    <TableHead>{t('data-products:manifest.columns.asset')}</TableHead>
                    <TableHead>{t('data-products:manifest.columns.type')}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {assets.length === 0 && (
                    <TableRow><TableCell colSpan={3} className="text-muted-foreground">{t('data-products:manifest.none')}</TableCell></TableRow>
                  )}
                  {assets.map((a) => (
                    <TableRow key={`${a.port}-${a.asset_identifier}`}>
                      <TableCell>{a.port}</TableCell>
                      <TableCell><code>{a.asset_identifier}</code></TableCell>
                      <TableCell>{a.asset_type}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </section>

            <section>
              <h3 className="font-medium mb-2">{t('data-products:manifest.sections')}</h3>
              <div className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
                {(['odps', 'owners', 'tags', 'semantic_links', 'assets', 'definition'] as const).map((key) => (
                  <div key={key} className="contents">
                    <span className="text-muted-foreground">{t(`data-products:manifest.section.${key}`)}</span>
                    <code title={manifest.digests[key]}>{shortDigest(manifest.digests[key])}</code>
                  </div>
                ))}
              </div>
            </section>
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>{t('common:actions.close')}</Button>
          <Button onClick={download} disabled={!manifest}>
            <Download className="mr-2 h-4 w-4" />
            {t('data-products:manifest.download')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
