"""PGMU: Provenance-Guided Modular Unlearning (research prototype, synthetic data only)."""

__version__ = "0.3.0"

from pgmu.core.safe_logging import install_default_handler

# Make the "pgmu" logger value-safe from the moment the package is imported,
# even before configure_logging() is called.
install_default_handler()
