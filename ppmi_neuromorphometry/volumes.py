"""Brain volume estimation and TIV calculation.

Provides tools for:
- Total Intracranial Volume (TIV) estimation
- Regional brain volumes from segmentation
- Volume statistics extraction from FastSurfer outputs
"""

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import nibabel as nib
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


@dataclass
class VolumeStats:
    """Volume statistics for a subject."""

    subject_id: str

    # Total volumes (mm³)
    tiv: float = 0.0  # Total Intracranial Volume
    total_gm: float = 0.0  # Total Gray Matter
    total_wm: float = 0.0  # Total White Matter
    total_csf: float = 0.0  # Total CSF

    # Subcortical volumes
    subcortical_volumes: dict[str, float] = field(default_factory=dict)

    # Cortical volumes (per region)
    cortical_volumes: dict[str, float] = field(default_factory=dict)

    # Surface measures
    cortical_thickness_mean: float = 0.0
    cortical_thickness_std: float = 0.0
    surface_area: float = 0.0


class VolumeEstimator:
    """Estimate brain volumes from segmentation data."""

    # FreeSurfer/FastSurfer label definitions
    GM_LABELS = [
        # Cortical GM (Desikan-Killiany atlas)
        *range(1000, 1036),  # Left hemisphere
        *range(2000, 2036),  # Right hemisphere
        # Subcortical GM
        10,
        11,
        12,
        13,
        17,
        18,
        26,  # Left
        49,
        50,
        51,
        52,
        53,
        54,
        58,  # Right
        # Cerebellar cortex
        8,
        47,
    ]

    WM_LABELS = [
        2,
        41,  # Cerebral WM
        7,
        46,  # Cerebellar WM
        251,
        252,
        253,
        254,
        255,  # Corpus callosum
        # WM parcellation
        *range(3000, 3036),
        *range(4000, 4036),
    ]

    CSF_LABELS = [
        4,
        5,
        14,
        15,
        24,  # Ventricles
        43,
        44,
    ]

    # Subcortical structure names
    SUBCORTICAL_NAMES = {
        10: "Left-Thalamus",
        11: "Left-Caudate",
        12: "Left-Putamen",
        13: "Left-Pallidum",
        17: "Left-Hippocampus",
        18: "Left-Amygdala",
        26: "Left-Accumbens",
        49: "Right-Thalamus",
        50: "Right-Caudate",
        51: "Right-Putamen",
        52: "Right-Pallidum",
        53: "Right-Hippocampus",
        54: "Right-Amygdala",
        58: "Right-Accumbens",
    }

    def __init__(self, output_dir: Optional[Path] = None):
        """Initialize volume estimator.

        Args:
            output_dir: Directory for output files
        """
        self.output_dir = Path(output_dir) if output_dir else None
        if self.output_dir:
            self.output_dir.mkdir(parents=True, exist_ok=True)

    def estimate_from_segmentation(
        self,
        seg_file: Path,
        subject_id: Optional[str] = None,
    ) -> VolumeStats:
        """Estimate volumes from FastSurfer segmentation.

        Args:
            seg_file: Path to aseg.mgz or aparc+aseg.mgz
            subject_id: Subject identifier

        Returns:
            VolumeStats with estimated volumes
        """
        seg_file = Path(seg_file)
        subject_id = subject_id or seg_file.parent.parent.name

        # Load segmentation
        img = nib.load(seg_file)
        seg_data = np.asarray(img.dataobj)

        # Get voxel volume in mm³
        voxel_volume = np.prod(img.header.get_zooms()[:3])

        stats = VolumeStats(subject_id=subject_id)

        # Total tissue volumes
        gm_mask = np.isin(seg_data, self.GM_LABELS)
        wm_mask = np.isin(seg_data, self.WM_LABELS)
        csf_mask = np.isin(seg_data, self.CSF_LABELS)

        stats.total_gm = float(np.sum(gm_mask) * voxel_volume)
        stats.total_wm = float(np.sum(wm_mask) * voxel_volume)
        stats.total_csf = float(np.sum(csf_mask) * voxel_volume)

        # TIV = GM + WM + CSF
        stats.tiv = stats.total_gm + stats.total_wm + stats.total_csf

        # Subcortical volumes
        for label, name in self.SUBCORTICAL_NAMES.items():
            volume = float(np.sum(seg_data == label) * voxel_volume)
            stats.subcortical_volumes[name] = volume

        # Cortical volumes (from parcellation labels if available)
        for label in range(1000, 1036):
            volume = float(np.sum(seg_data == label) * voxel_volume)
            if volume > 0:
                stats.cortical_volumes[f"ctx-lh-{label-1000}"] = volume

        for label in range(2000, 2036):
            volume = float(np.sum(seg_data == label) * voxel_volume)
            if volume > 0:
                stats.cortical_volumes[f"ctx-rh-{label-2000}"] = volume

        logger.info(f"Estimated volumes for {subject_id}: TIV={stats.tiv:.0f}mm³")
        return stats

    def estimate_from_tissue_maps(
        self,
        gm_file: Path,
        wm_file: Path,
        csf_file: Optional[Path] = None,
        subject_id: Optional[str] = None,
    ) -> VolumeStats:
        """Estimate volumes from tissue probability maps.

        This is useful for VBM-style analyses where you have
        modulated gray/white matter probability maps.

        Args:
            gm_file: Gray matter probability map
            wm_file: White matter probability map
            csf_file: CSF probability map (optional)
            subject_id: Subject identifier

        Returns:
            VolumeStats with estimated volumes
        """
        subject_id = subject_id or Path(gm_file).parent.name

        stats = VolumeStats(subject_id=subject_id)

        # Load GM map
        gm_img = nib.load(gm_file)
        gm_data = np.asarray(gm_img.dataobj)
        voxel_volume = np.prod(gm_img.header.get_zooms()[:3])

        # For modulated images, sum of voxel values = volume
        stats.total_gm = float(np.sum(gm_data) * voxel_volume)

        # Load WM map
        wm_img = nib.load(wm_file)
        wm_data = np.asarray(wm_img.dataobj)
        stats.total_wm = float(np.sum(wm_data) * voxel_volume)

        # Load CSF map if available
        if csf_file and Path(csf_file).exists():
            csf_img = nib.load(csf_file)
            csf_data = np.asarray(csf_img.dataobj)
            stats.total_csf = float(np.sum(csf_data) * voxel_volume)

        stats.tiv = stats.total_gm + stats.total_wm + stats.total_csf

        logger.info(f"Estimated volumes from tissue maps for {subject_id}: TIV={stats.tiv:.0f}mm³")
        return stats

    def parse_fastsurfer_stats(
        self,
        stats_file: Path,
        subject_id: Optional[str] = None,
    ) -> VolumeStats:
        """Parse FastSurfer stats file (aseg.stats).

        Args:
            stats_file: Path to aseg.stats file
            subject_id: Subject identifier

        Returns:
            VolumeStats from stats file
        """
        stats_file = Path(stats_file)
        subject_id = subject_id or stats_file.parent.parent.name

        stats = VolumeStats(subject_id=subject_id)

        # Parse stats file
        with open(stats_file) as f:
            lines = f.readlines()

        for line in lines:
            line = line.strip()

            # Parse header measures
            if line.startswith("# Measure"):
                parts = line.split(",")
                if len(parts) >= 4:
                    measure_name = parts[0].replace("# Measure ", "")
                    try:
                        value = float(parts[3].strip())
                        if "TotalGray" in measure_name:
                            stats.total_gm = value
                        elif "TotalWhite" in measure_name or "CerebralWhiteMatter" in measure_name:
                            stats.total_wm = value
                        elif "EstimatedTotalIntraCranialVol" in measure_name:
                            stats.tiv = value
                    except ValueError:
                        pass

            # Parse structure volumes (data lines)
            elif not line.startswith("#") and line:
                parts = line.split()
                if len(parts) >= 5:
                    try:
                        struct_name = parts[4]
                        volume = float(parts[3])
                        stats.subcortical_volumes[struct_name] = volume
                    except (ValueError, IndexError):
                        pass

        logger.info(f"Parsed stats for {subject_id}: TIV={stats.tiv:.0f}mm³")
        return stats

    def batch_estimate(
        self,
        subjects_dir: Path,
        seg_pattern: str = "mri/aseg.mgz",
        output_file: Optional[Path] = None,
    ) -> pd.DataFrame:
        """Estimate volumes for multiple subjects.

        Args:
            subjects_dir: Directory containing subject folders
            seg_pattern: Relative path to segmentation file
            output_file: Output CSV file

        Returns:
            DataFrame with volume statistics
        """
        subjects_dir = Path(subjects_dir)
        all_stats = []

        for subj_dir in sorted(subjects_dir.iterdir()):
            if not subj_dir.is_dir() or subj_dir.name.startswith("."):
                continue

            seg_file = subj_dir / seg_pattern
            if not seg_file.exists():
                logger.warning(f"Segmentation not found: {seg_file}")
                continue

            try:
                stats = self.estimate_from_segmentation(seg_file, subj_dir.name)
                all_stats.append(stats)
            except Exception as e:
                logger.error(f"Failed to estimate volumes for {subj_dir.name}: {e}")

        # Convert to DataFrame
        rows = []
        for stats in all_stats:
            row = {
                "subject_id": stats.subject_id,
                "TIV_mm3": stats.tiv,
                "GM_mm3": stats.total_gm,
                "WM_mm3": stats.total_wm,
                "CSF_mm3": stats.total_csf,
            }
            # Add subcortical volumes
            for name, vol in stats.subcortical_volumes.items():
                row[f"{name}_mm3"] = vol
            rows.append(row)

        df = pd.DataFrame(rows)

        if output_file:
            output_file = Path(output_file)
            output_file.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(output_file, index=False)
            logger.info(f"Saved volume statistics to {output_file}")

        return df


