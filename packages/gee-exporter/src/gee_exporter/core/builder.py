"""ImageBuilder Protocol and BuilderRegistry.

An :class:`ImageBuilder` encapsulates how to construct an ``ee.Image`` from a
given time window and optional spatial extent.  All dataset-specific logic
(collection ID, band selection, compositing, cloud masking) lives inside the
builder — the pipeline engine stays generic.

Built-in builders (registered via entry points):
    ``era5_daily`` – :class:`~gee_exporter.builders.era5_daily.Era5DailyImageBuilder`

Third-party builders can be registered via the ``gee_exporter.builders`` entry
point group, or programmatically with :meth:`BuilderRegistry.register`.

Example (programmatic)::

    from gee_exporter.core.builder import BuilderRegistry

    class MySentinel2Builder:
        @property
        def bands(self): return ["B4", "B8"]
        @property
        def export_params(self): return {"scale": 10, "crs": "EPSG:4326", "maxPixels": 1e13}
        def build(self, *, time_start, time_end, region=None):
            import ee
            return (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
                      .filterDate(str(time_start), str(time_end))
                      .median()
                      .select(self.bands))

    BuilderRegistry.register("s2_median", MySentinel2Builder)
"""

from __future__ import annotations

import importlib.metadata
import logging
from datetime import date
from typing import Any, Protocol, runtime_checkable

log = logging.getLogger(__name__)


@runtime_checkable
class ImageBuilder(Protocol):
    """Protocol for constructing a single ``ee.Image`` from a time window.

    Implementations must be stateless with respect to the time window — the
    same builder instance may be reused for multiple ``build()`` calls.
    """

    @property
    def bands(self) -> list[str]:
        """Band names that will appear in the exported GeoTIFF."""
        ...

    @property
    def export_params(self) -> dict[str, Any]:
        """Keyword arguments forwarded to ``ee.batch.Export.image.toDrive``.

        Must include at minimum ``scale``, ``crs``, and ``maxPixels``.
        ``fileFormat`` defaults to ``"GeoTIFF"`` if absent.
        """
        ...

    def build(
        self,
        *,
        time_start: date,
        time_end: date,
        region: dict[str, Any] | None = None,
    ) -> Any:
        """Return an ``ee.Image`` ready for ``Export.image.toDrive``.

        Args:
            time_start: Inclusive start date of the time window.
            time_end: Exclusive end date of the time window.
            region: Optional GeoJSON Feature or Geometry dict that clips the
                image to a spatial subset.  ``None`` means full global extent.

        Returns:
            An ``ee.Image`` with the bands declared by :attr:`bands`.
        """
        ...


class BuilderRegistry:
    """Registry that maps string identifiers to :class:`ImageBuilder` classes.

    Entry points in the ``gee_exporter.builders`` group are loaded lazily on
    first access.  Programmatic registration is always available via
    :meth:`register`.
    """

    _builders: dict[str, type] = {}
    _loaded: bool = False

    @classmethod
    def register(cls, name: str, builder_cls: type) -> None:
        """Register *builder_cls* under *name*.

        Args:
            name: Identifier used in pipeline config (e.g. ``"era5_daily"``).
            builder_cls: Class whose constructor accepts the ``config`` dict
                keys as keyword arguments and whose instance satisfies
                :class:`ImageBuilder`.
        """
        cls._builders[name] = builder_cls
        log.debug("BuilderRegistry: registered %r → %s", name, builder_cls.__qualname__)

    @classmethod
    def get(cls, name: str, config: dict | None = None) -> ImageBuilder:
        """Return an :class:`ImageBuilder` instance for *name*.

        Args:
            name: Builder identifier (e.g. ``"era5_daily"``).
            config: Dict of keyword arguments forwarded to the builder's
                constructor.  ``None`` is treated as an empty dict.

        Raises:
            KeyError: If *name* is not registered.
        """
        cls._load_entry_points()
        if name not in cls._builders:
            available = sorted(cls._builders)
            raise KeyError(
                f"Unknown builder {name!r}. Available: {available}"
            )
        return cls._builders[name](**(config or {}))

    @classmethod
    def available(cls) -> list[str]:
        """Return sorted list of registered builder names."""
        cls._load_entry_points()
        return sorted(cls._builders)

    @classmethod
    def _load_entry_points(cls) -> None:
        if cls._loaded:
            return
        cls._loaded = True
        for ep in importlib.metadata.entry_points(group="gee_exporter.builders"):
            cls._builders.setdefault(ep.name, ep.load())
            log.debug("BuilderRegistry: loaded entry-point %r", ep.name)


__all__ = ["BuilderRegistry", "ImageBuilder"]
