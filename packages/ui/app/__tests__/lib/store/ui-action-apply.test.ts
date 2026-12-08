/**
 * Behavioral contract of lib/store/ui-action-apply.ts (#529):
 *
 * - Xylem owns validation. The UIAction tool checks dataset existence and
 *   spatial capability against hydrated Iceberg metadata, and the sandbox SDK
 *   emits an event only for the actions it accepted. So by default
 *   applyValidatedUIAction performs NO metadata lookup and forwards straight
 *   to handleUIAction — re-deciding legality in the browser duplicated server
 *   logic and vetoed correct actions on just-created datasets.
 *
 * - `assumeValidated: false` marks an action synthesized outside the UIAction
 *   tool (the chat executor's auto-surface net). Those get a metadata lookup,
 *   but the check is PERMISSIVE: only a resolved, definitively non-spatial
 *   object is dropped. A cache miss or failed lookup applies the action.
 *
 * - enqueueUIAction: chains actions per execution so async metadata lookups
 *   cannot reorder SSE-ordered actions; a failing action does not wedge the
 *   chain. clearUIActionQueue removes the entry on execution termination.
 */

jest.mock('@/lib/store/ui-action-handler', () => ({
  handleUIAction: jest.fn(),
}));
jest.mock('@/components/ui/use-toast', () => ({
  toast: jest.fn(),
}));

import { handleUIAction } from '@/lib/store/ui-action-handler';
import { toast } from '@/components/ui/use-toast';
import {
  applyValidatedUIAction,
  enqueueUIAction,
  clearUIActionQueue,
  hasUIActionQueue,
} from '@/lib/store/ui-action-apply';

const mockHandle = handleUIAction as jest.Mock;
const mockToast = toast as jest.Mock;

// Minimal QueryClient stand-in: fetchQuery runs the queryFn.
function makeQueryClient(overrides: Partial<{ fetchQuery: jest.Mock }> = {}) {
  return {
    fetchQuery:
      overrides.fetchQuery ??
      jest.fn(async ({ queryFn }: any) => queryFn()),
  } as any;
}

function makeClient(objects: Record<string, any>) {
  return {
    xylem: {
      getWorkspaceObject: jest.fn(async (id: string) => {
        if (!(id in objects)) throw new Error('404 not found');
        return objects[id];
      }),
    },
  } as any;
}

const spatialObject = (id: string) => ({
  id,
  title: `Spatial ${id}`,
  dimensions: { spatial: { crs: 'EPSG:4326' } },
});

const tabularObject = (id: string) => ({
  id,
  title: `Table ${id}`,
  dimensions: null,
});

/** Deps for an action Xylem already validated (the SDK path). */
const validatedDeps = (objects: Record<string, any> = {}) => ({
  client: makeClient(objects),
  queryClient: makeQueryClient(),
});

/** Deps for an action synthesized outside the UIAction tool. */
const unvalidatedDeps = (objects: Record<string, any> = {}) => ({
  client: makeClient(objects),
  queryClient: makeQueryClient(),
  assumeValidated: false,
});

beforeEach(() => {
  jest.clearAllMocks();
});

