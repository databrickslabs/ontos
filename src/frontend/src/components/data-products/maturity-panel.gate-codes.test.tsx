/**
 * A gate that failed because the asset's Unity Catalog table couldn't be read
 * carries a code; the panel shows it in the UI language, not the English text.
 */
import { screen } from '@testing-library/react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { renderWithProviders } from '@/test/utils';
import { MaturityPanel } from './maturity-panel';
import type { MaturityReport } from '@/types/maturity';

const ENGLISH = "Table main.sales.orders can't be read from Unity Catalog, "
  + 'so its fields are missing.';

const REPORT: MaturityReport = {
  entity_type: 'DataProduct',
  entity_id: 'p-1',
  entity_name: 'Orders',
  achieved_level_order: null,
  achieved_level_name: null,
  total_levels: 1,
  gates_passed: 0,
  gates_total: 2,
  levels: [{
    level_order: 1,
    level_name: 'Documented',
    level_icon: null,
    level_color: null,
    achieved: false,
    gates: [
      {
        gate_id: 'g-1', policy_id: 'p-1', policy_name: 'Columns documented', required: true,
        passed: false, message: ENGLISH,
        message_code: 'maturity_uc_table_unreadable',
        message_params: { tableName: 'main.sales.orders' },
      },
      {
        gate_id: 'g-2', policy_id: 'p-2', policy_name: 'Has owner', required: true,
        passed: false, message: 'Assertion failed: has_owner',
      },
    ],
  }],
  evaluated_at: '2026-11-07T10:00:00Z',
  evaluated_by: null,
  notices: [],
};

async function renderPanel(lng: string) {
  await i18n.changeLanguage(lng);
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async (url: string) => ({
    ok: true,
    json: async () => (url.includes('/history') ? [] : REPORT),
  })));
  renderWithProviders(<MaturityPanel entityType="DataProduct" entityId="p-1" />);
  // The next level to reach (here the first) is open without a click
  await screen.findByTestId('maturity-summary');
}

describe('MaturityPanel gate codes', () => {
  afterEach(async () => {
    vi.unstubAllGlobals();
    await i18n.changeLanguage('en');
  });

  it('shows a coded gate message in Portuguese', async () => {
    await renderPanel('pt');

    expect(await screen.findByText(
      'A tabela main.sales.orders não pode ser lida do Unity Catalog, '
      + 'por isso os campos dela estão ausentes.',
    )).toBeInTheDocument();
    expect(screen.queryByText(ENGLISH)).not.toBeInTheDocument();
    // A gate without a code keeps its own message
    expect(screen.getByText('Assertion failed: has_owner')).toBeInTheDocument();
  });

  it('shows a coded gate message in English', async () => {
    await renderPanel('en');

    expect(await screen.findByText(ENGLISH)).toBeInTheDocument();
  });

  it('shows a gate evaluation error in Portuguese', async () => {
    const gate = REPORT.levels[0].gates[0];
    const saved = { ...gate };
    Object.assign(gate, {
      message: 'Gate Columns documented could not be evaluated.',
      message_code: 'maturity_gate_error',
      message_params: { gateName: 'Columns documented' },
    });
    try {
      await renderPanel('pt');
      expect(await screen.findByText(
        'Não foi possível avaliar o gate Columns documented. Os detalhes estão no log do servidor.',
      )).toBeInTheDocument();
    } finally {
      Object.assign(gate, saved);
    }
  });

  it('falls back to the server text for an unknown code', async () => {
    const gate = REPORT.levels[0].gates[0];
    const original = gate.message_code;
    gate.message_code = 'maturity_something_new';
    try {
      await renderPanel('pt');
      expect(await screen.findByText(ENGLISH)).toBeInTheDocument();
    } finally {
      gate.message_code = original;
    }
  });
});

describe('MaturityPanel gate that could not be evaluated', () => {
  afterEach(async () => {
    vi.unstubAllGlobals();
    await i18n.changeLanguage('en');
  });

  it('marks it "not evaluated" instead of failed', async () => {
    const gate = REPORT.levels[0].gates[0];
    gate.evaluated = false;
    try {
      await renderPanel('pt');
      expect(await screen.findByText('Não avaliado')).toBeInTheDocument();
      expect(screen.getAllByText('Não avaliado')).toHaveLength(1);
    } finally {
      delete gate.evaluated;
    }
  });

  it('shows no marker for an evaluated gate', async () => {
    await renderPanel('en');
    await screen.findByText('Has owner');
    expect(screen.queryByText('Not evaluated')).not.toBeInTheDocument();
  });
});

describe('MaturityPanel result that is not stored', () => {
  afterEach(async () => {
    vi.unstubAllGlobals();
    await i18n.changeLanguage('en');
    delete REPORT.stored;
  });

  it('says a live result is not stored', async () => {
    REPORT.stored = false;
    await renderPanel('pt');
    expect(await screen.findByTestId('maturity-not-stored')).toHaveTextContent(
      'Calculado agora e não salvo',
    );
  });

  it('says nothing for a stored result', async () => {
    REPORT.stored = true;
    await renderPanel('en');
    await screen.findByText('Has owner');
    expect(screen.queryByTestId('maturity-not-stored')).not.toBeInTheDocument();
  });
});

describe('MaturityPanel gate whose UC tags or lineage are not read (#2018)', () => {
  const CODES = [
    'maturity_uc_data_disabled',
    'maturity_uc_data_no_warehouse',
    'maturity_uc_data_unavailable',
  ];
  const LOCALES = ['en', 'pt', 'es', 'fr', 'it', 'de', 'nl', 'ja'];

  afterEach(async () => {
    vi.unstubAllGlobals();
    await i18n.changeLanguage('en');
  });

  it.each(LOCALES.flatMap((lng) => CODES.map((code) => [lng, code])))(
    'has text for %s in %s with the table name',
    (lng, code) => {
      const text = i18n.getFixedT(lng)(`data-products:maturityGateCodes.${code}`, {
        tableName: 'main.sales.orders',
      });

      expect(text).not.toBe(`data-products:maturityGateCodes.${code}`);
      expect(text).toContain('main.sales.orders');
    },
  );

  it('shows the German text of a gate that was not evaluated', async () => {
    const gate = REPORT.levels[0].gates[0];
    const saved = {
      passed: gate.passed, message: gate.message, message_code: gate.message_code,
      message_params: gate.message_params,
    };
    Object.assign(gate, {
      passed: false,
      evaluated: false,
      message: 'No SQL warehouse is configured',
      message_code: 'maturity_uc_data_no_warehouse',
      message_params: { tableName: 'main.sales.orders' },
    });
    try {
      await renderPanel('de');
      expect(await screen.findByText(
        'Es ist kein SQL-Warehouse konfiguriert, daher können die Tags und die Lineage '
        + 'der Tabelle main.sales.orders für das Gate nicht gelesen werden.',
      )).toBeInTheDocument();
      expect(screen.queryByText('No SQL warehouse is configured')).not.toBeInTheDocument();
    } finally {
      Object.assign(gate, saved);
      delete gate.evaluated;
    }
  });
});
