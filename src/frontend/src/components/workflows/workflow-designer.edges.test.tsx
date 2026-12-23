/**
 * The designer's edge handlers (connect, reconnect, delete, remove) drive the real
 * component: the ReactFlow props are captured and the handlers called as React Flow
 * would, then the canvas edges and the saved steps are checked.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { Connection, Edge, EdgeChange, ReactFlowProps } from 'reactflow';

import WorkflowDesigner from './workflow-designer';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), toast: vi.fn() }));
const flow = vi.hoisted(() => ({ props: null as unknown }));

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: api.get, post: api.post, put: api.put }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: api.toast }) }));
vi.mock('./template-vars-inspector', () => ({ default: () => null }));
vi.mock('reactflow', async (importOriginal) => {
  const actual = await importOriginal<typeof import('reactflow')>();
  const RealReactFlow = actual.default;
  return {
    ...actual,
    default: (props: ReactFlowProps) => {
      flow.props = props;
      return <RealReactFlow {...props} />;
    },
  };
});

const GREEN = '#22c55e';
const RED = '#ef4444';

const rfProps = () => flow.props as ReactFlowProps;
const edges = () => rfProps().edges as Edge[];
const edgeBetween = (source: string, handle: string, target: string) =>
  edges().find(e => e.source === source && e.sourceHandle === handle && e.target === target);

function step(stepId: string, stepType: string, extra: Record<string, unknown> = {}) {
  return { step_id: stepId, name: stepId, step_type: stepType, config: {}, order: 0, ...extra };
}

const v = (stepId: string, extra: Record<string, unknown> = {}) =>
  step(stepId, 'validation', extra);

function workflowWith(steps: ReturnType<typeof step>[]) {
  return {
    id: 'wf-1', name: 'Edges', description: '', workflow_type: 'process', is_active: false,
    is_default: false, version: 1, scope: { type: 'all', ids: [] },
    trigger: { type: 'manual', entity_types: [] },
    steps: steps.map((s, order) => ({ ...s, order })),
  };
}

async function renderDesigner(steps: ReturnType<typeof step>[]) {
  api.get.mockImplementation(async (url: string) => (
    url === '/api/workflows/wf-1' ? { data: workflowWith(steps) } : { data: [] }
  ));
  const view = render(
    <MemoryRouter initialEntries={['/workflows/wf-1']}>
      <WorkflowDesigner workflowId="wf-1" />
    </MemoryRouter>,
  );
  await waitFor(() => expect(edges().length).toBeGreaterThan(0));
  return view;
}

const connect = (c: Partial<Connection>) =>
  act(() => rfProps().onConnect!({ sourceHandle: null, targetHandle: null, ...c } as Connection));
const reconnect = (old: Edge, c: Partial<Connection>) =>
  act(() => rfProps().onReconnect!(
    old, { sourceHandle: null, targetHandle: null, ...c } as Connection,
  ));
const deleteEdge = (id: string) =>
  act(() => (edges().find(e => e.id === id)!.data.onDelete as (id: string) => void)(id));
const changeEdges = (changes: EdgeChange[]) => act(() => rfProps().onEdgesChange!(changes));

async function savedSteps() {
  fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  return api.put.mock.calls[0][1].steps as Array<Record<string, unknown>>;
}
const saved = (steps: Array<Record<string, unknown>>, stepId: string) =>
  steps.find(s => s.step_id === stepId)!;

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.post.mockResolvedValue({ data: {} });
  api.put.mockImplementation(async (_url: string, body: unknown) => ({ data: body }));
  flow.props = null;
});

describe('WorkflowDesigner onConnect', () => {
  it('creates a Pass edge from the pass handle and sets on_pass', async () => {
    await renderDesigner([v('a'), v('b')]);
    await connect({ source: 'a', target: 'b', sourceHandle: 'pass' });

    const edge = edgeBetween('a', 'pass', 'b')!;
    expect(edge.id).toBe('a-pass-to-b');
    expect(edge.label).toBe('Pass');
    expect(edge.style).toEqual({ stroke: GREEN });
    expect((edge.labelStyle as { fill: string }).fill).toBe(GREEN);
    expect(edge.type).toBe('deletable');

    const steps = await savedSteps();
    expect(saved(steps, 'a').on_pass).toBe('b');
    expect(saved(steps, 'a').on_fail).toBeUndefined();
  });

  it('creates a Fail edge from the fail handle and sets on_fail', async () => {
    await renderDesigner([v('a'), v('b')]);
    await connect({ source: 'a', target: 'b', sourceHandle: 'fail' });

    const edge = edgeBetween('a', 'fail', 'b')!;
    expect(edge.label).toBe('Fail');
    expect(edge.style).toEqual({ stroke: RED });
    expect((edge.labelStyle as { fill: string }).fill).toBe(RED);

    const steps = await savedSteps();
    expect(saved(steps, 'a').on_fail).toBe('b');
    expect(saved(steps, 'a').on_pass).toBeUndefined();
  });

  it('labels the branches of a conditional step True and False', async () => {
    await renderDesigner([
      step('a', 'conditional', { config: { condition: 'true' } }), v('b'),
    ]);
    await connect({ source: 'a', target: 'b', sourceHandle: 'pass' });
    await connect({ source: 'a', target: 'b', sourceHandle: 'fail' });

    expect(edgeBetween('a', 'pass', 'b')!.label).toBe('True');
    expect(edgeBetween('a', 'fail', 'b')!.label).toBe('False');
  });

  it('replaces the existing edge from the same source handle', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b'), v('c')]);
    expect(edgeBetween('a', 'pass', 'b')).toBeDefined();
    await connect({ source: 'a', target: 'c', sourceHandle: 'pass' });

    expect(edgeBetween('a', 'pass', 'b')).toBeUndefined();
    expect(edgeBetween('a', 'pass', 'c')!.id).toBe('a-pass-to-c');
    expect(edges().filter(e => e.source === 'a')).toHaveLength(1);
    expect(saved(await savedSteps(), 'a').on_pass).toBe('c');
  });

  it('defaults to the pass handle when sourceHandle is null', async () => {
    await renderDesigner([v('a'), v('b')]);
    await connect({ source: 'a', target: 'b', sourceHandle: null });

    const edge = edgeBetween('a', 'pass', 'b')!;
    expect(edge.label).toBe('Pass');
    expect(saved(await savedSteps(), 'a').on_pass).toBe('b');
  });

  it('does nothing when the source or the target is missing', async () => {
    await renderDesigner([v('a'), v('b')]);
    const before = edges().length;
    await connect({ source: null, target: 'b', sourceHandle: 'pass' });
    await connect({ source: 'a', target: null, sourceHandle: 'pass' });

    expect(edges()).toHaveLength(before);
    const steps = await savedSteps();
    expect(saved(steps, 'a').on_pass).toBeUndefined();
  });

  it('makes the connected step the first one when connecting from the trigger', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b')]);
    await connect({ source: 'trigger', target: 'b' });

    const triggerEdges = edges().filter(e => e.source === 'trigger');
    expect(triggerEdges).toHaveLength(1);
    expect(triggerEdges[0].target).toBe('b');
    // The trigger edge is moved, never deleted, and is not a pass/fail edge
    expect(triggerEdges[0].data?.onDelete).toBeUndefined();
    expect(edges().some(e => e.id === 'a-pass-to-b')).toBe(false);

    const steps = await savedSteps();
    expect(steps.map(s => s.step_id)).toEqual(['b', 'a']);
    expect(saved(steps, 'a').on_pass).toBe('b');
  });
});

describe('WorkflowDesigner onReconnect', () => {
  it('moves a pass edge to another target and keeps its Pass look', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b'), v('c')]);
    const old = edgeBetween('a', 'pass', 'b')!;
    await reconnect(old, { source: 'a', target: 'c', sourceHandle: 'pass' });

    expect(edgeBetween('a', 'pass', 'b')).toBeUndefined();
    const edge = edgeBetween('a', 'pass', 'c')!;
    expect(edge.label).toBe('Pass');
    expect(edge.style).toEqual({ stroke: GREEN });
    expect((edge.labelStyle as { fill: string }).fill).toBe(GREEN);
    expect(saved(await savedSteps(), 'a').on_pass).toBe('c');
  });

  it('moves a fail edge to another target and keeps its Fail look', async () => {
    await renderDesigner([v('a', { on_fail: 'b' }), v('b'), v('c')]);
    const old = edgeBetween('a', 'fail', 'b')!;
    await reconnect(old, { source: 'a', target: 'c', sourceHandle: 'fail' });

    const edge = edgeBetween('a', 'fail', 'c')!;
    expect(edge.label).toBe('Fail');
    expect(edge.style).toEqual({ stroke: RED });
    expect(saved(await savedSteps(), 'a').on_fail).toBe('c');
  });

  it('keeps the other edges of the step', async () => {
    await renderDesigner([
      v('a', { on_pass: 'b', on_fail: 'c' }), v('b'), v('c'),
    ]);
    const old = edgeBetween('a', 'pass', 'b')!;
    await reconnect(old, { source: 'a', target: 'c', sourceHandle: 'pass' });

    expect(edges().filter(e => e.source === 'a')).toHaveLength(2);
    expect(edgeBetween('a', 'fail', 'c')).toBeDefined();
    expect(edgeBetween('a', 'pass', 'c')).toBeDefined();
  });

  it('does nothing when the new connection has no source or target', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b')]);
    const old = edgeBetween('a', 'pass', 'b')!;
    await reconnect(old, { source: 'a', target: null, sourceHandle: 'pass' });

    expect(edgeBetween('a', 'pass', 'b')).toBeDefined();
    expect(saved(await savedSteps(), 'a').on_pass).toBe('b');
  });

  it('moves the trigger edge to another step and makes it the first one', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b')]);
    const old = edges().find(e => e.source === 'trigger')!;
    expect(old.target).toBe('a');
    await reconnect(old, { source: 'trigger', target: 'b' });

    const triggerEdges = edges().filter(e => e.source === 'trigger');
    expect(triggerEdges).toHaveLength(1);
    expect(triggerEdges[0].target).toBe('b');
    expect((await savedSteps()).map(s => s.step_id)).toEqual(['b', 'a']);
  });

  it('ignores a trigger edge dragged onto the handle of another node', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b')]);
    const old = edges().find(e => e.source === 'trigger')!;
    await reconnect(old, { source: 'a', target: 'b', sourceHandle: 'pass' });

    const triggerEdges = edges().filter(e => e.source === 'trigger');
    expect(triggerEdges).toHaveLength(1);
    expect(triggerEdges[0].target).toBe('a');
    expect((await savedSteps()).map(s => s.step_id)).toEqual(['a', 'b']);
  });
});

describe('WorkflowDesigner onDeleteEdge (edgesWithDelete)', () => {
  it('removes a pass edge and clears on_pass', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b')]);
    await deleteEdge('a-pass');

    expect(edgeBetween('a', 'pass', 'b')).toBeUndefined();
    expect(saved(await savedSteps(), 'a').on_pass).toBeUndefined();
  });

  it('removes a fail edge and clears on_fail', async () => {
    await renderDesigner([v('a', { on_fail: 'b' }), v('b')]);
    await deleteEdge('a-fail');

    expect(edgeBetween('a', 'fail', 'b')).toBeUndefined();
    expect(saved(await savedSteps(), 'a').on_fail).toBeUndefined();
  });

  it('keeps the other edge of the step', async () => {
    await renderDesigner([
      v('a', { on_pass: 'b', on_fail: 'c' }), v('b'), v('c'),
    ]);
    await deleteEdge('a-pass');

    expect(edges().filter(e => e.source === 'a').map(e => e.id)).toEqual(['a-fail']);
    const a = saved(await savedSteps(), 'a');
    expect(a.on_pass).toBeUndefined();
    expect(a.on_fail).toBe('c');
  });

  it('wires onDelete into every edge except the trigger edge', async () => {
    await renderDesigner([v('a', { on_pass: 'b', on_fail: 'b' }), v('b')]);

    const withDelete = edges().filter(e => e.source !== 'trigger');
    expect(withDelete).toHaveLength(2);
    for (const e of withDelete) expect(typeof e.data.onDelete).toBe('function');
    expect(edges().find(e => e.source === 'trigger')!.data?.onDelete).toBeUndefined();
  });
});

describe('WorkflowDesigner onEdgesChange (remove)', () => {
  it('clears on_pass when a pass edge is removed', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b')]);
    await changeEdges([{ type: 'remove', id: 'a-pass' }]);

    expect(edges().some(e => e.id === 'a-pass')).toBe(false);
    expect(saved(await savedSteps(), 'a').on_pass).toBeUndefined();
  });

  it('clears on_fail when a fail edge is removed', async () => {
    await renderDesigner([v('a', { on_fail: 'b' }), v('b')]);
    await changeEdges([{ type: 'remove', id: 'a-fail' }]);

    expect(saved(await savedSteps(), 'a').on_fail).toBeUndefined();
  });

  it('leaves the steps alone when the removed edge is unknown', async () => {
    await renderDesigner([v('a', { on_pass: 'b' }), v('b')]);
    await changeEdges([{ type: 'remove', id: 'ghost-edge' }]);

    expect(saved(await savedSteps(), 'a').on_pass).toBe('b');
  });

  it('does not touch the other steps', async () => {
    await renderDesigner([
      v('a', { on_pass: 'b' }), v('b', { on_pass: 'c' }), v('c'),
    ]);
    await changeEdges([{ type: 'remove', id: 'a-pass' }]);

    const steps = await savedSteps();
    expect(saved(steps, 'a').on_pass).toBeUndefined();
    expect(saved(steps, 'b').on_pass).toBe('c');
  });
});
