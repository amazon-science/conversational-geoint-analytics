/**
 * The browser half of the agent's `ui.snapshot()`: pick the target
 * map, wait for it to settle, and composite basemap + deck.gl canvases into a
 * small JPEG.
 */

jest.mock('@/lib/store/viewport-slice', () => ({
  resolveTargetMapId: jest.fn(),
}));

import { resolveTargetMapId } from '@/lib/store/viewport-slice';
import {
  captureMapSnapshot,
  composeSnapshot,
  registerMapCapturer,
  snapshotSize,
  waitUntilSettled,
} from '@/lib/map/map-snapshot';

const mockTarget = resolveTargetMapId as jest.Mock;

function canvas(width: number, height: number, cssWidth = width, cssHeight = height) {
  const el = document.createElement('canvas');
  el.width = width;
  el.height = height;
  Object.defineProperty(el, 'clientWidth', { value: cssWidth });
  Object.defineProperty(el, 'clientHeight', { value: cssHeight });
  return el;
}

let drawn: Array<{ source: HTMLCanvasElement; w: number; h: number }>;
let output: { width: number; height: number } | null;

beforeEach(() => {
  drawn = [];
  output = null;
  jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockImplementation(function (this: HTMLCanvasElement) {
      output = { width: this.width, height: this.height };
      return {
        fillStyle: '',
        fillRect: jest.fn(),
        drawImage: (source: HTMLCanvasElement, _x: number, _y: number, w: number, h: number) =>
          drawn.push({ source, w, h }),
      } as unknown as CanvasRenderingContext2D;
    } as unknown as typeof HTMLCanvasElement.prototype.getContext);
  jest
    .spyOn(HTMLCanvasElement.prototype, 'toDataURL')
    .mockReturnValue('data:image/jpeg;base64,/9j/AAAA');
  mockTarget.mockReset();
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe('snapshotSize', () => {
  it('scales the longest edge down to maxSize', () => {
    expect(snapshotSize(1600, 1000, 800)).toEqual({ width: 800, height: 500 });
    expect(snapshotSize(600, 1200, 800)).toEqual({ width: 400, height: 800 });
  });

  it('never scales up', () => {
    expect(snapshotSize(640, 400, 800)).toEqual({ width: 640, height: 400 });
  });
});

describe('composeSnapshot', () => {
  it('draws the basemap, then the data layer, at the downscaled CSS size', () => {
    // Device pixels differ from CSS pixels (dpr 2); CSS size sets the output.
    const basemap = canvas(2400, 1600, 1200, 800);
    const data = canvas(2400, 1600, 1200, 800);

    const shot = composeSnapshot([basemap, data], 800);

    expect(output).toEqual({ width: 800, height: 533 });
    expect(drawn.map((d) => d.source)).toEqual([basemap, data]);
    expect(drawn.every((d) => d.w === 800 && d.h === 533)).toBe(true);
    expect(shot).toEqual({
      imageBase64: '/9j/AAAA',
      mediaType: 'image/jpeg',
      width: 800,
      height: 533,
    });
    expect(HTMLCanvasElement.prototype.toDataURL).toHaveBeenCalledWith(
      'image/jpeg',
      expect.any(Number),
    );
  });

  it('skips a canvas that has not drawn yet', () => {
    const basemap = canvas(800, 600);
    const unsized = canvas(0, 0);

    composeSnapshot([basemap, unsized], 800);

    expect(drawn.map((d) => d.source)).toEqual([basemap]);
  });

  it('fails clearly when nothing has drawn', () => {
    expect(() => composeSnapshot([canvas(0, 0)], 800)).toThrow('has not drawn yet');
  });
});

describe('waitUntilSettled', () => {
  it('resolves once the map settles', async () => {
    let calls = 0;
    await waitUntilSettled(() => ++calls >= 3, 5000);
    expect(calls).toBe(3);
  });

  it('gives up at the timeout instead of hanging the agent', async () => {
    const start = Date.now();
    await waitUntilSettled(() => false, 250);
    expect(Date.now() - start).toBeLessThan(2000);
  });
});

describe('captureMapSnapshot', () => {
  it('explains when no map is open', async () => {
    mockTarget.mockReturnValue(null);
    await expect(captureMapSnapshot(800)).rejects.toThrow('No map is open');
  });

  it('captures the map the agent targets', async () => {
    const other = canvas(400, 300);
    const target = canvas(1000, 500);
    const unregisterOther = registerMapCapturer('map-other', {
      canvases: () => [other],
      isSettled: () => true,
    });
    const unregisterTarget = registerMapCapturer('map-target', {
      canvases: () => [target],
      isSettled: () => true,
    });
    mockTarget.mockReturnValue('map-target');

    const shot = await captureMapSnapshot(500);

    expect(drawn.map((d) => d.source)).toEqual([target]);
    expect(shot.width).toBe(500);
    expect(shot.height).toBe(250);
    unregisterOther();
    unregisterTarget();
  });

  it('forgets a map once it unmounts', async () => {
    const unregister = registerMapCapturer('map-1', {
      canvases: () => [canvas(100, 100)],
      isSettled: () => true,
    });
    unregister();
    mockTarget.mockReturnValue('map-1');

    await expect(captureMapSnapshot(800)).rejects.toThrow('No map is open');
  });
});
