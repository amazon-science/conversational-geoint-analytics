/**
 * Contract for lib/store/citation-slice.ts (useCitationStore):
 *
 * State:
 * - citations: Record<citation_id, Citation>
 * - documents: Record<document_id, DocumentInfo>
 * - citationsByResponse: Record<response_id, citation_id[]>
 *
 * Actions:
 * - addCitation(c): stores the citation keyed by citation_id and appends the
 *   id to citationsByResponse[c.response_id]. Re-adding the same citation_id
 *   for the same response must NOT duplicate the id in the response mapping
 *   (persisted-part replay dedupe), but the citation record itself is
 *   replaced (last write wins).
 * - addDocument(d): stores document keyed by document_id; last write wins.
 * - clearCitationsForResponse(rid): deletes every citation whose id is in
 *   citationsByResponse[rid], removes the rid key, and leaves citations of
 *   other responses untouched. No-op safe when rid is unknown.
 * - getCitationsForResponse(rid): returns citation objects for rid in
 *   insertion order; unknown ids are filtered out; returns [] for unknown rid.
 * - getDocumentById(id): returns the document or undefined.
 * - reset(): empties all three maps.
 */
import {
  useCitationStore,
  type Citation,
  type DocumentInfo,
} from '@/lib/store/citation-slice';

const makeCitation = (overrides: Partial<Citation> = {}): Citation => ({
  citation_id: 'c1',
  document_id: 'd1',
  text: 'quoted text',
  response_id: 'r1',
  ...overrides,
});

const makeDocument = (overrides: Partial<DocumentInfo> = {}): DocumentInfo => ({
  document_id: 'd1',
  title: 'Doc One',
  pointer: 'https://example.com/doc1',
  mime_type: 'application/pdf',
  ...overrides,
});

beforeEach(() => {
  useCitationStore.getState().reset();
});

