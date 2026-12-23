import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Bot, Copy } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { useApi } from '@/hooks/use-api';
import { useToast } from '@/hooks/use-toast';
import type { AgentContract, AgentContractWarning } from '@/types/authority-resolution';

interface Props {
  relationId: string;
}

/** The agent contract of one AR: the prompt fragment and an example call, each copyable. */
export default function AgentContractDialog({ relationId }: Props) {
  const { t } = useTranslation(['authority-resolution', 'common']);
  const { get } = useApi();
  const { toast } = useToast();
  const [open, setOpen] = useState(false);
  const [contract, setContract] = useState<AgentContract | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  // Each load gets a number; a response from an earlier load (the dialog was closed and reopened)
  // is dropped, so it cannot replace the contract the latest open asked for.
  const latestLoad = useRef(0);

  const load = async () => {
    const attempt = ++latestLoad.current;
    setContract(null);
    setLoading(true);
    setFailed(false);
    const { data, error } = await get<AgentContract>(`/api/authority/relations/${encodeURIComponent(relationId)}/agent-contract`);
    if (attempt !== latestLoad.current) return;
    setLoading(false);
    if (error || !data) {
      setFailed(true);
      return;
    }
    setContract(data);
  };

  const openDialog = () => {
    setOpen(true);
    load();
  };

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast({ title: t('agentContract.copied') });
    } catch (err) {
      console.error('Copy of the agent contract failed', err);
      toast({ title: t('agentContract.copyFailed'), variant: 'destructive' });
    }
  };

  const example = contract?.tools[0]?.example;
  // The warning's code is translated with its params; the English message is the fallback for a
  // code this UI does not know (an older or newer backend).
  const warningText = (w: AgentContractWarning) =>
    t(`agentContract.warningCodes.${w.code}`, { ...w.params, defaultValue: w.message });

  return (
    <>
      <Button variant="outline" size="sm" onClick={openDialog}>
        <Bot className="h-4 w-4 mr-1" /> {t('agentContract.buttonAgentContract')}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{t('agentContract.title')}</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">{t('agentContract.description')}</p>
          {loading && <p className="text-sm">{t('agentContract.loading')}</p>}
          {failed && <p className="text-sm text-destructive">{t('agentContract.loadFailed')}</p>}
          {contract && (
            <div className="space-y-4">
              {contract.warning_details.length > 0 && (
                <div>
                  <h3 className="text-sm font-medium mb-1">{t('agentContract.warnings')}</h3>
                  <ul className="list-disc pl-5 text-sm space-y-1">
                    {contract.warning_details.map((w) => (
                      <li key={`${w.code}:${JSON.stringify(w.params)}`}>{warningText(w)}</li>
                    ))}
                  </ul>
                </div>
              )}
              <section>
                <div className="flex items-center justify-between mb-1">
                  <h3 className="text-sm font-medium">{t('agentContract.promptTitle')}</h3>
                  <Button variant="outline" size="sm" onClick={() => copy(contract.prompt)}>
                    <Copy className="h-4 w-4 mr-1" /> {t('agentContract.copy')}
                  </Button>
                </div>
                <pre className="whitespace-pre-wrap break-words rounded-md bg-muted p-3 text-xs">{contract.prompt}</pre>
              </section>
              {example && (
                <section>
                  <div className="flex items-center justify-between mb-1">
                    <h3 className="text-sm font-medium">{t('agentContract.exampleTitle')}</h3>
                    <Button variant="outline" size="sm" onClick={() => copy(JSON.stringify(example, null, 2))}>
                      <Copy className="h-4 w-4 mr-1" /> {t('agentContract.copy')}
                    </Button>
                  </div>
                  <pre className="whitespace-pre-wrap break-words rounded-md bg-muted p-3 text-xs">{JSON.stringify(example, null, 2)}</pre>
                </section>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
