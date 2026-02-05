"""Quality control visualization for neuroimaging data.

Provides tools for visual inspection and automated QC metrics:
- Montage views of multiple subjects
- Segmentation overlay visualization
- Homogeneity checks across subjects
- Automated QC metrics
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import matplotlib.pyplot as plt
import nibabel as nib
import numpy as np
from matplotlib.backends.backend_pdf import PdfPages
from scipy import stats
from scipy.spatial.distance import pdist, squareform

logger = logging.getLogger(__name__)


@dataclass
class QCMetrics:
    """Quality control metrics for a subject."""

    subject_id: str
    # Image quality metrics
    snr: float  # Signal-to-noise ratio
    cnr: float  # Contrast-to-noise ratio
    entropy: float  # Image entropy
    # Homogeneity metrics
    correlation_mean: float  # Mean correlation with other subjects
    correlation_std: float  # Std of correlations
    outlier_score: float  # Z-score for outlier detection
    # Status
    qc_passed: bool = True
    qc_notes: str = ""


class QualityControl:
    """Quality control tools for neuroimaging data."""

    def __init__(
        self,
        output_dir: Path,
        slice_axis: int = 2,  # 0=sagittal, 1=coronal, 2=axial
        slice_position: float = 0.5,  # Relative position (0-1)
    ):
        """Initialize QC tools.

        Args:
            output_dir: Directory for QC outputs
            slice_axis: Axis for slice display
            slice_position: Relative position along axis
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.slice_axis = slice_axis
        self.slice_position = slice_position

    def create_montage(
        self,
        image_files: Sequence[Path],
        output_file: Optional[Path] = None,
        ncols: int = 8,
        title: str = "Quality Control Montage",
    ) -> Path:
        """Create a montage of slices from multiple subjects.

        Args:
            image_files: List of NIfTI files to display
            output_file: Output image path
            ncols: Number of columns in montage
            title: Figure title

        Returns:
            Path to output montage image
        """
        if output_file is None:
            output_file = self.output_dir / "qc_montage.png"

        n_subjects = len(image_files)
        nrows = (n_subjects + ncols - 1) // ncols

        fig, axes = plt.subplots(nrows, ncols, figsize=(ncols * 2, nrows * 2))
        axes = np.atleast_2d(axes)

        for idx, img_file in enumerate(image_files):
            row, col = idx // ncols, idx % ncols
            ax = axes[row, col]

            try:
                img = nib.load(img_file)
                data = np.asarray(img.dataobj)

                # Get slice at specified position
                slice_idx = int(data.shape[self.slice_axis] * self.slice_position)

                if self.slice_axis == 0:
                    slice_data = data[slice_idx, :, :]
                elif self.slice_axis == 1:
                    slice_data = data[:, slice_idx, :]
                else:
                    slice_data = data[:, :, slice_idx]

                # Display slice
                ax.imshow(
                    np.rot90(slice_data),
                    cmap="gray",
                    aspect="equal",
                )
                ax.set_title(Path(img_file).parent.name, fontsize=6)
            except Exception as e:
                ax.text(0.5, 0.5, "Error", ha="center", va="center", transform=ax.transAxes)
                logger.warning(f"Failed to load {img_file}: {e}")

            ax.axis("off")

        # Hide empty axes
        for idx in range(n_subjects, nrows * ncols):
            row, col = idx // ncols, idx % ncols
            axes[row, col].axis("off")

        fig.suptitle(title, fontsize=12)
        plt.tight_layout()
        plt.savefig(output_file, dpi=150, bbox_inches="tight")
        plt.close(fig)

        logger.info(f"Created montage: {output_file}")
        return output_file

    def create_segmentation_overlay(
        self,
        t1_file: Path,
        seg_file: Path,
        output_file: Optional[Path] = None,
        slices: Sequence[float] = (0.3, 0.5, 0.7),
    ) -> Path:
        """Create overlay of segmentation on T1 image.

        Args:
            t1_file: T1-weighted image
            seg_file: Segmentation file
            output_file: Output image path
            slices: Relative slice positions to display

        Returns:
            Path to output image
        """
        if output_file is None:
            output_file = self.output_dir / f"seg_overlay_{Path(t1_file).parent.name}.png"

        t1_img = nib.load(t1_file)
        seg_img = nib.load(seg_file)

        t1_data = np.asarray(t1_img.dataobj)
        seg_data = np.asarray(seg_img.dataobj)

        fig, axes = plt.subplots(3, len(slices), figsize=(len(slices) * 3, 9))

        for col, rel_pos in enumerate(slices):
            for row, axis in enumerate([0, 1, 2]):  # Sagittal, Coronal, Axial
                ax = axes[row, col]
                slice_idx = int(t1_data.shape[axis] * rel_pos)

                if axis == 0:
                    t1_slice = t1_data[slice_idx, :, :]
                    seg_slice = seg_data[slice_idx, :, :]
                elif axis == 1:
                    t1_slice = t1_data[:, slice_idx, :]
                    seg_slice = seg_data[:, slice_idx, :]
                else:
                    t1_slice = t1_data[:, :, slice_idx]
                    seg_slice = seg_data[:, :, slice_idx]

                # Display T1 with segmentation overlay
                ax.imshow(np.rot90(t1_slice), cmap="gray")
                ax.imshow(
                    np.rot90(seg_slice),
                    cmap="nipy_spectral",
                    alpha=0.3 * (seg_slice > 0).astype(float),
                )
                ax.axis("off")

                if col == 0:
                    ax.set_ylabel(["Sagittal", "Coronal", "Axial"][row])

        plt.tight_layout()
        plt.savefig(output_file, dpi=150, bbox_inches="tight")
        plt.close(fig)

        logger.info(f"Created segmentation overlay: {output_file}")
        return output_file

    def compute_qc_metrics(
        self,
        image_file: Path,
        mask_file: Optional[Path] = None,
    ) -> QCMetrics:
        """Compute QC metrics for a single image.

        Args:
            image_file: Input NIfTI file
            mask_file: Optional brain mask

        Returns:
            QCMetrics for the image
        """
        subject_id = Path(image_file).parent.name

        img = nib.load(image_file)
        data = np.asarray(img.dataobj).astype(np.float32)

        if mask_file and Path(mask_file).exists():
            mask = np.asarray(nib.load(mask_file).dataobj) > 0
        else:
            # Simple threshold-based mask
            mask = data > np.percentile(data, 10)

        brain_data = data[mask]
        background_data = data[~mask & (data > 0)]

        # SNR: mean signal / std of background
        if len(background_data) > 0 and np.std(background_data) > 0:
            snr = np.mean(brain_data) / np.std(background_data)
        else:
            snr = 0.0

        # CNR: (mean GM - mean WM) / std background
        # Approximate GM/WM by intensity percentiles
        gm_approx = brain_data[(brain_data > np.percentile(brain_data, 30)) &
                               (brain_data < np.percentile(brain_data, 70))]
        wm_approx = brain_data[brain_data > np.percentile(brain_data, 80)]
        if len(background_data) > 0 and np.std(background_data) > 0:
            cnr = (np.mean(wm_approx) - np.mean(gm_approx)) / np.std(background_data)
        else:
            cnr = 0.0

        # Entropy
        hist, _ = np.histogram(brain_data, bins=256)
        hist = hist / hist.sum()
        hist = hist[hist > 0]
        entropy = -np.sum(hist * np.log2(hist))

        return QCMetrics(
            subject_id=subject_id,
            snr=float(snr),
            cnr=float(cnr),
            entropy=float(entropy),
            correlation_mean=0.0,  # Computed in batch
            correlation_std=0.0,
            outlier_score=0.0,
        )

    def check_homogeneity(
        self,
        image_files: Sequence[Path],
        output_file: Optional[Path] = None,
        outlier_threshold: float = 3.0,
    ) -> tuple[list[QCMetrics], Path]:
        """Check homogeneity across subjects and detect outliers.

        Args:
            image_files: List of image files to check
            output_file: Output plot path
            outlier_threshold: Z-score threshold for outlier detection

        Returns:
            Tuple of (list of QC metrics, path to plot)
        """
        if output_file is None:
            output_file = self.output_dir / "homogeneity_check.png"

        # Load all images and compute mean brain
        data_list = []
        subject_ids = []

        for img_file in image_files:
            try:
                img = nib.load(img_file)
                data = np.asarray(img.dataobj).astype(np.float32)

                # Normalize each image
                data = (data - np.mean(data)) / (np.std(data) + 1e-8)

                data_list.append(data.flatten())
                subject_ids.append(Path(img_file).parent.name)
            except Exception as e:
                logger.warning(f"Failed to load {img_file}: {e}")

        if len(data_list) < 2:
            logger.warning("Not enough images for homogeneity check")
            return [], output_file

        # Stack into matrix
        data_matrix = np.vstack(data_list)

        # Compute correlation matrix
        corr_matrix = np.corrcoef(data_matrix)

        # Compute mean correlation for each subject (excluding self)
        mean_corrs = []
        for i in range(len(subject_ids)):
            other_corrs = [corr_matrix[i, j] for j in range(len(subject_ids)) if j != i]
            mean_corrs.append(np.mean(other_corrs))

        mean_corrs = np.array(mean_corrs)
        z_scores = stats.zscore(mean_corrs)

        # Create QC metrics
        qc_metrics = []
        for i, subject_id in enumerate(subject_ids):
            other_corrs = [corr_matrix[i, j] for j in range(len(subject_ids)) if j != i]
            is_outlier = abs(z_scores[i]) > outlier_threshold

            qc = QCMetrics(
                subject_id=subject_id,
                snr=0.0,  # Not computed here
                cnr=0.0,
                entropy=0.0,
                correlation_mean=float(mean_corrs[i]),
                correlation_std=float(np.std(other_corrs)),
                outlier_score=float(z_scores[i]),
                qc_passed=not is_outlier,
                qc_notes="Potential outlier" if is_outlier else "",
            )
            qc_metrics.append(qc)

        # Create visualization
        fig, axes = plt.subplots(1, 2, figsize=(14, 6))

        # Correlation matrix
        im = axes[0].imshow(corr_matrix, cmap="RdYlBu_r", vmin=-1, vmax=1)
        axes[0].set_title("Subject Correlation Matrix")
        axes[0].set_xlabel("Subject")
        axes[0].set_ylabel("Subject")
        plt.colorbar(im, ax=axes[0], label="Correlation")

        # Mean correlation distribution
        colors = ["red" if abs(z) > outlier_threshold else "blue" for z in z_scores]
        axes[1].bar(range(len(mean_corrs)), mean_corrs, color=colors)
        axes[1].axhline(np.mean(mean_corrs), color="green", linestyle="--", label="Mean")
        axes[1].axhline(
            np.mean(mean_corrs) - outlier_threshold * np.std(mean_corrs),
            color="red",
            linestyle=":",
            label=f"-{outlier_threshold}SD",
        )
        axes[1].set_xlabel("Subject Index")
        axes[1].set_ylabel("Mean Correlation")
        axes[1].set_title("Mean Correlation per Subject")
        axes[1].legend()

        plt.tight_layout()
        plt.savefig(output_file, dpi=150, bbox_inches="tight")
        plt.close(fig)

        # Log outliers
        outliers = [qc for qc in qc_metrics if not qc.qc_passed]
        if outliers:
            logger.warning(f"Potential outliers detected: {[o.subject_id for o in outliers]}")

        logger.info(f"Created homogeneity check: {output_file}")
        return qc_metrics, output_file

    def generate_qc_report(
        self,
        subjects_dir: Path,
        input_pattern: str = "mri/mwp1Anat.nii",
        output_file: Optional[Path] = None,
    ) -> Path:
        """Generate comprehensive QC report for all subjects.

        Args:
            subjects_dir: Directory containing subject folders
            input_pattern: Relative path to images
            output_file: Output PDF path

        Returns:
            Path to QC report PDF
        """
        if output_file is None:
            output_file = self.output_dir / "qc_report.pdf"

        subjects_dir = Path(subjects_dir)

        # Collect image files
        image_files = []
        for subj_dir in sorted(subjects_dir.iterdir()):
            if not subj_dir.is_dir() or subj_dir.name.startswith("."):
                continue
            img_file = subj_dir / input_pattern
            if img_file.exists():
                image_files.append(img_file)

        if not image_files:
            logger.warning("No images found for QC report")
            return output_file

        with PdfPages(output_file) as pdf:
            # Page 1: Montage
            montage_file = self.create_montage(
                image_files,
                output_file=self.output_dir / "temp_montage.png",
                title=f"QC Montage ({len(image_files)} subjects)",
            )
            fig = plt.figure(figsize=(16, 12))
            img = plt.imread(montage_file)
            plt.imshow(img)
            plt.axis("off")
            pdf.savefig(fig, bbox_inches="tight")
            plt.close(fig)

            # Page 2: Homogeneity check
            qc_metrics, homog_file = self.check_homogeneity(
                image_files,
                output_file=self.output_dir / "temp_homogeneity.png",
            )
            fig = plt.figure(figsize=(14, 6))
            img = plt.imread(homog_file)
            plt.imshow(img)
            plt.axis("off")
            pdf.savefig(fig, bbox_inches="tight")
            plt.close(fig)

            # Page 3: QC metrics table
            fig, ax = plt.subplots(figsize=(12, 8))
            ax.axis("off")

            if qc_metrics:
                table_data = [
                    [
                        qc.subject_id[:15],
                        f"{qc.correlation_mean:.3f}",
                        f"{qc.outlier_score:.2f}",
                        "PASS" if qc.qc_passed else "FAIL",
                    ]
                    for qc in qc_metrics[:30]  # First 30 subjects
                ]
                table = ax.table(
                    cellText=table_data,
                    colLabels=["Subject", "Mean Corr", "Z-Score", "Status"],
                    loc="center",
                    cellLoc="center",
                )
                table.auto_set_font_size(False)
                table.set_fontsize(8)
                table.scale(1.2, 1.5)

                # Color cells by status
                for i, qc in enumerate(qc_metrics[:30]):
                    if not qc.qc_passed:
                        for j in range(4):
                            table[(i + 1, j)].set_facecolor("#ffcccc")

            ax.set_title("QC Metrics Summary", fontsize=14, fontweight="bold")
            pdf.savefig(fig, bbox_inches="tight")
            plt.close(fig)

        logger.info(f"Generated QC report: {output_file}")
        return output_file


def quick_qc(
    subjects_dir: Path,
    input_pattern: str = "Anat.nii",
    output_dir: Optional[Path] = None,
) -> Path:
    """Quick quality control check.

    Args:
        subjects_dir: Directory containing subject folders
        input_pattern: Relative path to images
        output_dir: Output directory

    Returns:
        Path to QC montage
    """
    subjects_dir = Path(subjects_dir)
    output_dir = output_dir or subjects_dir / "qc"

    qc = QualityControl(output_dir=output_dir)

    # Collect images
    image_files = []
    for subj_dir in sorted(subjects_dir.iterdir()):
        if not subj_dir.is_dir() or subj_dir.name.startswith("."):
            continue
        img_file = subj_dir / input_pattern
        if img_file.exists():
            image_files.append(img_file)

    return qc.create_montage(image_files)
