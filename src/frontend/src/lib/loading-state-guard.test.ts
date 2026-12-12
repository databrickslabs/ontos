/**
 * Loading-state guardrail (#297), run in CI (ESLint has the same rules for the
 * editor, see eslint.config.js): content that loads gets a layout-matched
 * skeleton, and spinners only go through ActionSpinner.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, normalize, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '..');

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === 'tests' ? [] : sourceFiles(path);
    return /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

const SKELETON_PRIMITIVE = join('components', 'ui', 'skeleton');

/** Modules a file imports, as paths relative to src (alias and relative imports). */
function importedModules(file: string, text: string): string[] {
  const specifiers = Array.from(
    text.matchAll(/(?:\bfrom|\bimport)\s*\(?\s*['"]([^'"]+)['"]/g),
    (m) => m[1],
  );
  return specifiers.flatMap((spec) => {
    if (spec.startsWith('@/')) return [normalize(spec.slice(2))];
    if (spec.startsWith('.')) return [normalize(join(dirname(file), spec))];
    return [];
  });
}

const files = sourceFiles(SRC).map((path) => ({
  path: relative(SRC, path),
  text: readFileSync(path, 'utf8'),
}));

describe('loading-state guardrail', () => {
  it('uses animate-spin only in ActionSpinner', () => {
    const offenders = files
      .filter((f) => f.path !== join('components', 'ui', 'action-spinner.tsx'))
      .filter((f) => /\banimate-spin\b/.test(f.text))
      .map((f) => f.path);
    expect(offenders).toEqual([]);
  });

  it('imports the Skeleton primitive only from the shared skeleton library', () => {
    const allowed = [join('components', 'common', 'list-view-skeleton.tsx'), join('components', 'ui', 'skeleton.tsx')];
    const offenders = files
      .filter((f) => !allowed.includes(f.path))
      .filter((f) =>
        importedModules(f.path, f.text).some((m) => m.replace(/\.tsx?$/, '') === SKELETON_PRIMITIVE),
      )
      .map((f) => f.path);
    expect(offenders).toEqual([]);
  });

  it('resolves alias and relative imports of the Skeleton primitive', () => {
    const primitive = (file: string, text: string) =>
      importedModules(file, text).some((m) => m.replace(/\.tsx?$/, '') === SKELETON_PRIMITIVE);
    expect(primitive(join('views', 'a.tsx'), "import { Skeleton } from '@/components/ui/skeleton';")).toBe(true);
    expect(primitive(join('components', 'ui', 'a.tsx'), "import { Skeleton } from './skeleton';")).toBe(true);
    expect(primitive(join('components', 'common', 'a.tsx'), 'import { Skeleton } from "../ui/skeleton.tsx";')).toBe(true);
    expect(primitive(join('views', 'a.tsx'), "const m = import('../components/ui/skeleton');")).toBe(true);
    expect(primitive(join('views', 'a.tsx'), "import { SkeletonLine } from '@/components/common/list-view-skeleton';")).toBe(false);
    expect(primitive(join('components', 'common', 'a.tsx'), "import { Skeleton } from './skeleton';")).toBe(false);
  });
});