describe('applyValidatedUIAction — Xylem-validated actions (default)', () => {
  it('applies set_active_dataset without any metadata lookup', async () => {
    // The regression this fixes: the dataset was created seconds earlier, so a
    // client-side existence check could not see it yet. Xylem already said yes.
    const deps = validatedDeps();
    await applyValidatedUIAction(
      'set_active_dataset',
      { dataset_id: 'ds-brand-new' },
      deps,
    );

    expect(deps.client.xylem.getWorkspaceObject).not.toHaveBeenCalled();
    expect(deps.queryClient.fetchQuery).not.toHaveBeenCalled();
    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(mockHandle).toHaveBeenCalledWith({
      action: 'set_active_dataset',
      params: { dataset_id: 'ds-brand-new' },
    });
    expect(mockToast).not.toHaveBeenCalled();
  });

  it.each(['set_active_dataset', 'filter_dataset', 'set_layer_style'])(
    'applies %s for a dataset the browser has never seen',
    async (action) => {
      const deps = validatedDeps();
      await applyValidatedUIAction(action, { dataset_id: 'ds-unseen' }, deps);

      expect(deps.client.xylem.getWorkspaceObject).not.toHaveBeenCalled();
      expect(mockHandle).toHaveBeenCalledWith({
        action,
        params: { dataset_id: 'ds-unseen' },
      });
      expect(mockToast).not.toHaveBeenCalled();
    },
  );

  it('does not second-guess a non-spatial object Xylem accepted', async () => {
    // If Xylem accepted it, the browser applies it. Any disagreement is a
    // server-side bug to fix there, not something to silently paper over here.
    const deps = validatedDeps({ 'ds-t': tabularObject('ds-t') });
    await applyValidatedUIAction(
      'set_active_dataset',
      { dataset_id: 'ds-t' },
      deps,
    );

    expect(deps.client.xylem.getWorkspaceObject).not.toHaveBeenCalled();
    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(mockToast).not.toHaveBeenCalled();
  });

  it('forwards a dataset-bearing action with no dataset_id to the handler', async () => {
    // The handler's case bodies already treat an empty id as a no-op; there is
    // no separate rejection path to maintain here.
    await applyValidatedUIAction('set_active_dataset', {}, validatedDeps());

    expect(mockHandle).toHaveBeenCalledWith({
      action: 'set_active_dataset',
      params: {},
    });
    expect(mockToast).not.toHaveBeenCalled();
  });
});

describe('applyValidatedUIAction — unvalidated actions (auto-surface net)', () => {
  it('applies a spatial dataset after a successful lookup', async () => {
    const deps = unvalidatedDeps({ 'ds-1': spatialObject('ds-1') });
    await applyValidatedUIAction(
      'set_active_dataset',
      { dataset_id: 'ds-1' },
      deps,
    );

    expect(deps.client.xylem.getWorkspaceObject).toHaveBeenCalledWith('ds-1');
    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(mockToast).not.toHaveBeenCalled();
  });

  it('drops a resolved non-spatial dataset with a warning toast', async () => {
    await applyValidatedUIAction(
      'set_active_dataset',
      { dataset_id: 'ds-t' },
      unvalidatedDeps({ 'ds-t': tabularObject('ds-t') }),
    );

    expect(mockHandle).not.toHaveBeenCalled();
    expect(mockToast).toHaveBeenCalledTimes(1);
    expect(mockToast.mock.calls[0][0].description).toContain('no spatial data');
  });

  it('APPLIES when the object cannot be found (permissive-on-unknown)', async () => {
    // "Unknown" is not "invalid". Dropping here is what caused the original
    // bug, so an unresolvable id must fall through to the handler instead.
    const consoleWarn = jest
      .spyOn(console, 'warn')
      .mockImplementation(() => {});
    await applyValidatedUIAction(
      'set_layer_style',
      { dataset_id: 'ds-gone', style: 'heatmap' },
      unvalidatedDeps({}),
    );

    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(mockToast).not.toHaveBeenCalled();
    consoleWarn.mockRestore();
  });

  it('APPLIES when the metadata lookup itself fails', async () => {
    const consoleWarn = jest
      .spyOn(console, 'warn')
      .mockImplementation(() => {});
    const queryClient = makeQueryClient({
      fetchQuery: jest.fn(async () => {
        throw new Error('network down');
      }),
    });
    await applyValidatedUIAction(
      'filter_dataset',
      { dataset_id: 'ds-1', column: 'x', value: 'y' },
      { client: makeClient({}), queryClient, assumeValidated: false },
    );

    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(mockToast).not.toHaveBeenCalled();
    consoleWarn.mockRestore();
  });

  it('APPLIES when no Fangorn client is available for the lookup', async () => {
    const consoleWarn = jest
      .spyOn(console, 'warn')
      .mockImplementation(() => {});
    await applyValidatedUIAction(
      'set_active_dataset',
      { dataset_id: 'ds-1' },
      { client: null, queryClient: makeQueryClient(), assumeValidated: false },
    );

    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(mockToast).not.toHaveBeenCalled();
    consoleWarn.mockRestore();
  });

  it('skips the lookup entirely when dataset_id is absent', async () => {
    const deps = unvalidatedDeps();
    await applyValidatedUIAction('set_active_dataset', {}, deps);

    expect(deps.client.xylem.getWorkspaceObject).not.toHaveBeenCalled();
    expect(mockHandle).not.toHaveBeenCalled();
    expect(mockToast).not.toHaveBeenCalled();
  });

  it('resolves via the shared workspace-object query key', async () => {
    const fetchQuery = jest.fn(async ({ queryFn }: any) => queryFn());
    await applyValidatedUIAction(
      'set_active_dataset',
      { dataset_id: 'ds-1' },
      {
        client: makeClient({ 'ds-1': spatialObject('ds-1') }),
        queryClient: makeQueryClient({ fetchQuery }),
        assumeValidated: false,
      },
    );

    expect(fetchQuery).toHaveBeenCalledTimes(1);
    expect(fetchQuery.mock.calls[0][0].queryKey).toEqual([
      'workspace-object',
      'ds-1',
    ]);
  });
});

