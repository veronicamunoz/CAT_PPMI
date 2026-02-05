"""Statistical analysis for neuromorphometry.

Provides tools for:
- Two-sample t-tests (VBM/DBM)
- GLM with covariates
- Multiple comparison correction
- Result visualization

Uses nilearn for mass-univariate statistics and visualization.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import nibabel as nib
import numpy as np
import pandas as pd
from scipy import stats
from scipy.ndimage import label as ndimage_label

logger = logging.getLogger(__name__)

# Try to import nilearn components
try:
    from nilearn import plotting
    from nilearn.glm.second_level import SecondLevelModel
    from nilearn.image import concat_imgs, math_img, load_img, new_img_like
    from nilearn.maskers import NiftiMasker

    HAS_NILEARN = True
except ImportError:
    HAS_NILEARN = False
    logger.warning("nilearn not available, some statistical functions will be limited")

try:
    import statsmodels.api as sm
    from statsmodels.stats.multitest import multipletests

    HAS_STATSMODELS = True
except ImportError:
    HAS_STATSMODELS = False


@dataclass
class StatisticalResult:
    """Results from statistical analysis."""

    analysis_type: str  # 'VBM', 'DBM', 'SBM'
    contrast_name: str
    n_group1: int
    n_group2: int

    # Maps
    t_map_file: Optional[Path] = None
    p_map_file: Optional[Path] = None
    corrected_p_map_file: Optional[Path] = None

    # Statistics
    peak_t: float = 0.0
    peak_coords: tuple[float, float, float] = (0.0, 0.0, 0.0)
    n_significant_voxels: int = 0
    significant_clusters: int = 0

    # Correction info
    correction_method: str = "fdr"
    alpha: float = 0.05


class GroupComparison:
    """Two-sample group comparison for neuroimaging data.

    Performs mass-univariate statistical analysis to compare brain
    structure between two groups (e.g., patients vs. controls).
    """

    def __init__(
        self,
        analysis_type: str = "VBM",
        correction_method: str = "fdr",
        alpha: float = 0.05,
        mask_threshold: float = 0.1,
        smoothing_fwhm: Optional[float] = None,
    ):
        """Initialize group comparison.

        Args:
            analysis_type: Type of analysis ('VBM', 'DBM', 'SBM')
            correction_method: Multiple comparison correction ('fdr', 'bonferroni', 'cluster')
            alpha: Significance threshold
            mask_threshold: Threshold for brain mask (proportion of mean)
            smoothing_fwhm: Optional additional smoothing
        """
        self.analysis_type = analysis_type
        self.correction_method = correction_method
        self.alpha = alpha
        self.mask_threshold = mask_threshold
        self.smoothing_fwhm = smoothing_fwhm

    def run_two_sample_test(
        self,
        group1_files: Sequence[Path],
        group2_files: Sequence[Path],
        covariates: Optional[pd.DataFrame] = None,
        output_dir: Optional[Path] = None,
        mask_file: Optional[Path] = None,
    ) -> StatisticalResult:
        """Run two-sample t-test between groups.

        Args:
            group1_files: Image files for group 1 (e.g., controls)
            group2_files: Image files for group 2 (e.g., patients)
            covariates: DataFrame with covariates (columns: 'subject_id', covariate columns)
            output_dir: Output directory for results
            mask_file: Optional brain mask

        Returns:
            StatisticalResult with statistics and file paths
        """
        if not HAS_NILEARN:
            return self._run_scipy_ttest(group1_files, group2_files, output_dir)

        output_dir = Path(output_dir) if output_dir else Path("./stats")
        output_dir.mkdir(parents=True, exist_ok=True)

        n1, n2 = len(group1_files), len(group2_files)
        logger.info(f"Running {self.analysis_type} comparison: {n1} vs {n2} subjects")

        # Create design matrix
        n_total = n1 + n2
        group = np.concatenate([np.ones(n1), -np.ones(n2)])

        design_matrix = pd.DataFrame({"group": group, "intercept": np.ones(n_total)})

        # Add covariates if provided
        if covariates is not None and len(covariates) == n_total:
            for col in covariates.columns:
                if col != "subject_id":
                    design_matrix[col] = covariates[col].values

        # Load all images
        all_files = list(group1_files) + list(group2_files)

        # Create masker
        if mask_file:
            mask = load_img(mask_file)
        else:
            # Create mask from data
            all_imgs = concat_imgs([str(f) for f in all_files])
            mean_img = math_img("np.mean(img, axis=-1)", img=all_imgs)
            mask = math_img(f"img > {self.mask_threshold} * np.mean(img[img > 0])", img=mean_img)

        masker = NiftiMasker(
            mask_img=mask,
            smoothing_fwhm=self.smoothing_fwhm,
            standardize=True,
        )

        # Fit second level model
        model = SecondLevelModel(mask_img=mask, smoothing_fwhm=self.smoothing_fwhm)
        model.fit([str(f) for f in all_files], design_matrix=design_matrix)

        # Compute contrasts
        t_map = model.compute_contrast("group", output_type="stat")
        p_map = model.compute_contrast("group", output_type="p_value")

        # Save maps
        t_map_file = output_dir / f"t_map_{self.analysis_type}.nii.gz"
        p_map_file = output_dir / f"p_map_{self.analysis_type}.nii.gz"

        nib.save(t_map, t_map_file)
        nib.save(p_map, p_map_file)

        # Apply multiple comparison correction
        corrected_p_map, n_significant, n_clusters = self._apply_correction(
            p_map, mask, output_dir
        )

        # Get peak statistics
        t_data = np.asarray(t_map.dataobj)
        mask_data = np.asarray(mask.dataobj) > 0

        if np.any(mask_data):
            peak_idx = np.unravel_index(
                np.argmax(np.abs(t_data[mask_data])), t_data[mask_data].shape
            )
            # This is simplified - proper peak coord extraction would use the actual index
            peak_t = float(np.max(np.abs(t_data)))
            peak_coords = (0.0, 0.0, 0.0)  # Would need affine transform for MNI coords
        else:
            peak_t = 0.0
            peak_coords = (0.0, 0.0, 0.0)

        # Create result
        result = StatisticalResult(
            analysis_type=self.analysis_type,
            contrast_name="Group1 > Group2",
            n_group1=n1,
            n_group2=n2,
            t_map_file=t_map_file,
            p_map_file=p_map_file,
            corrected_p_map_file=output_dir / f"corrected_p_map_{self.analysis_type}.nii.gz",
            peak_t=peak_t,
            peak_coords=peak_coords,
            n_significant_voxels=n_significant,
            significant_clusters=n_clusters,
            correction_method=self.correction_method,
            alpha=self.alpha,
        )

        logger.info(f"Analysis complete: {n_significant} significant voxels in {n_clusters} clusters")
        return result

    def _run_scipy_ttest(
        self,
        group1_files: Sequence[Path],
        group2_files: Sequence[Path],
        output_dir: Optional[Path],
    ) -> StatisticalResult:
        """Fallback t-test using scipy when nilearn is not available."""
        output_dir = Path(output_dir) if output_dir else Path("./stats")
        output_dir.mkdir(parents=True, exist_ok=True)

        # Load all images
        group1_data = []
        for f in group1_files:
            img = nib.load(f)
            group1_data.append(np.asarray(img.dataobj))
        group1_stack = np.stack(group1_data, axis=-1)

        group2_data = []
        for f in group2_files:
            img = nib.load(f)
            group2_data.append(np.asarray(img.dataobj))
        group2_stack = np.stack(group2_data, axis=-1)

        # Perform t-test at each voxel
        t_vals, p_vals = stats.ttest_ind(group1_stack, group2_stack, axis=-1)

        # Create brain mask
        ref_img = nib.load(group1_files[0])
        mean_data = np.mean(group1_stack, axis=-1)
        mask = mean_data > 0.1 * np.mean(mean_data[mean_data > 0])

        # Apply mask to t and p values
        t_vals[~mask] = 0
        p_vals[~mask] = 1

        # Save t-map
        t_map_file = output_dir / f"t_map_{self.analysis_type}.nii.gz"
        t_img = nib.Nifti1Image(t_vals.astype(np.float32), ref_img.affine, ref_img.header)
        nib.save(t_img, t_map_file)

        # Save p-map
        p_map_file = output_dir / f"p_map_{self.analysis_type}.nii.gz"
        p_img = nib.Nifti1Image(p_vals.astype(np.float32), ref_img.affine, ref_img.header)
        nib.save(p_img, p_map_file)

        # FDR correction
        p_flat = p_vals[mask].flatten()
        if HAS_STATSMODELS and len(p_flat) > 0:
            _, p_corrected, _, _ = multipletests(p_flat, alpha=self.alpha, method="fdr_bh")
            n_significant = int(np.sum(p_corrected < self.alpha))
        else:
            n_significant = int(np.sum(p_flat < self.alpha))

        return StatisticalResult(
            analysis_type=self.analysis_type,
            contrast_name="Group1 > Group2",
            n_group1=len(group1_files),
            n_group2=len(group2_files),
            t_map_file=t_map_file,
            p_map_file=p_map_file,
            peak_t=float(np.max(np.abs(t_vals))),
            n_significant_voxels=n_significant,
            correction_method=self.correction_method,
            alpha=self.alpha,
        )

    def _apply_correction(
        self,
        p_map,
        mask,
        output_dir: Path,
    ) -> tuple[Optional[Path], int, int]:
        """Apply multiple comparison correction.

        Returns:
            Tuple of (corrected p-map path, n_significant, n_clusters)
        """
        p_data = np.asarray(p_map.dataobj)
        mask_data = np.asarray(mask.dataobj) > 0

        p_masked = p_data[mask_data].flatten()

        if self.correction_method == "fdr" and HAS_STATSMODELS:
            _, p_corrected, _, _ = multipletests(p_masked, alpha=self.alpha, method="fdr_bh")
            n_significant = int(np.sum(p_corrected < self.alpha))

            # Create corrected p-map
            corrected_data = np.ones_like(p_data)
            corrected_data[mask_data] = p_corrected

        elif self.correction_method == "bonferroni":
            p_corrected = np.minimum(p_masked * len(p_masked), 1.0)
            n_significant = int(np.sum(p_corrected < self.alpha))

            corrected_data = np.ones_like(p_data)
            corrected_data[mask_data] = p_corrected

        else:
            # No correction or unknown method
            n_significant = int(np.sum(p_masked < self.alpha))
            corrected_data = p_data

        # Count clusters
        sig_mask = (corrected_data < self.alpha) & mask_data
        labeled, n_clusters = ndimage_label(sig_mask)

        # Save corrected p-map
        corrected_file = output_dir / f"corrected_p_map_{self.analysis_type}.nii.gz"
        corrected_img = nib.Nifti1Image(corrected_data.astype(np.float32), p_map.affine, p_map.header)
        nib.save(corrected_img, corrected_file)

        return corrected_file, n_significant, n_clusters

    def plot_results(
        self,
        result: StatisticalResult,
        output_dir: Path,
        threshold: float = 3.0,
    ) -> list[Path]:
        """Create visualization of statistical results.

        Args:
            result: StatisticalResult from analysis
            output_dir: Output directory for figures
            threshold: T-value threshold for display

        Returns:
            List of output figure paths
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        figures = []

        if not HAS_NILEARN or result.t_map_file is None:
            return figures

        # Glass brain view
        try:
            fig_path = output_dir / f"glass_brain_{result.analysis_type}.png"
            plotting.plot_glass_brain(
                str(result.t_map_file),
                threshold=threshold,
                display_mode="ortho",
                colorbar=True,
                title=f"{result.analysis_type}: {result.contrast_name}",
                output_file=str(fig_path),
            )
            figures.append(fig_path)
        except Exception as e:
            logger.warning(f"Failed to create glass brain plot: {e}")

        # Statistical map on template
        try:
            fig_path = output_dir / f"stat_map_{result.analysis_type}.png"
            plotting.plot_stat_map(
                str(result.t_map_file),
                threshold=threshold,
                display_mode="z",
                cut_coords=5,
                colorbar=True,
                title=f"{result.analysis_type}: T-statistics",
                output_file=str(fig_path),
            )
            figures.append(fig_path)
        except Exception as e:
            logger.warning(f"Failed to create stat map plot: {e}")

        return figures


