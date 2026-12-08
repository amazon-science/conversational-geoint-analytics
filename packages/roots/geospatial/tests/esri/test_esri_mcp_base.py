from geojson_pydantic import Feature, Point, Polygon

from fangorn.roots.geospatial.esri.models.query import (
    EsriFeatureQueryOutput,
)


def get_properties(identifier="1"):
    return {"population": 1000, "city": f"TestCity{identifier}"}


class TestEsriFeature:
    def test_point_feature(self):
        geometry = Point(type="Point", coordinates=[0, 0])

        feature = Feature(
            type="Feature", geometry=geometry, properties=get_properties()
        )

        assert feature.type == "Feature"
        assert isinstance(feature.geometry, Point)
        assert feature.properties["city"] == get_properties()["city"]
        assert feature.properties["population"] == get_properties()["population"]

    def test_polygon_feature(self):
        geometry = Polygon(
            type="Polygon",
            coordinates=[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
        )

        feature = Feature(
            type="Feature", geometry=geometry, properties=get_properties()
        )

        assert feature.type == "Feature"
        assert isinstance(feature.geometry, Polygon)
        assert feature.properties["city"] == get_properties()["city"]
        assert feature.properties["population"] == get_properties()["population"]


class TestEsriOutput:
    def test_empty_feature_collection(self):
        output = EsriFeatureQueryOutput(type="FeatureCollection", features=[])
        assert output.type == "FeatureCollection"
        assert len(output.features) == 0

    def test_feature_collection_with_features(self):
        geometry = Point(type="Point", coordinates=[0, 0])
        feature = Feature(
            type="Feature", geometry=geometry, properties=get_properties()
        )

        output = EsriFeatureQueryOutput(type="FeatureCollection", features=[feature])

        assert len(output.features) == 1
        assert isinstance(output.features[0], Feature)
        assert output.features[0].properties["city"] == get_properties()["city"]

    def test_multiple_features(self):
        features = []
        for i in range(3):
            geometry = Point(type="Point", coordinates=[i, i])
            feature = Feature(
                type="Feature", geometry=geometry, properties=get_properties(i)
            )
            features.append(feature)

        output = EsriFeatureQueryOutput(type="FeatureCollection", features=features)

        assert len(output.features) == 3
        for i, feature in enumerate(output.features):
            assert feature.properties["city"] == get_properties(i)["city"]
