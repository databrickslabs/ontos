import * as React from 'react';
import { useTranslation } from 'react-i18next';
import { Copy, Mail, MessageSquare, Users } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { HoverCard, HoverCardContent, HoverCardTrigger } from '@/components/ui/hover-card';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Separator } from '@/components/ui/separator';
import { useToast } from '@/hooks/use-toast';
import { cn } from '@/lib/utils';
import { isEmail, principalInitials, principalLabel, type PrincipalInfo } from '@/lib/principal-display';

export interface PrincipalCardAction {
  key: string;
  label: string;
  icon?: React.ReactNode;
  onSelect: () => void;
  destructive?: boolean;
}

interface PrincipalCardProps {
  person: PrincipalInfo;
  /** Shown as "Send message" when set; leave unset when the viewer can't comment. */
  onSendMessage?: (person: PrincipalInfo) => void;
  /** Extra actions, e.g. Make owner / Remove owner in the Teams & Owners panel. */
  actions?: PrincipalCardAction[];
  /** Rendered at the bottom of the card, e.g. a "Show in Teams & Owners" link. */
  footer?: React.ReactNode;
  /** The trigger: usually the person's name. */
  children: React.ReactNode;
  className?: string;
}

export function PrincipalAvatar({ person, className }: { person: PrincipalInfo; className?: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-muted text-[11px] font-medium text-muted-foreground',
        className,
      )}
    >
      {person.isGroup ? <Users className="h-3.5 w-3.5" /> : principalInitials(person)}
    </span>
  );
}

function PrincipalCardContent({ person, onSendMessage, actions, footer, onDone }: Omit<PrincipalCardProps, 'children' | 'className'> & { onDone: () => void }) {
  const { t, i18n } = useTranslation('common');
  const { toast } = useToast();
  const email = isEmail(person.email) ? person.email.trim() : null;
  const canContact = !person.isGroup && !!email;

  const copyEmail = async () => {
    if (!email) return;
    try {
      await navigator.clipboard.writeText(email);
      toast({ title: t('common:people.emailCopied') });
    } catch {
      toast({ title: t('common:people.copyFailed'), variant: 'destructive' });
    }
  };

  const since = person.since ? new Date(person.since) : null;

  return (
    <div className="space-y-3">
      <div className="flex items-start gap-3">
        <PrincipalAvatar person={person} className="h-9 w-9 text-xs" />
        <div className="min-w-0 space-y-0.5">
          <div className="truncate font-medium">{principalLabel(person)}</div>
          {person.email && person.email !== person.name && (
            <div className="truncate text-xs text-muted-foreground">{person.email}</div>
          )}
          <div className="flex flex-wrap items-center gap-1 pt-1">
            {person.role && <Badge variant="outline" className="text-xs">{person.role}</Badge>}
            {person.membership && (
              <Badge variant="secondary" className="text-xs">{t(`common:people.membership.${person.membership}`)}</Badge>
            )}
            {person.isGroup && <Badge variant="secondary" className="text-xs">{t('common:people.group')}</Badge>}
          </div>
          {since && !Number.isNaN(since.getTime()) && (
            <div className="pt-1 text-xs text-muted-foreground">
              {t('common:people.ownerSince', { date: since.toLocaleDateString(i18n.language) })}
            </div>
          )}
        </div>
      </div>

      {(canContact || (actions && actions.length > 0)) && (
        <>
          <Separator />
          <div className="flex flex-col gap-1">
            {canContact && onSendMessage && (
              <Button size="sm" variant="ghost" className="justify-start" onClick={() => { onDone(); onSendMessage(person); }}>
                <MessageSquare className="mr-2 h-4 w-4" /> {t('common:people.sendMessage')}
              </Button>
            )}
            {canContact && (
              <Button size="sm" variant="ghost" className="justify-start" asChild>
                <a href={`mailto:${email}`} onClick={onDone}>
                  <Mail className="mr-2 h-4 w-4" /> {t('common:people.email')}
                </a>
              </Button>
            )}
            {canContact && (
              <Button size="sm" variant="ghost" className="justify-start" onClick={copyEmail}>
                <Copy className="mr-2 h-4 w-4" /> {t('common:people.copyEmail')}
              </Button>
            )}
            {actions?.map((a) => (
              <Button
                key={a.key}
                size="sm"
                variant="ghost"
                className={cn('justify-start', a.destructive && 'text-destructive hover:text-destructive')}
                onClick={() => { onDone(); a.onSelect(); }}
              >
                {a.icon && <span className="mr-2 inline-flex h-4 w-4 items-center">{a.icon}</span>}
                {a.label}
              </Button>
            ))}
          </div>
        </>
      )}

      {footer && (
        <>
          <Separator />
          <div onClickCapture={onDone}>{footer}</div>
        </>
      )}
    </div>
  );
}

/**
 * One person with details and contact actions (#1829).
 *
 * Hovering shows a quick peek (Radix HoverCard, sighted pointer users only). Clicking,
 * tapping or pressing Enter opens the same content in a Popover, which takes focus, so
 * every action is reachable by keyboard and on touch.
 */
export function PrincipalCard({ person, onSendMessage, actions, footer, children, className }: PrincipalCardProps) {
  const { t } = useTranslation('common');
  const [hoverOpen, setHoverOpen] = React.useState(false);
  const [popoverOpen, setPopoverOpen] = React.useState(false);
  const content = (
    <PrincipalCardContent
      person={person}
      onSendMessage={onSendMessage}
      actions={actions}
      footer={footer}
      onDone={() => { setPopoverOpen(false); setHoverOpen(false); }}
    />
  );

  return (
    <Popover open={popoverOpen} onOpenChange={(open) => { setPopoverOpen(open); if (open) setHoverOpen(false); }}>
      <HoverCard open={hoverOpen && !popoverOpen} onOpenChange={setHoverOpen} openDelay={400} closeDelay={150}>
        <HoverCardTrigger asChild>
          <PopoverTrigger asChild>
            <button
              type="button"
              className={cn('min-w-0 truncate rounded-sm text-left hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring', className)}
              aria-label={t('common:people.showDetails', { name: principalLabel(person) })}
            >
              {children}
            </button>
          </PopoverTrigger>
        </HoverCardTrigger>
        <HoverCardContent className="w-72" align="start">{content}</HoverCardContent>
      </HoverCard>
      <PopoverContent className="w-72" align="start">{content}</PopoverContent>
    </Popover>
  );
}
