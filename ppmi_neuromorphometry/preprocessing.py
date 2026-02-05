"""Medical image preprocessing using TorchIO.

TorchIO provides modern, GPU-accelerated preprocessing for medical images:
- Spatial transformations (resampling, registration)
- Intensity transformations (normalization, bias correction)
- Smoothing for VBM/DBM analyses
- Augmentation for deep learning pipelines

Reference: Pérez-García et al., Computer Methods and Programs in Biomedicine 2021
https://github.com/fepegar/torchio
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence, Union

import nibabel as nib
import numpy as np
import torch
import torchio as tio
from scipy.ndimage import gaussian_filter

logger = logging.getLogger(__name__)


@dataclass
class PreprocessingResult:
    """Results from preprocessing pipeline."""

    subject_id: str
    input_file: Path
    output_file: Path
    transformations_applied: list[str]
    success: bool = False
    error_message: Optional[str] = None


class TorchIOPreprocessor:
    """Medical image preprocessing using TorchIO.

    Provides modern preprocessing capabilities including:
    - Resampling to isotropic voxels
    - Intensity normalization
    - Bias field correction (N4)
    - Spatial smoothing for VBM/DBM
    """

    def __init__(
        self,
        target_spacing: tuple[float, float, float] = (1.0, 1.0, 1.0),
        normalize_intensity: bool = True,
        normalization_method: str = "zscore",
        bias_field_correction: bool = True,
        device: str = "cpu",
    ):
        """Initialize the preprocessor.

        Args:
            target_spacing: Target voxel spacing in mm
            normalize_intensity: Whether to normalize intensities
            normalization_method: 'zscore', 'minmax', or 'histogram'
            bias_field_correction: Whether to apply N4 bias correction
            device: Compute device ('cpu', 'cuda', 'mps')
        """
        self.target_spacing = target_spacing
        self.normalize_intensity = normalize_intensity
        self.normalization_method = normalization_method
        self.bias_field_correction = bias_field_correction
        self.device = device

        self.transform = self._build_transform()

    def _build_transform(self) -> tio.Compose:
        """Build the preprocessing transform pipeline."""
        transforms = []

        # 1. Canonical orientation (RAS+)
        transforms.append(tio.ToCanonical())

        # 2. Resample to target spacing
        transforms.append(
            tio.Resample(
                target=self.target_spacing,
                image_interpolation="linear",
            )
        )

        # 3. Intensity normalization
        if self.normalize_intensity:
            if self.normalization_method == "zscore":
                transforms.append(tio.ZNormalization())
            elif self.normalization_method == "minmax":
                transforms.append(tio.RescaleIntensity(out_min_max=(0, 1)))
            elif self.normalization_method == "histogram":
                transforms.append(
                    tio.HistogramStandardization(
                        {"image": tio.HistogramStandardization.train}
                    )
                )

        return tio.Compose(transforms)

    def preprocess(
        self,
        input_file: Path,
        output_file: Optional[Path] = None,
        mask_file: Optional[Path] = None,
    ) -> PreprocessingResult:
        """Preprocess a single image.

        Args:
            input_file: Input NIfTI file
            output_file: Output file path (default: input with 'pp_' prefix)
            mask_file: Optional brain mask for intensity normalization

        Returns:
            PreprocessingResult with preprocessing information
        """
        input_file = Path(input_file)
        if output_file is None:
            output_file = input_file.parent / f"pp_{input_file.name}"

        subject_id = input_file.stem.replace(".nii", "")
        result = PreprocessingResult(
            subject_id=subject_id,
            input_file=input_file,
            output_file=output_file,
            transformations_applied=[],
        )

        try:
            # Load image with TorchIO
            subject_dict = {"image": tio.ScalarImage(input_file)}
            if mask_file and Path(mask_file).exists():
                subject_dict["mask"] = tio.LabelMap(mask_file)

            subject = tio.Subject(**subject_dict)

            # Apply transforms
            transformed = self.transform(subject)
            result.transformations_applied = [
                t.__class__.__name__ for t in self.transform.transforms
            ]

            # Optional: N4 bias field correction (requires SimpleITK)
            if self.bias_field_correction:
                try:
                    n4_transform = tio.transforms.preprocessing.intensity.n4_bias_field_correction.N4BiasFieldCorrection()
                    transformed = n4_transform(transformed)
                    result.transformations_applied.append("N4BiasFieldCorrection")
                except Exception as e:
                    logger.warning(f"N4 bias correction failed: {e}")

            # Save preprocessed image
            output_file.parent.mkdir(parents=True, exist_ok=True)
            transformed["image"].save(output_file)

            result.success = True
            logger.info(f"Preprocessed: {input_file.name} -> {output_file.name}")

        except Exception as e:
            result.error_message = str(e)
            logger.error(f"Preprocessing failed for {input_file}: {e}")

        return result

    def preprocess_batch(
        self,
        subjects_dir: Path,
        output_dir: Optional[Path] = None,
        input_filename: str = "Anat.nii",
        n_jobs: int = 1,
    ) -> dict[str, PreprocessingResult]:
        """Preprocess multiple subjects.

        Args:
            subjects_dir: Directory containing subject folders
            output_dir: Output directory (default: same as input)
            input_filename: Name of input file in each subject folder
            n_jobs: Number of parallel jobs

        Returns:
            Dictionary mapping subject IDs to PreprocessingResults
        """
        subjects_dir = Path(subjects_dir)
        results = {}

        subjects = []
        for subj_dir in sorted(subjects_dir.iterdir()):
            if not subj_dir.is_dir() or subj_dir.name.startswith("."):
                continue

            input_file = subj_dir / input_filename
            if not input_file.exists():
                continue

            if output_dir:
                out_subj_dir = output_dir / subj_dir.name
            else:
                out_subj_dir = subj_dir

            output_file = out_subj_dir / f"pp_{input_filename}"
            subjects.append((input_file, output_file))

        logger.info(f"Preprocessing {len(subjects)} subjects")

        for input_file, output_file in subjects:
            result = self.preprocess(input_file, output_file)
            results[result.subject_id] = result

        return results


class GaussianSmoother:
    """Gaussian smoothing for VBM/DBM analyses.

    Provides spatial smoothing using Gaussian kernels, typically used
    to smooth modulated gray matter or Jacobian images before statistical analysis.
    """

    def __init__(
        self,
        fwhm: Union[float, tuple[float, float, float]] = 8.0,
        output_prefix: str = "s",
    ):
        """Initialize the smoother.

        Args:
            fwhm: Full-width at half-maximum in mm (isotropic or per-axis)
            output_prefix: Prefix for output files
        """
        if isinstance(fwhm, (int, float)):
            self.fwhm = (float(fwhm), float(fwhm), float(fwhm))
        else:
            self.fwhm = tuple(fwhm)
        self.output_prefix = output_prefix

    def smooth(
        self,
        input_file: Path,
        output_file: Optional[Path] = None,
    ) -> Path:
        """Smooth a single image.

        Args:
            input_file: Input NIfTI file
            output_file: Output file path (default: input with prefix)

        Returns:
            Path to smoothed image
        """
        input_file = Path(input_file)
        if output_file is None:
            output_file = input_file.parent / f"{self.output_prefix}{input_file.name}"

        # Load image
        img = nib.load(input_file)
        data = np.asarray(img.dataobj).astype(np.float32)
        voxel_sizes = img.header.get_zooms()[:3]

        # Convert FWHM to sigma (FWHM = 2.355 * sigma)
        sigma = [f / (2.355 * v) for f, v in zip(self.fwhm, voxel_sizes)]

        # Apply Gaussian filter
        smoothed_data = gaussian_filter(data, sigma=sigma)

        # Save smoothed image
        output_file.parent.mkdir(parents=True, exist_ok=True)
        smoothed_img = nib.Nifti1Image(smoothed_data, img.affine, img.header)
        nib.save(smoothed_img, output_file)

        logger.info(f"Smoothed: {input_file.name} (FWHM={self.fwhm}mm)")
        return output_file

    def smooth_batch(
        self,
        subjects_dir: Path,
        input_pattern: str = "mri/mwp1Anat.nii",
    ) -> dict[str, Path]:
        """Smooth images for multiple subjects.

        Args:
            subjects_dir: Directory containing subject folders
            input_pattern: Relative path pattern to input files

        Returns:
            Dictionary mapping subject IDs to smoothed file paths
        """
        subjects_dir = Path(subjects_dir)
        results = {}

        for subj_dir in sorted(subjects_dir.iterdir()):
            if not subj_dir.is_dir() or subj_dir.name.startswith("."):
                continue

            input_file = subj_dir / input_pattern
            if not input_file.exists():
                logger.warning(f"Input not found: {input_file}")
                continue

            try:
                output_file = self.smooth(input_file)
                results[subj_dir.name] = output_file
            except Exception as e:
                logger.error(f"Smoothing failed for {subj_dir.name}: {e}")

        return results


class TorchIOSmoother:
    """GPU-accelerated smoothing using TorchIO.

    This provides an alternative to scipy's Gaussian filter that can
    leverage GPU acceleration for large batches.
    """

    def __init__(
        self,
        std: Union[float, tuple[float, float, float]] = 4.0,
        device: str = "cpu",
    ):
        """Initialize GPU smoother.

        Args:
            std: Standard deviation in mm (FWHM = 2.355 * std)
            device: Compute device ('cpu', 'cuda', 'mps')
        """
        if isinstance(std, (int, float)):
            self.std = (float(std), float(std), float(std))
        else:
            self.std = tuple(std)
        self.device = device

    def smooth(self, input_file: Path, output_file: Optional[Path] = None) -> Path:
        """Smooth image using TorchIO.

        Args:
            input_file: Input NIfTI file
            output_file: Output file path

        Returns:
            Path to smoothed image
        """
        input_file = Path(input_file)
        if output_file is None:
            output_file = input_file.parent / f"s{input_file.name}"

        # Load with TorchIO
        image = tio.ScalarImage(input_file)
        subject = tio.Subject(image=image)

        # Create blur transform
        blur = tio.RandomBlur(std=self.std)

        # Apply (note: RandomBlur with fixed std acts as deterministic blur)
        blurred = blur(subject)

        # Save
        output_file.parent.mkdir(parents=True, exist_ok=True)
        blurred["image"].save(output_file)

        return output_file


def create_preprocessing_pipeline(
    target_spacing: tuple[float, float, float] = (1.0, 1.0, 1.0),
    normalize: bool = True,
    smoothing_fwhm: Optional[tuple[float, float, float]] = None,
) -> tio.Compose:
    """Create a complete preprocessing pipeline.

    Args:
        target_spacing: Target voxel spacing in mm
        normalize: Whether to normalize intensities
        smoothing_fwhm: Optional FWHM for Gaussian smoothing

    Returns:
        TorchIO Compose transform
    """
    transforms = [
        # Standard orientation
        tio.ToCanonical(),
        # Resample to isotropic
        tio.Resample(target=target_spacing),
    ]

    if normalize:
        transforms.append(tio.ZNormalization())

    if smoothing_fwhm:
        std = tuple(f / 2.355 for f in smoothing_fwhm)
        transforms.append(tio.RandomBlur(std=std))

    return tio.Compose(transforms)


def create_augmentation_pipeline(
    rotation_degrees: float = 10.0,
    translation_mm: float = 5.0,
    scale_range: tuple[float, float] = (0.9, 1.1),
    flip_probability: float = 0.5,
) -> tio.Compose:
    """Create data augmentation pipeline for training.

    Args:
        rotation_degrees: Maximum rotation angle
        translation_mm: Maximum translation in mm
        scale_range: Range of scaling factors
        flip_probability: Probability of horizontal flip

    Returns:
        TorchIO Compose transform for augmentation
    """
    return tio.Compose(
        [
            tio.RandomAffine(
                scales=scale_range,
                degrees=rotation_degrees,
                translation=translation_mm,
                isotropic=True,
            ),
            tio.RandomFlip(axes=("LR",), flip_probability=flip_probability),
            tio.RandomNoise(std=(0, 0.05)),
            tio.RandomBiasField(coefficients=0.3),
        ]
    )


class MNIRegistration:
    """Registration to MNI template space.

    Uses ANTs or FSL for nonlinear registration to MNI152 template.
    """

    def __init__(
        self,
        template: str = "MNI152NLin2009cAsym",
        method: str = "ants",
    ):
        """Initialize MNI registration.

        Args:
            template: MNI template to use
            method: Registration method ('ants' or 'fsl')
        """
        self.template = template
        self.method = method
        self._template_path = self._get_template_path()

    def _get_template_path(self) -> Path:
        """Get path to MNI template."""
        try:
            from templateflow import api as tflow

            template_path = tflow.get(
                self.template,
                resolution=1,
                desc=None,
                suffix="T1w",
            )
            return Path(template_path)
        except ImportError:
            logger.warning("templateflow not installed, using FSL MNI template")
            fsl_dir = Path(os.environ.get("FSLDIR", "/usr/share/fsl"))
            return fsl_dir / "data/standard/MNI152_T1_1mm.nii.gz"

    def register(
        self,
        input_file: Path,
        output_dir: Path,
    ) -> dict[str, Path]:
        """Register image to MNI space.

        Args:
            input_file: Input NIfTI file
            output_dir: Output directory

        Returns:
            Dictionary with paths to warped image and transforms
        """
        # This would typically call ANTs or FSL
        # For now, we provide a placeholder that uses nilearn
        from nilearn.image import resample_to_img

        input_file = Path(input_file)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Load images
        moving_img = nib.load(input_file)
        template_img = nib.load(self._template_path)

        # Resample to template space (affine only)
        warped_img = resample_to_img(moving_img, template_img, interpolation="linear")

        # Save
        warped_file = output_dir / f"w{input_file.name}"
        nib.save(warped_img, warped_file)

        return {"warped": warped_file}
