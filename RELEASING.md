# Releasing EncodeHarbor

The application repository is https://github.com/marcvandecoevering/EncodeHarbor. The public image is ghcr.io/marcvandecoevering/encodeharbor. The catalog template lives in marcvandecoevering/unraid-templates. `unraid/encodeharbor-local.xml` is for a locally built image; `unraid/encodeharbor.xml` is the approved public template.

1. Use https://github.com/marcvandecoevering/EncodeHarbor (already created). Copy only this project, never `.runtime`, `.env` or credentials. Enable issues for support. Retain the MIT license and third-party notices.
2. Push a reviewed branch. CI builds the image and runs the real-media tests. Resolve failures before tagging.
3. Install the image on Unraid using `unraid/encodeharbor-local.xml`. Test source permissions, local config persistence, a share as output, app restart during encoding and mobile access. Confirm source retention with cleanup off, verified removal with cleanup on, unchanged-original fallback and working-hour behavior. Docker Desktop testing does not replace this step.
4. Audit current Python and Debian package advisories. Record exact image package versions. Archive corresponding third-party sources and include them with release artifacts (see `THIRD_PARTY.md`).
5. Prepare release notes and screenshots showing actual processing. Choose the final name and verify the repository/registry namespace before using it publicly.
6. Create tag `v1.0.0`. The `release.yml` workflow builds and tests the tag, then publishes `ghcr.io/<repository-owner>/<repository-name>:1.0.0` and `:latest`, using a lower-case path. It produces an amd64 image, SBOM and exact corresponding Debian source archives before pushing the tested image. The workflow can also be started manually on main; it creates the matching version tag and GitHub release. Make the GHCR package public and test an unauthenticated pull.
7. Review `unraid/encodeharbor.xml` with the owner before any publication. The public candidate uses ghcr.io/marcvandecoevering/encodeharbor:latest and port 8080 on both host and container. Publish app/static/icon.png with the app, then copy the approved XML to templates/encodeharbor.xml in marcvandecoevering/unraid-templates. Retain its existing ca_profile.xml. Verify every public URL and the image pull before submitting.
8. Follow the current official Community Applications submission flow: https://ca.unraid.net/submit . Validate and scan the template repository; resolve feedback before submission. The catalog listing is a separate step from publishing a Docker image.
9. Test installation through the published listing and publish release notes. Keep stable version tags immutable; release fixes under new version tags.

Official template guidance:
- https://ca.unraid.net/submit/help/repository-xml
- https://ca.unraid.net/submit/help/xml-field-reference

## Update policy

Rebuild regularly for base image and FFmpeg security updates. Test before changing the `latest` tag. Back up `/config` before introducing database migrations. Never include source videos, passwords or the local preview database in an image/release.

Initial scope is Linux amd64 and CPU H.264. Hardware encoders and arm64 should get their own hardware/architecture validation before being advertised.