describe('useCitationStore', () => {
  it('starts empty', () => {
    const state = useCitationStore.getState();
    expect(state.citations).toEqual({});
    expect(state.documents).toEqual({});
    expect(state.citationsByResponse).toEqual({});
  });

  describe('addCitation', () => {
    it('stores the citation and maps it to its response', () => {
      const citation = makeCitation({
        reference_number: 3,
        document_title: 'Doc One',
        page: 7,
        section: 'Intro',
      });
      useCitationStore.getState().addCitation(citation);

      const state = useCitationStore.getState();
      expect(state.citations['c1']).toEqual(citation);
      expect(state.citationsByResponse['r1']).toEqual(['c1']);
    });

    it('appends citations for the same response in insertion order', () => {
      const store = useCitationStore.getState();
      store.addCitation(makeCitation({ citation_id: 'c1' }));
      store.addCitation(makeCitation({ citation_id: 'c2' }));
      store.addCitation(makeCitation({ citation_id: 'c3' }));

      expect(useCitationStore.getState().citationsByResponse['r1']).toEqual([
        'c1',
        'c2',
        'c3',
      ]);
    });

    it('keeps separate mappings per response', () => {
      const store = useCitationStore.getState();
      store.addCitation(makeCitation({ citation_id: 'c1', response_id: 'r1' }));
      store.addCitation(makeCitation({ citation_id: 'c2', response_id: 'r2' }));

      const state = useCitationStore.getState();
      expect(state.citationsByResponse['r1']).toEqual(['c1']);
      expect(state.citationsByResponse['r2']).toEqual(['c2']);
    });

    it('dedupes replayed citation ids in the response mapping', () => {
      const store = useCitationStore.getState();
      store.addCitation(makeCitation({ citation_id: 'c1', text: 'first' }));
      store.addCitation(makeCitation({ citation_id: 'c2' }));
      // Replay of persisted parts re-adds the same citation
      store.addCitation(makeCitation({ citation_id: 'c1', text: 'replayed' }));

      const state = useCitationStore.getState();
      expect(state.citationsByResponse['r1']).toEqual(['c1', 'c2']);
      // The citation record itself is updated (last write wins)
      expect(state.citations['c1'].text).toBe('replayed');
    });
  });

  describe('addDocument', () => {
    it('stores documents keyed by document_id', () => {
      const doc = makeDocument({ page_count: 12, word_count: 3400 });
      useCitationStore.getState().addDocument(doc);
      useCitationStore
        .getState()
        .addDocument(makeDocument({ document_id: 'd2', title: 'Doc Two' }));

      const state = useCitationStore.getState();
      expect(state.documents['d1']).toEqual(doc);
      expect(state.documents['d2'].title).toBe('Doc Two');
    });

    it('overwrites an existing document with the same id', () => {
      const store = useCitationStore.getState();
      store.addDocument(makeDocument({ title: 'Old Title' }));
      store.addDocument(makeDocument({ title: 'New Title' }));

      expect(useCitationStore.getState().documents['d1'].title).toBe(
        'New Title',
      );
    });
  });

  describe('getDocumentById', () => {
    it('returns the stored document', () => {
      const doc = makeDocument();
      useCitationStore.getState().addDocument(doc);
      expect(useCitationStore.getState().getDocumentById('d1')).toEqual(doc);
    });

    it('returns undefined for an unknown id', () => {
      expect(
        useCitationStore.getState().getDocumentById('missing'),
      ).toBeUndefined();
    });
  });

  describe('getCitationsForResponse', () => {
    it('returns citation objects in insertion order', () => {
      const store = useCitationStore.getState();
      const c1 = makeCitation({ citation_id: 'c1', text: 'alpha' });
      const c2 = makeCitation({ citation_id: 'c2', text: 'beta' });
      store.addCitation(c1);
      store.addCitation(c2);

      expect(
        useCitationStore.getState().getCitationsForResponse('r1'),
      ).toEqual([c1, c2]);
    });

    it('returns an empty array for an unknown response', () => {
      expect(
        useCitationStore.getState().getCitationsForResponse('nope'),
      ).toEqual([]);
    });

    it('filters out citation ids whose citation record is missing', () => {
      const c1 = makeCitation({ citation_id: 'c1' });
      useCitationStore.getState().addCitation(c1);
      // Simulate a dangling id in the response mapping
      useCitationStore.setState((s) => ({
        citationsByResponse: {
          ...s.citationsByResponse,
          r1: [...s.citationsByResponse['r1'], 'ghost'],
        },
      }));

      // toStrictEqual so a leaked `undefined` entry (missing .filter) fails
      expect(
        useCitationStore.getState().getCitationsForResponse('r1'),
      ).toStrictEqual([c1]);
    });
  });

  describe('clearCitationsForResponse', () => {
    it('removes citations and the response mapping for that response only', () => {
      const store = useCitationStore.getState();
      store.addCitation(makeCitation({ citation_id: 'c1', response_id: 'r1' }));
      store.addCitation(makeCitation({ citation_id: 'c2', response_id: 'r1' }));
      const kept = makeCitation({ citation_id: 'c3', response_id: 'r2' });
      store.addCitation(kept);

      useCitationStore.getState().clearCitationsForResponse('r1');

      const state = useCitationStore.getState();
      expect(state.citations['c1']).toBeUndefined();
      expect(state.citations['c2']).toBeUndefined();
      expect(state.citations['c3']).toEqual(kept);
      expect(state.citationsByResponse['r1']).toBeUndefined();
      expect(state.citationsByResponse['r2']).toEqual(['c3']);
      expect(state.getCitationsForResponse('r1')).toEqual([]);
    });

    it('is a no-op for an unknown response id', () => {
      const store = useCitationStore.getState();
      const c1 = makeCitation();
      store.addCitation(c1);

      useCitationStore.getState().clearCitationsForResponse('unknown');

      const state = useCitationStore.getState();
      expect(state.citations['c1']).toEqual(c1);
      expect(state.citationsByResponse['r1']).toEqual(['c1']);
    });
  });

  describe('reset', () => {
    it('clears all citations, documents, and response mappings', () => {
      const store = useCitationStore.getState();
      store.addCitation(makeCitation());
      store.addDocument(makeDocument());

      useCitationStore.getState().reset();

      const state = useCitationStore.getState();
      expect(state.citations).toEqual({});
      expect(state.documents).toEqual({});
      expect(state.citationsByResponse).toEqual({});
    });
  });
});
