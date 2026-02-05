"""Main neuromorphometry pipeline orchestration.

This module provides the main pipeline that coordinates all processing steps:
1. DICOM to NIfTI conversion (optional)
2. Brain segmentation with FastSurfer
3. Preprocessing with TorchIO
4. Quality control
5. Volume estimation
6. Surface processing
7. Statistical analysis

Replaces the original MATLAB-based CAT12 pipeline with modern Python tools.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from .config import PipelineConfig
from .dicom_converter import DicomConverter
from .preprocessing import GaussianSmoother, TorchIOPreprocessor
from .quality_control import QualityControl
from .segmentation import FastSurferSegmentation, extract_tissue_masks
from .statistics import GroupComparison, load_covariates
from .surface import SurfaceProcessor, batch_process_surfaces
from .volumes import VolumeEstimator

logger = logging.getLogger(__name__)
console = Console()


@dataclass
class PipelineResults:
    """Results from the complete pipeline."""

    start_time: datetime
    end_time: Optional[datetime] = None

    # Processing counts
    n_controls: int = 0
    n_patients: int = 0
    n_segmentation_success: int = 0
    n_segmentation_failed: int = 0

    # Output paths
    qc_report: Optional[Path] = None
    volume_stats: Optional[Path] = None
    vbm_results: Optional[Path] = None
    dbm_results: Optional[Path] = None
    sbm_results: Optional[Path] = None

    # Status
    success: bool = False
    error_message: Optional[str] = None


class NeuromorphometryPipeline:
    """Complete neuromorphometry analysis pipeline.

    This pipeline replaces the original CAT12/MATLAB-based processing with
    modern Python tools including FastSurfer and TorchIO.

    Example usage:
        config = PipelineConfig(
            control_path=Path("./Control-T1"),
            patient_path=Path("./PD-T1"),
            output_path=Path("./output"),
        )
        pipeline = NeuromorphometryPipeline(config)
        results = pipeline.run()
    """

    def __init__(self, config: PipelineConfig):
        """Initialize the pipeline.

        Args:
            config: Pipeline configuration
        """
        self.config = config
        self.results = PipelineResults(start_time=datetime.now())

        # Setup logging
        self._setup_logging()

        # Initialize components
        self._init_components()

    def _setup_logging(self) -> None:
        """Setup logging configuration."""
        log_dir = self.config.output_path / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)

        log_file = log_dir / f"pipeline_{datetime.now():%Y%m%d_%H%M%S}.log"

        logging.basicConfig(
            level=logging.INFO if self.config.verbose else logging.WARNING,
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            handlers=[
                logging.FileHandler(log_file),
                logging.StreamHandler(),
            ],
        )

    def _init_components(self) -> None:
        """Initialize pipeline components."""
        # DICOM converter
        self.dicom_converter = DicomConverter(
            output_filename="Anat",
            compress=False,
            cleanup_dicom=False,
        )

        # Segmentation (FastSurfer)
        self.segmenter = FastSurferSegmentation(
            device=self.config.segmentation.device,
            threads=self.config.segmentation.threads,
            compute_surfaces=self.config.run_sbm,
        )

        # Preprocessing (TorchIO)
        self.preprocessor = TorchIOPreprocessor(
            target_spacing=self.config.preprocessing.target_spacing,
            normalize_intensity=self.config.preprocessing.normalize_intensity,
            bias_field_correction=self.config.preprocessing.bias_field_correction,
        )

        # Smoothing
        self.smoother = GaussianSmoother(
            fwhm=self.config.preprocessing.smoothing_fwhm,
        )

        # Quality control
        self.qc = QualityControl(
            output_dir=self.config.output_path / "qc",
        )

        # Volume estimation
        self.volume_estimator = VolumeEstimator(
            output_dir=self.config.output_path / "volumes",
        )

        # Surface processor
        self.surface_processor = SurfaceProcessor(
            smoothing_fwhm=15.0,
        )

    def run(self) -> PipelineResults:
        """Run the complete pipeline.

        Returns:
            PipelineResults with processing status and output paths
        """
        console.print("\n[bold blue]PPMI Neuromorphometry Pipeline[/bold blue]")
        console.print(f"Using FastSurfer + TorchIO for modern processing\n")

        try:
            # Validate configuration
            issues = self.config.validate()
            if issues:
                for issue in issues:
                    console.print(f"[yellow]Warning: {issue}[/yellow]")

            # Step 1: DICOM to NIfTI (if needed)
            if self.config.input_format == "dicom":
                self._step_dicom_conversion()

            # Step 2: Segmentation
            self._step_segmentation()

            # Step 3: Quality control
            self._step_quality_control()

            # Step 4: Volume estimation
            self._step_volume_estimation()

            # Step 5: Preprocessing and smoothing
            self._step_preprocessing()

            # Step 6: Surface processing (if enabled)
            if self.config.run_sbm:
                self._step_surface_processing()

            # Step 7: Statistical analysis
            self._step_statistical_analysis()

            self.results.success = True

        except Exception as e:
            logger.exception("Pipeline failed")
            self.results.error_message = str(e)
            self.results.success = False

        self.results.end_time = datetime.now()
        self._print_summary()

        return self.results

    def _step_dicom_conversion(self) -> None:
        """Convert DICOM files to NIfTI."""
        console.print("\n[bold]Step 1: DICOM to NIfTI Conversion[/bold]")

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("Converting DICOM files...", total=None)

            for group_path in [self.config.control_path, self.config.patient_path]:
                self.dicom_converter.convert_batch(
                    group_path,
                    skip_existing=not self.config.overwrite,
                )

            progress.update(task, completed=True)

    def _step_segmentation(self) -> None:
        """Run FastSurfer segmentation."""
        console.print("\n[bold]Step 2: Brain Segmentation (FastSurfer)[/bold]")

        seg_output = self.config.output_path / "segmentation"

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            # Process controls
            task1 = progress.add_task("Segmenting control group...", total=None)
            control_results = self.segmenter.segment_batch(
                self.config.control_path,
                seg_output / "control",
                input_filename=self.config.input_filename,
                n_jobs=self.config.n_jobs,
                skip_existing=not self.config.overwrite,
            )
            progress.update(task1, completed=True)

            # Process patients
            task2 = progress.add_task("Segmenting patient group...", total=None)
            patient_results = self.segmenter.segment_batch(
                self.config.patient_path,
                seg_output / "patient",
                input_filename=self.config.input_filename,
                n_jobs=self.config.n_jobs,
                skip_existing=not self.config.overwrite,
            )
            progress.update(task2, completed=True)

        # Update results
        self.results.n_controls = len(control_results)
        self.results.n_patients = len(patient_results)
        self.results.n_segmentation_success = sum(
            1 for r in list(control_results.values()) + list(patient_results.values()) if r.success
        )
        self.results.n_segmentation_failed = (
            self.results.n_controls + self.results.n_patients - self.results.n_segmentation_success
        )

        # Extract tissue masks for VBM
        console.print("  Extracting tissue probability maps...")
        for group, results in [("control", control_results), ("patient", patient_results)]:
            for subject_id, result in results.items():
                if result.success and result.aseg_file:
                    extract_tissue_masks(
                        result.aseg_file,
                        result.output_dir / "mri",
                    )

    def _step_quality_control(self) -> None:
        """Run quality control checks."""
        console.print("\n[bold]Step 3: Quality Control[/bold]")

        seg_output = self.config.output_path / "segmentation"

        # Generate QC report
        qc_report = self.qc.generate_qc_report(
            seg_output / "control",
            input_pattern="mri/brain.mgz",
            output_file=self.config.output_path / "qc" / "qc_report_control.pdf",
        )

        qc_report_patient = self.qc.generate_qc_report(
            seg_output / "patient",
            input_pattern="mri/brain.mgz",
            output_file=self.config.output_path / "qc" / "qc_report_patient.pdf",
        )

        self.results.qc_report = self.config.output_path / "qc"
        console.print(f"  QC reports saved to: {self.results.qc_report}")

    def _step_volume_estimation(self) -> None:
        """Estimate brain volumes and TIV."""
        console.print("\n[bold]Step 4: Volume Estimation[/bold]")

        seg_output = self.config.output_path / "segmentation"
        vol_output = self.config.output_path / "volumes"
        vol_output.mkdir(parents=True, exist_ok=True)

        # Estimate volumes for both groups
        control_vols = self.volume_estimator.batch_estimate(
            seg_output / "control",
            seg_pattern="mri/aseg.mgz",
            output_file=vol_output / "control_volumes.csv",
        )

        patient_vols = self.volume_estimator.batch_estimate(
            seg_output / "patient",
            seg_pattern="mri/aseg.mgz",
            output_file=vol_output / "patient_volumes.csv",
        )

        # Combine for overall statistics
        control_vols["group"] = "control"
        patient_vols["group"] = "patient"
        combined = pd.concat([control_vols, patient_vols], ignore_index=True)
        combined.to_csv(vol_output / "all_volumes.csv", index=False)

        self.results.volume_stats = vol_output / "all_volumes.csv"
        console.print(f"  Volume statistics saved to: {self.results.volume_stats}")

    def _step_preprocessing(self) -> None:
        """Preprocess and smooth images for VBM/DBM."""
        console.print("\n[bold]Step 5: Preprocessing and Smoothing[/bold]")

        seg_output = self.config.output_path / "segmentation"

        # Smooth gray matter maps for VBM
        if self.config.run_vbm:
            console.print("  Smoothing gray matter maps (VBM)...")
            for group in ["control", "patient"]:
                self.smoother.smooth_batch(
                    seg_output / group,
                    input_pattern="mri/p1_aseg.nii.gz",  # GM from FastSurfer
                )

        # Smooth white matter maps
        if self.config.run_vbm:
            console.print("  Smoothing white matter maps...")
            for group in ["control", "patient"]:
                self.smoother.smooth_batch(
                    seg_output / group,
                    input_pattern="mri/p2_aseg.nii.gz",  # WM from FastSurfer
                )

    def _step_surface_processing(self) -> None:
        """Process cortical surfaces for SBM."""
        console.print("\n[bold]Step 6: Surface Processing (SBM)[/bold]")

        seg_output = self.config.output_path / "segmentation"
        surf_output = self.config.output_path / "surfaces"

        for group in ["control", "patient"]:
            console.print(f"  Processing {group} surfaces...")
            batch_process_surfaces(
                seg_output / group,
                surf_output / group,
                smoothing_fwhm=15.0,
                n_jobs=self.config.n_jobs,
            )

        self.results.sbm_results = surf_output
        console.print(f"  Surface data saved to: {self.results.sbm_results}")

    def _step_statistical_analysis(self) -> None:
        """Run statistical comparisons."""
        console.print("\n[bold]Step 7: Statistical Analysis[/bold]")

        seg_output = self.config.output_path / "segmentation"
        stat_output = self.config.output_path / "statistics"
        stat_output.mkdir(parents=True, exist_ok=True)

        # Load covariates if available
        covariates = None
        if self.config.control_covariates and self.config.patient_covariates:
            covariates = load_covariates(
                self.config.control_covariates,
                self.config.patient_covariates,
            )

        # VBM analysis
        if self.config.run_vbm:
            console.print("  Running VBM analysis...")
            vbm = GroupComparison(analysis_type="VBM")

            # Collect smoothed GM files
            control_files = sorted(
                (seg_output / "control").glob("*/mri/sp1_aseg.nii.gz")
            )
            patient_files = sorted(
                (seg_output / "patient").glob("*/mri/sp1_aseg.nii.gz")
            )

            if control_files and patient_files:
                vbm_result = vbm.run_two_sample_test(
                    control_files,
                    patient_files,
                    covariates=covariates,
                    output_dir=stat_output / "VBM",
                )
                vbm.plot_results(vbm_result, stat_output / "VBM")
                self.results.vbm_results = stat_output / "VBM"

        # DBM analysis
        if self.config.run_dbm:
            console.print("  Running DBM analysis...")
            dbm = GroupComparison(analysis_type="DBM")

            # For DBM, we would need Jacobian determinants
            # This requires registration which FastSurfer doesn't directly provide
            # Placeholder for future implementation
            console.print("    [yellow]Note: DBM requires additional registration step[/yellow]")

        console.print(f"  Statistical results saved to: {stat_output}")

    def _print_summary(self) -> None:
        """Print pipeline summary."""
        console.print("\n" + "=" * 60)
        console.print("[bold]Pipeline Summary[/bold]")
        console.print("=" * 60)

        # Create summary table
        table = Table(show_header=False, box=None)
        table.add_column("Metric", style="bold")
        table.add_column("Value")

        duration = (
            (self.results.end_time - self.results.start_time).total_seconds()
            if self.results.end_time
            else 0
        )

        table.add_row("Status", "[green]SUCCESS[/green]" if self.results.success else "[red]FAILED[/red]")
        table.add_row("Duration", f"{duration:.1f} seconds")
        table.add_row("Controls processed", str(self.results.n_controls))
        table.add_row("Patients processed", str(self.results.n_patients))
        table.add_row("Segmentation success", str(self.results.n_segmentation_success))
        table.add_row("Segmentation failed", str(self.results.n_segmentation_failed))

        if self.results.qc_report:
            table.add_row("QC Report", str(self.results.qc_report))
        if self.results.volume_stats:
            table.add_row("Volume Stats", str(self.results.volume_stats))
        if self.results.vbm_results:
            table.add_row("VBM Results", str(self.results.vbm_results))
        if self.results.sbm_results:
            table.add_row("SBM Results", str(self.results.sbm_results))

        console.print(table)

        if self.results.error_message:
            console.print(f"\n[red]Error: {self.results.error_message}[/red]")


def run_pipeline(
    control_path: Path,
    patient_path: Path,
    output_path: Path,
    run_vbm: bool = True,
    run_dbm: bool = True,
    run_sbm: bool = True,
    n_jobs: int = 4,
    device: str = "cuda",
) -> PipelineResults:
    """Convenience function to run the full pipeline.

    Args:
        control_path: Path to control subjects
        patient_path: Path to patient subjects
        output_path: Output directory
        run_vbm: Enable VBM analysis
        run_dbm: Enable DBM analysis
        run_sbm: Enable SBM analysis
        n_jobs: Number of parallel jobs
        device: Compute device for FastSurfer

    Returns:
        PipelineResults
    """
    from .config import PipelineConfig, SegmentationConfig

    config = PipelineConfig(
        control_path=control_path,
        patient_path=patient_path,
        output_path=output_path,
        run_vbm=run_vbm,
        run_dbm=run_dbm,
        run_sbm=run_sbm,
        n_jobs=n_jobs,
        segmentation=SegmentationConfig(device=device),
    )

    pipeline = NeuromorphometryPipeline(config)
    return pipeline.run()
