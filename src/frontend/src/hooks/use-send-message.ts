import * as React from 'react';

import { mentionToken, type PrincipalInfo } from '@/lib/principal-display';
import { usePermissions } from '@/stores/permissions-store';
import type { CommentDraft } from '@/types/comments';
import { FeatureAccessLevel } from '@/types/settings';

/**
 * "Send message" on a person card (#1829): opens the view's Comments sidebar with an
 * @-mention addressed to the person. What a mention then does (in-app notification,
 * Slack, …) is decided by workflows (#328).
 *
 * Returns `sendMessage` only when the viewer may post comments (comments READ_WRITE,
 * the backend gate); pass `commentDraft` to the view's `CommentSidebar`.
 */
export function useSendMessage(openCommentSidebar: () => void) {
  const { hasPermission, isLoading } = usePermissions();
  const canComment = !isLoading && hasPermission('comments', FeatureAccessLevel.READ_WRITE);
  const [commentDraft, setCommentDraft] = React.useState<CommentDraft | null>(null);

  const sendMessage = React.useCallback(
    (person: PrincipalInfo) => {
      if (!person.email) return;
      setCommentDraft({ comment: `${mentionToken(person.email)} `, principals: [person.email] });
      openCommentSidebar();
    },
    [openCommentSidebar],
  );

  return { commentDraft, sendMessage: canComment ? sendMessage : undefined };
}
