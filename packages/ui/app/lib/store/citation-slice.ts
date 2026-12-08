import { create } from 'zustand';
import type { BoundingBox } from '@fangorn/core';

export interface Citation {
  citation_id: string;
  document_id: string;
  reference_number?: number; // New field for citation numbering
  document_title?: string; // New field for document title
  document_pointer?: string; // New field for document URL
  text: string;
  page?: number;
  section?: string;
  /** Chunk dataset the cited block lives in. */
  dataset_id?: string;
  block_id?: string;
  /** Page-relative region of the cited block, resolved server-side. */
  bbox?: BoundingBox;
  response_id: string;
}

export interface DocumentInfo {
  document_id: string;
  title: string;
  pointer: string; // URL to open when clicked
  mime_type: string;
  page_count?: number;
  word_count?: number;
}

export interface CitationState {
  citations: Record<string, Citation>; // Keyed by citation_id
  documents: Record<string, DocumentInfo>; // Keyed by document_id
  citationsByResponse: Record<string, string[]>; // Maps response_id -> citation_ids[]

  addCitation: (citation: Citation) => void;
  addDocument: (document: DocumentInfo) => void;
  clearCitationsForResponse: (responseId: string) => void;
  getCitationsForResponse: (responseId: string) => Citation[];
  getDocumentById: (documentId: string) => DocumentInfo | undefined;
  reset: () => void;
}

export const useCitationStore = create<CitationState>((set, get) => ({
  citations: {},
  documents: {},
  citationsByResponse: {},

  addCitation: (citation) => {
    set((state) => {
      const updatedCitations = { ...state.citations };
      updatedCitations[citation.citation_id] = citation;

      // Add to response mapping (dedupe by citation_id — replay of persisted
      // parts re-adds citations on every chat navigation)
      const updatedCitationsByResponse = { ...state.citationsByResponse };
      if (!updatedCitationsByResponse[citation.response_id]) {
        updatedCitationsByResponse[citation.response_id] = [];
      }
      if (
        !updatedCitationsByResponse[citation.response_id].includes(
          citation.citation_id,
        )
      ) {
        updatedCitationsByResponse[citation.response_id] = [
          ...updatedCitationsByResponse[citation.response_id],
          citation.citation_id,
        ];
      }

      return {
        citations: updatedCitations,
        citationsByResponse: updatedCitationsByResponse,
      };
    });
  },

  addDocument: (document) => {
    set((state) => ({
      documents: {
        ...state.documents,
        [document.document_id]: document,
      },
    }));
  },

  clearCitationsForResponse: (responseId) => {
    set((state) => {
      const citationIds = state.citationsByResponse[responseId] || [];

      const updatedCitations = { ...state.citations };
      citationIds.forEach((id) => {
        delete updatedCitations[id];
      });

      const { [responseId]: _, ...remainingCitationsByResponse } =
        state.citationsByResponse;

      return {
        citations: updatedCitations,
        citationsByResponse: remainingCitationsByResponse,
      };
    });
  },

  getCitationsForResponse: (responseId) => {
    const state = get();
    const citationIds = state.citationsByResponse[responseId] || [];
    return citationIds.map((id) => state.citations[id]).filter(Boolean);
  },

  getDocumentById: (documentId) => {
    return get().documents[documentId];
  },

  reset: () => set({ citations: {}, documents: {}, citationsByResponse: {} }),
}));
