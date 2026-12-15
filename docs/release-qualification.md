# Release qualification

Use one clean candidate for [#106 installation](https://github.com/Yoruxyv/tachyron/issues/106),
[#109 licenses and notices](https://github.com/Yoruxyv/tachyron/issues/109),
[#110 vulnerability review](https://github.com/Yoruxyv/tachyron/issues/110), and
[#111 SBOMs](https://github.com/Yoruxyv/tachyron/issues/111). While the storage
durability work in [#122](https://github.com/Yoruxyv/tachyron/issues/122) is open,
use source review and ordinary PR checks. Start the final campaign when the
maintainer confirms the candidate and its qualified scope.

## Candidate and distribution boundary

Record the release commit, version, supported platform and Python matrix,
build environment and tool versions. Build once into a staging location.
Bind each wheel, source archive, browser bundle and OCI image to its SHA-256.
For each published image record the image-index digest and each published
platform manifest and base-image digest. Reuse those same bytes for all four
checks. Rebuild only when candidate inputs or contents change, then
revalidate each affected artifact against its new digest.

| Delivery                                 | Contents and boundaries                                                                                                                                                                                                                                                                                                                                                  |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Source and Python artifacts              | Review the source/tag archives, docs and images. Inspect the Python wheel and sdist for the Tachyron copyright, MIT license, third-party notice guide, dependency metadata and entry points. Extras resolve dependencies separately. Any later offline wheelhouse or bundled interpreter needs its own inventory.                                                        |
| Dashboard files                          | Account for the JavaScript chunks, generated Tailwind CSS and public assets. The built `notices/` directory includes the Vite license report, upstream Tailwind, Preflight and Vite texts, and the project and font notices. The HTML requests Inter and IBM Plex Mono from Google Fonts. Confirm actual asset and screenshot provenance and any remaining attributions. |
| Standalone and distributed Python images | Verify the final Debian/CPython runtime, the actual Python package selection, preserved license files and native libraries. `/usr/share/doc/tachyron/` contains the Debian package records, base Python index and app environment index. uv is confined to the builder stages; inspect every shipped layer for uv and uvx.                                               |
| Dashboard Nginx image                    | Review the inherited Alpine packages and installed Nginx/njs modules with the same treatment as other runtime images. Its `/usr/share/doc/tachyron/` contains the runtime notice guide, original Nginx, njs and BusyBox texts, and an installed Alpine package list. The browser tree and its notices are separately available under `/usr/share/nginx/html/`.           |
| Compose recipes and upstream images      | Keep the Cassandra and NATS image pulls upstream and pinned by digest. Record their pins and upstream notice references for the deployment inventory. The release does not publish their image bytes. A mirror, image export or offline install kit would require separate redistribution review.                                                                        |

The OCI inventories describe installed package selections. Keep the original
wheel and OS notice files readable. Apply the same scrutiny to statically
linked code and to libraries that need their own notice even when the parent
package carries a different license. A package label or SBOM license field
cannot establish source or notice compliance by itself.

## Qualification on the same artifacts

1. **Install and exercise #106.** Use clean, supported environments and
   install from staging with the advertised commands. Exercise core CLI entry
   points, the API, and compatible `remote`, `distributed` and `stream` extras
   as applicable. Retain installed identities, observable outcomes and
   exclusions. Record the exact locked or separately resolved dependency
   selection used by each test.
2. **Verify licenses and notices #109.** Use the final archives, JavaScript and
   CSS outputs, image layers, package inventory, and binary dependencies.
   Compare noticed components against the actual contents, including linked
   or vendored code in Pillow, grpcio and other native wheels. Include
   complete license and copyright texts, applicable Apache NOTICE entries,
   and any original asset attributions. Confirm the resulting browser and
   image notices are accessible to recipients and that the package license
   files survived building and installing both Python artifacts.
3. **Scan and triage #110.** Record scanner versions, advisory database or
   feed versions and dates, and rule scopes. Scan the resolved Python
   installs, browser components, OS packages, carried native code and OCI
   images. Review findings against runtime exposure and available fixes.
   Record the basis and owner for any unresolved finding that affects the
   acceptance decision.
4. **Generate and reconcile #111.** Produce a documented CycloneDX or SPDX
   inventory for each released artifact and platform manifest, bound to that
   digest. Reconcile the inventories with the actual files, dependency
   metadata and inherited layers. Separate build-only tools, separately
   installed dependencies and externally referenced service images. Record
   known scanner omissions and any manual native component evidence.

For an actual GPL or LGPL component, record the precise applicable terms and
the source delivery or relinking method where required. Match corresponding
source, packaging patches, and build material to the distributed binary and
package revision. A generic upstream link is insufficient. Review BusyBox,
the OS package sources and the native dependencies against the selected
images before public distribution. Use the collected Python and OS indices to
locate evidence and retain the exact upstream files alongside release records.
[Debian copyright policy](https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information) ·
[BusyBox licensing](https://busybox.net/license.html) ·
[Apache-2.0 redistribution terms](https://www.apache.org/licenses/LICENSE-2.0.html).

Keep one reviewable record per artifact with its digest, artifact-level
evidence, source delivery and notice locations, and the verdict for each
applicable check. Exclude any component whose rights, license text, or
required source delivery remain unresolved. Keep #109 open until the final
shipped artifacts are independently qualified.

## Generate SBOM sidecars

Use the shared release generator with its locked development dependencies.
It validates [CycloneDX 1.6 JSON](https://cyclonedx.org/schema/bom-1.6.schema.json)
using the offline schemas shipped by the CycloneDX Python library. Use the
npm lockfile from the candidate's source revision for dashboard artifacts.
Record the candidate and generator commits separately when reviewing archived
inputs.

```sh
uv run --locked --project apps/server python -m scripts.release_sbom package staging/tachyron-0.1.0-py3-none-any.whl
uv run --locked --project apps/server python -m scripts.release_sbom package staging/tachyron-0.1.0.tar.gz
uv run --locked --project apps/server python -m scripts.release_sbom source staging/tachyron-source.tar --version 0.1.0
uv run --locked --project apps/server python -m scripts.release_sbom dashboard staging/tachyron-web-0.1.0.zip --version 0.1.0
uv run --locked --project apps/server python -m scripts.release_sbom image staging/dashboard-linux-amd64.tar --syft syft
```

The default sidecar is `<artifact filename>.cdx.json` next to the input.
For sealed staging, pass `--output review/<artifact filename>.cdx.json`
with an existing review directory. Use private local temporary storage with
room for a copy of the largest artifact. The generator scans the copy,
checks the input identity and SHA-256 again, and atomically replaces the
sidecar after validation. A failed attempt leaves any previous sidecar
intact. Recheck the artifact SHA-256 before using a previous sidecar or
distributing a pair. The artifact digest is in `metadata.component.hashes`.
The sidecars record actual Python, schema-validator, and applicable Syft
versions and describe inventory limits.

- **Python archives.** The generator reads the wheel `METADATA` or sdist
  `PKG-INFO`. It records declared requirements, including extras and markers,
  as properties. Reconcile exact direct and transitive versions against each
  installed profile. Hash-bound requirements exports are supporting inputs.
  Review native, statically linked, and vendored contents independently.
- **Generic source archives.** Use a TAR or ZIP with regular files and an
  explicit release version. The sidecar lists archived file paths and their
  SHA-256 digests. Compare the entries to the release tree. Identify vendored
  sources, build and development inputs, and source with missing provenance.
  Use the installed or built artifacts to establish runtime dependency versions.
- **Dashboard.** Stage the built browser tree as a ZIP with `notices/` at its
  root. The generator checks JS identities from Vite's emitted report against
  the build's npm lockfile, records that lockfile's SHA-256, and records Tailwind
  and Vite for embedded CSS and helper code. Check the report against emitted
  chunks. Review remote fonts, public assets, and components absent from
  the report. Build and test dependencies with no shipped output are excluded.
- **Images.** Verify the distribution of
  [Syft 1.57.2](https://github.com/anchore/syft/releases/tag/v1.57.2) before use.
  Supply a single-platform OCI archive for each shipped role and platform.
  With Buildx, use `--platform linux/amd64 --provenance=false --output type=oci,dest=<path>`
  with the appropriate Dockerfile and target. The generator verifies SHA-256
  descriptors for the manifest, config, and compressed layer blobs before
  scanning the final filesystem. The subject carries the OCI manifest digest
  separately from the archive digest. For multi-platform publishing, retain
  the index digest and verify its references to the per-platform manifests.
- **Image reconciliation.** Compare detected Python and Debian or Alpine
  versions against the installed-package records in
  `/usr/share/doc/tachyron/`. Check the base image identity, inherited layers,
  compressed layer order and config diff IDs. Review lower-layer files
  hidden by later layers, shared and statically linked native code, vendored
  libraries, and packages with unavailable metadata. For the dashboard
  image, compare the browser inventory against `/usr/share/nginx/html/`.
  Record build-only tools and separately pulled Cassandra and NATS in
  their applicable build or deployment inventories.

Retain the build tool versions, component reconciliation and unresolved gaps
with each sidecar. A schema-valid sidecar still requires comparison against
the actual distributed bytes and supporting evidence.

## Image security remediation

The Python base applies only the signed Debian trixie-security snapshot of
`20261209T000000Z`. Its glibc packages are `2.41-12+deb13u6` and its OpenSSL
packages are `3.5.10-1~deb13u1`. The Debian `libzstd1` package is
`1.5.7+dfsg-1+deb13u1`. The Nginx 1.30.9 Alpine base provides
OpenSSL `3.5.10-r0` and libxml2 `2.13.9-r5`. The dashboard installs exact
signed Alpine 3.24 pins for zlib `1.4-r0` and the three BusyBox packages at
`1.37.0-r32`. The independent advisory results describe package versions.
Assess reachable code paths separately for the actual deployment profile.
[Debian glibc](https://security-tracker.debian.org/tracker/CVE-2026-136270) ·
[Debian OpenSSL](https://security-tracker.debian.org/tracker/CVE-2026-107493) ·
[Debian zstd](https://security-tracker.debian.org/tracker/CVE-2026-124851) ·
[Alpine 3.24 security database](https://secdb.alpinelinux.org/v3.24/main.json)
records the zlib fix for `CVE-2026-4738` under `1.4-r0`.

Inspect lower layers for inherited copies of `libzstd1`. Inventory Pillow's
private zstd library separately and verify its exact build and patch status.
The image decoder checks content against its PNG and JPEG allowlist even for
recognized filename extensions. Preserve that restriction when assessing TIFF
codec reachability. For the Debian shadow finding, check for the affected `uidmap`
helpers as well as packages built from shadow, such as `login.defs`.
[Debian shadow](https://security-tracker.debian.org/tracker/CVE-2026-135901).

After approval, stage the replacement source archive, wheel and sdist once.
Keep the same locked Python resolutions and verify the new `uv_build` pin
through the packaging and install matrix. Build the standalone backend and
four distributed Python images with the digest-pinned uv 0.13.4 builder.
Run the role entry points with the original extras, identities, permissions
and mounts. Inspect every raw layer of each saved runtime image for uv, uvx,
and their distribution metadata, including paths hidden by later layers.
Recheck installed OS versions and rescan the saved image digests. Record
superseded base package hits in lower layers separately from active versions.
[uv advisory](https://github.com/advisories/GHSA-hq85-5cpj-mr62).

Rebuild the dashboard image once and compare the extracted browser files
with the earlier staged bundle by per-file digest. Reuse the browser bundle
evidence if the paths and bytes match. Verify the upgraded native packages,
notice delivery, and standalone Compose on those exact image bytes.
Thread 2 can use that same image pair for #105 on the isolated engine.
Retain the earlier candidate and its evidence in a separate directory.

Refresh the corresponding-source inventory for upgraded Debian and Alpine
packages and the new Nginx base. Keep source coverage for superseded packages
whose bytes remain in inherited layers. Record uv build provenance separately
from shipped components. Keep Cassandra and NATS as the same upstream pulls.
Regenerate digest-bound SBOMs and finish the advisory and source-delivery
reviews before publishing affected images.
