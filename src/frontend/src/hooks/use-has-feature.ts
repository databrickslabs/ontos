import { usePermissions } from '@/stores/permissions-store';
import { FeatureAccessLevel } from '@/types/settings';

/**
 * Whether the caller holds `featureId` at `level` or above. Before the permissions have
 * loaded this is false, so a request gated on it waits for them instead of being refused.
 */
export function useHasFeature(featureId: string, level: FeatureAccessLevel): boolean {
  const { hasPermission, isLoading } = usePermissions();
  return !isLoading && !!hasPermission?.(featureId, level);
}
