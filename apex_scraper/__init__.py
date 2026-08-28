"""APEX Lab Scraper — authorized-lab web recon crawler."""
from .scraper import ApexScraper
from .netutils import normalize, same_scope, compute_diff

__version__ = "2.0.0"
__all__ = ["ApexScraper", "normalize", "same_scope", "compute_diff", "__version__"]
