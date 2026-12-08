import { render, screen, fireEvent } from "@testing-library/react";
import {
  EntityList,
  EntityListBadge,
  EntityListAction,
} from "@/components/ui/entity-list";
import { Check, Trash2 } from "lucide-react";

interface TestItem {
  id: string;
  name: string;
  description: string;
  status: "active" | "disabled";
}

const items: TestItem[] = [
  { id: "1", name: "First Item", description: "Description one", status: "active" },
  { id: "2", name: "Second Item", description: "Description two", status: "disabled" },
  { id: "3", name: "Third Item", description: "Another description", status: "active" },
];

const baseProps = {
  items,
  getKey: (i: TestItem) => i.id,
  getTitle: (i: TestItem) => i.name,
  onSelect: jest.fn(),
};

describe("EntityList", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("renders all items", () => {
    render(<EntityList {...baseProps} />);

    expect(screen.getByText("First Item")).toBeInTheDocument();
    expect(screen.getByText("Second Item")).toBeInTheDocument();
    expect(screen.getByText("Third Item")).toBeInTheDocument();
  });

  it("shows loading state", () => {
    render(<EntityList {...baseProps} items={[]} isLoading={true} loadingMessage="Fetching..." />);

    expect(screen.getByText("Fetching...")).toBeInTheDocument();
    expect(screen.queryByText("First Item")).not.toBeInTheDocument();
  });

  it("shows error state", () => {
    render(<EntityList {...baseProps} items={[]} error={new Error("Failed")} />);

    expect(screen.getByText("Failed to load")).toBeInTheDocument();
  });

  it("shows empty state when no items", () => {
    render(<EntityList {...baseProps} items={[]} emptyMessage="Nothing here" />);

    expect(screen.getByText("Nothing here")).toBeInTheDocument();
  });

  it("filters items by search", () => {
    render(<EntityList {...baseProps} />);

    const input = screen.getByPlaceholderText("Search...");
    fireEvent.change(input, { target: { value: "Second" } });

    expect(screen.queryByText("First Item")).not.toBeInTheDocument();
    expect(screen.getByText("Second Item")).toBeInTheDocument();
    expect(screen.queryByText("Third Item")).not.toBeInTheDocument();
  });

  it("uses getSearchableText for filtering", () => {
    render(
      <EntityList
        {...baseProps}
        getSearchableText={(i) => `${i.name} ${i.description}`}
      />,
    );

    const input = screen.getByPlaceholderText("Search...");
    fireEvent.change(input, { target: { value: "Another" } });

    expect(screen.queryByText("First Item")).not.toBeInTheDocument();
    expect(screen.getByText("Third Item")).toBeInTheDocument();
  });

  it("shows empty search message when no results match", () => {
    render(<EntityList {...baseProps} emptySearchMessage="No matches" />);

    const input = screen.getByPlaceholderText("Search...");
    fireEvent.change(input, { target: { value: "zzzzz" } });

    expect(screen.getByText("No matches")).toBeInTheDocument();
  });

  it("clears search on Escape", () => {
    render(<EntityList {...baseProps} />);

    const input = screen.getByPlaceholderText("Search...");
    fireEvent.change(input, { target: { value: "Second" } });
    expect(screen.queryByText("First Item")).not.toBeInTheDocument();

    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.getByText("First Item")).toBeInTheDocument();
    expect(screen.getByText("Second Item")).toBeInTheDocument();
  });

  it("calls onSelect when item clicked", () => {
    const onSelect = jest.fn();
    render(<EntityList {...baseProps} onSelect={onSelect} />);

    fireEvent.click(screen.getByText("Second Item"));

    expect(onSelect).toHaveBeenCalledWith(items[1]);
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it("renders toolbar actions", () => {
    const onClick = jest.fn();
    render(
      <EntityList
        {...baseProps}
        toolbarActions={[{ label: "Create", onClick, variant: "accent" }]}
      />,
    );

    const btn = screen.getByText("Create");
    expect(btn).toBeInTheDocument();

    fireEvent.click(btn);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("renders status slot", () => {
    render(
      <EntityList
        {...baseProps}
        renderStatus={(item) => (
          <span data-testid={`status-${item.id}`}>
            {item.status === "active" ? "ON" : "OFF"}
          </span>
        )}
      />,
    );

    expect(screen.getByTestId("status-1")).toHaveTextContent("ON");
    expect(screen.getByTestId("status-2")).toHaveTextContent("OFF");
  });

  it("renders badge slot", () => {
    render(
      <EntityList
        {...baseProps}
        renderBadges={(item) =>
          item.status === "disabled" ? <EntityListBadge label="Disabled" variant="muted" /> : null
        }
      />,
    );

    expect(screen.getByText("Disabled")).toBeInTheDocument();
    expect(screen.getAllByText("Disabled")).toHaveLength(1);
  });

  it("renders meta slot", () => {
    render(
      <EntityList
        {...baseProps}
        renderMeta={(item) => <span>{item.description}</span>}
      />,
    );

    expect(screen.getByText("Description one")).toBeInTheDocument();
    expect(screen.getByText("Description two")).toBeInTheDocument();
  });

  it("renders actions slot with stopPropagation", () => {
    const onSelect = jest.fn();
    const onAction = jest.fn();
    render(
      <EntityList
        {...baseProps}
        onSelect={onSelect}
        renderActions={() => (
          <EntityListAction icon={Check} label="Do it" onClick={onAction} />
        )}
      />,
    );

    const actionBtns = screen.getAllByText("Do it");
    fireEvent.click(actionBtns[0]);

    expect(onAction).toHaveBeenCalledTimes(1);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("does not truncate title when truncateTitle is false", () => {
    render(<EntityList {...baseProps} truncateTitle={false} />);

    const titles = screen.getAllByText(/Item/);
    titles.forEach((el) => {
      expect(el.className).not.toContain("truncate");
    });
  });

  it("wraps title by default (no truncation)", () => {
    render(<EntityList {...baseProps} />);

    const title = screen.getByText("First Item");
    expect(title.className).toContain("break-words");
    expect(title.className).not.toContain("truncate");
  });

  // --- windowing + caller-owned search -----------------------------------

  it("mounts only a slice of the rows once the list is long", () => {
    // The point of windowing: DOM cost stops tracking item count. Without it,
    // a workspace of thousands of datasets mounted thousands of row subtrees.
    const many: TestItem[] = Array.from({ length: 500 }, (_, i) => ({
      id: `id-${i}`,
      name: `Item ${i}`,
      description: `Desc ${i}`,
      status: "active" as const,
    }));

    const { container } = render(<EntityList {...baseProps} items={many} />);

    const rows = container.querySelectorAll('[role="listitem"]');
    expect(rows.length).toBeGreaterThan(0);
    expect(rows.length).toBeLessThan(many.length / 4);
    // Windowed rows carry their position, since the DOM no longer holds the
    // full set for a screen reader to count.
    expect(rows[0]).toHaveAttribute("aria-setsize", String(many.length));
  });

  it("keeps every row mounted for a short list", () => {
    const { container } = render(<EntityList {...baseProps} />);
    // Small lists stay on the plain path — same DOM as before.
    expect(container.querySelectorAll('[role="listitem"]')).toHaveLength(0);
    expect(screen.getByText("First Item")).toBeInTheDocument();
  });

  it("hands search to the caller and stops filtering locally", () => {
    // With server-side search the caller owns `items` for the term, so the
    // component must not also filter — doing both would hide server hits.
    const onSearchChange = jest.fn();
    render(
      <EntityList
        {...baseProps}
        searchValue="nomatch-anywhere"
        onSearchChange={onSearchChange}
      />,
    );

    // All rows still shown despite a term that matches nothing locally.
    expect(screen.getByText("First Item")).toBeInTheDocument();
    expect(screen.getByText("Second Item")).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("Search..."), {
      target: { value: "ports" },
    });
    expect(onSearchChange).toHaveBeenCalledWith("ports");
  });

  it("treats a missing searchValue as an empty term", () => {
    render(<EntityList {...baseProps} onSearchChange={jest.fn()} />);
    expect(screen.getByPlaceholderText("Search...")).toHaveValue("");
    expect(screen.getByText("First Item")).toBeInTheDocument();
  });

  it("clears a caller-owned search through onSearchChange on Escape", () => {
    const onSearchChange = jest.fn();
    render(
      <EntityList {...baseProps} searchValue="abc" onSearchChange={onSearchChange} />,
    );

    fireEvent.keyDown(screen.getByPlaceholderText("Search..."), { key: "Escape" });
    expect(onSearchChange).toHaveBeenCalledWith("");
  });

  it("requests the next page when the end of the loaded rows is reached", () => {
    const onLoadMore = jest.fn();
    const many: TestItem[] = Array.from({ length: 12 }, (_, i) => ({
      id: `id-${i}`,
      name: `Item ${i}`,
      description: `Desc ${i}`,
      status: "active" as const,
    }));

    render(
      <EntityList {...baseProps} items={many} hasMore onLoadMore={onLoadMore} />,
    );

    // The seeded viewport is tall enough to render through the end of this
    // short list, so the load-more trigger fires without a scroll event.
    expect(onLoadMore).toHaveBeenCalled();
  });

  it("does not request another page while one is in flight", () => {
    const onLoadMore = jest.fn();
    const many: TestItem[] = Array.from({ length: 12 }, (_, i) => ({
      id: `id-${i}`,
      name: `Item ${i}`,
      description: `Desc ${i}`,
      status: "active" as const,
    }));

    render(
      <EntityList
        {...baseProps}
        items={many}
        hasMore
        isLoadingMore
        onLoadMore={onLoadMore}
      />,
    );

    expect(onLoadMore).not.toHaveBeenCalled();
    expect(screen.getByText("Loading more…")).toBeInTheDocument();
  });

  it("does not request more pages when there are none", () => {
    const onLoadMore = jest.fn();
    const many: TestItem[] = Array.from({ length: 12 }, (_, i) => ({
      id: `id-${i}`,
      name: `Item ${i}`,
      description: `Desc ${i}`,
      status: "active" as const,
    }));

    render(
      <EntityList {...baseProps} items={many} hasMore={false} onLoadMore={onLoadMore} />,
    );

    expect(onLoadMore).not.toHaveBeenCalled();
  });

  it("truncates title when truncateTitle is true", () => {
    render(<EntityList {...baseProps} truncateTitle={true} />);

    const title = screen.getByText("First Item");
    expect(title.className).toContain("truncate");
  });
});

describe("EntityListBadge", () => {
  it("renders label text", () => {
    render(<EntityListBadge label="Active" />);
    expect(screen.getByText("Active")).toBeInTheDocument();
  });

  it("applies variant classes", () => {
    const { container } = render(<EntityListBadge label="Danger" variant="danger" />);
    const badge = container.firstChild as HTMLElement;
    expect(badge.className).toContain("text-red-500");
  });
});

describe("EntityListAction", () => {
  it("renders with icon and label", () => {
    render(<EntityListAction icon={Trash2} label="Delete" onClick={jest.fn()} />);
    expect(screen.getByText("Delete")).toBeInTheDocument();
  });

  it("calls onClick and stops propagation", () => {
    const onClick = jest.fn();
    render(
      <div onClick={() => { throw new Error("should not propagate"); }}>
        <EntityListAction icon={Trash2} label="Delete" onClick={onClick} />
      </div>,
    );

    fireEvent.click(screen.getByText("Delete"));
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("applies variant styles", () => {
    render(<EntityListAction icon={Check} label="Ack" onClick={jest.fn()} variant="danger" />);
    const btn = screen.getByText("Ack").closest("button");
    expect(btn?.className).toContain("text-red-600");
  });
});
