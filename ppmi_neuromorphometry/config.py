"""Configuration management for the PPMI neuromorphometry pipeline."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
import yaml


@dataclass
class SegmentationConfig:
    """FastSurfer segmentation configuration."""

    # FastSurfer options
    fastsurfer_home: Path = Path("/opt/FastSurfer")
    device: str = "cuda"  # 'cuda', 'cpu', or 'mps'
    batch_size: int = 1
    threads: int = 4

    # Output options
    compute_surfaces: bool = True
    compute_volumes: bool = True

    # Parcellation options
    atlas: str = "DKTatlas"  # DKTatlas, Destrieux, or both


@dataclass
class PreprocessingConfig:
    """TorchIO preprocessing configuration."""

    # Resampling
    target_spacing: tuple[float, float, float] = (1.0, 1.0, 1.0)
    resample_interpolation: str = "linear"

    # Intensity normalization
    normalize_intensity: bool = True
    normalization_method: str = "zscore"  # 'zscore', 'minmax', 'histogram'

    # Bias field correction
    bias_field_correction: bool = True
    n4_iterations: tuple[int, ...] = (50, 50, 30, 20)

    # Smoothing (for VBM/DBM)
    smoothing_fwhm: tuple[float, float, float] = (8.0, 8.0, 8.0)


@dataclass
class StatisticsConfig:
    """Statistical analysis configuration."""

    # Two-sample t-test options
    covariates: list[str] = field(default_factory=lambda: ["age", "sex", "tiv"])

    # Multiple comparison correction
    correction_method: str = "fdr"  # 'fdr', 'bonferroni', 'tfce'
    alpha: float = 0.05

    # Masking
    mask_threshold: float = 0.1


@dataclass
class PipelineConfig:
    """Main pipeline configuration."""

    # Input/Output paths
    control_path: Path = Path("./Control-T1")
    patient_path: Path = Path("./PD-T1")
    output_path: Path = Path("./output")

    # Covariate files
    control_covariates: Optional[Path] = None
    patient_covariates: Optional[Path] = None

    # Input format
    input_format: str = "nifti"  # 'nifti' or 'dicom'
    input_filename: str = "Anat.nii"

    # Analysis types
    run_vbm: bool = True  # Voxel-Based Morphometry
    run_dbm: bool = True  # Deformation-Based Morphometry
    run_sbm: bool = True  # Surface-Based Morphometry

    # Sub-configurations
    segmentation: SegmentationConfig = field(default_factory=SegmentationConfig)
    preprocessing: PreprocessingConfig = field(default_factory=PreprocessingConfig)
    statistics: StatisticsConfig = field(default_factory=StatisticsConfig)

    # Processing options
    n_jobs: int = 4
    verbose: bool = True
    overwrite: bool = False

    def __post_init__(self):
        """Convert string paths to Path objects."""
        if isinstance(self.control_path, str):
            self.control_path = Path(self.control_path)
        if isinstance(self.patient_path, str):
            self.patient_path = Path(self.patient_path)
        if isinstance(self.output_path, str):
            self.output_path = Path(self.output_path)
        if isinstance(self.control_covariates, str):
            self.control_covariates = Path(self.control_covariates)
        if isinstance(self.patient_covariates, str):
            self.patient_covariates = Path(self.patient_covariates)

    @classmethod
    def from_yaml(cls, config_path: Path | str) -> "PipelineConfig":
        """Load configuration from YAML file."""
        config_path = Path(config_path)
        with open(config_path) as f:
            config_dict = yaml.safe_load(f)

        # Handle nested configurations
        if "segmentation" in config_dict:
            config_dict["segmentation"] = SegmentationConfig(**config_dict["segmentation"])
        if "preprocessing" in config_dict:
            config_dict["preprocessing"] = PreprocessingConfig(**config_dict["preprocessing"])
        if "statistics" in config_dict:
            config_dict["statistics"] = StatisticsConfig(**config_dict["statistics"])

        return cls(**config_dict)

    def to_yaml(self, config_path: Path | str) -> None:
        """Save configuration to YAML file."""
        config_path = Path(config_path)

        def convert_to_dict(obj):
            if hasattr(obj, "__dataclass_fields__"):
                return {k: convert_to_dict(v) for k, v in vars(obj).items()}
            elif isinstance(obj, Path):
                return str(obj)
            elif isinstance(obj, tuple):
                return list(obj)
            return obj

        config_dict = convert_to_dict(self)

        with open(config_path, "w") as f:
            yaml.dump(config_dict, f, default_flow_style=False, sort_keys=False)

    def validate(self) -> list[str]:
        """Validate configuration and return list of issues."""
        issues = []

        if not self.control_path.exists():
            issues.append(f"Control path does not exist: {self.control_path}")
        if not self.patient_path.exists():
            issues.append(f"Patient path does not exist: {self.patient_path}")

        if self.control_covariates and not self.control_covariates.exists():
            issues.append(f"Control covariates file not found: {self.control_covariates}")
        if self.patient_covariates and not self.patient_covariates.exists():
            issues.append(f"Patient covariates file not found: {self.patient_covariates}")

        if self.segmentation.device == "cuda":
            try:
                import torch

                if not torch.cuda.is_available():
                    issues.append("CUDA requested but not available")
            except ImportError:
                issues.append("PyTorch not installed")

        return issues
