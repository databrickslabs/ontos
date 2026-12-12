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
  return (
    <Link to={conceptDetailPath(iri)} className={cn('hover:underline', className)} title={iri}>
      {conceptDisplayLabel(iri, label)}
    </Link>
  )
}
