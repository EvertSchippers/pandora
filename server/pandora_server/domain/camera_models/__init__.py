"""Camera model registry. Adding a model = one module here + its import below + fixtures."""

from pandora_server.domain.camera_models import equirect, pinhole  # noqa: F401  (registration)
from pandora_server.domain.camera_models.base import CAMERA_MODELS, CameraModel, create_camera_model

__all__ = ["CAMERA_MODELS", "CameraModel", "create_camera_model"]