describe('applyValidatedUIAction — non-dataset actions and batches', () => {
  it('passes non-dataset actions through without metadata lookup', async () => {
    const deps = validatedDeps();
    await applyValidatedUIAction(
      'set_map_view',
      { longitude: -122.4, latitude: 37.8, zoom: 10 },
      deps,
    );

    expect(deps.client.xylem.getWorkspaceObject).not.toHaveBeenCalled();
    expect(mockHandle).toHaveBeenCalledWith({
      action: 'set_map_view',
      params: { longitude: -122.4, latitude: 37.8, zoom: 10 },
    });
  });

  it('applies every sub-action of a validated batch in order', async () => {
    await applyValidatedUIAction(
      'batch',
      {
        actions: [
          { action: 'set_active_dataset', dataset_id: 'ds-a' },
          { action: 'clear_selection' },
          { action: 'set_active_dataset', dataset_id: 'ds-b' },
        ],
      },
      validatedDeps(),
    );

    expect(mockToast).not.toHaveBeenCalled();
    expect(mockHandle.mock.calls.map((c) => c[0].action)).toEqual([
      'set_active_dataset',
      'clear_selection',
      'set_active_dataset',
    ]);
  });

  it('propagates assumeValidated into nested batch sub-actions', async () => {
    await applyValidatedUIAction(
      'batch',
      {
        actions: [
          { action: 'set_active_dataset', dataset_id: 'ds-bad' },
          { action: 'clear_selection' },
          { action: 'set_active_dataset', dataset_id: 'ds-ok' },
        ],
      },
      unvalidatedDeps({
        'ds-ok': spatialObject('ds-ok'),
        'ds-bad': tabularObject('ds-bad'),
      }),
    );

    // Non-spatial dropped, other two applied in order.
    expect(mockToast).toHaveBeenCalledTimes(1);
    expect(mockHandle.mock.calls.map((c) => c[0].action)).toEqual([
      'clear_selection',
      'set_active_dataset',
    ]);
    expect(mockHandle.mock.calls[1][0].params.dataset_id).toBe('ds-ok');
  });
});

