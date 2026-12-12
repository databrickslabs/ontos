import React, { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { EntitySemanticLink } from '@/types/semantic-link'
import { BookOpen, Shapes } from 'lucide-react'

type Props = {
  links: EntitySemanticLink[]
  onRemove?: (linkId: string) => void
  trailing?: React.ReactNode
}

const isBadLabel = (label?: string) => !!label && (/^https?:\/\//i.test(label) || /^urn:/i.test(label))
const iriTail = (iri: string) => (iri.split(/[\/#]/).pop() || iri)
const displayLabel = (iri: string, label?: string) => isBadLabel(label) ? iriTail(iri) : (label || iriTail(iri))

// The kinds a chip can name. The concept details carry the real type: the search
// types every row 'class' or 'concept', and a glossary term is stored as a SKOS concept.
const KNOWN_KINDS = new Set(['class', 'concept', 'property', 'individual', 'term'])

export default function LinkedConceptChips({ links, onRemove, trailing }: Props) {
  const { t } = useTranslation(['semantic-models', 'common'])
  const [resolved, setResolved] = useState<Record<string, string>>({})
  // The kind of each IRI (class, term, ...), from its concept details (#1625)
  const [kinds, setKinds] = useState<Record<string, string>>({})

  useEffect(() => {
    let cancelled = false
    const fetchLabels = async () => {
      const irisToResolve = (links || [])
        .map(l => l.iri)
        .filter(iri => iri && !resolved[iri])
      if (irisToResolve.length === 0) return

      await Promise.all(irisToResolve.map(async iri => {
        try {
          // Try exact search by IRI
          const r1 = await fetch(`/api/semantic-models/concepts?q=${encodeURIComponent(iri)}&limit=5`)
          if (r1.ok) {
            const data = await r1.json()
            const exact = Array.isArray(data) ? data.find((d: any) => (d.value === iri || d.iri === iri) && d.label) : undefined
            if (exact && !cancelled) {
              setResolved(prev => ({ ...prev, [iri]: (exact.label as string) }))
              return
            }
          }
          // Fallback: try by iri tail
          const tail = iriTail(iri)
          const r2 = await fetch(`/api/semantic-models/concepts?q=${encodeURIComponent(tail)}&limit=10`)
          if (r2.ok) {
            const data2 = await r2.json()
            const exact2 = Array.isArray(data2) ? data2.find((d: any) => (d.value === iri || d.iri === iri) && d.label) : undefined
            if (exact2 && !cancelled) {
              setResolved(prev => ({ ...prev, [iri]: exact2.label as string }))
            } else if (Array.isArray(data2)) {
              // If not exact, pick the first entry that mentions the tail
              const candidate = data2.find((d: any) => typeof d.label === 'string' && d.label.toLowerCase().includes(tail.toLowerCase()))
              if (candidate && candidate.label && !cancelled) {
                setResolved(prev => ({ ...prev, [iri]: candidate.label as string }))
              }
            }
          }
        } catch (_) {
          // ignore and keep fallback
        }
      }))
    }
    fetchLabels()
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [links])

  // One details read per IRI for its kind; a failed read leaves the chip without a marker
  useEffect(() => {
    let cancelled = false
    const iris = Array.from(new Set((links || []).map(l => l.iri).filter(Boolean)))
    iris.forEach(async iri => {
      try {
        const r = await fetch(`/api/knowledge/concepts/by-iri?iri=${encodeURIComponent(iri)}`)
        if (!r.ok) return
        const detail = await r.json()
        const type = detail?.concept_type
        if (!cancelled && typeof type === 'string' && KNOWN_KINDS.has(type)) {
          setKinds(prev => (prev[iri] === type ? prev : { ...prev, [iri]: type }))
        }
      } catch {
        // no marker for this chip
      }
    })
    return () => { cancelled = true }
  }, [links])

  if (!links || links.length === 0) {
    return (
      <div className="flex flex-wrap gap-2 items-center">
        <span className="text-sm text-muted-foreground">{t('semantic-models:linkedConcepts.empty')}</span>
        {trailing}
      </div>
    )
  }

  return (
    <div className="flex flex-wrap gap-2 items-center">
      {links.map((l) => {
        const kind = kinds[l.iri]
        // A SKOS concept (a glossary entry, also when imported without the term annotation) gets the book icon too
        const KindIcon = kind === 'term' || kind === 'concept' ? BookOpen : Shapes
        const kindLabel = kind ? t(`semantic-models:linkedConcepts.kinds.${kind}`) : undefined
        return (
        <span key={l.id} className="inline-flex items-center gap-1 border rounded px-2 py-1 text-sm max-w-[420px] truncate">
          {/* The kind marker: a class or term icon, named by its kind on hover and for screen readers */}
          <span
            className="inline-flex shrink-0"
            title={kindLabel}
            role={kindLabel ? 'img' : undefined}
            aria-label={kindLabel}
          >
            <KindIcon className="h-3 w-3" aria-hidden="true" />
          </span>
          <a
            href={`/concepts/search?tab=kg&path=${encodeURIComponent(l.iri)}`}
            className="hover:underline truncate"
            title={l.iri}
          >
            {resolved[l.iri] || displayLabel(l.iri, l.label)}
          </a>
          {onRemove && (
            <button
              aria-label={t('semantic-models:linkedConcepts.removeAria')}
              className="ml-1 text-muted-foreground hover:text-foreground"
              onClick={(e) => { e.preventDefault(); onRemove(l.id); }}
            >
              ×
            </button>
          )}
        </span>
        )
      })}
      {trailing}
    </div>
  )
}


