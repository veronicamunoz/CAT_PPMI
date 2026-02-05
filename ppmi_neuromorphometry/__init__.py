"""
PPMI Neuromorphometry Pipeline - Modern Implementation

A modern neuromorphometric analysis pipeline for the PPMI dataset using:
- TorchIO for medical image preprocessing and augmentation
- FastSurfer for deep learning-based brain segmentation
- nilearn for statistical analysis

Original MATLAB implementation by Veronica Munoz Ramirez (2019)
Python modernization (2024)

Reference: DOI 10.3233/SHTI190225
"""

__version__ = "2.0.0"
__author__ = "Veronica Munoz Ramirez"

from .config import PipelineConfig
from .pipeline import NeuromorphometryPipeline

__all__ = [
    "PipelineConfig",
    "NeuromorphometryPipeline",
    "__version__",
]
