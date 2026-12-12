import { useState, useEffect } from 'react';
import { format } from 'date-fns';
import { useTranslation } from 'react-i18next';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Badge } from '@/components/ui/badge';
import { Switch } from '@/components/ui/switch';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { useToast } from '@/hooks/use-toast';
import { AuditLog, AuditActionType, PaginatedAuditLogResponse, AuditLogFilters } from '@/types/audit-log';
import { Search, Download, ChevronLeft, ChevronRight, ScrollText } from 'lucide-react';
import SettingsPageWrapper from '@/components/settings/settings-page-wrapper';
import { TableSkeleton } from '@/components/common/list-view-skeleton';

const ITEMS_PER_PAGE = 50;

const ACTION_TYPES: AuditActionType[] = ['create', 'update', 'approve', 'delete'];
const ALL = 'all';

export default function AuditTrail() {
  const { t } = useTranslation(['audit-trail', 'common']);
  const [logs, setLogs] = useState<AuditLog[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [selectedLog, setSelectedLog] = useState<AuditLog | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const { toast } = useToast();

  // Filters
  const [filters, setFilters] = useState<AuditLogFilters>({
    skip: 0,
    limit: ITEMS_PER_PAGE,
  });
  const [searchUsername, setSearchUsername] = useState('');
  const [featureFilter, setFeatureFilter] = useState<string>(ALL);
  const [actionTypeFilter, setActionTypeFilter] = useState<string>(ALL);
  const [includeReads, setIncludeReads] = useState(false);
  const [successFilter, setSuccessFilter] = useState<string>(ALL);
  const [featureOptions, setFeatureOptions] = useState<string[]>([]);

  const currentPage = Math.floor((filters.skip || 0) / ITEMS_PER_PAGE) + 1;
  const totalPages = Math.ceil(total / ITEMS_PER_PAGE);

  useEffect(() => {
    fetchAuditLogs();
  }, [filters]);

  useEffect(() => {
    fetch('/api/audit/features')
      .then((response) => (response.ok ? response.json() : []))
      .then((data: string[]) => setFeatureOptions(data))
      .catch((error) => console.error('Error fetching audit features:', error));
  }, []);

  const fetchAuditLogs = async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();

      if (filters.skip) params.append('skip', filters.skip.toString());
      if (filters.limit) params.append('limit', filters.limit.toString());
      if (filters.username) params.append('username', filters.username);
      if (filters.feature) params.append('feature', filters.feature);
      if (filters.action) params.append('action', filters.action);
      if (filters.action_type) params.append('action_type', filters.action_type);
      params.append('include_reads', String(filters.include_reads ?? false));
      if (filters.success !== undefined) params.append('success', filters.success.toString());
      if (filters.start_time) params.append('start_time', filters.start_time);
      if (filters.end_time) params.append('end_time', filters.end_time);

      const response = await fetch(`/api/audit?${params.toString()}`);

      if (!response.ok) {
        throw new Error('Failed to fetch audit logs');
      }

      const data: PaginatedAuditLogResponse = await response.json();
      setLogs(data.items);
      setTotal(data.total);
    } catch (error) {
      toast({
        title: t('messages.loadErrorTitle'),
        description: t('messages.loadError'),
        variant: 'destructive',
      });
      console.error('Error fetching audit logs:', error);
    } finally {
      setLoading(false);
    }
  };

  const buildFilters = (overrides: Partial<AuditLogFilters> = {}): AuditLogFilters => ({
    skip: 0, // Reset to first page when filters change
    limit: ITEMS_PER_PAGE,
    username: searchUsername || undefined,
    feature: featureFilter === ALL ? undefined : featureFilter,
    action_type: actionTypeFilter === ALL ? undefined : (actionTypeFilter as AuditActionType),
    include_reads: includeReads,
    success: successFilter === ALL ? undefined : successFilter === 'true',
    ...overrides,
  });

  const handleApplyFilters = () => {
    setFilters(buildFilters());
  };

  // Selects and the reads switch apply right away; the username box waits for Apply.
  const handleFeatureChange = (value: string) => {
    setFeatureFilter(value);
    setFilters(buildFilters({ feature: value === ALL ? undefined : value }));
  };

  const handleActionTypeChange = (value: string) => {
    setActionTypeFilter(value);
    setFilters(buildFilters({ action_type: value === ALL ? undefined : (value as AuditActionType) }));
  };

  const handleIncludeReadsChange = (checked: boolean) => {
    setIncludeReads(checked);
    setFilters(buildFilters({ include_reads: checked }));
  };

  const handleClearFilters = () => {
    setSearchUsername('');
    setFeatureFilter(ALL);
    setActionTypeFilter(ALL);
    setIncludeReads(false);
    setSuccessFilter(ALL);
    setFilters({
      skip: 0,
      limit: ITEMS_PER_PAGE,
      include_reads: false,
    });
  };

  const handlePageChange = (newPage: number) => {
    setFilters({
      ...filters,
      skip: (newPage - 1) * ITEMS_PER_PAGE,
    });
  };

  const handleViewDetails = (log: AuditLog) => {
    setSelectedLog(log);
    setDetailsOpen(true);
  };

  const handleExportCSV = () => {
    // Create CSV content
    const headers = ['Timestamp', 'Username', 'IP Address', 'Feature', 'Action', 'Success', 'Details'];
    const rows = logs.map(log => [
      log.timestamp,
      log.username,
      log.ip_address || t('common:states.notAvailable'),
      log.feature,
      log.action,
      log.success ? 'Yes' : 'No',
      log.details ? JSON.stringify(log.details) : '',
    ]);

    const csvContent = [
      headers.join(','),
      ...rows.map(row => row.map(cell => `"${cell}"`).join(',')),
    ].join('\n');

    // Download CSV
    const blob = new Blob([csvContent], { type: 'text/csv' });
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `audit-logs-${format(new Date(), 'yyyy-MM-dd-HHmmss')}.csv`;
    a.click();
    window.URL.revokeObjectURL(url);

    toast({
      title: t('messages.exportSuccessTitle'),
      description: t('messages.exportSuccess'),
    });
  };

  return (
    <SettingsPageWrapper title={t('title')} permissionId="audit">
      <div className="mb-6">
        <h1 className="text-3xl font-bold flex items-center gap-2">
          <ScrollText className="w-8 h-8" />
          {t('title')}
        </h1>
        <p className="text-muted-foreground mt-1">
          {t('description')}
        </p>
      </div>

      <div className="space-y-6">

      {/* Filters */}
      <Card>
        <CardHeader>
          <CardTitle>{t('filters.title')}</CardTitle>
          <CardDescription>{t('filters.description')}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            <div>
              <label className="text-sm font-medium mb-2 block">{t('filters.username')}</label>
              <Input
                placeholder={t('filters.usernamePlaceholder')}
                value={searchUsername}
                onChange={(e) => setSearchUsername(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') handleApplyFilters(); }}
              />
            </div>
            <div>
              <label className="text-sm font-medium mb-2 block">{t('filters.feature')}</label>
              <Select value={featureFilter} onValueChange={handleFeatureChange}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>{t('filters.allFeatures')}</SelectItem>
                  {featureOptions.map((feature) => (
                    <SelectItem key={feature} value={feature}>{feature}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <label className="text-sm font-medium mb-2 block">{t('filters.action')}</label>
              <Select value={actionTypeFilter} onValueChange={handleActionTypeChange}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>{t('filters.actionOptions.all')}</SelectItem>
                  {ACTION_TYPES.map((type) => (
                    <SelectItem key={type} value={type}>{t(`filters.actionOptions.${type}`)}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <label className="text-sm font-medium mb-2 block">{t('filters.success')}</label>
              <Select value={successFilter} onValueChange={setSuccessFilter}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>{t('filters.successOptions.all')}</SelectItem>
                  <SelectItem value="true">{t('filters.successOptions.successOnly')}</SelectItem>
                  <SelectItem value="false">{t('filters.successOptions.failuresOnly')}</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Switch
              id="audit-include-reads"
              checked={includeReads}
              onCheckedChange={handleIncludeReadsChange}
            />
            <label htmlFor="audit-include-reads" className="text-sm">
              {t('filters.includeReads')}
            </label>
          </div>
          <div className="flex gap-2">
            <Button onClick={handleApplyFilters} className="gap-2">
              <Search className="h-4 w-4" />
              {t('filters.applyButton')}
            </Button>
            <Button onClick={handleClearFilters} variant="outline">
              {t('filters.clearButton')}
            </Button>
            <Button onClick={handleExportCSV} variant="outline" className="ml-auto gap-2">
              <Download className="h-4 w-4" />
              {t('filters.exportButton')}
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* Results */}
      <Card>
        <CardHeader>
          <CardTitle>{t('results.title')}</CardTitle>
          <CardDescription>
            {t('results.showing', { count: logs.length, total })}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {loading ? (
            <TableSkeleton columns={7} rows={6} bordered={false} showHeader={false} />
          ) : logs.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">{t('results.noLogs')}</div>
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t('table.timestamp')}</TableHead>
                    <TableHead>{t('table.username')}</TableHead>
                    <TableHead>{t('table.ipAddress')}</TableHead>
                    <TableHead>{t('table.feature')}</TableHead>
                    <TableHead>{t('table.action')}</TableHead>
                    <TableHead>{t('table.status')}</TableHead>
                    <TableHead>{t('table.details')}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {logs.map((log) => (
                    <TableRow key={log.id}>
                      <TableCell className="font-mono text-xs">
                        {format(new Date(log.timestamp), 'yyyy-MM-dd HH:mm:ss')}
                      </TableCell>
                      <TableCell>{log.username}</TableCell>
                      <TableCell className="text-muted-foreground">
                        {log.ip_address || t('table.notAvailable')}
                      </TableCell>
                      <TableCell>
                        <Badge variant="outline">{log.feature}</Badge>
                      </TableCell>
                      <TableCell>
                        <Badge variant="secondary">{log.action}</Badge>
                      </TableCell>
                      <TableCell>
                        <Badge variant={log.success ? 'default' : 'destructive'}>
                          {log.success ? t('table.success') : t('table.failed')}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        {log.details && Object.keys(log.details).length > 0 && (
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => handleViewDetails(log)}
                          >
                            {t('table.viewButton')}
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>

              {/* Pagination */}
              {totalPages > 1 && (
                <div className="flex items-center justify-between mt-4">
                  <div className="text-sm text-muted-foreground">
                    {t('pagination.page', { current: currentPage, total: totalPages })}
                  </div>
                  <div className="flex gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => handlePageChange(currentPage - 1)}
                      disabled={currentPage === 1}
                    >
                      <ChevronLeft className="h-4 w-4" />
                      {t('pagination.previous')}
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => handlePageChange(currentPage + 1)}
                      disabled={currentPage === totalPages}
                    >
                      {t('pagination.next')}
                      <ChevronRight className="h-4 w-4" />
                    </Button>
                  </div>
                </div>
              )}
            </>
          )}
        </CardContent>
      </Card>

      {/* Details Dialog */}
      <Dialog open={detailsOpen} onOpenChange={setDetailsOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>{t('detailsDialog.title')}</DialogTitle>
            <DialogDescription>
              {selectedLog && format(new Date(selectedLog.timestamp), 'PPpp')}
            </DialogDescription>
          </DialogHeader>
          {selectedLog && selectedLog.details && (
            <div className="space-y-2">
              <pre className="bg-muted p-4 rounded-md overflow-auto max-h-96 text-xs">
                {JSON.stringify(selectedLog.details, null, 2)}
              </pre>
            </div>
          )}
        </DialogContent>
      </Dialog>
      </div>
    </SettingsPageWrapper>
  );
}
