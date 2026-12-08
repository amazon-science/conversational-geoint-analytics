/**
 * Contract for lib/store/annotations-slice.ts (useAnnotationsStore):
 *
 * State:
 * - annotations: Annotation[] (ordered list)
 * - activeDrawMode: DrawMode, defaults to "select"
 * - drawingInProgress: number[][] | null — coords of an in-flight drawing
 * - selectedAnnotationId: string | null
 *
 * Actions:
 * - setDrawMode(mode): sets the active draw mode AND cancels any drawing in
 *   progress (drawingInProgress -> null).
 * - addAnnotation(a): appends to the annotations list.
 * - removeAnnotation(id): removes matching annotation; clears
 *   selectedAnnotationId only if it pointed at the removed annotation.
 * - clearAnnotations(): empties the list and clears the selection.
 * - setSelectedAnnotation(id | null): sets selection.
 * - setDrawingInProgress(coords | null): sets in-flight drawing coords.
 * - updateAnnotation(id, partial): shallow-merges updates into the matching
 *   annotation only; other annotations untouched; unknown id is a no-op.
 * - replaceAnnotations(list): swaps the whole list and clears selection.
 */
import {
  useAnnotationsStore,
  type Annotation,
} from '@/lib/store/annotations-slice';

const makeAnnotation = (overrides: Partial<Annotation> = {}): Annotation => ({
  id: 'a1',
  type: 'polygon',
  coordinates: [
    [-122.4, 37.8],
    [-122.5, 37.9],
    [-122.3, 37.7],
  ],
  color: '#ff0000',
  opacity: 0.5,
  createdAt: '2026-01-01T00:00:00Z',
  source: 'user',
  ...overrides,
});

beforeEach(() => {
  useAnnotationsStore.setState({
    annotations: [],
    activeDrawMode: 'select',
    drawingInProgress: null,
    selectedAnnotationId: null,
  });
});

