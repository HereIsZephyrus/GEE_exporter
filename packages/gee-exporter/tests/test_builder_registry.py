"""Tests for BuilderRegistry and ImageBuilder protocol."""

import pytest
from gee_exporter.core.builder import BuilderRegistry, ImageBuilder


def test_register_and_get():
    """Programmatically registered builders can be retrieved by name."""

    class FakeBuilder:
        @property
        def bands(self):
            return ["b1"]

        @property
        def export_params(self):
            return {"scale": 1000, "crs": "EPSG:4326", "maxPixels": 1e9}

        def build(self, *, time_start, time_end, region=None):
            return "fake-image"

    BuilderRegistry.register("test_fake", FakeBuilder)
    instance = BuilderRegistry.get("test_fake")
    assert instance.bands == ["b1"]
    assert instance.build(time_start=None, time_end=None) == "fake-image"


def test_get_unknown_raises():
    with pytest.raises(KeyError, match="Unknown builder"):
        BuilderRegistry.get("does_not_exist_xyz")


def test_available_includes_registered():
    BuilderRegistry.register("test_avail", type("X", (), {
        "bands": property(lambda self: []),
        "export_params": property(lambda self: {}),
        "build": lambda self, **kw: None,
    }))
    assert "test_avail" in BuilderRegistry.available()


def test_protocol_check():
    class Good:
        @property
        def bands(self):
            return []

        @property
        def export_params(self):
            return {}

        def build(self, *, time_start, time_end, region=None):
            return None

    assert isinstance(Good(), ImageBuilder)


def test_config_forwarded_to_constructor():
    class ConfigurableBuilder:
        def __init__(self, scale: int = 500):
            self._scale = scale

        @property
        def bands(self):
            return []

        @property
        def export_params(self):
            return {"scale": self._scale}

        def build(self, *, time_start, time_end, region=None):
            return None

    BuilderRegistry.register("test_cfg", ConfigurableBuilder)
    instance = BuilderRegistry.get("test_cfg", config={"scale": 1234})
    assert instance.export_params["scale"] == 1234
