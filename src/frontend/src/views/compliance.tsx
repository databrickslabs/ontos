import { useState, useEffect, useCallback, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { useToast } from '@/hooks/use-toast';
import { 
  Plus, 
  Scale, 
  MoreHorizontal, 
  HelpCircle,
} from 'lucide-react';
import { useNavigate, useLocation, useSearchParams, Link } from 'react-router-dom';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ColumnDef } from "@tanstack/react-table";
import { useApi } from '@/hooks/use-api';
import useBreadcrumbStore from '@/stores/breadcrumb-store';
import { DataTable } from '@/components/ui/data-table';
import {
  ListViewSkeleton,
  StatCardsSkeleton,
} from '@/components/common/list-view-skeleton';
import { complianceRunScoreText, complianceScoreColor } from '@/lib/compliance-run-warning';
import { formatRuleWarning, type RuleWarning } from '@/lib/compliance-rule-warnings';
import { complianceSaveErrorText } from '@/lib/compliance-save-error';
import { NotifyRecipientInsert } from '@/components/compliance/notify-recipient-insert';
import { LlmCheckTester } from '@/components/compliance/llm-check-tester';

// general: scored by runs. maturity: the gates of Maturity Levels, never scored here.
type PolicyKind = 'general' | 'maturity';
// The page's tab: one kind, or all of them (?kind=)
type KindTab = PolicyKind | 'all';
const KIND_TABS: KindTab[] = ['general', 'maturity', 'all'];

function kindFromUrl(raw: string | null): KindTab {
  return KIND_TABS.includes(raw as KindTab) ? (raw as KindTab) : 'general';
}

interface CompliancePolicy {
  id: string; // UUID
  name: string;
  description: string;
  failure_message?: string;  // Human-readable message shown when policy fails
  rule: string;
  compliance: number | null; // null: no recent run has a score
  history: number[];
  created_at: string;
  updated_at: string;
  is_active: boolean;
  severity: 'low' | 'medium' | 'high' | 'critical';
  category: string;
  kind: PolicyKind;
  warnings?: RuleWarning[]; // returned by create/update when the rule cannot work as written
}

interface ComplianceStats {
  overall_compliance: number | null; // null: no policy has a score
  active_policies: number;
  critical_issues: number;
  scored_policies?: number; // active policies the overall score averages
  not_yet_run?: number; // active policies without any run (not in the score)
}

interface ComplianceApiResponse {
  policies: CompliancePolicy[];
  stats: ComplianceStats;
  kind_counts?: Partial<Record<PolicyKind, number>>;
}

