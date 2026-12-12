import { createContext, useCallback, useContext, useEffect, useMemo, useRef, type ReactNode } from 'react';
import { useToast } from '@/hooks/use-toast';

/**
 * Load state of the entity a detail page shows (#1661). The page mounts its
 * panels before the entity has loaded, so a panel can fail to load while the
 * page doesn't know yet whether the entity exists.
 */
export type EntityLoadStatus = 'loading' | 'loaded';

interface EntityLoad {
  status: EntityLoadStatus;
  /** The entity the page shows (its route id): a switch drops held toasts */
  entityId?: string;
}

const EntityLoadContext = createContext<EntityLoad | null>(null);

export function EntityLoadProvider({
  status,
  entityId,
  children,
}: EntityLoad & { children: ReactNode }) {
  const value = useMemo(() => ({ status, entityId }), [status, entityId]);
  return <EntityLoadContext.Provider value={value}>{children}</EntityLoadContext.Provider>;
}

type ToastArgs = Parameters<ReturnType<typeof useToast>['toast']>[0];

/**
 * Toast for a panel's own load failure. On a detail page it waits until the
 * entity has loaded, and is dropped when the panel unmounts first: a missing
 * entity or a failed entity load replaces the page (and its panels) with the
 * not-found or error state, so the panel fails quietly. A failure held for an
 * entity the page has since left (e.g. another version) is dropped too.
 * Outside a detail page it shows at once.
 */
export function useLoadErrorToast(): (args: ToastArgs) => void {
  const { toast } = useToast();
  const load = useContext(EntityLoadContext);
  const status = load?.status ?? null;
  const entityId = load?.entityId;
  const loadRef = useRef(load);
  // Failures held while the entity loads, with the entity they were for
  const pending = useRef<Array<{ entityId?: string; args: ToastArgs }>>([]);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      pending.current = [];
    };
  }, []);

  useEffect(() => {
    loadRef.current = load;
    // Held for another entity: that page is gone
    pending.current = pending.current.filter((p) => p.entityId === entityId);
    if (status !== 'loading' && pending.current.length > 0) {
      const held = pending.current;
      pending.current = [];
      held.forEach((p) => toast(p.args));
    }
  }, [load, status, entityId, toast]);

  return useCallback(
    (args: ToastArgs) => {
      if (!mounted.current) return;
      const current = loadRef.current;
      if (current?.status === 'loading') {
        pending.current.push({ entityId: current.entityId, args });
        return;
      }
      toast(args);
    },
    [toast],
  );
}
