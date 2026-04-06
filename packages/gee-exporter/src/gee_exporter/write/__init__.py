"""Output writers: persist sampled lake-forcing data to file or DB sinks.

Concrete writers:
    :class:`~gee_exporter.write.file_writer.FileWriter`  – Parquet / CSV files
    :class:`~gee_exporter.write.db_writer.DBWriter`      – PostgreSQL upsert
    :class:`~gee_exporter.write.pipeline_writer.PipelineWriter` – fan-out to multiple sinks

Use :func:`~gee_exporter.write.factory.get_writer` to build the appropriate
writer from a :class:`~gee_exporter.jobs.models.WriteParams` instance.
"""
