/**
 * A compliance result's object: its type with an icon, and its name as a link to the
 * entity's page where there is one (#1582). Used by the policy and run views.
 */
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { COMPLIANCE_OBJECT_ICONS, COMPLIANCE_OBJECT_TYPES, complianceObjectLabelKey, complianceObjectRoute } from '@/lib/compliance-result-entities';
import { HelpCircle } from 'lucide-react';

export function ComplianceObjectType({ objectType }: { objectType: string }) {
  const { t } = useTranslation(['compliance']);
  const Icon = COMPLIANCE_OBJECT_ICONS[objectType] ?? HelpCircle;
  const known = (COMPLIANCE_OBJECT_TYPES as readonly string[]).includes(objectType);
  return (
    <span className="inline-flex items-center gap-2 text-sm" title={known ? undefined : objectType}>
      <Icon className="h-4 w-4 flex-shrink-0 text-muted-foreground" aria-hidden="true" />
      <span>{t(complianceObjectLabelKey(objectType))}</span>
    </span>
  );
}

export function ComplianceObjectName({
  objectType, objectId, objectName,
}: { objectType: string; objectId: string; objectName?: string | null }) {
  const name = objectName || objectId;
  const route = complianceObjectRoute(objectType, objectId);
  if (!route) return <span className="break-all">{name}</span>;
  return (
    <Link to={route} className="text-primary hover:underline break-all">
      {name}
    </Link>
  );
}
