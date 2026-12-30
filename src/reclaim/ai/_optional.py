from __future__ import annotations

import hashlib
import importlib
from pathlib import Path
from types import ModuleType

from reclaim.branding import PRODUCT_NAME


class AIExtraNotInstalledError(ImportError):
    """Raised in place of a raw ImportError/ModuleNotFoundError when an AI-layer function
    needs an optional dependency that isn't installed — carries an actionable message
    instead of a stack trace pointing at some third-party import line."""


class AIPackageLoadError(AIExtraNotInstalledError):
    """The optional package IS present but failed to import, e.g. a DLL load failure or a
    missing module inside it. In a packaged (setup.exe) install this means a packaging defect,
    not a missing extra, so it must not be reported as "isn't installed". Subclasses
    `AIExtraNotInstalledError` so every existing skip/degrade handler keeps working unchanged;
    only the message and the class are more precise. Found 2026-09-23: a build that shipped a
    mismatched msvcp140.dll made `import onnxruntime` fail, and the app told users onnxruntime
    "isn't installed" with no way to add it."""


class AIModelMissingError(RuntimeError):
    """Raised when a bundled ONNX AI model file (CLIP/MiniLM, under `reclaim/ai/models/`) is
    missing or fails its pinned SHA256 integrity check — Wave 1 P0-B's replacement for the
    old pinned-HF-Hub-checkpoint pattern (`image_embeddings._verify_checkpoint_sha256_or_
    quarantine`/`text_embeddings._verify_pinned_weights_or_quarantine`), now that the models
    ship bundled with the app instead of being downloaded on first use. Distinct from
    `AIExtraNotInstalledError` (a missing PIP package, fixed by `uv sync --extra ai`) because
    there's no equivalent one-line fix for a missing bundled file — see `require_bundled_
    model`'s message for the actual remediation steps."""


def require_bundled_model(path: Path, *, expected_sha256: str, feature: str) -> Path:
    """Verifies a bundled AI model file exists and matches its pinned SHA256 before returning
    its path. Defense-in-depth against a corrupted or tampered install — mirrors the "fail
    loud with an actionable message, never silently load a suspect file" philosophy the old
    pinned-checkpoint-download verification already had, adapted for a file that's bundled at
    build time rather than downloaded at first use (so there's no "delete and let it
    re-download" remediation here — the fix is reinstalling, or for a source checkout,
    regenerating the model via `scripts/export_ai_models.py`)."""
    if not path.exists():
        raise AIModelMissingError(
            f"{feature} needs the bundled AI model file at {path}, which is missing. "
            "From a source checkout: `uv sync --extra ai-export` then `uv run python "
            f"scripts/export_ai_models.py`. On an installed copy of {PRODUCT_NAME}, this means the "
            "installation is incomplete or corrupted — reinstall."
        )
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    actual_sha256 = digest.hexdigest()
    if actual_sha256 != expected_sha256:
        raise AIModelMissingError(
            f"{feature}'s bundled model file at {path} failed integrity verification "
            f"(expected sha256 {expected_sha256}, got {actual_sha256}) — possibly corrupted "
            f"or tampered. Reinstall {PRODUCT_NAME}, or from a source checkout, re-run "
            "`uv run python scripts/export_ai_models.py`."
        )
    return path


# D15: Pillow's own default (`PIL.Image.MAX_IMAGE_PIXELS`, ~89.5M px) only WARNS past 1x that
# value and doesn't hard-fail until 2x (~179M px) — every image this app opens (phash.py's
# `compute_image_hashes`, image_embeddings.py's `compute_image_embedding`) comes from scanning
# an arbitrary user disk, so a crafted or corrupt file with an inflated header could still force
# a huge in-memory decode before that warning-only path is ever hit. Pinned lower here so
# `PIL.Image.DecompressionBombError` raises deterministically — well before pixel decode, inside
# `Image.open()` itself — for any image whose declared dimensions exceed this many pixels
# (~an 8000x8000 image; comfortably above any real photo/scan this app scans in practice).
_MAX_IMAGE_PIXELS = 64_000_000


def _is_package_absent(exc: ImportError, module_name: str) -> bool:
    """True only when the requested module itself (or one of its parent packages) is missing.
    Anything else, such as a DLL load failure or a *different* module missing inside the
    package, means the package is present but broken. A ModuleNotFoundError without `name` is
    treated as absent, since there is nothing to show it is anything else."""
    if not isinstance(exc, ModuleNotFoundError):
        return False
    missing = exc.name
    return missing is None or module_name == missing or module_name.startswith(missing + ".")


def require(module_name: str, *, feature: str) -> ModuleType:
    """Imports `module_name` lazily, inside the function that actually needs it — never at
    module load time, so `import reclaim.ai.<anything>` always succeeds regardless of
    whether the `ai` extra is installed. `feature` is a short human-readable name for what
    the caller was trying to do (used only in the error message).

    Deliberately re-raises as `AIExtraNotInstalledError` (an `ImportError` subclass, so
    existing `except ImportError` handling upstream still works) rather than letting the
    original `ModuleNotFoundError` propagate — a first-time user hitting a bare stack trace
    on `ModuleNotFoundError: No module named 'cv2'` has no idea this is an optional extra;
    this message tells them exactly what to run.
    """
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        if not _is_package_absent(exc, module_name):
            raise AIPackageLoadError(
                f"{feature} could not load the '{module_name}' package: it is present but "
                f"failed to import ({type(exc).__name__}: {exc}). In an installed copy of "
                f"{PRODUCT_NAME} this is a packaging defect (a missing or mismatched DLL/module), "
                "not a missing extra -- please report it."
            ) from exc
        raise AIExtraNotInstalledError(
            f"{feature} needs the optional '{module_name}' package, which isn't installed. "
            "From a source checkout: `uv sync --extra ai`. There is no way to add this to an "
            f"installed (setup.exe) copy of {PRODUCT_NAME} yet -- see ADR-0029."
        ) from exc

    if module_name == "PIL.Image":
        # Centralized so every current AND future `require("PIL.Image", ...)` call site gets
        # the decompression-bomb cap for free — both existing call sites (phash.py,
        # image_embeddings.py) already wrap `Image.open()` in a broad `except Exception: return
        # None`, so this raises straight into that existing "unusable image, skip it" path with
        # no caller changes needed. Re-assigning on every call is idempotent (plain attribute
        # set on the already-imported module) and cheap enough not to special-case away.
        # `ModuleType` has no `MAX_IMAGE_PIXELS` attribute in its stub — same untyped-dynamic-
        # attribute shape as `image_embeddings.py`'s own `# type: ignore[attr-defined]` on
        # `model.encode_image(...)`, just on a module object instead of a model instance.
        module.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS  # type: ignore[attr-defined]

    return module