def compute_tiv(
    seg_file: Path,
) -> float:
    """Quick TIV computation from segmentation.

    Args:
        seg_file: Path to segmentation file (aseg.mgz)

    Returns:
        TIV in mm³
    """
    estimator = VolumeEstimator()
    stats = estimator.estimate_from_segmentation(seg_file)
    return stats.tiv


def batch_compute_tiv(
    subjects_dir: Path,
    seg_pattern: str = "mri/aseg.mgz",
    output_file: Optional[Path] = None,
) -> pd.DataFrame:
    """Compute TIV for multiple subjects.

    Args:
        subjects_dir: Directory containing subject folders
        seg_pattern: Relative path to segmentation file
        output_file: Output CSV/TXT file

    Returns:
        DataFrame with subject IDs and TIV values
    """
    estimator = VolumeEstimator()
    df = estimator.batch_estimate(subjects_dir, seg_pattern, output_file)
    return df[["subject_id", "TIV_mm3"]]


def compute_jacobian_determinant(
    warp_field: Path,
    output_file: Optional[Path] = None,
) -> Path:
    """Compute Jacobian determinant from deformation field.

    This is used for DBM (Deformation-Based Morphometry) analysis.

    Args:
        warp_field: Path to deformation field
        output_file: Output file for Jacobian determinant

    Returns:
        Path to Jacobian determinant image
    """
    import scipy.ndimage as ndi

    warp_img = nib.load(warp_field)
    warp_data = np.asarray(warp_img.dataobj)

    # Compute Jacobian matrix at each voxel
    # warp_data should be shape (X, Y, Z, 3)
    if warp_data.ndim != 4 or warp_data.shape[-1] != 3:
        raise ValueError(f"Expected 4D deformation field, got shape {warp_data.shape}")

    # Compute spatial derivatives
    jacobian = np.zeros(warp_data.shape[:3])

    for i in range(warp_data.shape[0]):
        for j in range(warp_data.shape[1]):
            for k in range(warp_data.shape[2]):
                # Compute local Jacobian matrix using finite differences
                J = np.eye(3)
                for dim in range(3):
                    grad = np.gradient(warp_data[..., dim], axis=dim)
                    if dim == 0 and i > 0 and i < warp_data.shape[0] - 1:
                        J[dim, dim] = 1 + grad[i, j, k]
                    elif dim == 1 and j > 0 and j < warp_data.shape[1] - 1:
                        J[dim, dim] = 1 + grad[i, j, k]
                    elif dim == 2 and k > 0 and k < warp_data.shape[2] - 1:
                        J[dim, dim] = 1 + grad[i, j, k]

                jacobian[i, j, k] = np.linalg.det(J)

    # Log transform (common for DBM)
    jacobian_log = np.log(np.clip(jacobian, 0.01, 100))

    # Save
    if output_file is None:
        output_file = Path(warp_field).parent / "jacobian.nii.gz"

    jac_img = nib.Nifti1Image(jacobian_log, warp_img.affine, warp_img.header)
    nib.save(jac_img, output_file)

    return output_file
