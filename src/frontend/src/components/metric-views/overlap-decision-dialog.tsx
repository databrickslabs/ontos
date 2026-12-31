import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import {
    Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
    Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import type { DecisionRequest, DistinctReason } from '@/types/semantic-overlap';

const REASONS: DistinctReason[] = [
    'environment_copy', 'regional_variant', 'intentional_variant', 'other',
];

export type DialogAction = 'mark_distinct' | 'link_concept' | 'deprecate';

interface Props {
    action: DialogAction | null;
    count: number;
    /** Labels of the two sides, for deprecate (single candidate only) */
    sides?: { a: string; b: string };
    pending: boolean;
    onCancel: () => void;
    onConfirm: (request: DecisionRequest) => void;
}

/** Collects what a decision needs: a reason, a canonical concept, or the duplicate's side. */
export default function OverlapDecisionDialog({
    action, count, sides, pending, onCancel, onConfirm,
}: Props) {
    const { t } = useTranslation('kpi-consistency');
    const [reasonCode, setReasonCode] = useState<DistinctReason | ''>('');
    const [reason, setReason] = useState('');
    const [iri, setIri] = useState('');
    const [target, setTarget] = useState<'a' | 'b'>('a');

    useEffect(() => {
        if (action) {
            setReasonCode(''); setReason(''); setIri(''); setTarget('a');
        }
    }, [action]);

    if (!action) return null;
    const reasonOk = reasonCode !== '' && (reasonCode !== 'other' || reason.trim() !== '');
    const valid =
        action === 'mark_distinct' ? reasonOk
        : action === 'link_concept' ? iri.trim() !== ''
        : true;

    const confirm = () => {
        if (action === 'mark_distinct' && reasonCode) {
            onConfirm({ action, reason_code: reasonCode, reason: reason.trim() || undefined });
        } else if (action === 'link_concept') {
            onConfirm({ action, canonical_iri: iri.trim(), reason: reason.trim() || undefined });
        } else if (action === 'deprecate') {
            onConfirm({ action, target });
        }
    };

    return (
        <Dialog open onOpenChange={(open) => { if (!open) onCancel(); }}>
            <DialogContent>
                <DialogHeader>
                    <DialogTitle>{t(`dialog.${action}.title`, { count })}</DialogTitle>
                    <DialogDescription>
                        {t(`dialog.${action}.description`, { count })}
                    </DialogDescription>
                </DialogHeader>
                <div className="space-y-3">
                    {action === 'mark_distinct' && (
                        <div className="space-y-1">
                            <Label>{t('dialog.mark_distinct.reasonCode')}</Label>
                            <Select
                                value={reasonCode}
                                onValueChange={(v) => setReasonCode(v as DistinctReason)}
                            >
                                <SelectTrigger aria-label={t('dialog.mark_distinct.reasonCode')}>
                                    <SelectValue
                                        placeholder={t('dialog.mark_distinct.reasonPlaceholder')}
                                    />
                                </SelectTrigger>
                                <SelectContent>
                                    {REASONS.map((r) => (
                                        <SelectItem key={r} value={r}>
                                            {t(`reason.${r}`)}
                                        </SelectItem>
                                    ))}
                                </SelectContent>
                            </Select>
                        </div>
                    )}
                    {action === 'link_concept' && (
                        <div className="space-y-1">
                            <Label htmlFor="overlap-iri">{t('dialog.link_concept.iri')}</Label>
                            <Input
                                id="overlap-iri" value={iri}
                                onChange={(e) => setIri(e.target.value)}
                                placeholder="http://example.com/glossary#NetSales"
                            />
                        </div>
                    )}
                    {action === 'deprecate' && sides && (
                        <div className="space-y-1">
                            <Label>{t('dialog.deprecate.target')}</Label>
                            <Select value={target} onValueChange={(v) => setTarget(v as 'a' | 'b')}>
                                <SelectTrigger aria-label={t('dialog.deprecate.target')}>
                                    <SelectValue />
                                </SelectTrigger>
                                <SelectContent>
                                    <SelectItem value="a">{sides.a}</SelectItem>
                                    <SelectItem value="b">{sides.b}</SelectItem>
                                </SelectContent>
                            </Select>
                        </div>
                    )}
                    {action !== 'deprecate' && (
                        <div className="space-y-1">
                            <Label htmlFor="overlap-reason">
                                {action === 'mark_distinct' && reasonCode === 'other'
                                    ? t('dialog.reasonRequired') : t('dialog.reasonOptional')}
                            </Label>
                            <Textarea
                                id="overlap-reason" value={reason}
                                onChange={(e) => setReason(e.target.value)} rows={3}
                            />
                        </div>
                    )}
                </div>
                <DialogFooter>
                    <Button variant="outline" onClick={onCancel} disabled={pending}>
                        {t('common:actions.cancel', 'Cancel')}
                    </Button>
                    <Button onClick={confirm} disabled={!valid || pending}>
                        {t(`dialog.${action}.confirm`, { count })}
                    </Button>
                </DialogFooter>
            </DialogContent>
        </Dialog>
    );
}
