import { useTranslation } from 'react-i18next';
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog';

export interface RoleRenameDialogProps {
  open: boolean;
  oldName: string;
  newName: string;
  /** What uses the role, one line each; null while it loads. */
  usage: string[] | null;
  isSubmitting?: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => void;
}

/**
 * Confirms an Ontos admin's rename of a role (#1872): the old and new name and what the
 * rename touches, before the change is sent.
 */
export function RoleRenameDialog({
  open, oldName, newName, usage, isSubmitting = false, onOpenChange, onConfirm,
}: RoleRenameDialogProps) {
  const { t } = useTranslation('common');

  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('roleRename.title')}</AlertDialogTitle>
          <AlertDialogDescription>{t('roleRename.description')}</AlertDialogDescription>
        </AlertDialogHeader>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
          <dt className="text-muted-foreground">{t('roleRename.from')}</dt>
          <dd data-testid="rename-old-name">{oldName}</dd>
          <dt className="text-muted-foreground">{t('roleRename.to')}</dt>
          <dd className="font-medium" data-testid="rename-new-name">{newName}</dd>
          <dt className="text-muted-foreground">{t('roleRename.affected')}</dt>
          <dd data-testid="rename-usage">
            {usage === null ? (
              <span className="text-muted-foreground">…</span>
            ) : usage.length === 0 ? (
              t('roleRename.nothingUses')
            ) : (
              usage.map((line) => <div key={line}>{line}</div>)
            )}
          </dd>
        </dl>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={isSubmitting}>{t('roleRename.cancel')}</AlertDialogCancel>
          <AlertDialogAction
            onClick={(e) => { e.preventDefault(); onConfirm(); }}
            disabled={isSubmitting || usage === null}
          >
            {t('roleRename.confirm')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
