import { useEffect, useState } from 'react';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import { useToast } from '@/hooks/use-toast';
import { useTranslation } from 'react-i18next';
import { Badge } from '@/components/ui/badge';
import { Plus } from 'lucide-react';
import type { OutputPort, DataProduct } from '@/types/data-product';
import CreateContractInlineDialog from '@/components/data-contracts/create-contract-inline-dialog';
import EntityVersionPicker, { type ScopeValue } from '@/components/common/entity-version-picker';
import { omitTags } from '@/lib/tag-payload';
import { ActionSpinner } from '@/components/ui/action-spinner';
import { isContractPublishable } from '@/lib/lifecycle-stages';
import { useLifecycleStageGroups } from '@/hooks/use-lifecycle-stage-groups';

type LinkContractToPortDialogProps = {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  productId: string;
  portIndex: number;
  currentPort?: OutputPort;
  onSuccess: () => void;
};

export default function LinkContractToPortDialog({
  isOpen,
  onOpenChange,
  productId,
  portIndex,
  currentPort,
  onSuccess
}: LinkContractToPortDialogProps) {
  const { toast } = useToast();
  const { t } = useTranslation(['data-products', 'common']);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const { groups: contractGroups } = useLifecycleStageGroups('data_contract');
  // PRD #442 picker value. Entity-pinned only for now — switching the
  // output-port write path to support family-follow-latest requires the
  // schema work in the reference-storage slice (still pending).
  const [pickerValue, setPickerValue] = useState<ScopeValue | null>(null);
  const [isCreateContractOpen, setIsCreateContractOpen] = useState(false);
  const [product, setProduct] = useState<DataProduct | null>(null);

  // Only contracts that are safe to attach to a live deliverable should
  // appear. The backend's role-aware visibility already enforces the
  // personal-draft and consumer rules; this filter narrows further to
  // the producer-publishable subset.

  useEffect(() => {
    if (isOpen) {
      fetchProduct();
      setPickerValue(null);
    }
  }, [isOpen]);

  const fetchProduct = async () => {
    try {
      const response = await fetch(`/api/data-products/${productId}`);
      if (response.ok) {
        const data = await response.json();
        setProduct(data);
      }
    } catch (e) {
      console.warn('Failed to fetch product:', e);
    }
  };

  const handleSubmit = async () => {
    const selectedContractId = pickerValue?.scope === 'entity' ? pickerValue.entityId : '';
    if (!selectedContractId) {
      toast({
        title: 'Validation Error',
        description: 'Please select a contract',
        variant: 'destructive'
      });
      return;
    }

    setIsSubmitting(true);
    try {
      // Fetch current product details
      const productResponse = await fetch(`/api/data-products/${productId}`);
      if (!productResponse.ok) throw new Error('Failed to fetch product');
      const productData: DataProduct = await productResponse.json();

      // Update the specific output port
      const updatedPorts = [...(productData.outputPorts || [])];
      if (updatedPorts[portIndex]) {
        updatedPorts[portIndex] = {
          ...updatedPorts[portIndex],
          contractId: selectedContractId
        };
      }

      // Update product
      const updateResponse = await fetch(`/api/data-products/${productId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...omitTags(productData),
          outputPorts: updatedPorts
        })
      });

      if (!updateResponse.ok) throw new Error('Failed to link contract');

      toast({
        title: 'Contract Linked',
        description: 'Contract successfully linked to deliverable'
      });

      onSuccess();
    } catch (error: any) {
      toast({
        title: 'Error',
        description: error?.message || 'Failed to link contract',
        variant: 'destructive'
      });
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleContractCreated = (contractId: string) => {
    // The picker fetches its own list, so we just hand it the new
    // entity-pinned value; it'll resolve display metadata on next mount.
    setPickerValue({
      scope: 'entity',
      entityKind: 'contract',
      entityId: contractId,
    });
    setIsCreateContractOpen(false);
  };

  return (
    <>
      <Dialog open={isOpen} onOpenChange={onOpenChange}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>{t('data-products:linkContract.title')}</DialogTitle>
            <DialogDescription>
              {t('data-products:linkContract.descriptionPrefix')} <strong>{currentPort?.name || t('data-products:linkContract.thisDeliverable')}</strong>
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-4">
            {currentPort && (
              <div className="rounded-lg bg-muted p-4 space-y-2">
                <Label className="text-sm font-medium">{t('data-products:linkContract.labels.deliverable')}</Label>
                <div className="flex items-center gap-2">
                  <span className="font-medium">{currentPort.name}</span>
                  <Badge variant="outline">v{currentPort.version}</Badge>
                </div>
                {currentPort.description && (
                  <p className="text-sm text-muted-foreground">{currentPort.description}</p>
                )}
              </div>
            )}

            <div className="space-y-2">
              <Label htmlFor="contract">
                {t('data-products:linkContract.labels.selectContract')} <span className="text-destructive">*</span>
              </Label>
              {/* EntityVersionPicker disambiguates same-named contracts by
                  showing the version inline (closes #69). Entity-pinned
                  only for now; family-follow-latest mode lands once the
                  output-port reference column is added. PRD #442. */}
              <EntityVersionPicker
                entityKind="contract"
                value={pickerValue}
                onChange={setPickerValue}
                allowedScopes={['entity']}
                rowFilter={(row) => isContractPublishable(row, contractGroups)}
                placeholder={t('data-products:linkContract.placeholders.chooseContract')}
              />
              <p className="text-xs text-muted-foreground">
                {t('data-products:linkContract.statusFilterNote')}
              </p>
            </div>

            <div className="flex items-center gap-2">
              <div className="flex-1 border-t" />
              <span className="text-sm text-muted-foreground">{t('data-products:linkContract.labels.or')}</span>
              <div className="flex-1 border-t" />
            </div>

            <Button
              type="button"
              variant="outline"
              className="w-full"
              onClick={() => setIsCreateContractOpen(true)}
            >
              <Plus className="mr-2 h-4 w-4" />
              {t('data-products:linkContract.actions.createNewContract')}
            </Button>
          </div>

          <DialogFooter>
            <Button 
              variant="outline" 
              onClick={() => onOpenChange(false)} 
              disabled={isSubmitting}
            >
              {t('common:actions.cancel')}
            </Button>
            <Button 
              onClick={handleSubmit} 
              disabled={isSubmitting || pickerValue?.scope !== 'entity'}
            >
              {isSubmitting ? (
                <>
                  <ActionSpinner className="mr-2" />
                  {t('data-products:linkContract.actions.linking')}
                </>
              ) : (
                t('data-products:linkContract.actions.linkContract')
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <CreateContractInlineDialog
        isOpen={isCreateContractOpen}
        onOpenChange={setIsCreateContractOpen}
        onSuccess={handleContractCreated}
        prefillData={{
          // Domain ids (product.domain is the primary domain's name, which the contract
          // create would refuse as an unknown id)
          domainIds: product?.domain_ids,
          primaryDomainId: product?.primary_domain_id,
          tenant: product?.tenant,
          owner_team_id: product?.owner_team_id
        }}
      />
    </>
  );
}

