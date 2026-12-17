import { Link } from 'react-router-dom'
import { cn } from '@/lib/utils'
import { conceptDetailPath, conceptDisplayLabel } from '@/lib/concept-path'

type Props = {
  iri: string
  label?: string | null
  className?: string
}

/** Inline link from a concept badge to the concept's glossary detail page. */
export default function ConceptLink({ iri, label, className }: Props) {
  const text = conceptDisplayLabel(iri, label)
  // Without an IRI there is no concept page to open (an empty segment would
  // land on the concept browser list), so show the label as plain text.
  if (!iri) return <span className={className}>{text}</span>
  return (
    <Link to={conceptDetailPath(iri)} className={cn('hover:underline', className)} title={iri}>
      {text}
    </Link>
  )
}