describe('useAnnotationsStore', () => {
  it('has expected defaults', () => {
    const state = useAnnotationsStore.getState();
    expect(state.annotations).toEqual([]);
    expect(state.activeDrawMode).toBe('select');
    expect(state.drawingInProgress).toBeNull();
    expect(state.selectedAnnotationId).toBeNull();
  });

  describe('setDrawMode', () => {
    it('sets the active draw mode', () => {
      useAnnotationsStore.getState().setDrawMode('rectangle');
      expect(useAnnotationsStore.getState().activeDrawMode).toBe('rectangle');
    });

    it('cancels any drawing in progress when switching modes', () => {
      useAnnotationsStore.getState().setDrawingInProgress([[0, 0], [1, 1]]);
      useAnnotationsStore.getState().setDrawMode('lasso');

      const state = useAnnotationsStore.getState();
      expect(state.activeDrawMode).toBe('lasso');
      expect(state.drawingInProgress).toBeNull();
    });
  });

  describe('addAnnotation', () => {
    it('appends annotations in order', () => {
      const a1 = makeAnnotation({ id: 'a1' });
      const a2 = makeAnnotation({ id: 'a2', type: 'marker', source: 'chat' });
      useAnnotationsStore.getState().addAnnotation(a1);
      useAnnotationsStore.getState().addAnnotation(a2);

      expect(useAnnotationsStore.getState().annotations).toEqual([a1, a2]);
    });
  });

  describe('removeAnnotation', () => {
    it('removes only the matching annotation', () => {
      const a1 = makeAnnotation({ id: 'a1' });
      const a2 = makeAnnotation({ id: 'a2' });
      useAnnotationsStore.setState({ annotations: [a1, a2] });

      useAnnotationsStore.getState().removeAnnotation('a1');

      expect(useAnnotationsStore.getState().annotations).toEqual([a2]);
    });

    it('clears the selection when the selected annotation is removed', () => {
      useAnnotationsStore.setState({
        annotations: [makeAnnotation({ id: 'a1' })],
        selectedAnnotationId: 'a1',
      });

      useAnnotationsStore.getState().removeAnnotation('a1');

      expect(useAnnotationsStore.getState().selectedAnnotationId).toBeNull();
    });

    it('preserves the selection when a different annotation is removed', () => {
      useAnnotationsStore.setState({
        annotations: [makeAnnotation({ id: 'a1' }), makeAnnotation({ id: 'a2' })],
        selectedAnnotationId: 'a2',
      });

      useAnnotationsStore.getState().removeAnnotation('a1');

      expect(useAnnotationsStore.getState().selectedAnnotationId).toBe('a2');
    });

    it('is a no-op for an unknown id', () => {
      const a1 = makeAnnotation({ id: 'a1' });
      useAnnotationsStore.setState({
        annotations: [a1],
        selectedAnnotationId: 'a1',
      });

      useAnnotationsStore.getState().removeAnnotation('missing');

      const state = useAnnotationsStore.getState();
      expect(state.annotations).toEqual([a1]);
      expect(state.selectedAnnotationId).toBe('a1');
    });
  });

  describe('clearAnnotations', () => {
    it('empties the list and clears the selection', () => {
      useAnnotationsStore.setState({
        annotations: [makeAnnotation({ id: 'a1' }), makeAnnotation({ id: 'a2' })],
        selectedAnnotationId: 'a2',
      });

      useAnnotationsStore.getState().clearAnnotations();

      const state = useAnnotationsStore.getState();
      expect(state.annotations).toEqual([]);
      expect(state.selectedAnnotationId).toBeNull();
    });
  });

  describe('setSelectedAnnotation', () => {
    it('sets and clears the selected id', () => {
      useAnnotationsStore.getState().setSelectedAnnotation('a7');
      expect(useAnnotationsStore.getState().selectedAnnotationId).toBe('a7');

      useAnnotationsStore.getState().setSelectedAnnotation(null);
      expect(useAnnotationsStore.getState().selectedAnnotationId).toBeNull();
    });
  });

  describe('setDrawingInProgress', () => {
    it('sets and clears in-flight drawing coordinates', () => {
      const coords = [
        [-122.4, 37.8],
        [-122.41, 37.81],
      ];
      useAnnotationsStore.getState().setDrawingInProgress(coords);
      expect(useAnnotationsStore.getState().drawingInProgress).toEqual(coords);

      useAnnotationsStore.getState().setDrawingInProgress(null);
      expect(useAnnotationsStore.getState().drawingInProgress).toBeNull();
    });
  });

  describe('updateAnnotation', () => {
    it('shallow-merges updates into the matching annotation only', () => {
      const a1 = makeAnnotation({ id: 'a1', color: '#ff0000', opacity: 0.5 });
      const a2 = makeAnnotation({ id: 'a2', color: '#00ff00' });
      useAnnotationsStore.setState({ annotations: [a1, a2] });

      useAnnotationsStore
        .getState()
        .updateAnnotation('a1', { color: '#0000ff', label: 'Zone A' });

      const [u1, u2] = useAnnotationsStore.getState().annotations;
      expect(u1).toEqual({ ...a1, color: '#0000ff', label: 'Zone A' });
      // Untouched fields survive the merge
      expect(u1.opacity).toBe(0.5);
      expect(u1.coordinates).toEqual(a1.coordinates);
      // Other annotations untouched
      expect(u2).toEqual(a2);
    });

    it('is a no-op for an unknown id', () => {
      const a1 = makeAnnotation({ id: 'a1' });
      useAnnotationsStore.setState({ annotations: [a1] });

      useAnnotationsStore.getState().updateAnnotation('nope', { label: 'x' });

      expect(useAnnotationsStore.getState().annotations).toEqual([a1]);
    });
  });

  describe('replaceAnnotations', () => {
    it('swaps the whole list and clears the selection', () => {
      useAnnotationsStore.setState({
        annotations: [makeAnnotation({ id: 'old' })],
        selectedAnnotationId: 'old',
      });
      const next = [
        makeAnnotation({ id: 'n1', source: 'chat' }),
        makeAnnotation({ id: 'n2', type: 'circle' }),
      ];

      useAnnotationsStore.getState().replaceAnnotations(next);

      const state = useAnnotationsStore.getState();
      expect(state.annotations).toEqual(next);
      expect(state.selectedAnnotationId).toBeNull();
    });
  });
});
