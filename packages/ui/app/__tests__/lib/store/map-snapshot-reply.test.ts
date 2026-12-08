/**
 * The browser answers every `capture_map_snapshot` request: the image,
 * or the reason there is none, posted back to the waiting execution, in order
 * behind the UI actions emitted before it.
 */

jest.mock('@/lib/map/map-snapshot', () => ({
  SNAPSHOT_DEFAULT_MAX_SIZE: 800,
  captureMapSnapshot: jest.fn(),
}));
jest.mock('@/lib/store/ui-action-handler', () => ({
  handleUIAction: jest.fn(),
}));
jest.mock('@/components/ui/use-toast', () => ({
  toast: jest.fn(),
}));

import { captureMapSnapshot } from '@/lib/map/map-snapshot';
import { handleUIAction } from '@/lib/store/ui-action-handler';
import {
  answerMapSnapshotRequest,
  resetAnsweredSnapshots,
} from '@/lib/store/map-snapshot-reply';
import { clearUIActionQueue, enqueueUIAction } from '@/lib/store/ui-action-apply';

const mockCapture = captureMapSnapshot as jest.Mock;
const mockHandle = handleUIAction as jest.Mock;

function makeClient() {
  return {
    entmoot: { submitMapSnapshot: jest.fn().mockResolvedValue({ delivered: true }) },
  } as any;
}

const SHOT = { imageBase64: '/9j/AAAA', mediaType: 'image/jpeg', width: 800, height: 500 };

beforeEach(() => {
  resetAnsweredSnapshots();
  mockCapture.mockReset();
  mockHandle.mockReset();
});

describe('answerMapSnapshotRequest', () => {
  it('posts the captured image to the waiting execution', async () => {
    mockCapture.mockResolvedValue(SHOT);
    const client = makeClient();

    await answerMapSnapshotRequest('exec-1', { request_id: 'r1', max_size: 640 }, client);

    expect(mockCapture).toHaveBeenCalledWith(640);
    expect(client.entmoot.submitMapSnapshot).toHaveBeenCalledWith('exec-1', 'r1', {
      image_base64: '/9j/AAAA',
      media_type: 'image/jpeg',
      width: 800,
      height: 500,
    });
  });

  it('posts the reason when the map cannot be captured', async () => {
    mockCapture.mockRejectedValue(new Error('No map is open in the workspace.'));
    const client = makeClient();

    await answerMapSnapshotRequest('exec-1', { request_id: 'r1' }, client);

    expect(mockCapture).toHaveBeenCalledWith(800);
    expect(client.entmoot.submitMapSnapshot).toHaveBeenCalledWith('exec-1', 'r1', {
      error: 'No map is open in the workspace.',
      media_type: 'image/jpeg',
    });
  });

  it('answers a replayed request only once', async () => {
    mockCapture.mockResolvedValue(SHOT);
    const client = makeClient();

    await answerMapSnapshotRequest('exec-1', { request_id: 'r1' }, client);
    await answerMapSnapshotRequest('exec-1', { request_id: 'r1' }, client);

    expect(client.entmoot.submitMapSnapshot).toHaveBeenCalledTimes(1);
  });

  it('ignores a request without an id', async () => {
    const client = makeClient();

    await answerMapSnapshotRequest('exec-1', {}, client);

    expect(mockCapture).not.toHaveBeenCalled();
    expect(client.entmoot.submitMapSnapshot).not.toHaveBeenCalled();
  });

  it('swallows a failed post: the agent times out with a clear error', async () => {
    mockCapture.mockResolvedValue(SHOT);
    const client = makeClient();
    client.entmoot.submitMapSnapshot.mockRejectedValue(new Error('409'));

    await expect(
      answerMapSnapshotRequest('exec-1', { request_id: 'r1' }, client),
    ).resolves.toBeUndefined();
  });
});

describe('capture_map_snapshot through the UI action queue', () => {
  afterEach(() => clearUIActionQueue('exec-q'));

  it('captures after earlier actions apply, and is not a workspace mutation', async () => {
    const order: string[] = [];
    mockHandle.mockImplementation(({ action }: { action: string }) => order.push(action));
    mockCapture.mockImplementation(async () => {
      order.push('capture');
      return SHOT;
    });
    const client = makeClient();

    enqueueUIAction('exec-q', 'fit_to_data', {}, { client });
    await enqueueUIAction(
      'exec-q',
      'capture_map_snapshot',
      { request_id: 'rq', max_size: 800 },
      { client },
    );

    expect(order).toEqual(['fit_to_data', 'capture']);
    expect(mockHandle).toHaveBeenCalledTimes(1);
    expect(client.entmoot.submitMapSnapshot).toHaveBeenCalledWith(
      'exec-q',
      'rq',
      expect.objectContaining({ image_base64: '/9j/AAAA' }),
    );
  });
});
