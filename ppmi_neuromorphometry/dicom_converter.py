"""DICOM to NIfTI conversion using dcm2niix."""

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class DicomConverter:
    """Convert DICOM files to NIfTI format using dcm2niix.

    dcm2niix is the modern, actively maintained successor to dcm2nii,
    providing better DICOM compliance and metadata handling.
    """

    def __init__(
        self,
        output_filename: str = "Anat",
        compress: bool = False,
        merge_2d: bool = True,
        crop: bool = False,
        cleanup_dicom: bool = False,
    ):
        """Initialize the DICOM converter.

        Args:
            output_filename: Base name for output NIfTI files
            compress: Whether to gzip compress output (.nii.gz)
            merge_2d: Merge 2D slices from same series
            crop: Crop 3D images
            cleanup_dicom: Remove DICOM files after conversion
        """
        self.output_filename = output_filename
        self.compress = compress
        self.merge_2d = merge_2d
        self.crop = crop
        self.cleanup_dicom = cleanup_dicom

        # Verify dcm2niix is available
        self._check_dcm2niix()

    def _check_dcm2niix(self) -> None:
        """Check if dcm2niix is installed and accessible."""
        if shutil.which("dcm2niix") is None:
            raise RuntimeError(
                "dcm2niix not found. Please install it:\n"
                "  - conda install -c conda-forge dcm2niix\n"
                "  - apt-get install dcm2niix\n"
                "  - brew install dcm2niix"
            )

    def convert_subject(
        self,
        dicom_dir: Path,
        output_dir: Optional[Path] = None,
    ) -> Path:
        """Convert DICOM directory to NIfTI.

        Args:
            dicom_dir: Directory containing DICOM files
            output_dir: Output directory (defaults to same as dicom_dir)

        Returns:
            Path to the converted NIfTI file
        """
        dicom_dir = Path(dicom_dir)
        output_dir = output_dir or dicom_dir

        if not dicom_dir.exists():
            raise FileNotFoundError(f"DICOM directory not found: {dicom_dir}")

        output_dir.mkdir(parents=True, exist_ok=True)

        # Build dcm2niix command
        cmd = [
            "dcm2niix",
            "-f",
            self.output_filename,  # Output filename
            "-o",
            str(output_dir),  # Output directory
            "-z",
            "y" if self.compress else "n",  # Compress
            "-m",
            "y" if self.merge_2d else "n",  # Merge 2D
            "-x",
            "y" if self.crop else "n",  # Crop
            "-b",
            "y",  # Create BIDS sidecar JSON
            "-v",
            "0",  # Verbosity (0=quiet)
            str(dicom_dir),
        ]

        logger.info(f"Converting DICOM: {dicom_dir}")
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=True,
            )
            logger.debug(f"dcm2niix output: {result.stdout}")
        except subprocess.CalledProcessError as e:
            logger.error(f"dcm2niix failed: {e.stderr}")
            raise RuntimeError(f"DICOM conversion failed for {dicom_dir}") from e

        # Find the output file
        extension = ".nii.gz" if self.compress else ".nii"
        output_file = output_dir / f"{self.output_filename}{extension}"

        if not output_file.exists():
            # Sometimes dcm2niix adds suffixes, find the file
            nifti_files = list(output_dir.glob(f"{self.output_filename}*{extension}"))
            if nifti_files:
                # Pick the shortest name (original, not reconstructions)
                output_file = min(nifti_files, key=lambda p: len(p.name))
                # Rename to standard name
                final_output = output_dir / f"{self.output_filename}{extension}"
                if output_file != final_output:
                    output_file.rename(final_output)
                    output_file = final_output
            else:
                raise RuntimeError(f"No NIfTI file generated for {dicom_dir}")

        # Cleanup DICOM files if requested
        if self.cleanup_dicom:
            self._cleanup_dicoms(dicom_dir, output_dir)

        logger.info(f"Converted: {output_file}")
        return output_file

    def _cleanup_dicoms(self, dicom_dir: Path, output_dir: Path) -> None:
        """Remove DICOM files after successful conversion."""
        # Only remove if output_dir is within or same as dicom_dir
        try:
            dicom_dir.relative_to(output_dir)
            in_same_tree = True
        except ValueError:
            try:
                output_dir.relative_to(dicom_dir)
                in_same_tree = True
            except ValueError:
                in_same_tree = False

        if in_same_tree:
            for dcm_file in dicom_dir.rglob("*.dcm"):
                dcm_file.unlink()
            # Remove empty directories
            for subdir in sorted(dicom_dir.rglob("*"), reverse=True):
                if subdir.is_dir() and not any(subdir.iterdir()):
                    subdir.rmdir()
            logger.info(f"Cleaned up DICOM files in {dicom_dir}")

    def convert_batch(
        self,
        subjects_dir: Path,
        skip_existing: bool = True,
    ) -> dict[str, Path]:
        """Convert all subjects in a directory.

        Args:
            subjects_dir: Directory containing subject folders
            skip_existing: Skip subjects that already have NIfTI files

        Returns:
            Dictionary mapping subject IDs to output paths
        """
        subjects_dir = Path(subjects_dir)
        results = {}

        for subject_dir in sorted(subjects_dir.iterdir()):
            if not subject_dir.is_dir() or subject_dir.name.startswith("."):
                continue

            subject_id = subject_dir.name
            extension = ".nii.gz" if self.compress else ".nii"
            output_file = subject_dir / f"{self.output_filename}{extension}"

            if skip_existing and output_file.exists():
                logger.info(f"Skipping {subject_id}: NIfTI already exists")
                results[subject_id] = output_file
                continue

            # Look for DICOM files
            dicom_files = list(subject_dir.rglob("*.dcm"))
            if not dicom_files:
                logger.warning(f"No DICOM files found for {subject_id}")
                continue

            # Get the DICOM directory (parent of first DICOM file)
            dicom_subdir = dicom_files[0].parent

            try:
                output_path = self.convert_subject(dicom_subdir, subject_dir)
                results[subject_id] = output_path
            except Exception as e:
                logger.error(f"Failed to convert {subject_id}: {e}")

        return results


def convert_dicoms(
    input_path: Path,
    output_filename: str = "Anat",
    cleanup: bool = False,
) -> dict[str, Path]:
    """Convenience function to convert all DICOMs in a directory.

    Args:
        input_path: Directory containing subject folders with DICOMs
        output_filename: Base name for output files
        cleanup: Whether to remove DICOM files after conversion

    Returns:
        Dictionary mapping subject IDs to NIfTI paths
    """
    converter = DicomConverter(
        output_filename=output_filename,
        cleanup_dicom=cleanup,
    )
    return converter.convert_batch(input_path)
