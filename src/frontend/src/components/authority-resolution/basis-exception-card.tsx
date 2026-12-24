/**
 * The policy basis of an Authority Relation (ARF 1.2.0 beta, #1294 review G2): what is missing for the
 * cited reference now, the recorded exception (who, when, why), and, for an Admin, recording or
 * withdrawing one. Recording needs a reason; the server writes the timeline entry.
 */
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { RelativeDate } from '@/components/common/relative-date';
import { authorityErrorMessage } from './authority-errors';
import type { AuthorityRelation } from '@/types/authority-resolution';

interface Props {
  relation: AuthorityRelation;
  isAdmin: boolean;
  onChanged: () => void;
}

export default function BasisExceptionCard({ relation, isAdmin, onChanged }: Props) {
  const { t } = useTranslation(['authority-resolution', 'common']);
  const { post, delete: del } = useApi();
  const { toast } = useToast();
  const [notes, setNotes] = useState('');
  const [busy, setBusy] = useState(false);
  const problems = relation.basis_problems ?? [];
  const exception = relation.basis_exception ?? null;
  const url = `/api/authority/relations/${relation.id}/basis-exception`;

  const record = async () => {
    if (!notes.trim()) return;
    setBusy(true);
    const { error, errorCode, errorParams } = await post(url, { notes: notes.trim() });
    setBusy(false);
    if (error) {
      toast({ title: t('common:toast.failed'), description: authorityErrorMessage(t, error, errorCode, errorParams), variant: 'destructive' });
      return;
    }
    setNotes('');
    toast({ title: t('basisException.recorded') });
    onChanged();
  };

  const withdraw = async () => {
    setBusy(true);
    const { error, errorCode, errorParams } = await del(url);
    setBusy(false);
    if (error) {
      toast({ title: t('common:toast.failed'), description: authorityErrorMessage(t, error, errorCode, errorParams), variant: 'destructive' });
      return;
    }
    toast({ title: t('basisException.withdrawn') });
    onChanged();
  };

  return (
    <Card>
      <CardHeader><CardTitle className="text-base">{t('basisException.title')}</CardTitle></CardHeader>
      <CardContent className="space-y-3 text-sm">
        {problems.length === 0 ? (
          <p className="text-muted-foreground">{t('basisException.holds')}</p>
        ) : (
          <ul className="list-disc pl-5 space-y-1">
            {problems.map((p) => <li key={p}>{t(`basisException.problems.${p}`)}</li>)}
          </ul>
        )}

        {exception && (
          <div className="rounded-md border p-3 space-y-1">
            <p>{t('basisException.recordedBy', { who: exception.recorded_by ?? t('basisException.unknownUser') })}
              {exception.recorded_at && <> · <RelativeDate date={exception.recorded_at} /></>}</p>
            {exception.notes && <p className="text-muted-foreground">{exception.notes}</p>}
            {isAdmin && (
              <Button variant="outline" size="sm" onClick={withdraw} disabled={busy}>{t('basisException.withdraw')}</Button>
            )}
          </div>
        )}

        {!exception && problems.length > 0 && isAdmin && (
          <div className="space-y-2">
            <Label htmlFor="basis-exception-notes">{t('basisException.reasonLabel')}</Label>
            <Textarea
              id="basis-exception-notes"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder={t('basisException.reasonPlaceholder')}
              maxLength={2000}
            />
            <Button size="sm" onClick={record} disabled={busy || !notes.trim()}>{t('basisException.record')}</Button>
          </div>
        )}
        {!exception && problems.length > 0 && !isAdmin && (
          <p className="text-xs text-muted-foreground">{t('basisException.adminOnly')}</p>
        )}
      </CardContent>
    </Card>
  );
}
