# RedBrick local editor for 3D Slicer

![RedBrick](Resources/RedBrick.png)

Use RedBrick's task export format to edit segmentation labels locally in Slicer,
then import, review, and submit in RedBrick. The plugin has no SDK, login, API,
upload, or submission logic.

The RedBrick module provides workspace and task selection, taxonomy-based label
creation, segmentation editing, local export, and crash recovery.

Licensed under the [MIT License](LICENSE).

## What is RedBrick AI?

[RedBrick AI](https://www.redbrickai.com/) is a commercial, web-based platform
for annotating medical images such as CT and MRI scans. Teams use it to organize
annotation tasks, define labeling taxonomies, and review annotations for quality
control. See the [RedBrick AI documentation](https://docs.redbrickai.com/) for
project setup, annotation, and review workflows.

## Why use this extension?

This extension connects a RedBrick annotation workflow to Slicer's local
Segment Editor. It is useful when a team manages tasks and reviews in RedBrick,
but an annotator wants to use Slicer's segmentation tools and 3D views to create
or refine labels. It carries the exported taxonomy colors and label identities
through local editing, so results can be imported back into the original task.

For example, export a CT task from RedBrick, create a label from its taxonomy in
Slicer, refine the segmentation, and export the result. Return to RedBrick to
import it, review it, and submit the task. See the [workflow below](#workflow).

The end-to-end workflow requires access to a RedBrick project and its external
editor export feature. The extension itself is MIT-licensed and operates on
local exported files without signing into RedBrick or contacting its servers.
It does not replace RedBrick's task assignment, review, or submission tools.

## Install

For a packaged release, download the archive matching your Slicer revision,
operating system, and architecture from
[GitHub Releases](https://github.com/redbrick-ai/SlicerRedBrick/releases).
Use **Extensions Manager → Install from file**, then restart Slicer.

For development from source:

In Slicer, add this directory under **Edit → Application Settings → Modules →
Additional module paths**, then restart:

```
/absolute/path/to/redbrick-app/integrations/slicer/RedBrick
```

Select **Segmentation → RedBrick**. No pip installation is needed.

## Workflow

Enable **View in external editor** in the project's general settings and save.
Use Chrome or Edge and open an editable task. The button beside
Undo/Redo has the tooltip **Open in external viewer**.

1. In RedBrick, choose **View in external editor** and a workspace folder.
   Fresh images work without creating placeholder labels.
2. In Slicer, choose that same parent folder with **Choose workspace…**. The
   dropdown refreshes every two seconds; selecting a task opens it immediately.
   Slicer remembers the folder and ignores folders containing only cached images.
3. Choose a series and a taxonomy class, then **Create label**. Edit existing
   segments directly in the Segment Editor list. The generic Add button is hidden.
4. **Export** saves the labels locally in RedBrick's task format. It is enabled
   only with unsaved changes. The task name also shows **Unsaved changes** until
   export succeeds.
5. In RedBrick, **Import changes**, review the labels, and submit.

Closing a task, switching tasks, or closing Slicer's main window prompts with
**Export**, **Discard**, and **Cancel** only when labels have unsaved changes.
A failed export keeps the task open. Force-quitting cannot show the dialog.

## Screenshots

The screenshots below use a generated synthetic phantom, not patient data.

![Taxonomy label editing with unsaved changes](Resources/editing.png)

![Successful local export clears unsaved changes](Resources/exported.png)

## Files and format

Each task folder contains:

- `task.json`: the existing RedBrick task export structure, including `name`,
  `taskId`, `series`, `items`, `segmentations`, and `segmentMap`. A `checkoutId`
  ties the files to the active editing session.
- `taxonomy.json`: the entire project taxonomy, including classes, colors,
  attributes, and archived definitions.
- `images/`: original downloaded images, or a NIfTI volume for sources such as AltaDB.
- `labels/`: existing or edited integer NIfTI masks. Fresh exports have no masks.

The browser uses the labeling tool's shared `taskExport` conversion. It does not
write Slicer color tables, empty masks, reference copies, a separate manifest,
or a separate segment mapping JSON. Slicer derives its editing grid and palette
from the image, task JSON, and taxonomy. On Export, it saves NIfTI masks and
updates `segmentations` and `segmentMap` in `task.json`, preserving the other
exported task fields.

For example, a series after editing has:

```json
{
  "name": "CT",
  "items": ["images/0-CT/0001-image.nii.gz"],
  "segmentations": "labels/0.nii.gz",
  "segmentMap": {
    "1": {
      "id": "12345678-1234-4234-8234-123456789abc",
      "category": "Liver"
    }
  }
}
```

Segment map keys are mask voxel values. IDs preserve label identity; categories
come from the taxonomy. Slicer creates IDs locally for new labels. Existing
label attributes remain intact; attribute editing and non-segmentation annotation
editing remain in RedBrick. Only active segmentation classes are offered for
new labels. RedBrick validates categories, IDs, voxel values, and image geometry
before saving imported changes as a draft. Changed masks are decompressed once for
validation and reused for display, with one voxel-validation pass and no SHA-256
file hashing. Reference geometry comes directly from the loaded image. Imported
labels replace the editable labelset without reloading the task or image views.

Native scalar images and one DICOM series per task series are supported. Do not
crop, resample, or transform the grid. Overlapping segments/groups are not
supported by this integration. Only `task.json` exports are supported. Re-export older tasks from RedBrick.

## Crash recovery

Every 15 seconds Slicer backs up changed labels in the task folder's hidden
`.slicer-recovery/` directory. Snapshots include all editable series and label
identities. Each replaces the previous snapshot atomically, without modifying
exported files or marking the work as exported. A crash can lose edits since
the last completed backup; backup failures appear in the module status.

Reopen the same task after a crash to restore the backup, then Export when ready.
Recovery requires the original checkout and unchanged exported files. A backup
from a replaced checkout is not applied to the new checkout.

## File retention

- Successful Slicer Export, explicit Slicer Discard, or declining recovery removes
  that checkout's recovery snapshot.
- Successful RedBrick import keeps `task.json`, `taxonomy.json`, and `labels/` locally.
  A new checkout replaces the task after preparing its images and masks.
  Explicit discard removes the active checkout's editable files.
- `images/` stays on disk. Checkout reuses images when the ordered source paths
  match, ignoring URL query parameters and fragments. If a file is replaced at
  the same path, delete its cached copy to force a fresh download.
- RedBrick does not delete `.slicer-recovery/`. Old snapshots have no expiry and
  can be removed manually, but cannot be automatically recovered after their
  original checkout is removed.

## Releases

The monorepo remains the source of truth. See [RELEASING.md](RELEASING.md) for
package builds, publishing, credential setup, and rollback.
