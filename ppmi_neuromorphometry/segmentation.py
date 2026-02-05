"""Brain segmentation using FastSurfer.

FastSurfer is a fast, deep learning-based neuroimaging pipeline that provides:
- Whole brain segmentation (~1 minute vs ~8 hours for FreeSurfer)
- Cortical surface reconstruction
- Subcortical and cortical parcellation
- Compatible with FreeSurfer outputs

Reference: Henschel et al., NeuroImage 2020
https://github.com/Deep-MI/FastSurfer
"""

import logging
import os
import shutil
import subprocess
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import nibabel as nib
import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class SegmentationResult:
    """Results from FastSurfer segmentation."""

    subject_id: str
    output_dir: Path

    # Segmentation outputs
    aseg_file: Optional[Path] = None  # Automatic subcortical segmentation
    aparc_file: Optional[Path] = None  # Cortical parcellation
    brain_mask: Optional[Path] = None  # Brain extraction mask

    # Surface outputs (if computed)
    lh_white: Optional[Path] = None
    rh_white: Optional[Path] = None
    lh_pial: Optional[Path] = None
    rh_pial: Optional[Path] = None
    lh_thickness: Optional[Path] = None
    rh_thickness: Optional[Path] = None

    # Statistics
    stats_file: Optional[Path] = None

    success: bool = False
    error_message: Optional[str] = None


