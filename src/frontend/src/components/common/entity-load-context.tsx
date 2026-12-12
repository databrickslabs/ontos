import { createContext, useCallback, useContext, useEffect, useRef, type ReactNode } from 'react';
import { useToast } from '@/hooks/use-toast';

/**
 * Load state of the entity a detail page shows (#1661). The page mounts its
 * panels before the entity has loaded, so a panel can fail to load while the
 * page doesn't know yet whether the entity exists.
 */
export type EntityLoadStatus = 'loading' | 'loaded';

const EntityLoadContext = createContext<EntityLoadStatus | null>(null);

export function EntityLoadProvider({ status, children }: { status: EntityLoadStatus; children: ReactNode }) {
  return <EntityLoadContext.Provider value={status}>{children}</EntityLoadContext.Provider>;
}

type ToastArgs = Parameters<ReturnType<typeof useToast>['toast']>[0];

/**
 * Toast for a panel's own load failure. On a detail page it waits until the
 * entity has loaded, and is dropped when the panel unmounts first: a missing
 * entity or a failed entity load replaces the page (and its panels) with the
 * not-found or error state, so the panel fails quietly. Outside a detail page
 * it shows at once.
 */
export function useLoadErrorToast(): (args: ToastArgs) => void {
  const { toast } = useToast();
  const status = useContext(EntityLoadContext);
  const statusRef = useRef(status);
  const pending = useRef<ToastArgs | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      pending.current = null;
    };
  }, []);

  useEffect(() => {
    statusRef.current = status;
    if (status !== 'loading' && pending.current) {
      const args = pending.current;
      pending.current = null;
      toast(args);
    }
  }, [status, toast]);

  return useCallback(
    (args: ToastArgs) => {
      if (!mounted.current) return;
      if (statusRef.current === 'loading') {
        pending.current = args;
        return;
      }
      toast(args);
    },
    [toast],
  );
}
