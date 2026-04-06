"""Tests for StepRegistry, PostprocessStep protocol, and Artifact."""

from pathlib import Path

import pytest
from gee_exporter.core.postprocess import Artifact, PostprocessStep, StepRegistry


def test_register_and_get():
    class EchoStep:
        name = "echo"

        def run(self, artifact, job_context):
            return artifact

    StepRegistry.register("test_echo", EchoStep)
    instance = StepRegistry.get("test_echo")
    a = Artifact(path=Path("/tmp/foo.tif"), format="geotiff")
    assert instance.run(a, {}) is a


def test_get_unknown_raises():
    with pytest.raises(KeyError, match="Unknown postprocess step"):
        StepRegistry.get("definitely_not_registered_xyz")


def test_available_includes_registered():
    class NopStep:
        name = "nop"

        def run(self, artifact, job_context):
            return artifact

    StepRegistry.register("test_nop", NopStep)
    assert "test_nop" in StepRegistry.available()


def test_protocol_check():
    class GoodStep:
        name = "good"

        def run(self, artifact, job_context):
            return artifact

    assert isinstance(GoodStep(), PostprocessStep)


def test_params_forwarded_to_constructor():
    class ParamStep:
        name = "param"

        def __init__(self, multiplier: int = 1):
            self.multiplier = multiplier

        def run(self, artifact, job_context):
            return artifact

    StepRegistry.register("test_param", ParamStep)
    instance = StepRegistry.get("test_param", params={"multiplier": 7})
    assert instance.multiplier == 7


def test_artifact_metadata_passthrough():
    """Steps can read and write metadata without breaking downstream steps."""

    class TagStep:
        name = "tag"

        def run(self, artifact, job_context):
            return Artifact(
                path=artifact.path,
                format=artifact.format,
                metadata={**artifact.metadata, "tagged": True},
            )

    a = Artifact(path=Path("/tmp/x.parquet"), format="parquet", metadata={"key": "v"})
    step = TagStep()
    out = step.run(a, {})
    assert out.metadata["tagged"] is True
    assert out.metadata["key"] == "v"