class FastSurferSegmentation:
    """Brain segmentation using FastSurfer deep learning pipeline.

    FastSurfer provides GPU-accelerated brain segmentation that is:
    - 50-100x faster than FreeSurfer
    - Compatible with FreeSurfer output formats
    - Suitable for large-scale neuroimaging studies
    """

    def __init__(
        self,
        fastsurfer_home: Optional[Path] = None,
        device: str = "cuda",
        threads: int = 4,
        compute_surfaces: bool = True,
        atlas: str = "DKTatlas",
        batch_size: int = 1,
    ):
        """Initialize FastSurfer segmentation.

        Args:
            fastsurfer_home: Path to FastSurfer installation
            device: Compute device ('cuda', 'cpu', 'mps')
            threads: Number of CPU threads
            compute_surfaces: Whether to compute cortical surfaces
            atlas: Parcellation atlas ('DKTatlas', 'Destrieux')
            batch_size: Batch size for GPU processing
        """
        self.fastsurfer_home = fastsurfer_home or self._find_fastsurfer()
        self.device = device
        self.threads = threads
        self.compute_surfaces = compute_surfaces
        self.atlas = atlas
        self.batch_size = batch_size

        self._validate_installation()

    def _find_fastsurfer(self) -> Path:
        """Find FastSurfer installation."""
        # Check environment variable
        env_path = os.environ.get("FASTSURFER_HOME")
        if env_path:
            return Path(env_path)

        # Check common locations
        common_paths = [
            Path("/opt/FastSurfer"),
            Path.home() / "FastSurfer",
            Path("/usr/local/FastSurfer"),
        ]
        for path in common_paths:
            if path.exists():
                return path

        # Check if run_fastsurfer.sh is in PATH
        if shutil.which("run_fastsurfer.sh"):
            return Path(shutil.which("run_fastsurfer.sh")).parent

        raise RuntimeError(
            "FastSurfer not found. Please install it or set FASTSURFER_HOME:\n"
            "  git clone https://github.com/Deep-MI/FastSurfer.git\n"
            "  export FASTSURFER_HOME=/path/to/FastSurfer"
        )

    def _validate_installation(self) -> None:
        """Validate FastSurfer installation."""
        run_script = self.fastsurfer_home / "run_fastsurfer.sh"
        if not run_script.exists():
            # Try Docker/Singularity mode
            if shutil.which("fastsurfer"):
                logger.info("Using FastSurfer via container")
                return
            raise RuntimeError(f"FastSurfer script not found: {run_script}")

    def segment_subject(
        self,
        input_file: Path,
        output_dir: Path,
        subject_id: Optional[str] = None,
    ) -> SegmentationResult:
        """Run FastSurfer segmentation on a single subject.

        Args:
            input_file: Input T1-weighted NIfTI file
            output_dir: Output directory for results
            subject_id: Subject identifier (default: filename without extension)

        Returns:
            SegmentationResult with paths to output files
        """
        input_file = Path(input_file)
        output_dir = Path(output_dir)
        subject_id = subject_id or input_file.stem.replace(".nii", "")

        result = SegmentationResult(
            subject_id=subject_id,
            output_dir=output_dir / subject_id,
        )

        # Build FastSurfer command
        cmd = self._build_command(input_file, output_dir, subject_id)

        logger.info(f"Running FastSurfer on {subject_id}")
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=3600,  # 1 hour timeout
            )

            if proc.returncode != 0:
                result.error_message = proc.stderr
                logger.error(f"FastSurfer failed for {subject_id}: {proc.stderr}")
                return result

            # Collect output files
            result = self._collect_outputs(result)
            result.success = True
            logger.info(f"Completed segmentation for {subject_id}")

        except subprocess.TimeoutExpired:
            result.error_message = "Segmentation timed out after 1 hour"
            logger.error(f"FastSurfer timed out for {subject_id}")
        except Exception as e:
            result.error_message = str(e)
            logger.error(f"FastSurfer error for {subject_id}: {e}")

        return result

    def _build_command(
        self,
        input_file: Path,
        output_dir: Path,
        subject_id: str,
    ) -> list[str]:
        """Build FastSurfer command line."""
        run_script = self.fastsurfer_home / "run_fastsurfer.sh"

        cmd = [
            str(run_script),
            "--t1",
            str(input_file),
            "--sd",
            str(output_dir),
            "--sid",
            subject_id,
            "--threads",
            str(self.threads),
            "--parallel",
        ]

        # Device selection
        if self.device == "cuda":
            cmd.extend(["--device", "cuda"])
        elif self.device == "cpu":
            cmd.extend(["--device", "cpu"])
        elif self.device == "mps":
            cmd.extend(["--device", "mps"])

        # Surface computation
        if not self.compute_surfaces:
            cmd.append("--seg_only")

        # Atlas selection
        if self.atlas:
            cmd.extend(["--atlas", self.atlas])

        return cmd

    def _collect_outputs(self, result: SegmentationResult) -> SegmentationResult:
        """Collect paths to output files."""
        subj_dir = result.output_dir

        # Main segmentation
        aseg = subj_dir / "mri" / "aseg.mgz"
        if aseg.exists():
            result.aseg_file = aseg

        aparc = subj_dir / "mri" / "aparc.DKTatlas+aseg.deep.mgz"
        if aparc.exists():
            result.aparc_file = aparc

        # Brain mask
        brain = subj_dir / "mri" / "brain.mgz"
        if brain.exists():
            result.brain_mask = brain

        # Surfaces
        if self.compute_surfaces:
            surf_dir = subj_dir / "surf"
            if surf_dir.exists():
                result.lh_white = surf_dir / "lh.white" if (surf_dir / "lh.white").exists() else None
                result.rh_white = surf_dir / "rh.white" if (surf_dir / "rh.white").exists() else None
                result.lh_pial = surf_dir / "lh.pial" if (surf_dir / "lh.pial").exists() else None
                result.rh_pial = surf_dir / "rh.pial" if (surf_dir / "rh.pial").exists() else None
                result.lh_thickness = (
                    surf_dir / "lh.thickness" if (surf_dir / "lh.thickness").exists() else None
                )
                result.rh_thickness = (
                    surf_dir / "rh.thickness" if (surf_dir / "rh.thickness").exists() else None
                )

        # Statistics
        stats = subj_dir / "stats" / "aseg.stats"
        if stats.exists():
            result.stats_file = stats

        return result

    def segment_batch(
        self,
        subjects_dir: Path,
        output_dir: Path,
        input_filename: str = "Anat.nii",
        n_jobs: int = 1,
        skip_existing: bool = True,
    ) -> dict[str, SegmentationResult]:
        """Run FastSurfer on multiple subjects.

        Args:
            subjects_dir: Directory containing subject folders
            output_dir: Output directory for all results
            input_filename: Name of input file in each subject folder
            n_jobs: Number of parallel jobs
            skip_existing: Skip subjects with existing segmentation

        Returns:
            Dictionary mapping subject IDs to SegmentationResults
        """
        subjects_dir = Path(subjects_dir)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Collect subjects to process
        subjects = []
        for subj_dir in sorted(subjects_dir.iterdir()):
            if not subj_dir.is_dir() or subj_dir.name.startswith("."):
                continue

            input_file = subj_dir / input_filename
            if not input_file.exists():
                logger.warning(f"Input file not found: {input_file}")
                continue

            subject_id = subj_dir.name
            subj_output = output_dir / subject_id

            if skip_existing and (subj_output / "mri" / "aseg.mgz").exists():
                logger.info(f"Skipping {subject_id}: already processed")
                continue

            subjects.append((input_file, subject_id))

        logger.info(f"Processing {len(subjects)} subjects")

        # Process subjects
        results = {}

        if n_jobs == 1:
            for input_file, subject_id in subjects:
                result = self.segment_subject(input_file, output_dir, subject_id)
                results[subject_id] = result
        else:
            with ProcessPoolExecutor(max_workers=n_jobs) as executor:
                futures = {
                    executor.submit(
                        self.segment_subject, input_file, output_dir, subject_id
                    ): subject_id
                    for input_file, subject_id in subjects
                }

                for future in as_completed(futures):
                    subject_id = futures[future]
                    try:
                        result = future.result()
                        results[subject_id] = result
                    except Exception as e:
                        logger.error(f"Failed to process {subject_id}: {e}")
                        results[subject_id] = SegmentationResult(
                            subject_id=subject_id,
                            output_dir=output_dir / subject_id,
                            error_message=str(e),
                        )

        # Report results
        n_success = sum(1 for r in results.values() if r.success)
        logger.info(f"Completed: {n_success}/{len(results)} successful")

        return results


