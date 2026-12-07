"""RedBrick task JSON and local label conversions. No service dependencies."""

import hashlib
import json
import uuid
from pathlib import Path

import numpy as np


def discover_checkouts(workspace):
    """List active task folders without loading their images or annotations."""
    root = Path(workspace).resolve(strict=True)
    tasks = []
    skipped = 0
    for folder in root.iterdir():
        if not folder.is_dir() or folder.is_symlink():
            continue
        path = folder / "task.json"
        if not path.exists():
            continue  # Image caches and incomplete exports are not active tasks.
        try:
            if path.resolve().parent != folder.resolve():
                raise ValueError("Task JSON is outside the task folder")
            task = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(task, dict)
                or not task.get("checkoutId")
                or not isinstance(task.get("series"), list)
                or not task["series"]
            ):
                raise ValueError("Invalid checkout task")
            name = task.get("name")
            tasks.append(
                {
                    "name": name if isinstance(name, str) and name else folder.name,
                    "path": str(path),
                    "folder": folder.name,
                }
            )
        except (OSError, ValueError):
            skipped += 1
    tasks.sort(key=lambda task: (task["name"].casefold(), task["folder"]))
    return tasks, skipped


def digest(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def local_path(root, relative, kind):
    """Resolve only existing files in the checkout's images/ or labels/ folder."""
    if not isinstance(relative, str) or "\\" in relative:
        raise ValueError("Invalid checkout file path")
    parts = relative.split("/")
    if len(parts) < 2 or parts[0] != kind or any(p in ("", ".", "..") for p in parts):
        raise ValueError("Checkout paths must stay inside %s/" % kind)
    root = Path(root).resolve()
    path = root.joinpath(*parts).resolve(strict=True)
    if not path.is_relative_to(root / kind) or not path.is_file():
        raise ValueError("Checkout file escapes its expected folder")
    return path


def task_to_scene(task, root):
    """Adapt standard RedBrick task JSON to Slicer's private editing model."""
    taxonomy_path = root / "taxonomy.json"
    if taxonomy_path.resolve().parent != root:
        raise ValueError("Taxonomy must stay inside the task folder")
    taxonomy = json.loads(taxonomy_path.read_text())
    objects = taxonomy.get("objectTypes")
    if not isinstance(objects, list):
        raise ValueError("The taxonomy must contain objectTypes")
    series = []
    seen_ids = set()
    for index, entry in enumerate(task["series"]):
        if entry.get("binaryMask") or entry.get("semanticMask") or entry.get("pngMask"):
            raise ValueError("Slicer requires an integer instance NIfTI mask")
        palette = []
        for key, segment in entry.get("segmentMap", {}).items():
            matches = [
                obj
                for obj in objects
                if (
                    obj["classId"] == segment["category"]
                    if isinstance(segment["category"], int)
                    else obj["category"] == segment["category"]
                )
                and obj.get("labelType") == "SEGMENTATION"
            ]
            if len(matches) != 1:
                raise ValueError("Unknown or ambiguous segmentation category")
            obj = matches[0]
            if segment.get("overlappingGroups"):
                raise ValueError("Resolve overlapping groups before editing in Slicer")
            label_id = segment.get("id")
            uuid.UUID(label_id)
            if label_id in seen_ids:
                raise ValueError("Duplicate segment ID")
            seen_ids.add(label_id)
            color = (obj.get("color") or "#55aaff").lstrip("#")
            palette.append(
                {
                    "value": int(key),
                    "classId": obj["classId"],
                    "labelId": label_id,
                    "name": obj["category"],
                    "color": [int(color[i : i + 2], 16) for i in (0, 2, 4)],
                }
            )
        mask = entry.get("segmentations")
        if mask is not None and not isinstance(mask, str):
            raise ValueError("Expected one segmentation file per series")
        if palette and not mask:
            raise ValueError("Segment map has no segmentation file")
        series.append(
            {
                "seriesIndex": index,
                "seriesName": entry.get("name") or str(index),
                "imageFiles": entry.get("items"),
                "labelFile": mask or "labels/%d.nii.gz" % index,
                "_hasMask": bool(mask),
                "segments": palette,
            }
        )
    return {
        "checkoutId": task.get("checkoutId"),
        "taskId": task.get("taskId"),
        "taskName": task.get("name"),
        "series": series,
        "_task": task,
    }


def read_checkout(task_path):
    path = Path(task_path).resolve(strict=True)
    raw = path.read_bytes()
    task = json.loads(raw)
    if (
        path.name != "task.json"
        or not isinstance(task, dict)
        or not task.get("checkoutId")
    ):
        raise ValueError("Expected a RedBrick task.json export")
    if not isinstance(task.get("series"), list) or not task["series"]:
        raise ValueError("The task contains no series")
    task = task_to_scene(task, path.parent)
    series = task.get("series")
    if not isinstance(series, list) or not series:
        raise ValueError("The checkout contains no series")
    indices, outputs = set(), set()
    for entry in series:
        index = entry.get("seriesIndex")
        if type(index) is not int or index < 0 or index in indices:
            raise ValueError("Series indices must be unique nonnegative integers")
        indices.add(index)
        images = entry.get("imageFiles")
        if not isinstance(images, list) or not images:
            raise ValueError("Each series must contain local image files")
        for image in images:
            local_path(path.parent, image, "images")
        if entry.get("labelFile") and entry.get("_hasMask", True):
            output = local_path(path.parent, entry["labelFile"], "labels")
            if not output.name.endswith(".nii.gz") or output in outputs:
                raise ValueError(
                    "Each editable series needs its own .nii.gz label file"
                )
            outputs.add(output)
        palette = entry.get("segments")
        if not isinstance(palette, list):
            raise ValueError("Missing exported label palette")
        values = set()
        for segment in palette:
            value = segment.get("value")
            if type(value) is not int or not 1 <= value <= 65535 or value in values:
                raise ValueError("Exported label values must be unique uint16 integers")
            values.add(value)
            color = segment.get("color")
            if (
                not isinstance(segment.get("name"), str)
                or not segment["name"]
                or not isinstance(color, list)
                or len(color) != 3
                or any(type(c) is not int or not 0 <= c <= 255 for c in color)
            ):
                raise ValueError(
                    "Each exported label needs a name and RGB color (0–255)"
                )
    return path, task, hashlib.sha256(raw).hexdigest()


def validate_mask(array, palette):
    allowed = {0} | {segment["value"] for segment in palette}
    if not np.issubdtype(array.dtype, np.integer) or not set(np.unique(array)).issubset(
        allowed
    ):
        raise ValueError(
            "The mask contains values absent from the exported JSON. "
            "Check the exported segmentation metadata."
        )


def encode_masks(segments, shape):
    """Preserve exported voxel IDs. Overlapping instances are not supported."""
    output = np.zeros(shape, dtype=np.uint16)
    for value, binary in segments:
        if binary.shape != tuple(shape):
            raise ValueError("The segmentation no longer matches the exported grid")
        binary = binary.astype(bool)
        if np.any(binary & (output != 0)):
            raise ValueError(
                "Overlapping segments cannot be imported by this checkout format. "
                "Resolve the overlap before exporting."
            )
        output[binary] = value
    return output
