"""Local file import/export in Slicer. Authentication and workflow stay in RedBrick."""

import copy
import hashlib
import json
import uuid
import os
import shutil
import tempfile
from pathlib import Path

import numpy as np
import pydicom
import slicer

from .annotations import digest, encode_masks, local_path, read_checkout, validate_mask


class CheckoutScene:
    def __init__(self, task_path):
        self.path, self.task, self.task_digest = read_checkout(task_path)
        self.taxonomy = json.loads((self.path.parent / "taxonomy.json").read_text())
        self.classes = [
            obj
            for obj in self.taxonomy["objectTypes"]
            if obj.get("labelType") == "SEGMENTATION" and not obj.get("archived")
        ]
        self.taxonomy_digest = digest(self.path.parent / "taxonomy.json")
        self.series = []
        self.nodes = []
        self.scratch = tempfile.TemporaryDirectory(prefix="redbrick-local-")
        self.directory = Path(self.scratch.name)
        before = {node.GetID() for node in slicer.util.getNodesByClass("vtkMRMLNode")}
        try:
            self._load()
            self._saved_signature = self._label_signature()
        except Exception:
            self.nodes = [
                node
                for node in slicer.util.getNodesByClass("vtkMRMLNode")
                if node.GetID() not in before
            ]
            self.close()
            raise
        self.nodes = [
            node
            for node in slicer.util.getNodesByClass("vtkMRMLNode")
            if node.GetID() not in before
        ]

    def close(self):
        for node in reversed(self.nodes):
            if node and node.GetScene():
                slicer.mrmlScene.RemoveNode(node)
        self.nodes.clear()
        self.scratch.cleanup()

    @property
    def recovery_path(self):
        return (
            self.path.parent
            / ".slicer-recovery"
            / (hashlib.sha256(self.task["checkoutId"].encode()).hexdigest() + ".npz")
        )

    def clear_recovery(self):
        self.recovery_path.unlink(missing_ok=True)
        self._backup_signature = None

    def backup(self):
        """Atomically replace the recovery snapshot without changing export files."""
        signature = self._label_signature()
        if signature == self._saved_signature:
            self.clear_recovery()
            return
        if signature == getattr(self, "_backup_signature", None):
            return
        self._check_checkout()
        arrays = {}
        entries = []
        for index, state in enumerate(self.series):
            node = state["segmentation"]
            if node is None:
                continue
            if any(
                item.GetParentTransformNode()
                for item in (node, state["reference"], state["volume"])
            ):
                raise ValueError(
                    "Remove image or segmentation transforms before backing up"
                )
            segments = []
            segmentation = node.GetSegmentation()
            for i in range(segmentation.GetNumberOfSegments()):
                segment_id = segmentation.GetNthSegmentID(i)
                key = "mask_%d_%d" % (index, i)
                arrays[key] = slicer.util.arrayFromSegmentBinaryLabelmap(
                    node, segment_id, referenceVolumeNode=state["reference"]
                ).astype(np.uint8)
                segments.append({"key": key, "label": state["labels"][segment_id]})
            entries.append({"index": index, "segments": segments})
        document = {
            # Private recovery snapshot key; stores the task.json digest.
            "manifest": self.task_digest,
            "files": [state.get("file_digest") for state in self.series],
            "series": entries,
        }
        arrays["document"] = np.array(json.dumps(document))
        destination = self.recovery_path
        destination.parent.mkdir(exist_ok=True)
        handle, name = tempfile.mkstemp(dir=destination.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as stream:
                np.savez_compressed(stream, **arrays)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, destination)
            self._backup_signature = signature
        finally:
            Path(name).unlink(missing_ok=True)

    def restore_recovery(self):
        self._check_checkout()
        staged = []
        try:
            with np.load(self.recovery_path, allow_pickle=False) as archive:
                document = json.loads(str(archive["document"].item()))
                if document["manifest"] != self.task_digest or document["files"] != [
                    s.get("file_digest") for s in self.series
                ]:
                    raise ValueError(
                        "Recovery belongs to an older export; backup retained"
                    )
                for entry in document["series"]:
                    state = self.series[entry["index"]]
                    node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode")
                    temporary = dict(state, segmentation=node, labels={})
                    staged.append((state, temporary))
                    node.SetReferenceImageGeometryParameterFromVolumeNode(
                        state["reference"]
                    )
                    for segment in entry["segments"]:
                        mask = archive[segment["key"]]
                        if (
                            mask.shape
                            != slicer.util.arrayFromVolume(state["reference"]).shape
                        ):
                            raise ValueError("Recovery mask has a different image grid")
                        segment_id = self.restore_label(temporary, segment["label"])
                        slicer.util.updateSegmentBinaryLabelmapFromArray(
                            mask,
                            node,
                            segment_id,
                            referenceVolumeNode=state["reference"],
                        )
            for state, temporary in staged:
                state["segmentation"].GetSegmentation().DeepCopy(
                    temporary["segmentation"].GetSegmentation()
                )
                state["labels"] = temporary["labels"]
            self._backup_signature = self._label_signature()
        finally:
            for _, temporary in staged:
                slicer.mrmlScene.RemoveNode(temporary["segmentation"])

    def _track(self, node):
        if node is None:
            raise ValueError("Slicer could not load this image")
        self.nodes.append(node)
        return node

    @staticmethod
    def _dicom_uid(path):
        try:
            return str(
                pydicom.dcmread(
                    str(path),
                    stop_before_pixels=True,
                    specific_tags=["SeriesInstanceUID"],
                ).SeriesInstanceUID
            )
        except (pydicom.errors.InvalidDicomError, AttributeError):
            return None

    def _load_volume(self, paths, index):
        uid = self._dicom_uid(paths[0])
        if uid:
            if any(self._dicom_uid(path) != uid for path in paths):
                raise ValueError(
                    "A task series contains multiple DICOM series; split it in RedBrick"
                )
            from DICOMLib import DICOMUtils

            directory = self.directory / ("dicom-%d" % index)
            directory.mkdir(exist_ok=True)
            for number, path in enumerate(paths):
                shutil.copyfile(path, directory / ("%06d.dcm" % number))
            before = {
                node.GetID() for node in slicer.util.getNodesByClass("vtkMRMLNode")
            }
            try:
                with DICOMUtils.TemporaryDICOMDatabase() as database:
                    DICOMUtils.importDicom(str(directory), database)
                    ids = DICOMUtils.loadSeriesByUID([uid])
                volumes = [slicer.mrmlScene.GetNodeByID(node_id) for node_id in ids]
                volumes = [
                    node
                    for node in volumes
                    if node and node.IsA("vtkMRMLScalarVolumeNode")
                ]
                if len(volumes) != 1:
                    raise ValueError("Expected one scalar volume per RedBrick series")
                return volumes[0]
            finally:
                self.nodes.extend(
                    node
                    for node in slicer.util.getNodesByClass("vtkMRMLNode")
                    if node.GetID() not in before
                )
        if len(paths) != 1:
            raise ValueError("A non-DICOM series must contain one volume file")
        volume = self._track(slicer.util.loadVolume(str(paths[0])))
        if not volume.IsA("vtkMRMLScalarVolumeNode"):
            raise ValueError("Only scalar image volumes are supported")
        return volume

    def _load(self):
        for original_entry in self.task["series"]:
            entry = dict(original_entry)
            paths = [
                local_path(self.path.parent, item, "images")
                for item in entry["imageFiles"]
            ]
            volume = self._load_volume(paths, entry["seriesIndex"])
            volume.SetName(entry["seriesName"])
            state = {
                "volume": volume,
                "entry": entry,
                "segmentation": None,
                "reference": None,
                "labels": {},
            }
            self.series.append(state)
            if entry.get("_hasMask", True):
                output = local_path(self.path.parent, entry["labelFile"], "labels")
                reference = self._track(slicer.util.loadLabelVolume(str(output)))
            else:
                output = self.path.parent / entry["labelFile"]
                if output.parent.resolve() != self.path.parent / "labels":
                    raise ValueError("Labels must stay inside the task folder")
                reference = self._track(
                    slicer.modules.volumes.logic().CreateAndAddLabelVolume(
                        slicer.mrmlScene, volume, entry["seriesName"] + " grid"
                    )
                )
                slicer.util.updateVolumeFromArray(
                    reference,
                    np.zeros(
                        slicer.util.arrayFromVolume(volume).shape, dtype=np.uint16
                    ),
                )
            array = slicer.util.arrayFromVolume(reference)
            validate_mask(array, entry["segments"])
            segmentation = self._track(
                slicer.mrmlScene.AddNewNodeByClass(
                    "vtkMRMLSegmentationNode", entry["seriesName"] + " labels"
                )
            )
            segmentation.CreateDefaultDisplayNodes()
            segmentation.SetReferenceImageGeometryParameterFromVolumeNode(reference)
            state.update(
                segmentation=segmentation,
                reference=reference,
                output=output,
                file_digest=digest(output) if entry.get("_hasMask", True) else None,
            )
            for label in entry["segments"]:
                segment_id = self.restore_label(state, label)
                slicer.util.updateSegmentBinaryLabelmapFromArray(
                    (array == label["value"]).astype(np.uint8),
                    segmentation,
                    segment_id,
                    referenceVolumeNode=reference,
                )

    def restore_label(self, state, label):
        segmentation = state["segmentation"].GetSegmentation()
        for segment_id, existing in state["labels"].items():
            if existing["value"] == label["value"] and segmentation.GetSegment(
                segment_id
            ):
                return segment_id
        object_type = next(
            (
                obj
                for obj in self.taxonomy.get("objectTypes", [])
                if obj["classId"] == label.get("classId")
            ),
            None,
        )
        name = object_type["category"] if object_type else label["name"]
        segment_id = segmentation.AddEmptySegment(
            "", name, tuple(value / 255 for value in label["color"])
        )
        state["labels"][segment_id] = label
        return segment_id

    @staticmethod
    def _palette_label(object_type, value, label_id):
        color = (object_type.get("color") or "#55aaff").lstrip("#")
        try:
            rgb = [int(color[i : i + 2], 16) for i in (0, 2, 4)]
        except ValueError:
            rgb = [85, 170, 255]
        return {
            "value": value,
            "labelId": label_id,
            "classId": object_type["classId"],
            "name": object_type["category"],
            "color": rgb,
        }

    def add_label(self, series_index, object_type):
        if object_type not in self.classes:
            raise ValueError("Choose an active segmentation class from taxonomy.json")
        state = self.series[series_index]
        # Reserve deleted IDs too, so an existing label's identity is never reused.
        used = {label["value"] for label in state["labels"].values()}
        used.update(
            label["value"] for label in self.task["series"][series_index]["segments"]
        )
        value = next((value for value in range(1, 65536) if value not in used), None)
        if value is None:
            raise ValueError("This series has exhausted the uint16 instance ID space")
        label = self._palette_label(object_type, value, str(uuid.uuid4()))
        state["entry"]["segments"].append(label)
        return self.restore_label(state, label)

    def _check_checkout(self):
        if not self.path.is_file() or digest(self.path) != self.task_digest:
            raise ValueError(
                "The checkout was removed or replaced. Open the current export from RedBrick."
            )
        if digest(self.path.parent / "taxonomy.json") != self.taxonomy_digest:
            raise ValueError(
                "Taxonomy or segmentation metadata changed outside Slicer; reopen the checkout"
            )
        for state in self.series:
            if state["segmentation"] is None:
                continue
            if state["file_digest"] is None:
                if state["output"].parent.resolve() != self.path.parent / "labels":
                    raise ValueError("Labels must stay inside the task folder")
                if state["output"].exists():
                    raise ValueError(
                        "A label file appeared outside Slicer; reopen the task"
                    )
                continue
            path = local_path(self.path.parent, state["entry"]["labelFile"], "labels")
            if path != state["output"] or digest(path) != state["file_digest"]:
                raise ValueError(
                    "A label file changed outside Slicer. Reopen the checkout before exporting."
                )

    def _label_signature(self):
        """Compare exported label content, ignoring selection and display settings."""
        signature = []
        for state in self.series:
            node = state["segmentation"]
            if node is None:
                continue
            segmentation = node.GetSegmentation()
            labels = []
            for index in range(segmentation.GetNumberOfSegments()):
                segment_id = segmentation.GetNthSegmentID(index)
                label = state["labels"].get(segment_id)
                if label is None:
                    raise ValueError("Unknown segment has not been exported")
                binary = slicer.util.arrayFromSegmentBinaryLabelmap(
                    node, segment_id, referenceVolumeNode=state["reference"]
                )
                mask = np.ascontiguousarray(binary != 0, dtype=np.uint8)
                labels.append(
                    (
                        label["value"],
                        label.get("classId"),
                        label.get("labelId"),
                        mask.shape,
                        hashlib.sha256(memoryview(mask).cast("B")).digest(),
                    )
                )
            signature.append(tuple(sorted(labels, key=lambda label: label[0])))
        return tuple(signature)

    def has_unsaved_changes(self):
        # Unsupported edits must also prompt rather than being silently lost.
        try:
            if any(
                node.GetParentTransformNode()
                for state in self.series
                for node in (state["segmentation"], state["reference"], state["volume"])
                if node is not None
            ):
                return True
            return self._label_signature() != self._saved_signature
        except Exception:
            return True

    def export(self):
        """Save all edited masks in place; update task.json and preserve image files."""
        self._check_checkout()
        staged = []
        exported_metadata = []
        try:
            for state in self.series:
                segmentation = state["segmentation"]
                if segmentation is None:
                    continue
                reference = state["reference"]
                if any(
                    node.GetParentTransformNode()
                    for node in (segmentation, reference, state["volume"])
                ):
                    raise ValueError(
                        "Do not transform the exported image or segmentation grid"
                    )
                segments = []
                metadata = []
                for i in range(segmentation.GetSegmentation().GetNumberOfSegments()):
                    segment_id = segmentation.GetSegmentation().GetNthSegmentID(i)
                    if segment_id not in state["labels"]:
                        raise ValueError(
                            "Unknown segment. Use only labels from the exported JSON palette."
                        )
                    label = state["labels"][segment_id]
                    metadata.append(
                        {
                            key: label[key]
                            for key in ("value", "classId", "labelId")
                            if key in label
                        }
                    )
                    binary = slicer.util.arrayFromSegmentBinaryLabelmap(
                        segmentation, segment_id, referenceVolumeNode=reference
                    )
                    segments.append((label["value"], binary))
                exported_metadata.append(
                    {"seriesIndex": state["entry"]["seriesIndex"], "segments": metadata}
                )
                output = encode_masks(
                    segments, slicer.util.arrayFromVolume(reference).shape
                )
                node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLabelMapVolumeNode")
                state["output"].parent.mkdir(exist_ok=True)
                handle, name = tempfile.mkstemp(
                    suffix=".nii.gz", prefix=".redbrick-", dir=state["output"].parent
                )
                os.close(handle)
                staged.append((state, Path(name)))
                try:
                    node.CopyOrientation(reference)
                    slicer.util.updateVolumeFromArray(node, output)
                    if not slicer.util.saveNode(node, name):
                        raise RuntimeError("Slicer could not export the label map")
                finally:
                    slicer.mrmlScene.RemoveNode(node)
            task_document = copy.deepcopy(self.task["_task"])
            for metadata in exported_metadata:
                index = metadata["seriesIndex"]
                entry = task_document["series"][index]
                previous = entry.get("segmentMap", {})
                entry["segmentMap"] = {}
                for label in metadata["segments"]:
                    obj = next(
                        obj
                        for obj in self.taxonomy["objectTypes"]
                        if obj["classId"] == label["classId"]
                    )
                    old = previous.get(str(label["value"]), {})
                    entry["segmentMap"][str(label["value"])] = {
                        **(old if old.get("id") == label["labelId"] else {}),
                        "id": label["labelId"],
                        "category": obj["category"],
                    }
                entry["segmentations"] = self.series[index]["entry"]["labelFile"]
            handle, name = tempfile.mkstemp(
                suffix=".json", prefix=".redbrick-", dir=self.path.parent
            )
            with os.fdopen(handle, "w") as stream:
                json.dump(task_document, stream, indent=2)
            staged.append(
                (
                    {"output": self.path, "entry": {"seriesIndex": "task"}},
                    Path(name),
                )
            )
            self._check_checkout()
            saved_signature = self._label_signature()
            # Validate every series before replacing any originals. Keep rollback
            # copies so a filesystem failure cannot leave a partial batch behind.
            backups = []
            try:
                for state, path in staged:
                    backup = self.directory / (
                        str(state["entry"]["seriesIndex"]) + ".backup"
                    )
                    exists = state["output"].exists()
                    if exists:
                        shutil.copyfile(state["output"], backup)
                    backups.append((state["output"], backup if exists else None))
                    os.replace(path, state["output"])
            except Exception:
                for destination, backup in reversed(backups):
                    if backup is None:
                        destination.unlink(missing_ok=True)
                    else:
                        shutil.copyfile(backup, destination)
                raise
            for state, _ in staged:
                state["file_digest"] = digest(state["output"])
            self.task["_task"] = task_document
            self.task_digest = digest(self.path)
            self._saved_signature = saved_signature
            return len(staged) - 1
        finally:
            for _, path in staged:
                path.unlink(missing_ok=True)