describe('enqueueUIAction — per-execution ordering', () => {
  it('applies actions in enqueue order across async lookups', async () => {
    // First lookup is slow, second is fast — order must still hold. Uses the
    // unvalidated path since that is the one that awaits metadata.
    let releaseFirst!: () => void;
    const gate = new Promise<void>((r) => (releaseFirst = r));
    const client = {
      xylem: {
        getWorkspaceObject: jest.fn(async (id: string) => {
          if (id === 'ds-slow') {
            await gate;
            return spatialObject('ds-slow');
          }
          return spatialObject(id);
        }),
      },
    } as any;
    const deps = {
      client,
      queryClient: makeQueryClient(),
      assumeValidated: false,
    };

    const p1 = enqueueUIAction(
      'exec-1',
      'set_active_dataset',
      { dataset_id: 'ds-slow' },
      deps,
    );
    const p2 = enqueueUIAction(
      'exec-1',
      'set_active_dataset',
      { dataset_id: 'ds-fast' },
      deps,
    );

    // Nothing applied while the first lookup is pending
    await Promise.resolve();
    expect(mockHandle).not.toHaveBeenCalled();

    releaseFirst();
    await Promise.all([p1, p2]);

    expect(mockHandle.mock.calls.map((c) => c[0].params.dataset_id)).toEqual([
      'ds-slow',
      'ds-fast',
    ]);
  });

  it('a failing action does not wedge later actions in the chain', async () => {
    const consoleErr = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    mockHandle.mockImplementationOnce(() => {
      throw new Error('handler blew up');
    });
    const deps = validatedDeps();

    await enqueueUIAction(
      'exec-2',
      'set_active_dataset',
      { dataset_id: 'ds-x' },
      deps,
    );
    await enqueueUIAction('exec-2', 'clear_selection', {}, deps);

    expect(mockHandle).toHaveBeenLastCalledWith({
      action: 'clear_selection',
      params: {},
    });
    consoleErr.mockRestore();
  });

  it('clearUIActionQueue removes the execution entry', async () => {
    const deps = validatedDeps();
    await enqueueUIAction('exec-3', 'clear_selection', {}, deps);
    expect(hasUIActionQueue('exec-3')).toBe(true);

    clearUIActionQueue('exec-3');
    expect(hasUIActionQueue('exec-3')).toBe(false);
  });

  it('a throwing action is caught so the queue promise still resolves', async () => {
    // handleUIAction throwing must be swallowed by enqueueUIAction's .catch so
    // the chain never wedges and callers awaiting the promise are not rejected.
    const consoleErr = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    mockHandle.mockImplementationOnce(() => {
      throw new Error('handler blew up');
    });
    const deps = validatedDeps();

    await expect(
      enqueueUIAction('exec-throw', 'clear_selection', {}, deps),
    ).resolves.toBeUndefined();
    expect(consoleErr).toHaveBeenCalled();

    // The queue still accepts and applies the next action.
    await enqueueUIAction('exec-throw', 'set_map_view', { zoom: 3 }, deps);
    expect(mockHandle).toHaveBeenLastCalledWith({
      action: 'set_map_view',
      params: { zoom: 3 },
    });
    consoleErr.mockRestore();
  });
});

describe('applyValidatedUIAction — defensive edge branches', () => {
  it('no-ops on an empty action string', async () => {
    await applyValidatedUIAction('', { dataset_id: 'ds-1' }, validatedDeps());
    expect(mockHandle).not.toHaveBeenCalled();
    expect(mockToast).not.toHaveBeenCalled();
  });

  it('skips malformed entries inside a batch without throwing', async () => {
    await applyValidatedUIAction(
      'batch',
      {
        actions: [
          null,
          'not-an-object',
          { action: '' }, // empty sub-action skipped
          { action: 'set_active_dataset', dataset_id: 'ds-ok' },
        ],
      } as any,
      validatedDeps({ 'ds-ok': spatialObject('ds-ok') }),
    );

    // Only the one well-formed action is applied.
    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(mockHandle).toHaveBeenCalledWith({
      action: 'set_active_dataset',
      params: { dataset_id: 'ds-ok' },
    });
  });

  it('defaults to an empty action list when batch params omit actions', async () => {
    await applyValidatedUIAction('batch', {}, validatedDeps());
    expect(mockHandle).not.toHaveBeenCalled();
    expect(mockToast).not.toHaveBeenCalled();
  });

  it('survives a throwing toast host on the non-spatial drop path', async () => {
    // warnRejected wraps toast() in try/catch so a broken toast host cannot
    // turn a benign drop into an unhandled error mid-queue.
    const consoleErr = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    mockToast.mockImplementationOnce(() => {
      throw new Error('toast host unmounted');
    });

    await expect(
      applyValidatedUIAction(
        'set_active_dataset',
        { dataset_id: 'ds-t' },
        unvalidatedDeps({ 'ds-t': tabularObject('ds-t') }),
      ),
    ).resolves.toBeUndefined();

    expect(consoleErr).toHaveBeenCalled();
    expect(mockHandle).not.toHaveBeenCalled();
    consoleErr.mockRestore();
  });
});
