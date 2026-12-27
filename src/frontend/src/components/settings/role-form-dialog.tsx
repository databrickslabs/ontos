import React, { useState, useEffect, useMemo } from 'react';
import { useForm, Controller } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { AlertCircle } from 'lucide-react';
import { homeSectionBlocked, normalizeHomeSections } from '@/lib/home-sections';
import { AppRole, FeatureConfig, FeatureAccessLevel, HomeSection, ApprovalEntity, NO_ROLE_SENTINEL, PermissionGroup, PERMISSION_GROUP_ORDER } from '@/types/settings';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import { useIsOntosAdmin } from '@/hooks/use-is-ontos-admin';
import { RoleRenameDialog } from '@/components/common/role-rename-dialog';
import { ACCESS_LEVEL_ORDER } from '../../lib/permissions';
// The ordered features (menu order)
import {
    features as orderedFeatures, getNavFeatureId, NAV_ENTRY_FEATURES,
} from '@/config/features';
import { usePermissions } from '@/stores/permissions-store';
import { Checkbox } from '@/components/ui/checkbox';
import { PrincipalPicker } from '@/components/common/principal-picker';
import { normaliseAssignedGroups } from '@/lib/assigned-groups';
import {
    NAV_COLUMN_CLASS, RoleNavColumnHeader, RoleNavEntryRow, RoleNavVisibilityCell,
    cleanHiddenNavFeatures, navEntriesOf, roleSaveErrorText,
} from '@/components/settings/role-nav-visibility';
import { ActionSpinner } from '@/components/ui/action-spinner';

const FEATURE_ROW_CLASS = 'flex items-center justify-between space-x-4 py-2';

// Sub-groups within the Settings permission group mirror the Settings
// sidebar layout (Reference Data → Configuration → Integrations →
// Operations → Access Control). Each sub-group renders as its own
// heading (e.g. "Settings — Reference Data") so we don't repeat the
// "Settings — " prefix on every individual permission row.
interface SettingsSubGroup {
    titleKey: string;
    defaultTitle: string;
    items: string[]; // permission IDs in display order
}

const SETTINGS_SUB_GROUPS: SettingsSubGroup[] = [
    {
        titleKey: 'roles.permissions.settingsSubGroups.referenceData',
        defaultTitle: 'Reference Data',
        // Order matches the Settings sidebar (Reference Data section in
        // settings-layout.tsx). `business-owners` is intentionally NOT
        // here — it has no Settings sidebar entry and is rendered with
        // the other cross-cutting consumption perms.
        items: [
            'data-domains',
            'business-roles',
            'delivery-methods',
            'settings-asset-types',
            'teams',
            'projects',
            'settings-data-product-types',
            'settings-certification-levels',
            'settings-maturity-levels',
            'settings-lifecycle-stage-groups',
        ],
    },
    {
        titleKey: 'roles.permissions.settingsSubGroups.configuration',
        defaultTitle: 'Configuration',
        // `tags` gates both the Tags settings page (ADMIN level for
        // taxonomy management) and tag application throughout the app
        // (READ_WRITE level for detail panels, pickers, etc.).
        items: [
            'settings-general',
            'settings-ui',
            'tags',
            'settings-compliance-templates',
            'settings-connectors',
        ],
    },
    {
        titleKey: 'roles.permissions.settingsSubGroups.integrations',
        defaultTitle: 'Integrations',
        items: [
            'settings-git',
            'settings-mcp',
            'settings-directory',
            'settings-semantic-models',
            'settings-search',
        ],
    },
    {
        titleKey: 'roles.permissions.settingsSubGroups.operations',
        defaultTitle: 'Operations',
        // `jobs` gates both the Jobs settings page and any cross-app
        // job APIs (single permission, level expresses scope).
        items: [
            'jobs',
            'settings-delivery',
            'settings-workflows',
        ],
    },
    {
        titleKey: 'roles.permissions.settingsSubGroups.accessControl',
        defaultTitle: 'Access Control',
        items: [
            'settings-roles',
            'audit',
        ],
    },
];

interface RoleFormDialogProps {
    isOpen: boolean;
    onOpenChange: (open: boolean) => void;
    initialRole: AppRole | null; // Role to edit, or null for create
    featuresConfig: Record<string, FeatureConfig>; // Feature config from backend
    onSubmitSuccess: () => void; // Callback on successful save
}

// Helper to generate default permissions based on feature config
const getDefaultPermissions = (features: Record<string, FeatureConfig>): Record<string, FeatureAccessLevel> => {
    const defaults: Record<string, FeatureAccessLevel> = {};
    Object.keys(features).forEach(featureId => {
        // Default to NONE if available, otherwise the first allowed level (should include NONE)
        const allowed = features[featureId]?.allowed_levels || [];
        defaults[featureId] = allowed.includes(FeatureAccessLevel.NONE)
            ? FeatureAccessLevel.NONE
            : (allowed[0] || FeatureAccessLevel.NONE);
    });
    return defaults;
};

// Helper function to find the highest allowed level for a feature
const getHighestAllowedLevel = (allowedLevels: FeatureAccessLevel[]): FeatureAccessLevel => {
    if (!allowedLevels || allowedLevels.length === 0) {
        return FeatureAccessLevel.NONE; // Default if none specified
    }
    let highestLevel = FeatureAccessLevel.NONE;
    let maxOrder = -1;
    for (const level of allowedLevels) {
        const currentOrder = ACCESS_LEVEL_ORDER[level];
        if (currentOrder > maxOrder) {
            maxOrder = currentOrder;
            highestLevel = level;
        }
    }
    return highestLevel;
};

