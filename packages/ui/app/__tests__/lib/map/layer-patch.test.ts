import { layerPatchFromAction } from "@/lib/map/layer-patch";

describe("layerPatchFromAction", () => {
  it("maps a style with its column to the style string", () => {
    expect(layerPatchFromAction({ dataset_id: "d", style: "points", color_field: "mmsi" })).toEqual({
      style: "points:color=mmsi",
    });
    expect(layerPatchFromAction({ style: "heatmap", weight_field: "w" })).toEqual({
      style: "heatmap:w",
    });
  });

  it("omits the style when the action leaves it unchanged", () => {
    expect(layerPatchFromAction({ dataset_id: "d", color: "#E41A1C", width: 4 })).toEqual({
      color: "#e41a1c",
      width: 4,
    });
  });

  it("maps opacity and label, and '' to a reset", () => {
    expect(layerPatchFromAction({ opacity: 0.25, label_field: "mmsi" })).toEqual({
      opacity: 0.25,
      labelField: "mmsi",
    });
    expect(layerPatchFromAction({ color: "", label_field: "" })).toEqual({
      color: null,
      labelField: null,
    });
  });

  it("drops values the map does not store", () => {
    expect(layerPatchFromAction({ color: "red", opacity: 3, width: 0, label_field: 5 })).toEqual({});
  });
});
