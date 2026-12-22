# Releasing RedBrick for 3D Slicer

The RedBrick monorepo is the source of truth. `redbrick-ai/SlicerRedBrick` is a
release mirror; make changes under `integrations/slicer/`, not directly in the
mirror. Each published snapshot records the monorepo commit in `release.json`.

## Automatic releases

Pushes to master that change `integrations/slicer/**` or
`.github/workflows/slicer-release.yml` trigger **Release SlicerRedBrick**.
You can also run it manually on master. Each run checks out only the integration,
builds the extension, syncs the source snapshot to the public mirror, and
publishes the packages on [GitHub Releases](https://github.com/redbrick-ai/SlicerRedBrick/releases).
No separate mirror workflow is needed.

The workflow uses version `1.0.<GitHub run number>`. A retry keeps the same
version. To change the target Slicer build, update both SLICER_VERSION and
SLICER_REVISION in the workflow using Help → About, then update the installation
guide in Mintlify. Each release targets one exact revision.

## Credentials

Keep SLICER_RELEASE_TOKEN in the monorepo's slicer-release environment.
Use a fine-grained token with Contents read/write restricted to
redbrick-ai/SlicerRedBrick. The built-in GitHub token cannot write to the mirror.
Allow deployments from master and renew the token before expiry.

## Package contents

The workflow packages Linux amd64, Windows amd64, macOS Intel, and macOS Apple
Silicon in one job. This extension contains Python source only, so packaging is
platform-independent. Each archive has platform/revision metadata and the
platform-specific install layout expected by Slicer. Native extensions added
later would require native builds instead of this packaging approach.

The local build bundle includes:

- `packages/*.tar.gz`: installable extensions, not source archives.
- `packages/SHA256SUMS`: package hashes.
- `source/`: exactly the source snapshot that will be mirrored.
- `release-notes.md`: target compatibility and installation instructions.

Publishing makes a new commit on the mirror's `main` branch, creates `v<version>`,
uploads packages to a draft release, then publishes it. Versions containing a
hyphen are marked as prereleases. A release tag cannot be reused for different
source or a different Slicer revision. Retrying the same release can finish a
partial draft; already-published packages are not overwritten. The workflow
serializes publication and never force-pushes.

Only the files listed in `release/package.py` are mirrored. Keep that allowlist
and `RedBrick/CMakeLists.txt` synchronized when adding runtime files/resources.
Unexpected files in the destination repository cause publication to stop, rather
than deleting changes someone made there. The scripts and GitHub workflow stay
in the monorepo.

## Customer installation and rollback

Download the archive matching the customer's Slicer revision, OS, and CPU from
[GitHub Releases](https://github.com/redbrick-ai/SlicerRedBrick/releases). In Slicer use **Extensions Manager → Install from file**, then
restart. Remove any manually configured RedBrick additional-module path first
to avoid loading two copies. Customers can uninstall/reinstall a previous release
package for the same Slicer build to roll back. Keep old releases available.

This workflow publishes direct-download packages. It does not submit the
extension to the Slicer Extensions Index or enable catalog auto-updates. That
requires a separate index submission once the release is ready for listing.

## Local packaging

From the monorepo root, run (replace example Slicer values with the target build):

```sh
python3 integrations/slicer/release/package.py \
  --version 0.1.0 \
  --slicer-version 5.10.0 \
  --slicer-revision YOUR_NUMERIC_REVISION \
  --source-sha "$(git rev-parse HEAD)" \
  --output /tmp/slicer-redbrick-release
```

The output directory must not already exist. Packaging requires only Python
3.10+ and does not import Slicer, install dependencies, or run tests. To produce
a release, build from a clean checkout; GitHub Actions always packages the
selected committed revision. Local builds package the current files.

The archive layout follows Slicer's
[extension extraction implementation](https://github.com/Slicer/Slicer/blob/main/Base/QTCore/qSlicerExtensionsManagerModel.cxx)
and [installation directories](https://github.com/Slicer/Slicer/blob/main/CMake/SlicerDirectories.cmake).
CMake packaging with a Slicer build tree remains available for catalog builds.
