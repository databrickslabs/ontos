import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { CheckSquare, ChevronLeft, ChevronRight } from 'lucide-react';
import { ListItemSkeleton } from '@/components/common/list-view-skeleton';
import { useNotificationsStore } from '@/stores/notifications-store';
import { Link } from 'react-router-dom';
import ConfirmRoleRequestDialog from '@/components/settings/confirm-role-request-dialog';
import WorkflowApprovalResponseDialog, { type WorkflowApprovalResponseDialogPayload } from '@/components/workflows/workflow-approval-response-dialog';
import { approvalActionPayload, notificationTitle } from '@/lib/notification-text';

/**
 * The entity an approval is for, as approvers may trust it: for an access request the
 * name the backend read for the requested entity (else its id), never the requester's
 * own entity_name (#1615).
 */
export function approvalEntityName(payload: Record<string, any> | null | undefined): string {
  if (!payload) return '';
  if (String(payload.entity_type ?? '').toLowerCase() === 'access_grant') {
    return payload.underlying_entity_name || payload.underlying_entity_id || '';
  }
  return payload.entity_name || '';
}

interface ApprovalsQueue {
  contracts: { id: string; name?: string; status?: string }[];
  products: { id: string; title?: string; status?: string }[];
}

interface RequiredActionsSectionProps {
  /**
   * Read the contracts/products approval queue. The queue route answers 403 unless the user
   * reads data contracts or data products; pass `false` to skip the request for them.
   */
  fetchQueue?: boolean;
}

