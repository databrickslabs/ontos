import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { appEntityAssetLink } from '@/lib/app-entity-asset';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from '@/components/ui/textarea';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { AlertCircle, SparklesIcon } from 'lucide-react';
import { useApi } from '@/hooks/use-api';
import { serverErrorText, USER_TOKEN_REQUIRED_CODE } from '@/lib/server-error-text';
import { useToast } from "@/hooks/use-toast";
import {
    ReviewedAsset,
    ReviewedAssetStatus,
    AssetType,
    AssetDefinition,
    MetricViewDefinition,
    TablePreview,
    ReviewedAssetUpdate,
    AssetAnalysisResponse,
    DataAssetReviewRequest,
} from '@/types/data-asset-review';
import { LLMConfig } from '@/types/llm';
import { DataTable } from "@/components/ui/data-table"; // For table preview
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card';
import { RelativeDate } from '@/components/common/relative-date';import { DialogSkeleton } from '@/components/common/list-view-skeleton';

import { PrismAsyncLight as SyntaxHighlighterBase } from 'react-syntax-highlighter';
import sql from 'react-syntax-highlighter/dist/esm/languages/prism/sql';
import python from 'react-syntax-highlighter/dist/esm/languages/prism/python';
import scala from 'react-syntax-highlighter/dist/esm/languages/prism/scala';
import r from 'react-syntax-highlighter/dist/esm/languages/prism/r';
import { oneLight } from 'react-syntax-highlighter/dist/esm/styles/prism';
import ReactMarkdown from 'react-markdown';
import LLMConsentDialog, { hasLLMConsent } from '@/components/common/llm-consent-dialog';
import MdmMatchReview from '@/components/mdm/mdm-match-review';
import TermMappingSuggestionReview from '@/components/term-mapping/suggestion-review';
import AuthorityRelationReview from '@/components/authority-resolution/authority-relation-review';
import MetadataSuggestionReview from '@/components/metadata-generation/suggestion-review';
import MetricViewDefinitionPanel from '@/components/data-asset-reviews/metric-view-definition';
import { ActionSpinner } from '@/components/ui/action-spinner';

// Register languages (using base import which has the static method)
SyntaxHighlighterBase.registerLanguage('sql', sql);
SyntaxHighlighterBase.registerLanguage('python', python);
SyntaxHighlighterBase.registerLanguage('scala', scala);
SyntaxHighlighterBase.registerLanguage('r', r);
// Languages a reported definition language may be highlighted in; others fall back
const HIGHLIGHTED_LANGUAGES = new Set(['sql', 'python', 'scala', 'r']);

// Type workaround for react-syntax-highlighter compatibility with React 18
const SyntaxHighlighter = SyntaxHighlighterBase as React.ComponentType<any>;

interface AssetReviewEditorProps {
    requestId: string;
    asset: ReviewedAsset;
    /** The task's assigned reviewer (from the review request), used by
     *  reviewer-identity-specific editors (e.g. Authority Relation) so the
     *  assigned reviewer's context loads regardless of who is viewing. */
    reviewerEmail?: string | null;
    api: ReturnType<typeof useApi>;
    onReviewSave: (updatedAsset: ReviewedAsset) => void; // Callback after saving
    onNext?: () => void; // Callback to navigate to next asset
    hasNext?: boolean; // Whether there's a next asset
    currentIndex?: number; // Current position (1-based)
    totalCount?: number; // Total assets in review
}

// Notices the backend sends as `notice_code`: the i18n key under
// `editor.aiNotices`, and whether the notice replaces the summary text.
const AI_NOTICES: Record<string, { key: string; replacesSummary: boolean }> = {
    llm_analysis_refused: { key: 'analysisRefused', replacesSummary: false },
    // The refusal itself is never shown: it can quote the security-check prompt
    llm_safety_check_refused: { key: 'safetyCheckRefused', replacesSummary: true },
};