def extract_tissue_masks(
    aseg_file: Path,
    output_dir: Path,
) -> dict[str, Path]:
    """Extract tissue probability maps from FastSurfer segmentation.

    This converts FastSurfer's discrete segmentation labels to
    tissue probability maps similar to CAT12's p1/p2/p3 outputs.

    Args:
        aseg_file: Path to aseg.mgz or aparc+aseg.mgz
        output_dir: Output directory for tissue maps

    Returns:
        Dictionary with paths to GM, WM, and CSF probability maps
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load segmentation
    img = nib.load(aseg_file)
    seg_data = np.asarray(img.dataobj)

    # FreeSurfer/FastSurfer label definitions
    # Gray matter labels (cortical and subcortical)
    gm_labels = [
        # Cortical GM
        *range(1000, 1036),
        *range(2000, 2036),
        # Subcortical GM
        10,
        11,
        12,
        13,
        17,
        18,
        26,
        49,
        50,
        51,
        52,
        53,
        54,
        58,
    ]

    # White matter labels
    wm_labels = [
        2,
        41,  # Cerebral WM
        7,
        46,  # Cerebellar WM
        251,
        252,
        253,
        254,
        255,  # CC
        *range(3000, 3036),
        *range(4000, 4036),  # WM parcellation
    ]

    # CSF labels
    csf_labels = [4, 5, 14, 15, 24, 43, 44]

    # Create binary masks
    gm_mask = np.isin(seg_data, gm_labels).astype(np.float32)
    wm_mask = np.isin(seg_data, wm_labels).astype(np.float32)
    csf_mask = np.isin(seg_data, csf_labels).astype(np.float32)

    # Save tissue maps
    affine = img.affine
    header = img.header

    outputs = {}

    for name, data in [("gm", gm_mask), ("wm", wm_mask), ("csf", csf_mask)]:
        out_file = output_dir / f"p{['1', '2', '3'][['gm', 'wm', 'csf'].index(name)]}_{aseg_file.stem}.nii.gz"
        out_img = nib.Nifti1Image(data, affine, header)
        nib.save(out_img, out_file)
        outputs[name] = out_file

    return outputs
