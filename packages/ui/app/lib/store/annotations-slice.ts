import { create } from "zustand";

export type DrawMode =
  | "select"     // Default pointer mode
  | "lasso"      // Freehand selection polygon
  | "polygon"
  | "rectangle"  // Axis-aligned rectangle
  | "circle"     // Circle from center + radius
  | "line"
  | "marker"
  | "freehand";

export interface Annotation {
  id: string;
  type: "polygon" | "rectangle" | "circle" | "line" | "marker" | "freehand";
  coordinates: number[][] | number[];  // GeoJSON-style coordinates
  label?: string;
  color: string;
  opacity: number;
  metadata?: Record<string, unknown>;
  createdAt: string;
  source: "user" | "chat";  // Who created it
}

interface AnnotationsState {
  annotations: Annotation[];
  activeDrawMode: DrawMode;
  drawingInProgress: number[][] | null;
  selectedAnnotationId: string | null;

  // Actions
  setDrawMode: (mode: DrawMode) => void;
  addAnnotation: (annotation: Annotation) => void;
  removeAnnotation: (id: string) => void;
  clearAnnotations: () => void;
  setSelectedAnnotation: (id: string | null) => void;
  setDrawingInProgress: (coords: number[][] | null) => void;
  updateAnnotation: (id: string, updates: Partial<Annotation>) => void;
  replaceAnnotations: (annotations: Annotation[]) => void;
}

export const useAnnotationsStore = create<AnnotationsState>((set) => ({
  annotations: [],
  activeDrawMode: "select",
  drawingInProgress: null,
  selectedAnnotationId: null,

  setDrawMode: (mode) => set({ activeDrawMode: mode, drawingInProgress: null }),
  addAnnotation: (annotation) =>
    set((s) => ({ annotations: [...s.annotations, annotation] })),
  removeAnnotation: (id) =>
    set((s) => ({
      annotations: s.annotations.filter((a) => a.id !== id),
      selectedAnnotationId: s.selectedAnnotationId === id ? null : s.selectedAnnotationId,
    })),
  clearAnnotations: () => set({ annotations: [], selectedAnnotationId: null }),
  setSelectedAnnotation: (id) => set({ selectedAnnotationId: id }),
  setDrawingInProgress: (coords) => set({ drawingInProgress: coords }),
  updateAnnotation: (id, updates) =>
    set((s) => ({
      annotations: s.annotations.map((a) =>
        a.id === id ? { ...a, ...updates } : a,
      ),
    })),
  replaceAnnotations: (annotations) => set({ annotations, selectedAnnotationId: null }),
}));
