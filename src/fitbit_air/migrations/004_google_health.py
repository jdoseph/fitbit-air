"""Slice 4 additive migration (version ``004_google_health``)."""

from fitbit_air.migrations.google_health_schema import apply, apply_slice_04_migration, NEW_TABLES

__all__ = ["apply", "apply_slice_04_migration", "NEW_TABLES"]
