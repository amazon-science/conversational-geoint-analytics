import { explorerDetailState } from "@/lib/viewports/explorer-detail-state";

describe("explorerDetailState", () => {
  it("opens the dataset's detail on the rows tab", () => {
    expect(explorerDetailState("ds-1")).toEqual({ viewMode: "detail", objectId: "ds-1", tab: "rows" });
  });
});
