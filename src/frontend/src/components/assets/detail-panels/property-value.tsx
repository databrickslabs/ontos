import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@/components/ui/table';

// Nested objects are shown this deep; deeper values are summarized on one line
const MAX_DEPTH = 2;
// Rows of a list of objects shown before "Show all"
const ROW_LIMIT = 10;
// Columns of a list of objects shown at most (the most common keys first)
const COLUMN_LIMIT = 6;

/** A property key as a label: `source_path` → `Source Path`, `columnCount` → `Column Count`. */
export function humanizeKey(key: string): string {
  return key
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_.-]+/g, ' ')
    .trim()
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isScalar(value: unknown): boolean {
  return value === null || value === undefined || typeof value !== 'object';
}

/** One line for a value too deep to lay out: `key: value, …` or `[3 items]`. */
function summarize(value: unknown, itemsLabel: (count: number) => string): string {
  if (Array.isArray(value)) return itemsLabel(value.length);
  if (isPlainObject(value)) {
    return Object.entries(value)
      .map(([k, v]) => `${humanizeKey(k)}: ${isScalar(v) ? String(v) : '…'}`)
      .join(', ');
  }
  return String(value);
}

/** The keys of a list of objects as table columns, the most common first. */
function columnsOf(rows: Record<string, unknown>[]): string[] {
  const counts = new Map<string, number>();
  rows.forEach((row) => Object.keys(row).forEach((k) => counts.set(k, (counts.get(k) ?? 0) + 1)));
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, COLUMN_LIMIT)
    .map(([k]) => k);
}

function ObjectRows({ rows }: { rows: Record<string, unknown>[] }) {
  const { t } = useTranslation('assets');
  const [showAll, setShowAll] = useState(false);
  const columns = columnsOf(rows);
  const visible = showAll ? rows : rows.slice(0, ROW_LIMIT);
  return (
    <div className="space-y-1">
      <div className="rounded-md border">
        <Table>
          <TableHeader>
            <TableRow>
              {columns.map((c) => (
                <TableHead key={c} className="h-8 text-xs">{humanizeKey(c)}</TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {visible.map((row, i) => (
              <TableRow key={i}>
                {columns.map((c) => (
                  <TableCell key={c} className="py-1.5 text-xs">
                    <PropertyValue value={row[c]} depth={MAX_DEPTH} />
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {rows.length > ROW_LIMIT && (
        <Button variant="link" size="sm" className="h-auto p-0 text-xs" onClick={() => setShowAll(!showAll)}>
          {showAll
            ? t('detail.panels.showFewer')
            : t('detail.panels.showAll', { count: rows.length })}
        </Button>
      )}
    </div>
  );
}

/**
 * A property value laid out to be read, never as raw JSON: scalars as text,
 * booleans as Yes/No, lists of scalars as chips, lists of objects as a table,
 * and objects as labelled sub-rows (summarized on one line below MAX_DEPTH).
 */
export function PropertyValue({ value, depth = 0 }: { value: unknown; depth?: number }) {
  const { t } = useTranslation('assets');
  const itemsLabel = (count: number) => t('detail.panels.items', { count });

  if (value === null || value === undefined || value === '') {
    return <span className="text-muted-foreground">—</span>;
  }
  if (typeof value === 'boolean') {
    return <span className="text-sm">{value ? t('detail.yes') : t('detail.no')}</span>;
  }
  if (!isScalar(value) && depth >= MAX_DEPTH) {
    return <span className="text-sm text-muted-foreground">{summarize(value, itemsLabel)}</span>;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="text-muted-foreground">—</span>;
    if (value.every(isScalar)) {
      return (
        <div className="flex flex-wrap gap-1">
          {value.map((v, i) => (
            <Badge key={i} variant="secondary" className="text-xs font-normal">{String(v)}</Badge>
          ))}
        </div>
      );
    }
    if (value.every(isPlainObject)) {
      return <ObjectRows rows={value as Record<string, unknown>[]} />;
    }
    return <span className="text-sm text-muted-foreground">{itemsLabel(value.length)}</span>;
  }
  if (isPlainObject(value)) {
    const entries = Object.entries(value);
    if (entries.length === 0) return <span className="text-muted-foreground">—</span>;
    return <PropertyList entries={entries} depth={depth + 1} nested />;
  }
  return <span className="text-sm break-words">{String(value)}</span>;
}

/** Labelled rows of properties: the label left, the laid-out value right. */
export function PropertyList({ entries, depth = 0, nested = false }: {
  entries: [string, unknown][];
  depth?: number;
  nested?: boolean;
}) {
  return (
    <dl className={nested ? 'grid gap-1.5 border-l pl-3' : 'grid gap-3'}>
      {entries.map(([key, value]) => (
        <div key={key} className="grid grid-cols-3 gap-2 items-start">
          <dt className={`${nested ? 'text-xs' : 'text-sm'} font-medium text-muted-foreground col-span-1`}>
            {humanizeKey(key)}
          </dt>
          <dd className="col-span-2 min-w-0">
            <PropertyValue value={value} depth={depth} />
          </dd>
        </div>
      ))}
    </dl>
  );
}
