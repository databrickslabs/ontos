import { Trans } from 'react-i18next';

interface RuleSentenceProps {
  kind: string;
  assignee: string;
  action: string;
  target?: string | null;
}

/** One translated sentence per rule kind, so each language orders who / action / target itself. */
export default function RuleSentence({ kind, assignee, action, target }: RuleSentenceProps) {
  return (
    <Trans
      i18nKey={`access-policies:details.ruleSentence.${kind}${target ? '' : 'NoTarget'}`}
      values={{ assignee, action, target: target || '' }}
      components={{ who: <strong />, act: <strong />, tgt: <code className="rounded bg-muted px-1" /> }}
    />
  );
}
