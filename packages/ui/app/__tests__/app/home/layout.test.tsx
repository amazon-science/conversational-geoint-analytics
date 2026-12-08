/**
 * Contract for app/home/layout.tsx (HomeLayout):
 *
 * - Always renders the AppHeader followed by its children inside a
 *   scrollable content region.
 * - Renders a FloatingViewport ONLY when the viewport store has a
 *   non-null `floatingViewport`, forwarding that entry's `type` and
 *   `state` props to the FloatingViewport component.
 * - When `floatingViewport` is null, no FloatingViewport is rendered.
 * - Reacts to store changes: popping out / closing a floating viewport
 *   mounts / unmounts the FloatingViewport.
 *
 * The heavy child components (AppHeader, FloatingViewport) are stubbed —
 * they are separately-tested components from a different layer; this test
 * asserts the layout's composition and store wiring using the REAL
 * zustand viewport store.
 */
import React from "react";
import { render, screen, act } from "@testing-library/react";
import HomeLayout from "@/app/home/layout";
import { useViewportStore } from "@/lib/store/viewport-slice";

jest.mock("@/components/header/app-header", () => ({
  AppHeader: () => <header data-testid="app-header">header</header>,
}));

jest.mock("@/components/viewport/floating-viewport", () => ({
  FloatingViewport: ({
    type,
    state,
  }: {
    type: string;
    state?: Record<string, unknown>;
  }) => (
    <div data-testid="floating-viewport" data-type={type}>
      {JSON.stringify(state ?? null)}
    </div>
  ),
}));

beforeEach(() => {
  act(() => {
    useViewportStore.setState({ floatingViewport: null });
  });
});

describe("HomeLayout", () => {
  it("renders the app header and its children", () => {
    render(
      <HomeLayout>
        <p>page body</p>
      </HomeLayout>,
    );

    expect(screen.getByTestId("app-header")).toBeInTheDocument();
    expect(screen.getByText("page body")).toBeInTheDocument();
  });

  it("does not render a floating viewport when none is open", () => {
    render(
      <HomeLayout>
        <div>child</div>
      </HomeLayout>,
    );

    expect(
      screen.queryByTestId("floating-viewport"),
    ).not.toBeInTheDocument();
  });

  it("renders the floating viewport with the store's type and state", () => {
    act(() => {
      useViewportStore
        .getState()
        .popOutViewport("members", { workspaceId: "ws-42" });
    });

    render(
      <HomeLayout>
        <div>child</div>
      </HomeLayout>,
    );

    const fv = screen.getByTestId("floating-viewport");
    expect(fv).toHaveAttribute("data-type", "members");
    expect(fv).toHaveTextContent('{"workspaceId":"ws-42"}');
  });

  it("mounts and unmounts the floating viewport as the store changes", () => {
    render(
      <HomeLayout>
        <div>child</div>
      </HomeLayout>,
    );
    expect(
      screen.queryByTestId("floating-viewport"),
    ).not.toBeInTheDocument();

    act(() => {
      useViewportStore.getState().popOutViewport("map");
    });
    expect(screen.getByTestId("floating-viewport")).toHaveAttribute(
      "data-type",
      "map",
    );
    // children still rendered alongside the floating viewport
    expect(screen.getByText("child")).toBeInTheDocument();

    act(() => {
      useViewportStore.getState().closeFloatingViewport();
    });
    expect(
      screen.queryByTestId("floating-viewport"),
    ).not.toBeInTheDocument();
  });
});
