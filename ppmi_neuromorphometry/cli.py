"""Command-line interface for the PPMI neuromorphometry pipeline.

Usage:
    ppmi-pipeline run --control ./Control-T1 --patient ./PD-T1 --output ./results
    ppmi-pipeline segment --input ./subjects --output ./segmentation
    ppmi-pipeline qc --input ./segmentation
    ppmi-pipeline stats --control ./control --patient ./patient --output ./stats
"""

import logging
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.logging import RichHandler

from .config import PipelineConfig, SegmentationConfig

console = Console()


def setup_logging(verbose: bool = False) -> None:
    """Setup logging with rich handler."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(message)s",
        handlers=[RichHandler(console=console, rich_tracebacks=True)],
    )


@click.group()
@click.version_option(version="2.0.0")
def main():
    """PPMI Neuromorphometry Pipeline - Modern brain analysis with FastSurfer & TorchIO.

    This tool provides comprehensive neuromorphometric analysis including:

    - Brain segmentation using FastSurfer (deep learning)
    - Preprocessing using TorchIO (GPU-accelerated)
    - VBM, DBM, and SBM analyses
    - Statistical comparison between groups
    """
    pass


@main.command()
@click.option(
    "--control",
    "-c",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Path to control subjects directory",
)
@click.option(
    "--patient",
    "-p",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Path to patient subjects directory",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    required=True,
    help="Output directory for results",
)
@click.option(
    "--config",
    type=click.Path(exists=True, path_type=Path),
    help="Optional YAML configuration file",
)
@click.option("--vbm/--no-vbm", default=True, help="Run VBM analysis")
@click.option("--dbm/--no-dbm", default=True, help="Run DBM analysis")
@click.option("--sbm/--no-sbm", default=True, help="Run SBM analysis")
@click.option("--jobs", "-j", default=4, help="Number of parallel jobs")
@click.option(
    "--device",
    type=click.Choice(["cuda", "cpu", "mps"]),
    default="cuda",
    help="Compute device for FastSurfer",
)
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose output")
@click.option("--overwrite", is_flag=True, help="Overwrite existing results")
def run(
    control: Path,
    patient: Path,
    output: Path,
    config: Optional[Path],
    vbm: bool,
    dbm: bool,
    sbm: bool,
    jobs: int,
    device: str,
    verbose: bool,
    overwrite: bool,
):
    """Run the complete neuromorphometry pipeline.

    Example:
        ppmi-pipeline run -c ./Control-T1 -p ./PD-T1 -o ./results --device cuda
    """
    setup_logging(verbose)

    from .pipeline import NeuromorphometryPipeline

    # Load or create configuration
    if config:
        pipeline_config = PipelineConfig.from_yaml(config)
        # Override with command line options
        pipeline_config.control_path = control
        pipeline_config.patient_path = patient
        pipeline_config.output_path = output
    else:
        pipeline_config = PipelineConfig(
            control_path=control,
            patient_path=patient,
            output_path=output,
            run_vbm=vbm,
            run_dbm=dbm,
            run_sbm=sbm,
            n_jobs=jobs,
            verbose=verbose,
            overwrite=overwrite,
            segmentation=SegmentationConfig(device=device),
        )

    # Run pipeline
    pipeline = NeuromorphometryPipeline(pipeline_config)
    results = pipeline.run()

    # Exit with appropriate code
    raise SystemExit(0 if results.success else 1)


@main.command()
@click.option(
    "--input",
    "-i",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Input subjects directory",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    required=True,
    help="Output directory for segmentation",
)
@click.option(
    "--device",
    type=click.Choice(["cuda", "cpu", "mps"]),
    default="cuda",
    help="Compute device",
)
@click.option("--jobs", "-j", default=4, help="Number of parallel jobs")
@click.option("--surfaces/--no-surfaces", default=True, help="Compute cortical surfaces")
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose output")
def segment(
    input: Path,
    output: Path,
    device: str,
    jobs: int,
    surfaces: bool,
    verbose: bool,
):
    """Run FastSurfer segmentation on subjects.

    Example:
        ppmi-pipeline segment -i ./subjects -o ./segmentation --device cuda
    """
    setup_logging(verbose)

    from .segmentation import FastSurferSegmentation

    segmenter = FastSurferSegmentation(
        device=device,
        threads=4,
        compute_surfaces=surfaces,
    )

    results = segmenter.segment_batch(
        input,
        output,
        input_filename="Anat.nii",
        n_jobs=jobs,
    )

    # Print summary
    n_success = sum(1 for r in results.values() if r.success)
    console.print(f"\nSegmentation complete: {n_success}/{len(results)} successful")


@main.command()
@click.option(
    "--input",
    "-i",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Input subjects directory (with segmentation)",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    help="Output directory for QC reports",
)
@click.option("--pattern", default="mri/brain.mgz", help="Image pattern for QC")
def qc(input: Path, output: Optional[Path], pattern: str):
    """Generate quality control reports.

    Example:
        ppmi-pipeline qc -i ./segmentation -o ./qc
    """
    from .quality_control import QualityControl

    output = output or input / "qc"
    qc_tool = QualityControl(output_dir=output)

    report = qc_tool.generate_qc_report(
        input,
        input_pattern=pattern,
        output_file=output / "qc_report.pdf",
    )

    console.print(f"QC report saved to: {report}")


@main.command()
@click.option(
    "--control",
    "-c",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Control group directory",
)
@click.option(
    "--patient",
    "-p",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Patient group directory",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    required=True,
    help="Output directory",
)
@click.option(
    "--type",
    "analysis_type",
    type=click.Choice(["VBM", "DBM", "SBM"]),
    default="VBM",
    help="Analysis type",
)
@click.option("--pattern", default="mri/sp1_aseg.nii.gz", help="Image pattern")
@click.option("--alpha", default=0.05, help="Significance threshold")
@click.option(
    "--correction",
    type=click.Choice(["fdr", "bonferroni", "none"]),
    default="fdr",
    help="Multiple comparison correction",
)
def stats(
    control: Path,
    patient: Path,
    output: Path,
    analysis_type: str,
    pattern: str,
    alpha: float,
    correction: str,
):
    """Run statistical analysis between groups.

    Example:
        ppmi-pipeline stats -c ./control -p ./patient -o ./stats --type VBM
    """
    from .statistics import GroupComparison

    output.mkdir(parents=True, exist_ok=True)

    # Collect files
    control_files = sorted(control.glob(f"*/{pattern}"))
    patient_files = sorted(patient.glob(f"*/{pattern}"))

    if not control_files or not patient_files:
        console.print(f"[red]No files found matching pattern: {pattern}[/red]")
        raise SystemExit(1)

    console.print(f"Found {len(control_files)} control and {len(patient_files)} patient images")

    comparison = GroupComparison(
        analysis_type=analysis_type,
        correction_method=correction,
        alpha=alpha,
    )

    result = comparison.run_two_sample_test(
        control_files,
        patient_files,
        output_dir=output,
    )

    comparison.plot_results(result, output)

    console.print(f"\n[bold]Results:[/bold]")
    console.print(f"  Peak t-value: {result.peak_t:.2f}")
    console.print(f"  Significant voxels: {result.n_significant_voxels}")
    console.print(f"  Clusters: {result.significant_clusters}")
    console.print(f"\nResults saved to: {output}")


@main.command()
@click.option(
    "--input",
    "-i",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Input subjects directory",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    help="Output CSV file",
)
def volumes(input: Path, output: Optional[Path]):
    """Extract brain volumes from segmentation.

    Example:
        ppmi-pipeline volumes -i ./segmentation -o volumes.csv
    """
    from .volumes import VolumeEstimator

    output = output or input / "volumes.csv"

    estimator = VolumeEstimator()
    df = estimator.batch_estimate(
        input,
        seg_pattern="mri/aseg.mgz",
        output_file=output,
    )

    console.print(f"Extracted volumes for {len(df)} subjects")
    console.print(f"Results saved to: {output}")

    # Show summary
    if "TIV_mm3" in df.columns:
        console.print(f"\nTIV Summary:")
        console.print(f"  Mean: {df['TIV_mm3'].mean():.0f} mm³")
        console.print(f"  Std:  {df['TIV_mm3'].std():.0f} mm³")


@main.command()
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=Path("config.yaml"),
    help="Output configuration file",
)
def init_config(output: Path):
    """Generate a default configuration file.

    Example:
        ppmi-pipeline init-config -o my_config.yaml
    """
    config = PipelineConfig()
    config.to_yaml(output)
    console.print(f"Configuration template saved to: {output}")
    console.print("Edit this file and use with: ppmi-pipeline run --config config.yaml")


if __name__ == "__main__":
    main()