export default function RequiredActionsSection({ fetchQueue = true }: RequiredActionsSectionProps) {
  const { t, i18n } = useTranslation(['home', 'common']);
  const { notifications, isLoading, fetchNotifications, markAsRead } = useNotificationsStore();
  const [approvals, setApprovals] = useState<ApprovalsQueue>({ contracts: [], products: [] });
  const [loadingApprovals, setLoadingApprovals] = useState<boolean>(fetchQueue);
  // A flag, translated at render: the fetch runs once, a language switch must still apply
  const [approvalsError, setApprovalsError] = useState<boolean>(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogPayload, setDialogPayload] = useState<Record<string, any> | null>(null);
  const [roleRequestPage, setRoleRequestPage] = useState(0);
  const [wfApprovalOpen, setWfApprovalOpen] = useState(false);
  const [wfApprovalPayload, setWfApprovalPayload] = useState<WorkflowApprovalResponseDialogPayload | null>(null);

  useEffect(() => {
    fetchNotifications();
  }, [fetchNotifications]);

  useEffect(() => {
    if (!fetchQueue) return;
    const fetchApprovals = async () => {
      setLoadingApprovals(true);
      setApprovalsError(false);
      try {
        const res = await fetch('/api/approvals/queue', { cache: 'no-store' });
        // 403: the role reads neither data contracts nor data products: an empty queue.
        if (res.status === 403) {
          setApprovals({ contracts: [], products: [] });
          return;
        }
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        setApprovals({
          contracts: Array.isArray(data?.contracts) ? data.contracts : [],
          products: Array.isArray(data?.products) ? data.products : [],
        });
      } catch {
        setApprovals({ contracts: [], products: [] });
        setApprovalsError(true);
      } finally {
        setLoadingApprovals(false);
      }
    };
    fetchApprovals();
  }, [fetchQueue]);

  // Filter role access requests separately
  const roleRequests = notifications.filter(
    n => n.type === 'action_required' && n.action_type === 'handle_role_request'
  );

  // Filter workflow approval items separately so they get inline approve/deny.
  // Decided ones (payload `handled`, set by the backend for this user's or another
  // target member's decision) stay in the bell history only; `read` alone keeps them.
  const workflowApprovalNotifications = notifications.filter(
    n => n.type === 'action_required' && n.action_type === 'workflow_approval'
      && !n.action_payload?.handled
  );

  // Filter other action items (excluding role requests and workflow approvals)
  const actionItems = notifications.filter(
    n => n.type === 'action_required'
      && n.action_type !== 'handle_role_request'
      && n.action_type !== 'workflow_approval'
  );

  // Create unified approvals list
  type UnifiedApproval = {
    id: string;
    type: 'role_request' | 'contract' | 'product' | 'workflow_approval';
    title: string;
    subtitle?: string;
    date: string;
    link?: string;
    payload?: Record<string, any>;
    /** An approval step past its timeout_days, reminded once (#1119) */
    overdue?: boolean;
  };

  const unifiedApprovals: UnifiedApproval[] = [
    // Role requests
    ...roleRequests.map(req => ({
      id: req.id,
      type: 'role_request' as const,
      title: req.action_payload?.requester_email || t('requiredActionsSection.unknownUser'),
      subtitle: req.action_payload?.role_name || t('requiredActionsSection.unknownRole'),
      date: req.created_at,
      payload: req.action_payload ?? undefined,
    })),
    // Contracts
    ...approvals.contracts.map(c => ({
      id: c.id,
      type: 'contract' as const,
      title: c.name || c.id,
      subtitle: c.status,
      date: new Date().toISOString(), // Contracts don't have date from API
      link: `/data-contracts/${c.id}`,
    })),
    // Products
    ...approvals.products.map(p => ({
      id: p.id,
      type: 'product' as const,
      title: p.title || p.id,
      subtitle: p.status,
      date: new Date().toISOString(), // Products don't have date from API
      link: `/data-products/${p.id}`,
    })),
    // Workflow approvals
    ...workflowApprovalNotifications.map(n => ({
      id: n.id,
      type: 'workflow_approval' as const,
      title: approvalEntityName(n.action_payload) || notificationTitle(n, t)
        || t('requiredActionsSection.approvalRequest'),
      subtitle: n.action_payload?.requester_email || n.subtitle,
      date: n.created_at,
      payload: approvalActionPayload(n, t),
      overdue: Boolean(n.action_payload?.overdue_since),
    })),
  ].sort((a, b) => new Date(b.date).getTime() - new Date(a.date).getTime());

  const handleOpenConfirmDialog = (payload: Record<string, any> | null) => {
    setDialogPayload(payload);
    setDialogOpen(true);
  };

  const handleCloseDialog = () => {
    setDialogOpen(false);
    setDialogPayload(null);
    fetchNotifications(); // Refresh notifications after approval/denial
  };

  const handleOpenWfApproval = (payload: Record<string, any>) => {
    setWfApprovalPayload({
      execution_id: payload.execution_id ?? '',
      step_id: payload.step_id,
      entity_name: payload.entity_name,
      requester_email: payload.requester_email,
      entity_type: payload.entity_type,
      entity_id: payload.entity_id,
      underlying_entity_type: payload.underlying_entity_type,
      underlying_entity_id: payload.underlying_entity_id,
      underlying_entity_name: payload.underlying_entity_name,
      permission_level: payload.permission_level,
      requested_duration_days: payload.requested_duration_days,
      reason: payload.reason,
      request_id: payload.request_id,
      workflow_name: payload.workflow_name,
      workflow_message: payload.workflow_message,
      can_clarify: payload.can_clarify,
      on_behalf_of: payload.on_behalf_of,
      full_payload: payload,
    });
    setWfApprovalOpen(true);
  };

  const handleCloseWfApproval = () => {
    setWfApprovalOpen(false);
    setWfApprovalPayload(null);
    fetchNotifications();
  };

  // Type badge helper
  const getTypeBadge = (type: UnifiedApproval['type']) => {
    const badges = {
      role_request: {
        label: t('requiredActionsSection.badges.roleRequest'),
        className: 'bg-blue-500/15 text-blue-700 dark:bg-blue-500/20 dark:text-blue-300'
      },
      contract: {
        label: t('requiredActionsSection.badges.contract'),
        className: 'bg-purple-500/15 text-purple-700 dark:bg-purple-500/20 dark:text-purple-300'
      },
      product: {
        label: t('requiredActionsSection.badges.product'),
        className: 'bg-green-500/15 text-green-700 dark:bg-green-500/20 dark:text-green-300'
      },
      workflow_approval: {
        label: t('requiredActionsSection.badges.approval'),
        className: 'bg-amber-500/15 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300'
      },
    };
    const badge = badges[type];
    return (
      <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${badge.className}`}>
        {badge.label}
      </span>
    );
  };

  return (
    <>
      {loadingApprovals || isLoading ? (
        <div className="p-6">
          <ListItemSkeleton count={4} height="h-12" className="space-y-2" />
        </div>
      ) : approvalsError ? (
        <div className="text-sm text-destructive p-6">
          {t('requiredActionsSection.loadError')}
        </div>
      ) : unifiedApprovals.length === 0 && actionItems.length === 0 ? (
        <p className="text-center text-muted-foreground p-12">{t('requiredActionsSection.noActions')}</p>
      ) : (
            <>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-muted/30 border-b">
                    <tr>
                      <th className="text-left p-2.5 font-medium">{t('requiredActionsSection.table.type')}</th>
                      <th className="text-left p-2.5 font-medium">{t('requiredActionsSection.table.requesterName')}</th>
                      <th className="text-left p-2.5 font-medium">{t('requiredActionsSection.table.roleStatusReason')}</th>
                      <th className="text-left p-2.5 font-medium">{t('requiredActionsSection.table.date')}</th>
                      <th className="text-right p-2.5 font-medium whitespace-nowrap sticky right-0 bg-background shadow-[-6px_0_6px_-6px_rgba(0,0,0,0.15)]">{t('requiredActionsSection.table.actions')}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {/* Unified approvals */}
                    {unifiedApprovals.slice(roleRequestPage * 10, (roleRequestPage + 1) * 10).map(item => (
                      <tr key={item.id} className="hover:bg-muted/20 transition-colors">
                        <td className="p-2.5">
                          <div className="flex flex-wrap items-center gap-1">
                            {getTypeBadge(item.type)}
                            {item.overdue && (
                              <Badge
                                variant="outline"
                                className="border-red-500/40 text-red-700 dark:text-red-300"
                                title={t('approvalOverdue.hint')}
                              >
                                {t('approvalOverdue.badge')}
                              </Badge>
                            )}
                          </div>
                        </td>
                        <td className="p-2.5">
                          <div className="font-medium truncate max-w-[250px]">
                            {item.title}
                          </div>
                        </td>
                        <td className="p-2.5">
                          <div className="text-muted-foreground truncate max-w-[250px]">
                            {item.type === 'role_request' ? (
                              <>
                                <div className="font-medium text-foreground">{item.subtitle}</div>
                                {item.payload?.requester_message && (
                                  <div className="text-xs italic" title={item.payload.requester_message}>
                                    "{item.payload.requester_message}"
                                  </div>
                                )}
                              </>
                            ) : (
                              <span>{item.subtitle || '-'}</span>
                            )}
                          </div>
                        </td>
                        <td className="p-2.5 text-muted-foreground whitespace-nowrap text-xs">
                          {new Date(item.date).toLocaleDateString(i18n.language)}
                        </td>
                        {/* Sticky: stays in view when the table is narrower than its content */}
                        <td className="p-2.5 whitespace-nowrap sticky right-0 bg-background shadow-[-6px_0_6px_-6px_rgba(0,0,0,0.15)]">
                          <div className="flex items-center justify-end gap-1">
                            {item.type === 'role_request' ? (
                              <>
                                <Button
                                  size="sm"
                                  variant="outline"
                                  className="h-7 px-2.5 whitespace-nowrap"
                                  onClick={() => handleOpenConfirmDialog(item.payload!)}
                                  title={t('requiredActionsSection.approveDenyRequest')}
                                >
                                  <CheckSquare className="h-3.5 w-3.5 mr-1" />
                                  {t('requiredActionsSection.reviewButton')}
                                </Button>
                              </>
                            ) : item.type === 'workflow_approval' ? (
                              <Button
                                size="sm"
                                variant="outline"
                                className="h-7 px-2.5 whitespace-nowrap"
                                onClick={() => handleOpenWfApproval(item.payload!)}
                                title={t('requiredActionsSection.approveDenyWorkflow')}
                              >
                                <CheckSquare className="h-3.5 w-3.5 mr-1" />
                                {t('requiredActionsSection.reviewButton')}
                              </Button>
                            ) : (
                              <Button asChild size="sm" variant="ghost" className="h-7 px-2">
                                <Link to={item.link!}>{t('requiredActionsSection.openButton')}</Link>
                              </Button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                    {/* Other action items (notifications) */}
                    {actionItems.slice(0, 10 - Math.min(10, unifiedApprovals.length)).map(n => (
                      <tr key={n.id} className="hover:bg-muted/20 transition-colors">
                        <td className="p-2.5">
                          <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-orange-500/15 text-orange-700 dark:bg-orange-500/20 dark:text-orange-300">
                            {t('notifications:ui.badge')}
                          </span>
                        </td>
                        <td className="p-2.5">
                          <div className="font-medium truncate max-w-[250px]">{notificationTitle(n, t)}</div>
                        </td>
                        <td className="p-2.5">
                          <div className="text-muted-foreground truncate max-w-[250px]">{n.subtitle || '-'}</div>
                        </td>
                        <td className="p-2.5 text-muted-foreground whitespace-nowrap text-xs">
                          {n.created_at ? new Date(n.created_at).toLocaleDateString(i18n.language) : '-'}
                        </td>
                        <td className="p-2.5">
                          <div className="flex items-center justify-end gap-1">
                            {n.link && (
                              <Button asChild size="sm" variant="ghost" className="h-7 px-2">
                                <Link to={n.link}>{t('requiredActionsSection.openButton')}</Link>
                              </Button>
                            )}
                            {!n.read && (
                              <Button size="sm" variant="ghost" className="h-7 px-2" onClick={() => markAsRead(n.id)}>
                                {t('notifications:ui.markRead')}
                              </Button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {/* Pagination */}
              {(unifiedApprovals.length > 10 || actionItems.length > 10) && (
                <div className="flex items-center justify-between p-3 border-t bg-muted/10">
                  <div className="text-xs text-muted-foreground">
                    Showing {roleRequestPage * 10 + 1} to {Math.min((roleRequestPage + 1) * 10, unifiedApprovals.length + actionItems.length)} of {unifiedApprovals.length + actionItems.length}
                  </div>
                  <div className="flex gap-1">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => setRoleRequestPage(p => Math.max(0, p - 1))}
                      disabled={roleRequestPage === 0}
                      className="h-7"
                    >
                      <ChevronLeft className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => setRoleRequestPage(p => Math.min(Math.ceil((unifiedApprovals.length + actionItems.length) / 10) - 1, p + 1))}
                      disabled={(roleRequestPage + 1) * 10 >= unifiedApprovals.length + actionItems.length}
                      className="h-7"
                    >
                      <ChevronRight className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              )}
            </>
          )}

      {/* Role Request Confirmation Dialog */}
      {dialogPayload && (
        <ConfirmRoleRequestDialog
          isOpen={dialogOpen}
          onOpenChange={setDialogOpen}
          requesterEmail={dialogPayload.requester_email || ''}
          roleId={dialogPayload.role_id || ''}
          roleName={dialogPayload.role_name || ''}
          requesterMessage={dialogPayload.requester_message}
          onDecisionMade={handleCloseDialog}
        />
      )}
      {/* Workflow Approval Dialog */}
      <WorkflowApprovalResponseDialog
        isOpen={wfApprovalOpen}
        onOpenChange={(open) => { if (!open) handleCloseWfApproval(); }}
        payload={wfApprovalPayload}
        onDecisionMade={handleCloseWfApproval}
      />
    </>
  );
}