// Helper function to check API response
const checkApiResponse = <T,>(
    response: { data?: T | { detail?: string }, error?: string | null, errorCode?: string | null },
    name: string,
): T => {
    // A missing user token is already in the user's language: show it as is
    if (response.error && response.errorCode === USER_TOKEN_REQUIRED_CODE) {
        throw new Error(response.error);
    }
    if (response.error) throw new Error(`${name} fetch failed: ${response.error}`);
    if (response.data && typeof response.data === 'object' && 'detail' in response.data && typeof response.data.detail === 'string') {
        throw new Error(`${name} fetch failed: ${response.data.detail}`);
    }
    // Allow null/undefined for content fetching (e.g., definition might be null)
    // if (response.data === null || response.data === undefined) {
    //     throw new Error(`${name} fetch returned null or undefined data.`);
    // }
    return response.data as T;
};

export default function AssetReviewEditor({
    requestId,
    asset,
    reviewerEmail,
    api,
    onReviewSave,
    onNext,
    hasNext = false,
    currentIndex,
    totalCount,
}: AssetReviewEditorProps) {
    const { t } = useTranslation(['data-asset-reviews', 'common']);
    const { get, put, post } = api;
    const { toast } = useToast();

    // Content State
    const [definition, setDefinition] = useState<AssetDefinition | null>(null);
    // Language the backend reports for the definition (sql, python, scala, r)
    const [definitionLanguage, setDefinitionLanguage] = useState<string | null>(null);
    const [preview, setPreview] = useState<TablePreview | null>(null);
    const [metricView, setMetricView] = useState<MetricViewDefinition | null>(null);
    const [isLoadingContent, setIsLoadingContent] = useState(false);
    const [contentError, setContentError] = useState<string | null>(null);

    // Form State
    const [currentStatus, setCurrentStatus] = useState<ReviewedAssetStatus>(asset.status);
    const [comments, setComments] = useState<string>(asset.comments || '');
    const [isSaving, setIsSaving] = useState(false);

    // LLM Configuration State
    const [llmConfig, setLlmConfig] = useState<LLMConfig | null>(null);
    const [showConsentDialog, setShowConsentDialog] = useState(false);

    // LLM Analysis State
    const [analysisResult, setAnalysisResult] = useState<AssetAnalysisResponse | null>(null);
    const [isAnalyzing, setIsAnalyzing] = useState(false);
    const [analysisError, setAnalysisError] = useState<string | null>(null);

    // Fetch LLM configuration on mount
    useEffect(() => {
        const fetchLLMConfig = async () => {
            try {
                const response = await get<LLMConfig>('/api/settings/llm');
                const config = checkApiResponse(response, 'LLM Config');
                setLlmConfig(config);
            } catch (err: any) {
                console.error('Error fetching LLM config:', err);
                // Set disabled config on error
                setLlmConfig({ enabled: false, endpoint: null, system_prompt: null, disclaimer_text: '' });
            }
        };

        fetchLLMConfig();
    }, [get]);

    // Fetch content based on asset type
    useEffect(() => {
        // A slower fetch for an asset the reviewer has since left must not overwrite the current one
        let current = true;
        const fetchContent = async () => {
            setIsLoadingContent(true);
            setContentError(null);
            setDefinition(null);
            setDefinitionLanguage(null);
            setPreview(null);
            setMetricView(null);
            setAnalysisResult(null); // Reset analysis when asset changes
            setAnalysisError(null);

            try {
                if (asset.asset_type === AssetType.VIEW || asset.asset_type === AssetType.FUNCTION || asset.asset_type === AssetType.NOTEBOOK) {
                    const response = await fetch(`/api/data-asset-reviews/${requestId}/assets/${asset.id}/definition`);
                    if (!response.ok) {
                        const errorBody = await response.text();
                        const errorText = serverErrorText(errorBody) ?? errorBody;
                        throw new Error(errorText || t('data-asset-reviews:editor.messages.fetchDefinitionFailed', { status: response.status }));
                    }
                    const textDefinition = await response.text();
                    if (!current) return;
                    setDefinition(textDefinition);
                    setDefinitionLanguage(response.headers.get('X-Definition-Language'));
                } else if (asset.asset_type === AssetType.METRIC) {
                    // A metric view: its source, dimensions and measures
                    const response = await get<MetricViewDefinition>(`/api/data-asset-reviews/${requestId}/assets/${asset.id}/metric-view`);
                    if (!current) return;
                    setMetricView(checkApiResponse(response, 'Metric View Definition'));
                } else if (asset.asset_type === AssetType.TABLE) {
                    // Fetch table preview
                    const response = await get<TablePreview>(`/api/data-asset-reviews/${requestId}/assets/${asset.id}/preview?limit=50`);
                    if (!current) return;
                    const previewData = checkApiResponse(response, 'Table Preview');
                    setPreview(previewData);
                }
            } catch (err: any) {
                if (!current) return;
                console.error('Error fetching asset content:', err);
                setContentError(err.message || t('data-asset-reviews:editor.messages.loadContentFailed'));
            } finally {
                if (current) setIsLoadingContent(false);
            }
        };

        fetchContent();
        return () => { current = false; };
    }, [requestId, asset.id, asset.asset_type, get]); // Re-fetch if asset changes

    const handleSaveReview = async () => {
        setIsSaving(true);
        // setContentError(null); // Error from content fetching should not block saving review itself
        const payload: ReviewedAssetUpdate = {
            status: currentStatus,
            comments: comments || null,
        };

        try {
            const response = await put<ReviewedAsset>(`/api/data-asset-reviews/${requestId}/assets/${asset.id}/status`, payload);
            const updatedAsset = checkApiResponse(response, 'Update Asset Status');
            toast({ title: t('common:toast.success'), description: t('data-asset-reviews:editor.messages.reviewSaved', { fqn: asset.asset_fqn }) });
            onReviewSave(updatedAsset);
        } catch (err: any) {
            // Display error related to saving the review, not to be confused with contentError
            toast({ title: t('data-asset-reviews:editor.messages.saveErrorTitle'), description: t('data-asset-reviews:editor.messages.saveError', { error: err.message }), variant: 'destructive' });
        } finally {
            setIsSaving(false);
        }
    };

    const handleAiAnalysisClick = () => {
        // Check if LLM is enabled
        if (!llmConfig || !llmConfig.enabled) {
            toast({
                title: t('data-asset-reviews:editor.messages.aiDisabledTitle'),
                description: t('data-asset-reviews:editor.messages.aiDisabled'),
                variant: 'destructive'
            });
            return;
        }

        // Check if user has consented
        if (!hasLLMConsent(llmConfig)) {
            setShowConsentDialog(true);
            return;
        }

        // Proceed with analysis
        performAiAnalysis();
    };

    const performAiAnalysis = async () => {
        if (!requestId || !asset.id) return;
        setIsAnalyzing(true);
        setAnalysisError(null);
        setAnalysisResult(null);

        try {
            const response = await post<AssetAnalysisResponse>(
                `/api/data-asset-reviews/${requestId}/assets/${asset.id}/analyze`,
                {}
            );
            const result = checkApiResponse(response, 'AI Analysis');
            setAnalysisResult(result);
            toast({ title: t('data-asset-reviews:editor.messages.aiCompleteTitle'), description: t('data-asset-reviews:editor.messages.aiComplete') });
        } catch (err: any) {
            setAnalysisError(err.message || t('data-asset-reviews:editor.messages.aiFailed'));
            toast({ title: t('data-asset-reviews:editor.messages.aiErrorTitle'), description: err.message, variant: 'destructive' });
        } finally {
            setIsAnalyzing(false);
        }
    };

    const analysisNotice = analysisResult?.notice_code
        ? AI_NOTICES[analysisResult.notice_code]
        : undefined;
    const analysisNoticeText = analysisNotice
        ? t(`data-asset-reviews:editor.aiNotices.${analysisNotice.key}`)
        : null;
    const showSummary = !analysisNotice?.replacesSummary;

    // --- Render Content --- //
    const renderAssetContent = () => {
        if (isLoadingContent) {
            return <div aria-busy="true"><span className="sr-only" role="status">{t('common:states.loading')}</span><DialogSkeleton rows={4} className="py-4" /></div>;
        }
        if (contentError && !definition && !preview && !metricView) { 
             return <Alert variant="destructive"><AlertCircle className="h-4 w-4" /><AlertDescription>{contentError}</AlertDescription></Alert>;
        }

        if (metricView !== null) {
            return <MetricViewDefinitionPanel definition={metricView} />;
        }

        if (definition !== null) {
            const language = (definitionLanguage && HIGHLIGHTED_LANGUAGES.has(definitionLanguage) ? definitionLanguage : null)
                ?? ((asset.asset_type === AssetType.FUNCTION || asset.asset_type === AssetType.NOTEBOOK) ? 'python' : 'sql');
            return (
                <div className="border rounded text-sm"> 
                    <SyntaxHighlighter
                        language={language}
                        style={oneLight} 
                        showLineNumbers 
                        wrapLines={true}
                        customStyle={{
                            margin: 0, 
                            padding: '0.5rem', 
                            fontSize: '0.75rem', 
                            maxHeight: '24rem', // SyntaxHighlighter handles its own scroll
                        }}
                    >
                        {definition || ''} 
                    </SyntaxHighlighter>
                </div>
            );
        }

        if (preview !== null) {
            const columns = preview.schema.map((col: { name: string; type: string; nullable: boolean }) => ({
                accessorKey: col.name,
                header: col.name,
                cell: ({ row }: { row: any }) => <span className="text-xs font-mono truncate" title={String(row.getValue(col.name))}>{String(row.getValue(col.name))}</span>,
            }));
            return (
                 <div className="border rounded max-h-96 overflow-auto">
                    <DataTable
                        columns={columns}
                        data={preview.data}
                    />
                </div>
            );
        }

        if (asset.asset_type === AssetType.MODEL) {
            return <p className="text-sm text-muted-foreground">{t('data-asset-reviews:editor.modelReviewNotImplemented')}</p>;
        }

        // A data product or contract is reviewed on its own page
        const entityLink = appEntityAssetLink(asset);
        if (entityLink) {
            return (
                <Button asChild variant="outline" size="sm">
                    <Link to={entityLink}>
                        {asset.asset_type === AssetType.DATA_PRODUCT
                            ? t('data-asset-reviews:editor.openDataProduct')
                            : t('data-asset-reviews:editor.openDataContract')}
                    </Link>
                </Button>
            );
        }

        return <p className="text-sm text-muted-foreground">{t('data-asset-reviews:editor.noPreviewAvailable')}</p>;
    };

    // Handle MDM Match assets with specialized component
    if (asset.asset_type === AssetType.MDM_MATCH) {
        return (
            <div className="px-1 pb-1">
                <MdmMatchReview
                    assetFqn={asset.asset_fqn}
                    onReviewComplete={(status) => {
                        // Update the asset status in the parent based on MDM review outcome
                        const newStatus = status === 'approved' 
                            ? ReviewedAssetStatus.APPROVED 
                            : ReviewedAssetStatus.REJECTED;
                        onReviewSave({
                            ...asset,
                            status: newStatus,
                            updated_at: new Date().toISOString(),
                        });
                    }}
                    onNext={onNext}
                    hasNext={hasNext}
                    currentIndex={currentIndex}
                    totalCount={totalCount}
                />
            </div>
        );
    }

    // Handle Term-Mapping suggestion assets with the dedicated reviewer.
    // The component talks directly to the term-mapping decide endpoint, which
    // forward-syncs the ReviewedAsset.status, so we only need to update our
    // local copy here for snappy UI.
    if (asset.asset_type === AssetType.CONCEPT_MAPPING_SUGGESTION) {
        return (
            <div className="px-1 pb-1">
                <TermMappingSuggestionReview
                    assetFqn={asset.asset_fqn}
                    onReviewComplete={(status) => {
                        const newStatus = status === 'approved'
                            ? ReviewedAssetStatus.APPROVED
                            : ReviewedAssetStatus.REJECTED;
                        onReviewSave({
                            ...asset,
                            status: newStatus,
                            updated_at: new Date().toISOString(),
                        });
                    }}
                    onNext={onNext}
                    hasNext={hasNext}
                    currentIndex={currentIndex}
                    totalCount={totalCount}
                />
            </div>
        );
    }

    // Handle Authority Relation reviews with the role-specific review editor.
    // The reviewer is the current user completing their assigned review task;
    // asset_fqn is authority-relation://{relation_id}.
    if (asset.asset_type === AssetType.AUTHORITY_RELATION) {
        const relationId = asset.asset_fqn.replace(/^authority-relation:\/\//, '').split('#')[0];
        return (
            <div className="px-1 pb-1">
                <AuthorityRelationReview
                    relationId={relationId}
                    reviewer={reviewerEmail}
                    onCompleted={async () => {
                        // The submit closed this Asset Review on the server; the list shows
                        // what the server stored, not a local guess.
                        const response = await get<DataAssetReviewRequest>(`/api/data-asset-reviews/${requestId}`);
                        const stored = response.data?.assets?.find((a) => a.id === asset.id);
                        onReviewSave(stored ?? {
                            ...asset,
                            status: ReviewedAssetStatus.APPROVED,
                            updated_at: new Date().toISOString(),
                        });
                    }}
                />
            </div>
        );
    }

    // Metadata Generation description suggestions: the component posts to the
    // metadata-generation decisions endpoint, which syncs the ReviewedAsset;
    // only the local copy is updated here.
    if (asset.asset_type === AssetType.METADATA_SUGGESTION) {
        const outcomeStatus = {
            approved: ReviewedAssetStatus.APPROVED,
            rejected: ReviewedAssetStatus.REJECTED,
            needs_clarification: ReviewedAssetStatus.NEEDS_CLARIFICATION,
        } as const;
        return (
            <div className="px-1 pb-1">
                <MetadataSuggestionReview
                    assetFqn={asset.asset_fqn}
                    onReviewComplete={(status) => {
                        onReviewSave({
                            ...asset,
                            status: outcomeStatus[status],
                            updated_at: new Date().toISOString(),
                        });
                    }}
                    onNext={onNext}
                    hasNext={hasNext}
                    currentIndex={currentIndex}
                    totalCount={totalCount}
                />
            </div>
        );
    }

    return (
        <div className="px-1 pb-1">
             {/* Asset Details */}
             <div>
                 <h4 className="font-medium text-lg mb-2">{t('data-asset-reviews:editor.assetDetails')}</h4>
                 <p className="text-sm"><span className="font-semibold">{t('data-asset-reviews:editor.fqnLabel')}</span> <span className="font-mono text-xs">{asset.asset_fqn}</span></p>
                 <p className="text-sm"><span className="font-semibold">{t('data-asset-reviews:editor.typeLabel')}</span> <Badge variant="secondary">{asset.asset_type}</Badge></p>
             </div>

            {/* Content Viewer */}
            <div className="space-y-2 mt-6">
                 <h4 className="font-medium text-lg">{t('data-asset-reviews:editor.contentPreview')}</h4>
                {renderAssetContent()}
            </div>

            {/* Review Form */}
            <div className="space-y-3 mt-6 border-t">
                <h4 className="font-medium text-lg">{t('data-asset-reviews:editor.yourReview')}</h4>
                <div className="grid grid-cols-4 items-center gap-4">
                    <Label htmlFor="asset-status" className="text-right">{t('data-asset-reviews:editor.statusLabel')}</Label>
                     <Select
                        value={currentStatus}
                        onValueChange={(value) => setCurrentStatus(value as ReviewedAssetStatus)}
                    >
                        <SelectTrigger id="asset-status" className="col-span-3">
                            <SelectValue placeholder={t('data-asset-reviews:editor.statusPlaceholder')} />
                        </SelectTrigger>
                        <SelectContent>
                            {Object.values(ReviewedAssetStatus).map((status) => (
                                <SelectItem key={status} value={status}>{status}</SelectItem>
                            ))}
                        </SelectContent>
                    </Select>
                </div>
                 <div className="grid grid-cols-4 items-start gap-4">
                    <Label htmlFor="comments" className="text-right pt-2">{t('data-asset-reviews:details.comments')}</Label>
                    <Textarea
                        id="comments"
                        value={comments}
                        onChange={(e) => setComments(e.target.value)}
                        placeholder={t('data-asset-reviews:editor.commentsPlaceholder')}
                        className="col-span-3 min-h-[80px]"
                    />
                </div>
                 {contentError && (
                        <Alert variant="destructive">
                            <AlertCircle className="h-4 w-4" />
                            <AlertDescription>{contentError}</AlertDescription>
                        </Alert>
                    )}
                 {/* Save button is added here, within the form section */}
                 <div className="flex justify-end pt-2">
                     <Button onClick={handleSaveReview} disabled={isSaving}>
                        {isSaving && <ActionSpinner className="mr-2" />} {t('data-asset-reviews:editor.saveReview')}
                     </Button>
                 </div>
            </div>
            {/* Button for automated checks (placeholder) */}
             {asset.asset_type === AssetType.TABLE && (
                 <div className="pt-4 border-t">
                    <Button variant="outline" disabled>{t('data-asset-reviews:editor.runAutomatedChecks')}</Button>
                </div>
             )}

            {/* AI Analysis Section - Conditionally shown based on LLM config and asset type */}
            {llmConfig && llmConfig.enabled && (asset.asset_type === AssetType.VIEW || asset.asset_type === AssetType.FUNCTION || asset.asset_type === AssetType.NOTEBOOK) && (
                <div className="mt-6 border-t space-y-3">
                    <h4 className="font-medium text-lg flex items-center">
                        <SparklesIcon className="w-5 h-5 mr-2 text-purple-500" /> {t('data-asset-reviews:editor.aiAssistedReview')}
                    </h4>
                    <Button
                        onClick={handleAiAnalysisClick}
                        disabled={isAnalyzing || isLoadingContent || !definition}
                        title={!definition && !isLoadingContent ? t('data-asset-reviews:editor.aiContentRequired') : ""}
                    >
                        {isAnalyzing && <ActionSpinner className="mr-2" />}
                        {analysisResult ? t('data-asset-reviews:editor.rerunAiAnalysis') : t('data-asset-reviews:editor.runAiAnalysis')}
                    </Button>
                    {analysisError && (
                        <Alert variant="destructive">
                            <AlertCircle className="h-4 w-4" />
                            <AlertDescription>{analysisError}</AlertDescription>
                        </Alert>
                    )}
                    {analysisResult && (
                        <Card className="mt-2">
                            <CardHeader className="pb-2">
                                <CardTitle className="text-base">
                                    {t('data-asset-reviews:editor.aiAnalysisSummary')}
                                    {!analysisResult.phase1_passed && (
                                        <Badge variant="destructive" className="ml-2">{t('data-asset-reviews:editor.securityWarning')}</Badge>
                                    )}
                                </CardTitle>
                                <p className="text-xs text-muted-foreground">
                                    {t('data-asset-reviews:editor.modelLabel')}: {analysisResult.model_used || t('common:states.notAvailable')} |
                                    {t('data-asset-reviews:editor.generatedLabel')}: <RelativeDate date={analysisResult.timestamp} />
                                </p>
                            </CardHeader>
                            <CardContent>
                                {analysisNoticeText && (
                                    <p className="mb-2 text-sm text-muted-foreground">
                                        {analysisNoticeText}
                                    </p>
                                )}
                                {/* Render as plain text if security check failed */}
                                {!showSummary ? null : !analysisResult.render_as_markdown ? (
                                    <div className="p-3 bg-muted rounded-md font-mono text-xs whitespace-pre-wrap">
                                        {analysisResult.analysis_summary}
                                    </div>
                                ) : (
                                    <div className="markdown-container prose prose-xs dark:prose-invert max-w-none p-3 bg-muted rounded-md overflow-x-auto">
                                        <ReactMarkdown>
                                            {analysisResult.analysis_summary}
                                        </ReactMarkdown>
                                    </div>
                                )}
                            </CardContent>
                        </Card>
                    )}
                </div>
            )}

            {/* LLM Consent Dialog */}
            {showConsentDialog && llmConfig && (
                <LLMConsentDialog
                    open={showConsentDialog}
                    onOpenChange={setShowConsentDialog}
                    onAccept={performAiAnalysis}
                    llmConfig={llmConfig}
                />
            )}
        </div>
    );
} 