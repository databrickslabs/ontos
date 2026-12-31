import {
    FileTextIcon,
    Network,
    Users,
    CheckCircle,
    Globe,
    Lock,
    ShieldCheck,
    FolderKanban,
    ClipboardCheck,
    Search,
    Package,
    BookOpen,
    Box,
    ShoppingCart,
    ClipboardList,
    Sparkles,
    Gauge,
    type LucideIcon,
  } from 'lucide-react';
  
  export type FeatureMaturity = 'ga' | 'beta' | 'alpha';
  export type FeatureGroup = 'Discover' | 'Build' | 'Govern' | 'Deploy';
  
  export interface FeatureConfig {
    id: string;
    name: string;
    path: string;
    description: string;
    icon: LucideIcon;
    group: FeatureGroup;
    maturity: FeatureMaturity;
    showInLanding?: boolean;
    /** When set, permission checks use this feature ID instead of `id`. */
    permissionId?: string;
    /**
     * The id of the role's "show in navigation" flag when it differs from the permission id
     * (Marketplace and My Products have their own flags but follow the Products permission).
     */
    navId?: string;
  }
  
  export const features: FeatureConfig[] = [
    // Discover - Find and explore data
    {
      id: 'marketplace',
      name: 'Marketplace',
      path: '/marketplace',
      description: 'Browse and subscribe to available data products.',
      icon: ShoppingCart,
      group: 'Discover',
      maturity: 'ga',
      showInLanding: false,
      permissionId: 'data-products',
      navId: 'marketplace',
    },
    {
      id: 'search',
      name: 'Search',
      path: '/search',
      description: 'Search across data products, contracts, and knowledge graph.',
      icon: Search,
      group: 'Discover',
      maturity: 'ga',
      showInLanding: false,
    },
    {
      id: 'data-catalog',
      name: 'Data Catalog',
      path: '/data-catalog',
      description: 'Browse Unity Catalog assets, search columns, and analyze lineage.',
      icon: BookOpen,
      group: 'Discover',
      maturity: 'ga',
      showInLanding: true,
    },
    // Build - Create and manage data assets
    {
      id: 'assets',
      name: 'Assets',
      path: '/assets',
      description: 'Catalog and manage data and analytics assets with identity, metadata, and relationships.',
      icon: Box,
      group: 'Build',
      maturity: 'ga',
      showInLanding: true,
    },
    {
      id: 'metadata-generation',
      name: 'Metadata Generation',
      path: '/metadata-generation',
      description: 'Generate, review and apply Unity Catalog descriptions with dbxmetagen.',
      icon: Sparkles,
      group: 'Build',
      maturity: 'alpha',
      showInLanding: false,
    },
    {
      id: 'concepts',
      name: 'Concepts',
      path: '/concepts',
      description: 'Browse, search, and manage business concepts, schemes, and hierarchies.',
      icon: Network,
      group: 'Build',
      maturity: 'ga',
      showInLanding: true,
      permissionId: 'semantic-models',
    },
    {
      id: 'data-contracts',
      name: 'Contracts',
      path: '/data-contracts',
      description: 'Define and enforce technical metadata standards.',
      icon: FileTextIcon,
      group: 'Build',
      maturity: 'ga',
      showInLanding: true,
    },
    {
      id: 'data-products',
      name: 'Products',
      path: '/data-products',
      description: 'Group and manage related Databricks assets with tags.',
      icon: Package,
      group: 'Build',
      maturity: 'ga',
      showInLanding: true,
    },
    {
      id: 'my-products',
      name: 'My Products',
      path: '/my-products',
      description: 'View and manage your subscribed data products.',
      icon: ShoppingCart,
      group: 'Build',
      maturity: 'ga',
      showInLanding: false,
      permissionId: 'data-products',
      navId: 'my-products',
    },
    {
      id: 'my-requests',
      name: 'My Requests',
      path: '/my-requests',
      description: 'Track your pending and completed requests.',
      icon: ClipboardList,
      group: 'Build',
      maturity: 'ga',
      showInLanding: false,
    },
    // Govern - Monitor and comply
    {
      id: 'compliance',
      name: 'Compliance',
      path: '/compliance',
      description: 'Create, verify compliance rules, and calculate scores.',
      icon: CheckCircle,
      group: 'Govern',
      maturity: 'beta',
      showInLanding: true,
    },
    {
      id: 'maturity-scorecard',
      name: 'Maturity scorecard',
      path: '/maturity-scorecard',
      description: 'Coverage of maturity levels by domain, catalog and schema.',
      icon: Gauge,
      group: 'Govern',
      maturity: 'beta',
      showInLanding: false,
      // No permission of its own: it counts the assets the user may read
      permissionId: 'assets',
    },
    {
      id: 'master-data',
      name: 'Master Data Management',
      path: '/master-data',
      description: 'Build a golden record of your data.',
      icon: Users,
      group: 'Govern',
      maturity: 'beta',
      showInLanding: true,
    },
    {
      id: 'data-asset-reviews',
      name: 'Asset Reviews',
      path: '/data-asset-reviews',
      description: 'Review and approve Databricks assets like tables, views, and functions.',
      icon: ClipboardCheck,
      group: 'Govern',
      maturity: 'beta',
      showInLanding: true,
    },
    {
      id: 'security-features',
      name: 'Security Features',
      path: '/security-features',
      description: 'Enable advanced security like differential privacy.',
      icon: Lock,
      group: 'Govern',
      maturity: 'alpha',
      showInLanding: true,
    },
    {
      id: 'access-policies',
      name: 'Access Policies',
      path: '/access-policies',
      description: 'Define who may do what on which data as W3C ODRL policies, audiences and asset collections.',
      icon: ShieldCheck,
      group: 'Govern',
      maturity: 'alpha',
      showInLanding: true,
    },
    {
      id: 'authority-resolution',
      name: 'Authority Resolution',
      path: '/authority-resolution',
      description: 'Author Authority Relations (ARF) and resolve agent decisions against them.',
      icon: ClipboardCheck,
      group: 'Govern',
      maturity: 'beta',
      showInLanding: true,
    },
    // Deploy - Operationalize
    {
      id: 'estate-manager',
      name: 'Estate Manager',
      path: '/estate-manager',
      description: 'Manage multiple Databricks instances across regions and clouds.',
      icon: Globe,
      group: 'Deploy',
      maturity: 'alpha',
      showInLanding: true,
    },
    {
      id: 'catalog-commander',
      name: 'Catalog Commander',
      path: '/catalog-commander',
      description: 'Side-by-side catalog explorer for asset management.',
      icon: FolderKanban,
      group: 'Deploy',
      maturity: 'alpha',
      showInLanding: true,
    },
  ];
  
  // Helper function to get feature by path
  export const getFeatureByPath = (path: string): FeatureConfig | undefined =>
    features.find((feature) => feature.path === path);
  
  // Helper function to get feature name by path (for breadcrumbs)
  export const getFeatureNameByPath = (pathSegment: string): string => {
      const feature = features.find(f => f.path === `/${pathSegment}` || f.path === pathSegment);
      return feature?.name || pathSegment;
  };
  
  /**
   * The id of the role flag that shows or hides a menu entry: its own `navId`, else its
   * permission id, else its id.
   */
  export const getNavFeatureId = (feature: FeatureConfig): string =>
    feature.navId || feature.permissionId || feature.id;

  /**
   * Menu entries with their own flag (`navId`) -> the feature whose access level decides
   * whether they can show. Mirrors NAV_ENTRY_FEATURES of the backend.
   */
  export const NAV_ENTRY_FEATURES: Readonly<Record<string, string>> = Object.fromEntries(
    features
      .filter((feature) => feature.navId)
      .map((feature) => [feature.navId as string, feature.permissionId || feature.id]),
  );

  /**
   * Whether the user's roles hide this entry from the menus (#1325). Visibility only:
   * the page stays reachable by link when the user has access.
   */
  export const isHiddenInNav = (
      feature: FeatureConfig,
      hiddenFeatures: ReadonlySet<string> | readonly string[] = [],
  ): boolean => {
      const id = getNavFeatureId(feature);
      return hiddenFeatures instanceof Set
          ? hiddenFeatures.has(id)
          : (hiddenFeatures as readonly string[]).includes(id);
  };

  // Helper function to group features for navigation
  export const getNavigationGroups = (
      allowedMaturities: FeatureMaturity[] = ['ga'],
      hiddenFeatures: ReadonlySet<string> | readonly string[] = [],
    ): { name: FeatureGroup; items: FeatureConfig[] }[] => {
      const grouped: { [key in FeatureGroup]?: FeatureConfig[] } = {};
  
      features
        .filter((feature) => allowedMaturities.includes(feature.maturity))
        .filter((feature) => !isHiddenInNav(feature, hiddenFeatures))
        .forEach((feature) => {
          if (!grouped[feature.group]) {
            grouped[feature.group] = [];
          }
          grouped[feature.group]?.push(feature);
        });
  
      const groupOrder: FeatureGroup[] = ['Discover', 'Build', 'Govern', 'Deploy'];
  
      return groupOrder
          .map(groupName => ({
              name: groupName,
              items: grouped[groupName] || []
          }))
          .filter(group => group.items.length > 0);
    };
  
  // Helper function to get features for landing pages (Home, About)
  export const getLandingPageFeatures = (
      allowedMaturities: FeatureMaturity[] = ['ga'],
      hiddenFeatures: ReadonlySet<string> | readonly string[] = [],
  ): FeatureConfig[] => {
      return features.filter(
          (feature) =>
          feature.showInLanding && allowedMaturities.includes(feature.maturity)
          && !isHiddenInNav(feature, hiddenFeatures)
      );
  };