export default function Compliance() {
  const { t } = useTranslation(['compliance', 'common']);
  const { toast } = useToast();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const { get: apiGet, post: apiPost, put: apiPut, delete: apiDeleteApi, loading: apiIsLoading } = useApi();
  const setStaticSegments = useBreadcrumbStore((state) => state.setStaticSegments);
  const setDynamicTitle = useBreadcrumbStore((state) => state.setDynamicTitle);
  const [searchParams, setSearchParams] = useSearchParams();
  const kindTab = kindFromUrl(searchParams.get('kind'));
  const [policies, setPolicies] = useState<CompliancePolicy[]>([]);
  const [kindCounts, setKindCounts] = useState<Record<PolicyKind, number>>({ general: 0, maturity: 0 });
  const [stats, setStats] = useState<ComplianceStats>({
    overall_compliance: 0,
    active_policies: 0,
    critical_issues: 0,
    scored_policies: 0,
    not_yet_run: 0,
  });
  const [selectedPolicy, setSelectedPolicy] = useState<CompliancePolicy | null>(null);
  const [isDialogOpen, setIsDialogOpen] = useState(false);
  const [componentError, setComponentError] = useState<string | null>(null);
  const ruleRef = useRef<HTMLTextAreaElement>(null);

  const loadPolicies = useCallback(async () => {
    setComponentError(null);
    const emptyStats: ComplianceStats = {
      overall_compliance: 0,
      active_policies: 0,
      critical_issues: 0,
      scored_policies: 0,
      not_yet_run: 0,
    };
    try {
      const response = await apiGet<ComplianceApiResponse>(`/api/compliance/policies?kind=${kindTab}`);
      if (response.error) {
        throw new Error(response.error);
      }
      if (response.data) {
        setPolicies(response.data.policies || []);
        setStats(response.data.stats || emptyStats);
        setKindCounts({
          general: response.data.kind_counts?.general ?? 0,
          maturity: response.data.kind_counts?.maturity ?? 0,
        });
      } else {
        setPolicies([]);
        setStats(emptyStats);
        throw new Error(t('compliance:errors.noDataReceived'));
      }
    } catch (error) {
      console.error('Error loading policies:', error);
      const errorMessage = error instanceof Error ? error.message : t('compliance:errors.loadPoliciesFailed');
      setComponentError(errorMessage);
      toast({
        title: t('compliance:errors.loadingPolicies'),
        description: errorMessage,
        variant: "destructive"
      });
      setPolicies([]);
      setStats(emptyStats);
    }
  }, [apiGet, toast, t, kindTab]);

  // Radix can report the same tab twice for one click: one history entry per change only
  const kindRef = useRef(kindTab);
  useEffect(() => {
    kindRef.current = kindTab;
  }, [kindTab]);
  const setKindTab = (next: KindTab) => {
    if (kindRef.current === next) return;
    kindRef.current = next;
    setSearchParams((prev) => {
      const params = new URLSearchParams(prev);
      params.set('kind', next);
      return params;
    });
  };
  const countFor = (tab: KindTab): number =>
    tab === 'all' ? kindCounts.general + kindCounts.maturity : kindCounts[tab];

  useEffect(() => {
    loadPolicies();
    setStaticSegments([]);
    setDynamicTitle(t('compliance:title'));

    return () => {
        setStaticSegments([]);
        setDynamicTitle(null);
    };
  }, [loadPolicies, setStaticSegments, setDynamicTitle, t]);

  const handleSave = async (event: React.FormEvent) => {
    event.preventDefault();
    setComponentError(null);
    try {
      const form = event.target as HTMLFormElement;
      const policyData: Omit<CompliancePolicy, 'id' | 'created_at' | 'updated_at' | 'compliance' | 'history' | 'kind'> & Partial<Pick<CompliancePolicy, 'id' | 'compliance' | 'history' | 'created_at' | 'updated_at' | 'kind'>> = {
        name: (form.querySelector('#name') as HTMLInputElement).value,
        description: (form.querySelector('#description') as HTMLTextAreaElement).value,
        failure_message: (form.querySelector('#failure_message') as HTMLTextAreaElement)?.value || undefined,
        category: (form.querySelector('select[name="category"]') as HTMLSelectElement)?.value || 'General',
        severity: (form.querySelector('select[name="severity"]') as HTMLSelectElement)?.value as CompliancePolicy['severity'] || 'medium',
        rule: (form.querySelector('#rule') as HTMLTextAreaElement).value,
        is_active: selectedPolicy?.is_active ?? true,
      };

      let response;
      if (selectedPolicy?.id) {
        const updatePayload: CompliancePolicy = {
          ...selectedPolicy,
          ...policyData,
          updated_at: new Date().toISOString(),
        };
        response = await apiPut<CompliancePolicy>(`/api/compliance/policies/${selectedPolicy.id}`, updatePayload);
      } else {
        const createPayload: Omit<CompliancePolicy, 'id'> = {
          ...policyData,
          kind: 'general', // the API creates general policies only
          compliance: 0,
          history: [],
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        } as Omit<CompliancePolicy, 'id'>;
        response = await apiPost<CompliancePolicy>('/api/compliance/policies', createPayload);
      }
      
      if (response.error || !response.data) {
        throw new Error(
          complianceSaveErrorText(t, response, t('compliance:errors.saveNoDataReturned')),
        );
      }
      
      const warnings = response.data.warnings ?? [];
      toast(warnings.length
        ? {
            title: t('compliance:toast.policySavedWithWarnings', { name: response.data.name }),
            description: warnings.map((w) => formatRuleWarning(t, w)).join(' '),
          }
        : {
            title: t('common:toast.success'),
            description: t('compliance:toast.policySaved', { name: response.data.name })
          });
      
      setIsDialogOpen(false);
      loadPolicies();
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : t('compliance:errors.savePolicyFailed');
      setComponentError(errorMessage);
      toast({
        variant: "destructive",
        title: t('compliance:errors.savingPolicy'),
        description: errorMessage
      });
    }
  };

  const handleDelete = async (id: string) => {
    setComponentError(null);
    try {
      const response = await apiDeleteApi(`/api/compliance/policies/${id}`);
      
      if (response.error) {
        throw new Error(response.error || 'Failed to delete policy');
      }
      
      toast({
        title: t('common:toast.success'),
        description: t('compliance:toast.policyDeleted')
      });
      
      loadPolicies();
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : t('compliance:errors.deletePolicyFailed');
      setComponentError(errorMessage);
      toast({
        variant: "destructive",
        title: t('compliance:errors.deletingPolicy'),
        description: errorMessage
      });
    }
  };

  const overallCompliance = stats.overall_compliance;
  const activePolicies = stats.active_policies;
  const criticalIssues = stats.critical_issues;
  // Maturity checks are never scored: their tab says so instead of a 0 % or "No score"
  const showScore = kindTab !== 'maturity';

  const handleCreateRule = () => {
    setSelectedPolicy(null);
    setIsDialogOpen(true);
  };

  const handleEditRule = (policy: CompliancePolicy) => {
    setSelectedPolicy(policy);
    setIsDialogOpen(true);
  };


  const getSeverityBadge = (severity: string) => {
    const variants = {
      low: 'bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-300',
      medium: 'bg-yellow-100 text-yellow-800 dark:bg-yellow-900 dark:text-yellow-300',
      high: 'bg-orange-100 text-orange-800 dark:bg-orange-900 dark:text-orange-300',
      critical: 'bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-300'
    };
    return variants[severity as keyof typeof variants] || 'bg-gray-100 text-gray-800 dark:bg-gray-700 dark:text-gray-300';
  };

  const columns: ColumnDef<CompliancePolicy>[] = [
    {
      accessorKey: "name",
      header: t('common:labels.name'),
      cell: ({ row }) => (
        <div className="font-medium">{row.getValue("name")}</div>
      ),
    },
    {
      accessorKey: "category",
      header: t('common:labels.category'),
      cell: ({ row }) => (
        <Badge variant="outline">{row.getValue("category")}</Badge>
      ),
    },
    {
      accessorKey: "severity",
      header: t('common:labels.severity'),
      cell: ({ row }) => (
        <Badge className={getSeverityBadge(row.getValue("severity"))}>
          {row.getValue("severity")}
        </Badge>
      ),
    },
    {
      accessorKey: "compliance",
      header: t('common:labels.compliance'),
      cell: ({ row }) => (
        <div className={`font-semibold ${complianceScoreColor(row.original.compliance)}`}>
          {complianceRunScoreText(t, { score: row.original.compliance })}
        </div>
      ),
    },
    {
      accessorKey: "is_active",
      header: t('common:labels.status'),
      cell: ({ row }) => (
        <Badge variant={row.getValue("is_active") ? "default" : "secondary"}>
          {row.getValue("is_active") ? t('common:labels.active') : t('common:labels.inactive')}
        </Badge>
      ),
    },
    {
      id: "actions",
      enableHiding: false,
      cell: ({ row }) => {
        const policy = row.original;
        // The menu is in the row: without this, Edit also opens the row's details page
        return (
          <div onClick={(e) => e.stopPropagation()}>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" className="h-8 w-8 p-0">
                <span className="sr-only">{t('common:actions.open')}</span>
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuLabel>{t('common:labels.actions')}</DropdownMenuLabel>
              <DropdownMenuItem onClick={() => handleEditRule(policy)}>
                {t('common:actions.edit')}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="text-red-600 dark:text-red-400"
                onClick={() => handleDelete(policy.id)}
              >
                {t('common:actions.delete')}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          </div>
        );
      },
    },
  ];

  return (
    <div className="py-6">
      <div className="flex justify-between items-center">
        <h1 className="text-3xl font-bold mb-6 flex items-center gap-2">
          <Scale className="w-8 h-8" />
          {t('compliance:title')}
        </h1>
        <Button onClick={handleCreateRule} className="gap-2" disabled={apiIsLoading}>
          <Plus className="h-4 w-4" />
          {t('compliance:createRule')}
        </Button>
      </div>


      {apiIsLoading && !isDialogOpen && (
        <div className="space-y-4">
          <StatCardsSkeleton count={4} className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4" />
          <ListViewSkeleton columns={6} rows={5} showToolbar={false} toolbarButtons={0} />
        </div>
      )}

      {componentError && (
         <div className="bg-red-100 border border-red-400 text-red-700 dark:bg-red-900/30 dark:border-red-800 dark:text-red-400 px-4 py-3 rounded relative mb-4" role="alert">
           <strong className="font-bold">{t('common:states.error')}: </strong>
           <span className="block sm:inline">{componentError}</span>
         </div>
      )}

      {!apiIsLoading && !componentError && (
        <>
          <div className="flex items-center gap-3 mb-4">
            <Tabs value={kindTab} onValueChange={(v) => setKindTab(v as KindTab)}>
              <TabsList className="h-auto p-1" aria-label={t('compliance:kinds.label')}>
                {KIND_TABS.map((tab) => (
                  <TabsTrigger key={tab} value={tab} className="px-4 py-2" data-testid={`kind-tab-${tab}`}>
                    <span>{t(`compliance:kinds.${tab}`)}</span>
                    <span className="ml-2 text-xs text-muted-foreground" data-testid={`kind-count-${tab}`}>
                      {countFor(tab)}
                    </span>
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <HelpCircle className="h-4 w-4 text-muted-foreground cursor-help" aria-label={t('compliance:kinds.help')} />
                </TooltipTrigger>
                <TooltipContent side="right" className="max-w-xs">
                  <ul className="text-xs space-y-1 list-disc pl-3">
                    <li>{t('compliance:kinds.helpGeneral')}</li>
                    <li>{t('compliance:kinds.helpMaturity')}</li>
                  </ul>
                </TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6 mb-8">
            <Card>
              <CardHeader>
                <CardTitle className="text-lg">{t('compliance:stats.overallCompliance')}</CardTitle>
              </CardHeader>
              <CardContent>
                {showScore ? (
                  <>
                    <div className={`text-3xl font-bold ${complianceScoreColor(overallCompliance)}`} data-testid="overall-score">
                      {complianceRunScoreText(t, {
                        score: overallCompliance === null ? null : Math.round(overallCompliance),
                      })}
                    </div>
                    <p className="text-sm text-muted-foreground mt-2" data-testid="score-basis">
                      {t('compliance:stats.basedOn', {
                        scored: stats.scored_policies ?? 0,
                        notYetRun: stats.not_yet_run ?? 0,
                      })}
                    </p>
                  </>
                ) : (
                  <>
                    <div className="text-3xl font-bold text-muted-foreground" data-testid="overall-score">
                      {t('compliance:kinds.notScored')}
                    </div>
                    <p className="text-sm text-muted-foreground mt-2">{t('compliance:kinds.notScoredHint')}</p>
                  </>
                )}
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle className="text-lg">{t('compliance:stats.activeRules')}</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-3xl font-bold">{activePolicies}</div>
                <p className="text-sm text-muted-foreground mt-2">{t('compliance:stats.currentlyEnforced')}</p>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle className="text-lg">{t('compliance:stats.criticalIssues')}</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-3xl font-bold text-red-600 dark:text-red-400">{criticalIssues}</div>
                <p className="text-sm text-muted-foreground mt-2">{t('compliance:stats.requireAttention')}</p>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle className="text-lg">{t('compliance:stats.lastUpdated')}</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-3xl font-bold">{t('compliance:stats.today')}</div>
                <p className="text-sm text-muted-foreground mt-2">12:30 PM</p>
              </CardContent>
            </Card>
          </div>

          <DataTable
            columns={columns}
            data={policies}
            searchColumn="name"
            storageKey="compliance-policies-sort"
            onRowClick={(row) => navigate(`${pathname}/policies/${row.original.id}`)}
          />

          <Dialog open={isDialogOpen} onOpenChange={setIsDialogOpen}>
            <DialogContent key={selectedPolicy?.id ?? 'new'}>
              <DialogHeader>
                <DialogTitle>
                  {selectedPolicy ? t('compliance:editRule') : t('compliance:createNewRule')}
                </DialogTitle>
              </DialogHeader>
              <form onSubmit={handleSave} className="space-y-4">
                {selectedPolicy?.kind === 'maturity' && (
                  <div className="rounded-md border p-3 text-sm space-y-1" data-testid="maturity-kind-note">
                    <p className="font-medium">{t('compliance:kinds.kindLabel')}: {t('compliance:kinds.maturity')}</p>
                    <p className="text-muted-foreground">{t('compliance:kinds.maturityManaged')}</p>
                    <Link to="/settings/maturity-levels" className="text-primary hover:underline">
                      {t('compliance:kinds.maturityLevelsLink')}
                    </Link>
                  </div>
                )}
                <div className="space-y-2">
                  <Label htmlFor="name">{t('common:labels.name')}</Label>
                  <Input
                    id="name"
                    defaultValue={selectedPolicy?.name}
                    required
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="description">{t('common:labels.description')}</Label>
                  <Textarea
                    id="description"
                    defaultValue={selectedPolicy?.description}
                    required
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="category">{t('common:labels.category')}</Label>
                  <Select name="category" defaultValue={selectedPolicy?.category}>
                    <SelectTrigger>
                      <SelectValue placeholder={t('common:placeholders.selectCategory')} />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="Security">{t('compliance:categories.security')}</SelectItem>
                      <SelectItem value="Data Quality">{t('compliance:categories.dataQuality')}</SelectItem>
                      <SelectItem value="Privacy">{t('compliance:categories.privacy')}</SelectItem>
                      <SelectItem value="Governance">{t('compliance:categories.governance')}</SelectItem>
                      <SelectItem value="Maturity">{t('compliance:categories.maturity', 'Maturity')}</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="severity">{t('common:labels.severity')}</Label>
                  <Select name="severity" defaultValue={selectedPolicy?.severity}>
                    <SelectTrigger>
                      <SelectValue placeholder={t('common:placeholders.selectSeverity')} />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="low">{t('compliance:severity.low')}</SelectItem>
                      <SelectItem value="medium">{t('compliance:severity.medium')}</SelectItem>
                      <SelectItem value="high">{t('compliance:severity.high')}</SelectItem>
                      <SelectItem value="critical">{t('compliance:severity.critical')}</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="rule">{t('compliance:form.ruleCode')}</Label>
                  <Textarea
                    id="rule"
                    ref={ruleRef}
                    defaultValue={selectedPolicy?.rule}
                    className="font-mono text-sm"
                    rows={8}
                    required
                    placeholder={t('compliance:form.rulePlaceholder')}
                  />
                  <NotifyRecipientInsert textareaId="rule" />
                </div>
                <LlmCheckTester getRule={() => ruleRef.current?.value ?? ''} />
                <div className="space-y-2">
                  <Label htmlFor="failure_message">{t('compliance:form.failureMessage')}</Label>
                  <Textarea
                    id="failure_message"
                    defaultValue={selectedPolicy?.failure_message}
                    rows={3}
                    placeholder={t('compliance:form.failureMessagePlaceholder')}
                  />
                  <p className="text-xs text-muted-foreground">
                    {t('compliance:form.failureMessageHint')}
                  </p>
                </div>
                <DialogFooter>
                  <Button type="button" variant="outline" onClick={() => setIsDialogOpen(false)} disabled={apiIsLoading}>
                    {t('common:actions.cancel')}
                  </Button>
                  <Button type="submit" disabled={apiIsLoading}>
                    {apiIsLoading ? t('common:states.saving') : t('common:actions.save')}
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>
        </>
      )}
    </div>
  );
}
