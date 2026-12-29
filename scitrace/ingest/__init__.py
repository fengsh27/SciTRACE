"""Stage 1: deterministic ingestion of bundles, PDFs, workbooks and images."""

from scitrace.ingest.manifest import BundleLayoutError, register_bundle

__all__ = ["BundleLayoutError", "register_bundle"]