def load_covariates(
    control_file: Path,
    patient_file: Path,
    columns: Sequence[str] = ("Age", "Sex", "TIV_mm3"),
) -> pd.DataFrame:
    """Load and combine covariate files.

    Args:
        control_file: CSV file with control subject covariates
        patient_file: CSV file with patient covariates
        columns: Columns to include

    Returns:
        Combined DataFrame with group indicator
    """
    control_df = pd.read_csv(control_file)
    patient_df = pd.read_csv(patient_file)

    control_df["group"] = "control"
    patient_df["group"] = "patient"

    combined = pd.concat([control_df, patient_df], ignore_index=True)

    # Select columns
    keep_cols = ["subject_id", "group"] + [c for c in columns if c in combined.columns]
    return combined[keep_cols]


def run_vbm_analysis(
    control_dir: Path,
    patient_dir: Path,
    output_dir: Path,
    input_pattern: str = "mri/smwp1Anat.nii",
    covariates: Optional[pd.DataFrame] = None,
) -> StatisticalResult:
    """Run VBM (Voxel-Based Morphometry) analysis.

    Args:
        control_dir: Directory with control subjects
        patient_dir: Directory with patient subjects
        output_dir: Output directory
        input_pattern: Relative path to smoothed modulated GM images
        covariates: Optional covariates DataFrame

    Returns:
        StatisticalResult from the analysis
    """
    control_dir = Path(control_dir)
    patient_dir = Path(patient_dir)

    # Collect files
    control_files = sorted(
        [d / input_pattern for d in control_dir.iterdir()
         if d.is_dir() and (d / input_pattern).exists()]
    )
    patient_files = sorted(
        [d / input_pattern for d in patient_dir.iterdir()
         if d.is_dir() and (d / input_pattern).exists()]
    )

    comparison = GroupComparison(analysis_type="VBM")
    return comparison.run_two_sample_test(
        control_files, patient_files, covariates, output_dir
    )


def run_dbm_analysis(
    control_dir: Path,
    patient_dir: Path,
    output_dir: Path,
    input_pattern: str = "mri/swj_Anat.nii",
    covariates: Optional[pd.DataFrame] = None,
) -> StatisticalResult:
    """Run DBM (Deformation-Based Morphometry) analysis.

    Args:
        control_dir: Directory with control subjects
        patient_dir: Directory with patient subjects
        output_dir: Output directory
        input_pattern: Relative path to smoothed Jacobian images
        covariates: Optional covariates DataFrame

    Returns:
        StatisticalResult from the analysis
    """
    control_dir = Path(control_dir)
    patient_dir = Path(patient_dir)

    # Collect files
    control_files = sorted(
        [d / input_pattern for d in control_dir.iterdir()
         if d.is_dir() and (d / input_pattern).exists()]
    )
    patient_files = sorted(
        [d / input_pattern for d in patient_dir.iterdir()
         if d.is_dir() and (d / input_pattern).exists()]
    )

    comparison = GroupComparison(analysis_type="DBM")
    return comparison.run_two_sample_test(
        control_files, patient_files, covariates, output_dir
    )
