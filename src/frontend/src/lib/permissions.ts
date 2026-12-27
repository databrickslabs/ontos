import { ApprovalEntity, AppRole, FeatureAccessLevel } from "@/types/settings";

// Mirror of api/common/features.py ACCESS_LEVEL_ORDER
export const ACCESS_LEVEL_ORDER: Record<FeatureAccessLevel, number> = {
    [FeatureAccessLevel.NONE]: 0,
    [FeatureAccessLevel.READ_ONLY]: 1,
    [FeatureAccessLevel.USE]: 1.5,
    [FeatureAccessLevel.FILTERED]: 2,
    [FeatureAccessLevel.READ_WRITE]: 3,
    [FeatureAccessLevel.FULL]: 4,
    [FeatureAccessLevel.ADMIN]: 5,
};

/**
 * Mirrors backend ApprovalChecker: union of approval_privileges across matching roles (or applied role override).
 * A role matches by group OR by direct user assignment (assigned_users, matched on the email case-insensitively),
 * as backend role_matches does (#196/#760).
 */
export function userHasApprovalPrivilege(
    entity: ApprovalEntity,
    userGroups: string[] | null | undefined,
    availableRoles: AppRole[],
    appliedRoleId: string | null,
    userEmail?: string | null
): boolean {
    const norm = (g: string) => g.toLowerCase();
    const userGroupSet = new Set((userGroups || []).map(norm));
    const email = (userEmail || '').trim().toLowerCase();
    if (appliedRoleId) {
        const role = availableRoles.find((r) => r.id === appliedRoleId);
        return Boolean(role?.approval_privileges?.[entity]);
    }
    for (const role of availableRoles) {
        const roleGroups = new Set((role.assigned_groups || []).map(norm));
        const intersects = [...roleGroups].some((g) => userGroupSet.has(g));
        const roleUsers = (role.assigned_users || []).map((u) => (u || '').trim().toLowerCase());
        const assignedByEmail = email !== '' && roleUsers.includes(email);
        if ((intersects || assignedByEmail) && role.approval_privileges?.[entity]) {
            return true;
        }
    }
    return false;
} 