const RoleFormDialog: React.FC<RoleFormDialogProps> = ({
    isOpen,
    onOpenChange,
    initialRole,
    featuresConfig,
    onSubmitSuccess,
}) => {
    const { get, post, put } = useApi();
    const { toast } = useToast();
    const { t } = useTranslation(['settings', 'common']);
    const { availableRoles } = usePermissions();
    const isEditMode = !!initialRole;
    const [formError, setFormError] = useState<string | null>(null);
    // The name is locked once the role exists; an Ontos admin renames it after a confirmation (#1872)
    const isOntosAdmin = useIsOntosAdmin();
    const [nameEditing, setNameEditing] = useState(false);
    const [pendingRename, setPendingRename] = useState<AppRole | null>(null);
    const [renameUsage, setRenameUsage] = useState<string[] | null>(null);
    // The confirmed rename's PUT runs outside react-hook-form's submit, so isSubmitting misses it
    const [renameSubmitting, setRenameSubmitting] = useState(false);
    // The built-in Admin role is found by its name: its name stays fixed
    const isBuiltInAdmin = initialRole?.id === 'admin' || initialRole?.name?.trim().toLowerCase() === 'admin';
    const canEditName = isEditMode && isOntosAdmin && !isBuiltInAdmin;
    const nameLocked = isEditMode && !(canEditName && nameEditing);

    // Helper to normalize deployment policy from backend (handles nulls)
    const normalizeDeploymentPolicy = (policy: any) => {
        if (!policy) return null;
        return {
            allowed_catalogs: Array.isArray(policy.allowed_catalogs) ? policy.allowed_catalogs : [],
            allowed_schemas: Array.isArray(policy.allowed_schemas) ? policy.allowed_schemas : [],
            default_catalog: policy.default_catalog || '',
            default_schema: policy.default_schema || '',
            require_approval: Boolean(policy.require_approval),
            can_approve_deployments: Boolean(policy.can_approve_deployments),
        };
    };

    // Helper to normalize approval privileges (ensure all values are booleans)
    const normalizeApprovalPrivileges = (privileges: any) => {
        if (!privileges) return {};
        const normalized: Record<string, boolean> = {};
        Object.entries(privileges).forEach(([key, value]) => {
            normalized[key] = Boolean(value);
        });
        return normalized;
    };

    const defaultValues: AppRole = {
        id: initialRole?.id || '',
        name: initialRole?.name || '',
        description: initialRole?.description || '',
        assigned_groups: initialRole?.assigned_groups || [],
        assigned_users: initialRole?.assigned_users || [],
        feature_permissions: initialRole?.feature_permissions || getDefaultPermissions(featuresConfig),
        home_sections: initialRole?.home_sections || [],
        hidden_nav_features: initialRole?.hidden_nav_features || [],
        approval_privileges: normalizeApprovalPrivileges(initialRole?.approval_privileges),
        deployment_policy: normalizeDeploymentPolicy(initialRole?.deployment_policy),
        is_admin: initialRole?.is_admin || false,
        can_adopt_entity_ids: initialRole?.can_adopt_entity_ids || false,
        requestable_by_roles: initialRole?.requestable_by_roles || [],
        approver_roles: initialRole?.approver_roles || [],
    } as AppRole;

    const {
        register,
        handleSubmit,
        control,
        reset,
        watch,
        formState: { errors, isSubmitting, isDirty },
    } = useForm<AppRole>({ defaultValues });

    // "Show in navigation" (#1325): only role features with a menu entry get the checkbox
    // (Search and My Requests have no role feature id, settings pages no sidebar entry).
    // Marketplace and My Products have their own flag, under the feature they depend on.
    const navFeatureIds = useMemo(
        () => new Set(
            orderedFeatures
                .filter(f => (f.permissionId || f.id) in featuresConfig)
                .map(getNavFeatureId),
        ),
        [featuresConfig],
    );
    const watchedPermissions = watch('feature_permissions');
    const watchedIsAdmin = Boolean(watch('is_admin'));
    const watchedHomeSections = normalizeHomeSections(watch('home_sections'));
    // The journey home can't be combined with other sections (see lib/home-sections).
    const renderHomeSection = (section: HomeSection) => {
        const blocked = homeSectionBlocked(watchedHomeSections, section);
        const base = 'roles.privileges.homeSections';
        const derived = section.replace('_', ' ').toLowerCase()
            .replace(/\b\w/g, c => c.toUpperCase());
        const description = t(`${base}.descriptions.${section}`, { defaultValue: '' });
        return (
            <label
                key={section}
                className={`flex items-start gap-2 text-sm ${blocked ? 'opacity-50' : ''}`}
            >
                <input
                    type="checkbox"
                    className="mt-1"
                    {...register('home_sections')}
                    value={section}
                    disabled={blocked}
                    defaultChecked={defaultValues.home_sections?.includes(section)}
                />
                <span>
                    {t(`${base}.labels.${section}`, { defaultValue: derived })}
                    {description && (
                        <span className="block text-xs text-muted-foreground">{description}</span>
                    )}
                </span>
            </label>
        );
    };
    const hiddenOf = (value: unknown): string[] => (Array.isArray(value) ? value : []);
    // Menu entries with their own flag (Marketplace, My Products) follow their feature's level.
    const renderNavEntryRows = (featureId: string) => navEntriesOf(featureId).map(entry => (
        <Controller
            key={entry.navId}
            name="hidden_nav_features"
            control={control}
            render={({ field }) => (
                <RoleNavEntryRow
                    entry={entry}
                    level={watchedPermissions?.[featureId]}
                    isAdminRole={watchedIsAdmin}
                    hidden={hiddenOf(field.value)}
                    onChange={field.onChange}
                />
            )}
        />
    ));
    const renderNavCell = (featureId: string, label: string) => {
        if (!navFeatureIds.has(featureId)) {
            return <div className={NAV_COLUMN_CLASS} aria-hidden="true" />;
        }
        return (
            <Controller
                name="hidden_nav_features"
                control={control}
                render={({ field }) => (
                    <RoleNavVisibilityCell
                        featureId={featureId}
                        label={label}
                        level={watchedPermissions?.[featureId]}
                        isAdminRole={watchedIsAdmin}
                        hidden={Array.isArray(field.value) ? field.value : []}
                        onChange={field.onChange}
                    />
                )}
            />
        );
    };

    // Reset form when initialRole or isOpen changes
    useEffect(() => {
        if (isOpen) {
            const baseRoleData = initialRole ? {
                id: initialRole.id || '',
                name: initialRole.name || '',
                description: initialRole.description || '',
                assigned_groups: initialRole.assigned_groups || [],
                assigned_users: initialRole.assigned_users || [],
                feature_permissions: initialRole.feature_permissions || getDefaultPermissions(featuresConfig),
                home_sections: initialRole.home_sections || [],
                hidden_nav_features: initialRole.hidden_nav_features || [],
                approval_privileges: normalizeApprovalPrivileges(initialRole.approval_privileges),
                deployment_policy: normalizeDeploymentPolicy(initialRole.deployment_policy),
                is_admin: initialRole.is_admin || false,
                can_adopt_entity_ids: initialRole.can_adopt_entity_ids || false,
                requestable_by_roles: initialRole.requestable_by_roles || [],
                approver_roles: initialRole.approver_roles || [],
            } : {
                id: '', 
                name: '', 
                description: '',
                assigned_groups: [],
                assigned_users: [],
                feature_permissions: getDefaultPermissions(featuresConfig),
                home_sections: [],
                hidden_nav_features: [],
                approval_privileges: {},
                deployment_policy: null,
                is_admin: false,
                can_adopt_entity_ids: false,
                requestable_by_roles: [],
                approver_roles: [],
            };

            // Adjust permissions before resetting
            const adjustedPermissions = { ...baseRoleData.feature_permissions }; 
            if (initialRole) { // Only adjust for existing roles
                Object.keys(adjustedPermissions).forEach(featureId => {
                    const assignedLevel = adjustedPermissions[featureId];
                    const featureConf = featuresConfig[featureId];
                    const allowedLevels = featureConf?.allowed_levels || [];

                    if (!allowedLevels.includes(assignedLevel)) {
                        console.warn(`Role '${initialRole.name}' has unallowed level '${assignedLevel}' for feature '${featureId}'. Defaulting to highest allowed.`);
                        adjustedPermissions[featureId] = getHighestAllowedLevel(allowedLevels);
                    }
                });
            }

            const roleData = { ...baseRoleData, feature_permissions: adjustedPermissions } as AppRole;

            reset(roleData);
            setFormError(null);
        } else {
            // Reset with defaults when closing (ensure clean state for next create)
            reset({ 
                id: '', 
                name: '', 
                description: '',
                assigned_groups: [],
                assigned_users: [],
                feature_permissions: getDefaultPermissions(featuresConfig),
                home_sections: [],
                hidden_nav_features: [],
                approval_privileges: {},
                deployment_policy: null,
                is_admin: false,
                can_adopt_entity_ids: false,
                requestable_by_roles: [],
                approver_roles: [],
            } as AppRole);
        }
    }, [isOpen, initialRole, reset, featuresConfig]);

    const handleCloseDialog = (open: boolean) => {
        if (!open) {
            if (isDirty) {
                if (!confirm(t('roles.messages.unsavedChangesConfirm'))) {
                    return; // Prevent closing
                }
            }
            setFormError(null);
        }
        onOpenChange(open);
    };

    // A new role (or reopening) starts locked, without a rename pending for an earlier role
    useEffect(() => {
        if (!isOpen) return;
        setNameEditing(false);
        setPendingRename(null);
    }, [isOpen, initialRole?.id]);

    const onSubmit = async (data: AppRole) => {
        if (isEditMode && initialRole && data.name !== initialRole.name) {
            if (!canEditName) {
                // The name field is read-only here: a different name is stale form state, not a rename
                await saveRole({ ...data, name: initialRole.name }, false);
                return;
            }
            // A changed name is confirmed first: the rename is sent only after the dialog
            setRenameUsage(null);
            setPendingRename(data);
            return;
        }
        await saveRole(data, false);
    };

    const confirmRename = async () => {
        const data = pendingRename;
        if (!data || renameSubmitting) return;
        setRenameSubmitting(true);
        try {
            await saveRole(data, true);
        } finally {
            setRenameSubmitting(false);
            setPendingRename(null);
        }
    };
    const submitting = isSubmitting || renameSubmitting;

    // What a rename touches: the groups and users assigned to the role, and the team
    // overrides of the role (they keep its id, #1453, and show the new name after a rename)
    useEffect(() => {
        if (!pendingRename || !initialRole) return;
        // A cancelled confirmation drops its answer, so it can't fill a later one
        let stale = false;
        get<{ team_overrides: number }>(`/api/settings/roles/${initialRole.id}/usage`)
            .then((res) => {
                if (stale) return;
                if (res.error || !res.data) throw new Error(res.error || 'no usage data');
                const lines: string[] = [];
                const groups = initialRole.assigned_groups?.length ?? 0;
                const users = initialRole.assigned_users?.length ?? 0;
                if (groups > 0) lines.push(t('common:roleRename.groups', { count: groups }));
                if (users > 0) lines.push(t('common:roleRename.users', { count: users }));
                if (res.data.team_overrides > 0) {
                    lines.push(t('common:roleRename.teamOverrides', { count: res.data.team_overrides }));
                }
                setRenameUsage(lines);
            })
            .catch(() => { if (!stale) setRenameUsage([t('common:roleRename.usageUnavailable')]); });
        return () => { stale = true; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [pendingRename, initialRole]);

    const saveRole = async (data: AppRole, allowRename: boolean) => {
        setFormError(null);

        // Prepare payload - convert assigned_groups string to array
        let assignedGroupsArray: string[] = [];
        if (Array.isArray(data.assigned_groups)) {
            assignedGroupsArray = data.assigned_groups;
        } else if (typeof data.assigned_groups === 'string') {
            assignedGroupsArray = (data.assigned_groups as string)
                .split(',')
                .map(g => g.trim())
                .filter(Boolean);
        }

        // Ensure approval_privileges values are always booleans (not null/undefined)
        const cleanedApprovalPrivileges: Record<string, boolean> = {};
        if (data.approval_privileges) {
            Object.entries(data.approval_privileges).forEach(([key, value]) => {
                // Convert any truthy/falsy value to explicit boolean
                cleanedApprovalPrivileges[key] = Boolean(value);
            });
        }

        // Ensure deployment_policy has proper types (arrays not null, booleans not undefined)
        let cleanedDeploymentPolicy = null;
        if (data.deployment_policy) {
            cleanedDeploymentPolicy = {
                allowed_catalogs: Array.isArray(data.deployment_policy.allowed_catalogs) 
                    ? data.deployment_policy.allowed_catalogs.filter(Boolean) 
                    : [],
                allowed_schemas: Array.isArray(data.deployment_policy.allowed_schemas) 
                    ? data.deployment_policy.allowed_schemas.filter(Boolean) 
                    : [],
                default_catalog: data.deployment_policy.default_catalog || null,
                default_schema: data.deployment_policy.default_schema || null,
                require_approval: Boolean(data.deployment_policy.require_approval),
                can_approve_deployments: Boolean(data.deployment_policy.can_approve_deployments),
            };
        }

        // A feature at None has no menu entry anyway: never store it as hidden.
        const hiddenNavFeatures = cleanHiddenNavFeatures(
            data.hidden_nav_features, data.feature_permissions, Object.keys(featuresConfig),
            NAV_ENTRY_FEATURES,
        );

        const basePayload: AppRole = {
            ...data,
            hidden_nav_features: hiddenNavFeatures,
            assigned_groups: assignedGroupsArray,
            assigned_users: Array.isArray(data.assigned_users) ? data.assigned_users : [],
            approval_privileges: cleanedApprovalPrivileges,
            deployment_policy: cleanedDeploymentPolicy,
        } as AppRole;

        try {
            let response;
            if (isEditMode) {
                const updatePayload: AppRole = {
                    ...basePayload,
                    id: initialRole!.id,
                    ...(allowRename ? { allow_rename: true } : {}),
                } as AppRole;
                response = await put<AppRole>(`/api/settings/roles/${updatePayload.id}`, updatePayload);
            } else {
                const { id, ...createPayloadWithoutId } = basePayload as any;
                response = await post<AppRole>('/api/settings/roles', createPayloadWithoutId);
            }

            // Check for API errors (already formatted as string by useApi hook)
            const saveError = roleSaveErrorText(response, t);
            if (saveError) {
                throw new Error(saveError);
            }

            const savedRoleData = response.data as AppRole;
            toast({
                title: t('common:status.success'),
                description: isEditMode
                    ? t('roles.messages.roleUpdated', { name: savedRoleData.name })
                    : t('roles.messages.roleCreated', { name: savedRoleData.name }),
            });
            reset(savedRoleData, { keepDirty: false });
            onSubmitSuccess();
            setTimeout(() => {
                onOpenChange(false);
            }, 0);

        } catch (err: any) {
            console.error('Error submitting role form:', err);
            const errorMsg = err.message || t('roles.messages.unexpectedError');
            setFormError(errorMsg);
            toast({ title: t('roles.messages.saveErrorTitle'), description: errorMsg, variant: 'destructive' });
        }
    };

    return (
        <>
        <Dialog open={isOpen} onOpenChange={handleCloseDialog}>
            <DialogContent className="max-w-2xl max-h-[90vh] flex flex-col">
                <DialogHeader>
                    <DialogTitle>
                        {isEditMode ? t('roles.dialog.editTitle', { name: initialRole?.name || t('roles.dialog.defaultRoleName') }) : t('roles.dialog.createTitle')}
                    </DialogTitle>
                    <DialogDescription>
                        {t('roles.dialog.description')}
                    </DialogDescription>
                </DialogHeader>

                <form onSubmit={handleSubmit(onSubmit)} className="flex-1 flex flex-col">
                    <Tabs defaultValue="general" className="flex-1 flex flex-col">
                        <TabsList className="w-full justify-start">
                            <TabsTrigger value="general">{t('roles.tabs.general')}</TabsTrigger>
                            <TabsTrigger value="privileges">{t('roles.tabs.privileges')}</TabsTrigger>
                            <TabsTrigger value="permissions">{t('roles.tabs.permissions')}</TabsTrigger>
                            <TabsTrigger value="deployment">{t('roles.tabs.deployment')}</TabsTrigger>
                            <TabsTrigger value="access-control">{t('roles.tabs.accessControl', 'Access Control')}</TabsTrigger>
                        </TabsList>

                        {/* General Tab */}
                        <TabsContent value="general" className="flex-1 mt-4">
                            <ScrollArea className="h-[calc(90vh-280px)]">
                                <div className="space-y-4 pr-4 px-1 py-1">
                                    {/* Basic Role Info */}
                                    <div>
                                        <Label htmlFor="name">{t('roles.general.roleName')}</Label>
                                        <Input
                                            id="name"
                                            {...register("name", { required: t('roles.general.roleNameRequired') })}
                                            readOnly={nameLocked}
                                            className={nameLocked ? "bg-muted" : ""}
                                        />
                                        {errors.name && <p className="text-sm text-red-600 mt-1">{errors.name.message}</p>}
                                        {isEditMode && (
                                            <div className="flex items-center justify-between gap-2 mt-1">
                                                <p className="text-xs text-muted-foreground">
                                                    {t(isBuiltInAdmin ? 'common:roleName.fixedAdmin' : canEditName ? 'common:roleName.adminHint' : 'common:roleName.locked')}
                                                </p>
                                                {canEditName && !nameEditing && (
                                                    <Button type="button" variant="link" size="sm" className="h-auto p-0" onClick={() => setNameEditing(true)}>
                                                        {t('common:roleName.edit')}
                                                    </Button>
                                                )}
                                            </div>
                                        )}
                                    </div>

                                    <div>
                                        <Label htmlFor="description">{t('roles.general.description')}</Label>
                                        <Textarea id="description" {...register("description")} />
                                    </div>

                                    <div>
                                        <Label htmlFor="assigned_groups">{t('roles.general.assignedGroups')}</Label>
                                        <Controller
                                            name="assigned_groups"
                                            control={control}
                                            render={({ field }) => {
                                                const value = normaliseAssignedGroups(field.value);
                                                return (
                                                    <PrincipalPicker
                                                        id="assigned_groups"
                                                        multiple
                                                        accepts={['group']}
                                                        value={value}
                                                        onChange={(next) => field.onChange(next)}
                                                        placeholder={t('roles.general.assignedGroupsPlaceholder')}
                                                        aria-label={t('roles.general.assignedGroups')}
                                                    />
                                                );
                                            }}
                                        />
                                        {errors.assigned_groups && <p className="text-sm text-red-600 mt-1">{errors.assigned_groups.message}</p>}
                                        <p className="text-xs text-muted-foreground mt-1">{t('roles.general.assignedGroupsHelp')}</p>
                                    </div>

                                    <div>
                                        <Label htmlFor="assigned_users">{t('roles.general.assignedUsers', 'Assigned Users')}</Label>
                                        <Controller
                                            name="assigned_users"
                                            control={control}
                                            render={({ field }) => {
                                                const value = Array.isArray(field.value) ? field.value : [];
                                                return (
                                                    <PrincipalPicker
                                                        id="assigned_users"
                                                        multiple
                                                        accepts={['user']}
                                                        value={value}
                                                        onChange={(next) => field.onChange(next)}
                                                        placeholder={t('roles.general.assignedUsersPlaceholder', 'Add users by email…')}
                                                        aria-label={t('roles.general.assignedUsers', 'Assigned Users')}
                                                    />
                                                );
                                            }}
                                        />
                                        <p className="text-xs text-muted-foreground mt-1">{t('roles.general.assignedUsersHelp', 'Individual users assigned to this role by email, in addition to any groups. Approving a role access request adds the requester here.')}</p>
                                    </div>
                                </div>
                            </ScrollArea>
                        </TabsContent>

                        {/* Privileges Tab */}
                        <TabsContent value="privileges" className="flex-1 mt-4">
                            <ScrollArea className="h-[calc(90vh-280px)]">
                                <div className="space-y-4 pr-4 px-1 py-1">
                                    {/* Home Sections Selection */}
                                    <div className="space-y-3">
                                        <h4 className="font-medium">{t('roles.privileges.homeSections.title')}</h4>
                                        <p className="text-xs text-muted-foreground">{t('roles.privileges.homeSections.description')}</p>
                                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                                            {Object.values(HomeSection).map(renderHomeSection)}
                                        </div>
                                    </div>

                                    {/* Approval Privileges */}
                                    <div className="space-y-3 pt-4 border-t">
                                        <h4 className="font-medium">{t('roles.privileges.approvalPrivileges.title')}</h4>
                                        <p className="text-xs text-muted-foreground">{t('roles.privileges.approvalPrivileges.description')}</p>
                                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                                            {Object.values(ApprovalEntity).map(entity => (
                                                <label key={entity} className="flex items-center gap-2 text-sm">
                                                    <input
                                                        type="checkbox"
                                                        {...register(`approval_privileges.${entity}` as const)}
                                                        defaultChecked={Boolean(defaultValues.approval_privileges?.[entity as keyof typeof defaultValues.approval_privileges])}
                                                    />
                                                    <span>{entity.replace('_', ' ').toLowerCase().replace(/\b\w/g, c => c.toUpperCase())}</span>
                                                </label>
                                            ))}
                                        </div>
                                    </div>

                                    {/* Import Privileges */}
                                    <div className="space-y-3 pt-4 border-t">
                                        <h4 className="font-medium">{t('roles.privileges.importPrivileges.title', 'Import Privileges')}</h4>
                                        <p className="text-xs text-muted-foreground">
                                            {t('roles.privileges.importPrivileges.description', 'Grant this role abilities beyond the default import toggles.')}
                                        </p>
                                        <label className="flex items-center gap-2 text-sm">
                                            <input
                                                type="checkbox"
                                                {...register('can_adopt_entity_ids')}
                                                defaultChecked={Boolean(defaultValues.can_adopt_entity_ids)}
                                            />
                                            <span>{t('roles.privileges.importPrivileges.adoptEntityIds', 'Adopt entity IDs on import')}</span>
                                        </label>
                                    </div>

                                    {/* Admin Role Flag */}
                                    <div className="space-y-3 pt-4 border-t">
                                        <h4 className="font-medium">{t('roles.privileges.adminRole.title', 'Admin Role')}</h4>
                                        <p className="text-xs text-muted-foreground">
                                            {t('roles.privileges.adminRole.description', 'Mark this role as the admin role. Only one role should be marked as admin.')}
                                        </p>
                                        <label className="flex items-center gap-2 text-sm">
                                            <input
                                                type="checkbox"
                                                {...register('is_admin')}
                                                defaultChecked={Boolean(defaultValues.is_admin)}
                                            />
                                            <span>{t('roles.privileges.adminRole.label', 'This is the admin role')}</span>
                                        </label>
                                    </div>

                                </div>
                            </ScrollArea>
                        </TabsContent>

                        {/* Permissions Tab */}
                        <TabsContent value="permissions" className="flex-1 mt-4">
                            <ScrollArea className="h-[calc(90vh-280px)]">
                                <div className="space-y-4 pr-4 px-1 py-1">
                                    {/* Feature Permissions, grouped by sidebar area */}
                                    <div className="space-y-3">
                                        <h4 className="font-medium">{t('roles.permissions.featurePermissions.title')}</h4>
                                        <p className="text-xs text-muted-foreground">{t('roles.permissions.featurePermissions.description')}</p>
                                        <RoleNavColumnHeader />

                                        {(() => {
                                            const orderedFeatureById = new Map(orderedFeatures.map(f => [f.id, f]));
                                            // Bucket features into groups defined by the backend config,
                                            // skipping any flagged hidden_from_role_dialog (backend-only
                                            // permissions that have no end-user UI surface).
                                            const grouped = new Map<PermissionGroup, [string, FeatureConfig][]>();
                                            for (const [id, conf] of Object.entries(featuresConfig)) {
                                                if (conf.hidden_from_role_dialog) continue;
                                                const g = (conf.group ?? 'Other') as PermissionGroup;
                                                if (!grouped.has(g)) grouped.set(g, []);
                                                grouped.get(g)!.push([id, conf]);
                                            }

                                            const sortByName = (a: [string, FeatureConfig], b: [string, FeatureConfig]) =>
                                                (a[1].name || a[0]).localeCompare(b[1].name || b[0]);

                                            // Each top-level group (Discover/Build/Govern/Deploy) is
                                            // ordered to match the main-menu nav order. We rank each
                                            // permission by its index in `orderedFeatures` (the nav
                                            // config). Permissions that don't appear in the nav (e.g.
                                            // cross-cutting consumption-side perms like `business-owners`,
                                            // `comments`, `audit`) fall to the bottom of their group in
                                            // alphabetical order.
                                            const navRank = new Map<string, number>();
                                            orderedFeatures.forEach((f, idx) => {
                                                const permId = f.permissionId || f.id;
                                                if (!navRank.has(permId)) navRank.set(permId, idx);
                                            });
                                            const sortByNavOrder = (a: [string, FeatureConfig], b: [string, FeatureConfig]) => {
                                                const ra = navRank.has(a[0]) ? navRank.get(a[0])! : Number.MAX_SAFE_INTEGER;
                                                const rb = navRank.has(b[0]) ? navRank.get(b[0])! : Number.MAX_SAFE_INTEGER;
                                                if (ra !== rb) return ra - rb;
                                                return sortByName(a, b);
                                            };

                                            // Non-Settings groups follow nav order; Settings has bespoke
                                            // sub-group ordering handled separately below.
                                            for (const [g, items] of grouped) {
                                                if (g !== 'Settings') items.sort(sortByNavOrder);
                                            }

                                            // Within each non-Settings group, split into "sidebar
                                            // items" (have a nav entry) and "cross-cutting items"
                                            // (no sidebar entry — surfaced inline). Cross-cutting
                                            // items are flagged on the backend config so the role
                                            // editor can render them under a separate "Background"
                                            // heading to distinguish them from the main sidebar
                                            // features.
                                            const splitCrossCutting = (
                                                items: [string, FeatureConfig][],
                                            ): {
                                                sidebar: [string, FeatureConfig][];
                                                crossCutting: [string, FeatureConfig][];
                                            } => {
                                                const sidebar: [string, FeatureConfig][] = [];
                                                const crossCutting: [string, FeatureConfig][] = [];
                                                for (const entry of items) {
                                                    if (entry[1].cross_cutting) {
                                                        crossCutting.push(entry);
                                                    } else {
                                                        sidebar.push(entry);
                                                    }
                                                }
                                                crossCutting.sort(sortByName);
                                                return { sidebar, crossCutting };
                                            };

                                            const groupLabelKey = (g: PermissionGroup) => {
                                                switch (g) {
                                                    case 'Discover': return 'roles.permissions.groups.discover';
                                                    case 'Build': return 'roles.permissions.groups.build';
                                                    case 'Govern': return 'roles.permissions.groups.govern';
                                                    case 'Deploy': return 'roles.permissions.groups.deploy';
                                                    case 'Settings': return 'roles.permissions.groups.settings';
                                                    case 'Other': return 'roles.permissions.groups.other';
                                                }
                                            };

                                            const renderRow = (
                                                featureId: string,
                                                featureConf: FeatureConfig,
                                            ) => {
                                                const navFeature = orderedFeatureById.get(featureId);
                                                const label = featureConf.name || navFeature?.name || featureId;
                                                const description = navFeature?.description ?? '';
                                                const allowedLevels = Array.isArray(featureConf.allowed_levels) ? featureConf.allowed_levels : [];
                                                return (
                                                    <React.Fragment key={featureId}>
                                                    <div className={FEATURE_ROW_CLASS}>
                                                        <Label htmlFor={`permissions-${featureId}`} className="text-sm font-normal flex-1">
                                                            {label}
                                                            {description && <p className="text-xs text-muted-foreground">{description}</p>}
                                                        </Label>
                                                        <div className="w-auto">
                                                            <Controller
                                                                name={`feature_permissions.${featureId}`}
                                                                control={control}
                                                                render={({ field }) => (
                                                                    <Select
                                                                        value={field.value || FeatureAccessLevel.NONE}
                                                                        onValueChange={field.onChange}
                                                                        disabled={allowedLevels.length === 0}
                                                                    >
                                                                        <SelectTrigger id={`permissions-${featureId}`} className="w-[180px]">
                                                                            <SelectValue placeholder={t('roles.permissions.selectAccessPlaceholder')} />
                                                                        </SelectTrigger>
                                                                        <SelectContent>
                                                                            {allowedLevels.length > 0 ? (
                                                                                [...allowedLevels]
                                                                                    .sort((a, b) => (ACCESS_LEVEL_ORDER[a] ?? -1) - (ACCESS_LEVEL_ORDER[b] ?? -1))
                                                                                    .map(level => (
                                                                                        <SelectItem key={level} value={level}>
                                                                                            {level}
                                                                                        </SelectItem>
                                                                                    ))
                                                                            ) : (
                                                                                <SelectItem value="none" disabled>{t('roles.permissions.noLevels')}</SelectItem>
                                                                            )}
                                                                        </SelectContent>
                                                                    </Select>
                                                                )}
                                                            />
                                                        </div>
                                                        {renderNavCell(featureId, label)}
                                                    </div>
                                                    {renderNavEntryRows(featureId)}
                                                    </React.Fragment>
                                                );
                                            };

                                            // Tailwind classes for a top-level section block. The first
                                            // section sits flush; every subsequent section gets a divider
                                            // line and spacing above it.
                                            const sectionClass = 'space-y-1 pt-6 mt-6 border-t border-gray-200 dark:border-gray-700 first:pt-0 first:mt-0 first:border-t-0';
                                            // Sub-section (inside the Settings group) — slightly tighter
                                            // spacing but still divided from its predecessor.
                                            const subSectionClass = 'space-y-1 pt-4 mt-4 border-t border-gray-200 dark:border-gray-700 first:pt-0 first:mt-0 first:border-t-0';

                                            // Special renderer for the Settings group: parent gate at the
                                            // top, then each sub-group rendered as its own "Settings — X"
                                            // heading mirroring the Settings sidebar layout.
                                            const renderSettingsGroup = (items: [string, FeatureConfig][]): React.ReactElement => {
                                                const byId = new Map(items);
                                                const parent = byId.get('settings');
                                                const consumed = new Set<string>();
                                                if (parent) consumed.add('settings');

                                                const settingsLabel = t(groupLabelKey('Settings'), 'Settings');

                                                return (
                                                    <div key="Settings" className={sectionClass}>
                                                        <h5 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-1">
                                                            {settingsLabel}
                                                        </h5>
                                                        {parent && renderRow('settings', parent)}
                                                        {SETTINGS_SUB_GROUPS.map(sub => {
                                                            const subItems = sub.items
                                                                .map(id => {
                                                                    const conf = byId.get(id);
                                                                    if (conf) consumed.add(id);
                                                                    return conf ? ([id, conf] as [string, FeatureConfig]) : null;
                                                                })
                                                                .filter((x): x is [string, FeatureConfig] => x !== null);
                                                            if (subItems.length === 0) return null;
                                                            const subTitle = t(sub.titleKey, sub.defaultTitle);
                                                            return (
                                                                <div key={sub.defaultTitle} className={subSectionClass}>
                                                                    <h6 className="text-sm font-medium text-foreground mb-1">
                                                                        {`${settingsLabel} — ${subTitle}`}
                                                                    </h6>
                                                                    {subItems.map(([id, conf]) => renderRow(id, conf))}
                                                                </div>
                                                            );
                                                        })}
                                                        {/* Any Settings-group items not classified into one of the
                                                            sub-groups above fall here. In practice these are the
                                                            cross-cutting perms that don't have a sidebar entry
                                                            (e.g. business-owners). They render under a
                                                            "Background" heading to distinguish from sidebar
                                                            pages. */}
                                                        {(() => {
                                                            const leftovers = items
                                                                .filter(([id]) => !consumed.has(id))
                                                                .sort(sortByName);
                                                            if (leftovers.length === 0) return null;
                                                            return (
                                                                <div key="settings-background" className={subSectionClass}>
                                                                    <h6 className="text-sm font-medium text-foreground mb-1">
                                                                        {`${settingsLabel} — ${t('roles.permissions.crossCutting', 'Background')}`}
                                                                    </h6>
                                                                    {leftovers.map(([id, conf]) => renderRow(id, conf))}
                                                                </div>
                                                            );
                                                        })()}
                                                    </div>
                                                );
                                            };

                                            const sections: React.ReactElement[] = [];
                                            for (const g of PERMISSION_GROUP_ORDER) {
                                                const items = grouped.get(g);
                                                if (!items || items.length === 0) continue;
                                                if (g === 'Settings') {
                                                    sections.push(renderSettingsGroup(items));
                                                    continue;
                                                }
                                                const groupLabel = t(groupLabelKey(g), g);
                                                const { sidebar, crossCutting } = splitCrossCutting(items);
                                                sections.push(
                                                    <div key={g} className={sectionClass}>
                                                        <h5 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-1">
                                                            {groupLabel}
                                                        </h5>
                                                        {sidebar.map(([id, conf]) => renderRow(id, conf))}
                                                        {crossCutting.length > 0 && (
                                                            <div className={subSectionClass}>
                                                                <h6 className="text-sm font-medium text-foreground mb-1">
                                                                    {`${groupLabel} — ${t('roles.permissions.crossCutting', 'Background')}`}
                                                                </h6>
                                                                {crossCutting.map(([id, conf]) => renderRow(id, conf))}
                                                            </div>
                                                        )}
                                                    </div>
                                                );
                                            }

                                            if (Object.keys(featuresConfig).length === 0) {
                                                return <p className="text-sm text-muted-foreground">{t('roles.permissions.noFeaturesLoaded')}</p>;
                                            }
                                            return sections;
                                        })()}
                                    </div>
                                </div>
                            </ScrollArea>
                        </TabsContent>

                        {/* Deployment Tab */}
                        <TabsContent value="deployment" className="flex-1 mt-4">
                            <ScrollArea className="h-[calc(90vh-280px)]">
                                <div className="space-y-4 pr-4 px-1 py-1">
                                    <div className="space-y-3">
                                        <h4 className="font-medium">{t('roles.deployment.title')}</h4>
                                        <p className="text-xs text-muted-foreground">
                                            {t('roles.deployment.description')}
                                        </p>
                                        
                                        <div className="space-y-3 pt-2">
                                            {/* Allowed Catalogs */}
                                            <div>
                                                <Label htmlFor="deployment_policy_catalogs">{t('roles.deployment.allowedCatalogs.label')}</Label>
                                                <Controller
                                                    name="deployment_policy.allowed_catalogs"
                                                    control={control}
                                                    render={({ field }) => (
                                                        <Input
                                                            id="deployment_policy_catalogs"
                                                            placeholder={t('roles.deployment.allowedCatalogs.placeholder')}
                                                            value={Array.isArray(field.value) ? field.value.join(', ') : ''}
                                                            onChange={(e) => {
                                                                const catalogs = e.target.value.split(',').map(c => c.trim()).filter(Boolean);
                                                                field.onChange(catalogs);
                                                            }}
                                                        />
                                                    )}
                                                />
                                                <p className="text-xs text-muted-foreground mt-1">
                                                    {t('roles.deployment.allowedCatalogs.help')}
                                                </p>
                                            </div>
                                            
                                            {/* Allowed Schemas */}
                                            <div>
                                                <Label htmlFor="deployment_policy_schemas">{t('roles.deployment.allowedSchemas.label')}</Label>
                                                <Controller
                                                    name="deployment_policy.allowed_schemas"
                                                    control={control}
                                                    render={({ field }) => (
                                                        <Input
                                                            id="deployment_policy_schemas"
                                                            placeholder={t('roles.deployment.allowedSchemas.placeholder')}
                                                            value={Array.isArray(field.value) ? field.value.join(', ') : ''}
                                                            onChange={(e) => {
                                                                const schemas = e.target.value.split(',').map(s => s.trim()).filter(Boolean);
                                                                field.onChange(schemas);
                                                            }}
                                                        />
                                                    )}
                                                />
                                                <p className="text-xs text-muted-foreground mt-1">
                                                    {t('roles.deployment.allowedSchemas.help')}
                                                </p>
                                            </div>
                                            
                                            {/* Default Catalog/Schema */}
                                            <div className="grid grid-cols-2 gap-3">
                                                <div>
                                                    <Label htmlFor="deployment_policy_default_catalog">{t('roles.deployment.defaultCatalog.label')}</Label>
                                                    <Input
                                                        id="deployment_policy_default_catalog"
                                                        {...register('deployment_policy.default_catalog')}
                                                        placeholder={t('roles.deployment.defaultCatalog.placeholder')}
                                                    />
                                                    <p className="text-xs text-muted-foreground mt-1">{t('roles.deployment.defaultCatalog.help')}</p>
                                                </div>
                                                <div>
                                                    <Label htmlFor="deployment_policy_default_schema">{t('roles.deployment.defaultSchema.label')}</Label>
                                                    <Input
                                                        id="deployment_policy_default_schema"
                                                        {...register('deployment_policy.default_schema')}
                                                        placeholder={t('roles.deployment.defaultSchema.placeholder')}
                                                    />
                                                    <p className="text-xs text-muted-foreground mt-1">{t('roles.deployment.defaultSchema.help')}</p>
                                                </div>
                                            </div>
                                            
                                            {/* Approval Settings */}
                                            <div className="space-y-2 pt-2">
                                                <label className="flex items-center gap-2 text-sm">
                                                    <input
                                                        type="checkbox"
                                                        {...register('deployment_policy.require_approval')}
                                                        defaultChecked={Boolean(defaultValues.deployment_policy?.require_approval)}
                                                    />
                                                    <span>{t('roles.deployment.requireApproval')}</span>
                                                </label>
                                                <label className="flex items-center gap-2 text-sm">
                                                    <input
                                                        type="checkbox"
                                                        {...register('deployment_policy.can_approve_deployments')}
                                                        defaultChecked={Boolean(defaultValues.deployment_policy?.can_approve_deployments)}
                                                    />
                                                    <span>{t('roles.deployment.canApprove')}</span>
                                                </label>
                                            </div>
                                        </div>
                                    </div>
                                </div>
                            </ScrollArea>
                        </TabsContent>

                        {/* Access Control Tab */}
                        <TabsContent value="access-control" className="flex-1 mt-4">
                            <ScrollArea className="h-[calc(90vh-280px)]">
                                <div className="space-y-6 pr-4 px-1 py-1">
                                    {/* Requestable By Roles */}
                                    <div className="space-y-3">
                                        <h4 className="font-medium">{t('roles.accessControl.requestableBy.title', 'Who can request this role?')}</h4>
                                        <p className="text-xs text-muted-foreground">
                                            {t('roles.accessControl.requestableBy.description', 'Select which roles are allowed to request access to this role. Users with these roles will see this role in their requestable roles list.')}
                                        </p>
                                        <Controller
                                            name="requestable_by_roles"
                                            control={control}
                                            render={({ field }) => {
                                                const selectedRoles = field.value || [];
                                                const toggleRole = (roleId: string) => {
                                                    if (selectedRoles.includes(roleId)) {
                                                        field.onChange(selectedRoles.filter((r: string) => r !== roleId));
                                                    } else {
                                                        field.onChange([...selectedRoles, roleId]);
                                                    }
                                                };
                                                return (
                                                    <div className="space-y-2 border rounded-md p-3 bg-muted/30">
                                                        {/* Special "No Role" option */}
                                                        <label className="flex items-center gap-2 text-sm p-2 rounded hover:bg-muted cursor-pointer">
                                                            <Checkbox
                                                                checked={selectedRoles.includes(NO_ROLE_SENTINEL)}
                                                                onCheckedChange={() => toggleRole(NO_ROLE_SENTINEL)}
                                                            />
                                                            <span className="font-medium text-primary">
                                                                {t('roles.accessControl.noRole', 'Users with no role (new users)')}
                                                            </span>
                                                        </label>
                                                        <div className="border-t my-2" />
                                                        {/* Available roles (excluding current role being edited) */}
                                                        {availableRoles
                                                            .filter(r => r.id !== initialRole?.id)
                                                            .map(role => (
                                                                <label key={role.id} className="flex items-center gap-2 text-sm p-2 rounded hover:bg-muted cursor-pointer">
                                                                    <Checkbox
                                                                        checked={selectedRoles.includes(role.id)}
                                                                        onCheckedChange={() => toggleRole(role.id)}
                                                                    />
                                                                    <span>{role.name}</span>
                                                                    {role.description && (
                                                                        <span className="text-xs text-muted-foreground ml-1">- {role.description}</span>
                                                                    )}
                                                                </label>
                                                            ))
                                                        }
                                                        {availableRoles.length === 0 && (
                                                            <p className="text-sm text-muted-foreground italic">
                                                                {t('roles.accessControl.noRolesAvailable', 'No other roles available')}
                                                            </p>
                                                        )}
                                                    </div>
                                                );
                                            }}
                                        />
                                    </div>

                                    {/* Approver Roles */}
                                    <div className="space-y-3 pt-4 border-t">
                                        <h4 className="font-medium">{t('roles.accessControl.approvers.title', 'Who can approve requests for this role?')}</h4>
                                        <p className="text-xs text-muted-foreground">
                                            {t('roles.accessControl.approvers.description', 'Select which roles can approve access requests for this role. Users with these roles will receive notifications when someone requests this role.')}
                                        </p>
                                        <Controller
                                            name="approver_roles"
                                            control={control}
                                            render={({ field }) => {
                                                const selectedApprovers = field.value || [];
                                                const toggleApprover = (roleId: string) => {
                                                    if (selectedApprovers.includes(roleId)) {
                                                        field.onChange(selectedApprovers.filter((r: string) => r !== roleId));
                                                    } else {
                                                        field.onChange([...selectedApprovers, roleId]);
                                                    }
                                                };
                                                return (
                                                    <div className="space-y-2 border rounded-md p-3 bg-muted/30">
                                                        {/* Available roles (including Admin as default approver) */}
                                                        {availableRoles
                                                            .filter(r => r.id !== initialRole?.id)
                                                            .map(role => (
                                                                <label key={role.id} className="flex items-center gap-2 text-sm p-2 rounded hover:bg-muted cursor-pointer">
                                                                    <Checkbox
                                                                        checked={selectedApprovers.includes(role.id)}
                                                                        onCheckedChange={() => toggleApprover(role.id)}
                                                                    />
                                                                    <span>{role.name}</span>
                                                                    {role.name === 'Admin' && (
                                                                        <span className="text-xs bg-primary/10 text-primary px-1.5 py-0.5 rounded">
                                                                            {t('roles.accessControl.defaultApprover', 'Default')}
                                                                        </span>
                                                                    )}
                                                                </label>
                                                            ))
                                                        }
                                                        {availableRoles.length === 0 && (
                                                            <p className="text-sm text-muted-foreground italic">
                                                                {t('roles.accessControl.noRolesAvailable', 'No other roles available')}
                                                            </p>
                                                        )}
                                                    </div>
                                                );
                                            }}
                                        />
                                        <p className="text-xs text-muted-foreground mt-2">
                                            {t('roles.accessControl.approvers.hint', 'If no approvers are selected, requests will be sent to Admin by default.')}
                                        </p>
                                    </div>
                                </div>
                            </ScrollArea>
                        </TabsContent>
                    </Tabs>

                    {/* Form Error Display */}
                    {formError && (
                        <Alert variant="destructive" className="mt-4">
                            <AlertCircle className="h-4 w-4" />
                            <AlertDescription>{formError}</AlertDescription>
                        </Alert>
                    )}

                    <DialogFooter className="pt-4 border-t mt-4">
                        <Button type="button" variant="outline" onClick={() => handleCloseDialog(false)} disabled={submitting}>{t('roles.actions.cancel')}</Button>
                        <Button type="submit" disabled={submitting}>
                            {submitting ? <ActionSpinner className="mr-2" /> : null}
                            {isEditMode ? t('roles.actions.update') : t('roles.actions.create')}
                        </Button>
                    </DialogFooter>
                </form>
            </DialogContent>
        </Dialog>
        <RoleRenameDialog
            open={pendingRename !== null}
            oldName={initialRole?.name ?? ''}
            newName={pendingRename?.name ?? ''}
            usage={pendingRename ? renameUsage : null}
            isSubmitting={submitting}
            onOpenChange={(open) => { if (!open && !renameSubmitting) setPendingRename(null); }}
            onConfirm={confirmRename}
        />
        </>
    );
};

export default RoleFormDialog; 