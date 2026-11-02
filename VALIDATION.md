# Validation — 1.0.0 development build

Validated locally on 1 November 2026 using Docker Desktop's Linux amd64 engine.

- Docker build succeeded; application health check passed.
- 27 automated tests passed against the final application code, using real FFmpeg fixtures as well as API tests. The cases are listed in `tests/test_engine.py`.
- A live five-second 720p test video was automatically discovered and compressed from **10,265,159 bytes to 1,966,742 bytes**.
- A live twenty-second 1080p test video was interrupted with `docker restart` while its status was `encoding`. It resumed automatically and completed: **84,968,489 bytes to 15,348,089 bytes**. The work folder was empty after completion.
- Input is now mounted read/write for opt-in cleanup. Tests verify retention on publication failure, cleanup permission errors, changed sources and crash recovery after source removal.
- Working-hours tests cover exact boundaries, overnight/week wrap, selected days, time zones and daylight saving offsets.
- No-saving outputs are byte-identical copies of the original, retaining its file extension.
- The web application process ran under UID 99. The root process is the init/privilege-dropping entrypoint.
- Desktop and mobile browser views were inspected. Settings save and filename search were exercised through the UI.
- JavaScript syntax and Unraid XML parsing checks passed.
- A Python dependency audit identified a Flask 3.1.2 advisory; the application was updated to 3.1.3 and retested. See current audit output when preparing a public release; advisories change over time.

The live preview contains synthetic test-pattern videos, clearly named `Sample - ...`. They are kept only in the ignored `.runtime` directory and are not packaged in the image or source archive.

Still required before public release: native Unraid acceptance testing, final registry/repository URLs, corresponding third-party source archive, current base-OS security audit, and Community Applications submission. No public publication has been performed.

Login removal: direct dashboard and settings access, absence of credential generation/login endpoints, and retained cross-site request protection are covered by API tests.
