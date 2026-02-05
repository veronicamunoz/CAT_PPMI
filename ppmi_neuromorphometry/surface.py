"""Surface-based morphometry (SBM) processing.

Provides tools for:
- Surface mesh operations (loading, resampling)
- Cortical thickness analysis
- Gyrification index computation
- Surface smoothing
- ROI-based surface statistics
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import nibabel as nib
import numpy as np
import pandas as pd
from scipy import sparse
from scipy.ndimage import gaussian_filter1d
from scipy.spatial import KDTree

logger = logging.getLogger(__name__)


@dataclass
class SurfaceData:
    """Container for surface mesh data."""

    vertices: np.ndarray  # (N, 3) vertex coordinates
    faces: np.ndarray  # (M, 3) triangle faces
    scalars: Optional[np.ndarray] = None  # (N,) per-vertex scalar data
    name: str = ""

    @property
    def n_vertices(self) -> int:
        return self.vertices.shape[0]

    @property
    def n_faces(self) -> int:
        return self.faces.shape[0]


class SurfaceProcessor:
    """Process brain surface data from FastSurfer/FreeSurfer."""

    def __init__(
        self,
        smoothing_fwhm: float = 15.0,
        resample_to_fsaverage: bool = True,
    ):
        """Initialize surface processor.

        Args:
            smoothing_fwhm: FWHM for surface smoothing in mm
            resample_to_fsaverage: Whether to resample to fsaverage space
        """
        self.smoothing_fwhm = smoothing_fwhm
        self.resample_to_fsaverage = resample_to_fsaverage

    def load_surface(self, surface_file: Path) -> SurfaceData:
        """Load surface mesh from FreeSurfer or GIFTI format.

        Args:
            surface_file: Path to surface file (.white, .pial, .gii)

        Returns:
            SurfaceData with vertices and faces
        """
        surface_file = Path(surface_file)

        if surface_file.suffix == ".gii":
            return self._load_gifti(surface_file)
        else:
            return self._load_freesurfer(surface_file)

    def _load_gifti(self, surface_file: Path) -> SurfaceData:
        """Load GIFTI surface file."""
        gii = nib.load(surface_file)

        vertices = None
        faces = None
        scalars = None

        for arr in gii.darrays:
            if arr.intent == nib.nifti1.intent_codes["NIFTI_INTENT_POINTSET"]:
                vertices = arr.data
            elif arr.intent == nib.nifti1.intent_codes["NIFTI_INTENT_TRIANGLE"]:
                faces = arr.data.astype(int)
            elif arr.intent in [
                nib.nifti1.intent_codes["NIFTI_INTENT_SHAPE"],
                nib.nifti1.intent_codes["NIFTI_INTENT_NONE"],
            ]:
                scalars = arr.data

        if vertices is None:
            # This might be a scalar overlay file
            scalars = gii.darrays[0].data
            return SurfaceData(
                vertices=np.array([]),
                faces=np.array([]),
                scalars=scalars,
                name=surface_file.stem,
            )

        return SurfaceData(
            vertices=vertices,
            faces=faces,
            scalars=scalars,
            name=surface_file.stem,
        )

    def _load_freesurfer(self, surface_file: Path) -> SurfaceData:
        """Load FreeSurfer surface file."""
        vertices, faces = nib.freesurfer.read_geometry(surface_file)

        return SurfaceData(
            vertices=vertices,
            faces=faces,
            name=surface_file.stem,
        )

    def load_scalar_overlay(self, overlay_file: Path) -> np.ndarray:
        """Load scalar overlay (thickness, curvature, etc.).

        Args:
            overlay_file: Path to overlay file

        Returns:
            Array of scalar values per vertex
        """
        overlay_file = Path(overlay_file)

        if overlay_file.suffix == ".gii":
            gii = nib.load(overlay_file)
            return gii.darrays[0].data

        elif overlay_file.suffix in [".mgz", ".mgh"]:
            img = nib.load(overlay_file)
            return np.asarray(img.dataobj).flatten()

        else:
            # FreeSurfer curv/thickness format
            return nib.freesurfer.read_morph_data(overlay_file)

    def smooth_surface_data(
        self,
        surface: SurfaceData,
        data: np.ndarray,
        fwhm: Optional[float] = None,
    ) -> np.ndarray:
        """Smooth scalar data on surface mesh.

        Uses geodesic distance-based smoothing.

        Args:
            surface: Surface mesh
            data: Scalar data to smooth
            fwhm: Full-width at half-maximum in mm (default: self.smoothing_fwhm)

        Returns:
            Smoothed scalar data
        """
        fwhm = fwhm or self.smoothing_fwhm

        if surface.n_vertices == 0:
            logger.warning("Empty surface, returning original data")
            return data

        # Compute adjacency matrix from faces
        n_vertices = surface.n_vertices
        adj = sparse.lil_matrix((n_vertices, n_vertices), dtype=float)

        for face in surface.faces:
            for i in range(3):
                v1, v2 = face[i], face[(i + 1) % 3]
                dist = np.linalg.norm(surface.vertices[v1] - surface.vertices[v2])
                adj[v1, v2] = dist
                adj[v2, v1] = dist

        adj = adj.tocsr()

        # Convert FWHM to sigma
        sigma = fwhm / (2 * np.sqrt(2 * np.log(2)))

        # Gaussian smoothing using heat diffusion approximation
        smoothed = data.copy()
        n_iterations = max(1, int(sigma / 2))

        for _ in range(n_iterations):
            new_smoothed = np.zeros_like(smoothed)
            for i in range(n_vertices):
                neighbors = adj[i].nonzero()[1]
                if len(neighbors) > 0:
                    weights = np.exp(-(adj[i, neighbors].toarray().flatten() ** 2) / (2 * sigma**2))
                    weights /= weights.sum() + 1e-10
                    new_smoothed[i] = np.sum(weights * smoothed[neighbors])
                else:
                    new_smoothed[i] = smoothed[i]
            smoothed = new_smoothed

        return smoothed

    def resample_to_template(
        self,
        surface: SurfaceData,
        data: np.ndarray,
        template_surface: SurfaceData,
    ) -> np.ndarray:
        """Resample surface data to template space using nearest neighbor.

        Args:
            surface: Source surface
            data: Source scalar data
            template_surface: Target template surface

        Returns:
            Resampled scalar data on template
        """
        # Build KD-tree for source vertices
        tree = KDTree(surface.vertices)

        # Find nearest source vertex for each template vertex
        _, indices = tree.query(template_surface.vertices)

        return data[indices]

    def extract_roi_values(
        self,
        data: np.ndarray,
        labels: np.ndarray,
    ) -> dict[int, dict[str, float]]:
        """Extract ROI-based statistics from surface data.

        Args:
            data: Per-vertex scalar data
            labels: Per-vertex ROI labels (parcellation)

        Returns:
            Dictionary of {label: {mean, std, min, max}}
        """
        roi_stats = {}

        unique_labels = np.unique(labels)
        for label in unique_labels:
            if label == 0:  # Skip background/medial wall
                continue

            mask = labels == label
            roi_data = data[mask]

            if len(roi_data) > 0:
                roi_stats[int(label)] = {
                    "mean": float(np.mean(roi_data)),
                    "std": float(np.std(roi_data)),
                    "min": float(np.min(roi_data)),
                    "max": float(np.max(roi_data)),
                    "n_vertices": int(np.sum(mask)),
                }

        return roi_stats

    def compute_gyrification_index(
        self,
        pial_surface: SurfaceData,
        outer_surface: Optional[SurfaceData] = None,
        smoothing_iterations: int = 30,
    ) -> np.ndarray:
        """Compute local gyrification index.

        GI = pial_area / outer_hull_area for local regions.

        Args:
            pial_surface: Pial surface mesh
            outer_surface: Outer hull surface (computed if not provided)
            smoothing_iterations: Iterations for outer hull computation

        Returns:
            Per-vertex gyrification index
        """
        if outer_surface is None:
            # Compute outer smoothed surface (simplified hull)
            outer_vertices = pial_surface.vertices.copy()
            for _ in range(smoothing_iterations):
                new_vertices = np.zeros_like(outer_vertices)
                # Simple Laplacian smoothing
                for face in pial_surface.faces:
                    for i in range(3):
                        v = face[i]
                        neighbors = face[(i + 1) % 3], face[(i + 2) % 3]
                        new_vertices[v] += np.mean(outer_vertices[neighbors, :], axis=0)

                # Average with current position
                counts = np.bincount(pial_surface.faces.flatten(), minlength=len(outer_vertices))
                counts[counts == 0] = 1
                new_vertices /= counts[:, np.newaxis]
                outer_vertices = 0.5 * outer_vertices + 0.5 * new_vertices

            outer_surface = SurfaceData(
                vertices=outer_vertices,
                faces=pial_surface.faces,
            )

        # Compute local areas
        pial_areas = self._compute_vertex_areas(pial_surface)
        outer_areas = self._compute_vertex_areas(outer_surface)

        # GI = pial_area / outer_area
        gi = pial_areas / (outer_areas + 1e-10)

        return gi

    def _compute_vertex_areas(self, surface: SurfaceData) -> np.ndarray:
        """Compute area associated with each vertex."""
        areas = np.zeros(surface.n_vertices)

        for face in surface.faces:
            v0, v1, v2 = surface.vertices[face]
            # Triangle area
            face_area = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0))
            # Distribute to vertices
            for v in face:
                areas[v] += face_area / 3

        return areas

    def process_subject(
        self,
        subject_dir: Path,
        output_dir: Optional[Path] = None,
    ) -> dict[str, Path]:
        """Process all surface measures for a subject.

        Args:
            subject_dir: FastSurfer subject directory
            output_dir: Output directory for processed files

        Returns:
            Dictionary of output file paths
        """
        subject_dir = Path(subject_dir)
        output_dir = output_dir or subject_dir / "processed_surfaces"
        output_dir.mkdir(parents=True, exist_ok=True)

        outputs = {}

        # Process each hemisphere
        for hemi in ["lh", "rh"]:
            # Load surfaces
            white_file = subject_dir / "surf" / f"{hemi}.white"
            pial_file = subject_dir / "surf" / f"{hemi}.pial"
            thickness_file = subject_dir / "surf" / f"{hemi}.thickness"

            if not all(f.exists() for f in [white_file, pial_file]):
                logger.warning(f"Surfaces not found for {hemi} in {subject_dir}")
                continue

            # Load white surface for operations
            white = self.load_surface(white_file)

            # Process thickness
            if thickness_file.exists():
                thickness = self.load_scalar_overlay(thickness_file)
                smoothed_thickness = self.smooth_surface_data(white, thickness)

                # Save smoothed thickness
                out_file = output_dir / f"s{int(self.smoothing_fwhm)}.{hemi}.thickness.gii"
                self._save_gifti_scalar(smoothed_thickness, out_file)
                outputs[f"{hemi}_thickness"] = out_file

            # Compute gyrification
            pial = self.load_surface(pial_file)
            gi = self.compute_gyrification_index(pial)
            smoothed_gi = self.smooth_surface_data(white, gi)

            # Save gyrification
            out_file = output_dir / f"s{int(self.smoothing_fwhm)}.{hemi}.gyrification.gii"
            self._save_gifti_scalar(smoothed_gi, out_file)
            outputs[f"{hemi}_gyrification"] = out_file

        return outputs

    def _save_gifti_scalar(self, data: np.ndarray, output_file: Path) -> None:
        """Save scalar data as GIFTI file."""
        darray = nib.gifti.GiftiDataArray(
            data=data.astype(np.float32),
            intent=nib.nifti1.intent_codes["NIFTI_INTENT_SHAPE"],
            datatype=nib.nifti1.data_type_codes["NIFTI_TYPE_FLOAT32"],
        )
        gii = nib.gifti.GiftiImage(darrays=[darray])
        nib.save(gii, output_file)


def extract_surface_stats(
    subjects_dir: Path,
    measure: str = "thickness",
    hemisphere: str = "lh",
    output_file: Optional[Path] = None,
) -> pd.DataFrame:
    """Extract surface statistics for multiple subjects.

    Args:
        subjects_dir: Directory containing subject folders
        measure: Surface measure to extract ('thickness', 'area', 'volume')
        hemisphere: Hemisphere ('lh' or 'rh')
        output_file: Output CSV file

    Returns:
        DataFrame with subject IDs and surface statistics
    """
    subjects_dir = Path(subjects_dir)
    processor = SurfaceProcessor()

    rows = []
    for subj_dir in sorted(subjects_dir.iterdir()):
        if not subj_dir.is_dir() or subj_dir.name.startswith("."):
            continue

        measure_file = subj_dir / "surf" / f"{hemisphere}.{measure}"
        if not measure_file.exists():
            continue

        try:
            data = processor.load_scalar_overlay(measure_file)

            row = {
                "subject_id": subj_dir.name,
                f"{hemisphere}_{measure}_mean": float(np.mean(data)),
                f"{hemisphere}_{measure}_std": float(np.std(data)),
                f"{hemisphere}_{measure}_min": float(np.min(data)),
                f"{hemisphere}_{measure}_max": float(np.max(data)),
            }
            rows.append(row)

        except Exception as e:
            logger.error(f"Failed to process {subj_dir.name}: {e}")

    df = pd.DataFrame(rows)

    if output_file:
        output_file = Path(output_file)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(output_file, index=False)
        logger.info(f"Saved surface statistics to {output_file}")

    return df


def batch_process_surfaces(
    subjects_dir: Path,
    output_dir: Path,
    smoothing_fwhm: float = 15.0,
    n_jobs: int = 1,
) -> dict[str, dict[str, Path]]:
    """Process surfaces for multiple subjects.

    Args:
        subjects_dir: Directory containing subject folders
        output_dir: Output directory
        smoothing_fwhm: FWHM for surface smoothing
        n_jobs: Number of parallel jobs

    Returns:
        Dictionary mapping subject IDs to output paths
    """
    subjects_dir = Path(subjects_dir)
    output_dir = Path(output_dir)

    processor = SurfaceProcessor(smoothing_fwhm=smoothing_fwhm)
    results = {}

    for subj_dir in sorted(subjects_dir.iterdir()):
        if not subj_dir.is_dir() or subj_dir.name.startswith("."):
            continue

        surf_dir = subj_dir / "surf"
        if not surf_dir.exists():
            logger.warning(f"No surf directory for {subj_dir.name}")
            continue

        try:
            subj_output = output_dir / subj_dir.name
            outputs = processor.process_subject(subj_dir, subj_output)
            results[subj_dir.name] = outputs
            logger.info(f"Processed surfaces for {subj_dir.name}")
        except Exception as e:
            logger.error(f"Failed to process {subj_dir.name}: {e}")

    return results
